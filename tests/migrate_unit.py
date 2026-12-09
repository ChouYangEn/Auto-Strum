"""Unit tests for the data migrations (karastrum/migrate.py, tools/migrate.py): temp folders only, ~2 s.

    python tests/migrate_unit.py [-v] [--library DIR]

- registry: every kind reaches its current version, versions read from the files (missing field = 1)
- old files without a version field load (in memory) and migrate on disk: only the field is added, same line
  endings, same modification time (same_data), backup <name>.bak-v1 next to them
- idempotent: a second run changes nothing (bytes, mtime, no new backup)
- failure: a step that raises and a write that fails half-way -> file restored byte for byte from the backup,
  reported, the other files still migrated, the run does not raise
- interrupted run (KeyboardInterrupt after the backup): the file is intact, the next run finishes the job
- downgrade protection: a file newer than this program is left untouched (bytes + mtime) and reported, the song
  is read-only for the server (write_meta / analyze / title / timeline -> 409), stamp() / write_json refuse
- atomic write: os.replace failing leaves the old file and no temp file; leftover temp files are cleaned
- backups: only the newest few are kept; unreadable JSON is never rewritten
- the real library (--library, default ./library; read only) copied to a temp folder: every song still loads
  (server read_meta, export Song) after the migration
- cache keys: for an analysed song (synthetic, plus the real copies) the files the analysis / export caches key
  on (audio, lyrics, timeline, _work/ caches and stems: sha256 + mtime) and the export fingerprint are the same
  before and after the migration, and analyze.py's caches stay fresh
- tools/migrate.py --check / --apply exit codes; server start migrates a temp library
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

VERBOSE = "-v" in sys.argv
REAL_LIB = Path(sys.argv[sys.argv.index("--library") + 1]) if "--library" in sys.argv else ROOT / "library"
fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and (VERBOSE or not cond) else ""))
    if not cond:
        fails.append(name)


TMP = Path(tempfile.mkdtemp(prefix="karastrum_migrate_"))
for k in list(os.environ):
    if k.startswith(("KARASTRUM_", "AUTOSTRUM_")):
        os.environ.pop(k)
os.environ["KARASTRUM_LOCAL"] = str(TMP / "local")
os.environ["KARASTRUM_LIBRARY"] = str(TMP / "unused-library")

from karastrum import migrate as M  # noqa: E402

OLD_META = {"slug": "abcdefghijk", "title": "主我神", "url": "https://www.youtube.com/watch?v=abcdefghijk",
            "video_id": "abcdefghijk", "duration": 210, "uploader": "某人", "downloaded_at": "2026-11-01T10:00:00+08:00",
            "description": "第一行\n第二行", "thumbnail": None, "lang": "zh"}
OLD_SETTINGS = {"variant": "cpu", "asr_model": "medium", "library": "D:\\歌曲\\library"}


def write(p: Path, data, crlf=True, mtime=None):
    p.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=1) if not isinstance(data, str) else data
    p.write_bytes(text.replace("\n", "\r\n" if crlf else "\n").encode("utf-8"))
    if mtime:
        os.utime(p, (mtime, mtime))
    return p


def snap(p: Path):
    return p.read_bytes(), p.stat().st_mtime_ns


def quiet(_):
    pass


# ---------------------------------------------------------------- registry / versions
print("== registry and versions")
check("registry complete (every kind reaches its current version)", M.check_registry() == [], str(M.check_registry()))
check("schema fields: settings/meta 'schema', timeline 'version'",
      M.KINDS["settings"].field == "schema" and M.KINDS["meta"].field == "schema" and M.KINDS["timeline"].field == "version")
check("missing field = version 1", M.version_of("meta", {}) == 1 and M.version_of("timeline", {"title": "x"}) == 1)
check("timeline 'version': 1 (every timeline so far) is current", M.state_of("timeline", {"version": 1}) == "current")


def raises_bad(v):
    try:
        M.version_of("meta", {"schema": v})
        return False
    except M.MigrationError:
        return True


check("bad version values rejected (0, -1, '2', 1.5, true, null)", all(raises_bad(v) for v in (0, -1, "2", 1.5, True, None)))
up = M.upgrade("meta", OLD_META)
check("upgrade in memory: only 'schema': 2 added, input untouched",
      up == dict(OLD_META, schema=2) and "schema" not in OLD_META)
check("upgrade of a current file = same data", M.upgrade("meta", up) == up)
try:
    M.upgrade("meta", dict(OLD_META, schema=7))
    check("upgrade of a newer file -> NewerSchema", False)
except M.NewerSchema as e:
    check("upgrade of a newer file -> NewerSchema", e.version == 7)
check("stamp() for writers", M.stamp("settings", {"a": 1}) == {"a": 1, "schema": 2})
try:
    M.stamp("meta", {"schema": 3})
    check("stamp() refuses newer data", False)
except M.NewerSchema:
    check("stamp() refuses newer data", True)

# ---------------------------------------------------------------- migrate old files
print("== old files migrate")
lib = TMP / "lib1"
local = TMP / "local1"
T_OLD = time.time() - 30 * 86400
s1 = "abcdefghijk"
m1 = write(lib / s1 / "meta.json", OLD_META, crlf=True, mtime=T_OLD)
m2 = write(lib / "local_0123456789" / "meta.json", dict(OLD_META, slug="local_0123456789", source="local"), crlf=False, mtime=T_OLD)
tl = write(lib / s1 / f"{s1}.timeline.json", {"version": 1, "title": "主我神", "bars": []}, crlf=False, mtime=T_OLD)
st = write(local / "settings.json", OLD_SETTINGS, mtime=T_OLD)
b_m1, b_m2, b_tl, b_st = snap(m1), snap(m2), snap(tl), snap(st)

rep = M.run(library=lib, local=local, log=quiet)
check("report: 3 migrated (2 meta + settings), timeline current", len(rep.migrated) == 3 and rep.ok
      and sorted(k for _, k, _, _ in rep.migrated) == ["meta", "meta", "settings"], str(rep.migrated))
new = json.loads(m1.read_text(encoding="utf-8"))
check("meta.json: same data + 'schema': 2", new == dict(OLD_META, schema=2))
check("settings.json: same data + 'schema': 2", json.loads(st.read_text(encoding="utf-8")) == dict(OLD_SETTINGS, schema=2))
check("line endings kept (CRLF stays CRLF, LF stays LF)", b"\r\n" in m1.read_bytes() and b"\r\n" not in m2.read_bytes())
check("modification time kept (same_data: no mtime-keyed cache is redone)",
      m1.stat().st_mtime_ns == b_m1[1] and st.stat().st_mtime_ns == b_st[1])
check("backup meta.json.bak-v1 = the original bytes", (lib / s1 / "meta.json.bak-v1").read_bytes() == b_m1[0])
check("timeline.json not touched (bytes + mtime)", snap(tl) == b_tl)
check("no temp files left", not list(lib.rglob("*" + M.TMP_SUFFIX)) and not list(local.glob("*" + M.TMP_SUFFIX)))
check("non-ASCII text kept as is (ensure_ascii=False)", "主我神".encode() in m1.read_bytes())

print("== idempotent")
after1 = {p: snap(p) for p in (m1, m2, st, tl)}
rep2 = M.run(library=lib, local=local, log=quiet)
check("second run: nothing migrated, all current", not rep2.migrated and len(rep2.current) == 4 and rep2.ok)
check("second run: bytes and mtimes unchanged", all(snap(p) == v for p, v in after1.items()))
check("second run: no new backup", sorted(p.name for p in (lib / s1).iterdir()) == ["abcdefghijk.timeline.json", "meta.json", "meta.json.bak-v1"])
check("a step on its own output is a no-op (idempotent functions)",
      all(M.MIGRATIONS[k][v].fn(dict(x)) == x for k, v, x in (("meta", 1, OLD_META), ("settings", 1, OLD_SETTINGS))))

# ---------------------------------------------------------------- failures
print("== failure -> restore, skip, keep going")
lib2 = TMP / "lib2"
f1 = write(lib2 / "aaaaaaaaaaa" / "meta.json", OLD_META, mtime=T_OLD)
f2 = write(lib2 / "bbbbbbbbbbb" / "meta.json", dict(OLD_META, slug="bbbbbbbbbbb"), mtime=T_OLD)
b_f1 = snap(f1)
real_write = M.write_atomic
calls = []


def half_write(path, text, mtime_ns=None):
    calls.append(path)
    if Path(path).parent.name == "aaaaaaaaaaa" and len(calls) == 1:
        Path(path).write_bytes(b'{"slug": "aaaa')  # a crash in the middle of a (non-atomic) write
        raise OSError("disk full (injected)")
    return real_write(path, text, mtime_ns)


M.write_atomic = half_write
logs = []
rep = M.run(library=lib2, log=logs.append)
M.write_atomic = real_write
check("injected write failure: reported as failed, run did not raise", len(rep.failed) == 1 and rep.failed[0][0].startswith("aaaaaaaaaaa"))
check("file restored byte for byte from the backup (and its mtime)", snap(f1) == b_f1)
check("backup kept for the failed file", (f1.parent / "meta.json.bak-v1").read_bytes() == b_f1[0])
check("the other file was still migrated", json.loads(f2.read_text(encoding="utf-8")).get("schema") == 2)
check("logged with the reason", any("disk full" in x and "restored" in x for x in logs), str(logs))
check("summary for the home page: failed item, no paths", rep.summary()["failed"] == [{"item": "aaaaaaaaaaa", "kind": "meta"}]
      and not rep.summary()["ok"] and str(TMP) not in json.dumps(rep.summary()))

# a step that raises (registered for a pretend v3)
M.KINDS["meta"] = M.Kind("schema", 3)


@M.register("meta", 2)
def _boom(d):
    """test step that fails"""
    raise RuntimeError("bug in a migration (injected)")


f3 = write(lib2 / "ccccccccccc" / "meta.json", OLD_META, mtime=T_OLD)
b_f3 = snap(f3)
rep = M.run(library=lib2, log=quiet)
check("a migration that raises: every file failed, all unchanged", len(rep.failed) == 3 and snap(f3) == b_f3
      and snap(f1) == b_f1 and json.loads(f2.read_text(encoding="utf-8"))["schema"] == 2)
del M.MIGRATIONS["meta"][2]
M.KINDS["meta"] = M.Kind("schema", 2)
check("registry back to normal", M.check_registry() == [])

print("== interrupted run")
lib3 = TMP / "lib3"
i1 = write(lib3 / "ddddddddddd" / "meta.json", OLD_META, mtime=T_OLD)
b_i1 = snap(i1)


def interrupted(path, text, mtime_ns=None):
    raise KeyboardInterrupt  # the program is killed after the backup, before the replace


M.write_atomic = interrupted
try:
    M.run(library=lib3, log=quiet)
    check("interrupt propagates (not swallowed)", False)
except KeyboardInterrupt:
    check("interrupt propagates (not swallowed)", True)
M.write_atomic = real_write
check("after the interrupt the file is intact", snap(i1) == b_i1)
rep = M.run(library=lib3, log=quiet)
check("the next run finishes the job", len(rep.migrated) == 1 and json.loads(i1.read_text(encoding="utf-8"))["schema"] == 2)

# ---------------------------------------------------------------- downgrade protection
print("== newer than this program")
lib4 = TMP / "lib4"
sn = "eeeeeeeeeee"
n1 = write(lib4 / sn / "meta.json", dict(OLD_META, slug=sn, schema=9, newfield={"x": 1}), mtime=T_OLD)
n2 = write(lib4 / sn / f"{sn}.timeline.json", {"version": 2, "title": "x"}, mtime=T_OLD)
ns = write(TMP / "local4" / "settings.json", {"schema": 5, "library": "X"}, mtime=T_OLD)
b_n1, b_n2, b_ns = snap(n1), snap(n2), snap(ns)
logs = []
rep = M.run(library=lib4, local=TMP / "local4", log=logs.append)
check("newer files reported (meta v9, timeline v2, settings v5), none migrated",
      sorted((k, v) for _, k, v in rep.newer) == [("meta", 9), ("settings", 5), ("timeline", 2)] and not rep.migrated)
check("newer files untouched (bytes + mtime), no backup", snap(n1) == b_n1 and snap(n2) == b_n2 and snap(ns) == b_ns
      and not list(lib4.rglob("*.bak-v*")))
check("notice: song listed as newer", rep.summary()["newer_songs"] == [sn] and not rep.summary()["ok"])
check("logged as read-only", any("newer" in x and "read-only" in x for x in logs))
check("song_is_newer (meta or timeline)", M.song_is_newer(lib4 / sn, sn) and not M.song_is_newer(lib / s1, s1))
try:
    M.write_json("meta", n1, {"slug": sn})
    check("write_json refuses to overwrite a newer file", False)
except M.NewerSchema:
    check("write_json refuses to overwrite a newer file", snap(n1) == b_n1)
check("still readable (is_newer, data intact)", M.is_newer("meta", json.loads(n1.read_text(encoding="utf-8")))
      and json.loads(n1.read_text(encoding="utf-8"))["title"] == "主我神")

# ---------------------------------------------------------------- atomic write / temp files / backups / unreadable
print("== atomic write, temp files, backups, unreadable")
a = write(TMP / "atomic" / "meta.json", OLD_META)
b_a = snap(a)
real_replace = os.replace


def broken_replace(src, dst):
    raise PermissionError("locked (injected)")


os.replace = broken_replace
try:
    M.write_atomic(a, "{}", None)
    check("os.replace failing raises", False)
except PermissionError:
    check("os.replace failing raises", True)
os.replace = real_replace
check("...the old file is intact and no temp file is left", snap(a) == b_a and not list(a.parent.glob("*" + M.TMP_SUFFIX)))
M.write_atomic(a, '{"x": 1}\n')
check("write_atomic replaces the whole file", json.loads(a.read_text(encoding="utf-8")) == {"x": 1})
stale = a.parent / ("meta.json.123" + M.TMP_SUFFIX)
stale.write_text("half", encoding="utf-8")
other = a.parent / "notes.tmp"
other.write_text("user file", encoding="utf-8")
M.clean_temp(a.parent)
check("leftover *.migrate-tmp removed, other files kept", not stale.exists() and other.exists())

bk = write(TMP / "bk" / "settings.json", OLD_SETTINGS)
for v in (1, 2, 3, 4, 5):
    (bk.parent / f"settings.json.bak-v{v}").write_text("{}", encoding="utf-8")
M._make_backup(bk, bk.read_bytes(), 1, keep=3)
check("only the newest 3 backups kept", sorted(p.name for p in M.backups(bk)) == ["settings.json.bak-v3", "settings.json.bak-v4", "settings.json.bak-v5"]
      or [p.name for p in M.backups(bk)] == ["settings.json.bak-v5", "settings.json.bak-v4", "settings.json.bak-v3"],
      str([p.name for p in M.backups(bk)]))

lib5 = TMP / "lib5"
u1 = write(lib5 / "fffffffffff" / "meta.json", '{"slug": "fffff', mtime=T_OLD)
u2 = write(lib5 / "ggggggggggg" / "meta.json", "[1, 2]", mtime=T_OLD)
u3 = write(lib5 / "hhhhhhhhhhh" / "meta.json", dict(OLD_META, schema="2"), mtime=T_OLD)
b_u = [snap(p) for p in (u1, u2, u3)]
rep = M.run(library=lib5, log=quiet)
check("unreadable / non-object / bad version: reported, never rewritten", len(rep.unreadable) == 3
      and [snap(p) for p in (u1, u2, u3)] == b_u and not list(lib5.rglob("*.bak-v*")))


# ---------------------------------------------------------------- cache keys and real library copies
def file_state(song: Path) -> dict:
    """sha256 + mtime of every file of a song except meta.json and its backups (what caches key on)."""
    out = {}
    for p in sorted(song.rglob("*")):
        if p.is_file() and not p.name.startswith("meta.json"):
            out[str(p.relative_to(song))] = (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
    return out


def analysis_fresh(song: Path, slug: str) -> dict:
    """analyze.py's _cache(): a cache counts only when it is newer than its inputs (vocals, lyrics)."""
    work = song / f"{slug}_work"
    deps = [p for p in (work / "vocals.wav", song / f"{slug}.lyrics.txt") if p.exists()]
    out = {}
    for c in sorted(work.glob("*.json")) if work.is_dir() else []:
        out[c.name] = all(d.stat().st_mtime <= c.stat().st_mtime for d in deps)
    return out


