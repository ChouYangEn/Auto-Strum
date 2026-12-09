"""Step A5a: per-stroke strum detection on the guitar stem (DSP backend).

Interface (fixed by the core branch; docs/strum.md is the contract):

    detect_strums(audio, bars, ts, *, sr=None, presence=None, sections=None, log=print) -> StrumResult

`audio` is the guitar stem (path or mono samples), `bars` the timeline bars (fitted beats, see
beats.py), `ts` the time signature. The result has exactly one BarStrums per bar, in order. For
every bar it carries
  - `events`: the strokes found (time, slot, direction, kind, confidence), written to
    timeline bars[i].strum (the player's experimental "actual strokes" mode), and
  - per-slot probabilities `hit` / `down` / `mute` on the bar's grid (autostrum.grid), which
    strum_pattern.summarize_sections() averages into each section's representative pattern.
    They are cached in strums.json but not written to the timeline.

Method (docs/plans/2026-12-strum-analysis.md, 1.2): the detector never outputs free-running
onsets; it scores the slots of each bar's grid.
  front end   log-mel (96 bands, 60 Hz-8 kHz) SuperFlux: frequency max filter 3, lag 2 frames
              (11.6 ms hop), half-wave rectified, summed = the onset envelope; local peaks of it
              are the candidate attacks
  levels      per bar, over +-LOCAL_BARS bars: the level of a full stroke (upper quartile of the
              strongest peaks) and the noise floor (median flux), so a quiet verse and a loud
              chorus are judged alike; a candidate's strength is placed between the two (0..1)
  grid        every bar's candidate attacks vote with their phase in the beat for 5 grids
              (8 / 8 swung / 16 / 16 swung / 12 triplets: a mixture of narrow peaks at the grid
              positions with equal weights over a uniform background, so a finer grid only wins
              when its extra positions are used); a Viterbi pass over the bars with a switch
              penalty of SWITCH nats turns that into segments of one grid (the song's parts),
              each with its swing measured from its off-beat attacks. With `sections` (the
              timeline's lyric sections) the grid is chosen per section: a change costs only
              SWITCH_SECTION at a section boundary, still SWITCH inside a section, and a segment
              never spans two sections
  hit         each slot takes the strongest attack starting within +-40 ms (at most 0.4 slot
              widths) of it; P(hit) is a logistic of its normalised strength (0.5 at HIT_AT).
              The stroke time is where the 1-8 kHz envelope (1.45 ms) starts rising: the first
              string
  direction   events: the hand's pendulum (grid.pendulum) is the prior, times the sound's
              evidence of whether the stroke restruck the bass strings - how many sounding
              notes got louder (a down stroke restrikes the loud bass notes, an up stroke leaves
              them decaying), the share of the new energy below 190 Hz, the rise below 135 Hz -
              as a naive-Bayes log ratio between the down-slot and up-slot strokes (clipped,
              damped by AUDIO_GAIN), so a stroke only leaves the pendulum when its sound clearly
              says so. The per-slot `down` holds that evidence alone, and only when it was
              calibrated on the song's clearly alternating part (else 0.5: measured against a
              segment's own pendulum groups it only echoes the pendulum): strum_pattern's
              pattern library decides what the sound cannot tell.
              All-down (rock eighths): the 8-grid bars where the song clearly alternates
              (alternation evidence >= ALT_INFORM over +-4 bars) calibrate down / up stroke
              models; 8-grid bars that do not alternate clearly, with dense off-beats that sound
              ALLDOWN_AT of the way towards the reference downs, are all-down (runs of >= 4
              bars). A song without a clearly alternating part keeps the pendulum: on a stem
              whose cues separate nothing, "the strokes sound alike" is no evidence
  mute (X)    experimental: the stroke kills the ringing (energy 70-150 ms after the attack well
              below the energy before it and the attack's peak)
  pluck       arpeggio vs strum: how many notes start at the attack (linear rise of a 186 ms
              semitone spectrum after vs before it, harmonics sieved out): a strum restrikes
              several strings, a pluck one. The mean over +-1 bar decides the region
              (arpeggio for >= 2 bars, strum, or mixed = strum), and chucks make it
              strum (an arpeggio has none, a boom-chuck's strokes on stopped or ringing strings
              start few new notes); an arpeggio region's attacks are plucks. Bar style = strum /
              arpeggio / mixed from its share of plucks
  confidence  bar conf = slot decisiveness x attack clarity (full stroke vs noise floor) x
              loudness of the bar x guitar presence: a stem without clear attacks (a pad,
              a guitar that only fills in) comes out low
A bar whose guitar level (median frame RMS) is SILENT_DB below the song's loud bars gets no
strokes and conf 0. meta: segments (grid, swing, direction mode, effect sizes), offset, onsets.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

import numpy as np

from . import grid as G

BACKEND = "dsp"
KINDS = ("strum", "mute", "pluck")
STYLES = ("strum", "arpeggio", "mixed", "none")

# front end
SR = 22050
HOP = 256                 # 11.6 ms onset frames
N_FFT = 2048
N_MELS = 96
FMIN, FMAX = 60.0, 8000.0
LOG_MUL = 1000.0          # log1p(LOG_MUL * mel / song reference)
LAG = 2
LOW_HZ = 190.0            # below: fundamentals of the three bass strings only (E2 A2 D3)
# levels and slots
LOCAL_BARS = 4            # stroke level / noise floor over +- this many bars
TOP_PER_BAR = 2           # stroke level = upper quartile of the strongest 2 attacks per bar
FLOOR_FRAC = 0.03         # noise floor at least this fraction of the stroke level
QUIET_FRAC = 0.15         # stroke level at least this fraction of the song's
WIN_S = 0.040             # a slot takes the strongest attack within +- this ...
WIN_FRAC = 0.4            # ... and at most this many slot widths
PEAK_LATE = 0.060         # the flux peak may come this long after the attack (strum spread)
HIT_AT = 0.30             # normalised strength (0 noise floor, 1 full stroke) where P(hit) = 0.5:
                          #   an up stroke restruck on ringing strings (the "a" of a 16th pattern)
                          #   sits at 0.25-0.35, empty slots of a clean guitar below 0.15
HIT_SLOPE = 0.08
SILENT_DB = -30.0         # a bar this far below the song's loud bars: no strokes
ATTACK_BACK = 6           # stroke time: walk back from the flux peak at most this many frames
ATTACK_RISE = 0.3         # ... to where the rise reaches this fraction of the peak
# grid
HYPS = ((8, 0.5), (8, 0.58), (16, 0.5), (16, 0.58), (12, 0.5))
SIGMA_T = 0.018           # timing spread of an attack around its grid position (s)
BACKGROUND = 0.15         # weight of the uniform (off-grid) component
VOTE_MIN = 0.15           # normalised strength for an attack to vote on the grid ...
VOTE_POW = 0.0            # ... with weight strength ** VOTE_POW (0: one vote each; weak up strokes
                          #     of a 16th pattern must count as much as the strong beats)
SWITCH = 8.0              # nats a grid change between bars costs ...
SWITCH_SECTION = 2.0      # ... and at a section boundary (sections=): parts change grid there
SWING_MAX = 0.62          # above this a shuffle is the 12 grid
OFFSET_MAX = 0.040        # attack-vs-beat offset (s) the slots may be shifted by
# direction
PRIOR_ALT = 0.85          # P(down) on a pendulum-down slot (1 - on a pendulum-up slot)
PRIOR_ALLDOWN = 0.90      # P(down) on every slot of an all-down segment
DIR_CUES = ("rise", "low", "bass", "cent", "loud", "lag")
# down strokes: restrike the loud (bass) notes, more of the new energy in the bass, raise the
# bass band, lower centre, louder, bass strings sound first
DIR_SIGN = {"rise": 1, "low": 1, "bass": 1, "cent": -1, "loud": 1, "lag": -1}
ALT_CUES = {"rise": 1.0, "low": 0.5, "bass": 0.5, "loud": 0.5}  # alternation evidence = weighted effect sizes
STROKE_CUES = ("rise", "low", "bass")  # per-stroke evidence: only the cues about which strings were hit
DIR_BARS = 4              # alternation evidence over +- this many bars
ALT_INFORM = 2.0          # some part of the song must alternate this clearly for the cues to count
DIR_NEAR = 1              # all-down judged on the off-beats of +- this many bars ...
ALLDOWN_AT = 0.25         # ... sounding this far from the reference ups towards the reference downs
ALT_MIN_N = 8             # strokes needed in each group
ALT_DENSE = 0.6           # all-down needs at least this share of the off-beat slots played
DIR_MIN_RUN = 4           # all-down runs shorter than this many bars are dropped
AUDIO_GAIN = 0.5          # weight of the audio log ratio against the prior
AUDIO_CLIP = 4.0
BASS_HZ = 135.0           # below: the lowest two strings' fundamentals (E2-C3)
LO_BAND = (60.0, 190.0)   # onset-order bands (Hz): bass strings vs pick noise
ATTACK_BAND = (1000.0, 8000.0)
ENV_HOP = 32              # 1.45 ms band envelopes
PRESENCE_FULL = 0.5       # guitar presence at which it no longer lowers the confidences
# mute / pluck
MUTE_AT = 0.6             # P(mute) to call a stroke a mute
MUTE_PRIOR = 0.05
MUTE_DECAY = 0.25         # 70-150 ms after / attack peak at which a stroke starts to count as muted
MUTE_KILL = 0.6           # ... and after / before the attack
STYLE_BARS = 1            # style decided on the attacks of +- this many bars
STYLE_MIN = 6             # ... when there are at least this many
ARP_NOTES = 2.1           # mean new notes per attack below this: arpeggio
STRUM_NOTES = 2.25        # ... at or above this: strum (in between: mixed)
CHUCK_STRUM = 0.2         # ... unless at least this share of the attacks are chucks: strum
ARP_SHARE, STRUM_SHARE = 0.65, 0.35  # bar style from its share of plucks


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


# ------------------------------------------------------------------ front end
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
    return np.asarray(y, np.float32)


def _sigmoid(x):
    return 1.0 / (1.0 + np.exp(-np.clip(x, -50, 50)))


def mel_spec(y: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(mel magnitudes N_MELS x frames / song reference, frame times, band centre Hz) of mono
    audio at SR; computed in chunks so a 7-minute song stays small (float32)."""
    import librosa
    from numpy.lib.stride_tricks import sliding_window_view

    fb = librosa.filters.mel(sr=SR, n_fft=N_FFT, n_mels=N_MELS, fmin=FMIN, fmax=FMAX).astype(np.float32)
    hz = librosa.mel_frequencies(n_mels=N_MELS + 2, fmin=FMIN, fmax=FMAX)[1:-1]
    n = 1 + len(y) // HOP
    yp = np.pad(np.asarray(y, np.float32), (N_FFT // 2, N_FFT // 2 + HOP))
    win = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(N_FFT) / N_FFT)).astype(np.float32)
    out = np.empty((N_MELS, n), np.float32)
    step = 2048
    for f0 in range(0, n, step):
        f1 = min(n, f0 + step)
        fr = sliding_window_view(yp[f0 * HOP:(f1 - 1) * HOP + N_FFT], N_FFT)[::HOP]
        out[:, f0:f1] = fb @ np.abs(np.fft.rfft(fr * win, axis=1)).astype(np.float32).T
    out /= float(np.percentile(out, 99.5)) or 1.0
    return out, np.arange(n) * HOP / SR, hz


