"""Step A5b: each section's representative strum pattern, with a confidence and a fallback.

Interface (fixed by the core branch; docs/strum.md is the contract):

    summarize_sections(sections, bars, result, ts, default, *, presence=None) -> [SectionStrum]

One SectionStrum per timeline section, written to timeline sections[i].strum. `result` is
strum.detect_strums()'s StrumResult (None when the song has no usable guitar), `default` the
song's default pattern (timeline "strum", the user's --strum), `presence` the guitar_presence()
dict of separate.separate_stems().

What the player shows (resolve_section_strum, mirrored in player.html):
  1. sections[i].strum_user (written by the player when the user overrides)   source "user"
  2. sections[i].strum with source "auto": the detected pattern               source "auto"
     (level "medium" is shown as a guess)
  3. otherwise the song's default pattern                                     source "preset"
The analyser only writes source "auto" or "preset"; "preset" carries `reason` and, when there
was something to guess, the guess in `detected`.

Method (backend "library"; docs/strum.md "段落歸納"):
  bars     the section's regular bars with guitar (no pickup / irregular / silent bar), on the
           grid most of them use. Every slot of every bar becomes a log-likelihood ratio of
           "-" / D / U / X against a background, from the detector's hit / down / mute
           (only hit tells a stroke from a rest; down and mute choose among strokes).
  score    a pattern's score is the sum over bars of a robust per-bar term: a bar either plays
           the pattern or, with prior OUTLIER, something else (a fill, a break, the last bar),
           so a few odd bars cost a bounded amount instead of pulling the answer. Bars of
           same-name sections (Chorus, Chorus 2 ...) join with weight POOL. Detector errors
           are correlated between bars, so the evidence is scaled to an effective number of
           bars (RHO): twenty bars are not twenty independent witnesses.
  prior    patterns of the library (strum_presets) cost only LIB_PENDULUM per stroke against
           the hand's pendulum (a tie-break: when the sound cannot tell D from U, DUDUDUDU beats
           DDDDDDDD); any other pattern costs FREE, plus NEAR per slot of distance from the
           nearest preset, plus PENDULUM_COST per stroke against the pendulum, so a near-miss
           of a preset snaps to it unless the bars consistently say otherwise.
  search   library + per-bar and averaged patterns as seeds, slot-by-slot hill climbing from
           the best of them; the winner is the detected pattern (a 16 / 12 grid pattern that
           only uses 8th / quarter positions is written on the 8 grid).
  confidence  posterior of the winner among every pattern looked at (all one-slot variants
           of the leaders included) ** POST_POWER x how well the section's own bars agree with
           it (strokes of the bar's own best reading vs the pattern's, a stroke without
           direction evidence agreeing with D and U alike, the worst quarter of the bars left
           out; ramp AGREE) x a guitar presence factor (x MIXED_FACTOR for a mixed
           strum / arpeggio section). The posterior says "better than the alternatives", the
           agreement "actually played in most bars": pooling many inconsistent bars can make
           the first high, never the second. Calibrated on synthetic per-slot probabilities
           (tests/pattern_unit.py --curve): high >= 0.70 was right on 100 % of the slots,
           medium on about 93 %.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Sequence

import numpy as np

from . import grid as G
from . import strum_presets as SP

BACKEND = "library"
SOURCES = ("auto", "preset", "user")
LEVELS = ("high", "medium", "low")
REASONS = ("no_guitar", "no_bars", "no_strokes", "low_confidence", "arpeggio", "error")
HIGH = 0.70     # confidence >= HIGH: adopt
MEDIUM = 0.40   # MEDIUM <= confidence < HIGH: adopt, shown as a guess; below: fall back to the default

# ---- tuning (see the module doc; calibrated with tests/pattern_unit.py) ----
SYMS = "-DUX"                         # symbols the detector can tell apart (B is heard as D)
BACKGROUND = np.log([0.5, 0.225, 0.225, 0.05])  # "-" D U X of an arbitrary slot
CLIP_HIT = (0.03, 0.97)               # the detector's probabilities are kept off 0 / 1
CLIP_DIR = (0.05, 0.95)
CLIP_MUTE = (0.02, 0.98)
TEMP = 0.6                            # weight of one bar's per-slot evidence
OUTLIER = 0.25                        # prior share of bars that play something else
POOL = 0.5                            # weight of the bars of same-name sections
RHO = 0.15                            # bar-to-bar correlation of detector errors
FREE = 1.5                            # log-prior cost of a pattern outside the library ...
NEAR = 1.0                            # ... plus this per slot away from the nearest preset (max 3)
PENDULUM_COST = 0.5                   # ... plus this per stroke against the pendulum
LIB_PENDULUM = 0.05                   # a library pattern: this per stroke against the pendulum (so
                                      # when the sound cannot tell D from U, the alternating version
                                      # of a pattern wins over e.g. the all-down one, not the order)
POST_POWER = 0.75                     # confidence = posterior ** POST_POWER x ...
AGREE = (0.3, 0.6)                    # ... x agreement of the bars' strokes with it: 0 at 0.3, 1 from 0.6
AGREE_TRIM = 0.25                     # agreement ignores the worst quarter of the bars (fills)
PRESENCE_FLOOR = 0.5                  # ... x min(1, PRESENCE_FLOOR + guitar presence)
MIXED_FACTOR = 0.8                    # ... x this for a mixed strum / arpeggio section
ARPEGGIO_SHARE = 0.6                  # share of arpeggio bars that makes a section "arpeggio"
STRUM_SHARE = 0.75                    # share of strum bars that makes it "strum" (else "mixed")
_IDX = {s: i for i, s in enumerate(SYMS)}


@dataclass
class SectionStrum:
    """A section's strum pattern (timeline: sections[i].strum)."""
    pattern: str                 # what to play: the detected pattern (auto) or the default (preset)
    grid: int                    # 8 | 12 | 16 of `pattern`
    source: str                  # "auto" | "preset"  ("user" only comes from strum_user)
    confidence: float = 0.0      # 0..1 confidence in `detected`
    level: str = "low"           # confidence_level(confidence)
    style: str = "none"          # "strum" | "arpeggio" | "mixed" | "none"
    detected: str | None = None  # the analyser's guess (full bar on `detected_grid`), even when not adopted
    detected_grid: int | None = None
    swing: float = G.STRAIGHT
    bars_used: int = 0           # bars that went into the guess
    reason: str | None = None    # why source is "preset" (REASONS)

    def to_json(self) -> dict:
        d = {"pattern": self.pattern, "grid": self.grid, "source": self.source,
             "confidence": round(float(self.confidence), 2), "level": self.level, "style": self.style,
             "detected": self.detected, "swing": round(float(self.swing), 3), "bars_used": int(self.bars_used)}
        if self.detected is not None and self.detected_grid not in (None, self.grid):
            d["detected_grid"] = self.detected_grid
        if self.reason:
            d["reason"] = self.reason
        return d

    @classmethod
    def from_json(cls, d: dict) -> "SectionStrum":
        return cls(pattern=d["pattern"], grid=int(d["grid"]), source=d["source"],
                   confidence=float(d.get("confidence", 0.0)), level=d.get("level", "low"),
                   style=d.get("style", "none"), detected=d.get("detected"),
                   detected_grid=d.get("detected_grid", d["grid"] if d.get("detected") else None),
                   swing=float(d.get("swing", G.STRAIGHT)), bars_used=int(d.get("bars_used", 0)),
                   reason=d.get("reason"))