def make_analysed_song(lib: Path, slug: str):
    """A synthetic analysed song: audio, lyrics, timeline, exports, _work/ stems and caches (old files first)."""
    d = lib / slug
    t = time.time() - 10 * 86400
    write(d / "meta.json", dict(OLD_META, slug=slug), mtime=t)
    (d / f"{slug}.mp3").write_bytes(os.urandom(4096))
    (d / f"{slug}.lyrics.txt").write_text("[Verse]\n主我神 我讚美你\n", encoding="utf-8")
    write(d / f"{slug}.timeline.json", {"version": 1, "title": "主我神", "bars": [{"start": 0.5}], "lyrics": []}, crlf=False)
    (d / f"{slug}.lrc").write_text("[00:00.50]主我神\n", encoding="utf-8")
    w = d / f"{slug}_work"
    w.mkdir()
    (w / "vocals.wav").write_bytes(os.urandom(2048))
    (w / "no_vocals.wav").write_bytes(os.urandom(2048))
    for p in (d / f"{slug}.mp3", d / f"{slug}.lyrics.txt", w / "vocals.wav", w / "no_vocals.wav"):
        os.utime(p, (t + 10, t + 10))
    write(w / "align.json", {"lyrics": [], "lang": "zh", "_key": "a1b2"}, crlf=False, mtime=t + 100)
    write(w / "chords.json", {"chords": [], "_key": "c3d4"}, crlf=False, mtime=t + 100)
    write(w / "asr.json", {"version": 3, "model": "medium"}, crlf=False, mtime=t + 100)
    (d / f"{slug}_export").mkdir()
    (d / f"{slug}_export" / "pdf-0123456789abcdef0123.pdf").write_bytes(b"%PDF-1.4")


