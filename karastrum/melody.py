"""Lead melody of an analysed song, from its separated vocals (round 3, M1; docs/melody.md).

    python -m autostrum.melody library/<slug> [--tracker auto|swiftf0|fcpe|pyin] [--force] [--cross-check]
                                              [--out-dir DIR] [--no-score]

Reads <slug>.timeline.json and <slug>_work/vocals.wav (left by analyze.py) and writes the sidecar
<slug>.melody.json next to the timeline (the timeline itself is never changed); unless --no-score
also <slug>.melody.musicxml (lead sheet) and <slug>.melody.mid (tempo map on the real beats, plays
in sync with the recording) in --out-dir (default: the song folder), see autostrum/score.py.

Steps (docs/plans/2026-12-round3.md 3.2):
  1. f0 of the vocals: SwiftF0 (MIT; pYIN from librosa when it is not installed; --tracker fcpe uses
     FCPE when the optional torchfcpe is installed - compared in docs/melody.md, not a dependency),
     cached in <slug>_work/f0.npz. MIDI floats; the song's tuning offset is removed; frames with a low voicing
     confidence or far below the song's vocal level are unvoiced.
  2. one window per sung word of the timeline. The sung onsets: a line's aligned word starts are
     matched to the syllable onsets heard in the f0 (voicing onsets, pitch steps) by a monotonic DP
     (assign_onsets: the forced aligner squeezes short syllables together or puts a line's first
     words into the rest before it; the voicing does not); words left without one are searched
     within +-100 ms. The scoop at the start and the release at the end are left out, vibrato
     averages out in medians.
  3. notes inside a word: tracker octave jumps folded back, then dynamic programming over semitone
     states with a switching cost; a second note needs a stable pitch for most of a grid slot; at
     most 3 notes per word.
  4. soft key prior: a semitone outside the key costs a little (the evidence still wins); a chord
     tone on a strong beat gets a small bonus.
  5. octave correction per line: the singer's range (median +-9) and smooth lines.
  6. rhythm: onsets on the grid interpolated between the real beats (8ths; 16ths below 100 BPM or
     when the line has clear 16th onsets; triplets when the strum analysis found the 12 grid), a
     whole line at a time: order kept, no two notes on one slot, smallest total shift; an
     anticipation stays an anticipation (offbeats are not pulled to the beat).
  7. lengths to the next onset or to the end of the voicing; gaps shorter than an eighth are given
     to the note before, longer ones are rests; ties over bar lines are the score writer's job.
  8. a confidence per note (voicing, stability, how close to the semitone, the word's `uncertain`,
     and with --cross-check whether pYIN agrees); low ones are drawn grey in the score.
Repeated-section voting (3.2 step 9) is not done yet.

English and other space-separated languages: one window per word (several syllables become several
notes through step 3; the lyric goes on the first note).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .chordutil import chord_pcs, parse_chord
from .grid import per_beat

VERSION = 1
FMIN, FMAX = 60.0, 1200.0     # Hz, singing voices (B1 .. D6)
SR_TRACK = 16000               # trackers run on 16 kHz mono
HOP = 0.016                    # s per f0 frame (SwiftF0's hop; pYIN is run with the same)
VOICED_CONF = 0.5              # SwiftF0's calibrated voicing threshold (pYIN: its voiced flag)
QUIET_DB = 40.0                # frames this far below the song's loud vocal level count as unvoiced
TICKS = 12                     # positions in melody.json: 12 ticks per beat (8ths, 16ths, triplets)
ONSET_SEARCH = 0.10            # s around the aligned word start searched for the sung onset
SCOOP_S = 0.048                # pitch frames left out after an onset (scoop into the note)
RELEASE_S = 0.032              # ... and before the end of the voicing (pitch drop on release)
SWITCH_COST = 2.5              # DP: cost of changing semitone inside a word
EMIT_CLIP = 2.0                # DP: squared semitone error is clipped here (octave blips)
OUT_OF_KEY = 0.3               # per frame; moves the rounding boundary by 0.15 semitone
CHORD_TONE = 0.1               # per note decision, chord tone on a strong beat
MAX_NOTES_PER_WORD = 3
MIN_NOTE_SLOTS = 0.75          # a second note in a word lasts at least this many grid slots ...
MIN_NOTE_S = 0.09              # ... and at least this long
OCT_SHIFT_COST = 3.0           # octave correction: moving a note an octave
OCT_JUMP_FREE = 7              # ... leaps up to a fifth are free
OCT_JUMP_COST = 0.4            # ... each semitone of leap beyond
RANGE_HALF = 9                 # singer's range: median +- this
RANGE_COST = 0.5               # ... per semitone outside
OFFBEAT16 = 0.12               # quantisation: the "e" / "a" 16th positions cost this (in slot widths)
LOW_CONF = 0.45                # notes below are drawn grey
TRIPLET = 12


class MelodyUnavailable(Exception):
    """The melody cannot be made: .reason is "no_timeline" | "no_vocals" | "no_lyrics" | "no_tracker"
    | "no_bars" (a message for people is str(e))."""

    def __init__(self, reason: str, msg: str):
        super().__init__(msg)
        self.reason = reason


# ======================================================================= 1. f0 tracking
@dataclass
class F0:
    t: np.ndarray        # frame times (s), frame centres
    hz: np.ndarray       # f0 (Hz; any value where unvoiced)
    conf: np.ndarray     # voicing confidence 0..1 (voiced >= VOICED_CONF)
    loud: np.ndarray     # level (dB) around the frame
    tracker: str
    version: str

    def voiced(self, quiet_db: float = QUIET_DB) -> np.ndarray:
        v = (self.conf >= VOICED_CONF) & np.isfinite(self.hz) & (self.hz > 0)
        if v.any():
            ref = float(np.percentile(self.loud[v], 95))
            v &= self.loud >= ref - quiet_db
        return v

    def midi(self) -> np.ndarray:
        with np.errstate(divide="ignore", invalid="ignore"):
            return 69.0 + 12.0 * np.log2(np.where(self.hz > 0, self.hz, np.nan) / 440.0)


def hz_to_midi(hz):
    return 69.0 + 12.0 * np.log2(np.asarray(hz, float) / 440.0)


def tracker_version(name: str) -> str | None:
    """Installed version of a tracker, None when it cannot be used."""
    try:
        if name == "swiftf0":
            import swift_f0

            return str(swift_f0.__version__)
        if name == "pyin":
            import librosa

            return str(librosa.__version__)
        if name == "fcpe":
            import importlib.metadata

            import torchfcpe  # noqa: F401

            return importlib.metadata.version("torchfcpe")
    except Exception:  # noqa: BLE001 - missing / broken install
        return None
    return None


def pick_tracker(name: str = "auto") -> str:
    """auto = SwiftF0, pYIN when SwiftF0 is not installed. Raises MelodyUnavailable."""
    order = ["swiftf0", "pyin"] if name == "auto" else [name]
    for n in order:
        if tracker_version(n):
            return n
    raise MelodyUnavailable("no_tracker", f"音高追蹤器無法使用（{'、'.join(order)}）")


def track_array(y16: np.ndarray, tracker: str) -> F0:
    """f0 of mono 16 kHz audio."""
    y16 = np.ascontiguousarray(y16, dtype=np.float32)
    if tracker == "swiftf0":
        import swift_f0

        r = swift_f0.SwiftF0().detect(y16, SR_TRACK, fmin=FMIN, fmax=FMAX)
        return F0(r.timestamps, r.pitch_hz, r.confidence, r.loudness_db, "swiftf0", str(swift_f0.__version__))
    if tracker == "pyin":
        import librosa

        hop = int(round(HOP * SR_TRACK))
        f0, vf, vp = librosa.pyin(y16, fmin=FMIN, fmax=FMAX, sr=SR_TRACK, frame_length=1024, hop_length=hop)
        conf = np.where(vf, np.maximum(vp, VOICED_CONF), np.minimum(vp, VOICED_CONF - 0.01))
        rms = librosa.feature.rms(y=y16, frame_length=512, hop_length=hop)[0][: len(f0)]
        loud = 20 * np.log10(np.maximum(rms, 1e-7))
        t = np.arange(len(f0)) * hop / SR_TRACK
        return F0(t, np.nan_to_num(f0, nan=0.0), conf, loud, "pyin", str(librosa.__version__))
    if tracker == "fcpe":
        return _track_fcpe(y16)
    raise ValueError(f"unknown tracker {tracker!r}")


FCPE_VOICED = 0.05   # FCPE's peak activation that counts as voiced (mapped to VOICED_CONF); see docs/melody.md
_FCPE = {}


def _track_fcpe(y16: np.ndarray) -> F0:
    """FCPE (torchfcpe, MIT; bundled weights in the wheel) on the CPU: the peak of its 360-bin pitch
    activation is the voicing confidence (FCPE_VOICED -> 0.5), the local-argmax decoder the pitch. Its
    10 ms frames are taken onto SwiftF0's 16 ms grid (nearest frame), so the frame-count rules of the
    note making stay the same; loudness is the RMS of the 32 ms around each frame, like SwiftF0's."""
    import torch
    from importlib.metadata import version
    from torchfcpe import spawn_bundled_infer_model

    if "model" not in _FCPE:
        _FCPE["model"] = spawn_bundled_infer_model(device="cpu")
    m = _FCPE["model"]
    x = torch.from_numpy(np.ascontiguousarray(y16, dtype=np.float32))[None, :, None]
    with torch.no_grad():
        latent = m.model.forward(m.wav2mel(x, SR_TRACK))
        peak = latent.max(dim=-1).values[0].numpy().astype(np.float64)
        f0 = m.model.cent_to_f0(m.model.latent2cents_local_decoder(latent, mask=False))[0, :, 0].numpy()
    hop_in = m.get_hop_size() / SR_TRACK
    hop = int(round(HOP * SR_TRACK))
    n = max(1, len(y16) // hop)
    t = np.arange(n) * HOP
    k = np.clip(np.round(t / hop_in).astype(int), 0, len(peak) - 1)
    hz = np.where((f0[k] >= FMIN) & (f0[k] <= FMAX), f0[k], 0.0).astype(np.float64)
    conf = np.clip(peak[k] / (2 * FCPE_VOICED), 0.0, 1.0)
    pad = np.pad(np.asarray(y16, np.float64), (hop, hop))
    rms = np.sqrt(np.array([np.mean(pad[i * hop:i * hop + 2 * hop] ** 2) for i in range(n)]))
    return F0(t, hz, conf, 20 * np.log10(np.maximum(rms, 1e-7)), "fcpe", version("torchfcpe"))


def track(audio: Path, tracker: str = "auto") -> F0:
    from .audio import load_audio

    y, _ = load_audio(audio, sr=SR_TRACK, mono=True)
    return track_array(y, pick_tracker(tracker))


def _file_sig(p: Path) -> str:
    st = Path(p).stat()
    return f"{st.st_size}:{st.st_mtime_ns}"


def f0_key(vocals: Path, tracker: str) -> str:
    return f"{tracker}|{tracker_version(tracker)}|{FMIN}|{FMAX}|{HOP}|{_file_sig(vocals)}"


def load_f0(vocals: Path, work: Path, tracker: str = "auto", force: bool = False, log=print,
            name: str = "f0.npz") -> F0:
    """f0 of the vocals, cached in work/<name> (key: tracker + version + range + the vocals' size and
    mtime). Returns the F0 (tracker = the one actually used)."""
    tracker = pick_tracker(tracker)
    key = f0_key(vocals, tracker)
    path = Path(work) / name
    if not force and path.is_file():
        try:
            with np.load(path, allow_pickle=False) as z:  # closed again: Windows cannot replace an open file
                if str(z["key"]) == key:
                    log(f"  [cache] {name} ({tracker})")
                    return F0(z["t"], z["hz"], z["conf"], z["loud"], str(z["tracker"]), str(z["version"]))
        except Exception:  # noqa: BLE001 - a broken cache is recomputed
            pass
    t0 = time.time()
    f = track(vocals, tracker)
    log(f"  f0: {tracker} {f.version}, {len(f.t)} frames in {time.time() - t0:.1f} s")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.stem}.{os.getpid()}.tmp.npz")
    np.savez_compressed(tmp, t=f.t, hz=f.hz, conf=f.conf, loud=f.loud, tracker=f.tracker, version=f.version,
                        key=key)
    tmp.replace(path)
    return f


