"""Unit tests and synthetic benchmark of the section pattern summary (karastrum.strum_pattern,
karastrum.strum_presets). Pure numpy: no audio, no model, a few seconds.

    python tests/pattern_unit.py                 # unit tests + quick benchmark with the gates
    python tests/pattern_unit.py --curve 60      # accuracy / calibration table, 60 songs per noise level
    python tests/pattern_unit.py --curve 60 --json OUT.json

The benchmark does not use the stroke detector: it plays the truth pattern of every section
as strokes, damages them like a detector would (missed strokes, wrong directions, timing
jitter beyond the detector's window, spurious strokes, unsure probabilities) and turns them
into the per-slot probabilities hit / down / mute of strum.BarStrums. So the summary's score is
independent of the detector's quality. Songs have the usual structure (Intro, Verse, Chorus x3,
Bridge, Outro), fills in the last bar of a section, variations, silent bars, same-name sections
that mostly share a pattern, library and non-library patterns, 4/4 and 3/4, grids 8 / 16 / 12
(and 8th-feel patterns detected on the 16 grid).

Gates (CP2 of docs/plans/2026-12-strum-analysis.md, task targets):
  medium noise (20 % missed, 10 % wrong direction, +-30 ms): detected slot accuracy >= 0.90
  calibration (all noise levels together): high - low slot accuracy >= 0.20, high >= 0.90
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from karastrum import grid as G  # noqa: E402
from karastrum import strum_pattern as P  # noqa: E402
from karastrum import strum_presets as SP  # noqa: E402
from karastrum.strum import BarStrums, StrumEvent, StrumResult  # noqa: E402
from strum_eval import slot_accuracy, validate_timeline  # noqa: E402

DEFAULT = "D-DU-UDU"


# ------------------------------------------------------------------ synthetic data
@dataclass
class Noise:
    name: str
    miss: float          # P(a played stroke is not detected)
    flip: float          # P(a detected stroke gets the wrong direction)
    jitter: float        # strokes played up to +-jitter s off the slot (lost beyond the detector window)
    extra: float         # P(a spurious stroke on an empty slot)
    blur: float          # 0 = the detector's probabilities are near 0 / 1, 1 = near 0.5
    mute: float = 0.7    # P(a chuck is recognised as a mute)
    pendulum: bool = False  # direction = the pendulum prior only (as strum.py's baseline)


NOISE = [
    Noise("clean", 0.0, 0.0, 0.0, 0.0, 0.0, 1.0),
    Noise("low", 0.10, 0.05, 0.015, 0.05, 0.2, 0.85),
    Noise("medium", 0.20, 0.10, 0.030, 0.10, 0.35, 0.7),   # CP2: 20 % missed, 10 % wrong direction, +-30 ms
    Noise("high", 0.30, 0.20, 0.040, 0.20, 0.5, 0.6),
    Noise("very_high", 0.40, 0.30, 0.050, 0.30, 0.6, 0.5),
    Noise("chaos", 0.50, 0.45, 0.060, 0.45, 0.75, 0.4),
]
NOISE_BY_NAME = {n.name: n for n in NOISE}


def make_bars(n, ts, bpm, t0=0.5, rng=None):
    """n regular bars of ts beats at about bpm (slight drift), timeline style."""
    bars, t = [], t0
    for i in range(n):
        drift = 1 + (0.02 * math.sin(i / 3) if rng is None else rng.uniform(-0.015, 0.015))
        ibi = 60 / (bpm * drift)
        beats = [round(t + k * ibi, 4) for k in range(ts)]
        end = round(t + ts * ibi, 4)
        bars.append({"index": i, "start": beats[0], "end": end, "beats": beats, "bpm": round(bpm * drift, 1)})
        t = end
    return bars


def synth_bar(rng, bar, pattern, grid, ts, nz: Noise, index=0, silent=False, style="strum"):
    """BarStrums of a bar playing `pattern` (grid), damaged by nz."""
    n = G.bar_slot_count(bar, grid, ts)
    slots = G.bar_slots(bar, grid, ts)
    width = G.slot_widths(slots, bar)
    pend = np.array([0.8 if G.pendulum(grid, k) == "D" else 0.2 for k in range(n)])
    if silent:
        z = np.zeros(n)
        return BarStrums(index=index, grid=grid, style="none", hit=z, down=pend.copy(), mute=z.copy())
    hit = rng.uniform(0.02, 0.05 + 0.4 * nz.blur, n)
    down = pend.copy()
    mute = rng.uniform(0.0, 0.1 + 0.2 * nz.blur, n)
    for k in range(n):
        if np.isnan(slots[k]):
            hit[k] = 0.0
            continue
        sym = G.pattern_at(pattern, k)
        if sym == "-":
            if rng.random() < nz.extra:
                hit[k] = rng.uniform(0.5, 0.85)
                d = G.pendulum(grid, k) if rng.random() < 0.7 else ("U" if G.pendulum(grid, k) == "D" else "D")
                dv = rng.uniform(0.55, 0.85)
                down[k] = dv if d == "D" else 1 - dv
            continue
        dt = rng.uniform(-nz.jitter, nz.jitter)
        if rng.random() < nz.miss or abs(dt) > min(0.035, 0.3 * width[k]):
            hit[k] = rng.uniform(0.05, 0.45)
            continue
        hit[k] = rng.uniform(0.9 - 0.5 * nz.blur, 0.97)
        d = "U" if sym == "U" else "D"
        if rng.random() < nz.flip:
            d = "U" if d == "D" else "D"
        dv = rng.uniform(0.9 - 0.4 * nz.blur, 0.97)
        down[k] = dv if d == "D" else 1 - dv
        if sym == "X":
            mute[k] = rng.uniform(0.55, 0.9) if rng.random() < nz.mute else rng.uniform(0.0, 0.3)
    if nz.pendulum:
        down = pend.copy()
    events = [StrumEvent(t=float(slots[k]), slot=int(k), dir="D" if down[k] >= 0.5 else "U",
                         kind="mute" if mute[k] >= 0.5 else "strum", conf=float(hit[k]))
              for k in np.flatnonzero(hit >= 0.5)]
    real = ~np.isnan(slots)
    return BarStrums(index=index, grid=grid, conf=float(np.mean(np.abs(2 * hit[real] - 1))), style=style,
                     events=events, hit=hit, down=down, mute=mute)


def mutate(rng, pattern, grid, k=1):
    """pattern with k random slots changed to a pendulum-consistent stroke or a rest."""
    p = list(pattern)
    for j in rng.choice(len(p), size=k, replace=False):
        p[j] = "-" if p[j] != "-" else G.pendulum(grid, int(j))
    return "".join(p)


FILLS = {8: ["D-------", "D---D---", "D-D-D-D-", "DDDDDDDD", "D-DUDUDU"],
         16: ["D---------------", "D-------D-------", "D---D---D---D---", "DUDUDUDUDUDUDUDU"],
         12: ["D-----------", "D--D--D--D--", "DUDUDUDUDUDU"]}
FILLS3 = ["D-----", "D-D-D-", "DUDUDU"]


def random_pattern(rng, ts, grid, lifted=False, p_lib=0.75):
    """A truth pattern: a preset (no B: the detector hears it as D) or a non-library pattern
    one or two slots away from one. Returns (pattern, grid of the pattern)."""
    pg = 8 if lifted else grid
    lib = [p.pattern for p in SP.presets_for(ts, pg) if p.base_grid is None and "B" not in p.pattern]
    base = lib[rng.integers(len(lib))]
    if rng.random() < p_lib:
        return base, pg
    allp = {p.pattern for p in SP.presets_for(ts, pg)}
    for _ in range(50):
        q = mutate(rng, base, pg, k=int(rng.integers(1, 3)))
        if q not in allp and sum(c != "-" for c in q) >= 2:
            return q, pg
    return base, pg


def make_song(rng, nz: Noise):
    """(sections, bars, StrumResult, truth sections, ts) of a random song."""
    ts = 3 if rng.random() < 0.15 else 4
    grid = 8 if ts == 3 else int(rng.choice([8, 16, 12], p=[0.55, 0.30, 0.15]))
    lifted = grid == 16 and rng.random() < 0.3
    bpm = float(rng.uniform(65, 130)) if grid != 16 else float(rng.uniform(60, 90))
    pv = random_pattern(rng, ts, grid, lifted)
    pc = pv if rng.random() < 0.3 else random_pattern(rng, ts, grid, lifted)
    pb = random_pattern(rng, ts, grid, lifted)
    plan = [("Intro", int(rng.integers(2, 5)), pv if rng.random() < 0.5 else None),
            ("Verse", int(rng.integers(4, 9)), pv), ("Chorus", int(rng.integers(4, 9)), pc),
            ("Verse", int(rng.integers(4, 9)), pv if rng.random() < 0.85 else random_pattern(rng, ts, grid, lifted)),
            ("Chorus", int(rng.integers(4, 9)), pc if rng.random() < 0.85 else random_pattern(rng, ts, grid, lifted)),
            ("Bridge", int(rng.integers(4, 9)), pb),
            ("Chorus", int(rng.integers(4, 9)), pc),
            ("Outro", int(rng.integers(2, 5)), pc if rng.random() < 0.4 else None)]
    nbars = sum(n for _, n, _ in plan)
    bars = make_bars(nbars, ts, bpm, rng=rng)
    whole = ("D" + "-" * (G.slots_per_bar(grid, ts) - 1), grid)
    sections, truth, sbars, i, seen = [], [], [], 0, {}
    for name, n, pat in plan:
        pat = pat or whole
        p, pg = pat
        on = G.regrid(p, pg, grid, ts) if pg != grid else p
        for j in range(n):
            b = bars[i + j]
            q = on
            if j == n - 1 and n >= 4 and rng.random() < 0.5:   # a fill in the last bar
                q = FILLS3[rng.integers(3)] if ts == 3 else FILLS[grid][rng.integers(len(FILLS[grid]))]
            elif j == 0 and rng.random() < 0.2:                 # the section starts differently
                q = mutate(rng, on, grid, k=2)
            elif rng.random() < 0.1:                            # the player varies a slot
                q = mutate(rng, on, grid, k=1)
            sbars.append(synth_bar(rng, b, q, grid, ts, nz, index=i + j, silent=rng.random() < 0.03))
        seen[name] = seen.get(name, 0) + 1
        start, end = bars[i]["start"], bars[i + n - 1]["end"]
        sections.append({"name": name, "label": name if seen[name] == 1 else f"{name} {seen[name]}",
                         "start": start, "end": end})
        truth.append({"name": name, "start": start, "end": end, "pattern": p, "grid": pg, "bars": n})
        i += n
    return sections, bars, StrumResult("synthetic", grid, G.STRAIGHT, sbars), truth, ts


def score_song(sections, truth, out, ts):
    rows = []
    for s, t, o in zip(sections, truth, out):
        det = o.detected
        dacc = slot_accuracy(t["pattern"], t["grid"], det, o.detected_grid or o.grid, ts)[0] if det else None
        shown = P.resolve_section_strum({"strum": o.to_json()}, DEFAULT, ts)
        sacc = slot_accuracy(t["pattern"], t["grid"], shown["pattern"], shown["grid"], ts)[0]
        rows.append({"name": s["label"], "truth": t["pattern"], "grid": t["grid"], "bars": t["bars"],
                     "detected": det, "source": o.source, "level": o.level, "conf": o.confidence,
                     "reason": o.reason, "det_acc": dacc, "shown_acc": sacc})
    return rows


def run_level(nz: Noise, songs: int, seed: int = 1):
    rng = np.random.default_rng(seed)
    rows = []
    for _ in range(songs):
        sections, bars, res, truth, ts = make_song(rng, nz)
        out = P.summarize_sections(sections, bars, res, ts, DEFAULT, presence={"presence": 0.8, "present": True})
        rows += score_song(sections, truth, out, ts)
    return rows


def summarize(rows):
    def wmean(items):
        items = [(w, v) for w, v in items if v is not None]
        return sum(w * v for w, v in items) / sum(w for w, _ in items) if items else None

    guessed = [r for r in rows if r["det_acc"] is not None]
    out = {"sections": len(rows),
           "guessed": len(guessed) / len(rows) if rows else None,
           "detected_acc": wmean([(r["bars"], r["det_acc"]) for r in rows]),
           "exact": wmean([(r["bars"], float(r["det_acc"] == 1.0)) for r in guessed]),
           "auto": sum(r["source"] == "auto" for r in rows) / len(rows) if rows else None,
           "shown_acc": wmean([(r["bars"], r["shown_acc"]) for r in rows]),
           "by_level": {}}
    for lv in P.LEVELS:
        rr = [r for r in guessed if r["level"] == lv]
        out["by_level"][lv] = {"n": len(rr), "acc": wmean([(r["bars"], r["det_acc"]) for r in rr]),
                               "exact": wmean([(r["bars"], float(r["det_acc"] == 1.0)) for r in rr])}
    return out


def pct(v):
    return "   -  " if v is None else f"{100 * v:5.1f}%"


def curve(songs, levels=None, seed=1, show=True):
    levels = levels or [n.name for n in NOISE] + ["medium_pendulum"]
    res, allrows = {}, []
    if show:
        print(f"{'noise':<16} {'sections':>8} {'detected':>9} {'exact':>7} {'auto':>7} {'shown':>7}   "
              f"{'high n / acc':>15} {'medium n / acc':>15} {'low n / acc':>15}")
    for name in levels:
        nz = NOISE_BY_NAME.get(name) or Noise(**dict(vars(NOISE_BY_NAME["medium"]), name=name, pendulum=True))
        rows = run_level(nz, songs, seed)
        s = summarize(rows)
        res[name] = s
        if not nz.pendulum:
            allrows += rows
        if show:
            bl = s["by_level"]
            print(f"{name:<16} {s['sections']:>8} {pct(s['detected_acc']):>9} {pct(s['exact']):>7} "
                  f"{pct(s['auto']):>7} {pct(s['shown_acc']):>7}   "
                  + "  ".join(f"{bl[lv]['n']:>5} / {pct(bl[lv]['acc'])}" for lv in P.LEVELS))
    tot = summarize(allrows)
    res["all"] = tot
    if show:
        print("calibration (all noise levels except *_pendulum): " + ", ".join(
            f"{lv} {tot['by_level'][lv]['n']} sections, slot acc {pct(tot['by_level'][lv]['acc']).strip()}, "
            f"exact {pct(tot['by_level'][lv]['exact']).strip()}" for lv in P.LEVELS))
    return res


# ------------------------------------------------------------------ unit tests
def bars_and_result(spec, ts=4, grid=8, bpm=90, nz=None, seed=0, styles=None):
    """spec: [(section name, [bar pattern, ...])] -> (sections, bars, StrumResult)."""
    rng = np.random.default_rng(seed)
    nz = nz or NOISE_BY_NAME["clean"]
    total = sum(len(p) for _, p in spec)
    bars = make_bars(total, ts, bpm)
    sections, sb, i = [], [], 0
    for name, pats in spec:
        for j, q in enumerate(pats):
            g = grid
            if isinstance(q, tuple):
                q, g = q
            st = (styles or {}).get(name, "strum")
            sb.append(synth_bar(rng, bars[i + j], q, g, ts, nz, index=i + j, silent=q is None, style=st)
                      if q is not None else synth_bar(rng, bars[i + j], "-", g, ts, nz, index=i + j, silent=True))
        sections.append({"name": name, "label": name, "start": bars[i]["start"], "end": bars[i + len(pats) - 1]["end"]})
        i += len(pats)
    return sections, bars, StrumResult("synthetic", grid, G.STRAIGHT, sb)


def summ(spec, **kw):
    pres = kw.pop("presence", {"presence": 0.8, "present": True})
    default = kw.pop("default", DEFAULT)
    ts = kw.get("ts", 4)
    sections, bars, res = bars_and_result(spec, **kw)
    return P.summarize_sections(sections, bars, res, ts, default, presence=pres)


TESTS = []


def test(fn):
    TESTS.append(fn)
    return fn


@test
def library_is_valid():
    assert SP.validate() == [], SP.validate()
    assert len(SP.PRESETS) >= 40, len(SP.PRESETS)
    names = [(p.pattern, p.name) for p in SP.PRESETS if "player" in p.tags]
    assert names == list(SP.PLAYER_PRESETS), names
    # every player preset is a full bar of some meter, so the summary can return it
    for pat, _ in SP.PLAYER_PRESETS:
        assert any(G.grid_of_pattern(pat, ts) for ts in (3, 4)), pat
    lifted = {p.pattern: p for p in SP.presets_for(4, 16)}
    assert lifted["D---D-U---U-D-U-"].base_grid == 8 and lifted["D---D-U---U-D-U-"].name == "民謠標準"
    assert SP.find("D-DU-UDU", 8, 4).name == "民謠標準"
    assert SP.find("D-DUDUD-", 8, 4) is None
    assert SP.detectable("B-DUB-DU") == "D-DUD-DU"
    assert all(set(d) >= {"pattern", "grid", "ts", "name"} for d in SP.to_json())


@test
def clean_section_is_high():
    out = summ([("Verse", ["D-DU-UDU"] * 8)])
    o = out[0]
    assert (o.source, o.level, o.detected, o.grid, o.bars_used, o.style) == \
        ("auto", "high", "D-DU-UDU", 8, 8, "strum"), o
    assert o.confidence >= 0.85, o.confidence


@test
def every_preset_is_recovered():
    """Each detectable preset, played cleanly for 6 bars, comes back exactly."""
    for p in SP.PRESETS:
        if "B" in p.pattern:
            continue
        o = summ([("Verse", [p.pattern] * 6)], ts=p.ts, grid=p.grid)[0]
        want, wg = SP.detectable(p.pattern), p.grid
        want, wg = P._simplify(want, wg, p.ts)
        assert (o.detected, o.detected_grid, o.source) == (want, wg, "auto"), (p, o)


@test
def fills_and_odd_bars_do_not_pull():
    bars = ["D---D---"] + ["D-DU-UDU"] * 6 + ["DDDDDDDD"]
    o = summ([("Verse", bars)])[0]
    assert o.detected == "D-DU-UDU" and o.level == "high", o
    # even three odd bars out of eight (each different) do not
    bars = ["D-------", "D-DU-UDU", "D-DU-UDU", "DUDUDUDU", "D-DU-UDU", "D-DU-UDU", "D-DU-UDU", "DDDDDDDD"]
    o = summ([("Verse", bars)])[0]
    assert o.detected == "D-DU-UDU" and o.source == "auto", o


@test
def free_pattern_when_bars_agree():
    free = "D-DUDUD-"
    assert SP.find(free, 8, 4) is None
    o = summ([("Verse", [free] * 8)], nz=NOISE_BY_NAME["low"], seed=3)[0]
    assert o.detected == free and o.source == "auto", o


@test
def near_miss_snaps_to_preset():
    """Two bars of D-DU-UDU, one of them missing a stroke: the library wins."""
    assert SP.find("D-DU-U-U", 8, 4) is None
    o = summ([("Verse", ["D-DU-UDU", "D-DU-U-U"])])[0]
    assert o.detected == "D-DU-UDU", o
    # fewer, disagreeing bars: less confident than eight that agree
    assert o.confidence < summ([("Verse", ["D-DU-UDU"] * 8)])[0].confidence, o


@test
def no_direction_evidence_keeps_the_pendulum():
    """Strokes without direction evidence (down = 0.5: strum.py gives none without a calibrated
    reference): a library tie such as DUDUDUDU / DDDDDDDD goes to the hand's pendulum (not to the
    order of the symbols), a bar that plays every slot agrees with the pattern's D and U alike,
    and real direction evidence still wins over that tie-break."""
    def section(down):
        bars = make_bars(8, 4, 90)
        res = StrumResult("synthetic", 8, G.STRAIGHT,
                          [BarStrums(index=i, grid=8, conf=0.9, style="strum", hit=np.full(8, 0.97),
                                     down=np.full(8, down), mute=np.full(8, 0.02)) for i in range(8)])
        secs = [{"name": "Verse", "start": bars[0]["start"], "end": bars[-1]["end"]}]
        return P.summarize_sections(secs, bars, res, 4, DEFAULT, presence={"presence": 0.8, "present": True})[0], res
    o, res = section(0.5)
    assert o.detected == "DUDUDUDU" and o.source == "auto", o
    L = np.stack([P.slot_evidence(b.hit, b.down, b.mute) for b in res.bars])
    assert np.allclose(P.agreement(L, P._encode(["DUDUDUDU"])[0]), 1.0)
    o, _ = section(0.9)
    assert o.detected == "DDDDDDDD", o


@test
def sixteenth_grid_of_an_eighth_feel_is_written_on_8():
    o = summ([("Verse", ["D---D-U---U-D-U-"] * 6)], grid=16)[0]
    assert (o.detected, o.grid, o.source) == ("D-DU-UDU", 8, "auto"), o
    o = summ([("Verse", ["D-DUX-DUD-DUX-DU"] * 6)], grid=16)[0]
    assert (o.detected, o.grid) == ("D-DUX-DUD-DUX-DU", 16), o


@test
def triplets_and_three_four():
    o = summ([("Chorus", ["D-UD-UD-UD-U"] * 6)], grid=12)[0]
    assert (o.detected, o.grid, o.level) == ("D-UD-UD-UD-U", 12, "high"), o
    o = summ([("Verse", ["D--D--D--D--"] * 6)], grid=12)[0]
    assert (o.detected, o.grid) == ("D-D-D-D-", 8), o   # quarter notes: written on the 8 grid
    o = summ([("Verse", ["D-D-DU"] * 6)], ts=3)[0]
    assert (o.detected, o.grid, o.source) == ("D-D-DU", 8, "auto"), o
    o = summ([("Verse", ["D--D-U"] * 6)], ts=2, grid=12)[0]
    assert (o.detected, o.grid, o.source) == ("D--D-U", 12, "auto"), o


@test
def same_name_sections_back_each_other():
    nz = NOISE_BY_NAME["high"]
    weak = ["D-DU-UDU"] * 2
    alone = summ([("Chorus", weak), ("Verse", ["D-D-D-D-"] * 8)], nz=nz, seed=5)[0]
    pooled = summ([("Chorus", weak), ("Verse", ["D-D-D-D-"] * 8), ("Chorus", ["D-DU-UDU"] * 8)], nz=nz, seed=5)[0]
    assert pooled.detected == "D-DU-UDU", pooled
    assert pooled.confidence > alone.confidence, (alone.confidence, pooled.confidence)
    # a same-name section that clearly plays something else keeps its own pattern
    out = summ([("Chorus", ["D-D-D-D-"] * 6), ("Verse", ["D-DU-UDU"] * 4), ("Chorus", ["D-DU-UDU"] * 8)])
    assert out[0].detected == "D-D-D-D-" and out[2].detected == "D-DU-UDU", out
    assert P._norm_name("Verse 2") == P._norm_name("verse") == P._norm_name("Verse (3)")
    assert P._norm_name("Chorus II") == "chorus" and P._norm_name("副歌2") == "副歌"
    assert P._norm_name("Pre-Chorus") == "pre-chorus" and P._norm_name("Interlude") == "interlude"


@test
def fallbacks():
    sections, bars, res = bars_and_result([("Verse", ["D-DU-UDU"] * 4)])
    out = P.summarize_sections(sections, bars, None, 4, DEFAULT)
    assert out[0].source == "preset" and out[0].reason == "no_guitar" and out[0].detected is None
    out = P.summarize_sections(sections, bars, res, 4, DEFAULT, presence={"presence": 0.1, "present": False})
    assert out[0].reason == "no_guitar"
    # silent bars only -> no_bars; strum bars without strokes -> no_strokes
    out = summ([("Intro", [None] * 3), ("Verse", ["--------"] * 4), ("Chorus", ["D-DU-UDU"] * 4)])
    assert (out[0].reason, out[0].style, out[0].bars_used) == ("no_bars", "none", 0), out[0]
    assert (out[1].reason, out[1].detected, out[1].source) == ("no_strokes", None, "preset"), out[1]
    assert out[2].source == "auto"
    # pickup / irregular bars are not used
    sections, bars, res = bars_and_result([("Verse", ["D-DU-UDU"] * 3)])
    for b in bars:
        b["irregular"] = True
    assert P.summarize_sections(sections, bars, res, 4, DEFAULT)[0].reason == "no_bars"
    # arpeggio sections fall back
    out = summ([("Bridge", ["D-D-D-D-"] * 4)], styles={"Bridge": "arpeggio"})
    assert (out[0].source, out[0].reason, out[0].style) == ("preset", "arpeggio", "arpeggio"), out[0]
    # a section after the last bar, a section without bars
    sections, bars, res = bars_and_result([("Verse", ["D-DU-UDU"] * 3)])
    sections.append({"name": "Outro", "start": bars[-1]["end"], "end": bars[-1]["end"] + 5})
    out = P.summarize_sections(sections, bars, res, 4, DEFAULT)
    assert len(out) == 2 and out[1].reason == "no_bars"
    # the default keeps its own grid
    out = summ([("Intro", [None] * 2)], default="D-DUD-DUD-DUD-DU")
    assert (out[0].pattern, out[0].grid) == ("D-DUD-DUD-DUD-DU", 16)


@test
def noise_is_low_confidence():
    rng = np.random.default_rng(11)
    sections, bars, res = bars_and_result([("Verse", ["D-DU-UDU"] * 8)])
    for b in res.bars:
        b.hit = rng.uniform(0, 1, len(b.hit))
        b.down = rng.uniform(0, 1, len(b.hit))
    o = P.summarize_sections(sections, bars, res, 4, DEFAULT)[0]
    assert o.source == "preset" and o.reason == "low_confidence" and o.detected, o
    # every bar plays something else (random strokes): no representative pattern
    rng = np.random.default_rng(5)
    pats = ["".join(rng.choice(list("-DU"), p=[0.5, 0.25, 0.25]) for _ in range(8)) for _ in range(8)]
    o = summ([("Verse", pats)])[0]
    assert o.level == "low", (pats, o)
    # weak guitar presence lowers the confidence
    a = summ([("Verse", ["D-DU-UDU"] * 3)], nz=NOISE_BY_NAME["medium"], seed=2)[0]
    b = summ([("Verse", ["D-DU-UDU"] * 3)], nz=NOISE_BY_NAME["medium"], seed=2, presence={"presence": 0.3})[0]
    assert b.confidence < a.confidence, (a.confidence, b.confidence)


@test
def mixed_grids_in_a_section():
    """Most bars on the 16 grid, two on 8: the 8 bars are moved onto 16; a 12-grid bar is left out."""
    spec = [("Verse", [("D---D-U---U-D-U-", 16)] * 5 + [("D-DU-UDU", 8)] * 2 + [("D-UD-UD-UD-U", 12)])]
    o = summ(spec, grid=16)[0]
    assert (o.detected, o.grid, o.bars_used) == ("D-DU-UDU", 8, 8), o


@test
def contract_fields():
    sections, bars, res = bars_and_result([("Intro", [None] * 2), ("Verse", ["D-DU-UDU"] * 4),
                                           ("Chorus", ["D-DUX-DUD-DUX-DU"] * 4), ("Outro", ["D-------"] * 2)], grid=16)
    out = P.summarize_sections(sections, bars, res, 4, DEFAULT, presence={"presence": 0.7, "present": True})
    assert len(out) == len(sections)
    for s, o in zip(sections, out):
        s["strum"] = o.to_json()
        assert P.SectionStrum.from_json(o.to_json()).to_json() == o.to_json()
        assert o.source in ("auto", "preset") and o.level == P.confidence_level(o.confidence)
        if o.source == "auto":
            assert len(o.pattern) == G.slots_per_bar(o.grid, 4) and o.pattern == o.detected
    tl = {"time_signature": 4, "strum": DEFAULT, "sections": sections,
          "strum_analysis": {"version": 1, "source": "guitar_stem", "grid": 16},
          "bars": [dict(b, strum=r.to_json()) for b, r in zip(bars, res.bars)]}
    assert validate_timeline(tl) == [], validate_timeline(tl)
    # resolve: user > auto > default
    s = {"strum": out[1].to_json()}
    assert P.resolve_section_strum(s, "D-D-D-D-", 4)["source"] == "auto"
    s["strum_user"] = "DUDUDUDU"
    assert P.resolve_section_strum(s, "D-D-D-D-", 4)["pattern"] == "DUDUDUDU"
    assert P.resolve_section_strum({"strum": out[0].to_json()}, "D-D-D-D-", 4)["pattern"] == "D-D-D-D-"


@test
def strum_fixture_contract():
    """The hand-made fixture timeline: per-slot probabilities from its events reproduce its
    sections (Verse 8 grid, Pre-Chorus 16 grid with chucks, Chorus triplets, Bridge arpeggio)."""
    tl = json.loads((ROOT / "tests" / "data" / "strum_fixture.timeline.json").read_text(encoding="utf-8"))
    ts = tl["time_signature"]
    sb = []
    for i, b in enumerate(tl["bars"]):
        st = b["strum"]
        n = G.bar_slot_count(b, st["grid"], ts)
        hit, down, mute = np.full(n, 0.05), np.array([0.8 if G.pendulum(st["grid"], k) == "D" else 0.2
                                                       for k in range(n)]), np.zeros(n)
        for e in st["events"]:
            if e["kind"] == "pluck":
                continue
            hit[e["slot"]] = 0.9
            down[e["slot"]] = 0.9 if e["dir"] == "D" else 0.1
            mute[e["slot"]] = 0.8 if e["kind"] == "mute" else 0.05
        sb.append(BarStrums(index=i, grid=st["grid"], conf=st["conf"], style=st["style"],
                            hit=hit, down=down, mute=mute))
    res = StrumResult("fixture", 8, G.STRAIGHT, sb)
    secs = [{k: v for k, v in s.items() if k not in ("strum", "strum_user")} for s in tl["sections"]]
    out = {s["name"]: o for s, o in zip(secs, P.summarize_sections(secs, tl["bars"], res, ts, tl["strum"],
                                                                  presence={"presence": 0.8, "present": True}))}
    assert out["Intro"].reason == "no_bars"
    assert (out["Verse"].detected, out["Verse"].source) == ("D-DU-UDU", "auto"), out["Verse"]
    assert (out["Pre-Chorus"].detected, out["Pre-Chorus"].grid) == ("D-DUX-DUD-DUX-DU", 16), out["Pre-Chorus"]
    assert (out["Chorus"].detected, out["Chorus"].grid) == ("D-UD-UD-UD-U", 12), out["Chorus"]
    assert (out["Bridge"].reason, out["Bridge"].style) == ("arpeggio", "arpeggio"), out["Bridge"]
    assert out["Outro"].detected == "D---D---", out["Outro"]


@test
def speed():
    rng = np.random.default_rng(4)
    sections, bars, res, truth, ts = make_song(rng, NOISE_BY_NAME["high"])
    t = time.perf_counter()
    P.summarize_sections(sections, bars, res, ts, DEFAULT)
    dt = time.perf_counter() - t
    assert dt < 2.0, dt


def run_tests():
    fails = 0
    for fn in TESTS:
        try:
            fn()
            print(f"  ok    {fn.__name__}")
        except AssertionError as e:
            fails += 1
            print(f"  FAIL  {fn.__name__}: {str(e)[:400]}")
    return fails


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--curve", type=int, default=0, help="songs per noise level for the full table")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--json", type=Path)
    a = ap.parse_args(argv)
    t0 = time.time()
    print("unit tests")
    fails = run_tests()
    songs = a.curve or 12
    print(f"\nsynthetic benchmark ({songs} songs per noise level, seed {a.seed})")
    res = curve(songs, seed=a.seed)
    med = res["medium"]["detected_acc"]
    bl = res["all"]["by_level"]
    gates = {"medium noise detected slot accuracy >= 0.90": med is not None and med >= 0.90,
             "calibration: high >= 0.90": (bl["high"]["acc"] or 0) >= 0.90,
             "calibration: high - low >= 0.20": (bl["high"]["acc"] or 0) - (bl["low"]["acc"] or 0) >= 0.20}
    for k, ok in gates.items():
        print(f"  {'ok  ' if ok else 'FAIL'}  {k}")
        fails += not ok
    if a.json:
        a.json.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n{'PASS' if not fails else f'FAIL ({fails})'}  ({time.time() - t0:.1f} s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
