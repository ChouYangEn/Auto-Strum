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
  - staff notation (round 3 M2): vendored OSMD (sha256 + licences), the 8 formats and their options,
    需要重新分析 without vocals, MusicXML / MIDI from a synthetic sung melody (the real pitch tracker, a few
    seconds), SVG sanitising, the render result check, no browser (preview sentence, fallback, job
    error), and with Edge / Chrome: dump_dom waiting, engraved previews (no script), PDF / PNG / HTML,
    render cache, ZIP (a few seconds more; SKIP without a browser)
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
from karastrum import exporters as X  # noqa: E402
from karastrum import paths, sheet  # noqa: E402
from karastrum.export import build_ass, build_lrc, build_mst, write_ass, write_lrc  # noqa: E402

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
                # an .lrc written before the rename says [re:AutoStrum] (legacy name), otherwise identical
                check(f"{ext} == file analyze.py wrote: {p.parent.name}/{f.name}",
                      fn(tl) == f.read_text(encoding="utf-8-sig").replace("[re:AutoStrum]", "[re:KaraStrum]", 1))
    print(f"  {len(files)} real timelines")
    bad = [s for s in range(400) if v1_mst(random_timeline(s)) != legacy_build_mst(random_timeline(s))]
    check("chord placement == pre-refactor on 400 random timelines", not bad, f"seeds {bad[:5]}")
    tmp = Path(tempfile.mkdtemp(prefix="karastrum_exp_"))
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
    names = (paths.ENV_MODE, paths.ENV_DATA, paths.ENV_LIBRARY, paths.ENV_LOCAL)
    keep = {k: os.environ.get(k) for k in names + tuple(k.replace("KARASTRUM_", "AUTOSTRUM_") for k in names)}
    try:
        for k in keep:
            os.environ.pop(k, None)
        check("dev mode: library = <repo>/library", paths.library_dir() == ROOT / "library" and not paths.is_installed())
        os.environ[paths.ENV_MODE] = "installed"
        os.environ[paths.ENV_LOCAL] = str(tmp / "local")
        check("installed: library = Documents\\KaraStrum\\library", paths.library_dir() == paths.app_folder(paths.documents_dir()) / "library"
              and paths.app_folder(paths.documents_dir()).name in ("KaraStrum", "AutoStrum"))
        check("installed: env / models / settings under the local folder",
              paths.models_dir() == tmp / "local" / "models" and paths.settings_path() == tmp / "local" / "settings.json")
        (tmp / "local").mkdir()
        (tmp / "local" / "settings.json").write_text(json.dumps({"library": str(tmp / "mylib")}), encoding="utf-8")
        check("installed: settings.json library", paths.library_dir() == tmp / "mylib")
        os.environ[paths.ENV_DATA] = str(tmp / "data")
        check("KARASTRUM_DATA wins over settings", paths.library_dir() == tmp / "data" / "library")
        os.environ[paths.ENV_LIBRARY] = str(tmp / "lib2")
        check("KARASTRUM_LIBRARY wins", paths.library_dir() == tmp / "lib2")
        check("documents_dir exists", paths.documents_dir().is_dir(), str(paths.documents_dir()))
        check("export cache dir", paths.export_cache_dir(Path("L"), "s") == Path("L") / "s" / "s_export")
        # renamed from AutoStrum: the legacy variables and folders keep working (nothing is orphaned)
        for k in keep:
            os.environ.pop(k, None)
        os.environ["AUTOSTRUM_LIBRARY"] = str(tmp / "old lib")
        check("legacy AUTOSTRUM_LIBRARY still read", paths.library_dir() == tmp / "old lib")
        os.environ[paths.ENV_LIBRARY] = str(tmp / "new lib")
        check("KARASTRUM_LIBRARY wins over the legacy variable", paths.library_dir() == tmp / "new lib")
        os.environ.pop(paths.ENV_LIBRARY)
        os.environ.pop("AUTOSTRUM_LIBRARY")
        os.environ["AUTOSTRUM_MODE"] = "installed"
        check("legacy AUTOSTRUM_MODE=installed still read", paths.is_installed())
        os.environ["AUTOSTRUM_MODE"] = "  "
        os.environ[paths.ENV_MODE] = "installed"
        check("blank legacy variable ignored", paths.is_installed() and paths.getenv("MODE") == "installed")
        base = tmp / "appdata"
        base.mkdir()
        check("app_folder: new name when nothing exists", paths.app_folder(base) == base / "KaraStrum")
        (base / "AutoStrum" / "env").mkdir(parents=True)
        check("app_folder: legacy AutoStrum folder kept when only it exists", paths.app_folder(base) == base / "AutoStrum")
        (base / "KaraStrum").mkdir()
        check("app_folder: KaraStrum once it exists", paths.app_folder(base) == base / "KaraStrum")
        old_local = os.environ.get("LOCALAPPDATA")
        try:
            (base / "KaraStrum").rmdir()
            os.environ["LOCALAPPDATA"] = str(base)
            if os.name == "nt":
                check("installed: env / models stay in the legacy %LOCALAPPDATA%/AutoStrum",
                      paths.local_dir() == base / "AutoStrum" and paths.env_dir() == base / "AutoStrum" / "env")
        finally:
            if old_local is None:
                os.environ.pop("LOCALAPPDATA", None)
            else:
                os.environ["LOCALAPPDATA"] = old_local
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


