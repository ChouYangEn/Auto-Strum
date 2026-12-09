"""Unit tests of the export framework (no server, no browser, no models; a few seconds).

    python tests/export_test.py [DIR ...] [-v]

DIR: folders with analysis outputs (<stem>.timeline.json next to the .mst / .lrc / .ass that
analyze.py wrote, e.g. tests/out, tests/out_en, library/<slug>); default: tests/out*, library/*.
Checks:
  - chord placement unchanged: sheet.place_chords written in the pre-v2 .mst layout against a frozen copy
    of the pre-refactor build_mst on every timeline found + 400 random timelines; build_mst / build_lrc /
    build_ass against the files analyze.py wrote (.mst only when it is v2; the v2 rules: tests/mst_unit.py)
  - sheet: chord / key transposition, Voicing, transform_timeline, place_chords invariants, lyric blocks
  - registry: discovery, option schema + validation, describe(), presets, file names, Content-Disposition
  - every core format (mst, mp3, txt, lrc, ass, timeline) incl. availability on unanalysed songs
  - background jobs: cache, cancel, temp-file cleanup, ctx.run kill, ZIP (names, dedup), cache pruning
  - paths (dev / installed / overrides), timeline upload validation
Each export track adds its own section at the end (one function + one line in SECTIONS).
"""
from __future__ import annotations

import json
import os
import random
import shutil
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from autostrum import exporters as X  # noqa: E402
from autostrum import paths, sheet  # noqa: E402
from autostrum.export import build_ass, build_lrc, build_mst, write_ass, write_lrc  # noqa: E402

VERBOSE = "-v" in sys.argv
fails: list[str] = []


def check(name, cond, detail=""):
    if VERBOSE or not cond:
        print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)
    if not cond:
        fails.append(name)
    return cond


def raises(fn, exc=Exception, match=None):
    try:
        fn()
    except exc as e:  # noqa: BLE001
        return match is None or match in str(e)
    return False


# ------------------------------------------------------------------ frozen pre-refactor build_mst (commit 6f03615)
def legacy_chord_events(bars):
    ev, last = [], None
    for bar in bars:
        for ch in bar.get("chord_changes") or [{"at_beat": 0, "chord": bar.get("chord", "N")}]:
            ab = min(int(ch.get("at_beat", 0)), len(bar["beats"]) - 1)
            t = bar["beats"][ab]
            c = ch["chord"]
            if c in ("N", "", None):
                last = None
                continue
            if c != last:
                ev.append((t, c))
                last = c
    return ev


def legacy_build_mst(tl: dict) -> str:
    bars = tl["bars"]
    ts = tl.get("time_signature", 4)
    beat = 60.0 / max(30.0, float(tl.get("tempo", 90)))
    tol = 0.6 * beat
    bar_len = beat * ts
    head = [f"title: {tl.get('title', '')}", f"key: {tl.get('key', '')}", f"time: {ts}/4",
            f"tempo: {int(round(tl.get('tempo', 90)))}", f"capo: {tl.get('capo', 0)}",
            f"strum: {tl.get('strum', 'D-DU-UDU')}", ""]
    lines = [l for l in tl["lyrics"] if l["words"]]
    events = legacy_chord_events(bars)
    inline = [[] for _ in lines]
    pre = [[] for _ in lines]
    post = []
    gaps = {}
    for t, c in events:
        i = next((k for k, l in enumerate(lines)
                  if l["words"][0]["start"] - tol <= t <= l["words"][-1]["end"] + tol), None)
        if i is not None:
            w = lines[i]["words"]
            k = next((j for j, x in enumerate(w) if x["start"] >= t - tol), len(w))
            inline[i].append((k, c))
            continue
        g = next((k for k, l in enumerate(lines) if l["words"][0]["start"] > t), len(lines))
        gaps.setdefault(g, []).append((t, c))
    for g, evs in gaps.items():
        ns = lines[g]["words"][0]["start"] if g < len(lines) else None
        pe = lines[g - 1]["words"][-1]["end"] if g > 0 else None
        has_start = any(k == 0 for k, _ in inline[g]) if g < len(lines) else True
        if ns is not None and not has_start and ns - evs[-1][0] <= bar_len + tol:
            inline[g].insert(0, (0, evs[-1][1]))
            evs = evs[:-1]
        for t, c in evs:
            if pe is not None and t - pe <= bar_len:
                inline[g - 1].append((len(lines[g - 1]["words"]), c))
            elif g < len(lines):
                pre[g].append(c)
            else:
                post.append(c)

    def chord_line(cs):
        return [" ".join(f"[{c}]" for c in cs[k:k + 8]) for k in range(0, len(cs), 8)]

    body, section = [], None
    for i, ln in enumerate(lines):
        if pre[i]:
            body.append("[Intro]" if i == 0 else "[Interlude]")
            body += chord_line(pre[i])
            section = None
        sec = ln.get("section")
        if sec and sec != section:
            if body and body[-1] != "":
                body.append("")
            body.append(f"[{sec}]")
            section = sec
        w = ln["words"]
        ins = {}
        for k, c in inline[i]:
            ins.setdefault(k, []).append(c)
        s = ""
        for j, x in enumerate(w):
            for c in ins.get(j, []):
                s += f"[{c}]"
            s += x["text"]
        if len(w) in ins:
            s += " " + "".join(f"[{c}]" for c in ins[len(w)])
        body.append(s)
    if post:
        body += ["", "[Outro]"] + chord_line(post)
    return "\n".join(head + body) + "\n"


