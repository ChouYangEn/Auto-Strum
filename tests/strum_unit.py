"""Unit tests for autostrum/strum.py (detect_strums, DSP backend). No model, no network, ~10 s.

    python tests/strum_unit.py [-v] [-k NAME]

The audio is synthesised here (numpy / scipy only, nothing is written to disk): a six-string
Karplus-Strong guitar that is closer to a real strum than tests/make_test_song.py's -
  down strokes  sweep the chord's strings low -> high over 15-35 ms
  up strokes    sweep only the top 3-4 strings high -> low, 10-25 ms, softer
  mutes (X)     the hand damps every ringing string + a short percussive scratch
  plucks        one string at a time (arpeggio)
  a re-struck string stops its previous note; stroke times are jittered (sd 5 ms)
Bars are built from the exact beats (tempo drifting +-3 %), so these tests measure the detector,
not the beat tracker. "L1" is the dry guitar of tests/make_test_song.py (tests/data/
test_song.strum_truth.json), rendered the same way as that script does.

Scoring uses tests/strum_eval.py (strokes matched within 50 ms). Thresholds are the
CP2 L1 targets where they exist (stroke F1 >= 0.95, direction >= 0.90); mutes are experimental
and only reported.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
from scipy.signal import butter, lfilter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from autostrum import grid as G  # noqa: E402
from autostrum import strum as S  # noqa: E402

import strum_eval as E  # noqa: E402

SR = 22050
STRINGS = (40, 45, 50, 55, 59, 64)           # E2 A2 D3 G3 B3 E4
SHAPES = {                                     # frets low -> high, None = not played
    "G": (3, 2, 0, 0, 0, 3), "C": (None, 3, 2, 0, 1, 0), "D": (None, None, 0, 2, 3, 2),
    "Em": (0, 2, 2, 0, 0, 0), "Am": (None, 0, 2, 2, 1, 0), "F": (1, 3, 3, 2, 1, 1),
}
ARP_ORDER = (0, 2, 3, 4, 3, 2, 1, 3)          # which played string each pluck takes (cycling)


# ------------------------------------------------------------------ synthesiser
class Guitar:
    def __init__(self, seed=0):
        self.rng = np.random.default_rng(seed)
        self._cache = {}

    def note(self, midi, damp=False):
        """One Karplus-Strong note (1.6 s, or 60 ms of thud when damp), peak 1."""
        key = (midi, damp, int(self.rng.integers(3)))
        if key not in self._cache:
            f = 440.0 * 2 ** ((midi - 69) / 12)
            N = max(2, int(round(SR / f)))
            n = int((0.08 if damp else 1.6) * SR)
            burst = self.rng.uniform(-1, 1, N)
            burst = burst - np.roll(burst, max(1, int(0.18 * N)))          # pluck position
            burst = lfilter([0.55, 0.45], [1], burst)
            x = np.zeros(n)
            x[:N] = burst
            a = np.zeros(N + 2)
            a[0] = 1
            a[N] = a[N + 1] = -0.5 * (0.93 if damp else 0.996 - 0.0004 * max(0, midi - 52))
            y = lfilter([1], a, x)
            if damp:
                y *= np.exp(-np.arange(n) / (0.015 * SR))
            self._cache[key] = y / (np.abs(y).max() + 1e-9)
        return self._cache[key]

    def render(self, strokes, dur):
        """strokes: [(time, kind, dir, shape, vel, string_index_for_pluck)] -> mono audio."""
        per_string = {s: [] for s in range(6)}      # (t, midi or None = cut, amp, damp)
        noise = []
        for t, kind, d, shape, vel, si in strokes:
            frets = SHAPES[shape]
            played = [s for s in range(6) if frets[s] is not None]
            if kind == "pluck":
                s = played[ARP_ORDER[si % len(ARP_ORDER)] % len(played)]
                per_string[s].append((t, STRINGS[s] + frets[s], 0.8 * vel, False))
                continue
            if kind == "mute":
                for s in range(6):
                    per_string[s].append((t + self.rng.uniform(0, 0.004), None, 0, False))
                order = played if d != "U" else played[::-1][:4]
                spread = self.rng.uniform(0.010, 0.020)
                for j, s in enumerate(order):
                    per_string[s].append((t + spread * j / max(1, len(order) - 1) + 0.001,
                                          STRINGS[s] + frets[s], 0.5 * vel, True))
                noise.append((t, 0.35 * vel))
                continue
            if d == "D":
                order, spread, v = played, self.rng.uniform(0.015, 0.035), vel
            else:
                order = played[::-1][:int(self.rng.integers(3, 5))]
                spread, v = self.rng.uniform(0.010, 0.025), 0.7 * vel
            for j, s in enumerate(order):
                per_string[s].append((t + spread * j / max(1, len(order) - 1),
                                      STRINGS[s] + frets[s], v * self.rng.uniform(0.8, 1.1), False))
        y = np.zeros(int(dur * SR))
        fade = int(0.006 * SR)
        for s, evs in per_string.items():
            evs.sort(key=lambda e: e[0])
            for k, (t, midi, amp, damp) in enumerate(evs):
                if midi is None:
                    continue
                sig = self.note(midi, damp) * amp * 0.25
                i = int(round(t * SR))
                nxt = next((int(round(e[0] * SR)) for e in evs[k + 1:] if not e[3] or e[1] is None), None)
                if nxt is not None and nxt - i < len(sig):
                    sig = sig[:max(0, nxt - i) + fade].copy()
                    sig[-fade:] *= np.linspace(1, 0, min(fade, len(sig)))
                j = min(len(y), i + len(sig))
                if j > i:
                    y[i:j] += sig[:j - i]
        if noise:
            b, a = butter(2, [300 / (SR / 2), 4000 / (SR / 2)], "band")
            n = int(0.05 * SR)
            for t, amp in noise:
                burst = lfilter(b, a, self.rng.uniform(-1, 1, n)) * np.exp(-np.arange(n) / (0.008 * SR))
                i = int(round(t * SR))
                j = min(len(y), i + n)
                y[i:j] += amp * 0.25 * burst[:j - i] / (np.abs(burst).max() + 1e-9)
        return y + self.rng.normal(0, 1e-4, len(y))


def make_song(parts, bpm=96.0, ts=4, seed=0, jitter=0.005, lead_in=1.0):
    """parts: [(n_bars, grid, pattern, chords, opts)] -> (audio, bars, truth doc).
    pattern symbols: D U X (mute) P (pluck) - (rest); opts: swing, vel."""
    g = Guitar(seed)
    rng = np.random.default_rng(seed + 100)
    bars, strokes, truth, secs = [], [], [], []
    t = lead_in
    k = 0
    for n_bars, grid, pattern, chords, opts in parts:
        swing = (opts or {}).get("swing", G.STRAIGHT)
        sec_start = t
        for i in range(n_bars):
            ibi = 60.0 / (bpm * (1 + 0.03 * np.sin(2 * np.pi * k / 11)))
            beats = [t + j * ibi for j in range(ts)]
            bar = {"index": k, "start": beats[0], "end": beats[0] + ts * ibi, "beats": beats,
                   "bpm": round(60 / ibi, 1)}
            bars.append(bar)
            shape = chords[i % len(chords)]
            for slot, st in enumerate(G.bar_slots(bar, grid, ts, swing)):
                sym = G.pattern_at(pattern, slot)
                if sym == "-":
                    continue
                tt = float(st + rng.normal(0, jitter))
                kind = {"X": "mute", "P": "pluck"}.get(sym, "strum")
                d = None if kind == "pluck" else ("U" if sym == "U" else "D")
                vel = (opts or {}).get("vel", 1.0) * (1.0 if slot % G.per_beat(grid) == 0 else 0.9)
                strokes.append((tt, kind, d, shape, vel, slot))
                truth.append({"time": round(tt, 4), "dir": d, "kind": kind})
            t = bar["end"]
            k += 1
        secs.append({"name": f"part{len(secs)}", "start": sec_start, "end": t,
                     "pattern": pattern if "P" not in pattern else "-" * len(pattern), "grid": grid})
    y = g.render(strokes, t + 2.0)
    y = 0.8 * y / (np.abs(y).max() + 1e-9)
    doc = {"version": 1, "time_signature": ts, "strums": truth, "sections": secs}
    return y.astype(np.float32), bars, doc


def make_l1():
    """The guitar of tests/make_test_song.py (D-DU-UDU, 8 grid) on the truth beats, and its truth."""
    import make_test_song as M

    truth = json.loads((ROOT / "tests/data/test_song.truth.json").read_text(encoding="utf-8"))
    beats = truth["beats"]
    gtr = np.zeros(int(truth["duration"] * M.SR))
    bars = []
    for k in range(len(M.BAR_CHORDS)):
        bb = beats[4 * k:4 * k + 4]
        ibi = bb[1] - bb[0]
        end = beats[4 * k + 4] if 4 * k + 4 < len(beats) else bb[-1] + ibi
        bars.append({"index": k, "start": bb[0], "end": end, "beats": bb, "bpm": 60 / ibi})
        chs = M.BAR_CHORDS[k]
        for slot, sym in enumerate("D-DU-UDU"):
            if sym == "-":
                continue
            bi = slot // 2
            st = bb[bi] + (ibi / 2 if slot % 2 else 0)
            c = chs[0] if (len(chs) == 1 or bi < 2) else chs[1]
            notes = M.voicing(c)
            order = notes if sym == "D" else notes[::-1][:4]
            for j, m in enumerate(order):
                M.add(gtr, M.ks_note(m, 1.2, amp=0.16 if sym == "D" else 0.11), st + j * 0.012)
    gtr = (0.8 * gtr / np.abs(gtr).max()).astype(np.float32)
    doc = json.loads((ROOT / "tests/data/test_song.strum_truth.json").read_text(encoding="utf-8"))
    return gtr, M.SR, bars, doc


# ------------------------------------------------------------------ helpers
PRESENT = {"presence": 1.0, "present": True}


def timeline(res, bars, ts=4):
    out = [dict(b, strum=r.to_json()) for b, r in zip(bars, res.bars)]
    return {"version": 1, "time_signature": ts, "strum": "D-DU-UDU", "sections": [],
            "strum_analysis": {"version": 1, "source": "guitar_stem", "backend": res.backend,
                               "grid": res.grid, "swing": res.swing},
            "bars": out}


def scores(res, bars, doc, ts=4):
    tl = timeline(res, bars, ts)
    errs = E.validate_timeline(tl)
    r = E.evaluate(tl, dict(doc, sections=[]))["strokes"]
    return {"f1": r["f1"], "p": r["precision"], "r": r["recall"], "dir": r["direction"]["accuracy"] or 0.0,
            "mute_p": r["mute"]["precision"], "mute_r": r["mute"]["recall"], "schema": errs}


def detect(y, bars, ts=4, sr=SR, presence=PRESENT):
    return S.detect_strums(y, bars, ts, sr=sr, presence=presence, log=lambda *a: None)


CHORDS = ("G", "D", "Em", "C")
TESTS = []


def test(fn):
    TESTS.append(fn)
    return fn


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def fmt(s):
    p = lambda v: "-" if v is None else f"{100 * v:.1f}%"
    return (f"F1 {p(s['f1'])} (P {p(s['p'])} R {p(s['r'])}), direction {p(s['dir'])}, "
            f"mute P {p(s['mute_p'])} R {p(s['mute_r'])}")


# ------------------------------------------------------------------ tests
@test
def l1_test_song():
    """L1: dry guitar of the synthetic test song (D-DU-UDU) -> F1 >= 0.95, direction >= 0.90."""
    y, sr, bars, doc = make_l1()
    res = detect(y, bars, sr=sr)
    s = scores(res, bars, doc)
    check(not s["schema"], f"schema: {s['schema'][:3]}")
    check(s["f1"] >= 0.95 and s["dir"] >= 0.90, fmt(s))
    check(all(b.grid == 8 for b in res.bars) and res.grid == 8, f"grid {[b.grid for b in res.bars]}")
    return fmt(s)


@test
def eighths():
    """8 grid D-DU-UDU, light dynamics."""
    y, bars, doc = make_song([(8, 8, "D-DU-UDU", CHORDS, None)], seed=1)
    res = detect(y, bars)
    s = scores(res, bars, doc)
    check(s["f1"] >= 0.95 and s["dir"] >= 0.90, fmt(s))
    check(res.grid == 8 and all(b.grid == 8 for b in res.bars), f"grids {[b.grid for b in res.bars]}")
    check(all(b.style == "strum" for b in res.bars), f"styles {[b.style for b in res.bars]}")
    return fmt(s)


@test
def sixteenths():
    """16 grid pattern with e / a strokes -> grid 16 in every bar."""
    y, bars, doc = make_song([(8, 16, "D-D-DUDU-UDUD-DU", CHORDS, None)], bpm=80, seed=2)
    res = detect(y, bars)
    s = scores(res, bars, doc)
    check(all(b.grid == 16 for b in res.bars), f"grids {[b.grid for b in res.bars]}")
    check(s["f1"] >= 0.90 and s["dir"] >= 0.85, fmt(s))
    return fmt(s)


@test
def triplets():
    """Shuffle on the triplet grid (D-UD-U...) -> grid 12."""
    y, bars, doc = make_song([(8, 12, "D-UD-UD-UD-U", CHORDS, None)], bpm=90, seed=3)
    res = detect(y, bars)
    s = scores(res, bars, doc)
    check(all(b.grid == 12 for b in res.bars), f"grids {[b.grid for b in res.bars]}")
    check(s["f1"] >= 0.90 and s["dir"] >= 0.85, fmt(s))
    return fmt(s)


@test
def grid_per_segment():
    """8 bars of 8ths then 8 bars of 16ths then 8 bars of 8ths: the grid follows the parts, it is
    not one grid for the whole song, and it does not flicker inside a part."""
    y, bars, doc = make_song([(8, 8, "D-DU-UDU", CHORDS, None), (8, 16, "D-DUD-DUD-DUD-DU", CHORDS, None),
                              (8, 8, "D-D-D-DU", CHORDS, None)], bpm=84, seed=4)
    res = detect(y, bars)
    grids = [b.grid for b in res.bars]
    want = [8] * 8 + [16] * 8 + [8] * 8
    wrong = sum(a != b for a, b in zip(grids, want))
    check(wrong <= 2, f"grids {grids}")
    check(len(res.meta.get("segments", [])) <= 4, f"segments {res.meta.get('segments')}")
    s = scores(res, bars, doc)
    check(s["f1"] >= 0.90 and s["dir"] >= 0.85, fmt(s))
    return fmt(s) + f", grids {''.join('a' if g == 8 else 'b' if g == 16 else 'c' for g in grids)}"


@test
def sections_choose_the_grid():
    """sections= (analyze.py passes the lyric sections): a two-bar 16th part that is a section of
    its own gets the 16 grid (a grid change costs SWITCH_SECTION at a section boundary, SWITCH
    inside a section), no segment spans two sections, and viterbi_segments takes one cost or one
    per bar."""
    parts = [(6, 8, "D-DU-UDU", CHORDS, None), (2, 16, "D-DUD-DUD-DUD-DU", CHORDS, None),
             (6, 8, "D-DU-UDU", CHORDS, None)]
    y, bars, doc = make_song(parts, bpm=84, seed=11)
    secs = [{"name": s["name"], "start": s["start"], "end": s["end"]} for s in doc["sections"]]
    res = S.detect_strums(y, bars, 4, sr=SR, presence=PRESENT, sections=secs, log=lambda *a: None)
    grids = [b.grid for b in res.bars]
    check(grids == [8] * 6 + [16] * 2 + [8] * 6, f"grids with sections {grids}")
    idx = [set(ix) for ix in G.section_bars(secs, bars)]
    for seg in res.meta["segments"]:
        a, z = seg["bars"]
        check(any(set(range(a, z)) <= ix for ix in idx), f"segment {seg['bars']} spans sections")
    s = scores(res, bars, doc)
    check(s["f1"] >= 0.95, fmt(s))
    plain = detect(y, bars)
    ll = np.zeros((6, 2))
    ll[:, 1] = -5.0
    ll[2:4, 1] = 5.0                      # two bars favour hypothesis 1 by 10 nats in all
    check(S.viterbi_segments(ll, 8.0) == [0] * 6 and S.viterbi_segments(ll, np.full(6, 8.0)) == [0] * 6,
          "two switches of 8 nats cost more than 10")
    cost = np.full(6, 8.0)
    cost[[2, 4]] = 2.0                    # section boundaries before bars 2 and 4
    check(S.viterbi_segments(ll, cost) == [0, 0, 1, 1, 0, 0], f"{S.viterbi_segments(ll, cost)}")
    return (f"grids {''.join('a' if g == 8 else 'b' for g in grids)} "
            f"(without sections {''.join('a' if b.grid == 8 else 'b' for b in plain.bars)}), {fmt(s)}")


@test
def all_down():
    """All-down eighths (rock) after an alternating part, six songs: the pendulum prior must not
    turn the off-beats into up strokes. The alternating part is the reference that tells the
    cues apart, so a song that never alternates keeps the pendulum (on a stem whose cues separate
    nothing, "the strokes sound alike" is no evidence). Synthetic only: the detection rate on
    separated stems has to be measured on feat/strum-testbed's L2."""
    found, wrong, dirs = 0, 0, []
    for seed in range(20, 26):
        y, bars, doc = make_song([(8, 8, "D-DU-UDU", CHORDS, None),
                                  (8, 8, "DDDDDDDD", ("G", "C", "D", "Em"), None)], bpm=100, seed=seed)
        res = detect(y, bars)
        s = scores(res, bars, doc)
        check(s["f1"] >= 0.95, fmt(s))
        dirs.append(s["dir"])
        second = [e for b in res.bars[9:16] for e in b.events if e.slot % 2]
        found += np.mean([e.dir == "D" for e in second]) >= 0.8
        first = [e for b in res.bars[:7] for e in b.events if e.slot % 2]
        wrong += np.mean([e.dir == "U" for e in first]) < 0.9
    check(found >= 2 and not wrong and np.mean(dirs) >= 0.80,
          f"all-down parts found {found}/6, alternating parts turned down {wrong}/6, direction {np.mean(dirs):.0%}")
    return f"all-down parts found {found}/6, none in the alternating parts, direction mean {np.mean(dirs):.1%}"


