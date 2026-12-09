"""Compare an KaraStrum timeline with a reference chord answer (see reference.py).

References like Chordify give one chord per beat but no timestamps, so the two beat
sequences are aligned by chord agreement: a global beat offset first, then local re-syncs
(+-4 beats per 16-beat window) to survive beat-tracker drift, and a check for double/half
tempo (one tracker counting twice as many beats).

Scores (fractions of reference beats):
  exact   same root, simplified quality and bass (enharmonics equal)
  majmin  same root and same major/minor family, bass ignored (MIREX "majmin"-like)
  root    same root
"""
from __future__ import annotations

import numpy as np

from .chordutil import parse_chord
from .reference import bar_cell


def timeline_beat_chords(tl: dict):
    """Expand a timeline's bars into (beat_time, chord) per detected beat."""
    out = []
    for bar in tl["bars"]:
        ch = bar.get("chord_changes") or [{"at_beat": 0, "chord": bar.get("chord", "N")}]
        for i, t in enumerate(bar["beats"]):
            cur = ch[0]["chord"]
            for c in ch:
                if c["at_beat"] <= i:
                    cur = c["chord"]
            out.append((float(t), cur))
    return out


def _key(c):
    p = parse_chord(c)
    if p is None:
        return None
    root, q, bass = p
    fam = "min" if q in ("m", "m7") else "maj"
    return root, q, bass, fam


def _match_arrays(a, b):
    """Vectorised match levels between two equal-length key lists -> (exact, majmin, root)."""
    ex = np.array([x == y for x, y in zip(a, b)])
    mm = np.array([(x is None and y is None) or (x is not None and y is not None and x[0] == y[0] and x[3] == y[3])
                   for x, y in zip(a, b)])
    rt = np.array([(x is None and y is None) or (x is not None and y is not None and x[0] == y[0])
                   for x, y in zip(a, b)])
    return ex, mm, rt


def _dtw_align(ours_keys, ref_keys, step_pen=0.25, skip_pen=1.0):
    """Map every reference beat -> one of our beats by dynamic time warping on chord agreement.

    Steps: 1 ref beat : 1 of ours (free), 2 ref : 1 ours and 1 ref : 2 ours (the reference's
    beat grid may run at double / half speed in some sections, e.g. Chordify), or skipping a
    beat on either side. Cost of pairing = 1 - majmin agreement (0.5 if only the root agrees).
    """
    n_r, n_o = len(ref_keys), len(ours_keys)

    def cost(x, y):
        if x is None and y is None:
            return 0.0
        if x is None or y is None:
            return 1.0
        if x[0] == y[0] and x[3] == y[3]:
            return 0.0 if x[1:3] == y[1:3] else 0.1
        return 0.5 if x[0] == y[0] else 1.0

    C = np.array([[cost(r, o) for o in ours_keys] for r in ref_keys])
    INF = 1e18
    D = np.full((n_r + 1, n_o + 1), INF)
    D[0, :] = 0.0  # the reference may start anywhere in our sequence (free leading beats)
    D[:, 0] = np.arange(n_r + 1) * skip_pen
    B = np.zeros((n_r + 1, n_o + 1), np.int8)
    for i in range(1, n_r + 1):
        ci = C[i - 1]
        for j in range(1, n_o + 1):
            best, bp = D[i - 1, j - 1] + ci[j - 1], 0
            if i >= 2:
                v = D[i - 2, j - 1] + ci[j - 1] + C[i - 2, j - 1] + step_pen
                if v < best:
                    best, bp = v, 1
            if j >= 2:
                v = D[i - 1, j - 2] + ci[j - 1] + step_pen
                if v < best:
                    best, bp = v, 2
            v = D[i - 1, j] + skip_pen
            if v < best:
                best, bp = v, 3
            v = D[i, j - 1] + skip_pen * 0.5
            if v < best:
                best, bp = v, 4
            D[i, j] = best
            B[i, j] = bp
    mapping = np.full(n_r, -1)
    i, j = n_r, int(np.argmin(D[n_r, 1:]) + 1)  # free trailing beats on our side
    while i > 0 and j > 0:
        bp = B[i, j]
        if bp == 0:
            mapping[i - 1] = j - 1
            i, j = i - 1, j - 1
        elif bp == 1:
            mapping[i - 1] = mapping[i - 2] = j - 1
            i, j = i - 2, j - 1
        elif bp == 2:
            mapping[i - 1] = j - 1
            i, j = i - 1, j - 2
        elif bp == 3:
            i -= 1
        else:
            j -= 1
    return mapping


