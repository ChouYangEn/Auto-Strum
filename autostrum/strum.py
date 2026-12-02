"""Step A5a: per-stroke strum detection on the guitar stem (DSP backend).

Interface (fixed by the core branch; docs/strum.md is the contract, feat/strum-detect fills in
the algorithm):

    detect_strums(audio, bars, ts, *, sr=None, presence=None, log=print) -> StrumResult

`audio` is the guitar stem (path or mono samples), `bars` the timeline bars (fitted beats, see
beats.py), `ts` the time signature. The result has exactly one BarStrums per bar, in order. For
every bar it carries
  - `events`: the strokes found (time, slot, direction, kind, confidence), written to
    timeline bars[i].strum (the player's experimental "actual strokes" mode), and
  - per-slot probabilities `hit` / `down` / `mute` on the bar's grid (autostrum.grid), which
    strum_pattern.summarize_sections() averages into each section's representative pattern.
    They are cached in strums.json but not written to the timeline.

The current implementation is a deliberately simple baseline so that the pipeline, caches and
evaluation run end to end:
  onsets   SuperFlux-style spectral flux (librosa onset_strength, lag 2, max filter 3)
  grid     one grid for the whole song, by where the onset peaks fall inside the beat
  hit      the flux peak within a short window around each slot, against the song's level
  dir      the pendulum prior only (grid.pendulum): no audio evidence yet
  kind     always "strum" (no mute / arpeggio detection yet)
feat/strum-detect replaces the insides (multi-band flux, per-section grid and swing, direction
from the attack's spectrum, mutes, strum vs arpeggio) without changing the interface.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

import numpy as np

from . import grid as G

BACKEND = "dsp"
KINDS = ("strum", "mute", "pluck")
STYLES = ("strum", "arpeggio", "mixed", "none")

SR = 22050
HOP = 256                 # 11.6 ms onset frames
WIN_S = 0.035             # a slot looks for a flux peak within +-35 ms (at most 0.3 slot widths)
HIT_AT = 0.40             # slot strength (/ song reference) where P(hit) = 0.5
HIT_SLOPE = 0.10
SILENT_DB = -30.0         # a bar whose guitar RMS is this far below the song's loud bars: no strokes
PHASE_TOL = 0.07          # grid vote: onset within this fraction of a beat of a grid position
ATTACK_BACK = 6           # stroke time: walk back from the flux peak at most this many frames
ATTACK_RISE = 0.3         # ... to where the rise reaches this fraction of the peak


# ------------------------------------------------------------------ data types
@dataclass
class StrumEvent:
    """One detected stroke (timeline: bars[i].strum.events[j])."""
    t: float                  # seconds, song time of the attack
    slot: int                 # slot in the bar's grid, full-bar numbering (grid.bar_slots)
    dir: str | None           # "D" | "U"; None only for kind "pluck"
    kind: str = "strum"       # "strum" | "mute" (chuck / X) | "pluck" (arpeggio note)
    conf: float = 1.0         # 0..1
    vel: float | None = None  # 0..1 relative loudness, optional

    def to_json(self) -> dict:
        d = {"t": round(float(self.t), 3), "slot": int(self.slot), "dir": self.dir, "kind": self.kind,
             "conf": round(float(self.conf), 2)}
        if self.vel is not None:
            d["vel"] = round(float(self.vel), 2)
        return d

    @classmethod
    def from_json(cls, d: dict) -> "StrumEvent":
        return cls(t=float(d["t"]), slot=int(d["slot"]), dir=d.get("dir"), kind=d.get("kind", "strum"),
                   conf=float(d.get("conf", 1.0)), vel=d.get("vel"))


@dataclass
class BarStrums:
    """Detection result for one bar."""
    index: int                          # index into timeline["bars"]
    grid: int = G.DEFAULT_GRID          # 8 | 12 | 16
    swing: float = G.STRAIGHT
    conf: float = 0.0                   # 0..1 how far the bar's slots are from "unsure"
    style: str = "none"                 # "strum" | "arpeggio" | "mixed" | "none"
    events: list[StrumEvent] = field(default_factory=list)
    # per slot (length grid.bar_slot_count(bar, grid, ts); NaN-slots of a pickup are 0):
    hit: np.ndarray | None = None       # P(a stroke on this slot)
    down: np.ndarray | None = None      # P(down | stroke)
    mute: np.ndarray | None = None      # P(mute | stroke)

    def pattern(self, n_slots: int | None = None) -> str:
        """The bar as a pattern string: D / U / X (mute) per slot with a stroke, "-" elsewhere
        (plucks are not strokes: an arpeggio bar is all "-", see `style`)."""
        n = n_slots if n_slots is not None else (len(self.hit) if self.hit is not None else
                                                  1 + max([e.slot for e in self.events], default=-1))
        out = ["-"] * n
        for e in self.events:
            if 0 <= e.slot < n and e.kind != "pluck":
                out[e.slot] = "X" if e.kind == "mute" else (e.dir or "D")
        return "".join(out)

    def to_json(self) -> dict:
        """timeline bars[i].strum (no per-slot probabilities)."""
        return {"grid": self.grid, "conf": round(float(self.conf), 2), "style": self.style,
                "pattern": self.pattern(), "events": [e.to_json() for e in self.events]}

    def to_cache(self) -> dict:
        d = self.to_json()
        d.update(index=self.index, swing=self.swing)
        for k in ("hit", "down", "mute"):
            v = getattr(self, k)
            d[k] = None if v is None else [round(float(x), 3) for x in v]
        return d

    @classmethod
    def from_cache(cls, d: dict) -> "BarStrums":
        arr = {k: (None if d.get(k) is None else np.asarray(d[k], float)) for k in ("hit", "down", "mute")}
        return cls(index=int(d["index"]), grid=int(d["grid"]), swing=float(d.get("swing", G.STRAIGHT)),
                   conf=float(d.get("conf", 0.0)), style=d.get("style", "none"),
                   events=[StrumEvent.from_json(e) for e in d.get("events", [])], **arr)


@dataclass
class StrumResult:
    """detect_strums() output: one BarStrums per timeline bar, in order."""
    backend: str
    grid: int                           # the song's main grid
    swing: float
    bars: list[BarStrums]
    meta: dict = field(default_factory=dict)  # diagnostics (free-form, cached, not in the timeline)

    def to_cache(self) -> dict:
        return {"backend": self.backend, "grid": self.grid, "swing": self.swing, "meta": self.meta,
                "bars": [b.to_cache() for b in self.bars]}

    @classmethod
    def from_cache(cls, d: dict) -> "StrumResult":
        return cls(backend=d["backend"], grid=int(d["grid"]), swing=float(d.get("swing", G.STRAIGHT)),
                   meta=d.get("meta", {}), bars=[BarStrums.from_cache(b) for b in d["bars"]])


# ------------------------------------------------------------------ baseline detector
def _load(audio, sr):
    if isinstance(audio, (str, Path)):
        from .audio import load_audio

        y, _ = load_audio(audio, sr=SR, mono=True)
        return y
    y = np.asarray(audio, np.float32)
    if y.ndim == 2:
        y = y.mean(0)
    if sr and sr != SR:
        import librosa

        y = librosa.resample(y, orig_sr=sr, target_sr=SR, res_type="soxr_hq")
    return y


def onset_envelope(y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(flux, frame times) of mono audio at SR."""
    import librosa

    env = librosa.onset.onset_strength(y=y, sr=SR, hop_length=HOP, lag=2, max_size=3)
    return env.astype(np.float64), librosa.frames_to_time(np.arange(len(env)), sr=SR, hop_length=HOP)


