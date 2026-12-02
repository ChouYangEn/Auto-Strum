"""Strum grid geometry: where the strum slots of a bar are in time, and quantisation to them.

This is the Python side's single source for grid arithmetic (the player has its own JS copy;
docs/strum.md is the contract both follow). It is pure numpy, no audio.

Grids are named by note value, as in the timeline (`grid` field, docs/strum.md):

    8   eighth notes            2 slots per beat   "D-DU-UDU" in 4/4
    16  sixteenth notes         4 slots per beat   "D-D-DUDU-UDUD-DU" in 4/4
    12  eighth-note triplets    3 slots per beat   "D-UD-UD-UD-U" in 4/4 (shuffle / 12/8 feel)

A beat is a quarter note (time signatures are x/4, as in beats.py). Slot times are placed
between the bar's real, fitted beat times (`bar["beats"]`; the last beat runs to `bar["end"]`),
so a bar that drifts in tempo keeps its slots on the music; the song's average BPM is never
used.

Slot numbering follows player.html: slots are counted in the FULL bar, so a pickup bar whose
first beat is beat `beat_offset` starts at slot `beat_offset * per_beat`, and the slots before
it do not exist (NaN). A bar has `per_beat * max(len(beats) + beat_offset, ts)` slots: a short
irregular bar keeps the full-bar grid with its missing beats as NaN, a long one (5 beats in 4/4)
gets the extra slots. A pattern string is applied slot by slot and cycles when it is shorter
(`pattern[slot % len(pattern)]`), exactly like the player.

Swing (`swing`, 0.5 = straight) moves the off-beat eighth of every beat to `swing` of the
beat (2/3 = triplet swing); on the 16 grid it moves the "e" and "a" inside each eighth the same
way. The 12 grid ignores swing.
"""
from __future__ import annotations

from typing import Iterable, Sequence

import numpy as np

GRIDS = (8, 12, 16)
DEFAULT_GRID = 8
STRAIGHT = 0.5
SYMBOLS = "DUXB-"  # pattern symbols: Down, Up, X = muted / chuck, B = bass note, - = rest


def per_beat(grid: int) -> int:
    """Slots per beat (quarter note): 8 -> 2, 12 -> 3, 16 -> 4."""
    if grid not in GRIDS:
        raise ValueError(f"unknown grid {grid!r}; expected one of {GRIDS}")
    return grid // 4


def slots_per_bar(grid: int, ts: int) -> int:
    """Slots in a regular bar of `ts` beats."""
    return per_beat(grid) * int(ts)


def grid_of_pattern(pattern: str, ts: int) -> int | None:
    """The grid a full-bar pattern belongs to, from its length (None if it is not a full bar of
    any grid, e.g. "DU" that is meant to cycle). Unambiguous for a given ts."""
    for g in GRIDS:
        if len(pattern) == slots_per_bar(g, ts):
            return g
    return None


def beat_fractions(grid: int, swing: float = STRAIGHT) -> np.ndarray:
    """Position of each slot inside one beat, as a fraction of the beat (0 = on the beat)."""
    n = per_beat(grid)
    if n == 2:
        return np.array([0.0, swing])
    if n == 4:
        return np.array([0.0, swing / 2, 0.5, 0.5 + swing / 2])
    return np.arange(n) / n  # triplets: no swing


def bar_slot_count(bar: dict, grid: int, ts: int) -> int:
    """Number of slots of this bar (see module doc: full-bar numbering)."""
    nb = len(bar["beats"]) + int(bar.get("beat_offset", 0) or 0)
    return per_beat(grid) * max(nb, int(ts))


def bar_slots(bar: dict, grid: int, ts: int, swing: float = STRAIGHT) -> np.ndarray:
    """Time of every slot of `bar` (seconds), NaN where the bar has no beat (before a pickup's
    first beat, after the last beat of a short bar). Length = bar_slot_count()."""
    n = per_beat(grid)
    beats = [float(b) for b in bar["beats"]]
    off = int(bar.get("beat_offset", 0) or 0)
    out = np.full(bar_slot_count(bar, grid, ts), np.nan)
    frac = beat_fractions(grid, swing)
    for i, t0 in enumerate(beats):
        t1 = beats[i + 1] if i + 1 < len(beats) else float(bar["end"])
        out[(i + off) * n:(i + off + 1) * n] = t0 + frac * (t1 - t0)
    return out


def all_slots(bars: Sequence[dict], grid: int, ts: int, swing: float = STRAIGHT) -> list[np.ndarray]:
    """bar_slots() for every bar."""
    return [bar_slots(b, grid, ts, swing) for b in bars]


