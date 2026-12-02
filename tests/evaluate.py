"""Compare an AutoStrum timeline.json against ground truth (acceptance criteria).

    python tests/evaluate.py song.timeline.json truth.json lyrics.txt [--sample 20]

Truth format = tests/make_test_song.py output. For a real song, write a truth.json by hand
with "downbeats": [...] and "lyrics": [{"line":..,"words":[{"text","start"}]}] (only the
words you checked need a start; others may be null).
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from autostrum.align import parse_lyrics  # noqa: E402
from autostrum.chordutil import parse_chord  # noqa: E402


def bar_regularity(bars, ts, tol=0.35, win=4):
    """Irregular bars in a timeline (no ground truth needed). Pickup bars and a short final
    bar (the song simply ends) are not counted. Returns a dict with bar indices:
      wrong_beats  bars whose beat count != ts
      length_off   bars whose length is off by > tol from the song's median bar length or
                   from the median of the +-win bars around it (catches a stretch tracked at
                   double tempo even when it happens to have ts beats per bar)
    """
    body = [b for b in bars if not b.get("pickup")]
    if body and len(body[-1]["beats"]) < ts:
        body = body[:-1]
    n = len(body)
    if not n:
        return {"n": 0, "wrong_beats": [], "length_off": [], "wrong_ratio": 0.0, "length_ratio": 0.0}
    dur = np.array([b["end"] - b["start"] for b in body])
    med = float(np.median(dur))
    wrong = [b["index"] for b in body if len(b["beats"]) != ts]
    off = [b["index"] for i, b in enumerate(body)
           if abs(dur[i] / med - 1) > tol or abs(dur[i] / np.median(dur[max(0, i - win):i + win + 1]) - 1) > tol]
    return {"n": n, "wrong_beats": wrong, "length_off": off,
            "wrong_ratio": len(wrong) / n, "length_ratio": len(off) / n}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("timeline")
    ap.add_argument("truth")
    ap.add_argument("lyrics")
    ap.add_argument("--sample", type=int, default=20)
    a = ap.parse_args()
    tl = json.loads(Path(a.timeline).read_text(encoding="utf-8"))
    tr = json.loads(Path(a.truth).read_text(encoding="utf-8"))
    ok = True

    # 1. bar lines
    starts = np.array([b["start"] for b in tl["bars"] if not b.get("pickup")])
    errs = []
    for d in tr.get("downbeats", []):
        errs.append(np.min(np.abs(starts - d)) if len(starts) else 9)
    errs = np.array(errs)
    if len(errs):
        within = (errs < 0.060).mean()
        print(f"[bars] {len(starts)} detected vs {len(errs)} true | mean err {errs.mean()*1000:.1f} ms"
              f" | max {errs.max()*1000:.1f} ms | <60ms: {within*100:.0f}%")
        ok &= bool(errs.max() < 0.060)
    print(f"[meter] detected {tl['time_signature']}/4 (truth {tr.get('time_signature')}/4)")
    reg = bar_regularity(tl["bars"], tl["time_signature"])
    print(f"[bars] irregular: beats != {tl['time_signature']} in {len(reg['wrong_beats'])}/{reg['n']}"
          f" ({reg['wrong_ratio']*100:.0f}%) {reg['wrong_beats'][:10]} | length off >35%:"
          f" {len(reg['length_off'])}/{reg['n']} ({reg['length_ratio']*100:.0f}%) {reg['length_off'][:10]}")
    tb, tdb = tr.get("beats"), tr.get("downbeats")
    if tb and tdb:  # synthetic truth: every bar between true downbeats is regular -> expect none
        ts_true = tr.get("time_signature", 4)
        true_irr = sum(1 for a, b in zip(tdb, tdb[1:]) if sum(a - 1e-6 <= x < b - 1e-6 for x in tb) != ts_true)
        ok &= len(reg["wrong_beats"]) <= true_irr and len(reg["length_off"]) <= true_irr

    # 2. lyrics text identity
    src = parse_lyrics(Path(a.lyrics).read_text(encoding="utf-8-sig"))
    same = len(src) == len(tl["lyrics"]) and all(
        s["line"] == t["line"] == "".join(w["text"] for w in t["words"]) for s, t in zip(src, tl["lyrics"]))
    print(f"[text] output lyrics identical to input: {same}")
    ok &= same

    # 3. word starts
    pairs = []
    for tline, pline in zip(tr["lyrics"], tl["lyrics"]):
        for tw, pw in zip(tline["words"], pline["words"]):
            if tw.get("start") is not None:
                pairs.append((tw["text"], tw["start"], pw["start"], pw.get("uncertain", False)))
    e = np.array([abs(p[2] - p[1]) for p in pairs])
    if len(e):
        print(f"[words] {len(e)} tokens | mean |err| {e.mean()*1000:.0f} ms | median {np.median(e)*1000:.0f} ms"
              f" | <120ms: {(e < 0.12).mean()*100:.0f}% | max {e.max()*1000:.0f} ms")
        random.seed(0)
        samp = random.sample(pairs, min(a.sample, len(pairs)))
        se = np.array([abs(p[2] - p[1]) for p in samp])
        print(f"[words] random sample of {len(samp)}: <120ms {(se < 0.12).mean()*100:.0f}%"
              f" (mean {se.mean()*1000:.0f} ms)")
        for t, s, p, u in sorted(samp, key=lambda x: x[1]):
            print(f"   {t}  truth {s:7.3f}  got {p:7.3f}  err {abs(p-s)*1000:5.0f} ms{'  (uncertain)' if u else ''}")
        ok &= bool((se < 0.12).all())

    # 4. chords (informational: errors are expected)
    if tr.get("chords"):
        hits = 0
        hits_triad = 0
        for c in tr["chords"]:
            bars = [b for b in tl["bars"] if b["start"] <= c["time"] + 0.08]
            if not bars:
                continue
            bar = bars[-1]
            ab = min(range(len(bar["beats"])), key=lambda i: abs(bar["beats"][i] - c["time"]))
            got = None
            for ch in bar["chord_changes"]:
                if ch["at_beat"] <= ab:
                    got = ch["chord"]
            pt, pg = parse_chord(c["chord"]), parse_chord(got or "N")
            hits += pt == pg
            if pt and pg:
                tri = lambda q: "m" if q in ("m", "m7") else "M"  # noqa: E731
                hits_triad += pt[0] == pg[0] and tri(pt[1]) == tri(pg[1])
        n = len(tr["chords"])
        print(f"[chords] exact (incl. quality+bass): {hits}/{n} = {hits/n*100:.0f}%"
              f" | root+maj/min: {hits_triad}/{n} = {hits_triad/n*100:.0f}% | key {tl['key']}"
              f" (truth {tr.get('key')})")
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
