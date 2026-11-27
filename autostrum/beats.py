"""Step A2: beats, downbeats, bars, time signature, per-bar tempo.

Backends (first that works wins, or force with --beat-backend):
  madmom    RNNDownBeatProcessor + DBNDownBeatTrackingProcessor(beats_per_bar=[3, 4])
  beat_this CPJKU "Beat This!" transformer (pure PyTorch, pip-installable, no compiler)
  librosa   beat_track + low-frequency-accent downbeat phase (last-resort fallback)

Bars are ALWAYS built from detected downbeat times; the average BPM is never used to
extrapolate bar lines.
"""
from __future__ import annotations

from collections import Counter

import numpy as np

from .audio import load_audio


# ------------------------------------------------------------------ backends
def _madmom(path, device, log):
    from madmom.features.downbeats import DBNDownBeatTrackingProcessor, RNNDownBeatProcessor

    act = RNNDownBeatProcessor()(str(path))
    res = DBNDownBeatTrackingProcessor(beats_per_bar=[3, 4], fps=100)(act)
    beats = res[:, 0].astype(float)
    downbeats = beats[res[:, 1].astype(int) == 1]
    return beats, downbeats


def _beat_this(path, device, log):
    from beat_this.inference import Audio2Beats

    audio, sr = load_audio(path, sr=22050, mono=True)
    a2b = Audio2Beats(checkpoint_path="final0", device=device, dbn=False)
    beats, downbeats = a2b(audio, sr)
    return np.asarray(beats, float), np.asarray(downbeats, float)


def _librosa(path, device, log):
    import librosa

    y, sr = load_audio(path, sr=22050, mono=True)
    hop = 512
    oenv = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
    _, bf = librosa.beat.beat_track(onset_envelope=oenv, sr=sr, hop_length=hop, units="frames")
    beats = librosa.frames_to_time(bf, sr=sr, hop_length=hop)
    S = np.abs(librosa.stft(y, n_fft=2048, hop_length=hop))
    low = S[: int(150 / (sr / 2048)) + 1]
    lowenv = librosa.onset.onset_strength(S=librosa.amplitude_to_db(low, ref=np.max), sr=sr)
    vals = lowenv[np.minimum(bf, len(lowenv) - 1)]
    best = (4, 0, -1e9)
    for meter, bias in ((4, 1.0), (3, 0.85)):
        for ph in range(meter):
            on = vals[ph::meter]
            off = np.delete(vals, np.arange(ph, len(vals), meter))
            score = (on.mean() - off.mean()) * bias if len(on) and len(off) else -1e9
            if score > best[2]:
                best = (meter, ph, score)
    meter, ph, _ = best
    return beats, beats[ph::meter]


BACKENDS = {"madmom": _madmom, "beat_this": _beat_this, "librosa": _librosa}


def track_beats(path, backend: str = "auto", device: str = "cpu", log=print):
    order = ["madmom", "beat_this", "librosa"] if backend == "auto" else [backend]
    last_err = None
    for name in order:
        try:
            beats, downbeats = BACKENDS[name](path, device, log)
            if len(beats) < 4 or len(downbeats) < 1:
                raise RuntimeError("too few beats detected")
            log(f"  beat backend: {name} ({len(beats)} beats, {len(downbeats)} downbeats)")
            return beats, downbeats, name
        except Exception as e:  # noqa: BLE001
            last_err = e
            log(f"  beat backend {name} unavailable: {type(e).__name__}: {str(e)[:200]}")
    raise RuntimeError(f"no beat backend worked: {last_err}")


# ------------------------------------------------------------------ bars
def build_bars(beats, downbeats, duration: float):
    """Group beats into bars using detected downbeats. Returns (bars, time_signature)."""
    beats = np.sort(np.asarray(beats, float))
    downbeats = np.sort(np.asarray(downbeats, float))
    # every downbeat must be a beat: snap to nearest beat, insert if far away
    beat_list = list(beats)
    db_idx = set()
    for d in downbeats:
        j = int(np.argmin(np.abs(np.asarray(beat_list) - d)))
        if abs(beat_list[j] - d) <= 0.07:
            db_idx.add(beat_list[j])
        else:
            beat_list.append(float(d))
            db_idx.add(float(d))
    beats = np.array(sorted(beat_list))
    is_db = np.array([b in db_idx for b in beats])
    starts = np.flatnonzero(is_db)

    groups = []  # list of beat-index arrays
    for k, s in enumerate(starts):
        e = starts[k + 1] if k + 1 < len(starts) else len(beats)
        groups.append(list(range(s, e)))
    lengths = [len(g) for g in groups[:-1]] or [len(groups[0])]
    ts = Counter(lengths).most_common(1)[0][0]
    if ts < 2 or ts > 7:
        ts = 4

    # light repair of obvious tracker glitches
    fixed = []
    for g in groups:
        if len(g) == 2 * ts:  # a missed downbeat
            fixed += [g[:ts], g[ts:]]
        elif len(g) == 1 and fixed and len(fixed[-1]) < ts:  # spurious downbeat
            fixed[-1] = fixed[-1] + g
        else:
            fixed.append(g)
    groups = fixed

    ibi_all = np.diff(beats)
    med_ibi = float(np.median(ibi_all)) if len(ibi_all) else 0.5

    bars = []
    pickup = list(range(0, starts[0])) if len(starts) and starts[0] > 0 else []
    seq = ([("pickup", pickup)] if pickup else []) + [("bar", g) for g in groups]
    for n, (kind, g) in enumerate(seq):
        bt = [float(beats[i]) for i in g]
        if n + 1 < len(seq):
            end = float(beats[seq[n + 1][1][0]])
        else:
            end = min(duration, bt[-1] + med_ibi) if duration else bt[-1] + med_ibi
            end = max(end, bt[-1] + 0.05)
        ibis = np.diff(bt + [end])
        bpm = 60.0 / float(np.mean(ibis)) if len(ibis) else 60.0 / med_ibi
        bar = {
            "index": len(bars),
            "start": round(bt[0], 3),
            "end": round(end, 3),
            "beats": [round(b, 3) for b in bt],
            "bpm": round(bpm, 1),
        }
        if kind == "pickup":
            bar["pickup"] = True
            bar["beat_offset"] = max(0, ts - len(bt))  # first beat's position inside a full bar
        bars.append(bar)
    return bars, int(ts)