def slot_widths(slots: np.ndarray, bar: dict) -> np.ndarray:
    """Distance from each slot to the next one (the last real slot runs to bar["end"]); NaN where
    the slot is NaN. Used as the unit of quantisation tolerance."""
    out = np.full(len(slots), np.nan)
    real = np.flatnonzero(~np.isnan(slots))
    for a, b in zip(real, list(real[1:]) + [None]):
        nxt = slots[b] if b is not None else float(bar["end"])
        out[a] = max(1e-3, nxt - slots[a])
    return out


def quantize(times: Iterable[float], bar: dict, grid: int, ts: int, swing: float = STRAIGHT,
             tol: float = 0.5) -> list[tuple[int | None, float]]:
    """Nearest slot of `bar` for each time. Returns [(slot, deviation)], deviation in units of
    that slot's width (signed: + = late). slot is None when the time is more than `tol` widths
    away from every slot (0.5 = always snaps inside the bar)."""
    slots = bar_slots(bar, grid, ts, swing)
    width = slot_widths(slots, bar)
    real = np.flatnonzero(~np.isnan(slots))
    out = []
    for t in times:
        if not len(real):
            out.append((None, 0.0))
            continue
        k = int(real[np.argmin(np.abs(slots[real] - t))])
        dev = (float(t) - slots[k]) / width[k]
        out.append((k if abs(dev) <= tol else None, dev))
    return out


def bar_at(bars: Sequence[dict], t: float) -> int:
    """Index of the bar that contains time t (the first bar for times before it)."""
    starts = np.array([b["start"] for b in bars])
    return max(0, int(np.searchsorted(starts, t, side="right")) - 1)


def pendulum(grid: int, slot: int) -> str:
    """The hand's pendulum direction for a slot: the strumming hand keeps moving down-up at the
    grid's rate, so on the 8 and 16 grids even slots are down strokes and odd slots up strokes.
    On the 12 grid (shuffle / 12/8) the hand goes down on the beat and up on the later triplets.
    A prior only: all-down rock eighths, funk and reggae break it."""
    if per_beat(grid) == 3:
        return "D" if slot % 3 == 0 else "U"
    return "D" if slot % 2 == 0 else "U"


def pattern_at(pattern: str, slot: int) -> str:
    """Symbol a (possibly shorter, cycling) pattern puts on a slot, like the player."""
    return pattern[slot % len(pattern)] if pattern else "-"


def expand_pattern(pattern: str, n_slots: int) -> str:
    """The pattern over n_slots slots (cycled / cut)."""
    return "".join(pattern_at(pattern, k) for k in range(n_slots))


def regrid(pattern: str, grid: int, new_grid: int, ts: int) -> str | None:
    """A full-bar pattern moved to a finer grid that contains every slot of the old one
    (8 -> 16: "D-DU-UDU" -> "D---D-U---U-D-U-"); None if the old slots are not all on the new
    grid (8 <-> 12, 16 -> 8)."""
    a, b = per_beat(grid), per_beat(new_grid)
    if b % a:
        return None
    step = b // a
    full = expand_pattern(pattern, slots_per_bar(grid, ts))
    out = ["-"] * slots_per_bar(new_grid, ts)
    for k, s in enumerate(full):
        out[k * step] = s
    return "".join(out)


def section_bars(sections: Sequence[dict], bars: Sequence[dict]) -> list[list[int]]:
    """Indices of the bars of each section: bars whose start lies in [start, end) of the
    section (sections are snapped to bar starts by export.compute_sections)."""
    eps = 1e-3
    out = []
    for s in sections:
        out.append([i for i, b in enumerate(bars)
                    if s["start"] - eps <= b["start"] < s["end"] - eps])
    return out


def grid_fit(times: Sequence[float], weights: Sequence[float] | None, bars: Sequence[dict],
             grid: int, ts: int, swing: float = STRAIGHT, tol: float = 0.25) -> float:
    """Share of the (weighted) onsets that land within `tol` slot widths of a slot of `grid`.
    Finer grids always fit at least as well (16 contains 8): compare grids on the onsets that
    the coarser grid does NOT explain, or with a penalty."""
    times = np.asarray(times, float)
    if not len(times) or not len(bars):
        return 0.0
    w = np.ones(len(times)) if weights is None else np.asarray(weights, float)
    on = 0.0
    for t, wt in zip(times, w):
        bi = bar_at(bars, t)
        (k, dev), = quantize([t], bars[bi], grid, ts, swing, tol=tol)
        on += wt if k is not None else 0.0
    return float(on / max(w.sum(), 1e-12))