def v1_mst(tl: dict) -> str:
    """The pre-v2 .mst layout (header + [Intro] chord rows / lyric rows) from sheet.place_chords: what
    build_mst wrote before the MuSheefect v2 format, kept to check that chord placement did not change."""
    ts = tl.get("time_signature", 4)
    head = [f"title: {tl.get('title', '')}", f"key: {tl.get('key', '')}", f"time: {ts}/4",
            f"tempo: {int(round(tl.get('tempo', 90)))}", f"capo: {tl.get('capo', 0)}",
            f"strum: {tl.get('strum', 'D-DU-UDU')}", ""]
    body = []
    for g in sheet.place_chords(tl)["groups"]:
        if g["kind"] == "inst":
            body += ["", "[Outro]"] if g["mst"] == "Outro" else [f"[{g['mst']}]"]
            body += [" ".join(f"[{c}]" for c, _ in row) for row in sheet.chord_rows(g["chords"])]
            continue
        if g["header"]:
            if body and body[-1] != "":
                body.append("")
            body.append(f"[{g['name']}]")
        for r in g["rows"]:
            s = "".join("".join(f"[{c}]" for c, _ in tk["chords"]) + tk["text"] for tk in r["tokens"])
            if r["tail"]:
                s += " " + "".join(f"[{c}]" for c, _ in r["tail"])
            body.append(s)
    return "\n".join(head + body) + "\n"


# ------------------------------------------------------------------ synthetic timelines
CHORDS = ["C", "G", "Am", "F", "D", "Em", "G/B", "D/F#", "A7", "Bm7", "Csus4", "Dsus2", "Fmaj7", "E", "Bb", "N", "N"]
SEC_NAMES = ["Verse", "Chorus", "Bridge", None, "Verse", "Chorus"]


def random_timeline(seed: int) -> dict:
    r = random.Random(seed)
    tempo = r.uniform(55, 150)
    ts = r.choice([3, 4, 4, 4, 6])
    beat = 60.0 / tempo
    n_bars = r.randint(1, 40)
    t, bars = r.uniform(0, 4), []
    for i in range(n_bars):
        nb = ts if r.random() > 0.1 else r.randint(1, ts)
        beats = [round(t + k * beat * r.uniform(0.95, 1.05), 3) for k in range(nb)]
        c = r.choice(CHORDS)
        ch = [{"at_beat": 0, "chord": c}]
        if r.random() < 0.3 and nb > 2:
            ch.append({"at_beat": r.randint(1, nb + 1), "chord": r.choice(CHORDS)})
        bar = {"index": i, "start": beats[0], "end": round(t + nb * beat, 3), "beats": beats, "chord": c}
        if r.random() < 0.9:
            bar["chord_changes"] = ch
        bars.append(bar)
        t += nb * beat
    dur = t + r.uniform(0, 5)
    lyrics, lt, sec = [], r.uniform(0, 8), None
    for i in range(r.randint(0, 14)):
        if r.random() < 0.3:
            sec = r.choice(SEC_NAMES)
        n = r.randint(0, 9)
        words = []
        for k in range(n):
            words.append({"text": r.choice("主我神愛你恩典平安喜樂光") + (" " if r.random() < 0.1 else ""),
                          "start": round(lt, 3), "end": round(lt + r.uniform(0.1, 0.6), 3)})
            lt += r.uniform(0.15, 0.7)
        lyrics.append({"line": "".join(w["text"] for w in words), "section": sec, "words": words})
        lt += r.uniform(0, 3 * beat * ts)
    return {"title": f"隨機 {seed}", "key": r.choice(["C", "G", "D", "Am", "Bb", "F#m", ""]), "duration": round(dur, 3),
            "time_signature": ts, "tempo": round(tempo, 1), "capo": 0, "strum": "D-DU-UDU", "bars": bars, "lyrics": lyrics}


def found_timelines(dirs) -> list[Path]:
    out = []
    for d in dirs:
        d = Path(d)
        if d.is_dir():
            out += sorted(d.glob("*.timeline.json"))
            out += sorted(d.glob("*/*.timeline.json"))
    return [p for p in out if not p.name.endswith(".orig.json")]