def _attack(env: np.ndarray, j: int) -> int:
    """Frame where the flux rise that peaks at frame j starts (a strum's flux peaks a couple of
    frames after its first string): back to the foot of the rise (at most ATTACK_BACK frames),
    then forward to where it has climbed ATTACK_RISE of the way to the peak."""
    i = j
    while i > 0 and j - i < ATTACK_BACK and env[i - 1] < env[i]:
        i -= 1
    lvl = env[i] + ATTACK_RISE * (env[j] - env[i])
    while i < j and env[i] < lvl:
        i += 1
    return i


def choose_grid(peaks: np.ndarray, weights: np.ndarray, bars: Sequence[dict]) -> tuple[int, dict]:
    """Song-level grid from where onset peaks fall inside their beat: 16 when the "e"/"a"
    positions carry a quarter of the straight-eighth weight, 12 when the triplet positions beat
    both. Returns (grid, votes)."""
    pos = {0.0: 8, 0.5: 8, 1.0: 8, 0.25: 16, 0.75: 16, 1 / 3: 12, 2 / 3: 12}
    keys = np.array(list(pos))
    votes = {8: 0.0, 12: 0.0, 16: 0.0}
    beats = np.array([t for b in bars for t in b["beats"]] + ([bars[-1]["end"]] if bars else []))
    if len(beats) < 2:
        return G.DEFAULT_GRID, votes
    for t, w in zip(peaks, weights):
        i = int(np.searchsorted(beats, t, side="right")) - 1
        if i < 0 or i + 1 >= len(beats):
            continue
        ph = (t - beats[i]) / max(1e-3, beats[i + 1] - beats[i])
        d = np.abs(keys - ph)
        k = int(np.argmin(d))
        if d[k] <= PHASE_TOL:
            votes[pos[float(keys[k])]] += float(w)
    g = G.DEFAULT_GRID
    if votes[12] > 1.5 * votes[16] and votes[12] > 0.25 * (votes[8] + votes[12]):
        g = 12
    elif votes[16] > 0.25 * (votes[8] + votes[16]):
        g = 16
    return g, {k: round(v, 2) for k, v in votes.items()}


