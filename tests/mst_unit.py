""".mst exchange with MuSheefect: build_mst (v2 rules) and karastrum.mst_import.parse_mst (round trip,
edge cases, our own grammar fixture tests/data/mst_grammar.mst, every MuSheefect sample, parity with MuSheefect's
own parser). No models, a few seconds.

    python tests/mst_unit.py [-v]

The MuSheefect checks read ../MuSheefect (or $MUSHEEFECT_DIR) and are skipped when it is absent; that folder
is only read: its parser runs in a child ``python -B -I`` (no .pyc, no user site) from a temporary folder. Its
samples are found at run time (data/examples/*.mst, tests/fixtures/*.mst) and only checked for "parse_mst reads
it" and "same chords as MuSheefect's parser", never against hard-coded chords, so its files may change freely.
"""
from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from karastrum import sheet  # noqa: E402
from karastrum.chordutil import respell  # noqa: E402
from karastrum.compare import compare_timeline  # noqa: E402
from karastrum.export import build_mst  # noqa: E402
from karastrum.mst_import import looks_like_mst, mst_chords, parse_mst  # noqa: E402
from karastrum.reference import clean_reference  # noqa: E402
from export_test import random_timeline  # noqa: E402

VERBOSE = "-v" in sys.argv
MUSHEEFECT = Path(os.environ.get("MUSHEEFECT_DIR") or ROOT.parent / "MuSheefect")
fails: list[str] = []
skipped: list[str] = []