def compare_timeline(tl: dict, ref: dict) -> dict:
    ob = timeline_beat_chords(tl)
    ours_labels = [c for _, c in ob]
    ref_labels = ref["beats"]
    ref_keys = [_key(c) for c in ref_labels]
    beats, labels = ob, ours_labels
    keys = [_key(c) for c in labels]
    mapping = _dtw_align(keys, ref_keys)
    aligned = [keys[j] if j >= 0 else ("__none__",) for j in mapping]
    ex, mm, rt = _match_arrays(ref_keys, aligned)
    valid = mapping[mapping >= 0]
    off = int(valid[0]) if len(valid) else 0
    steps = np.diff(valid) if len(valid) > 1 else np.array([1])
    mode = f"dtw (ref beats per our beat ~{len(ref_keys) / max(1, len(set(valid.tolist()))):.2f})"

    bpb = ref["beats_per_bar"]
    rows = []
    bar_hits = 0
    for b, ref_bar in enumerate(ref["bars"]):
        idx = range(b * bpb, b * bpb + len(ref_bar))
        ours_bar = [labels[mapping[i]] if mapping[i] >= 0 else "-" for i in idx]
        t = next((beats[mapping[i]][0] for i in idx if mapping[i] >= 0), None)
        match = bool(all(ex[i] for i in idx))
        bar_hits += match
        rows.append({"bar": b + 1, "time": None if t is None else round(t, 2),
                     "ours": bar_cell(ours_bar), "ref": bar_cell(list(ref_bar)), "match": match,
                     "majmin_match": bool(all(mm[i] for i in idx))})
    ours_present = sorted({c for c in labels if c != "N"})
    ref_present = sorted({c for c in ref_labels if c != "N"})
    return {
        "mode": mode,
        "offset_beats": int(off),
        "beat_accuracy": {"exact": round(float(ex.mean()), 4), "majmin": round(float(mm.mean()), 4),
                          "root": round(float(rt.mean()), 4)},
        "bar_accuracy": round(bar_hits / max(1, len(rows)), 4),
        "key": {"ours": tl.get("key"), "ref": ref.get("key")},
        "n_beats": {"ours": len(ours_labels), "ref": len(ref_labels)},
        "chords": {"ours": ours_present, "ref": ref_present},
        "rows": rows,
    }


def report_text(rep: dict, max_rows: int | None = None) -> str:
    a = rep["beat_accuracy"]
    lines = [
        f"key ours={rep['key']['ours']} ref={rep['key']['ref']} | beats ours={rep['n_beats']['ours']} "
        f"ref={rep['n_beats']['ref']} (mode {rep['mode']}, offset {rep['offset_beats']})",
        f"beat accuracy: exact {a['exact']*100:.1f}% | majmin {a['majmin']*100:.1f}% | root {a['root']*100:.1f}%"
        f" | bars fully exact {rep['bar_accuracy']*100:.1f}%",
        "",
        " bar   time   reference        ours",
    ]
    for r in rep["rows"][:max_rows]:
        mark = "  " if r["match"] else (" ~" if r["majmin_match"] else " X")
        t = f"{r['time']:6.1f}" if r["time"] is not None else "     -"
        lines.append(f"{r['bar']:>4} {t}{mark} {r['ref']:<16} {r['ours']}")
    return "\n".join(lines)