# ------------------------------------------------------------------ sections
def sec_build_mst_unchanged(dirs):
    files = found_timelines(dirs)
    for p in files:
        tl = json.loads(p.read_text(encoding="utf-8"))
        check(f"chord placement == pre-refactor: {p.parent.name}/{p.name}", v1_mst(tl) == legacy_build_mst(tl))
        stem = p.name[: -len(".timeline.json")]
        for ext, fn in ((".mst", build_mst), (".lrc", build_lrc), (".ass", build_ass)):
            f = p.with_name(stem + ext)
            # only files written by the same analysis run (a later hand-edited timeline would differ)
            # (a .mst from before the v2 format is the old layout: skipped)
            if f.exists() and abs(f.stat().st_mtime - p.stat().st_mtime) < 120 \
                    and (ext != ".mst" or f.read_text(encoding="utf-8-sig").startswith("mst: 2\n")):
                check(f"{ext} == file analyze.py wrote: {p.parent.name}/{f.name}",
                      fn(tl) == f.read_text(encoding="utf-8-sig"))
    print(f"  {len(files)} real timelines")
    bad = [s for s in range(400) if v1_mst(random_timeline(s)) != legacy_build_mst(random_timeline(s))]
    check("chord placement == pre-refactor on 400 random timelines", not bad, f"seeds {bad[:5]}")
    tmp = Path(tempfile.mkdtemp(prefix="autostrum_exp_"))
    try:
        seed = 7
        tl = random_timeline(seed)
        while not any(l["words"] for l in tl["lyrics"]):
            seed += 1
            tl = random_timeline(seed)
        write_lrc(tmp / "a.lrc", tl)
        write_ass(tmp / "a.ass", tl)
        check("write_lrc writes build_lrc", (tmp / "a.lrc").read_text(encoding="utf-8") == build_lrc(tl))
        raw = (tmp / "a.ass").read_bytes()
        check("write_ass writes build_ass with a BOM", raw.startswith(b"\xef\xbb\xbf")
              and (tmp / "a.ass").read_text(encoding="utf-8-sig") == build_ass(tl))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def sec_sheet():
    T = sheet.transpose_chord
    for args, want in ((("C", 2, "D"), "D"), (("D/F#", 2, "E"), "E/G#"), (("Bm7", 1, "C"), "Cm7"), (("G", -2, "F"), "F"),
                       (("A#", 0, "Bb"), "Bb"), (("Cadd9", 0, "C"), "C"), (("Dsus", 0, "D"), "Dsus4"), (("Em7b5", 0, "G"), "Em7"),
                       (("N", 3, "C"), "N.C."), (("X", 3, "C"), "N.C."), (("C/C", 0, "C"), "C"), (("Hm", 0, "C"), "N.C.")):
        check(f"transpose_chord{args} == {want}", T(*args) == want, T(*args))
    for args, want in ((("C", 2), "D"), (("C", 1), "Db"), (("Am", 3), "Cm"), (("F#m", 0), "F#m"), (("Bbm7", 0), "Bbm"),
                       (("", 2), ""), (("zz", 1), "zz"), (("E", -11), "F")):
        check(f"transpose_key{args} == {want}", sheet.transpose_key(*args) == want)
    v = sheet.Voicing("D", 2, 3, "shape")
    check("Voicing: actual E, shape Db, written Db", (v.actual_key, v.shape_key, v.written_key) == ("E", "Db", "Db"))
    check("Voicing: chord shape = transpose(c, t-capo)", v.chord("D") == "Db" and v.chord("Bm7") == "Bbm7")
    va = sheet.Voicing("D", 2, 3, "actual")
    check("Voicing actual: chord transposed only, written key E", va.chord("D") == "E" and va.written_key == "E")
    check("Voicing describe", "Capo 3" in v.describe() and "原調 D" in v.describe(), v.describe())
    tl = random_timeline(3)
    check("transform_timeline: unchanged voicing -> same object", sheet.transform_timeline(tl, sheet.Voicing("C")) is tl)
    t2 = sheet.transform_timeline(tl, sheet.Voicing(tl["key"] or "C", 0, 2, "actual"))
    check("capo only, actual: chords unchanged, capo header set",
          [b.get("chord") for b in t2["bars"]] == [b.get("chord") for b in tl["bars"]] and t2["capo"] == 2)
    t3 = sheet.transform_timeline(tl, sheet.Voicing("C", 2))
    check("transpose does not modify the input", tl["bars"][0]["chord"] in CHORDS)
    check("transpose +2 maps every chord", all(b.get("chord") in ("N",) or b["chord"] == sheet.transpose_chord(b0["chord"], 2, "D")
                                               for b, b0 in zip(t3["bars"], tl["bars"])))
    # place_chords invariants on random timelines
    bad = []
    for s in range(150):
        tl = random_timeline(s)
        sh = sheet.place_chords(tl)
        ev = sheet.chord_events(tl["bars"])
        placed = []
        for g in sh["groups"]:
            if g["kind"] == "inst":
                placed += g["chords"]
            else:
                for r in g["rows"]:
                    if r["text"] != "".join(t["text"] for t in r["tokens"]):
                        bad.append((s, "text"))
                    for tk in r["tokens"]:
                        placed += tk["chords"]
                    placed += r["tail"]
        if sorted(placed, key=lambda x: (x[1], x[0])) != sorted([(c, t) for t, c in ev], key=lambda x: (x[1], x[0])):
            bad.append((s, "events"))
    check("place_chords: every chord event placed exactly once, row text = words", not bad, bad[:5])
    lines = sheet.lyric_lines_from_text("[Verse]\n一\n二\n\n【副歌】\n三\n[Verse]\n四\n[副歌]\n三\n無段落？\n")
    check("lyrics.txt parsing: sections + text", [(l["section"], l["text"]) for l in lines] ==
          [("Verse", "一"), ("Verse", "二"), ("副歌", "三"), ("Verse", "四"), ("副歌", "三"), ("副歌", "無段落？")])
    bl = sheet.lyric_blocks(sheet.lyric_lines_from_text("[Verse]\n一\n[Chorus]\n三\n[Verse]\n四\n[Chorus]\n三\n[Bridge]\n五"))
    check("lyric_blocks: labels number different contents, repeats share label/id",
          [(b["label"], b["id"], b["repeat"]) for b in bl] ==
          [("Verse 1", "v1", False), ("Chorus", "c1", False), ("Verse 2", "v2", False), ("Chorus", "c1", True), ("Bridge", "b1", False)],
          [(b["label"], b["id"], b["repeat"]) for b in bl])
    check("section_kind", [sheet.section_kind(n) for n in ("Verse 2", "Pre-Chorus", "副歌", "Bridge", "Intro", "Outro", "Tag", "Song", None)]
          == ["v", "p", "c", "b", "i", "e", "e", "o", "v"])


