"""Reference chord answers ("answer cleaner").

Accepted inputs (auto-detected):
  * Chordify-style chord-grid HTML: one <div class="chord" data-handle="Bb:maj" data-i="0"> per
    beat, bar length from the container class "barlength-N".
  * Plain bar text:  "| Bb | Bb | Cm7 F | Bb |"  (one cell per bar; several chords in a cell
    split the bar evenly; "." or "%" repeats the previous chord). Lines / blank lines ignored.
  * A .mst chord sheet (MuSheefect v1 / v2, AutoStrum's own export): a ``title:`` / ``key:`` /
    ``mst:`` line or ``[G]字`` chord-lyric lines -> autostrum.mst_import.parse_mst (which also
    returns the lyrics, section order, tempo and capo of the sheet).

Output (JSON-serialisable dict):
  {"source", "beats_per_bar", "key", "beats": [chord per beat], "bars": [[chord per beat], ...],
   "changes": [{"beat", "chord"}]}
Chords are normalised to AutoStrum's vocabulary (maj/min/7/maj7/m7/sus4/sus2 + slash bass)
and spelled with flats/sharps according to the estimated key.
"""
from __future__ import annotations

import html
import re

from .chordutil import estimate_key, normalize_label, respell


def _from_grid_html(raw: str):
    m = re.search(r"barlength-(\d+)", raw)
    bpb = int(m.group(1)) if m else 4
    beats = []
    for tag in re.finditer(r"<div\b[^>]*\bclass=\"chord\b[^\"]*\"[^>]*>", raw):
        t = tag.group(0)
        h = re.search(r'data-handle="([^"]*)"', t)
        if not h:
            continue  # trailing empty cell
        i = re.search(r'data-i="(\d+)"', t)
        beats.append((int(i.group(1)) if i else len(beats), html.unescape(h.group(1))))
    beats.sort()
    return [lab for _, lab in beats], bpb, "chord-grid-html"


def _from_bar_text(raw: str, bpb: int = 4):
    cells = [c.strip() for c in re.split(r"\|", raw) if c.strip()]
    beats, prev = [], "N"
    for cell in cells:
        toks = cell.split()
        n = len(toks)
        per = []
        for k in range(bpb):
            tok = toks[min(n - 1, k * n // bpb)]
            per.append(prev if tok in (".", "%", "/") else tok)
            if tok not in (".", "%", "/"):
                prev = tok
        # a "." inside a cell continues the last real chord of that cell
        for k in range(1, bpb):
            if toks[min(n - 1, k * n // bpb)] in (".", "%", "/"):
                per[k] = per[k - 1]
        beats += per
        prev = per[-1]
    return beats, bpb, "bar-text"


def clean_reference(raw: str, beats_per_bar: int | None = None) -> dict:
    raw = raw.strip()
    if "data-handle" not in raw:
        from .mst_import import looks_like_mst, parse_mst

        if looks_like_mst(raw):
            return parse_mst(raw, beats_per_bar)
    if "data-handle" in raw:
        labels, bpb, source = _from_grid_html(raw)
    else:
        labels, bpb, source = _from_bar_text(raw, beats_per_bar or 4)
    if beats_per_bar:
        bpb = beats_per_bar
    if not labels:
        raise ValueError("看不出任何和弦（支援 Chordify 和弦格 HTML、| C | G | 小節文字或 .mst 和弦譜）")
    norm = [normalize_label(l) for l in labels]
    key = estimate_key([(c, 1.0) for c in norm])
    norm = [respell(c, key) if c != "N" else "N" for c in norm]
    bars = [norm[i:i + bpb] for i in range(0, len(norm), bpb)]
    changes, prev = [], None
    for i, c in enumerate(norm):
        if c != prev:
            changes.append({"beat": i, "chord": c})
            prev = c
    return {"source": source, "beats_per_bar": bpb, "key": key, "beats": norm,
            "bars": bars, "changes": changes}


def summary(ref: dict) -> dict:
    distinct = []
    for c in ref["beats"]:
        if c not in distinct:
            distinct.append(c)
    return {"key": ref["key"], "beats": len(ref["beats"]), "bars": len(ref["bars"]),
            "beats_per_bar": ref["beats_per_bar"], "chords": distinct, "source": ref["source"]}


def bar_cell(beats: list) -> str:
    """Compress one bar's per-beat chords: 'Bb', 'Cm7 F' (halves) or 'G . D .' (per beat)."""
    n = len(beats)
    if all(b == beats[0] for b in beats):
        return beats[0]
    if n % 2 == 0 and all(b == beats[0] for b in beats[: n // 2]) and all(
            b == beats[n // 2] for b in beats[n // 2:]):
        return f"{beats[0]} {beats[n // 2]}"
    out = [beats[0]] + ["." if beats[i] == beats[i - 1] else beats[i] for i in range(1, n)]
    return " ".join(out)


def chart_text(ref: dict, per_line: int = 4) -> str:
    cells = [bar_cell(b) for b in ref["bars"]]
    lines = []
    for i in range(0, len(cells), per_line):
        row = cells[i:i + per_line]
        lines.append(f"{i + 1:>3}  | " + " | ".join(f"{c:<9}" for c in row) + " |")
    return "\n".join(lines)