# ======================================================================= helpers: beats, key, chords
class Beats:
    """Every beat of the song in order (bar by bar), so a position is one global tick count
    (TICKS per beat) and a time is interpolated linearly between the real beats."""

    def __init__(self, bars: list[dict]):
        times, self.bar_of, self.idx = [], [], []
        for bi, b in enumerate(bars):
            off = int(b.get("beat_offset", 0) or 0)
            for i, t in enumerate(b["beats"]):
                times.append(float(t))
                self.bar_of.append(bi)
                self.idx.append(i + off)
        times.append(float(bars[-1]["end"]))
        self.t = np.array(times)
        self.n = len(times) - 1           # beats
        self.max_tick = self.n * TICKS
        self.bars = bars

    def time(self, tick: float) -> float:
        tick = min(max(tick, 0.0), float(self.max_tick))
        i = min(int(tick // TICKS), self.n - 1)
        f = (tick - i * TICKS) / TICKS
        return float(self.t[i] + f * (self.t[i + 1] - self.t[i]))

    def tick(self, t: float) -> float:
        """Fractional tick of a time (clamped to the song)."""
        i = int(np.clip(np.searchsorted(self.t, t, side="right") - 1, 0, self.n - 1))
        f = (t - self.t[i]) / max(1e-6, self.t[i + 1] - self.t[i])
        return float(np.clip(i * TICKS + f * TICKS, 0, self.max_tick))

    def pos(self, tick: int) -> tuple[int, int]:
        """(bar index, tick inside the bar counted from the full bar's start, as grid.py counts)."""
        if tick >= self.max_tick:
            return len(self.bars) - 1, (self.idx[-1] + 1) * TICKS
        i = tick // TICKS
        return self.bar_of[i], self.idx[i] * TICKS + tick % TICKS

    def beat_in_bar(self, tick: int) -> int:
        return self.idx[min(tick // TICKS, self.n - 1)]

    def bpm_near(self, a: float, b: float) -> float:
        i0 = int(np.clip(np.searchsorted(self.t, a) - 1, 0, self.n - 1))
        i1 = int(np.clip(np.searchsorted(self.t, b), i0 + 1, self.n))
        return float(60.0 / np.median(np.diff(self.t[i0:i1 + 1])))


def key_scale(key: str | None) -> set[int] | None:
    """Pitch classes of the key (minor: natural + raised 7th), None without a key."""
    p = parse_chord(key) if key else None
    if p is None:
        return None
    root, q, _ = p
    steps = (0, 2, 3, 5, 7, 8, 10, 11) if q.startswith("m") and not q.startswith("maj") else (0, 2, 4, 5, 7, 9, 11)
    return {(root + s) % 12 for s in steps}


def _chord_at(bars, beats: Beats, tick: int) -> set[int]:
    bi, at = beats.pos(tick)
    bar = bars[bi]
    beat = at // TICKS - int(bar.get("beat_offset", 0) or 0)
    ch = "N"
    for c in bar.get("chord_changes") or [{"at_beat": 0, "chord": bar.get("chord", "N")}]:
        if int(c.get("at_beat", 0)) <= beat:
            ch = c.get("chord", "N")
    _, pcs = chord_pcs(ch)
    return set(pcs)


def tuning_offset(midi: np.ndarray) -> float:
    """The singer's offset from equal temperament (semitones, -0.5..0.5): circular mean of the
    distance of every frame to its nearest semitone."""
    m = np.asarray(midi, float)
    m = m[np.isfinite(m)]
    if not len(m):
        return 0.0
    a = 2 * np.pi * (m - np.round(m))
    return float(np.arctan2(np.mean(np.sin(a)), np.mean(np.cos(a))) / (2 * np.pi))


def median_filter(x: np.ndarray, k: int = 5) -> np.ndarray:
    if len(x) < 3 or k < 2:
        return np.asarray(x, float).copy()
    h = k // 2
    p = np.pad(np.asarray(x, float), h, mode="edge")
    return np.median(np.lib.stride_tricks.sliding_window_view(p, 2 * h + 1), axis=1)


# ======================================================================= 2-3. words and notes in a word
@dataclass
class Word:
    li: int
    wi: int
    text: str
    start: float
    end: float
    uncertain: bool
    onset: float = 0.0
    how: str = "aligned"
    vend: float = 0.0          # end of the voicing


def words_of(tl: dict) -> list[Word]:
    """Sung words of the timeline in time order (punctuation / empty tokens skipped)."""
    out = []
    for li, ln in enumerate(tl.get("lyrics") or []):
        for wi, w in enumerate(ln.get("words") or []):
            text = str(w.get("text", "")).strip()
            if not text or not any(ch.isalnum() for ch in text) or w.get("start") is None:
                continue
            s = float(w["start"])
            out.append(Word(li, wi, text, s, float(w.get("end") or s),
                            bool(w.get("uncertain") or ln.get("uncertain"))))
    out.sort(key=lambda w: (w.start, w.li, w.wi))
    return out


def refine_onset(s: float, lo: float, hi: float, t, voiced, mf, loud) -> tuple[float, str]:
    """The sung onset near the aligned word start s, searched in [lo, hi]: a voicing onset (the
    vowel starts), else the largest pitch step, else a loudness dip; else s."""
    hop = float(t[1] - t[0]) if len(t) > 1 else HOP
    i0, i1 = int(np.searchsorted(t, lo)), int(np.searchsorted(t, hi))
    cands = [float(t[i]) - hop / 2 for i in range(max(1, i0), min(i1, len(t))) if voiced[i] and not voiced[i - 1]]
    if cands:
        return min(cands, key=lambda c: abs(c - s)), "voicing"
    best, bi = 0.0, None
    for i in range(max(3, i0), min(i1, len(t) - 3)):
        if voiced[i - 3:i + 3].all():
            d = abs(float(np.median(mf[i:i + 3])) - float(np.median(mf[i - 3:i])))
            if d >= 0.8 and (d > best + 0.05 or (abs(d - best) <= 0.05 and abs(t[i] - s) < abs(t[bi] - s))):
                best, bi = d, i
    if bi is not None:
        return float(t[bi]) - hop / 2, "pitch"
    dips = [i for i in range(max(1, i0), min(i1, len(t) - 5))
            if loud[i] <= loud[i - 1] and loud[i] <= loud[i + 1] and float(np.max(loud[i + 1:i + 5])) - loud[i] >= 6.0]
    if dips:
        return float(t[min(dips, key=lambda i: abs(t[i] - s))]), "loudness"
    return s, "aligned"


def _silent_at(s: float, nxt: float, t, voiced, loud, quiet_ref: float) -> bool:
    """No voiced frame and nothing louder than quiet_ref from s for SILENT_S (or up to the next word)."""
    i0, i1 = int(np.searchsorted(t, s)), int(np.searchsorted(t, min(s + SILENT_S, max(nxt, s + 0.1))))
    if i1 <= i0:
        return False
    return not voiced[i0:i1].any() and float(np.max(loud[i0:i1])) < quiet_ref


def onset_candidates(t, voiced, mf) -> list[tuple[float, str, bool]]:
    """Places where a sung syllable can start: [(time, "voicing" | "pitch", strong)]. A voicing onset
    is strong after >= 3 unvoiced frames with >= 5 voiced frames following (a consonant, a breath);
    pitch steps (>= 0.8 semitone between the 3 frames before and after, all voiced; not whole
    octaves, which are tracker errors) are the local maxima of the step. Times are frame boundaries (frame time - hop / 2)."""
    hop = float(t[1] - t[0]) if len(t) > 1 else HOP
    out = []
    n = len(t)
    for i in range(1, n):
        if voiced[i] and not voiced[i - 1]:
            strong = i >= 3 and not voiced[i - 3:i].any() and i + 5 <= n and voiced[i:i + 5].all()
            out.append((float(t[i]) - hop / 2, "voicing", bool(strong)))
    d = np.zeros(n)
    for i in range(3, n - 3):
        if voiced[i - 3:i + 3].all():
            d[i] = abs(float(np.median(mf[i:i + 3])) - float(np.median(mf[i - 3:i])))
            if d[i] >= 11 and abs(d[i] - 12 * round(d[i] / 12)) < 0.8:
                d[i] = 0.0  # a jump of whole octaves inside the voicing: the tracker, not the singer
    for i in range(3, n - 3):
        if d[i] >= 0.8 and d[i] == d[max(0, i - 3):i + 4].max() and not (d[i - 1] == d[i]):
            out.append((float(t[i]) - hop / 2, "pitch", False))
    out.sort()
    return out


ONSET_SIGMA = 0.25          # s: aligned start -> candidate distance per unit of cost
ONSET_SIGMA_UNSURE = 0.4    # ... for words the aligner marked uncertain
ONSET_MAX = 1.0             # s: farthest a word start is moved to a candidate
ONSET_MISS = 0.8            # a word that takes no candidate (keeps the local search): as a 200 ms move
SKIP_STRONG = 2.5           # a strong voicing onset no word starts on (CJK: almost every syllable has one)
SKIP_STRONG_WORDS = 0.5     # ... in space-separated languages (syllables inside words)
SKIP_WEAK = 0.4
SKIP_PITCH = 0.1            # pitch steps: melismas make them too
MIN_SYLLABLE = 0.1          # s: a word keeping its aligned start must start this long after the last onset
SILENT_MISS = 50.0          # a line whose first word starts in silence must take a candidate (none in reach: allowed)
SILENT_S = 0.3              # ... silent = no voiced frame and quiet (SILENT_DB below the vocal level) this long
SILENT_DB = 15.0              # (separated vocals: bleed sits 20-30 dB below the voice; a missed loud vowel does not)


def assign_onsets(starts: list[float], unsure: list[bool], cands, cjk: bool = True,
                  silent: list[bool] | None = None) -> list[int | None]:
    """Each word (aligned starts, in order) -> the index of the syllable-onset candidate it starts on, or
    None. Monotonic DP: cost |start - candidate| / sigma per matched word (at most ONSET_MAX away),
    ONSET_MISS per word without one, and a skip cost for every candidate near the words that no word
    takes (clear voicing onsets are expensive to leave unused: the forced aligner squeezes short
    syllables against their neighbours, the voicing does not). A word marked `silent` (transcribe() marks a
    line's first word whose aligned start is in a rest) cannot keep its aligned start."""
    W, C = len(starts), len(cands)
    if not W or not C:
        return [None] * W
    ct = np.array([c[0] for c in cands])
    lo, hi = min(starts) - 0.5, max(starts) + 1.5
    skip = np.array([0.0 if not (lo <= c[0] <= hi) else
                     (SKIP_PITCH if c[1] == "pitch" else (SKIP_STRONG if cjk else SKIP_STRONG_WORDS) if c[2] else SKIP_WEAK)
                     for c in cands])
    S = np.concatenate([[0.0], np.cumsum(skip)])        # S[j] = skip cost of candidates < j
    INF = 1e18
    # state: last used candidate + 1 (0 = none used yet)
    dp = np.full(C + 1, INF)
    dp[0] = 0.0
    back = []
    for i in range(W):
        sig = ONSET_SIGMA_UNSURE if unsure[i] else ONSET_SIGMA
        match = np.where(np.abs(ct - starts[i]) <= ONSET_MAX, np.abs(ct - starts[i]) / sig, INF)
        miss = SILENT_MISS if (silent is not None and silent[i] and (match < INF).any()) else ONSET_MISS
        # keeping the aligned start is only possible after the last placed onset (else it would be squeezed
        # to a few ms after it, which no sung syllable is): state s = candidate s - 1 was the last one used
        after = np.r_[True, starts[i] > ct + MIN_SYLLABLE]
        new = dp + np.where(after | ~(match < INF).any(), miss, SILENT_MISS)   # miss: state unchanged
        frm = np.arange(C + 1)                           # where each state came from (miss = itself)
        # take candidate j (state j+1) from state s <= j: dp[s] + skip of candidates s..j-1
        best_val, best_s = INF, 0
        for j in range(C):
            v = dp[j] - S[j]
            if v < best_val:
                best_val, best_s = v, j
            if match[j] < INF and best_val < INF:
                cost = best_val + S[j] + match[j]
                if cost < new[j + 1]:
                    new[j + 1], frm[j + 1] = cost, -(best_s + 1)   # negative = took candidate j
        back.append(frm)
        dp = new
    final = dp + (S[C] - S)
    s = int(np.argmin(final))
    out = [None] * W
    for i in range(W - 1, -1, -1):
        f = back[i][s]
        if f < 0:
            out[i] = s - 1
            s = -f - 1
    return out


def fold_octaves(x: np.ndarray) -> np.ndarray:
    """A word's frames with tracker octave errors folded back: a frame more than 6 semitones from the
    word's median moves by whole octaves towards it (runs of octave-up frames on reverberant vocals
    would otherwise become notes of their own)."""
    x = np.asarray(x, float)
    if len(x) < 3:
        return x
    m = float(np.median(x))
    k = np.round((m - x) / 12.0)
    return np.where(np.abs(x - m) > 6, x + 12 * k, x)


def segment_states(x: np.ndarray, scale: set[int] | None, switch: float = SWITCH_COST) -> np.ndarray:
    """Semitone state of every frame (Viterbi: squared error clipped at EMIT_CLIP, out-of-key cost,
    `switch` per change)."""
    lo, hi = int(np.floor(np.min(x))) - 1, int(np.ceil(np.max(x))) + 1
    states = np.arange(lo, hi + 1)
    E = np.minimum((x[:, None] - states[None, :]) ** 2, EMIT_CLIP)
    if scale:
        E = E + OUT_OF_KEY * np.array([0.0 if s % 12 in scale else 1.0 for s in states])[None, :]
    n, S = E.shape
    cost = E[0].copy()
    back = np.zeros((n, S), dtype=np.int32)
    for i in range(1, n):
        j = int(np.argmin(cost))
        stay = cost
        move = cost[j] + switch
        back[i] = np.where(stay <= move, np.arange(S), j)
        cost = np.minimum(stay, move) + E[i]
    path = np.zeros(n, dtype=np.int32)
    path[-1] = int(np.argmin(cost))
    for i in range(n - 1, 0, -1):
        path[i - 1] = back[i, path[i]]
    return states[path]


def merge_segments(seg: list[list[int]], states: list[int], min_frames: int, max_n: int):
    """seg = [[first frame, end frame), ...] with a state each. Segments shorter than min_frames go to
    the neighbour with the closer pitch, equal neighbours join, then the shortest go until max_n."""
    seg, states = [list(s) for s in seg], list(states)

    def join(k):  # merge segment k into its better neighbour
        cand = [j for j in (k - 1, k + 1) if 0 <= j < len(seg)]
        j = min(cand, key=lambda j: (abs(states[j] - states[k]), -(seg[j][1] - seg[j][0])))
        a, b = min(j, k), max(j, k)
        keep = states[j]
        seg[a] = [seg[a][0], seg[b][1]]
        states[a] = keep
        del seg[b], states[b]

    def dedupe():
        k = 1
        while k < len(seg):
            if states[k] == states[k - 1]:
                seg[k - 1][1] = seg[k][1]
                del seg[k], states[k]
            else:
                k += 1

    dedupe()
    while len(seg) > 1:
        lens = [b - a for a, b in seg]
        k = int(np.argmin(lens))
        if lens[k] >= min_frames:
            break
        join(k)
        dedupe()
    while len(seg) > max_n:
        join(int(np.argmin([b - a for a, b in seg])))
        dedupe()
    return seg, states


def choose_pitch(x_med: float, scale: set[int] | None, chord: set[int] | None = None) -> int:
    """The semitone of a note from its median pitch: nearest, with the key prior / chord-tone bonus
    moving the rounding boundary a little."""
    best, bc = None, 1e9
    for c in (math.floor(x_med), math.ceil(x_med), int(round(x_med))):
        cost = (x_med - c) ** 2
        if scale and c % 12 not in scale:
            cost += OUT_OF_KEY
        if chord and c % 12 in chord:
            cost -= CHORD_TONE
        if cost < bc:
            best, bc = c, cost
    return int(best)


# ======================================================================= 5. octaves
def octave_fix(pitches: list[int], median: float) -> list[int]:
    """One line's notes: each note may move an octave (OCT_SHIFT_COST) when that makes the line
    smoother (leaps beyond a fifth cost OCT_JUMP_COST per semitone) or brings it into the singer's
    range (median +- RANGE_HALF). Viterbi over {-12, 0, +12}."""
    if not pitches:
        return []
    shifts = (-12, 0, 12)

    def unary(p, s):
        c = p + s
        return (OCT_SHIFT_COST if s else 0.0) + RANGE_COST * max(0.0, abs(c - median) - RANGE_HALF)

    def jump(a, b):
        return OCT_JUMP_COST * max(0, abs(a - b) - OCT_JUMP_FREE)

    cost = [unary(pitches[0], s) for s in shifts]
    back = []
    for i in range(1, len(pitches)):
        new, bk = [], []
        for s in shifts:
            opts = [cost[k] + jump(pitches[i - 1] + shifts[k], pitches[i] + s) for k in range(3)]
            k = int(np.argmin(opts))
            new.append(opts[k] + unary(pitches[i], s))
            bk.append(k)
        cost = new
        back.append(bk)
    k = int(np.argmin(cost))
    out = [0] * len(pitches)
    for i in range(len(pitches) - 1, -1, -1):
        out[i] = pitches[i] + shifts[k]
        if i:
            k = back[i - 1][k]
    return out


# ======================================================================= 6. rhythm
def line_grid(onsets: list[float], beats: Beats, tl: dict, section_grid: int | None = None) -> int:
    """Grid of one line: 12 when the strum analysis found triplets, else 16 below 100 BPM or when the
    line has clear 16th onsets (at least 2, or a fifth of them), else 8."""
    sa = tl.get("strum_analysis") or {}
    if sa.get("grid") == TRIPLET or section_grid == TRIPLET:
        return TRIPLET
    if not onsets:
        return 16
    if beats.bpm_near(min(onsets), max(onsets) + 0.01) < 100:
        return 16
    n16 = 0
    for t in onsets:
        f = (beats.tick(t) % TICKS) / TICKS
        d8 = min(abs(f - g) for g in (0, 0.5, 1))
        d16 = min(abs(f - g) for g in (0, 0.25, 0.5, 0.75, 1))
        n16 += d8 > 0.18 and d16 < 0.08
    return 16 if n16 >= 2 or n16 >= 0.2 * len(onsets) else 8


def quantize_line(times: list[float], grid: int, beats: Beats, min_tick: int = 0, reach: int = 3) -> list[int]:
    """Ticks of a line's onsets on `grid`: strictly increasing, >= min_tick, minimising the summed
    distance in slot widths (+ OFFBEAT16 for the "e" / "a" 16ths). Dynamic programming over the
    nearest +-reach slots of every onset; wider when that has no solution, greedy as a last resort."""
    step = TICKS // per_beat(grid)
    if not times:
        return []
    for r in (reach, 3 * reach):
        cands = []
        for t in times:
            k0 = int(round(beats.tick(t) / step)) * step
            cs = [k for k in range(k0 - r * step, k0 + (r + 1) * step, step) if min_tick <= k < beats.max_tick]
            cands.append([(k, _qcost(t, k, step, grid, beats)) for k in cs])
        res = _dp_increasing(cands)
        if res is not None:
            return res
    out, prev = [], min_tick - step
    for t in times:
        k = max(int(round(beats.tick(t) / step)) * step, prev + step)
        out.append(min(k, beats.max_tick - step))
        prev = out[-1]
    return out


def _qcost(t, k, step, grid, beats: Beats) -> float:
    w = max(1e-3, beats.time(k + step) - beats.time(k))
    c = abs(t - beats.time(k)) / w
    if grid == 16 and k % (TICKS // 2):
        c += OFFBEAT16
    return c


def _dp_increasing(cands):
    if any(not c for c in cands):
        return None
    prev = [(c, k, None) for k, c in cands[0]]  # (cost, tick, back index)
    table = [prev]
    for cs in cands[1:]:
        cur = []
        for k, c in cs:
            opts = [(p[0], j) for j, p in enumerate(prev) if p[1] < k]
            if not opts:
                cur.append((math.inf, k, None))
                continue
            pc, j = min(opts)
            cur.append((pc + c, k, j))
        table.append(cur)
        prev = cur
    j = int(np.argmin([p[0] for p in prev]))
    if not math.isfinite(prev[j][0]):
        return None
    out = []
    for row in range(len(table) - 1, -1, -1):
        out.append(table[row][j][1])
        j = table[row][j][2]
    return out[::-1]


# ======================================================================= the whole transcription
@dataclass
class Params:
    tracker: str = "auto"
    cross_check: bool = False

    def to_json(self):
        return {"tracker": self.tracker, "cross_check": self.cross_check}


def transcribe(tl: dict, f0: F0, cross: F0 | None = None, log=print) -> dict:
    """Notes of the lead melody from the timeline (bars, lyrics, key, chords) and the vocals' f0.
    Pure (no files). Returns the "tuning_cents", "range", "lines", "raw", "notes", "stats" parts of
    melody.json (docs/melody.md)."""
    bars = tl.get("bars") or []
    if not bars:
        raise MelodyUnavailable("no_bars", "時間軸沒有小節")
    words = words_of(tl)
    if not words:
        raise MelodyUnavailable("no_lyrics", "時間軸沒有逐字歌詞")
    beats = Beats(bars)
    ts = int(tl.get("time_signature", 4) or 4)
    scale = key_scale(tl.get("key"))
    t = np.asarray(f0.t, float)
    hop = float(t[1] - t[0]) if len(t) > 1 else HOP
    voiced = f0.voiced()
    midi_all = f0.midi()
    loud = np.asarray(f0.loud, float)

    # 1. tuning from the frames inside the sung words
    nxt_start = [w.start for w in words[1:]] + [words[-1].end + 1.0]
    inside = np.zeros(len(t), bool)
    for w, e in zip(words, nxt_start):
        inside[np.searchsorted(t, w.start):np.searchsorted(t, min(e, w.start + 4.0))] = True
    tune = tuning_offset(midi_all[voiced & inside])
    midi = midi_all - tune
    mf = np.full(len(t), np.nan)
    vi = np.flatnonzero(voiced)
    mf[vi] = median_filter(midi[vi], 5)  # over the voiced frames only (gaps do not smear)

    # 2. sung onsets: a line's words matched to syllable onsets (assign_onsets); the others searched
    #    locally around their aligned start; then the voicing ends
    cands = onset_candidates(t, voiced, mf)
    quiet_ref = float(np.percentile(loud[voiced], 95)) - SILENT_DB if voiced.any() else -1e9
    cjk = sum(1 for w in words if len(w.text) == 1 and ord(w.text) >= 0x2E80) >= 0.5 * len(words)
    groups = []
    for k, w in enumerate(words):
        if not groups or words[groups[-1][-1]].li != w.li:
            groups.append([])
        groups[-1].append(k)
    prev_on = -1e9
    for g in groups:
        ws = [words[k] for k in g]
        a0, a1 = ws[0].start - ONSET_MAX, ws[-1].start + ONSET_MAX
        cs = [c for c in cands if a0 <= c[0] <= a1 and c[0] > prev_on + 0.05]
        # only a line's first word: a line cannot start in a rest (the aligner sometimes puts it there),
        # while a silent word inside a line is a skipped / whispered syllable that keeps its place
        sil = [i == 0 and _silent_at(w.start, words[g[i] + 1].start if g[i] + 1 < len(words) else w.start + SILENT_S,
                                     t, voiced, loud, quiet_ref) for i, w in enumerate(ws)]
        asg = assign_onsets([w.start for w in ws], [w.uncertain for w in ws], cs, cjk, sil)
        for w, j in zip(ws, asg):
            w.onset, w.how = (cs[j][0], cs[j][1]) if j is not None else (None, "aligned")
        for i, w in enumerate(ws):
            if w.onset is not None:
                prev_on = w.onset
                continue
            k = g[i]
            nxt = next((x.onset for x in ws[i + 1:] if x.onset is not None),
                       words[k + 1].start if k + 1 < len(words) else w.end + 1.0)
            lo = max(w.start - ONSET_SEARCH, prev_on + 0.05)
            hi = min(w.start + ONSET_SEARCH, nxt - 0.03)
            w.onset, w.how = refine_onset(w.start, lo, hi, t, voiced, mf, loud) if hi > lo else \
                (max(min(w.start, nxt - 0.03), prev_on + 0.05), "aligned")
            prev_on = w.onset
    for k, w in enumerate(words):
        end = words[k + 1].onset if k + 1 < len(words) else w.onset + 6.0
        end = min(end, w.onset + 6.0)
        i0, i1 = int(np.searchsorted(t, w.onset)), int(np.searchsorted(t, end))
        vend, last = None, None
        for i in range(i0, i1):
            if voiced[i]:
                if last is not None and t[i] - last > 0.25:
                    break
                last = float(t[i])
                vend = last
        w.vend = (vend + hop / 2) if vend is not None else min(max(w.end, w.onset + 0.1), end)

    # line grids (on the word onsets)
    by_line: dict[int, list[Word]] = {}
    for w in words:
        by_line.setdefault(w.li, []).append(w)
    sec_grid = _section_grids(tl)
    grids = {li: line_grid([w.onset for w in ws], beats, tl, _grid_at(sec_grid, ws[0].onset))
             for li, ws in by_line.items()}

    # 3-4. notes per word
    raw = []  # dicts: li wi text start end midi pitch conf first word_index
    for k, w in enumerate(words):
        end = min(w.vend, words[k + 1].onset if k + 1 < len(words) else w.vend)
        i0, i1 = int(np.searchsorted(t, w.onset)), int(np.searchsorted(t, end))
        idx = np.arange(i0, i1)
        idx = idx[voiced[idx]] if len(idx) else idx
        if len(idx) >= 8:
            keep = (t[idx] >= w.onset + SCOOP_S) & (t[idx] <= end - RELEASE_S)
            if keep.sum() >= 4:
                idx = idx[keep]
        if not len(idx):
            raw.append({"w": k, "li": w.li, "wi": w.wi, "text": w.text, "start": w.onset, "end": max(end, w.onset + 0.05),
                        "midi": None, "pitch": None, "conf": 0.1, "first": True, "guess": True})
            continue
        x = fold_octaves(mf[idx])
        st = segment_states(x, scale)
        segs, sts = [], []
        for i, s in enumerate(st):
            if i == 0 or s != st[i - 1]:
                segs.append([i, i + 1])
                sts.append(int(s))
            else:
                segs[-1][1] = i + 1
        slot_s = max(MIN_NOTE_S, MIN_NOTE_SLOTS * 60.0 / beats.bpm_near(w.onset, end + 0.01) / per_beat(grids[w.li]))
        min_frames = max(2, int(math.ceil(slot_s / hop)))
        segs, sts = merge_segments(segs, sts, min_frames, MAX_NOTES_PER_WORD)
        conf_w = 0.5 if w.uncertain else 1.0
        for j, (a, b) in enumerate(segs):
            xs = x[a:b]
            med = float(np.median(xs))
            start = w.onset if j == 0 else float(t[idx[a]]) - hop / 2
            stop = end if j == len(segs) - 1 else float(t[idx[segs[j + 1][0]]]) - hop / 2
            tk = int(round(beats.tick(start)))
            strong = beats.beat_in_bar(tk) in ((0, ts // 2) if ts == 4 else (0,)) and abs(beats.tick(start) % TICKS) < 3
            pitch = choose_pitch(med, scale, _chord_at(bars, beats, tk) if strong else None)
            vconf = float(np.mean(np.minimum(1.0, f0.conf[idx[a:b]])))
            stab = math.exp(-max(0.0, float(np.std(xs)) - 0.3) / 0.5)
            cen = float(np.clip(1.0 - 2.0 * max(0.0, abs(med - pitch) - 0.25), 0.0, 1.0))
            raw.append({"w": k, "li": w.li, "wi": w.wi, "text": w.text, "start": start, "end": stop,
                        "midi": med, "pitch": pitch, "conf": vconf * stab * cen * conf_w, "first": j == 0,
                        "guess": False, "frames": (int(idx[a]), int(idx[b - 1]) + 1)})
    # words without voiced frames: the pitch of a neighbour, low confidence
    for i, r in enumerate(raw):
        if r["pitch"] is None:
            nb = next((raw[j] for j in list(range(i - 1, -1, -1)) + list(range(i + 1, len(raw)))
                       if raw[j]["pitch"] is not None), None)
            r["pitch"] = nb["pitch"] if nb else 60
    sung = [r for r in raw if not r["guess"]]
    if sung:
        p = np.array([r["pitch"] for r in sung], float)
        d = np.array([r["end"] - r["start"] for r in sung], float)
        o = np.argsort(p)
        cw = np.cumsum(d[o])
        median = float(p[o][int(np.searchsorted(cw, cw[-1] / 2))])
    else:
        median = 60.0

    # 5. octaves, per line
    for li in by_line:
        rs = [r for r in raw if r["li"] == li]
        for r, p in zip(rs, octave_fix([r["pitch"] for r in rs], median)):
            if p != r["pitch"]:
                r["octave_fixed"] = True
                r["midi"] = r["midi"] + (p - r["pitch"]) if r["midi"] is not None else None
                r["pitch"] = p

    # neighbours of one word that ended on the same semitone are one note
    merged = []
    for r in raw:
        p = merged[-1] if merged else None
        if p is not None and p["w"] == r["w"] and p["pitch"] == r["pitch"] and not r["guess"] and not p["guess"]:
            n1, n2 = p["frames"][1] - p["frames"][0], r["frames"][1] - r["frames"][0]
            p["midi"] = (p["midi"] * n1 + r["midi"] * n2) / max(1, n1 + n2)
            p["conf"] = (p["conf"] * n1 + r["conf"] * n2) / max(1, n1 + n2)
            p["end"], p["frames"] = r["end"], (p["frames"][0], r["frames"][1])
            continue
        merged.append(r)
    raw = merged

    # 8. cross-check with a second tracker
    if cross is not None and len(cross.t):
        cv, cm = cross.voiced(), cross.midi() - tune
        for r in raw:
            if r["guess"]:
                continue
            a, b = np.searchsorted(cross.t, r["start"] + SCOOP_S), np.searchsorted(cross.t, r["end"])
            sel = cm[a:b][cv[a:b]]
            if len(sel) >= 3:
                agree = abs(float(np.median(sel)) - r["pitch"]) <= 0.6
                r["agree"] = agree
                if not agree:
                    r["conf"] *= 0.6

    # 6. onsets on the grid, a line at a time
    order = sorted(range(len(raw)), key=lambda i: (raw[i]["start"], i))
    raw = [raw[i] for i in order]
    min_tick, ticks = 0, [None] * len(raw)
    line_ids = []
    for i, r in enumerate(raw):
        if not line_ids or line_ids[-1][0] != r["li"]:
            line_ids.append((r["li"], []))
        line_ids[-1][1].append(i)
    for li, ids in line_ids:
        g = grids[li]
        ok = [i for i in ids if beats.t[0] - 0.1 <= raw[i]["start"] < beats.t[-1]]
        q = quantize_line([raw[i]["start"] for i in ok], g, beats, min_tick)
        for i, k in zip(ok, q):
            ticks[i] = k
        if q:
            min_tick = q[-1] + 1
    # a word whose first note fell off the song (before the first beat / after the last) keeps no notes
    lost = {r["w"] for i, r in enumerate(raw) if ticks[i] is None and r["first"]}
    notes = [dict(r, tick=ticks[i]) for i, r in enumerate(raw) if ticks[i] is not None and r["w"] not in lost]
    # 7. lengths
    for i, n in enumerate(notes):
        step = TICKS // per_beat(grids[n["li"]])
        nxt = notes[i + 1]["tick"] if i + 1 < len(notes) else None
        same_word = nxt is not None and notes[i + 1]["w"] == n["w"]
        if same_word:
            off = nxt
        else:
            off = int(round(beats.tick(n["end"]) / step)) * step
            off = max(off, n["tick"] + step)
            if nxt is not None:
                off = min(off, nxt)
                if nxt - off < TICKS // 2:
                    off = nxt
            off = min(off, beats.max_tick)
        n["len"] = max(1, off - n["tick"])

    # output
    out_raw, out_notes = [], []
    for r in raw:
        out_raw.append({"li": r["li"], "wi": r["wi"], "text": r["text"] if r["first"] else "",
                        "start": round(r["start"], 3), "end": round(r["end"], 3),
                        "midi": None if r["midi"] is None else round(r["midi"], 2), "pitch": int(r["pitch"]),
                        "conf": round(float(r["conf"]), 2)}
                       | ({"guess": True} if r["guess"] else {})
                       | ({"octave_fixed": True} if r.get("octave_fixed") else {})
                       | ({"agree": r["agree"]} if "agree" in r else {}))
    for n in notes:
        bar, at = beats.pos(n["tick"])
        ebar, eat = beats.pos(n["tick"] + n["len"])
        c = float(np.clip(n["conf"], 0, 1))
        out_notes.append({"li": n["li"], "wi": n["wi"], "text": n["text"] if n["first"] else "",
                          "first": bool(n["first"]), "pitch": int(n["pitch"]),
                          "bar": bar, "at": at, "tick": n["tick"], "len": n["len"], "end_bar": ebar, "end_at": eat,
                          "t0": round(beats.time(n["tick"]), 4), "t1": round(beats.time(n["tick"] + n["len"]), 4),
                          "conf": round(c, 2), "low": c < LOW_CONF})
    hows = {}
    for w in words:
        hows[w.how] = hows.get(w.how, 0) + 1
    lines = [{"li": li, "grid": grids[li]} for li in sorted(grids)]
    pitches = [n["pitch"] for n in out_notes]
    return {"tuning_cents": round(100 * tune, 1),
            "range": {"median": round(median, 1), "low": min(pitches, default=None), "high": max(pitches, default=None)},
            "lines": lines, "raw": out_raw, "notes": out_notes,
            "stats": {"words": len(words), "words_with_notes": len({(n["li"], n["wi"]) for n in out_notes}),
                      "notes": len(out_notes), "low": sum(n["low"] for n in out_notes),
                      "guessed": sum(1 for r in out_raw if r.get("guess")),
                      "octave_fixed": sum(1 for r in out_raw if r.get("octave_fixed")), "onsets": hows}}


def _section_grids(tl):
    out = []
    for s in tl.get("sections") or []:
        g = (s.get("strum") or {}).get("grid")
        out.append((float(s.get("start", 0)), float(s.get("end", 0)), g))
    return out


def _grid_at(secs, t):
    for a, b, g in secs:
        if a - 1e-3 <= t < b:
            return g
    return None


# ======================================================================= melody.json + cache
def _code_hash() -> str:
    h = hashlib.sha1()
    for name in ("melody.py", "grid.py"):
        h.update((Path(__file__).parent / name).read_bytes())
    return h.hexdigest()[:10]


def input_key(tl: dict, f0k: str, params: Params) -> str:
    """Cache key of melody.json: the timeline parts the melody reads (bars and beats, chords, key,
    lyric words with times and `uncertain`, strum grids), the f0 cache key, the options and the
    code. Edits of anything else in the timeline keep the cached melody."""
    bars = [(b.get("beats"), b.get("end"), b.get("beat_offset", 0), b.get("chord_changes") or b.get("chord"))
            for b in tl.get("bars") or []]
    lyr = [(ln.get("uncertain"), [(w.get("text"), w.get("start"), w.get("end"), w.get("uncertain"))
                                  for w in ln.get("words") or []]) for ln in tl.get("lyrics") or []]
    grids = [(tl.get("strum_analysis") or {}).get("grid")] + [(s.get("strum") or {}).get("grid") for s in tl.get("sections") or []]
    blob = json.dumps([VERSION, _code_hash(), tl.get("time_signature"), tl.get("key"), bars, lyr, grids, f0k,
                       params.to_json()], ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()


def melody_for(tl: dict, vocals: Path, work: Path, out: Path | None = None, *, tracker: str = "auto",
               cross_check: bool = False, force: bool = False, log=print) -> dict:
    """melody.json data for a timeline and its vocals (f0 cached in `work`); written to `out` when
    given and reused from there while its input key matches."""
    if not Path(vocals).is_file():
        raise MelodyUnavailable("no_vocals", "找不到分離的人聲（請重新分析）")
    params = Params(tracker=tracker, cross_check=cross_check)
    used = pick_tracker(tracker)
    key = input_key(tl, f0_key(vocals, used), params)
    if out is not None and not force and Path(out).is_file():
        try:
            data = json.loads(Path(out).read_text(encoding="utf-8"))
            if data.get("input", {}).get("key") == key and data.get("version") == VERSION:
                log(f"  [cache] {Path(out).name}")
                return data
        except Exception:  # noqa: BLE001 - recomputed
            pass
    t0 = time.time()
    f0 = load_f0(vocals, work, used, force=force, log=log)
    cross = None
    if cross_check and used != "pyin" and tracker_version("pyin"):
        cross = load_f0(vocals, work, "pyin", force=force, log=log, name="f0_pyin.npz")
    body = transcribe(tl, f0, cross=cross, log=log)
    try:
        from . import __version__ as app_version
    except Exception:  # noqa: BLE001
        app_version = "?"
    data = {"version": VERSION, "generator": f"AutoStrum {app_version}",
            "tracker": {"name": f0.tracker, "version": f0.version, "fallback": used != "swiftf0",
                        "cross_check": cross.tracker if cross is not None else None},
            "input": {"key": key, "vocals": _file_sig(vocals)},
            "params": params.to_json(), "time_signature": int(tl.get("time_signature", 4) or 4),
            "key": tl.get("key") or "", "ticks_per_beat": TICKS, **body}
    data["stats"]["seconds"] = round(time.time() - t0, 2)
    if out is not None:  # atomic: two export jobs may ask for the same song
        tmp = Path(out).with_name(f"{Path(out).name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
        tmp.replace(out)
    s = data["stats"]
    log(f"  melody: {s['notes']} notes for {s['words_with_notes']}/{s['words']} words, {s['low']} low confidence, "
        f"tuning {data['tuning_cents']:+.0f} cents, {s['seconds']} s")
    return data


def song_files(song_dir: Path) -> dict:
    """Paths of one library song: timeline, vocals, work folder, melody.json."""
    d = Path(song_dir)
    slug = d.name
    return {"slug": slug, "timeline": d / f"{slug}.timeline.json", "work": d / f"{slug}_work",
            "vocals": d / f"{slug}_work" / "vocals.wav", "melody": d / f"{slug}.melody.json"}


def ensure_melody(song_dir: Path, *, tracker: str = "auto", cross_check: bool = False, force: bool = False,
                  log=print) -> dict:
    """The melody of a library song (library/<slug>/): <slug>.melody.json, made when missing or out of
    date. Raises MelodyUnavailable (no timeline / vocals / lyrics / tracker)."""
    f = song_files(song_dir)
    if not f["timeline"].is_file():
        raise MelodyUnavailable("no_timeline", "這首歌還沒分析")
    tl = json.loads(f["timeline"].read_text(encoding="utf-8"))
    return melody_for(tl, f["vocals"], f["work"], f["melody"], tracker=tracker, cross_check=cross_check,
                      force=force, log=log)


def main(argv=None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("song", type=Path, help="library/<slug> (with <slug>.timeline.json and <slug>_work/vocals.wav)")
    ap.add_argument("--tracker", default="auto", choices=["auto", "swiftf0", "fcpe", "pyin"])
    ap.add_argument("--cross-check", action="store_true", help="also run pYIN (slow: ~20 s per minute of audio)")
    ap.add_argument("--force", action="store_true", help="ignore the f0 and melody caches")
    ap.add_argument("--out-dir", type=Path, default=None, help="where the .musicxml / .mid go (default: the song folder)")
    ap.add_argument("--no-score", action="store_true", help="only melody.json")
    a = ap.parse_args(argv)
    log = lambda m: print(m, flush=True)  # noqa: E731
    try:
        data = ensure_melody(a.song, tracker=a.tracker, cross_check=a.cross_check, force=a.force, log=log)
    except MelodyUnavailable as e:
        print(f"error: {e} ({e.reason})", file=sys.stderr, flush=True)
        return 2
    f = song_files(a.song)
    log(f"wrote {f['melody']}")
    if not a.no_score:
        from . import score

        tl = json.loads(f["timeline"].read_text(encoding="utf-8"))
        out = (a.out_dir or a.song)
        out.mkdir(parents=True, exist_ok=True)
        xml = out / f"{f['slug']}.melody.musicxml"
        xml.write_text(score.lead_sheet(tl, data), encoding="utf-8", newline="\n")
        mid = out / f"{f['slug']}.melody.mid"
        mid.write_bytes(score.midi_file(tl, data))
        log(f"wrote {xml}\nwrote {mid}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