print("== cache keys unchanged (analysed song)")
from karastrum import exporters as EXP  # noqa: E402
import server as SRV  # noqa: E402

lib6 = TMP / "lib6"
make_analysed_song(lib6, "iiiiiiiiiii")
real_songs = []
if REAL_LIB.is_dir():  # read only: copy the small files, placeholders (same mtime) for the big binaries
    for d in sorted(p for p in REAL_LIB.iterdir() if p.is_dir() and not p.name.startswith(".")):
        if not (d / "meta.json").is_file():
            continue
        for src in d.rglob("*"):
            if not src.is_file():
                continue
            dst = lib6 / src.relative_to(REAL_LIB)
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.suffix.lower() in (".json", ".txt", ".lrc", ".ass", ".mst") and src.stat().st_size < (8 << 20):
                shutil.copy2(src, dst)
            else:
                dst.write_bytes(hashlib.sha256(str(src.relative_to(REAL_LIB)).encode()).digest())
                st_ = src.stat()
                os.utime(dst, ns=(st_.st_atime_ns, st_.st_mtime_ns))
        real_songs.append(d.name)
print(f"   (synthetic song + {len(real_songs)} real song(s) copied from {REAL_LIB})")
songs = sorted(p.name for p in lib6.iterdir() if p.is_dir())
before = {s: (file_state(lib6 / s), EXP.load_song(lib6, s).fingerprint() if (lib6 / s / f"{s}.mp3").exists() else None,
              analysis_fresh(lib6 / s, s)) for s in songs}