# ------------------------------------------------------------------ staff notation (round 3 M2: karastrum/exporters/score.py)
SCORE_IDS = ("melody_pdf", "melody_png", "melody_html", "piano_pdf", "piano_png", "piano_html", "musicxml", "midi")


def score_song(lib: Path, slug: str = "sc", vocals: bool = True, words: bool = True):
    """An analysed song whose separated vocals sing a known melody (sine + harmonic, 16 kHz): D major,
    90 BPM, 6 bars, chords with a half-bar change, a slash chord and a seventh."""
    import numpy as np

    d = lib / slug
    (d / f"{slug}_work").mkdir(parents=True, exist_ok=True)
    (d / f"{slug}.mp3").write_bytes(b"ID3" + bytes(2000))
    ibi, t0 = 60 / 90, 1.0
    chords = ["D", "G", ["A", (2, "Bm")], "D/F#", "Em7", "D"]
    bars = []
    for k in range(6):
        beats = [round(t0 + (4 * k + i) * ibi, 4) for i in range(4)]
        ch = chords[k]
        cc = [{"at_beat": 0, "chord": ch}] if isinstance(ch, str) else [{"at_beat": 0, "chord": ch[0]}, {"at_beat": ch[1][0], "chord": ch[1][1]}]
        bars.append({"index": k, "start": beats[0], "end": round(beats[-1] + ibi, 4), "beats": beats, "bpm": 90, "chord_changes": cc})
    notes = [("清", 66, 4), ("晨", 66, 5), ("的", 64, 6), ("風", 62, 7), ("吹", 64, 8), ("過", 66, 10),
             ("山", 69, 12), ("岡", 71, 13), ("我", 69, 14), ("心", 66, 16), ("歡", 64, 18), ("唱", 62, 20)]
    ws = [{"text": tx, "start": round(t0 + b * ibi, 3), "end": round(t0 + (b + 0.85) * ibi, 3)} for tx, _, b in notes]
    tl = {"version": 1, "title": "清晨", "time_signature": 4, "tempo": 90, "key": "D", "duration": 18.0, "bars": bars,
          "sections": [{"name": "Verse", "label": "Verse 1", "start": bars[0]["start"], "end": bars[-1]["end"]}],
          "lyrics": [{"line": "清晨的風吹過", "section": "Verse", "words": ws[:6] if words else []},
                     {"line": "山岡我心歡唱", "section": "Verse", "words": ws[6:] if words else []}]}
    (d / f"{slug}.timeline.json").write_text(json.dumps(tl, ensure_ascii=False), encoding="utf-8")
    (d / "meta.json").write_text(json.dumps({"slug": slug, "title": "清晨的歌", "duration": 18}, ensure_ascii=False), encoding="utf-8")
    if vocals:
        import soundfile as sf

        sr = 16000
        y = np.zeros(int(18 * sr), dtype=np.float32)
        for (_, p, b), w in zip(notes, ws):
            a, e = int(w["start"] * sr), int(w["end"] * sr)
            t = np.arange(e - a) / sr
            hz = 440.0 * 2 ** ((p - 69) / 12)
            env = np.clip(np.minimum(t / 0.02, (t[-1] - t) / 0.03), 0, 1)
            y[a:e] = (0.3 * np.sin(2 * np.pi * hz * t) + 0.12 * np.sin(4 * np.pi * hz * t)) * env
        sf.write(str(d / f"{slug}_work" / "vocals.wav"), y, sr)
    return X.load_song(lib, slug)


