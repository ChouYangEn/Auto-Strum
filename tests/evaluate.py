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


def _majmin(c):
    """(root, "m" | "M") of a chord label, None for N / unparsable (evaluate's root + maj/min level)."""
    p = parse_chord(c or "N")
    return None if p is None else (p[0], "m" if p[1] in ("m", "m7") else "M")


def beat_chords(tl):
    """Per detected beat: (time, chord, conf or None) from the bars' chord_changes (no conf = certain)."""
    out = []
    for bar in tl["bars"]:
        ch = bar.get("chord_changes") or [{"at_beat": 0, "chord": bar.get("chord", "N")}]
        for i, t in enumerate(bar["beats"]):
            cur = ch[0]
            for c in ch:
                if c["at_beat"] <= i:
                    cur = c
            out.append((float(t), cur["chord"], cur.get("conf")))
    return out


def chord_conf_pairs(tl, truth):
    """Chord confidence against a synthetic truth, per detected beat inside the truth's chords:
    (correct at root + maj/min, conf). Beats before the first true chord or after the song's last true
    beat are left out."""
    tc = sorted(truth.get("chords") or [], key=lambda c: c["time"])
    if not tc:
        return []
    tb = truth.get("beats") or []
    last = tb[-1] + (tb[-1] - tb[-2]) if len(tb) > 1 else float("inf")
    out = []
    for t, chord, conf in beat_chords(tl):
        if t < tc[0]["time"] - 0.1 or t >= last - 0.1:
            continue
        want = [c for c in tc if c["time"] <= t + 0.1][-1]["chord"]
        out.append((_majmin(want) == _majmin(chord), 1.0 if conf is None else float(conf)))
    return out


def reference_conf_pairs(tl, ref):
    """The same for a real song's reference answer (<slug>.reference.json, one chord per beat, no times):
    the reference beats are mapped onto the detected ones as autostrum/compare.py does (DTW on chord
    agreement); one pair per mapped reference beat, N = N counts as correct (compare.py's majmin)."""
    from autostrum.compare import _dtw_align, _key

    ob = beat_chords(tl)
    mapping = _dtw_align([_key(c) for _, c, _ in ob], [_key(c) for c in ref["beats"]])
    out = []
    for i, j in enumerate(mapping):
        if j >= 0:
            out.append((_majmin(ref["beats"][i]) == _majmin(ob[j][1]), 1.0 if ob[j][2] is None else float(ob[j][2])))
    return out


def auc(pairs):
    """P(conf of a correct unit > conf of a wrong one), ties 1/2 (Mann-Whitney); None without both kinds."""
    good = np.array([c for ok, c in pairs if ok])
    bad = np.array([c for ok, c in pairs if not ok])
    if not len(good) or not len(bad):
        return None
    allc = np.concatenate([good, bad])
    order = allc.argsort(kind="mergesort")
    ranks = np.empty(len(allc))
    ranks[order] = np.arange(1, len(allc) + 1)
    for v in np.unique(allc):  # average ranks of ties
        m = allc == v
        ranks[m] = ranks[m].mean()
    return float((ranks[:len(good)].sum() - len(good) * (len(good) + 1) / 2) / (len(good) * len(bad)))


def conf_metrics(pairs, low):
    """The chord-confidence gates (docs/architecture.md): error rate of the units below `low` / error rate of
    the rest, AUC, share of units below `low`."""
    lo = [ok for ok, c in pairs if c < low]
    hi = [ok for ok, c in pairs if c >= low]
    e_lo = 1 - np.mean(lo) if lo else None
    e_hi = 1 - np.mean(hi) if hi else None
    ratio = None if e_lo is None or e_hi is None else (float("inf") if e_hi == 0 else e_lo / e_hi)
    return {"n": len(pairs), "errors": sum(1 for ok, _ in pairs if not ok), "low": len(lo),
            "low_share": len(lo) / len(pairs) if pairs else None, "err_low": e_lo, "err_rest": e_hi,
            "ratio": ratio, "auc": auc(pairs)}


def flagged_chords(tl, low):
    """(chord symbols with conf < low, chord symbols) over the bars' chord_changes, N left out."""
    ch = [c for b in tl["bars"] for c in (b.get("chord_changes") or []) if c.get("chord") not in (None, "N")]
    return sum(1 for c in ch if c.get("conf") is not None and c["conf"] < low), len(ch)


def fmt_conf(m):
    def f(v):
        return "-" if v is None else ("inf" if v == float("inf") else f"{v:.2f}")

    share = "-" if m["low_share"] is None else f"{100 * m['low_share']:.0f}%"
    return (f"{m['n']} beats, {m['errors']} wrong | below threshold {m['low']} ({share}) | error rate low "
            f"{f(m['err_low'])} / rest {f(m['err_rest'])} = ratio {f(m['ratio'])} | AUC {f(m['auc'])}")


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

    # 5. chord confidence (informational; the gates are pooled over many songs: tests/chord_bench.py --conf)
    if (tl.get("analysis") or {}).get("chord_confidence") and tr.get("chords"):
        from autostrum.chords import CHORD_LOW

        m = conf_metrics(chord_conf_pairs(tl, tr), CHORD_LOW)
        k, n = flagged_chords(tl, CHORD_LOW)
        print(f"[chord conf] conf < {CHORD_LOW}: {k}/{n} chords shown as unsure"
              f" ({100 * k / max(1, n):.0f}%) | per beat (root+maj/min): {fmt_conf(m)}")
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
