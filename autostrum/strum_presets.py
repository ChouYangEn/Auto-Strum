"""Strum pattern library: common worship / folk / pop strumming patterns with names.

Used by strum_pattern.summarize_sections() as the prior of a section's representative pattern
(a pattern in the library needs less evidence than a free one), and meant to be the single
source of the player's preset list (player.html keeps a JS copy of PLAYER_PRESETS; a test can
compare the two through to_json()).

A preset is a FULL bar on its grid in its meter (docs/strum.md "刷法字串、格線、格子編號"):

    grid  8   eighth notes, 2 slots per beat   4/4: 8 slots   3/4: 6 slots   2/4: 4 slots
    grid 16   sixteenth notes, 4 per beat      4/4: 16 slots
    grid 12   eighth-note triplets, 3 per beat 4/4: 12 slots (shuffle, 12/8)  2/4: 6 slots (6/8)

Symbols: D down, U up, X muted stroke (chuck), B single bass note, - rest. 6/8 is listed twice,
because the beat tracker counts it either in dotted quarters (2 beats of triplets: ts 2, grid
12) or in eighths (6 beats: ts 6, grid 8). A pattern is also offered on every other grid where
all its strokes have a slot (presets_for(4, 16) contains "D-DU-UDU" as "D---D-U---U-D-U-",
presets_for(4, 12) contains "D---D---" as "D-----D-----").
"""
from __future__ import annotations

from dataclasses import dataclass

from . import grid as G


@dataclass(frozen=True)
class Preset:
    pattern: str        # one full bar on `grid` in ts/4
    grid: int           # 8 | 12 | 16
    ts: int             # beats (quarter notes; dotted quarters for 6/8 on grid 12) per bar
    name: str           # display name (zh-Hant)
    tags: tuple = ()    # free-form: "player", "folk", "chuck", "bass", "16th", "triplet", "6/8" ...
    base_grid: int | None = None  # set on a preset lifted from a coarser grid (presets_for)

    def to_json(self) -> dict:
        return {"pattern": self.pattern, "grid": self.grid, "ts": self.ts, "name": self.name,
                "tags": list(self.tags)}


def _p(pattern, grid, ts, name, *tags):
    return Preset(pattern, grid, ts, name, tuple(tags))


# player.html PRESETS, same order and labels ("pattern　label" in the <select>)
PLAYER_PRESETS = (
    ("D-DU-UDU", "民謠標準"), ("D-D-D-D-", "四分音符"), ("DUDUDUDU", "八分音符"),
    ("D--UDUDU", "切分"), ("B-DUB-DU", "低音+刷"), ("D-DUXUDU", "切音（X）"),
    ("D-D-DU", "3/4"), ("B-D-D-", "3/4 華爾滋"),
)

PRESETS = (
    # ---- 4/4, eighth-note grid -------------------------------------------------------------
    _p("D-DU-UDU", 8, 4, "民謠標準", "player", "folk"),
    _p("D-D-D-D-", 8, 4, "四分音符", "player"),
    _p("DUDUDUDU", 8, 4, "八分音符", "player"),
    _p("D--UDUDU", 8, 4, "切分", "player", "syncopated"),
    _p("B-DUB-DU", 8, 4, "低音+刷", "player", "bass"),
    _p("D-DUXUDU", 8, 4, "切音（X）", "player", "chuck"),
    _p("D-------", 8, 4, "全音符（一小節一刷）"),
    _p("D---D---", 8, 4, "二分音符"),
    _p("DDDDDDDD", 8, 4, "全下刷八分（搖滾）", "all-down"),
    _p("D-D-DUDU", 8, 4, "下・下・下上・下上", "folk"),
    _p("D-DUDUDU", 8, 4, "下・下上・下上・下上", "folk"),
    _p("D-DUD-DU", 8, 4, "下・下上・下・下上", "folk"),
    _p("D-DU-UD-", 8, 4, "民謠（第四拍收）", "folk"),
    _p("D-D-D-DU", 8, 4, "三下＋下上"),
    _p("D--U-UDU", 8, 4, "切分（第二拍空）", "syncopated"),
    _p("D--D--D-", 8, 4, "三三二（全下）", "syncopated", "all-down"),
    _p("D--U--D-", 8, 4, "三三二", "syncopated"),
    _p("-U-U-U-U", 8, 4, "反拍上刷（雷鬼）", "offbeat"),
    _p("D-X-D-X-", 8, 4, "二四拍切音", "chuck"),
    _p("D-XUD-XU", 8, 4, "切音＋上刷", "chuck", "worship"),
    _p("D-XU-UXU", 8, 4, "民謠切音", "chuck", "worship"),
    _p("DUXUDUXU", 8, 4, "八分切音", "chuck"),
    _p("B-D-B-D-", 8, 4, "低音交替（Boom-chick）", "bass"),
    _p("B-DU-UDU", 8, 4, "低音＋民謠", "bass", "folk"),
    # ---- 4/4, sixteenth-note grid (slow ballads, 16 beat) ------------------------------------
    _p("D-DU-UDUD-DU-UDU", 16, 4, "慢歌十六分（民謠標準×2）", "16th", "worship"),
    _p("D-D-DUDUD-D-DUDU", 16, 4, "慢歌十六分（下・下・下上・下上×2）", "16th", "worship"),
    _p("D-DUXUDUD-DUXUDU", 16, 4, "慢歌十六分切音", "16th", "chuck", "worship"),
    _p("D-DUX-DUD-DUX-DU", 16, 4, "十六分切音", "16th", "chuck"),
    _p("D-DUD-DUD-DUD-DU", 16, 4, "八分＋兩個十六分", "16th"),
    _p("DUD-DUD-DUD-DUD-", 16, 4, "兩個十六分＋八分", "16th"),
    _p("D--UD--UD--UD--U", 16, 4, "附點八分", "16th"),
    _p("DUDUDUDUDUDUDUDU", 16, 4, "十六分音符", "16th"),
    # ---- 4/4, triplet grid (shuffle, 12/8) ----------------------------------------------------
    _p("D-UD-UD-UD-U", 12, 4, "Shuffle 搖擺", "triplet"),
    _p("D--D-UD--D-U", 12, 4, "12/8 慢歌", "triplet", "worship"),
    _p("D--D--D--D--", 12, 4, "四分音符（三連音格）", "triplet"),
    _p("DUDUDUDUDUDU", 12, 4, "三連音連續", "triplet"),
    # ---- 3/4 ------------------------------------------------------------------------------
    _p("D-D-DU", 8, 3, "3/4", "player", "waltz"),
    _p("B-D-D-", 8, 3, "3/4 華爾滋", "player", "waltz", "bass"),
    _p("D-D-D-", 8, 3, "3/4 四分音符", "waltz"),
    _p("D-DUDU", 8, 3, "3/4 下・下上・下上", "waltz"),
    _p("DUDUDU", 8, 3, "3/4 八分音符", "waltz"),
    _p("D-----", 8, 3, "3/4 一小節一刷", "waltz"),
    _p("B-DUDU", 8, 3, "3/4 低音＋刷", "waltz", "bass"),
    # ---- 2/4 ------------------------------------------------------------------------------
    _p("D-DU", 8, 2, "2/4 下・下上"),
    _p("D-D-", 8, 2, "2/4 四分音符"),
    _p("DUDU", 8, 2, "2/4 八分音符"),
    _p("B-DU", 8, 2, "2/4 低音＋刷（波卡）", "bass"),
    # ---- 6/8 counted in dotted quarters (2 beats of triplets) ----------------------------------
    _p("D--D-U", 12, 2, "6/8 民謠", "6/8", "worship"),
    _p("D--D--", 12, 2, "6/8 兩拍", "6/8"),
    _p("D-UD-U", 12, 2, "6/8 搖擺", "6/8"),
    _p("DUDUDU", 12, 2, "6/8 八分連續", "6/8"),
    _p("D-----", 12, 2, "6/8 一小節一刷", "6/8"),
    # ---- 6/8 counted in eighths (6 beats) -------------------------------------------------------
    _p("D-----D---U-", 8, 6, "6/8 民謠", "6/8"),
    _p("D-----D-----", 8, 6, "6/8 兩拍", "6/8"),
    _p("D---U-D---U-", 8, 6, "6/8 搖擺", "6/8"),
)