rep = M.run(library=lib6, log=quiet)
after = {s: (file_state(lib6 / s), EXP.load_song(lib6, s).fingerprint() if (lib6 / s / f"{s}.mp3").exists() else None,
             analysis_fresh(lib6 / s, s)) for s in songs}
check("migration ran on every song (meta.json v1 -> v2)", rep.ok and len(rep.migrated) >= 1
      and all(json.loads((lib6 / s / "meta.json").read_text(encoding="utf-8")).get("schema") == 2 for s in songs), str(rep.summary()))
diff = [s for s in songs if before[s][0] != after[s][0]]
check(f"files the caches key on: sha256 + mtime unchanged ({sum(len(before[s][0]) for s in songs)} files, {len(songs)} songs)",
      not diff, str(diff))
check("export fingerprint unchanged (no export is redone)", all(before[s][1] == after[s][1] for s in songs))
check("analyze.py caches still fresh (no re-analysis)", all(before[s][2] == after[s][2] for s in songs)
      and all(all(v.values()) for v in [before["iiiiiiiiiii"][2]]), str(before["iiiiiiiiiii"][2]))
check("meta.json mtime kept too", all((lib6 / s / "meta.json").stat().st_mtime_ns == (lib6 / s / "meta.json.bak-v1").stat().st_mtime_ns
                                       for s in songs if (lib6 / s / "meta.json.bak-v1").exists()))