def confidence_level(conf: float) -> str:
    return "high" if conf >= HIGH else "medium" if conf >= MEDIUM else "low"


def fallback(default: str, ts: int, reason: str, **kw) -> SectionStrum:
    """The song's default pattern for a section the analyser cannot vouch for."""
    return SectionStrum(pattern=default, grid=G.grid_of_pattern(default, ts) or G.DEFAULT_GRID,
                        source="preset", reason=reason, **kw)


# ------------------------------------------------------------------ per-slot evidence
def slot_evidence(hit, down, mute) -> np.ndarray:
    """(slots, 4) log-likelihood ratios of "-", D, U, X on each slot, from the detector's
    P(stroke), P(down | stroke), P(mute | stroke), against a slot of an arbitrary pattern
    (BACKGROUND), so that a bar that plays something else scores about 0.

    Only `hit` tells a stroke from a rest (odds h / (1 - h), the detector's own threshold 0.5);
    `down` and `mute` only choose among the strokes (the likelier kind gets factor 1, the other
    its odds), because the detector reports them on empty slots too (e.g. the pendulum prior)
    and they say nothing about whether there is a stroke."""
    def arr(x, fill, lo_hi):
        a = np.full(len(hit), fill) if x is None else np.nan_to_num(np.asarray(x, float), nan=fill)
        return np.clip(a, *lo_hi)

    h, d, m = arr(hit, 0.0, CLIP_HIT), arr(down, 0.5, CLIP_DIR), arr(mute, 0.0, CLIP_MUTE)
    odds = h / (1 - h)
    dmax, mmax = np.maximum(d, 1 - d), np.maximum(m, 1 - m)
    lik = np.stack([np.ones_like(h), odds * (1 - m) / mmax * d / dmax,
                    odds * (1 - m) / mmax * (1 - d) / dmax, odds * m / mmax], axis=1)
    return np.log(lik) - np.log(lik @ np.exp(BACKGROUND))[:, None]


