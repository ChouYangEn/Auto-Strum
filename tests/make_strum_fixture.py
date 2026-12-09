"""Write the strum fixtures from tests/data/test_song.truth.json (no audio, no model, < 1 s).

    python tests/make_strum_fixture.py [tests/data]

test_song.strum_truth.json
    The strokes tests/make_test_song.py actually renders: D-DU-UDU in every bar on its exact
    beat grid (the stroke time is the first string; strings follow 12 ms apart). Holds for the
    zh and the en song (same beats). Minimal truth until feat/strum-testbed writes strokes into
    the synthetic songs' truth.json itself.

strum_fixture.timeline.json
    A hand-made timeline on the same bars (plays with tests/data/test_song.wav) that uses every
    strum field of docs/strum.md, for UI work and contract tests:
      Intro       no guitar in the section       preset, reason no_bars
      Verse       8 grid  D-DU-UDU               auto, high (one bar misses a stroke)
      Pre-Chorus  16 grid with chucks (X)        auto, medium (shown as a guess)
      Chorus      12 grid (triplets)             auto, high, overridden by strum_user (8 grid)
      Bridge      arpeggio (pluck events)        preset, reason arpeggio
      Outro       weak guess D---D---            preset, reason low_confidence
    It does NOT describe the audio (the song plays D-DU-UDU throughout), so scoring it against
    the truth gives fixed, known numbers (see tests/strum_eval.py and docs/strum.md).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from karastrum import grid as G  # noqa: E402

PATTERN = "D-DU-UDU"  # tests/make_test_song.py
TRUTH_SECTIONS = [("Intro", 0, 2), ("Verse", 2, 10), ("Chorus", 10, 18), ("Outro", 18, 20)]
LYRIC_SECTIONS = ["Verse", "Verse", "Pre-Chorus", "Pre-Chorus", "Chorus", "Chorus", "Bridge", "Bridge"]


def r3(x):
    return round(float(x), 3)


def bars_from_truth(truth):
    beats, ts = truth["beats"], truth["time_signature"]
    chords = truth["chords"]
    bars = []
    for k in range(len(beats) // ts):
        bb = beats[k * ts:(k + 1) * ts]
        end = beats[(k + 1) * ts] if (k + 1) * ts < len(beats) else bb[-1] + (bb[-1] - bb[-2])
        ch = [{"at_beat": c["at_beat"], "chord": c["chord"]} for c in chords if c["bar"] == k]
        bars.append({"index": k, "start": r3(bb[0]), "end": r3(end), "beats": [r3(b) for b in bb],
                     "bpm": round(60 * ts / (end - bb[0]), 1), "chord": ch[0]["chord"], "chord_changes": ch,
                     "_beats": bb, "_end": end})
    return bars


def strum_truth(truth, bars):
    ts = truth["time_signature"]
    strums = []
    for b in bars:
        exact = dict(b, beats=b["_beats"], end=b["_end"])
        slots = G.bar_slots(exact, 8, ts)
        for k, t in enumerate(slots):
            sym = G.pattern_at(PATTERN, k)
            if sym != "-":
                strums.append({"time": round(float(t), 4), "dir": sym, "kind": "strum", "bar": b["index"],
                               "slot": k, "grid": 8})
    secs = []
    for name, a, z in TRUTH_SECTIONS:
        secs.append({"name": name, "start": r3(bars[a]["start"]), "end": r3(bars[z - 1]["end"]),
                     "pattern": PATTERN, "grid": 8})
    return {"version": 1, "source": "tests/make_test_song.py (zh and en: same beats)", "time_signature": ts,
            "strums": strums, "sections": secs}


def events(bar, pattern, grid, ts, conf, skip=(), kind_of=None, late=0.012):
    """Events of a bar playing `pattern` on `grid` (strokes a little late, as detected)."""
    out = []
    for k, t in enumerate(G.bar_slots(bar, grid, ts)):
        sym = G.pattern_at(pattern, k)
        if sym == "-" or k in skip:
            continue
        kind = "mute" if sym == "X" else "strum"
        d = "D" if sym in ("X", "B") else sym
        if kind_of:
            kind, d = kind_of
        out.append({"t": r3(t + late), "slot": k, "dir": d, "kind": kind, "conf": conf,
                    "vel": 0.8 if d == "D" else 0.6})
    return out


def bar_strum(bar, grid, ts, conf, style, evs):
    n = G.bar_slot_count(bar, grid, ts)
    pat = ["-"] * n
    for e in evs:
        if e["kind"] != "pluck":
            pat[e["slot"]] = "X" if e["kind"] == "mute" else e["dir"]
    return {"grid": grid, "conf": conf, "style": style, "pattern": "".join(pat), "events": evs}


def fixture(truth, bars):
    ts = truth["time_signature"]
    pre16 = "D-DUX-DUD-DUX-DU"
    tri = "D-UD-UD-UD-U"
    plan = [  # name, first bar, end bar, section strum, per-bar (grid, conf, style, events fn)
        ("Intro", 0, 2,
         {"pattern": PATTERN, "grid": 8, "source": "preset", "confidence": 0.0, "level": "low", "style": "none",
          "detected": None, "swing": 0.5, "bars_used": 0, "reason": "no_bars"},
         lambda b: (8, 0.0, "none", [])),
        ("Verse", 2, 6,
         {"pattern": PATTERN, "grid": 8, "source": "auto", "confidence": 0.86, "level": "high", "style": "strum",
          "detected": PATTERN, "swing": 0.5, "bars_used": 4},
         lambda b: (8, 0.85, "strum", events(b, PATTERN, 8, ts, 0.9, skip=(3,) if b["index"] == 3 else ()))),
        ("Pre-Chorus", 6, 10,
         {"pattern": pre16, "grid": 16, "source": "auto", "confidence": 0.55, "level": "medium", "style": "strum",
          "detected": pre16, "swing": 0.5, "bars_used": 4},
         lambda b: (16, 0.6, "strum", events(b, pre16, 16, ts, 0.7))),
        ("Chorus", 10, 14,
         {"pattern": tri, "grid": 12, "source": "auto", "confidence": 0.78, "level": "high", "style": "strum",
          "detected": tri, "swing": 0.5, "bars_used": 4},
         lambda b: (12, 0.8, "strum", events(b, tri, 12, ts, 0.85))),
        ("Bridge", 14, 18,
         {"pattern": PATTERN, "grid": 8, "source": "preset", "confidence": 0.6, "level": "medium",
          "style": "arpeggio", "detected": None, "swing": 0.5, "bars_used": 4, "reason": "arpeggio"},
         lambda b: (8, 0.6, "arpeggio", events(b, "DDDDDDDD", 8, ts, 0.6, kind_of=("pluck", None)))),
        ("Outro", 18, 20,
         {"pattern": PATTERN, "grid": 8, "source": "preset", "confidence": 0.22, "level": "low", "style": "strum",
          "detected": "D---D---", "swing": 0.5, "bars_used": 2, "reason": "low_confidence"},
         lambda b: (8, 0.3, "strum", events(b, "D---D---", 8, ts, 0.4))),
    ]
    out_bars = [{k: v for k, v in b.items() if not k.startswith("_")} for b in bars]
    sections = []
    for name, a, z, sec, fn in plan:
        start = 0.0 if a == 0 else out_bars[a]["start"]
        end = out_bars[z]["start"] if z < len(out_bars) else round(truth["duration"], 3)
        s = {"name": name, "start": start, "end": end, "label": name, "strum": sec}
        if name == "Chorus":
            s["strum_user"] = {"pattern": PATTERN, "grid": 8}
        sections.append(s)
        for i in range(a, z):
            g, c, style, evs = fn(out_bars[i])
            out_bars[i]["strum"] = bar_strum(out_bars[i], g, ts, c, style, evs)

    lyrics = []
    for n, ln in enumerate(truth["lyrics"]):
        ws = ln["words"]
        words = []
        for j, w in enumerate(ws):
            end = ws[j + 1]["start"] if j + 1 < len(ws) else w["start"] + 0.6
            words.append({"text": w["text"], "start": r3(w["start"]), "end": r3(end - 0.02),
                          "uncertain": False, "score": 1.0})
        lyrics.append({"line": ln["line"], "section": LYRIC_SECTIONS[n], "uncertain": False, "confidence": 1.0,
                       "words": words})
    return {
        "version": 1, "title": "strum_fixture", "duration": round(truth["duration"], 3), "time_signature": ts,
        "tempo": 92.0, "key": truth.get("key", "D"), "capo": 0, "strum": PATTERN, "language": "zh",
        "analysis": {"beat_backend": "truth", "chord_backend": "truth", "device": "none",
                     "generator": "tests/make_strum_fixture.py", "seconds": {}},
        "strum_analysis": {"version": 1, "source": "guitar_stem", "backend": "fixture", "pattern_backend": "fixture",
                           "separation": "htdemucs_6s", "guitar_presence": 0.8, "guitar_share": 0.12,
                           "guitar_activity": 0.8, "stem_shares": {"drums": 0.3, "bass": 0.2, "other": 0.05,
                                                                   "vocals": 0.3, "guitar": 0.12, "piano": 0.03},
                           "grid": 8, "swing": 0.5, "seconds": {}},
        "sections": sections, "bars": out_bars, "lyrics": lyrics,
    }


def main(out_dir):
    out_dir = Path(out_dir)
    truth = json.loads((out_dir / "test_song.truth.json").read_text(encoding="utf-8"))
    bars = bars_from_truth(truth)
    for name, doc in (("test_song.strum_truth.json", strum_truth(truth, bars)),
                      ("strum_fixture.timeline.json", fixture(truth, bars))):
        (out_dir / name).write_bytes((json.dumps(doc, ensure_ascii=False, indent=1) + "\n").encode("utf-8"))
        print(f"wrote {out_dir / name}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else ROOT / "tests" / "data")