@test
def down_is_audio_only():
    """Per-slot `down` is the sound's evidence only (strum_pattern's library decides the rest):
    0.5 on slots without a stroke, below 0.5 on up strokes the sound recognises as up."""
    y, bars, doc = make_song([(8, 8, "D-DU-UDU", CHORDS, None)], seed=1)
    res = detect(y, bars)
    empty = np.concatenate([b.down[b.hit < 0.2] for b in res.bars])
    check(np.allclose(empty, 0.5), "empty slots: down = 0.5")
    ups = [b.down[k] for b in res.bars for k in (3, 5, 7) if b.hit[k] >= 0.5]
    downs = [b.down[k] for b in res.bars for k in (0, 2, 6) if b.hit[k] >= 0.5]
    check(np.mean(ups) < 0.4 and np.mean(downs) > 0.6,
          f"down on up slots {np.mean(ups):.2f}, on down slots {np.mean(downs):.2f}")
    return f"mean down: up strokes {np.mean(ups):.2f}, down strokes {np.mean(downs):.2f}"


@test
def no_reference_no_slot_direction():
    """Without a clearly alternating 8th part to calibrate on (here: triplets), the per-slot `down`
    carries no evidence (0.5): measured against the segment's own pendulum groups it would only
    echo the pendulum. Event directions still follow the pendulum."""
    y, bars, doc = make_song([(8, 12, "D-UD-UD-UD-U", CHORDS, None)], bpm=90, seed=3)
    res = detect(y, bars)
    downs = np.concatenate([b.down for b in res.bars])
    check(np.allclose(downs, 0.5), f"per-slot down {np.unique(np.round(downs, 2))[:8]}")
    s = scores(res, bars, doc)
    check(s["dir"] >= 0.85, fmt(s))
    return fmt(s)