def make_lib(tmp: Path, tl: dict | None = None) -> Path:
    lib = tmp / "library"
    lib.mkdir()

    def song(slug, timeline=None, lyrics=None, meta=None):
        d = lib / slug
        d.mkdir()
        (d / f"{slug}.mp3").write_bytes(b"ID3" + bytes(2000))
        if timeline is not None:
            (d / f"{slug}.timeline.json").write_text(json.dumps(timeline, ensure_ascii=False), encoding="utf-8")
        if lyrics is not None:
            (d / f"{slug}.lyrics.txt").write_text(lyrics, encoding="utf-8")
        (d / "meta.json").write_text(json.dumps(dict({"slug": slug, "title": f"歌 {slug}", "duration": 60}, **(meta or {})),
                                                ensure_ascii=False), encoding="utf-8")

    song("a", tl or sample_timeline(), "[Verse]\n清晨的風吹過山岡\n")
    song("un", None, "[Verse]\n第一句\n第二句\n[Chorus]\n副歌\n")
    song("bare")
    return lib


def sample_timeline() -> dict:
    p = ROOT / "tests" / "out" / "test_song.timeline.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    for s in range(1000):
        tl = random_timeline(s)
        if sum(1 for l in tl["lyrics"] if l["words"]) >= 3 and len(tl["bars"]) > 8 and tl["key"]:
            return tl
    raise RuntimeError("no sample timeline")


