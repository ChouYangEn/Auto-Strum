"""Step A5b: each section's representative strum pattern, with a confidence and a fallback.

Interface (fixed by the core branch; docs/strum.md is the contract, feat/strum-pattern fills in
the algorithm):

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

The current implementation is a placeholder that is good enough to run end to end: per-slot
probabilities of the section's regular bars are averaged and thresholded at 0.5, confidence =
decisiveness x bar-to-bar agreement x guitar presence. feat/strum-pattern replaces it (pattern
library prior, free patterns, merging same-name sections, calibrated confidence) without
changing the interface.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np

from . import grid as G

BACKEND = "naive"
SOURCES = ("auto", "preset", "user")
LEVELS = ("high", "medium", "low")
REASONS = ("no_guitar", "no_bars", "no_strokes", "low_confidence", "arpeggio", "error")
HIGH = 0.70     # confidence >= HIGH: adopt
MEDIUM = 0.40   # MEDIUM <= confidence < HIGH: adopt, shown as a guess; below: fall back to the default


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


def summarize_sections(sections: Sequence[dict], bars: Sequence[dict], result, ts: int, default: str,
                       *, presence: dict | None = None) -> list[SectionStrum]:
    """Representative pattern of every section (see module doc)."""
    if result is None or (presence is not None and not presence.get("present", True)):
        return [fallback(default, ts, "no_guitar") for _ in sections]
    pres = float(presence.get("presence", 1.0)) if presence else 1.0
    out = []
    for idx in G.section_bars(sections, bars):
        use = [result.bars[i] for i in idx
               if i < len(result.bars) and not bars[i].get("pickup") and not bars[i].get("irregular")
               and result.bars[i].grid == result.grid and result.bars[i].hit is not None
               and result.bars[i].style != "none"]
        if not use:
            out.append(fallback(default, ts, "no_bars"))
            continue
        n = G.slots_per_bar(result.grid, ts)
        hit = np.mean([b.hit[:n] for b in use], axis=0)
        down = np.mean([b.down[:n] for b in use], axis=0)
        mute = np.mean([b.mute[:n] for b in use], axis=0)
        det = "".join(("X" if mute[k] >= 0.5 else "D" if down[k] >= 0.5 else "U") if hit[k] >= 0.5 else "-"
                      for k in range(n))
        styles = [b.style for b in use]
        style = max(set(styles), key=styles.count)
        decisive = float(np.mean(np.abs(2 * hit - 1)))
        agree = float(np.mean([np.mean([a == c for a, c in zip(b.pattern(n), det)]) for b in use]))
        conf = decisive * agree * (0.5 + 0.5 * pres)
        level = confidence_level(conf)
        common = dict(confidence=conf, level=level, style=style, detected=det, detected_grid=result.grid,
                      swing=result.swing, bars_used=len(use))
        if set(det) == {"-"}:
            out.append(fallback(default, ts, "no_strokes", **common))
        elif style == "arpeggio":
            out.append(fallback(default, ts, "arpeggio", **common))
        elif level == "low":
            out.append(fallback(default, ts, "low_confidence", **common))
        else:
            out.append(SectionStrum(pattern=det, grid=result.grid, source="auto", **common))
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