def _on_grid(arr, grid: int, new: int, n: int) -> np.ndarray | None:
    """A bar's per-slot array (full-bar numbering) moved to another grid (8 <-> 16), first n
    slots; None when the grids do not nest (12 vs 8 / 16) or the bar is short."""
    if arr is None:
        return None
    a = np.asarray(arr, float)
    if grid == new:
        return a[:n] if len(a) >= n else None
    pa, pb = G.per_beat(grid), G.per_beat(new)
    if pb % pa == 0:            # coarse -> fine: the new in-between slots are empty
        step = pb // pa
        out = np.zeros(n)
        k = min(len(a), n // step)
        out[:k * step:step] = a[:k]
        return out if len(a) * step >= n else None
    if pa % pb == 0:            # fine -> coarse: keep the coarse positions
        step = pa // pb
        return a[::step][:n] if len(a) >= n * step else None
    return None


def _norm_name(name: str) -> str:
    """Section name without its repeat number: "Verse 2" / "Chorus II" / "副歌2" -> same group."""
    s = str(name or "").strip().lower()
    t = re.sub(r"(\s*[#(（]?\s*\d+\s*[)）]?|\s+[ivx]+)$", "", s).strip(" -_.:：")
    return t or s


# ------------------------------------------------------------------ section data
@dataclass
class _Section:
    grid: int | None = None
    L: np.ndarray | None = None   # (bars, slots, 4) evidence of the bars the pattern is read from
    style: str = "none"
    swing: float = G.STRAIGHT
    used: int = 0                 # regular bars with guitar (bars_used)


def _collect(idx: Sequence[int], bars: Sequence[dict], result, ts: int) -> _Section:
    regular = [result.bars[i] for i in idx
               if i < len(result.bars) and i < len(bars) and not bars[i].get("pickup")
               and not bars[i].get("irregular") and result.bars[i].hit is not None]
    played = [b for b in regular if b.style != "none"]
    sec = _Section(used=len(played))
    if not played:
        return sec
    st = Counter(b.style for b in played)
    arp = (st["arpeggio"] + 0.5 * st["mixed"]) / len(played)
    sec.style = ("arpeggio" if arp >= ARPEGGIO_SHARE else "strum" if arp <= 1 - STRUM_SHARE else "mixed")
    strum = [b for b in played if b.style != "arpeggio"]
    if not strum:
        return sec
    votes = Counter(b.grid for b in strum if b.grid in G.GRIDS)
    if not votes:
        return sec
    top = max(votes.values())
    grid = result.grid if votes.get(result.grid) == top else max(votes, key=lambda g: (votes[g], -g))
    n = G.slots_per_bar(grid, ts)
    rows, swings = [], []
    for b in strum:
        if b.grid not in G.GRIDS:
            continue
        h = _on_grid(b.hit, b.grid, grid, n)
        if h is None:
            continue
        d = _on_grid(b.down, b.grid, grid, n) if b.down is not None else None
        m = _on_grid(b.mute, b.grid, grid, n) if b.mute is not None else None
        rows.append(slot_evidence(h, d, m))
        swings.append(float(b.swing))
    if rows:
        sec.grid, sec.L, sec.swing = grid, np.stack(rows), float(np.mean(swings))
    return sec


# ------------------------------------------------------------------ scoring
def _encode(patterns: Sequence[str]) -> np.ndarray:
    return np.array([[_IDX[c] for c in SP.detectable(p)] for p in patterns], dtype=np.int64)


def _decode(row) -> str:
    return "".join(SYMS[int(k)] for k in row)


def _pendulum_row(grid: int, n: int, row) -> np.ndarray:
    """The pendulum direction (1 = D, 2 = U) the hand has on each slot for this pattern's
    feel: a 16-grid pattern without 16th off-beats is an 8th feel (the "&" is an up stroke)."""
    pb = G.per_beat(grid)
    if pb == 4 and not np.any(np.isin(row[1::2], (1, 2, 3))):
        return np.array([_IDX[G.pendulum(8, k // 2)] for k in range(n)])
    return np.array([_IDX[G.pendulum(grid, k)] for k in range(n)])


class _Scorer:
    """Objective of one section: tau * sum_b w_b log((1 - OUTLIER) e^(TEMP ll_b) + OUTLIER) + prior."""

    def __init__(self, L: np.ndarray, w: np.ndarray, lib: np.ndarray, grid: int):
        self.L, self.w, self.lib, self.grid = L, w, lib, grid
        self.n = L.shape[1]
        tot = float(w.sum())
        self.tau = 1.0 / (1.0 + max(0.0, tot - 1.0) * RHO)
        self.lib_keys = {r.tobytes() for r in lib}

    def ll(self, P: np.ndarray) -> np.ndarray:
        """(bars, patterns) sum of per-slot evidence."""
        return self.L[:, np.arange(self.n), P].sum(axis=2)

    def robust(self, ll: np.ndarray) -> np.ndarray:
        return np.logaddexp(np.log(1 - OUTLIER) + TEMP * ll, np.log(OUTLIER))

    def prior(self, P: np.ndarray) -> np.ndarray:
        out = np.zeros(len(P))
        for i, row in enumerate(P):
            pend = _pendulum_row(self.grid, self.n, row)
            against = int(np.sum(np.isin(row, (1, 2)) & (row != pend)))
            if row.tobytes() in self.lib_keys:
                out[i] = -LIB_PENDULUM * against
                continue
            d = int(np.min(np.sum(self.lib != row, axis=1))) if len(self.lib) else 3
            out[i] = -FREE - NEAR * min(d, 3) - PENDULUM_COST * against
        return out

    def score(self, P: np.ndarray) -> np.ndarray:
        return self.tau * (self.robust(self.ll(P)) * self.w[:, None]).sum(axis=0) + self.prior(P)

    def climb(self, row: np.ndarray) -> np.ndarray:
        """Slot-by-slot hill climbing from `row`."""
        row = row.copy()
        ll = self.ll(row[None])[:, 0]
        best = float(self.score(row[None])[0])
        for _ in range(12):
            moved = False
            for k in range(self.n):
                alt = np.repeat(row[None], len(SYMS), axis=0)
                alt[:, k] = np.arange(len(SYMS))
                lla = ll[:, None] - self.L[:, k, row[k]][:, None] + self.L[:, k, :]
                sc = self.tau * (self.robust(lla) * self.w[:, None]).sum(axis=0) + self.prior(alt)
                j = int(np.argmax(sc))
                if j != row[k] and sc[j] > best + 1e-9:
                    row[k], best, ll, moved = j, float(sc[j]), lla[:, j], True
            if not moved:
                break
        return row

def _neighbours(row: np.ndarray) -> np.ndarray:
    out = []
    for k in range(len(row)):
        for s in range(len(SYMS)):
            if s != row[k]:
                r = row.copy()
                r[k] = s
                out.append(r)
    return np.array(out, dtype=np.int64)


def _simplify(pattern: str, grid: int, ts: int) -> tuple[str, int]:
    """A 16-grid pattern without 16th off-beats, or a 12-grid one with strokes only on the
    beat, is written on the 8 grid (what a player reads; the strokes are the same)."""
    if grid != 8:
        p8 = SP.move(pattern, grid, 8, ts)
        if p8 is not None:
            return p8, 8
    return pattern, grid


def agreement(L: np.ndarray, row: np.ndarray) -> np.ndarray:
    """Per bar: share of the slots where the bar or the pattern has a stroke on which the bar's
    own most likely symbol is the pattern's (1 when neither has a stroke). Rests that both
    leave empty do not count, so a sparse pattern is not "agreed with" by silence. A stroke
    without direction evidence (D and U equally likely) agrees with the pattern's D or U."""
    am = np.argmax(L, axis=2)
    dirless = np.isclose(L[:, :, 1], L[:, :, 2]) & np.isin(am, (1, 2)) & np.isin(row, (1, 2))[None, :]
    am = np.where(dirless, row[None, :], am)
    out = np.ones(len(L))
    for b in range(len(L)):
        u = (row != 0) | (am[b] != 0)
        if u.any():
            out[b] = float(np.mean(am[b][u] == row[u]))
    return out


def _trimmed(v: np.ndarray) -> float:
    """Mean without the worst AGREE_TRIM of the bars (fills, a break) when there are 4 or more."""
    v = np.sort(np.asarray(v, float))
    return float(v[int(len(v) * AGREE_TRIM):].mean()) if len(v) >= 4 else float(v.mean())


def guess_pattern(L: np.ndarray, grid: int, ts: int, *, weights=None, own: int | None = None) -> dict:
    """The most likely pattern of bars with evidence L (bars, slots, 4) on `grid`.
    `weights` (per bar, default 1) and `own` (the first `own` bars are the section's own; the
    rest are same-name sections' bars) only matter for pooled sections. Returns
    {"pattern", "grid" (simplest grid), "raw" (on `grid`), "posterior", "agreement" (trimmed
    mean over the own bars), "preset" (library name or None)}."""
    nb, n = L.shape[0], L.shape[1]
    own = nb if own is None else own
    w = np.ones(nb) if weights is None else np.asarray(weights, float)
    lib_p = [SP.detectable(p.pattern) for p in SP.presets_for(ts, grid)]
    lib = _encode(sorted(set(lib_p))) if lib_p else np.zeros((0, n), dtype=np.int64)
    sc = _Scorer(L, w, lib, grid)

    # seeds: the library, every own bar's most likely pattern, the pooled and the own evidence
    seeds = [lib, np.argmax(L[:own], axis=2),
             np.argmax(np.tensordot(w, L, axes=1), axis=1)[None],
             np.argmax(L[:own].sum(axis=0), axis=1)[None]]
    cand = np.unique(np.concatenate([s for s in seeds if len(s)]).astype(np.int64), axis=0)
    first = sc.score(cand)
    order = np.argsort(-first)[:6]
    tops = np.unique(np.array([sc.climb(cand[i]) for i in order]), axis=0)
    pool = np.unique(np.concatenate([cand, tops]), axis=0)
    s_pool = sc.score(pool)
    lead = pool[np.argsort(-s_pool)[:3]]
    pool = np.unique(np.concatenate([pool] + [_neighbours(r) for r in lead]), axis=0)
    s_pool = sc.score(pool)
    b = int(np.argmax(s_pool))
    best = pool[b]
    post = np.exp(s_pool - s_pool[b])
    posterior = float(1.0 / post.sum())
    det = _decode(best)
    pre = SP.find(det, grid, ts)
    pat, g = _simplify(det, grid, ts)
    return {"pattern": pat, "grid": g, "raw": det, "posterior": posterior,
            "agreement": _trimmed(agreement(L[:own], best)), "preset": pre.name if pre else None}


def _confidence(guess: dict, style: str, presence: float) -> float:
    """posterior ** POST_POWER x agreement ramp x guitar presence factor (x mixed style)."""
    lo, hi = AGREE
    agree = min(1.0, max(0.0, (guess["agreement"] - lo) / (hi - lo)))
    pres = min(1.0, PRESENCE_FLOOR + presence)
    conf = guess["posterior"] ** POST_POWER * agree * pres * (MIXED_FACTOR if style == "mixed" else 1.0)
    return float(min(1.0, max(0.0, conf)))


# ------------------------------------------------------------------ public
def summarize_sections(sections: Sequence[dict], bars: Sequence[dict], result, ts: int, default: str,
                       *, presence: dict | None = None) -> list[SectionStrum]:
    """Representative pattern of every section (see module doc)."""
    if result is None or (presence is not None and not presence.get("present", True)):
        return [fallback(default, ts, "no_guitar") for _ in sections]
    pres = float(presence.get("presence", 1.0)) if presence else 1.0
    data = [_collect(idx, bars, result, ts) for idx in G.section_bars(sections, bars)]
    keys = [(_norm_name(s.get("name") or s.get("label") or ""), d.grid) for s, d in zip(sections, data)]
    out = []
    for i, d in enumerate(data):
        if d.used == 0:
            out.append(fallback(default, ts, "no_bars"))
            continue
        if d.L is None:  # only arpeggio bars (or bars on no usable grid): nothing to guess from
            out.append(fallback(default, ts, "arpeggio" if d.style == "arpeggio" else "no_bars",
                                style=d.style, swing=d.swing, bars_used=d.used))
            continue
        sib = [data[j].L for j in range(len(data)) if j != i and data[j].L is not None and keys[j] == keys[i]]
        L = np.concatenate([d.L] + sib) if sib else d.L
        w = np.concatenate([np.ones(len(d.L))] + [np.full(len(s), POOL) for s in sib])
        guess = guess_pattern(L, d.grid, ts, weights=w, own=len(d.L))
        conf = round(_confidence(guess, d.style, pres), 2)  # the level follows the written value
        det, dg = guess["pattern"], guess["grid"]
        common = dict(style=d.style, swing=d.swing, bars_used=d.used)
        if set(det) == {"-"}:
            out.append(fallback(default, ts, "no_strokes", **common))
            continue
        common.update(confidence=conf, level=confidence_level(conf), detected=det, detected_grid=dg)
        if d.style == "arpeggio":
            out.append(fallback(default, ts, "arpeggio", **common))
        elif common["level"] == "low":
            out.append(fallback(default, ts, "low_confidence", **common))
        else:
            out.append(SectionStrum(pattern=det, grid=dg, source="auto", **common))
    return out


def resolve_section_strum(section: dict, default: str, ts: int) -> dict:
    """What a section plays: {"pattern", "grid", "source", "confidence", "level"} by the
    priority strum_user > strum (auto) > default (see module doc). `default` is the song's
    current default pattern (the user may have changed it after the analysis)."""
    user = section.get("strum_user")
    if isinstance(user, str):
        user = {"pattern": user}
    if isinstance(user, dict) and user.get("pattern"):
        p = str(user["pattern"])
        return {"pattern": p, "grid": int(user.get("grid") or G.grid_of_pattern(p, ts) or G.DEFAULT_GRID),
                "source": "user", "confidence": 1.0, "level": "high"}
    st = section.get("strum")
    if isinstance(st, dict) and st.get("source") == "auto" and st.get("pattern"):
        return {"pattern": st["pattern"], "grid": int(st.get("grid", G.DEFAULT_GRID)), "source": "auto",
                "confidence": float(st.get("confidence", 0.0)),
                "level": st.get("level") or confidence_level(float(st.get("confidence", 0.0)))}
    return {"pattern": default, "grid": G.grid_of_pattern(default, ts) or G.DEFAULT_GRID, "source": "preset",
            "confidence": float(st.get("confidence", 0.0)) if isinstance(st, dict) else 0.0,
            "level": "low"}
