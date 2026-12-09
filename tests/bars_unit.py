"""Unit tests for bar building (karastrum/beats.py build_bars): no audio, no model, ~1 s.

    python tests/bars_unit.py [-v]

Synthetic beat grids with known truth get the beat tracker's typical errors injected
(missed / doubled beats, a stretch at double or half tempo, half-bar downbeats, missing
downbeats, off-beat detections, an outro with only downbeats); the bars must come out with
every bar line within 60 ms of a true downbeat and the time signature's number of beats.
Real changes must survive: a tempo ramp, a tempo change, an inserted 2/4 bar, a pickup, 3/4.
Tempo level: a stretch tracked at the eighth-note level is halved, a fast song is not.
tests/data/bars_fixtures.json holds short excerpts of real beat_this output (timing numbers
only) with the bar lines they must produce.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from karastrum.beats import build_bars  # noqa: E402
from evaluate import bar_regularity  # noqa: E402

VERBOSE = "-v" in sys.argv
TOL = 0.060
fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and (VERBOSE or not cond) else ""))
    if not cond:
        fails.append(name)


def grid(bars, bpm=90.0, start=0.5, ts=4, pickup=0):
    """True beats + downbeats. bars = list of beats per bar (or a count of ts-beat bars);
    bpm = number or function(beat index) -> bpm."""
    sizes = [ts] * bars if isinstance(bars, int) else list(bars)
    n = pickup + sum(sizes)
    f = bpm if callable(bpm) else (lambda i: bpm)
    t = start + np.concatenate([[0.0], np.cumsum([60.0 / f(i) for i in range(n - 1)])])
    db_idx = pickup + np.concatenate([[0], np.cumsum(sizes)[:-1]]).astype(int)
    return t, t[db_idx]


def near(a, b, tol=TOL):
    """For each value in a: distance to the nearest value in b <= tol."""
    b = np.asarray(b)
    return np.array([len(b) > 0 and np.min(np.abs(b - x)) <= tol for x in a], bool)


def verify(name, beats, downbeats, true_beats, true_db, ts=4, duration=None, allow_irregular=(), lo=None, hi=None):
    """Run build_bars on (beats, downbeats) and compare with the truth inside [lo, hi]."""
    duration = duration or float(true_beats[-1]) + 1.0
    st = {}
    bars, got_ts = build_bars(beats, downbeats, duration, stats=st)
    lo = -1 if lo is None else lo
    hi = 1e9 if hi is None else hi
    starts = np.array([b["start"] for b in bars if not b.get("pickup")])
    out_beats = np.concatenate([b["beats"] for b in bars]) if bars else np.zeros(0)
    tdb = np.array([d for d in true_db if lo <= d <= hi])
    tb = np.array([x for x in true_beats if lo <= x <= hi])
    in_rng = [s for s in starts if lo <= s <= hi]
    ob = [x for x in out_beats if lo <= x <= hi]
    reg = bar_regularity(bars, got_ts)
    wrong = [i for i in reg["wrong_beats"] if lo <= bars[i]["start"] <= hi and i not in allow_irregular]
    flagged = [b["index"] for b in bars if b.get("irregular")]
    problems = []
    if got_ts != ts:
        problems.append(f"time signature {got_ts} != {ts}")
    if not near(tdb, starts).all():
        problems.append(f"true downbeats without a bar line: {[round(d, 2) for d in tdb[~near(tdb, starts)]][:6]}")
    if not near(in_rng, tdb).all():
        problems.append(f"bar lines off the true downbeats: {[round(s, 2) for s, ok in zip(in_rng, near(in_rng, tdb)) if not ok][:6]}")
    if not near(tb, out_beats).all():
        problems.append(f"true beats lost: {[round(x, 2) for x in tb[~near(tb, out_beats)]][:6]}")
    if not near(ob, tb).all():
        problems.append(f"extra beats: {[round(x, 2) for x, ok in zip(ob, near(ob, tb)) if not ok][:6]}")
    if wrong:
        problems.append(f"bars with != {ts} beats: {[(i, len(bars[i]['beats'])) for i in wrong][:6]}")
    if sorted(flagged) != sorted(set(reg["wrong_beats"])):
        problems.append(f"irregular flags {flagged} != bars with wrong beat count {reg['wrong_beats']}")
    check(name, not problems, "; ".join(problems) + f" | stats {st}")
    return bars, got_ts, st


rng = np.random.default_rng(1)

# ---- 0. the synthetic test song's own truth (tests/make_test_song.py): nothing to repair
truth = json.loads((ROOT / "tests/data/test_song.truth.json").read_text(encoding="utf-8"))
tb, tdb = np.array(truth["beats"]), np.array(truth["downbeats"])
bars, ts, st = verify("synthetic song truth: bars = truth, nothing repaired", tb, tdb, tb, tdb, duration=truth["duration"])
check("synthetic song truth: no beat dropped or interpolated", st["dropped"] == 0 and st["inserted"] == 0, str(st))
check("synthetic song truth: no pickup / irregular / beats_est fields",
      not any("pickup" in b or "irregular" in b or "beats_est" in b for b in bars))

# ---- 1. missed beats (single and two in a row), not downbeats
t, d = grid(24, bpm=96)
keep = np.ones(len(t), bool)
keep[[5, 13, 22, 23, 41, 58, 70, 71, 85]] = False  # none of them a downbeat
bars, ts, st = verify("missed beats are interpolated", t[keep], d, t, d)
check("missed beats: every interpolated beat is listed in beats_est",
      sum(len(b.get("beats_est", [])) for b in bars) == int((~keep).sum()), str(st))

# ---- 2. duplicate detections
t, d = grid(20, bpm=88)
dup = t[[3, 17, 30, 44, 61]] + rng.uniform(0.06, 0.12, 5)
verify("duplicate detections are dropped", np.sort(np.r_[t, dup]), d, t, d)

# ---- 3. a stretch tracked at double tempo, downbeats every half bar
t, d = grid(24, bpm=70)
half = (t[32:64] + t[33:65]) / 2  # bars 8..15: extra detections between the beats
dd = np.r_[d, t[34:64:4]]         # plus a downbeat on beat 3 of those bars
verify("double-tempo stretch with half-bar downbeats", np.sort(np.r_[t, half]), np.sort(dd), t, d)

# ---- 4. half-bar downbeats only
t, d = grid(20, bpm=100)
verify("half-bar downbeats in 6 bars", t, np.sort(np.r_[d, t[18:42:4]]), t, d)

# ---- 5. downbeats missing
t, d = grid(24, bpm=84)
verify("40% of downbeats not detected", t, d[rng.random(len(d)) > 0.4], t, d)

# ---- 6. a stretch tracked at half tempo
t, d = grid(20, bpm=110)
keep = np.ones(len(t), bool)
keep[np.arange(25, 57, 2)] = False
verify("half-tempo stretch (every other beat missing)", t[keep], d, t, d)

# ---- 7. outro with only downbeats, one of them missing (an 8-beat gap)
t, d = grid(20, bpm=76)
keep = np.ones(len(t), bool)
keep[56:] = False
keep[56::4] = True
keep[68] = False  # bar 17's downbeat not detected either
bars, ts, st = verify("outro with only downbeats", t[keep], d[d != t[68]], t, d, hi=t[76])  # nothing after the last

# ---- 8. off-beat detections replacing on-beat ones (pushed accents)
t, d = grid(24, bpm=86)
off = t[[33, 38, 45, 50]] + 0.5 * 60 / 86
keep = np.ones(len(t), bool)
keep[[34, 39, 46, 51]] = False
verify("off-beat detections", np.sort(np.r_[t[keep], off]), d, t, d)

# ---- 9. all of the above at once, with timing jitter
t, d = grid(32, bpm=lambda i: 92 + 4 * np.sin(i / 20))
keep = np.ones(len(t), bool)
keep[[6, 7, 30, 61, 95]] = False
extra = np.r_[t[[12, 80]] + 0.08, (t[40:56] + t[41:57]) / 2]
jit = t[keep] + rng.normal(0, 0.008, keep.sum())
dd = np.r_[d[d != t[100]], t[42:56:4]]
verify("mixed errors with 8 ms jitter", np.sort(np.r_[jit, extra]), np.sort(dd), t, d)

# ---- real changes that must NOT be "repaired"
t, d = grid(32, bpm=lambda i: 80 + 32 * i / 128)  # 80 -> 112 BPM
bars, ts, st = verify("tempo ramp 80 -> 112 BPM kept as is", t, d, t, d)
check("tempo ramp: nothing dropped or interpolated", st["dropped"] == 0 and st["inserted"] == 0, str(st))

sizes = [4] * 8 + [2] + [4] * 8
t, d = grid(sizes, bpm=72)
bars, ts, st = verify("inserted 2/4 bar is kept", t, d, t, d, allow_irregular=(8,))
check("inserted 2/4 bar: flagged irregular with 2 beats",
      bars[8].get("irregular") is True and len(bars[8]["beats"]) == 2
      and sum(1 for b in bars if b.get("irregular")) == 1, str([len(b["beats"]) for b in bars]))

for pk in (1, 3):
    t, d = grid(12, bpm=90, pickup=pk)
    bars, ts, st = verify(f"{pk}-beat pickup", t, d, t, d)
    check(f"{pk}-beat pickup: beat_offset {4 - pk}", bars[0].get("pickup") is True and len(bars[0]["beats"]) == pk
          and bars[0]["beat_offset"] == 4 - pk, str(bars[0]))

t, d = grid(24, bpm=132, ts=3)
keep = np.ones(len(t), bool)
keep[[4, 20, 40, 41]] = False
verify("3/4 with missed beats", t[keep], d, t, d, ts=3)

# fermata: a held chord of ~5.4 beats, then the song goes on with a new bar
t1, d1 = grid(8, bpm=80)
t2, d2 = grid(8, bpm=80, start=t1[-1] + 5.4 * 0.75)
t, d = np.r_[t1, t2], np.r_[d1, d2]
bars, ts, st = verify("fermata: bar lines after it follow the downbeats", t, d, t, d, lo=t2[0] - 0.1)

# a long silence (longer than any gap that is filled): both sides survive, nothing invented in it
t1, d1 = grid(8, bpm=90)
t2, d2 = grid(8, bpm=90, start=t1[-1] + 40.0)
t, d = np.r_[t1, t2], np.r_[d1, d2]
bars, ts, st = verify("40 s silence: bars on both sides follow the downbeats", t, d, t, d)
check("40 s silence: nothing dropped or interpolated", st["dropped"] == 0 and st["inserted"] == 0, str(st))

# free-tempo intro of random detections, then steady
t, d = grid(16, bpm=90, start=8.0)
noise = np.sort(rng.uniform(0.3, 7.6, 9))
verify("noisy free-tempo intro does not disturb the bars after it", np.r_[noise, t], np.r_[noise[[0, 4]], d], t, d, lo=8.0)

# degenerate input
for name, b, dbs in (("no beats", [], []), ("one beat", [1.0], [1.0]), ("two beats, no downbeat", [1.0, 1.5], []),
                     ("beats without downbeats", list(np.arange(0.5, 20, 0.6)), [])):
    try:
        bars, ts = build_bars(b, dbs, 30.0)
        ok = isinstance(bars, list) and all(len(x["beats"]) >= 1 and x["end"] > x["start"] for x in bars) and \
            sum(len(x["beats"]) for x in bars) == len(b)
        check(f"degenerate input: {name}", ok, str(bars)[:200])
    except Exception as e:  # noqa: BLE001
        check(f"degenerate input: {name}", False, f"{type(e).__name__}: {e}")

# ---- real beat_this output (tests/data/bars_fixtures.json)
fx = json.loads((ROOT / "tests/data/bars_fixtures.json").read_text(encoding="utf-8"))["cases"]
for name, c in fx.items():
    st = {}
    bars, ts = build_bars(c["beats"], c["downbeats"], c["duration"], stats=st)
    starts = np.array([b["start"] for b in bars if not b.get("pickup")])
    exp = np.array(c["bar_starts"])
    reg = bar_regularity(bars, ts)
    problems = []
    if ts != 4:
        problems.append(f"time signature {ts}")
    if not near(exp, starts, 0.02).all():
        problems.append(f"missing bar lines {list(exp[~near(exp, starts, 0.02)])}")
    if reg["wrong_beats"] or reg["length_off"]:
        problems.append(f"irregular bars {[(i, bars[i]['beats']) for i in reg['wrong_beats']]} "
                        f"length off {[(bars[i]['start'], bars[i]['end']) for i in reg['length_off']]}")
    # between two expected bar lines: as many bars as fit (no extra half bars, none missing)
    bar_len = float(np.median([b["end"] - b["start"] for b in bars if not b.get("pickup")]))
    for a, b in zip(exp, exp[1:]):
        got = int(((starts >= a - 0.02) & (starts < b - 0.02)).sum())
        if got != round((b - a) / bar_len):
            problems.append(f"{got} bars from {a} to {b}, expected {round((b - a) / bar_len)}")
    check(f"real excerpt {name} ({c['source']}: {c['what']})", not problems, "; ".join(problems) + f" | {st}")

# ---- tempo level: a stretch tracked at the eighth-note level is halved, a fast song is not
def tempo_case(name, beats, downbeats, duration, halved, bpm, onset=None, every=1):
    """build_bars must (not) halve; median bar tempo in bpm = (lo, hi); 4/4; every full bar has
    4 beats; bar lines on detected downbeats, one bar per `every` detected downbeats."""
    st = {}
    bars, ts = build_bars(beats, downbeats, duration, stats=st, onset=onset)
    lv = st["tempo_level"]
    full = [b for b in bars if not b.get("pickup")][:-1]  # the last bar may be cut by the song end
    med = float(np.median([b["bpm"] for b in full]))
    starts = np.array([b["start"] for b in full])
    db = np.asarray(downbeats)
    db = db[(db >= starts[0] - 0.02) & (db <= starts[-1] + 0.02)]
    problems = []
    if any(r["halved"] for r in lv) != halved:
        problems.append(f"halved {[r['halved'] for r in lv]}")
    if ts != 4 or any(len(b["beats"]) != 4 for b in full):
        problems.append(f"{ts}/4, beats per bar {sorted(set(len(b['beats']) for b in full))}")
    if not bpm[0] <= med <= bpm[1]:
        problems.append(f"median tempo {med:.1f}")
    if len(starts) != len(db[::every]) or not near(db[::every], starts, 0.02).all():
        problems.append(f"bar lines {list(starts[:6])} vs downbeats {list(db[:6])}")
    check(name, not problems, "; ".join(problems) + f" | {lv}")


for name, c in json.loads((ROOT / "tests/data/bars_fixtures.json").read_text(encoding="utf-8"))["tempo_level"].items():
    o = c["onset"]
    env = np.concatenate([np.zeros(o["start_frame"]), np.array(o["env"], float)])
    e = c["expect"]
    tempo_case(f"tempo level, real excerpt {name} ({c['source']}: {c['what'][:60]}...)", c["beats"], c["downbeats"],
               c["duration"], e["halved"], e["bpm"], onset=(env, o["fps"]), every=2 if e["halved"] else 1)

# without audio only an 8-beat tracker bar halves a fast stretch
t, d = grid(16, bpm=180, ts=8)
tempo_case("tempo level, no audio: 180 BPM, tracker's bar = 8 beats -> 90 BPM 4/4", t, d, t[-1] + 1, True, (88, 92))
t, d = grid(16, bpm=150)
tempo_case("tempo level, no audio: 150 BPM with 4-beat bars is kept", t, d, t[-1] + 1, False, (148, 152))
t, d = grid(16, bpm=130, ts=8)
st = {}
build_bars(t, d, t[-1] + 1, stats=st)
check("tempo level: 130 BPM is not judged (below HALVE_BPM)", st["tempo_level"] == [], str(st["tempo_level"]))

# a song that changes tempo: 4/4 at 70 BPM, then 4/4 at 90 BPM (no single main period)
t1, d1 = grid(12, bpm=70)
t2, d2 = grid(12, bpm=90, start=t1[-1] + 60 / 70)
t, d = np.r_[t1, t2], np.r_[d1, d2]
verify("tempo change 70 -> 90 BPM: bars follow both sections", t, d, t, d)

print(f"\n{len(fails)} failure(s)" if fails else "\nALL PASS")
sys.exit(1 if fails else 0)