def log_mel(y: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """mel_spec() log-compressed: log1p(LOG_MUL * M)."""
    M, ft, hz = mel_spec(y)
    return np.log1p(LOG_MUL * M), ft, hz


def superflux(L: np.ndarray) -> np.ndarray:
    """Per-band positive flux (bands x frames): L[t] - max over +-1 band of L[t - LAG]."""
    from scipy.ndimage import maximum_filter1d

    mx = maximum_filter1d(L, 3, axis=0)
    D = np.zeros_like(L)
    np.maximum(L[:, LAG:] - mx[:, :-LAG], 0, out=D[:, LAG:])
    return D


def onset_envelope(y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(onset envelope, frame times) of mono audio at SR (the summed SuperFlux)."""
    L, ft, _ = log_mel(y)
    return superflux(L).sum(0).astype(np.float64), ft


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


def _band_env(y: np.ndarray, band) -> np.ndarray:
    """RMS envelope (ENV_HOP hop, 3 hops long) of y band-passed to `band` (Hz)."""
    from scipy.signal import butter, sosfilt

    sos = butter(2, [band[0] / (SR / 2), band[1] / (SR / 2)], "band", output="sos")
    x = sosfilt(sos, y).astype(np.float64)
    c = np.concatenate([[0.0], np.cumsum(x * x)])
    idx = np.arange(0, len(y), ENV_HOP)
    a, b = np.clip(idx - ENV_HOP, 0, len(y)), np.clip(idx + 2 * ENV_HOP, 0, len(y))
    return np.sqrt((c[b] - c[a]) / np.maximum(b - a, 1))


def _rise_time(env: np.ndarray, t: float, *, before=0.05, gap=0.010, after=0.08, frac=0.25,
               min_ratio=1.5) -> tuple[float, float]:
    """(time a fine envelope starts rising near t, rise ratio): the first point of
    [t - gap, t + after] above pre + frac * (peak - pre), pre = median of [t - before, t - gap].
    NaN time when the envelope rises less than min_ratio."""
    def k(s):
        return int(round(s * SR / ENV_HOP))

    i = k(t)
    a, s0, z = max(0, i - k(before)), max(0, i - k(gap)), min(len(env), i + k(after))
    pre, post = env[a:max(a + 1, s0)], env[s0:z]
    if not len(pre) or not len(post):
        return float("nan"), 1.0
    p0, p1 = float(np.median(pre)), float(post.max())
    ratio = (p1 + 1e-12) / (p0 + 1e-12)
    if ratio < min_ratio:
        return float("nan"), ratio
    j = int(np.argmax(post >= p0 + frac * (p1 - p0)))
    return (s0 + j) * ENV_HOP / SR, ratio


HARMONICS = (12, 19, 24, 28, 31, 34, 36)   # semitones above a fundamental: harmonics 2..8


def _sieve(v: np.ndarray, thr: float) -> list[int]:
    """Notes (semitone indices) of a semitone spectrum, low to high: local maxima above
    thr * max that are not harmonics of a lower note already taken."""
    top = float(v.max())
    shadow = np.zeros(len(v), bool)
    out = []
    if top <= 0:
        return out
    for m in range(len(v)):
        if v[m] < thr * top or shadow[m] or (m and v[m - 1] > v[m]) or (m + 1 < len(v) and v[m + 1] > v[m]):
            continue
        out.append(m)
        for h in HARMONICS:
            shadow[max(0, m + h - 1):m + h + 2] = True
    return out


def attack_notes(y: np.ndarray, t: float, t_next: float) -> tuple[int, int]:
    """Notes around an attack, from the semitone spectrum (E2..E6) of up to 186 ms after it (cut
    at the next attack) against the 186 ms before it:
      new      notes in the linear rise (after - before): a strum restrikes several strings,
               an arpeggio pluck one
      rising   sounding notes (after) that got at least 1 dB louder: a down stroke restrikes the
               loud bass notes, an up stroke leaves them decaying
    (-1, -1) when there is not enough audio around the attack."""
    n = 4096
    i = int(round(t * SR))
    a = i + int(0.010 * SR)
    z = min(len(y), a + n, int(round(min(t_next, 1e6) * SR)) - int(0.005 * SR))
    if z - a < 1024 or i - n < 0:
        return -1, -1
    w = np.hanning(n)
    post = np.zeros(n)
    post[:z - a] = y[a:z] * w[:z - a] * math.sqrt(n / (z - a))
    P = np.abs(np.fft.rfft(post))
    Q = np.abs(np.fft.rfft(y[i - n:i] * w))
    f = 440.0 * 2 ** ((np.arange(40, 89) - 69) / 12)
    b = np.clip(np.round(f * n / SR).astype(int), 1, len(P) - 2)
    p = np.maximum(np.maximum(P[b - 1], P[b]), P[b + 1])
    q = np.maximum(np.maximum(Q[b - 1], Q[b]), Q[b + 1])
    new = len(_sieve(np.maximum(p - q, 0), 0.25))
    rising = sum(1 for m in _sieve(p, 0.1) if p[m] >= 1.122 * q[m])
    return new, rising


# ------------------------------------------------------------------ grid model
def _wrapped(d, s):
    d = (d + 0.5) % 1.0 - 0.5
    return np.exp(-0.5 * (d / s) ** 2) / (s * math.sqrt(2 * math.pi))


def grid_loglik(phases: np.ndarray, weights: np.ndarray, ibis: np.ndarray) -> np.ndarray:
    """Weighted log-likelihood of attack phases (0..1 in the beat) under each of HYPS: equal
    narrow peaks at the grid's positions over a uniform background (see module doc)."""
    out = np.zeros(len(HYPS))
    if not len(phases):
        return out
    s = np.maximum(0.02, SIGMA_T / np.maximum(ibis, 1e-3))
    for h, (g, sw) in enumerate(HYPS):
        pos = G.beat_fractions(g, sw)
        dens = sum(_wrapped(phases - p, s) for p in pos) / len(pos)
        out[h] = float(np.sum(weights * np.log(BACKGROUND + (1 - BACKGROUND) * dens)))
    return out


def viterbi_segments(ll: np.ndarray, switch=SWITCH) -> list[int]:
    """Best hypothesis per bar with a penalty of `switch` per change (ll: bars x hyps).
    `switch` is one number, or one per bar: switch[i] is the cost of a change between bar
    i - 1 and bar i (switch[0] is not used)."""
    n, m = ll.shape
    if not n:
        return []
    cost = np.broadcast_to(np.asarray(switch, float), (n,))
    score = ll[0].copy()
    back = np.zeros((n, m), int)
    for i in range(1, n):
        best = int(np.argmax(score))
        move = score[best] - cost[i]
        back[i] = np.where(score >= move, np.arange(m), best)
        score = np.maximum(score, move) + ll[i]
    path = [int(np.argmax(score))]
    for i in range(n - 1, 0, -1):
        path.append(int(back[i][path[-1]]))
    return path[::-1]


def _runs(labels) -> list[tuple[int, int]]:
    """[(first, end)) of runs of equal labels."""
    out, a = [], 0
    for i in range(1, len(labels) + 1):
        if i == len(labels) or labels[i] != labels[a]:
            out.append((a, i))
            a = i
    return out


# ------------------------------------------------------------------ the detector
class _Analysis:
    """All intermediate data of one detection (kept together for diagnostics)."""

    def __init__(self, y: np.ndarray, bars: Sequence[dict], ts: int, presence: dict | None,
                 sections: Sequence[dict] | None = None):
        self.y, self.bars, self.ts = y, list(bars), int(ts)
        self.presence = presence
        self.nb = len(self.bars)
        # the section of every bar (-1: none, or no sections given): grid segments are cut at
        # section boundaries, and a grid change costs SWITCH_SECTION there instead of SWITCH
        self.part = np.full(self.nb, -1, int)
        if sections:
            for si, idx in enumerate(G.section_bars(sections, self.bars)):
                self.part[idx] = si

    # ---- front end, levels
    def front(self):
        from scipy.ndimage import maximum_filter1d

        self.M, self.ft, self.hz = mel_spec(self.y)
        self.D = superflux(np.log1p(LOG_MUL * self.M))
        self.env = env = self.D.sum(0).astype(np.float64)
        pk = np.flatnonzero((env >= maximum_filter1d(env, 5)) & (env > 1e-6))
        self.pk = pk[np.r_[True, np.diff(pk) > 1]] if len(pk) else pk
        self.att = np.array([_attack(env, int(j)) for j in self.pk], int)
        y = self.y.astype(np.float64)
        c = np.concatenate([[0.0], np.cumsum(y * y)])
        idx = np.arange(len(self.ft)) * HOP
        a, b = np.clip(idx - 512, 0, len(y)), np.clip(idx + 512, 0, len(y))
        self.rms = np.sqrt((c[b] - c[a]) / np.maximum(b - a, 1))

    def levels(self):
        ft, env = self.ft, self.env
        nb = self.nb
        fr = [(int(np.searchsorted(ft, b["start"])), int(np.searchsorted(ft, b["end"]))) for b in self.bars]
        self.frames = fr
        # a bar's level is the median of its frames, so the ringing tail or the first attack of a
        # neighbouring bar does not make a silent bar count as played
        bar_rms = np.array([float(np.median(self.rms[a:z])) if z > a else 0.0 for a, z in fr])
        loud = float(np.percentile(bar_rms, 90)) if nb else 0.0
        self.bar_db = 20 * np.log10(np.maximum(bar_rms, 1e-12) / max(loud, 1e-12))
        self.silent = (bar_rms < loud * 10 ** (SILENT_DB / 20)) | (loud < 1e-6)
        pk_t = ft[self.pk]
        pk_bar = [self.pk[(pk_t >= b["start"]) & (pk_t < b["end"])] for b in self.bars]
        hi = np.zeros(nb)
        lo = np.zeros(nb)
        for i in range(nb):
            a, z = max(0, i - LOCAL_BARS), min(nb, i + LOCAL_BARS + 1)
            vals = np.concatenate([env[pk_bar[k]] for k in range(a, z)])
            top = np.sort(vals)[-TOP_PER_BAR * (z - a):]
            hi[i] = float(np.percentile(top, 75)) if len(top) else 0.0
            f0, f1 = fr[a][0], fr[z - 1][1]
            lo[i] = float(np.median(env[f0:f1])) if f1 > f0 else 0.0
        ok = ~self.silent & (hi > 0)
        self.hi_song = float(np.percentile(hi[ok], 90)) if ok.any() else 0.0
        self.hi = np.maximum(hi, QUIET_FRAC * self.hi_song)
        self.lo = np.maximum(np.maximum(lo, FLOOR_FRAC * self.hi), 1e-9)
        # clarity: full stroke vs noise floor, 0 (x2) .. 1 (x10 and more)
        self.clarity = np.clip((np.log(np.maximum(hi, 1e-12) / self.lo) - math.log(2)) / math.log(5), 0, 1)
        self.clarity[self.silent] = 0.0

    def norm(self, s, i):
        """Strength s of an attack in bar i on the 0 (noise floor) .. 1 (full stroke) scale."""
        hi, lo = self.hi[i], self.lo[i]
        if hi <= lo:
            return np.full(np.shape(s), -10.0)
        return np.log(np.maximum(s, 1e-12) / lo) / math.log(hi / lo)

    # ---- grid per segment
    def beat_table(self):
        t0, t1, bi = [], [], []
        for i, b in enumerate(self.bars):
            bt = [float(x) for x in b["beats"]]
            for j, a in enumerate(bt):
                z = bt[j + 1] if j + 1 < len(bt) else float(b["end"])
                if z > a:
                    t0.append(a)
                    t1.append(z)
                    bi.append(i)
        return np.array(t0), np.array(t1), np.array(bi, int)

    def grid(self):
        ft, env = self.ft, self.env
        t0, t1, bi = self.beat_table()
        at = ft[self.att]
        if len(t0):
            j = np.clip(np.searchsorted(t0, at, side="right") - 1, 0, len(t0) - 1)
            ok = (at >= t0[j]) & (at < t1[j])
            bar = np.where(ok, bi[j], -1)
            ibi = t1[j] - t0[j]
            start = t0[j]
        else:
            ok = np.zeros(len(at), bool)
            bar = np.full(len(at), -1)
            ibi, start = np.ones(len(at)), np.zeros(len(at))
        x = np.full(len(at), -1.0)
        for i in range(self.nb):
            m = bar == i
            if m.any() and not self.silent[i]:
                x[m] = self.norm(env[self.pk[m]], i)
        vote = ok & (x >= VOTE_MIN)
        # constant offset between the attacks and the beats (beat tracker vs first string)
        ph = (at - start) / np.maximum(ibi, 1e-3)
        dev = ((ph + 0.5) % 1.0 - 0.5) * ibi
        near = vote & (np.abs(dev) < 0.12 * ibi) & (x >= 0.5)
        self.offset = float(np.clip(np.median(dev[near]), -OFFSET_MAX, OFFSET_MAX)) if near.sum() >= 4 else 0.0
        ph = ((at - self.offset - start) / np.maximum(ibi, 1e-3)) % 1.0
        self.att_t, self.att_bar, self.att_x, self.att_phase = at, bar, x, ph
        ll = np.zeros((self.nb, len(HYPS)))
        for i in range(self.nb):
            m = vote & (bar == i)
            if m.any():
                ll[i] = grid_loglik(ph[m], np.clip(x[m], 0, 1) ** VOTE_POW, ibi[m])
        self.ll = ll
        cost = np.full(self.nb, SWITCH)
        cost[1:][self.part[1:] != self.part[:-1]] = SWITCH_SECTION
        path = viterbi_segments(ll, cost)
        self.segments = []
        for a, z in _runs(list(zip(path, self.part))):
            g, sw = HYPS[path[a]]
            if g in (8, 16):
                m = vote & (bar >= a) & (bar < z)
                p = ph[m]
                p = (p * 2) % 1.0 if g == 16 else p
                w = np.clip(x[m], 0, 1)
                off = (p > 0.4) & (p < 0.75)
                sw = 0.5
                if off.sum() >= 3:
                    o = np.argsort(p[off])
                    cw = np.cumsum(w[off][o])
                    med = float(p[off][o][min(len(o) - 1, int(np.searchsorted(cw, cw[-1] / 2)))])
                    sw = 0.5 if med < 0.535 else round(min(SWING_MAX, med), 2)
            self.segments.append({"bars": [a, z], "grid": g, "swing": sw})
        self.bar_grid = np.full(self.nb, G.DEFAULT_GRID, int)
        self.bar_swing = np.full(self.nb, G.STRAIGHT)
        self.bar_seg = np.zeros(self.nb, int)
        for si, s in enumerate(self.segments):
            a, z = s["bars"]
            self.bar_grid[a:z] = s["grid"]
            self.bar_swing[a:z] = s["swing"]
            self.bar_seg[a:z] = si

    # ---- slots
    def slots(self):
        ft, env, pk, att = self.ft, self.env, self.pk, self.att
        pk_t, att_t = ft[pk], ft[att]
        self.slot_t, self.hitp, self.strength, self.peak, self.attack = [], [], [], [], []
        for i, b in enumerate(self.bars):
            st = G.bar_slots(b, int(self.bar_grid[i]), self.ts, float(self.bar_swing[i]))
            width = G.slot_widths(st, b)
            n = len(st)
            s = np.zeros(n)
            pj = np.full(n, -1)
            aj = np.full(n, -1)
            for k in np.flatnonzero(~np.isnan(st)):
                c = st[k] + self.offset
                w = min(WIN_S, WIN_FRAC * width[k])
                lo_, hi_ = np.searchsorted(pk_t, c - w), np.searchsorted(pk_t, c + w + PEAK_LATE, side="right")
                for q in range(lo_, hi_):
                    if abs(att_t[q] - c) <= w and env[pk[q]] > s[k]:
                        s[k], pj[k], aj[k] = env[pk[q]], pk[q], att[q]
            h = np.where(s > 0, _sigmoid((self.norm(s, i) - HIT_AT) / HIT_SLOPE), 0.0)
            h[np.isnan(st)] = 0.0
            if self.silent[i]:
                h[:] = 0.0
            self.slot_t.append(st)
            self.hitp.append(h)
            self.strength.append(s)
            self.peak.append(pj)
            self.attack.append(aj)

    # ---- per-stroke features
    def features(self):
        """Features of every candidate stroke (P(hit) >= 0.2)."""
        rows = [(i, int(k)) for i in range(self.nb) for k in np.flatnonzero(self.hitp[i] >= 0.2)]
        self.cand = rows
        n = len(rows)
        F = {k: np.full(n, np.nan) for k in ("t", "tc", "low", "bass", "rise", "cent", "loud", "lag",
                                             "flat", "decay", "kill", "npitch")}
        self.F = F
        if not n:
            return
        lhz = np.log2(self.hz)
        low, mid, bass = self.hz < LOW_HZ, self.hz < 1000.0, self.hz < BASS_HZ
        F["tc"] = np.array([self.ft[self.attack[i][k]] for i, k in rows])
        # exact attack: where the 1-8 kHz envelope (pick noise of the first string) starts rising
        hf_env = _band_env(self.y, ATTACK_BAND)
        tr = np.array([_rise_time(hf_env, t)[0] for t in F["tc"]])
        good = ~np.isnan(tr)
        bias = float(np.median(tr[good] - F["tc"][good])) if good.sum() >= 3 else 0.0
        F["t"] = np.where(good, tr, F["tc"] + bias)
        order = np.argsort(F["t"])
        nxt = np.full(n, np.inf)
        nxt[order[:-1]] = F["t"][order[1:]]
        lo_env = _band_env(self.y, LO_BAND)
        ft, M = self.ft, self.M
        for r, (i, k) in enumerate(rows):
            a, j = int(self.attack[i][k]), int(self.peak[i][k])
            d = self.D[:, a:j + 2].sum(1).astype(np.float64)
            tot = float(d.sum()) + 1e-9
            F["cent"][r] = float((d * lhz).sum()) / tot
            F["loud"][r] = math.log(self.strength[i][k] + 1e-9)
            F["flat"][r] = float(np.exp(np.mean(np.log(d + 1e-3))) / (np.mean(d) + 1e-3))
            t = F["t"][r]
            f = int(np.searchsorted(ft, t))
            stop = int(np.searchsorted(ft, nxt[r] - 0.012)) if np.isfinite(nxt[r]) else f + 13
            # linear energy the stroke adds below 190 Hz, as a share of what it adds below 1 kHz
            z = min(max(min(f + 6, stop), f + 2), M.shape[1])
            inc = np.maximum(M[:, f:z] - M[:, max(0, f - 3)][:, None], 0).sum(1)
            F["low"][r] = float(inc[low].sum()) / (float(inc[mid].sum()) + 1e-9)
            # does it restrike the bass strings: level below 135 Hz after vs before the attack
            F["bass"][r] = math.log((float(M[bass, f + 1:max(f + 2, z)].mean()) + 1e-6)
                                    / (float(M[bass, max(0, f - 4):max(1, f - 1)].mean()) + 1e-6))
            F["lag"][r] = _rise_time(lo_env, t, min_ratio=2.0)[0] - t
            # energy before / at / after the attack (frames of HOP)
            pre = self.rms[max(0, f - 6):max(0, f - 1)]
            peak = self.rms[f:f + 4]
            post = self.rms[f + 6:max(f + 6, min(f + 13, stop))]
            if len(pre) and len(peak) and len(post) >= 3:
                F["decay"][r] = float(np.median(post)) / (float(peak.max()) + 1e-9)
                F["kill"][r] = float(np.median(post)) / (float(np.median(pre)) + 1e-9)
            F["npitch"][r], F["rise"][r] = attack_notes(self.y, t, nxt[r])
        for k in ("npitch", "rise"):
            F[k][F[k] < 0] = np.nan
        # loudness relative to the strokes around it (+-2 bars): verse and chorus dynamics differ
        bar = np.array([i for i, _ in rows], int)
        loud = F["loud"].copy()
        for i in np.unique(bar):
            w = np.abs(bar - i) <= 2
            F["loud"][bar == i] = loud[bar == i] - np.median(loud[w])

    # ---- kinds (pluck / mute)
    def kinds(self):
        F, n = self.F, len(self.cand)
        # mute: the stroke kills the ringing (post well below pre and below its own peak)
        dec = np.log(np.maximum(np.nan_to_num(F["decay"], nan=1.0), 1e-6))
        kil = np.log(np.maximum(np.nan_to_num(F["kill"], nan=1.0), 1e-6))
        z = -1.0 - 2.0 * (dec - math.log(MUTE_DECAY)) - 1.5 * (kil - math.log(MUTE_KILL))
        pm = np.where(np.isnan(F["decay"]), MUTE_PRIOR, _sigmoid(z))
        # style: mean number of new notes per attack over +-STYLE_BARS bars, and the share of
        # chucks among them: an arpeggio has no chucks, while a strum around chucks (boom-chuck)
        # restrikes strings that were just stopped or still ring and can start as few new notes
        # as an arpeggio
        bar = np.array([i for i, _ in self.cand], int)
        hit = np.array([self.hitp[i][k] for i, k in self.cand])
        npi = F["npitch"]
        mean = np.full(self.nb, np.nan)
        chuck = np.zeros(self.nb)
        for i in range(self.nb):
            near = (np.abs(bar - i) <= STYLE_BARS) & (hit >= 0.5)
            m = near & ~np.isnan(npi) & (pm < MUTE_AT)
            if m.sum() >= STYLE_MIN:
                mean[i] = float(np.average(npi[m], weights=hit[m]))
                chuck[i] = float(np.sum(near & (pm >= MUTE_AT))) / float(np.sum(near))
        self.notes_per_attack, self.chuck_share = mean, chuck  # diagnostics
        strum = (mean >= STRUM_NOTES) | (chuck >= CHUCK_STRUM)
        self.region = np.where(np.isnan(mean) | strum, "strum", np.where(mean < ARP_NOTES, "arpeggio", "mixed"))
        for a, z in _runs(list(self.region)):  # an arpeggio part lasts more than one bar
            if self.region[a] == "arpeggio" and z - a < 2:
                self.region[a:z] = "mixed"
        isp = np.zeros(n, bool)
        for r in range(n):
            reg, v = self.region[bar[r]], npi[r]
            if pm[r] >= MUTE_AT or np.isnan(v):
                continue
            isp[r] = reg == "arpeggio" and v <= 3  # a "mixed" region keeps its strokes: strums
        self.p_pluck = np.where(np.isnan(npi), 0.5, _sigmoid((ARP_NOTES - np.nan_to_num(npi)) / 0.5))
        self.is_pluck, self.p_mute = isp, np.where(isp, 0.0, pm)

    # ---- direction
    def _effects(self, sel_dn, sel_up, feats=DIR_CUES):
        """Effect sizes (signed so that + = "down-slot strokes sound like downs, up-slot strokes
        like ups") and (mean down, mean up, sd) of each cue between two groups of strokes."""
        eff, stats = {}, {}
        for f in feats:
            v = self.F[f]
            good = ~np.isnan(v)
            a_, b_ = sel_dn & good, sel_up & good
            if a_.sum() >= 3 and b_.sum() >= 3:
                md, mu = float(np.mean(v[a_])), float(np.mean(v[b_]))
                var = (np.var(v[a_]) * a_.sum() + np.var(v[b_]) * b_.sum()) / (a_.sum() + b_.sum())
                sd = math.sqrt(var + 1e-6 + (0.02 * abs(md - mu)) ** 2)
                eff[f] = DIR_SIGN[f] * (md - mu) / sd
                stats[f] = (md, mu, sd)
        return eff, stats

    @staticmethod
    def _alt(eff):
        return sum(w * eff[f] for f, w in ALT_CUES.items()) if all(f in eff for f in ALT_CUES) else None

    def _llr(self, stats, eff, feats):
        """Naive-Bayes log ratio (down vs up) of every stroke from class statistics, on the cues
        of `feats` that separate the classes (effect >= 0.5)."""
        lr = np.zeros(len(self.cand))
        for f, (md, mu, sd) in stats.items():
            if f in feats and eff[f] >= 0.5:
                lr += np.clip(np.nan_to_num((self.F[f] - (md + mu) / 2) * (md - mu) / (sd * sd)), -2.0, 2.0)
        return np.clip(lr, -AUDIO_CLIP, AUDIO_CLIP)

    def directions(self):
        n = len(self.cand)
        bar = np.array([i for i, _ in self.cand], int)
        slot = np.array([k for _, k in self.cand], int)
        hit = np.array([self.hitp[i][k] for i, k in self.cand])
        grid = self.bar_grid[bar] if n else np.zeros(0, int)
        pend = np.array([G.pendulum(int(g), int(k)) == "D" for g, k in zip(grid, slot)], bool)
        use = (hit >= 0.5) & ~self.is_pluck & (self.p_mute < MUTE_AT)
        # beat 1 is left out of the comparisons: chords change there, so its strokes restrike the
        # bass even in all-down playing
        beat1 = slot < np.array([G.per_beat(int(g)) for g in grid], int)
        dn, up = use & pend & ~beat1, use & ~pend
        # 1. how clearly the strokes alternate around every bar (+-DIR_BARS bars of its segment)
        alt = np.full(self.nb, np.nan)
        ref = np.zeros(n, bool)
        for i in range(self.nb):
            a, z = self.segments[self.bar_seg[i]]["bars"]
            w = (bar >= max(a, i - DIR_BARS)) & (bar < min(z, i + DIR_BARS + 1))
            if (dn & w).sum() >= ALT_MIN_N and (up & w).sum() >= ALT_MIN_N:
                v = self._alt(self._effects(dn & w, up & w, tuple(ALT_CUES))[0])
                alt[i] = np.nan if v is None else v
                if v is not None and v >= ALT_INFORM and self.bar_grid[i] == 8:
                    ref |= w  # the strokes that showed the alternation
        # 2. where the song clearly alternates on the 8 grid, the cues are calibrated: down / up
        #    stroke models from those strokes judge the other 8-grid bars. Without such a part
        #    (bleed, a pad, a song that never alternates) "the strokes sound alike" is no evidence:
        #    the pendulum stays.
        is8 = grid == 8
        informative = bool((dn & ref).sum() >= ALT_MIN_N and (up & ref).sum() >= ALT_MIN_N)
        self.dir_informative = informative
        down_bar = np.zeros(self.nb, bool)
        if informative:
            eff_r, stats_r = self._effects(dn & ref, up & ref)
            llr_ref = self._llr(stats_r, eff_r, tuple(ALT_CUES))
            mu_d, mu_u = float(np.mean(llr_ref[dn & ref])), float(np.mean(llr_ref[up & ref]))
            # 3. all-down: 8-grid bars whose own strokes do not alternate clearly (alt measured and
            #    below ALT_INFORM) with dense off-beats that sound well on the way from the reference
            #    ups to the reference downs (a down restruck an eighth after the last one rises less
            #    than the reference downs, so not all the way)
            for i in range(self.nb):
                if self.bar_grid[i] != 8 or self.silent[i] or not (alt[i] < ALT_INFORM):
                    continue
                lo, hi = i - DIR_NEAR, i + DIR_NEAR + 1
                w = up & is8 & (bar >= lo) & (bar < hi)
                played = sum(1 for j in range(max(0, lo), min(self.nb, hi)) if not self.silent[j])
                if w.sum() >= ALT_MIN_N // 2 and w.sum() / max(1, played * self.ts) >= ALT_DENSE:
                    down_bar[i] = (float(np.mean(llr_ref[w])) - mu_u) / max(mu_d - mu_u, 1e-6) >= ALLDOWN_AT
        for a, z in _runs(list(down_bar)):  # at least DIR_MIN_RUN bars in a row
                if down_bar[a] and z - a < DIR_MIN_RUN:
                    down_bar[a:z] = False
        self.alt_bar, self.down_bar = alt, down_bar
        alld = down_bar[bar] if n else np.zeros(0, bool)
        prior = np.where(pend, PRIOR_ALT, 1 - PRIOR_ALT) if n else np.zeros(0)
        prior[alld] = PRIOR_ALLDOWN
        # 4. per-stroke evidence: the song's reference models when there are some, else the two
        #    pendulum groups of the stroke's own segment; only the cues about which strings were hit
        llr = np.zeros(n)
        self.seg_dir = []
        for si, seg in enumerate(self.segments):
            a, z = seg["bars"]
            m = (bar >= a) & (bar < z)
            eff, stats = self._effects(dn & m & ~alld, up & m & ~alld)
            if informative:
                llr[m] = self._llr(stats_r, eff_r, STROKE_CUES)[m]
            else:
                llr[m] = self._llr(stats, eff, STROKE_CUES)[m]
            nd = int(down_bar[a:z].sum())
            v = self._alt(eff)
            self.seg_dir.append({"pendulum": "down" if nd == z - a else "mixed" if nd else "alternate",
                                 "alldown_bars": nd, "alt": None if v is None else round(float(v), 2),
                                 "effect": {f: round(float(x), 2) for f, x in eff.items()}})
        self.prior, self.llr = prior, llr
        # event directions: pendulum (or all-down) prior + audio; the per-slot `down` probabilities
        # carry the audio evidence only (0.5 without any), so strum_pattern's pattern library, not
        # the pendulum, decides directions the sound cannot tell
        self.p_down = _sigmoid(np.log(prior / (1 - prior)) + AUDIO_GAIN * llr)
        # the per-slot evidence only counts when it was measured against the song's reference
        # (a clearly alternating part): measured against a segment's own pendulum groups it can
        # only echo the pendulum (the off-beats of an all-down part, or a down restruck an eighth
        # after another down, sound "up"), and the pattern library already has the pendulum
        self.p_audio = _sigmoid(AUDIO_GAIN * llr) if informative else np.full(n, 0.5)
        self.p_audio[self.is_pluck] = 0.5

    # ---- assemble
    def assemble(self) -> list[BarStrums]:
        pres = self.presence.get("presence") if isinstance(self.presence, dict) else None
        self.pres_f = pres_f = 1.0 if pres is None else float(np.clip(float(pres) / PRESENCE_FULL, 0.05, 1.0) ** 0.5)
        by: dict[int, dict[int, int]] = {}
        for r, (i, k) in enumerate(self.cand):
            by.setdefault(i, {})[k] = r
        out = []
        for i, b in enumerate(self.bars):
            g = int(self.bar_grid[i])
            st, h = self.slot_t[i], self.hitp[i]
            n = len(st)
            down = np.full(n, 0.5)
            mute = np.full(n, MUTE_PRIOR)
            events = []
            level = float(np.clip((self.bar_db[i] - SILENT_DB) / 12.0, 0, 1))
            clar = float(self.clarity[i])
            for k, r in sorted(by.get(i, {}).items()):
                down[k] = self.p_audio[r]
                mute[k] = self.p_mute[r]
                if h[k] < 0.5:
                    continue
                pd = float(self.p_down[r])
                t = float(self.F["t"][r])
                vel = float(np.clip(self.strength[i][k] / self.hi[i], 0, 1))
                if self.is_pluck[r]:
                    events.append(StrumEvent(t=t, slot=k, dir=None, kind="pluck",
                                             conf=float(h[k] * clar * self.p_pluck[r]), vel=vel))
                    continue
                kind = "mute" if mute[k] >= MUTE_AT else "strum"
                events.append(StrumEvent(t=t, slot=k, dir="D" if pd >= 0.5 else "U", kind=kind,
                                         conf=float(h[k] * max(pd, 1 - pd) * clar), vel=vel))
            real = ~np.isnan(st)
            decisive = float(np.mean(np.abs(2 * h[real] - 1))) if real.any() else 0.0
            conf = 0.0 if self.silent[i] else decisive * clar * level * pres_f
            if not events:
                style = "none"
            else:
                share = sum(e.kind == "pluck" for e in events) / len(events)
                style = "arpeggio" if share >= ARP_SHARE else "strum" if share <= STRUM_SHARE else "mixed"
            events.sort(key=lambda e: e.t)
            out.append(BarStrums(index=i, grid=g, swing=float(self.bar_swing[i]), conf=float(np.clip(conf, 0, 1)),
                                 style=style, events=events, hit=np.clip(h, 0, 1), down=np.clip(down, 0, 1),
                                 mute=np.clip(mute, 0, 1)))
        return out

    def run(self) -> list[BarStrums]:
        self.front()
        self.levels()
        self.grid()
        self.slots()
        self.features()
        self.kinds()
        self.directions()
        return self.assemble()


def detect_strums(audio, bars: Sequence[dict], ts: int, *, sr: int | None = None,
                  presence: dict | None = None, sections: Sequence[dict] | None = None,
                  log=print) -> StrumResult:
    """Detect strokes on the guitar stem. See the module doc for the method and the contract.

    audio     guitar stem: path, or mono / (channels, n) samples at `sr`
    bars      timeline bars (index, start, end, beats, beat_offset, pickup, irregular ...)
    ts        time signature (beats per regular bar)
    presence  separate.guitar_presence() result (tempers the confidences)
    sections  optional timeline sections ({"start", "end"}, grid.section_bars): the grid is
              chosen per section (a change costs SWITCH_SECTION at a boundary, SWITCH inside a
              section) and segments never span two sections. None: one Viterbi over the song
    """
    y = _load(audio, sr)
    if not len(bars):
        return StrumResult(BACKEND, G.DEFAULT_GRID, G.STRAIGHT, [], {"segments": []})
    if len(y) < N_FFT:
        y = np.pad(y, (0, N_FFT - len(y)))
    A = _Analysis(y, bars, ts, presence, sections)
    out = A.run()
    # the song's main grid / swing: the grid of most non-silent bars
    use = [b for b, s in zip(out, A.silent) if not s] or out
    grids = [b.grid for b in use]
    grid = max(G.GRIDS, key=lambda g: (grids.count(g), g == G.DEFAULT_GRID))
    sw = [b.swing for b in use if b.grid == grid]
    swing = float(np.median(sw)) if sw else G.STRAIGHT
    segs = []
    for s, d in zip(A.segments, A.seg_dir):
        a, z = s["bars"]
        styles = [out[i].style for i in range(a, z) if out[i].style != "none"]
        segs.append({"bars": [int(a), int(z)], "grid": int(s["grid"]), "swing": float(s["swing"]),
                     "pendulum": d["pendulum"], "effect": d["effect"],
                     "style": max(sorted(set(styles)), key=styles.count) if styles else "none",
                     "conf": round(float(np.mean([out[i].conf for i in range(a, z)])), 2)})
    meta = {"onsets": int(len(A.pk)), "offset_ms": round(1000 * A.offset, 1), "segments": segs,
            "ref": round(float(A.hi_song), 3), "silent_bars": int(A.silent.sum())}
    desc = ", ".join(f"{s['bars'][0]}-{s['bars'][1] - 1}:{s['grid']}" for s in segs)
    log(f"  strokes: {sum(len(b.events) for b in out)} in {len(out)} bars, main grid {grid}"
        f"{f' swing {swing:.2f}' if swing != G.STRAIGHT else ''}, {len(segs)} segment(s) [{desc}], "
        f"{meta['silent_bars']} silent bars")
    return StrumResult(BACKEND, grid, swing, out, meta)