def sec_score(lib: Path):
    import base64
    import hashlib
    import re

    from karastrum import headless
    from karastrum import score as SC
    from karastrum.exporters import _score_render as R
    from karastrum.exporters import score as XS

    # ---- vendored OSMD: the files are the ones VERSION.txt names, with their licences
    vdir = R.OSMD_DIR
    vsum = dict(reversed(m) for m in re.findall(r"^([0-9a-f]{64})  (\S+)$", (vdir / "VERSION.txt").read_text(encoding="utf-8"), re.M))
    check("vendor/opensheetmusicdisplay: VERSION.txt sha256 == the files (min.js, its notice, LICENSE.txt)",
          set(vsum) == {"opensheetmusicdisplay.min.js", "opensheetmusicdisplay.min.js.LICENSE.txt", "LICENSE.txt"}
          and all(hashlib.sha256((vdir / n).read_bytes()).hexdigest() == h for n, h in vsum.items()), str(vsum))
    lic = (vdir / "LICENSE.txt").read_text(encoding="utf-8")
    check("vendor/opensheetmusicdisplay: LICENSE.txt has OSMD (BSD-3-Clause) and VexFlow (MIT) in full",
          "Copyright 2019 PhonicScore" in lic and "Mohit Muthanna Cheppudira" in lic and "BSD-3-Clause" in lic
          and lic.count("Permission is hereby granted") >= 7)

    # ---- registry, options
    fm = {e.id: e for e in X.all_exporters()}
    check("score formats registered", all(f in fm for f in SCORE_IDS), [f for f in SCORE_IDS if f not in fm])
    check("score formats: sheet tab, job, after .mst (PDF stays the default), 實驗 in desc",
          all(fm[f].group == "sheet" and fm[f].mode == "job" and fm[f].order > fm["mst"].order and "實驗" in fm[f].desc for f in SCORE_IDS))
    check("score formats: only the two PDFs in the main list; PNG, HTML, MusicXML, MIDI under 進階",
          [f for f in SCORE_IDS if not fm[f].advanced] == ["melody_pdf", "piano_pdf"])
    check("score formats: previews (iframe for the sheets, text for MusicXML, none for MIDI)",
          [fm[f].preview for f in SCORE_IDS] == ["iframe"] * 6 + ["text", "none"])
    song = score_song(lib)
    ids = lambda f: [o.id for o in fm[f].options_for(song)]  # noqa: E731
    check("options: lead sheet = key, lyrics, chord symbols, footer (+ resolution for PNG)",
          ids("melody_pdf") == ids("melody_html") == ["transpose", "lyrics", "show_chords", "footer"]
          and ids("melody_png") == ["transpose", "lyrics", "show_chords", "footer", "scale"], ids("melody_png"))
    dif = fm["piano_pdf"].options_for(song)[0].choice_list()
    check("options: piano = difficulty (簡易／標準／分解) first, then the same",
          ids("piano_pdf") == ["difficulty", "transpose", "lyrics", "show_chords", "footer"]
          and [c["value"] for c in dif] == ["easy", "standard", "broken"] and [c["label"] for c in dif] == ["簡易", "標準", "分解"])
    check("options: MusicXML / MIDI choose the score; the difficulty shows only for the piano",
          ids("musicxml") == ["score", "difficulty", "transpose", "lyrics", "show_chords", "footer"]
          and ids("midi") == ["score", "difficulty", "transpose"] and fm["midi"].options_for(song)[1].when == {"id": "score", "eq": "piano"})
    check("no capo / chord-mode option (the piano and the melody ignore a capo)",
          not any(o.id in ("capo", "chords") for f in SCORE_IDS for o in fm[f].options_for(song)))

    # ---- availability: not analysed / no separated vocals / no lyric times
    a = X.load_song(lib, "a")
    av = X.availability(fm["melody_pdf"], a)
    check("no _work/vocals.wav -> 需要重新分析", av and av["reason"] == "需要重新分析" and av["kind"] == "other", str(av))
    check("not analysed -> the usual 分析完成後才能匯出", X.availability(fm["piano_pdf"], X.load_song(lib, "un"))["kind"] == "analysis")
    nw = score_song(lib, "sc_nowords", words=False)
    check("no lyric times -> 沒有歌詞時間", "歌詞" in (X.availability(fm["musicxml"], nw) or {}).get("reason", ""))
    check("an analysed song with vocals: every score format available", all(X.availability(fm[f], song) is None for f in SCORE_IDS),
          {f: X.availability(fm[f], song) for f in SCORE_IDS})
    check("a song without vocals: the build says 需要重新分析 too",
          raises(lambda: X.export_to_file(fm["musicxml"], a, X.parse_options(fm["musicxml"], a, {}), X.ExportContext()),
                 X.ExportUnavailable, "需要重新分析"))

    # ---- MusicXML / MIDI (no browser needed)
    t0 = time.time()
    ox = X.export_to_file(fm["musicxml"], song, X.parse_options(fm["musicxml"], song, {}), X.ExportContext())
    xml = ox.path.read_text(encoding="utf-8")
    tl = song.timeline()
    check(f"MusicXML (lead): file name, every measure right, 12 lyrics, chord symbols ({time.time() - t0:.1f}s with the pitch tracker)",
          ox.filename == "清晨的歌 - 主旋律譜 (D).musicxml" and not SC.check_measures(xml, tl) and xml.count("<lyric") == 12
          and xml.count("<harmony") == 7 and "<work-title>清晨的歌</work-title>" in xml, f"{ox.filename} {SC.check_measures(xml, tl)[:2]}")
    mel = json.loads((song.dir / "sc.melody.json").read_text(encoding="utf-8"))
    check("the melody is tracked from the vocals (melody.json next to the timeline): the sung pitches",
          [n["pitch"] for n in mel["notes"]] == [66, 66, 64, 62, 64, 66, 69, 71, 69, 66, 64, 62], str([n["pitch"] for n in mel["notes"]]))
    x2 = X.export_to_file(fm["musicxml"], song, X.parse_options(fm["musicxml"], song, {
        "transpose": "2", "lyrics": "0", "show_chords": "0", "footer": "CCLI 123"}), X.ExportContext()).path.read_text(encoding="utf-8")
    check("MusicXML: transpose +2 -> E major (4 sharps), melody +2; no lyrics / chords; the footer as <rights>",
          "<fifths>4</fifths>" in x2 and "<lyric" not in x2 and "<harmony" not in x2 and "<rights>CCLI 123</rights>" in x2
          and re.findall(r"<step>(\w)</step>(?:<alter>(-?\d)</alter>)?<octave>(\d)</octave>", x2)[0] == ("G", "1", "4"))
    xp = X.export_to_file(fm["musicxml"], song, X.parse_options(fm["musicxml"], song, {"score": "piano", "difficulty": "broken"}),
                          X.ExportContext())
    xpx = xp.path.read_text(encoding="utf-8")
    check("MusicXML (piano, broken): two staves, every measure right, named 鋼琴譜（分解）",
          "<staves>2</staves>" in xpx and not SC.check_measures(xpx, tl) and xp.filename == "清晨的歌 - 鋼琴譜（分解） (D).musicxml", xp.filename)
    try:
        import music21

        s = music21.converter.parse(xpx, format="musicxml")
        check("MusicXML (piano): music21 reads 2 staves of 6 measures",
              len(s.parts) == 2 and all(len(p.getElementsByClass("Measure")) == 6 for p in s.parts))
    except ImportError:
        print("SKIP music21 check of the piano MusicXML: music21 is not installed")
    om = X.export_to_file(fm["midi"], song, X.parse_options(fm["midi"], song, {"score": "piano", "difficulty": "standard"}), X.ExportContext())
    rd = SC.read_midi(om.path.read_bytes())
    check("MIDI (melody + left hand): format 1, a left-hand track, .mid",
          rd["format"] == 1 and any(n[0] == 2 for n in rd["notes"]) and om.filename.endswith("鋼琴譜（標準） (D).mid") and fm["midi"].mime == "audio/midi")
    rd1 = SC.read_midi(X.export_to_file(fm["midi"], song, X.parse_options(fm["midi"], song, {}), X.ExportContext()).path.read_bytes())
    check("MIDI (melody): the sung pitches, the first note at its sung time, no left hand",
          [n[3] for n in rd1["notes"] if n[0] == 1] == [n["pitch"] for n in mel["notes"]]
          and abs(rd1["notes"][0][1] - (1.0 + 4 * 60 / 90)) < 0.03 and not any(n[0] == 2 for n in rd1["notes"]))
    pv = X.make_preview(fm["musicxml"], song, X.parse_options(fm["musicxml"], song, {}))
    check("MusicXML preview = the file; the header says it is a draft", pv["type"] == "text" and pv["text"] == xml and pv["info"].startswith(XS.DRAFT))
    pm = X.make_preview(fm["midi"], song, X.parse_options(fm["midi"], song, {"score": "piano"}))
    check("MIDI preview: one sentence (notes, sync)", pm["type"] == "none" and "12 個音" in pm["text"] and "同步" in pm["text"], pm.get("text"))
    logs2 = []
    X.export_to_file(fm["musicxml"], song, X.parse_options(fm["musicxml"], song, {}), X.ExportContext(on_log=logs2.append))
    check("job cache: same options -> the cached file", any("先前產生" in s for s in logs2), logs2)
    check("cache key has the code version", fm["musicxml"].version == XS.VERSION and len(XS.VERSION) > 8)

    # ---- the renderer's pieces (no browser)
    evil = ('<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="794" height="400" '
            'viewBox="0 0 794 400.123456" onload="alert(1)"><script>alert(2)</script><g onclick="x()"><path d="M1.123456 2.5L3 4"/>'
            '<text font-family="Microsoft JhengHei" x="10.987654">主 &lt;b&gt;</text><a xlink:href="javascript:alert(3)"><rect/></a>'
            '<foreignObject><div>x</div></foreignObject><image href="http://example.com/x.png"/>'
            '<rect style="fill:url(http://example.com/a)"/><use xlink:href="#a"/></g></svg>')
    svg, h = R.sanitize_svg(evil)
    check("sanitize_svg: no script / handlers / links / foreignObject / image / use / url(); decimals cut; text escaped; font stack",
          all(x not in svg for x in ("<script", "onload", "onclick", "javascript", "foreignObject", "<image", "<use", "<a ", "url(", "example.com"))
          and 'd="M1.12 2.5L3 4"' in svg and 'x="10.98"' in svg and "主 &lt;b&gt;" in svg and 'width="794"' not in svg
          and abs(h - 400.12) < 0.01 and "&quot;Microsoft JhengHei&quot;," in svg, svg)
    check("sanitize_svg: not SVG / broken -> RenderError",
          raises(lambda: R.sanitize_svg("<html/>"), R.RenderError) and raises(lambda: R.sanitize_svg("<svg"), R.RenderError))

    def pre(state, payload, n=None, extra=""):
        s = base64.b64encode(json.dumps(payload).encode()).decode()
        s = s[:10] + extra + s[10:]
        return f'<html><body><pre id="osmd-result" data-state="{state}" data-n="{len(s) if n is None else n}">{s}</pre></body></html>'
    check("parse_result: a finished page", R.parse_result(pre("done", {"pages": ["<svg/>"], "version": "3.0.0"}))
          == {"pages": ["<svg/>"], "version": "3.0.0"})
    check("parse_result: the page's own error", R.parse_result(pre("error", {"error": "bad xml"})) == {"error": "bad xml"})
    check("parse_result: damaged (browser log inside) / cut / missing / empty -> None (the render is tried again)",
          R.parse_result(pre("done", {"pages": ["<svg/>"]}, extra="\n[123:ERROR:gpu] x\n")) is None
          and R.parse_result(pre("done", {"pages": ["<svg/>"]}, n=5)) is None and R.parse_result("<html></html>") is None
          and R.parse_result(pre("done", {"pages": []})) is None)

    # ---- no browser: still listed; the reason in the preview and its header; the download fails with the way out
    keep = os.environ.get(headless.ENV_BROWSER)
    os.environ[headless.ENV_BROWSER] = "none"
    try:
        o = X.parse_options(fm["melody_pdf"], song, {"transpose": "-1"})
        p = X.make_preview(fm["melody_pdf"], song, o)
        check("no browser: still available; the preview is a sentence (MusicXML / MIDI still work); the header says why",
              X.availability(fm["melody_pdf"], song) is None and p["type"] == "none" and "找不到" in p["text"] and "MusicXML" in p["text"]
              and "找不到" in p["info"], str(p))
        check("no browser: the link under the button opens the MusicXML format (same origin, key carried)",
              p.get("fallback", {}).get("url") == "/export.html?slug=sc&fmt=musicxml&transpose=-1" and "MuseScore" in p["fallback"]["note"],
              str(p.get("fallback")))
        for f in ("melody_pdf", "piano_png", "piano_html"):
            check(f"no browser: the {f} job fails with a sentence (not a traceback)",
                  raises(lambda: X.export_to_file(fm[f], song, X.parse_options(fm[f], song, {}), X.ExportContext()), X.ExportError, "改用 MusicXML"))
        check("no browser: MusicXML is still exported",
              X.export_to_file(fm["musicxml"], song, X.parse_options(fm["musicxml"], song, {"score": "piano"}), X.ExportContext()).size > 1000)
    finally:
        if keep is None:
            os.environ.pop(headless.ENV_BROWSER, None)
        else:
            os.environ[headless.ENV_BROWSER] = keep
    exe = headless.find_browser()
    if exe is None:
        print("SKIP engraving tests: no Edge / Chrome on this computer")
        return

    # ---- dump_dom waits for the page: timers settle in virtual time
    page = lib / "dom_test.html"
    page.write_text('<!doctype html><body><script>setTimeout(function(){document.body.innerHTML = "<p id=r>late-" + (1 + 1) + "</p>"}, 3000)'
                    "</script></body>", encoding="utf-8")
    t0 = time.time()
    dom = headless.dump_dom(exe, page)
    check(f"dump_dom: a page finishing after a 3 s timer is dumped finished ({time.time() - t0:.1f}s)", '<p id="r">late-2</p>' in dom, dom[-200:])

    # ---- engraved formats
    o = X.parse_options(fm["melody_pdf"], song, {"footer": "CCLI 授權 #123"})
    t0 = time.time()
    p = X.make_preview(fm["melody_pdf"], song, o)
    html = p.get("html", "")
    check(f"lead sheet preview: one static page of SVG, no script, lyrics + footer + page number ({time.time() - t0:.1f}s)",
          p["type"] == "iframe" and "<svg" in html and "<script" not in html.lower() and "清" in html and "CCLI 授權 #123" in html
          and "1 / 1" in html and "@page" in html, html[:300])
    check("lead sheet preview: no event handler or link anywhere", not re.search(r"\son\w+=|href=|javascript:", html, re.I))
    check("lead sheet preview header: draft sentence, key, pages", p["info"].startswith(XS.DRAFT) and "調 D" in p["info"] and "共 1 頁" in p["info"], p["info"])
    check("render cache: <slug>_export/score/ keeps the engraving", len(list((song.cache_dir / "score").glob("lead-a4-*.json"))) == 1)
    t0 = time.time()
    p2 = X.make_preview(fm["melody_pdf"], song, o)
    check(f"preview again: from the render cache ({time.time() - t0:.2f}s)", p2["html"] == html and time.time() - t0 < 1.5)
    t0 = time.time()
    op = X.export_to_file(fm["melody_pdf"], song, o, X.ExportContext())
    data = op.path.read_bytes()
    check(f"lead sheet PDF: 1 page for 6 bars ({time.time() - t0:.1f}s)",
          data[:5] == b"%PDF-" and XS.pdf_page_count(data) == 1 and op.filename == "清晨的歌 - 主旋律譜 (D).pdf", f"{XS.pdf_page_count(data)} {op.filename}")
    oh = X.export_to_file(fm["melody_html"], song, o, X.ExportContext())
    check("lead sheet HTML = the preview page", oh.path.read_text(encoding="utf-8") == html)
    for d in ("easy", "standard", "broken"):
        t0 = time.time()
        pd = X.export_to_file(fm["piano_pdf"], song, X.parse_options(fm["piano_pdf"], song, {"difficulty": d}), X.ExportContext())
        check(f"piano PDF {d} ({time.time() - t0:.1f}s)", pd.path.read_bytes()[:5] == b"%PDF-" and f"鋼琴譜（{XS.DIFF_LABEL[d]}）" in pd.filename)
    pp = X.make_preview(fm["piano_pdf"], song, X.parse_options(fm["piano_pdf"], song, {"difficulty": "standard", "transpose": "2"}))
    check("piano preview: the line under the title names the score, the difficulty and the key", "鋼琴譜（標準）・調 E（原調 D）" in pp["html"])
    from PIL import Image

    og = X.export_to_file(fm["melody_png"], song, X.parse_options(fm["melody_png"], song, {"scale": "1"}), X.ExportContext())
    with Image.open(og.path) as im:
        size = im.size
        bottom = im.convert("L").crop((0, size[1] - 10, size[0], size[1])).getextrema()[0]
    check("lead sheet PNG: one long image 794 px wide, cropped under the notation", size[0] == 794 and 200 < size[1] < 2000 and bottom > 240, str(size))
    pg = X.make_preview(fm["piano_png"], song, X.parse_options(fm["piano_png"], song, {}))
    check("PNG preview = the endless page (no A4 pages)", pg["type"] == "iframe" and 'class="page"' not in pg["html"] and "<svg" in pg["html"]
          and "寬 1588 px" in pg["info"])
    items = X.parse_zip_items(song, [{"format": "melody_pdf"}, {"format": "piano_pdf", "options": {"difficulty": "broken"}},
                                     {"format": "musicxml"}, {"format": "midi"}])
    zo = X.export_zip(song, items, X.ExportContext())
    with zipfile.ZipFile(zo.path) as z:
        names = sorted(z.namelist())
    check("ZIP with the score formats", names == sorted(["清晨的歌 - 主旋律譜 (D).pdf", "清晨的歌 - 鋼琴譜（分解） (D).pdf",
                                                        "清晨的歌 - 主旋律譜 (D).musicxml", "清晨的歌 - 主旋律譜 (D).mid"]), names)
    # a changed song (re-analysis, an uploaded timeline) is engraved again
    st = song.timeline_path.stat()
    os.utime(song.timeline_path, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
    X.make_preview(fm["melody_pdf"], X.load_song(lib, "sc"), o)
    check("render cache: a changed timeline is engraved again", len(list((song.cache_dir / "score").glob("lead-a4-*.json"))) == 2)
    check("no temp files left in the export folder", not list(song.cache_dir.glob(".tmp-*")) and not list((song.cache_dir / "score").glob(".tmp-*")))


# one line per section; export tracks append theirs
SECTIONS = [
    ("chord placement unchanged", lambda ctx: sec_build_mst_unchanged(ctx["dirs"])),
    ("sheet", lambda ctx: sec_sheet()),
    ("registry", lambda ctx: sec_registry(ctx["lib"])),
    ("core formats", lambda ctx: sec_formats(ctx["lib"])),
    ("jobs + zip", lambda ctx: sec_jobs(ctx["lib"])),
    ("paths", lambda ctx: sec_paths(ctx["tmp"])),
    ("timeline upload", lambda ctx: sec_timeline_upload()),
    ("staff notation (lead sheet, piano, MusicXML, MIDI)", lambda ctx: sec_score(ctx["lib"])),
]


def main():
    dirs = [a for a in sys.argv[1:] if not a.startswith("-")]
    if not dirs:
        dirs = [*sorted(ROOT.glob("tests/out*")), ROOT / "library"]
    tmp = Path(tempfile.mkdtemp(prefix="karastrum_export_test_"))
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