print("== real library copies still load")
SRV.LIBRARY = lib6
loaded = []
for s in songs:
    try:
        m = SRV.read_meta(lib6 / s)
        song = EXP.load_song(lib6, s) if (lib6 / s / f"{s}.mp3").exists() else None
        ok = m.get("schema") == 2 and (song is None or bool(song.title))
        tlp = lib6 / s / f"{s}.timeline.json"
        if tlp.exists():
            ok = ok and M.state_of("timeline", json.loads(tlp.read_text(encoding="utf-8"))) == "current"
        loaded.append(ok)
    except Exception as e:  # noqa: BLE001
        loaded.append(False)
        print("   ", s, repr(e))
check(f"every song loads after the migration ({len(songs)}: read_meta, export Song, timeline current)", all(loaded))
lst = SRV.library_list()
check("library list works, nothing flagged read-only", len(lst) == len([s for s in songs if (lib6 / s / f"{s}.mp3").exists()])
      and not any(e["newer_schema"] for e in lst))

# ---------------------------------------------------------------- server: read-only songs, write_meta
print("== server: read-only song, write_meta")
SRV.LIBRARY = lib4
(lib4 / sn / f"{sn}.mp3").write_bytes(b"ID3")
try:
    SRV.write_meta(lib4 / sn, {"slug": sn})
    check("write_meta on a newer meta.json -> 409", False)