@test
def chucks_make_it_strum():
    """A boom-chuck (D-XU-UXU): the strokes around the chucks restrike stopped or ringing strings
    and may start as few new notes as arpeggio plucks, but an arpeggio has no chucks: strum."""
    y, bars, doc = make_song([(8, 8, "D-XU-UXU", CHORDS, None)], bpm=92, seed=12)
    A = S._Analysis(y, bars, 4, PRESENT)
    out = A.run()
    styles = [b.style for b in out]
    check(all(s == "strum" for s in styles), f"styles {styles}, notes per attack "
          f"{np.round(A.notes_per_attack, 2)}, chucks {np.round(A.chuck_share, 2)}")
    check(np.mean(A.chuck_share >= S.CHUCK_STRUM) >= 0.75, f"chuck share {np.round(A.chuck_share, 2)}")
    return (f"chuck share {np.median(A.chuck_share):.2f}, "
            f"notes per attack {np.nanmedian(A.notes_per_attack):.2f}")


@test
def arpeggio_vs_strum():
    """An arpeggio part (single plucked strings) is style arpeggio with pluck events; the strum
    part after it stays strum."""
    y, bars, doc = make_song([(6, 8, "PPPPPPPP", ("G", "C", "D", "Em"), {"vel": 0.8}),
                              (6, 8, "D-DU-UDU", CHORDS, None)], bpm=80, seed=6)
    res = detect(y, bars)
    arp = [b.style for b in res.bars[:6]]
    st = [b.style for b in res.bars[6:]]
    check(sum(s == "arpeggio" for s in arp) >= 5, f"arpeggio part styles {arp}")
    check(sum(s == "strum" for s in st) >= 5, f"strum part styles {st}")
    plucks = [e for b in res.bars[:6] for e in b.events]
    check(plucks and all(e.kind == "pluck" and e.dir is None for e in plucks if e.kind == "pluck"),
          "arpeggio events")
    return f"styles {arp + st}"