def sec_registry(lib: Path):
    ids = [e.id for e in X.all_exporters()]
    for fid in ("mst", "mp3", "txt", "lrc", "ass", "timeline"):
        check(f"core format registered: {fid}", fid in ids)
    check("format ids unique", len(ids) == len(set(ids)))
    check("no exporter module failed to load", not X.broken_modules(), str(list(X.broken_modules())))
    check("bad exporter id rejected", raises(lambda: X.Exporter(id="Bad Id", group="sheet", label="x", ext="x", build=print), ValueError))
    check("reserved id 'zip' rejected", raises(lambda: X.Exporter(id="zip", group="sheet", label="x", ext="x", build=print), ValueError))
    check("unknown group rejected", raises(lambda: X.Exporter(id="q", group="video", label="x", ext="x", build=print), ValueError))
    check("option default must be a choice", raises(lambda: X.Option("a", "A", "choice", "z", choices=[("x", "X")]), ValueError))
    # option parsing
    o = X.Option("n", "N", "choice", 0, choices=[(0, "0"), (2, "2"), {"value": 4, "label": "4", "disabled": "不行"}])
    check("choice: '2' -> 2", o.parse("2") == 2 and o.parse(2) == 2 and o.parse(None) == 0)
    check("choice: disabled value refused with its reason", raises(lambda: o.parse("4"), ValueError, "不行"))
    check("choice: unknown value refused", raises(lambda: o.parse("3"), ValueError) and raises(lambda: o.parse(True), ValueError))
    b = X.Option("b", "B", "bool", True)
    check("bool parsing", [b.parse(x) for x in ("1", "0", "true", "false", True, False)] == [True, False, True, False, True, False]
          and raises(lambda: b.parse("maybe"), ValueError))
    t = X.key_options()[0]
    check("transpose: -11..11 ints only", t.parse("-11") == -11 and t.parse("+3") == 3 and raises(lambda: t.parse("12"), ValueError)
          and raises(lambda: t.parse("1.5"), ValueError) and raises(lambda: t.parse(" "), ValueError))
    tx = X.Option("f", "F", "text", "", maxlen=10)
    check("text: control chars removed, length capped", tx.parse("a\nb\x00c" + "x" * 20) == "a b c" + "x" * 5
          and raises(lambda: tx.parse(5), ValueError))
    song = X.load_song(lib, "a")
    mst = X.get("mst")
    check("parse_options: defaults", X.parse_options(mst, song, {}) == {"transpose": 0, "capo": 0, "chords": "shape"})
    check("parse_options: unknown parameter -> ValueError", raises(lambda: X.parse_options(mst, song, {"zz": "1"}), ValueError, "zz"))
    check("parse_options: out of range -> ValueError", raises(lambda: X.parse_options(mst, song, {"capo": "12"}), ValueError)
          and raises(lambda: X.parse_options(mst, song, {"capo": "-1"}), ValueError))
    check("parse_options: capo up to 11 (shape E over a high key, docs/transpose-capo.md)",
          X.parse_options(mst, song, {"capo": "11"})["capo"] == 11 and X.parse_options(mst, song, {"capo": "10"})["capo"] == 10)
    check("load_song: bad slug / missing song", raises(lambda: X.load_song(lib, "../a"), ValueError)
          and raises(lambda: X.load_song(lib, "nope"), X.SongNotFound))
    d = X.describe(song)
    json.dumps(d)
    check("describe: song + groups + formats", d["song"]["slug"] == "a" and [g["id"] for g in d["groups"]] == ["sheet", "media", "lyrics"]
          and {f["id"] for f in d["formats"]} >= {"mst", "mp3", "txt", "lrc", "ass", "timeline"})
    f = next(f for f in d["formats"] if f["id"] == "mst")
    check("describe: format fields", all(k in f for k in ("group", "label", "desc", "ext", "mode", "preview", "available", "reason",
                                                          "reason_kind", "install", "options", "filename", "advanced", "zip")))
    check("describe: option schema", [o["id"] for o in f["options"]] == ["transpose", "capo", "chords"]
          and f["options"][2]["when"] == {"id": "capo", "ne": 0} and f["options"][0]["persist"] is False)
    reg = {e.id for e in X.all_exporters()}
    check("presets: only those whose formats all exist", all(all(i["format"] in reg for i in p["items"]) for p in d["presets"])
          and any(p["id"] == "sing" for p in d["presets"]))
    un = X.describe(X.load_song(lib, "un"))
    av = {f["id"]: (f["available"], f["reason_kind"]) for f in un["formats"]}
    check("unanalysed: timeline formats unavailable (analysis), txt + mp3 available",
          all(av[k] == (False, "analysis") for k in ("mst", "lrc", "ass", "timeline")) and av["txt"] == (True, None)
          and av["mp3"] == (True, None))
    bare = {f["id"]: f for f in X.describe(X.load_song(lib, "bare"))["formats"]}
    check("no lyrics: txt unavailable (lyrics)", bare["txt"]["reason_kind"] == "lyrics" and bare["mp3"]["available"])
    # a format that needs a missing module
    e = X.Exporter(id="zz-test-pptx", group="lyrics", label="Z", ext="pptx", requires=("no_such_module_xyz",), build=lambda s, o, c: b"")
    X.register(e)
    try:
        a = X.availability(e, song)
        check("missing module -> component + install hint", a and a["kind"] == "component" and "pip install" in (a["install"] or ""), a)
    finally:
        X.unregister(e.id)
    # file names
    check("safe_filename: forbidden characters", X.safe_filename('a<b>:c"/d\\e|f?g*h.txt') == "a b c d e f g h.txt")
    check("safe_filename: reserved names, trailing dots", X.safe_filename("CON.txt") == "_CON.txt" and X.safe_filename("x. .mst") == "x.mst")
    check("safe_filename: length", len(X.safe_filename("長" * 400 + ".mst")) == 150 and X.safe_filename("長" * 400 + ".mst").endswith(".mst"))
    cd = X.content_disposition("主我神 - 歌譜 (G, Capo 2).pdf")
    from urllib.parse import unquote

    check("Content-Disposition: ASCII fallback + RFC 5987 UTF-8 name",
          cd.startswith('attachment; filename="') and unquote(cd.split("filename*=UTF-8''", 1)[1]) == "主我神 - 歌譜 (G, Capo 2).pdf"
          and all(ord(ch) < 128 for ch in cd), cd)
    v = X.parse_options(mst, song, {"transpose": "2", "capo": "3"})
    key = song.key
    want = f"歌 a - 歌譜 ({sheet.transpose_key(key, 2)}, Capo 3).mst" if key else "歌 a - 歌譜.mst"
    check("filename_for: <title> - <kind> (<key>, Capo n)", X.filename_for(mst, song, v) == want, X.filename_for(mst, song, v))