def check(name, cond, detail=""):
    if VERBOSE or not cond:
        print(("ok   " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        fails.append(name)
    return cond


LONE = re.compile(r"^\s*\[[^\[\]]*\]\s*$")  # what MuSheefect reads as a section heading


def events(tl, key):
    """chord_events of the timeline, spelled the way parse_mst spells them (for the key it reports)."""
    return [respell(c, key) for _, c in sheet.chord_events(tl["bars"])]


# ------------------------------------------------------------------ a crafted song
def song() -> dict:
    """4/4 at 80 BPM, beat = 0.75 s: a 9-chord intro (9 bars), Verse (a lyric with # | [ ], a chordless line),
    Chorus (its own pattern, 100 BPM bars), Verse again, an outro; section strum / tempo / swing / id / source."""
    beat, bars, t = 0.75, [], 0.0
    prog = ["C", "D", "E", "F", "G", "Am", "Bm", "C/E", "G7",          # intro bars 0-8
            "C", "G", "Am", "F",                                       # Verse bars 9-12   (lines at 6.75 ...)
            "C", "C", "N", "C",                                        # Chorus bars 13-16 (N between two Cs)
            "F", "G", "C", "C",                                        # Verse 2 bars 17-20
            "Dm", "G"]                                                 # outro bars 21-22
    for i, c in enumerate(prog):
        bpm = 100.0 if 13 <= i <= 16 else 80.0
        beats = [round(t + k * beat, 3) for k in range(4)]
        bars.append({"index": i, "start": beats[0], "end": round(t + 4 * beat, 3), "beats": beats, "chord": c, "bpm": bpm,
                     "chord_changes": [{"at_beat": 0, "chord": c}] + ([{"at_beat": 2, "chord": "Em"}] if i == 11 else [])})
        t += 4 * beat

    def line(sec, start, texts, dur=0.5):
        words, s = [], start
        for x in texts:
            words.append({"text": x, "start": round(s, 3), "end": round(s + dur * 0.8, 3)})
            s += dur
        return {"line": "".join(texts), "section": sec, "words": words}

    b = lambda i: bars[i]["start"]  # noqa: E731
    lyrics = [
        line("Verse", b(9), ["我 ", "#1 ", "愛|你 ", "[x] "]),          # sanitising
        line("Verse", b(10), ["主", "啊"]),
        line("Verse", b(10) + 1.6, ["安", "靜"], dur=0.2),            # inside bar 10, no change -> chordless
        line("Verse", b(11), ["w:", "恩", "典"]),                      # `w:` at the start
        line("Verse", b(12), ["平", "安"]),
        line("Chorus", b(13), ["哈", "利"]),
        line("Chorus", b(14) + 1.5, ["路", "亞"]),
        line("Chorus", b(16), ["阿", "們"]),
        line("Verse", b(17), ["再", "唱"]),
        line("Verse", b(18), ["一", "次"]),
        line("Verse", b(19), ["主", "愛"]),
        line("Verse", b(20), ["永", "遠"]),
    ]
    sections = [{"name": "Verse", "start": b(9), "end": b(13)},
                {"name": "Chorus", "start": b(13), "end": b(17), "strum_user": {"pattern": "D-D-DUDU", "grid": 8}},
                {"name": "Verse", "start": b(17), "end": b(21)}]
    return {"title": "測試 # 歌", "key": "C", "time_signature": 4, "tempo": 80.0, "capo": 0, "strum": "D-DU-UDU",
            "duration": t, "bars": bars, "lyrics": lyrics, "sections": sections, "id": "test-song",
            "source": "https://www.youtube.com/watch?v=xxxxxxxxxxx", "strum_analysis": {"swing": 0.6}}


def sec_export_rules():
    tl = song()
    txt = build_mst(tl)
    lines = txt.split("\n")
    if VERBOSE:
        print(txt)
    head = lines[:lines.index("")]
    check("header: mst: 2 first, time 4/4, tempo, capo 0, no capo-mode, swing, id, source",
          head[0] == "mst: 2" and "time: 4/4" in head and "tempo: 80" in head and "capo: 0" in head
          and not any(h.startswith("capo-mode") for h in head) and "swing: 0.6" in head
          and "id: test-song" in head and "source: https://www.youtube.com/watch?v=xxxxxxxxxxx" in head, head)
    check("header: ` #` in the title becomes full width (not a comment)", "title: 測試 ＃ 歌" in head, head)
    names = [ln[1:-1] for ln in lines if LONE.match(ln)]
    check("every [..] line is a section heading: Intro, Verse, Chorus, Verse 2, Outro",
          [re.sub(r" @.*", "", n) for n in names] == ["Intro", "Verse", "Chorus", "Verse 2", "Outro"], names)
    check("Chorus: @strum= (differs from the header) and @tempo=100 (median bar bpm)",
          "[Chorus @strum=D-D-DUDU @tempo=100]" in lines, names)
    check("Verse / Intro: no @ attributes (same as the header)", "[Verse]" in lines and "[Intro]" in lines)
    i = lines.index("[Intro]")
    check("9-chord intro: bar lines, 4 bars per line",
          lines[i + 1:i + 4] == ["| [C] | [D] | [E] | [F] |", "| [G] | [Am] | [Bm] | [C/E] |", "| [G7] |"], lines[i + 1:i + 4])
    check("no line holds a single chord", not any(re.fullmatch(r"\s*\[[^\[\]]*\]\s*", ln) and ln[1:-1].split(" @")[0]
                                                    not in ("Intro", "Verse", "Chorus", "Verse 2", "Outro") for ln in lines))
    v = lines[lines.index("[Verse]") + 1]
    check("lyric: # and | become full width, [ ] dropped", v == "[C]我 ＃1 愛｜你 x " or v.startswith("[C]我 ＃1 愛｜你 x"), v)
    check("chordless lyric line starts with the sounding chord as [(G)]", "[(G)]安靜" in lines, txt)
    check("`w:` / `strum:` / `>>` at the start of a lyric line are not read as such; [C] alone becomes a bar line",
          sheet._mst_row("w:[C]恩典") == "w：[C]恩典" and sheet._mst_row("strum: x[C]") == "strum： x[C]"
          and sheet._mst_row(">>[C]x") == "＞＞[C]x" and sheet._mst_row("[C] ") == "| [C] |")
    check("N between two Cs written as [N.C.]", any("[N.C.][C]" in ln for ln in lines), txt)
    check("written out in full: no >> and no xN", not any(ln.startswith(">>") for ln in lines)
          and not any(re.search(r"\s[xX×]\s*\d+\]$", ln) for ln in lines))
    o = lines.index("[Outro]")
    check("outro: bar line (Dm went to the end of the last sung line)", lines[o + 1] == "| [G] |" and "永遠 [Dm]" in lines, lines[o + 1:])

    ref = parse_mst(txt)
    check("round trip: chords == chord_events", mst_chords(ref) == events(tl, ref["key"]),
          f"{mst_chords(ref)} vs {events(tl, ref['key'])}")
    check("round trip: key, tempo, capo, sections in order", ref["key"] == "C" and ref["tempo"] == 80 and ref["capo"] == 0
          and ref["section_order"] == ["Intro", "Verse", "Chorus", "Verse 2", "Outro"], ref["section_order"])
    ly = [x for x in ref["lyrics"] if x["section"] == "Verse"]
    check("round trip: lyric text and chord positions", ly[0]["text"] == "我 ＃1 愛｜你 x" and ly[0]["chords"] == [(0, "C")]
          and ly[1]["text"] == "主啊" and ly[1]["chords"] == [(0, "G")] and ly[2]["text"] == "安靜", ly[:3])

    # capo 2, shapes (chords written as the capo shapes, capo-mode: raise) -> parse_mst gives the sounding chords back
    t2 = sheet.transform_timeline(tl, sheet.Voicing("C", 0, 2, "shape"))
    m2 = build_mst(t2)
    check("capo 2 shapes: capo-mode: raise, key: the shape key", "capo: 2\ncapo-mode: raise\n" in m2 and "key: A#\n" in m2
          or "key: Bb\n" in m2, m2[:120])
    r2 = parse_mst(m2)
    check("capo 2 shapes: parse_mst raises the shapes -> chords == chord_events, key C",
          r2["key"] == "C" and mst_chords(r2) == events(tl, "C"), f"{r2['key']} {mst_chords(r2)[:6]}")
    t3 = sheet.transform_timeline(tl, sheet.Voicing("C", 0, 2, "actual"))
    m3 = build_mst(t3)
    check("capo 2 actual pitch: no capo-mode line, chords unchanged", "capo: 2\n" in m3 and "capo-mode" not in m3
          and mst_chords(parse_mst(m3)) == events(tl, "C"))
    t4 = dict(tl, time_signature=3)
    check("time: 3/4 from time_signature 3; missing -> 4/4", "time: 3/4\n" in build_mst(t4)
          and "time: 4/4\n" in build_mst({k: v for k, v in tl.items() if k != "time_signature"}))


def sec_round_trip_many():
    tls = [(f"random {s}", random_timeline(s)) for s in range(400)]
    for p in sorted(glob.glob(str(ROOT / "library/*/*.timeline.json"))) + sorted(glob.glob(str(ROOT / "tests/out*/*.timeline.json"))):
        if not p.endswith(".orig.json"):
            tls.append((Path(p).name, json.loads(Path(p).read_text(encoding="utf-8"))))
    bad, lone, n = [], [], 0
    for name, tl in tls:
        for capo in (0, 2):
            t = tl if not capo else sheet.transform_timeline(tl, sheet.Voicing(tl.get("key") or "C", 0, capo, "shape"))
            txt = build_mst(t)
            heads = [ln for ln in txt.split("\n") if LONE.match(ln)]
            if len(heads) != len(sheet.place_chords(t)["groups"]):  # one heading per group, nothing else alone in brackets
                lone.append(name)
            if not sheet.chord_events(tl["bars"]):
                continue
            n += 1
            ref = parse_mst(txt)
            if mst_chords(ref) != events(tl, ref["key"]):
                bad.append(f"{name} capo {capo}")
    check(f"round trip on {n} timelines (400 random + real, capo 0 and capo 2 shapes): chords == chord_events", not bad, bad[:5])
    check("no single-chord line on any of them", not lone, lone[:5])


# ------------------------------------------------------------------ import
SHEET = """# a comment line
title: 測試
key: G
time: 4/4
tempo: 80
capo: 2
capo-mode: raise
composer: someone

[Intro]
| [G] | [C] [D] |

[Verse x2 @tempo=84]
[G]我的[(C)]心 | [D]你 [N.C.]   # ? check
[Chorus]
|: [Em] 1 2 3 4 | <1.> [C] 1 2 3 4 :|
| <2.> [D] 1 - - - |
w: 一 二 三 四 五 六 七 八 九

>> Verse
"""


def sec_import():
    r = parse_mst(SHEET)
    check("header: key raised by the capo (G + 2 = A), tempo, capo, time, meta", r["key"] == "A" and r["tempo"] == 80
          and r["capo"] == 2 and r["time"] == "4/4" and r["meta"].get("composer") == "someone" and r["source"] == "mst", r["key"])
    want = ["A", "D", "E"] + ["A", "D", "E"] * 2 + ["F#m", "D", "F#m", "E"] + ["A", "D", "E"]
    check("chords: capo-mode raise, optional chord played, N.C., x2, |: :| with endings across lines, >> ref",
          mst_chords(r) == want, mst_chords(r))
    check("bars: bar line chords split the bar, chord-lyric cells split by |", r["bars"][:4] == [
        ["A"] * 4, ["D", "D", "E", "E"], ["A", "A", "D", "D"], ["E", "E", "N", "N"]], r["bars"][:4])
    check("beats / bars / changes consistent", len(r["beats"]) == 4 * len(r["bars"]) == 48
          and r["changes"][0] == {"beat": 0, "chord": "A"} and all(r["beats"][c["beat"]] == c["chord"] for c in r["changes"]))
    check("section order (repeats expanded)", r["section_order"] == ["Intro", "Verse", "Verse", "Chorus", "Verse"], r["section_order"])
    ly = r["lyrics"]
    check("lyrics: chord-lyric line text + (char index, chord); melody w: syllables", ly[0] == {
        "section": "Verse", "text": "我的心 你", "chords": [(0, "A"), (2, "D"), (4, "E"), (5, "N")]}
        and any(x["section"] == "Chorus" and x["text"].startswith("一二三四") for x in ly), ly[:1])
    r3 = parse_mst(SHEET, beats_per_bar=3)
    check("beats_per_bar override", r3["beats_per_bar"] == 3 and all(len(b) == 3 for b in r3["bars"]))
    v1 = "title: v1\nkey: F\ntime: 3/4\n\n[Verse]\n[F]主[Bb]啊 [C7]\n[F]阿們\n\n[Chorus x2]\n[Dm]哈利路亞 [Bb] [C]\n"
    r1 = parse_mst(v1)
    check("v1 file (no mst:): 3/4, one bar per chord, x2", r1["beats_per_bar"] == 3 and r1["key"] == "F"
          and mst_chords(r1) == ["F", "Bb", "C7", "F", "Dm", "Bb", "C", "Dm", "Bb", "C"] and len(r1["bars"]) == 10, mst_chords(r1))
    check("detection: header, [G]字 lines, bar lines with [chords]; not plain bar text", looks_like_mst(v1)
          and looks_like_mst("[G]我的心") and looks_like_mst("| [G] | [C] |") and not looks_like_mst("| C | G | Am F |"))
    c = clean_reference(SHEET)
    check("clean_reference routes .mst to parse_mst", c["source"] == "mst" and c["beats"] == r["beats"])
    check("clean_reference: plain bar text unchanged", clean_reference("| C | G | Am F |")["source"] != "mst")
    try:
        parse_mst("title: x\n\n[Verse]\n只有歌詞\n")
        check("no chords -> ValueError", False)
    except ValueError:
        check("no chords -> ValueError", True)
    tl = song()
    rep = compare_timeline(tl, parse_mst(build_mst(tl)))
    check("compare_timeline takes a parsed .mst (own export: majmin >= 0.9)", rep["beat_accuracy"]["majmin"] >= 0.9, rep["beat_accuracy"])


def sec_own_fixture():
    """tests/data/mst_grammar.mst: our own v2 file (placeholder words) covering |: :| with <1.> <2.> endings,
    xN, @tempo, [(X)], N.C. and >>, so these stay covered without MuSheefect."""
    r = parse_mst(OWN_FIXTURE.read_text(encoding="utf-8"))
    want = (["G", "D/F#"] * 2                                  # Intro |: :|
            + ["G", "Em", "C", "D"] * 2 + ["G"]                # Verse x2 ([(G)] lines after D)
            + ["Em", "C", "Em", "D", "G"]                      # Chorus |: <1.> :| <2.>
            + ["Am7", "Dsus4"]                                 # Bridge (N.C. between)
            + ["Em", "C", "Em", "D", "G"])                     # >> Chorus
    check("own fixture: key G, tempo 90, 4/4", r["key"] == "G" and r["tempo"] == 90 and r["beats_per_bar"] == 4,
          (r["key"], r["tempo"], r["beats_per_bar"]))
    check("own fixture: chords (|: :| endings, x2, @tempo, [(G)], N.C., >>)", mst_chords(r) == want, mst_chords(r))
    check("own fixture: section order", r["section_order"] == ["Intro", "Verse", "Verse", "Chorus", "Bridge", "Chorus"],
          r["section_order"])
    check("own fixture: 22 bars, N.C. bar", len(r["bars"]) == 22 and r["bars"][16] == ["N", "N", "Dsus4", "Dsus4"], r["bars"][15:17])
    check("own fixture: verse lyrics repeated by x2", [x["text"] for x in r["lyrics"] if x["section"] == "Verse"]
          == ["la la la la la", "lo lo lo"] * 2, r["lyrics"][:2])


# ------------------------------------------------------------------ MuSheefect
OWN_FIXTURE = ROOT / "tests" / "data" / "mst_grammar.mst"
SAMPLE_GLOBS = ("data/examples/*.mst", "tests/fixtures/*.mst")  # whatever MuSheefect ships today: nothing hard-coded

# runs in a child `python -B -I` with MuSheefect on sys.path, per file: "seq" = chord changes of its own playback
# timeline; "beats" = the same timeline read once per beat (a 1/den note, as parse_mst counts beats), i.e. the chord
# sounding at each beat start: parse_mst keeps one chord per beat, so a chord shorter than a beat that covers no beat
# start (e.g. on beat 1.5 of a 2/4 bar) cannot appear in its output.
MS_SCRIPT = r"""
import json, sys
sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1])
from mst import parser as MP, timeline as MT
from mst.grammar import Q
out = {}
for f in sys.argv[2:]:
    try:
        song = MP.parse(open(f, encoding="utf-8").read())
        seq, last, end = [], None, 0.0
        beats, blast = [], None
        for pm in MT.build_timeline(song)["played"]:
            for e in pm["chords"]:
                if e["tick"] > end + 0.5:
                    last = None  # a stretch without a chord (N.C.) before this one
                if e["name"] != last:
                    seq.append(e["name"])
                last, end = e["name"], e["tick"] + e["dur"]
            step, t = Q * 4 / pm["time"]["den"], pm["start"]
            while t < pm["start"] + pm["ticks"] - 0.5:
                on = [e["name"] for e in pm["chords"] if e["tick"] <= t + 0.5 < e["tick"] + e["dur"]]
                name = on[-1] if on else None
                if name and name != blast:
                    beats.append(name)
                blast, t = name, t + step
        out[f] = {"seq": seq, "beats": beats}
    except Exception as e:  # noqa: BLE001
        out[f] = {"error": f"{type(e).__name__}: {e}"}
print(json.dumps(out))
"""


def sec_musheefect():
    if not (MUSHEEFECT / "mst" / "parser.py").is_file():
        skipped.append(f"MuSheefect samples / parser parity ({MUSHEEFECT} not found)")
        return
    samples = sorted({Path(p) for g in SAMPLE_GLOBS for p in glob.glob(str(MUSHEEFECT / g))})
    print(f"     MuSheefect samples ({len(samples)}): " + ", ".join(p.relative_to(MUSHEEFECT).as_posix() for p in samples))
    if not samples:
        skipped.append(f"MuSheefect samples (no .mst in {', '.join(SAMPLE_GLOBS)} of {MUSHEEFECT})")
    parsed = {}  # (a) each sample: parse_mst does not raise and finds chords
    for p in samples:
        rel = p.relative_to(MUSHEEFECT).as_posix()
        try:
            parsed[str(p)] = r = parse_mst(p.read_text(encoding="utf-8"))
        except Exception as e:  # noqa: BLE001
            check(f"{rel}: parse_mst reads it", False, f"{type(e).__name__}: {e}")
            continue
        check(f"{rel}: parse_mst reads it, chords found", bool(mst_chords(r)), r.get("key"))
    # (b) parity: their parser vs ours on every sample, our own fixture, and our own exports (nothing read as a text
    # line / heading / melody)
    tl = song()
    with tempfile.TemporaryDirectory(prefix="karastrum_mst_") as tmp:
        ours = {}
        for name, t in (("song", tl), ("song_capo", sheet.transform_timeline(tl, sheet.Voicing("C", 0, 2, "shape"))),
                        *((f"random{s}", random_timeline(s)) for s in (3, 11, 40, 78, 85))):
            f = Path(tmp) / f"{name}.mst"
            f.write_text(build_mst(t), encoding="utf-8")
            ours[str(f)] = t
        args = list(parsed) + [str(OWN_FIXTURE)] + list(ours)
        try:
            res = subprocess.run([sys.executable, "-B", "-I", "-c", MS_SCRIPT, str(MUSHEEFECT), *args], cwd=tmp,
                                 capture_output=True, text=True, encoding="utf-8", timeout=120)
            got = json.loads(res.stdout) if res.returncode == 0 else None
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            got, res = None, e
        if got is None:
            skipped.append(f"MuSheefect parser parity (could not run its parser: {str(getattr(res, 'stderr', res))[-200:]})")
            return
        for f in args:
            label = Path(f).relative_to(MUSHEEFECT).as_posix() if f in parsed else Path(f).name
            if "error" in got.get(f, {"error": "no result"}):  # their parser failed on its own file: not ours to judge
                skipped.append(f"parity on {label} (MuSheefect's parser: {got.get(f, {}).get('error', 'no result')[:120]})")
                continue
            r = parsed.get(f) or parse_mst(Path(f).read_text(encoding="utf-8"))
            theirs, per_beat = ([respell(c, r["key"]) for c in got[f][k]] for k in ("seq", "beats"))
            mine = mst_chords(r)
            if mine != theirs and mine == per_beat:  # only chords shorter than a beat differ (parse_mst is per beat)
                print(f"     note: {label} matches MuSheefect at beat resolution (it has chords shorter than a beat)")
            check(f"parity with MuSheefect's parser: {label}", mine in (theirs, per_beat),
                  f"{mine[:8]} vs {theirs[:8]} / per beat {per_beat[:8]}")
            if f in ours and sheet.chord_events(ours[f]["bars"]):
                check(f"MuSheefect reads our {Path(f).name} with the timeline's chords",
                      theirs == events(tl if "song" in Path(f).name else ours[f], r["key"]))


SECTIONS = [("export rules", sec_export_rules), ("round trip", sec_round_trip_many), ("import", sec_import),
            ("own .mst fixture", sec_own_fixture), ("MuSheefect", sec_musheefect)]

if __name__ == "__main__":
    for name, fn in SECTIONS:
        n = len(fails)
        try:
            fn()
        except Exception:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            check(f"{name}: no exception", False)
        print(f"{'ok  ' if len(fails) == n else 'FAIL'} {name}", flush=True)
    for s in skipped:
        print(f"SKIP {s}")
    print()
    print("ALL PASS" if not fails else f"{len(fails)} FAIL: " + ", ".join(fails))
    sys.exit(1 if fails else 0)