def detect_strums(audio, bars: Sequence[dict], ts: int, *, sr: int | None = None,
                  presence: dict | None = None, log=print) -> StrumResult:
    """Detect strokes on the guitar stem. See the module doc for the contract.

    audio     guitar stem: path, or mono / (channels, n) samples at `sr`
    bars      timeline bars (index, start, end, beats, beat_offset, pickup, irregular ...)
    ts        time signature (beats per regular bar)
    presence  separate.guitar_presence() result (may be used to temper confidences)
    """
    import librosa

    y = _load(audio, sr)
    env, ft = onset_envelope(y)
    if not len(bars) or not len(env):
        return StrumResult(BACKEND, G.DEFAULT_GRID, G.STRAIGHT, [BarStrums(i) for i in range(len(bars))])
    pk = librosa.util.peak_pick(env, pre_max=3, post_max=3, pre_avg=10, post_avg=10,
                                delta=0.1 * float(np.percentile(env, 99) or 1.0), wait=3)
    grid, votes = choose_grid(ft[pk], env[pk], bars)

    # loudness per bar, to leave out bars where the guitar is silent
    rms = librosa.feature.rms(y=y, frame_length=2048, hop_length=HOP)[0]
    rt = librosa.frames_to_time(np.arange(len(rms)), sr=SR, hop_length=HOP)
    bar_rms = np.array([float(np.sqrt(np.mean(rms[(rt >= b["start"]) & (rt < b["end"])] ** 2)))
                        if np.any((rt >= b["start"]) & (rt < b["end"])) else 0.0 for b in bars])
    loud = float(np.percentile(bar_rms, 90)) if len(bar_rms) else 0.0
    silent = bar_rms < loud * 10 ** (SILENT_DB / 20)

    # slot strength = flux peak near the slot
    slots = G.all_slots(bars, grid, ts)
    strength, at = [], []
    for b, st in zip(bars, slots):
        width = G.slot_widths(st, b)
        s = np.zeros(len(st))
        a = np.full(len(st), np.nan)
        for k in np.flatnonzero(~np.isnan(st)):
            w = min(WIN_S, 0.3 * width[k])
            lo, hi = np.searchsorted(ft, st[k] - w), np.searchsorted(ft, st[k] + w, side="right")
            if hi > lo:
                j = lo + int(np.argmax(env[lo:hi]))
                s[k], a[k] = env[j], ft[_attack(env, j)]
        strength.append(s)
        at.append(a)
    pool = np.concatenate([s for s, q in zip(strength, silent) if not q] or [np.zeros(1)])
    ref = float(np.percentile(pool[pool > 0], 90)) if np.any(pool > 0) else 1.0

    out = []
    for bi, (b, st, s, a) in enumerate(zip(bars, slots, strength, at)):
        n = len(st)
        x = s / ref
        hit = np.where(np.isnan(st), 0.0, 1 / (1 + np.exp(-(x - HIT_AT) / HIT_SLOPE)))
        down = np.array([0.8 if G.pendulum(grid, k) == "D" else 0.2 for k in range(n)])
        mute = np.zeros(n)
        if silent[bi]:
            hit[:] = 0.0
        events = []
        for k in np.flatnonzero(hit >= 0.5):
            d = "D" if down[k] >= 0.5 else "U"
            events.append(StrumEvent(t=float(a[k]), slot=int(k), dir=d, kind="strum",
                                     conf=float(hit[k] * max(down[k], 1 - down[k])),
                                     vel=float(min(1.0, x[k]))))
        real = ~np.isnan(st)
        conf = float(np.mean(np.abs(2 * hit[real] - 1))) if real.any() and not silent[bi] else 0.0
        out.append(BarStrums(index=bi, grid=grid, swing=G.STRAIGHT, conf=conf,
                             style="strum" if events else "none", events=events,
                             hit=hit, down=down, mute=mute))
    meta = {"onsets": int(len(pk)), "grid_votes": {str(k): v for k, v in votes.items()},
            "ref": round(ref, 3), "silent_bars": int(silent.sum())}
    log(f"  strokes: {sum(len(b.events) for b in out)} in {len(out)} bars, grid {grid} "
        f"(votes {meta['grid_votes']}), {meta['silent_bars']} silent bars")
    return StrumResult(BACKEND, grid, G.STRAIGHT, out, meta)