@test
def silence_and_pad():
    """Bars without guitar get no strokes and confidence 0; a sustained pad (no clear attacks)
    gets low confidence."""
    y, bars, doc = make_song([(4, 8, "D-DU-UDU", CHORDS, None), (4, 8, "--------", CHORDS, None),
                              (4, 8, "D-DU-UDU", CHORDS, None)], seed=7)
    res = detect(y, bars)
    mid = res.bars[4:8]
    check(all(not b.events and b.style == "none" and b.conf == 0.0 for b in mid[1:]),
          f"silent bars {[(len(b.events), b.style, b.conf) for b in mid]}")
    # pad: slow swells of a chord, no attacks
    t = np.arange(int(20 * SR)) / SR
    pad = sum(np.sin(2 * np.pi * 440 * 2 ** ((m - 69) / 12) * t) for m in (55, 59, 62, 67))
    pad *= 0.5 + 0.5 * np.sin(2 * np.pi * t / 5.0) ** 2
    pad += np.random.default_rng(0).normal(0, 0.01, len(t))
    pbars = [{"index": i, "start": 0.5 + 2.5 * i, "end": 3.0 + 2.5 * i,
              "beats": [0.5 + 2.5 * i + 0.625 * j for j in range(4)]} for i in range(7)]
    pr = detect(pad.astype(np.float32), pbars)
    confs = [round(b.conf, 2) for b in pr.bars]
    check(max(confs) < 0.4, f"pad bar confidences {confs}")
    return f"pad conf max {max(confs)}"