def sec_formats(lib: Path):
    song = X.load_song(lib, "a")
    tl = song.timeline()
    P = lambda fid, **o: X.produce(X.get(fid), song, X.parse_options(X.get(fid), song, o))  # noqa: E731
    out = P("mst")
    check("mst default == build_mst(timeline) (== what analyze.py writes)", out.data.decode("utf-8") == build_mst(tl)
          and v1_mst(tl) == legacy_build_mst(tl))
    check("mst: mime + filename", out.mime.startswith("text/plain") and out.filename.endswith(".mst"))
    up = P("mst", transpose="2").data.decode()
    check("mst +2: key header transposed", f"key: {sheet.transpose_key(tl['key'] or 'C', 2)}" in up and "capo: 0" in up)
    sh = P("mst", transpose="0", capo="3").data.decode()
    ac = P("mst", transpose="0", capo="3", chords="actual").data.decode()
    sk = sheet.transpose_key(sheet.transpose_key(tl["key"] or "C", 0), -3)
    check("mst capo 3 shape: key = shape key, capo: 3", f"key: {sk}" in sh and "capo: 3" in sh)
    first = next((c for t, c in sheet.chord_events(tl["bars"])), None)
    if first:
        check("mst capo 3 shape vs actual chords", f"[{sheet.transpose_chord(first, -3, sk)}]" in sh and f"[{first}]" in ac)
    p = X.make_preview(X.get("mst"), song, X.parse_options(X.get("mst"), song, {"transpose": "2"}))
    check("mst preview: text == file, info names the key", p["type"] == "text" and p["text"] == up and "Key" in p["info"])
    lrc_w, lrc_l = P("lrc").data.decode(), P("lrc", words="0").data.decode()
    check("lrc: words on = build_lrc; off = one stamp per line", lrc_w == build_lrc(tl) and "<" not in lrc_l.split("\n", 3)[3])
    a = P("ass").data
    check("ass: BOM + build_ass", a.startswith(b"\xef\xbb\xbf") and a[3:].decode() == build_ass(tl))
    lines = [l["text"] for l in sheet.lyric_lines_from_timeline(tl)]
    t_plain = P("txt", labels="0").data.decode()
    check("txt (no labels): the sung lines in order, blank lines between sections",
          [x for x in t_plain.splitlines() if x] == lines)
    t4 = P("txt", labels="1", per_page="2").data.decode()
    check("txt per_page 2: at most 2 lines per page", all(len([x for x in blk.splitlines() if not x.startswith("[")]) <= 2
                                                          for blk in t4.strip().split("\n\n")))
    un = X.load_song(lib, "un")
    tu = X.produce(X.get("txt"), un, {"labels": True, "per_page": 0}).data.decode()
    check("txt from lyrics.txt when not analysed", tu == "[Verse]\n第一句\n第二句\n\n[Chorus]\n副歌\n", tu)
    check("unanalysed: mst refused with ExportUnavailable", raises(lambda: X.produce(X.get("mst"), un, {"transpose": 0, "capo": 0, "chords": "shape"}),
                                                                   X.ExportUnavailable, "分析"))
    tj = json.loads(P("timeline").data.decode())
    check("timeline.json: the stored timeline (original title, original key)", tj == tl)
    check("timeline file name", P("timeline").filename == "歌 a.timeline.json")
    m = P("mp3")
    check("mp3: the library file, audio preview", m.path == song.audio_path and X.make_preview(X.get("mp3"), song, {})["type"] == "audio"
          and X.preview_file(X.get("mp3"), song, {})[0] == song.audio_path)
    # user title replaces the analysis title inside the files and in the names
    meta = json.loads((song.dir / "meta.json").read_text(encoding="utf-8"))
    (song.dir / "meta.json").write_text(json.dumps(dict(meta, display_title="主我神"), ensure_ascii=False), encoding="utf-8")
    s2 = X.load_song(lib, "a")
    o2 = X.produce(X.get("mst"), s2, {"transpose": 0, "capo": 0, "chords": "shape"})
    check("display title: in file names and headers", o2.filename.startswith("主我神 - 歌譜") and "title: 主我神" in o2.data.decode()
          and X.produce(X.get("lrc"), s2, {"words": True}).data.decode().startswith("[ti:主我神]"))
    (song.dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


def sec_jobs(lib: Path):
    song = X.load_song(lib, "a")
    calls = {"n": 0}

    def build(s, o, ctx):
        calls["n"] += 1
        ctx.progress(0.5, "半途")
        p = ctx.temp(".bin")
        p.write_bytes(("job " + str(o["n"])).encode())
        return p

    def slow(s, o, ctx):
        p = ctx.temp(".bin")
        p.write_bytes(b"partial")
        for _ in range(100):
            ctx.check()
            time.sleep(0.02)
        return p

    jx = X.Exporter(id="zz-job", group="sheet", label="Job", ext="bin", mode="job", kind="測試",
                    options=[X.Option("n", "N", "int", 1, min=1, max=5)], build=build)
    sx = X.Exporter(id="zz-slow", group="sheet", label="Slow", ext="bin", mode="job", build=slow)
    X.register(jx)
    X.register(sx)
    try:
        prog, logs = [], []
        ctx = X.ExportContext(on_progress=prog.append, on_log=logs.append)
        o1 = X.export_to_file(jx, song, {"n": 2}, ctx)
        check("job: file in the song's export cache", o1.path.parent == song.cache_dir and o1.path.read_bytes() == b"job 2")
        check("job: progress + log reported", prog and max(prog) == 1.0 and "半途" in logs)
        o2 = X.export_to_file(jx, song, {"n": 2}, X.ExportContext())
        check("job: same options -> cache hit (not rebuilt)", o2.path == o1.path and calls["n"] == 1)
        X.export_to_file(jx, song, {"n": 3}, X.ExportContext())
        check("job: other options -> rebuilt", calls["n"] == 2)
        check("job: no temp files left", not list(song.cache_dir.glob(".tmp-*")))
        flag = {"c": False}
        threading.Timer(0.3, lambda: flag.update(c=True)).start()
        check("job: cancel raises ExportCancelled", raises(lambda: X.export_to_file(sx, song, {}, X.ExportContext(is_cancelled=lambda: flag["c"])),
                                                         X.ExportCancelled))
        check("job: cancelled -> partial file removed, nothing cached", not list(song.cache_dir.glob(".tmp-*"))
              and not list(song.cache_dir.glob("zz-slow-*")))
        flag2 = {"c": False}
        ctx2 = X.ExportContext(is_cancelled=lambda: flag2["c"])
        threading.Timer(0.5, lambda: flag2.update(c=True)).start()
        t0 = time.time()
        check("ctx.run: a running program is killed on cancel", raises(lambda: ctx2.run([sys.executable, "-c", "import time; time.sleep(30)"]),
                                                                       X.ExportCancelled) and time.time() - t0 < 10)
        lines = []
        rc = X.ExportContext().run([sys.executable, "-c", "print('hello'); print('世界')"], on_line=lines.append,
                                   env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        check("ctx.run: output lines + exit code", rc == 0 and lines == ["hello", "世界"], lines)
        check("ctx.run: timeout", raises(lambda: X.ExportContext().run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=1),
                                         X.ExportError, "逾時"))
        # ZIP
        items = X.parse_zip_items(song, [{"format": "mst"}, {"format": "mst", "options": {"transpose": 2}},
                                         {"format": "lrc"}, {"format": "mp3"}, {"format": "zz-job", "options": {"n": 4}},
                                         {"format": "lrc"}])
        check("zip items: duplicates dropped", len(items) == 5)
        zo = X.export_zip(song, items, X.ExportContext())
        with zipfile.ZipFile(zo.path) as z:
            names = z.namelist()
            mst0 = z.read([n for n in names if n.endswith(".mst")][0]).decode()
        check("zip: one file per item, unique UTF-8 names", len(names) == 5 and len(set(names)) == 5
              and all(n.startswith("歌 a - ") for n in names), names)
        check("zip: contents = the single exports", mst0 in (build_mst(song.timeline()), X.produce(X.get("mst"), song, X.parse_options(X.get("mst"), song, {"transpose": "2"})).data.decode()))
        check("zip: file name", zo.filename == "歌 a - 匯出.zip")
        check("zip: refused items", raises(lambda: X.parse_zip_items(song, []), ValueError)
              and raises(lambda: X.parse_zip_items(song, [{"format": "nope"}]), ValueError)
              and raises(lambda: X.parse_zip_items(song, [{"format": "mst", "options": {"capo": 99}}]), ValueError)
              and raises(lambda: X.parse_zip_items(X.load_song(lib, "un"), [{"format": "lrc"}]), X.ExportUnavailable)
              and raises(lambda: X.parse_zip_items(song, [{"format": "lrc"}] * 21), ValueError))
        for i in range(30):
            (song.cache_dir / f"old-{i}.bin").write_bytes(b"x")
            os.utime(song.cache_dir / f"old-{i}.bin", (time.time() - 1000 + i, time.time() - 1000 + i))
        X.prune_cache(song.cache_dir)
        check("cache pruned to the newest files", len([p for p in song.cache_dir.iterdir()]) == 24 and zo.path.exists())
    finally:
        X.unregister(jx.id)
        X.unregister(sx.id)


def sec_paths(tmp: Path):
    keep = {k: os.environ.get(k) for k in (paths.ENV_MODE, paths.ENV_DATA, paths.ENV_LIBRARY, paths.ENV_LOCAL)}
    try:
        for k in keep:
            os.environ.pop(k, None)
        check("dev mode: library = <repo>/library", paths.library_dir() == ROOT / "library" and not paths.is_installed())
        os.environ[paths.ENV_MODE] = "installed"
        os.environ[paths.ENV_LOCAL] = str(tmp / "local")
        check("installed: library = Documents\\AutoStrum\\library", paths.library_dir() == paths.documents_dir() / "AutoStrum" / "library")
        check("installed: env / models / settings under the local folder",
              paths.models_dir() == tmp / "local" / "models" and paths.settings_path() == tmp / "local" / "settings.json")
        (tmp / "local").mkdir()
        (tmp / "local" / "settings.json").write_text(json.dumps({"library": str(tmp / "mylib")}), encoding="utf-8")
        check("installed: settings.json library", paths.library_dir() == tmp / "mylib")
        os.environ[paths.ENV_DATA] = str(tmp / "data")
        check("AUTOSTRUM_DATA wins over settings", paths.library_dir() == tmp / "data" / "library")
        os.environ[paths.ENV_LIBRARY] = str(tmp / "lib2")
        check("AUTOSTRUM_LIBRARY wins", paths.library_dir() == tmp / "lib2")
        check("documents_dir exists", paths.documents_dir().is_dir(), str(paths.documents_dir()))
        check("export cache dir", paths.export_cache_dir(Path("L"), "s") == Path("L") / "s" / "s_export")
    finally:
        for k, v in keep.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def sec_timeline_upload():
    tl = sample_timeline()
    check("validate_timeline: a real timeline passes", X.validate_timeline(tl)["bars"] == tl["bars"])
    for bad, want in (([], "JSON 物件"), ({"lyrics": []}, "bars"), ({"bars": [], "lyrics": []}, "duration"),
                      (dict(tl, bars=[{"start": 0}]), "beats"), (dict(tl, lyrics=[{"line": "x"}]), "words"),
                      (dict(tl, lyrics=[{"words": [{"text": "x", "start": "0", "end": 1}]}]), "text／start／end"),
                      (dict(tl, bars=[{"start": 0, "beats": [0], "chord_changes": [{"at_beat": -1, "chord": "C"}]}]), "chord_changes")):
        check(f"validate_timeline refuses ({want})", raises(lambda: X.validate_timeline(bad), ValueError, want))
    c = X.validate_timeline(dict(tl, title="a\nb", tempo="fast", capo=99))
    check("validate_timeline: title one line, bad numbers dropped", c["title"] == "a b" and "tempo" not in c and "capo" not in c)


# one line per section; export tracks append theirs
SECTIONS = [
    ("chord placement unchanged", lambda ctx: sec_build_mst_unchanged(ctx["dirs"])),
    ("sheet", lambda ctx: sec_sheet()),
    ("registry", lambda ctx: sec_registry(ctx["lib"])),
    ("core formats", lambda ctx: sec_formats(ctx["lib"])),
    ("jobs + zip", lambda ctx: sec_jobs(ctx["lib"])),
    ("paths", lambda ctx: sec_paths(ctx["tmp"])),
    ("timeline upload", lambda ctx: sec_timeline_upload()),
]


def main():
    dirs = [a for a in sys.argv[1:] if not a.startswith("-")]
    if not dirs:
        dirs = [*sorted(ROOT.glob("tests/out*")), ROOT / "library"]
    tmp = Path(tempfile.mkdtemp(prefix="autostrum_export_test_"))
    ctx = {"dirs": dirs, "tmp": tmp, "lib": make_lib(tmp)}
    try:
        for name, fn in SECTIONS:
            n = len(fails)
            t0 = time.time()
            try:
                fn(ctx)
            except Exception:  # noqa: BLE001
                import traceback

                traceback.print_exc()
                check(f"{name}: no exception", False)
            print(f"{'ok  ' if len(fails) == n else 'FAIL'} {name} ({time.time() - t0:.1f}s)", flush=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{'ALL PASS' if not fails else str(len(fails)) + ' FAIL: ' + ', '.join(fails)}")
    return 1 if fails else 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