def detectable(pattern: str) -> str:
    """The pattern as the stroke detector can see it: a single bass note (B) sounds like a down
    stroke, so B becomes D (the analyser never reports B)."""
    return pattern.replace("B", "D")


def move(pattern: str, grid: int, new_grid: int, ts: int) -> str | None:
    """A full-bar pattern on another grid, when every stroke has a slot there (8 -> 16 always;
    8 <-> 12 and 16 -> 12 only for strokes on the beat; 16 -> 8 without 16th off-beats);
    None otherwise."""
    a, b = G.per_beat(grid), G.per_beat(new_grid)
    full = G.expand_pattern(pattern, G.slots_per_bar(grid, ts))
    out = ["-"] * G.slots_per_bar(new_grid, ts)
    for k, s in enumerate(full):
        if s == "-":
            continue
        j = k * b
        if j % a:
            return None
        out[j // a] = s
    return "".join(out)


def presets_for(ts: int, grid: int) -> list[Preset]:
    """Presets of a meter on a grid: the native ones first, then those of other grids whose
    strokes all have a slot on this grid (move()), marked with base_grid. Empty for a meter
    without presets."""
    out = [p for p in PRESETS if p.ts == ts and p.grid == grid]
    seen = {p.pattern for p in out}
    for p in PRESETS:
        if p.ts != ts or p.grid == grid:
            continue
        q = move(p.pattern, p.grid, grid, ts)
        if q and q not in seen:
            seen.add(q)
            out.append(Preset(q, grid, ts, p.name, p.tags, base_grid=p.grid))
    return out


def find(pattern: str, grid: int, ts: int) -> Preset | None:
    """The preset with exactly this full-bar pattern (B and D told apart), or None."""
    return next((p for p in presets_for(ts, grid) if p.pattern == pattern), None)


def validate() -> list[str]:
    """Problems with the library ([] = every preset is a full bar of valid symbols, no
    duplicates, and every player.html preset is in it under the same label)."""
    errs, seen = [], set()
    for p in PRESETS:
        if p.grid not in G.GRIDS:
            errs.append(f"{p.pattern}: grid {p.grid}")
            continue
        if len(p.pattern) != G.slots_per_bar(p.grid, p.ts):
            errs.append(f"{p.pattern}: {len(p.pattern)} slots, grid {p.grid} in {p.ts} beats has "
                        f"{G.slots_per_bar(p.grid, p.ts)}")
        if set(p.pattern) - set(G.SYMBOLS) or set(p.pattern) == {"-"}:
            errs.append(f"{p.pattern}: bad symbols")
        if (p.pattern, p.grid, p.ts) in seen:
            errs.append(f"{p.pattern}: duplicate")
        seen.add((p.pattern, p.grid, p.ts))
    for pat, label in PLAYER_PRESETS:
        if not any(p.pattern == pat and p.name == label and "player" in p.tags for p in PRESETS):
            errs.append(f"player preset {pat} {label} missing")
    return errs


def to_json() -> list[dict]:
    """The library as JSON (for the player's copy)."""
    return [p.to_json() for p in PRESETS]