@test
def mutes_experimental():
    """Chucks (X): reported only (experimental); the strokes themselves must still be found."""
    y, bars, doc = make_song([(8, 8, "D-XU-UXU", CHORDS, None)], bpm=92, seed=8)
    res = detect(y, bars)
    s = scores(res, bars, doc)
    check(s["f1"] >= 0.85, fmt(s))
    return fmt(s)


@test
def presence_tempers_confidence():
    """The same audio with a weak guitar presence gets lower confidences."""
    y, bars, doc = make_song([(4, 8, "D-DU-UDU", CHORDS, None)], seed=9)
    hi = detect(y, bars)
    lo = detect(y, bars, presence={"presence": 0.3, "present": True})
    a, b = np.mean([x.conf for x in hi.bars]), np.mean([x.conf for x in lo.bars])
    check(b < a, f"conf {a:.2f} -> {b:.2f}")
    return f"conf {a:.2f} -> {b:.2f}"


@test
def contract():
    """docs/strum.md: one BarStrums per bar, per-slot arrays as long as the bar's slot count
    (pickup / short / long bars), events inside their bar and in time order, schema check, cache
    round trip, empty input."""
    y, bars, doc = make_song([(6, 8, "D-DU-UDU", CHORDS, None)], seed=10)
    bars = [dict(b) for b in bars]
    b0 = bars[0]  # pickup: only beats 3 and 4
    bars[0] = dict(b0, beats=b0["beats"][2:], start=b0["beats"][2], beat_offset=2, pickup=True)
    b2 = bars[2]  # short bar: 3 beats
    bars[2] = dict(b2, beats=b2["beats"][:3], end=b2["beats"][3], irregular=True)
    bars[3] = dict(bars[3], start=b2["beats"][3], beats=[b2["beats"][3]] + bars[3]["beats"], irregular=True)
    res = detect(y, bars)
    check(len(res.bars) == len(bars) and [b.index for b in res.bars] == list(range(len(bars))), "bar count")
    for b, r in zip(bars, res.bars):
        n = G.bar_slot_count(b, r.grid, 4)
        for k in ("hit", "down", "mute"):
            v = getattr(r, k)
            check(v is not None and len(v) == n and np.all((v >= 0) & (v <= 1)), f"bar {r.index} {k}")
        check(len(r.pattern()) == n, f"bar {r.index} pattern length")
        ts_ = [e.t for e in r.events]
        check(ts_ == sorted(ts_) and all(b["start"] - 0.1 <= t <= b["end"] + 0.1 for t in ts_), f"bar {r.index} times")
    check(np.all(res.bars[0].hit[:4] == 0), "pickup: slots before the first beat are empty")
    errs = E.validate_timeline(timeline(res, bars))
    check(not errs, f"schema {errs[:3]}")
    back = S.StrumResult.from_cache(json.loads(json.dumps(res.to_cache())))
    check([b.to_json() for b in back.bars] == [b.to_json() for b in res.bars], "cache round trip")
    check(back.grid == res.grid and back.meta == json.loads(json.dumps(res.meta)), "cache meta")
    e = detect(np.zeros(SR, np.float32), bars[:2])
    check(len(e.bars) == 2 and all(not b.events and b.conf == 0 for b in e.bars), "silent audio")
    z = detect(y, [])
    check(z.bars == [], "no bars")
    return "ok"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-k", help="run only tests whose name contains this")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    fails = 0
    t0 = time.time()
    for fn in TESTS:
        if a.k and a.k not in fn.__name__:
            continue
        t = time.time()
        try:
            info = fn()
            print(f"PASS {fn.__name__:<28} {time.time() - t:5.1f}s  {info}")
        except AssertionError as e:
            fails += 1
            print(f"FAIL {fn.__name__:<28} {time.time() - t:5.1f}s  {e}")
    print(f"{'all passed' if not fails else f'{fails} failed'} ({time.time() - t0:.1f}s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