except SRV.HttpError as e:
    check("write_meta on a newer meta.json -> 409, untouched", e.code == 409 and snap(n1) == b_n1)
for name, fn in (("title", lambda: SRV.set_title(sn, {"title": "新歌名"})),
                 ("timeline", lambda: SRV.set_timeline(sn, {"timeline": {"version": 1}}))):
    try:
        fn()
        check(f"POST /api/song/<slug>/{name} on a newer song -> 409", False)
    except SRV.HttpError as e:
        check(f"POST /api/song/<slug>/{name} on a newer song -> 409 with the update message",
              e.code == 409 and "較新版本" in str(e) and snap(n1) == b_n1 and snap(n2) == b_n2)
v = SRV.song_view(sn)
check("GET /api/song: newer_schema true, data still shown", v["newer_schema"] is True and v["title"] == "主我神")
fresh = TMP / "lib7" / "jjjjjjjjjjj"
fresh.mkdir(parents=True)
SRV.write_meta(fresh, {"slug": "jjjjjjjjjjj", "title": "新"})
check("write_meta stamps new files with the current schema (no migration needed later)",
      json.loads((fresh / "meta.json").read_text(encoding="utf-8")) == {"slug": "jjjjjjjjjjj", "title": "新", "schema": 2}
      and not list(fresh.glob("*" + M.TMP_SUFFIX)))
check("read_meta of a v1 file: current schema in memory, file untouched",
      SRV.read_meta(lib3.parent / "lib2" / "ccccccccccc") == dict(OLD_META, schema=2) and snap(f3) == b_f3)

# ---------------------------------------------------------------- CLI and server start
print("== tools/migrate.py and server start")
lib8 = TMP / "lib8"
write(lib8 / "kkkkkkkkkkk" / "meta.json", OLD_META)
env = dict(os.environ, PYTHONIOENCODING="utf-8")


def cli(*a):
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "migrate.py"), *a], capture_output=True, text=True,
                       encoding="utf-8", env=env, timeout=60)
    return r.returncode, r.stdout + r.stderr


code, out = cli("--check", "--library", str(lib8), "--no-settings")
check("--check: outdated -> exit 1, nothing written", code == 1 and "outdated" in out
      and "schema" not in (lib8 / "kkkkkkkkkkk" / "meta.json").read_text(encoding="utf-8"), out[-300:])
code, out = cli("--apply", "--library", str(lib8), "--no-settings")
check("--apply: exit 0, migrated", code == 0 and "1 migrated" in out, out[-300:])
code, out = cli("--check", "--library", str(lib8), "--no-settings")
check("--check after --apply: exit 0", code == 0, out[-300:])
code, out = cli("--check", "--library", str(lib4), "--no-settings")
check("--check with a newer file: exit 2, NEWER listed", code == 2 and "NEWER" in out, out[-300:])
code, out = cli("--apply", "--library", str(lib4), "--no-settings")
check("--apply never touches a newer file", code == 2 and snap(n1) == b_n1)
code, out = cli()
check("no mode -> usage error", code == 2 and "--check" in out)

# server start migrates its library (and reports it)
lib9 = TMP / "lib9"
write(lib9 / "lllllllllll" / "meta.json", OLD_META)
(lib9 / "lllllllllll" / "lllllllllll.mp3").write_bytes(b"ID3")
SRV.LIBRARY = lib9
SRV.run_migrations()
check("server start: library migrated, summary for GET /api/migrations",
      json.loads((lib9 / "lllllllllll" / "meta.json").read_text(encoding="utf-8")).get("schema") == 2
      and SRV.MIGRATION["summary"]["migrated"] == 1 and SRV.MIGRATION["summary"]["ok"])
check("development checkout: settings.json is not part of the server's run (unused there)",
      not (Path(os.environ["KARASTRUM_LOCAL"]) / "settings.json").exists())

shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{len(fails)} failure(s)" if fails else "\nALL PASS")
sys.exit(1 if fails else 0)
