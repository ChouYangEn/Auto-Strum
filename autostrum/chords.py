"""Step A3: chord recognition on no_vocals.wav and snapping to the bar grid.

Backend priority (spec): Chordino (vamp) -> madmom CNN+CRF -> autochord -> builtin.
"builtin" is a pure numpy/librosa CQT-chroma + template + Viterbi recogniser so the
pipeline always works even where vamp / madmom cannot be installed (e.g. Windows without
a C compiler).
"""
from __future__ import annotations

from collections import defaultdict

import numpy as np

from .audio import load_audio
from .chordutil import QUALITIES, chord_name, normalize_label


def _segments_from_changes(changes, duration):
    """[(t, label), ...] change points -> [(start, end, label)]."""
    segs = []
    for i, (t, lab) in enumerate(changes):
        end = changes[i + 1][0] if i + 1 < len(changes) else duration
        if end > t:
            segs.append((float(t), float(end), lab))
    return segs


# ------------------------------------------------------------------ backends
def _chordino(path, duration, log):
    import vamp

    y, sr = load_audio(path, sr=44100)
    out = vamp.collect(y, sr, "nnls-chroma:chordino", output="simplechord")
    changes = []
    for f in out["list"]:
        ts = f["timestamp"]
        t = ts.to_float() if hasattr(ts, "to_float") else float(ts)
        changes.append((t, f.get("label", "N")))
    return _segments_from_changes(changes, duration)


def _madmom(path, duration, log):
    from madmom.features.chords import CNNChordFeatureProcessor, CRFChordRecognitionProcessor

    feats = CNNChordFeatureProcessor()(str(path))
    res = CRFChordRecognitionProcessor()(feats)
    return [(float(s), float(e), str(l)) for s, e, l in res]


def _autochord(path, duration, log):
    import autochord

    return [(float(s), float(e), str(l)) for s, e, l in autochord.recognize(str(path))]


HARM_DECAY = 0.7  # partial amplitude decay of the note templates (Chordino uses 0.7)
# log-prior per quality (added to the template cosine); slash chords get SLASH_PRIOR extra
QPRIOR = {"": 0.0, "m": 0.0, "7": 0.0, "maj7": -0.005, "m7": 0.0, "sus4": -0.10, "sus2": -0.11}  # tuned: see CHANGELOG
SLASH_PRIOR = -0.05
BASS_W = 0.15       # weight of the bass-register evidence for the chord's bass note
SWITCH_PEN = 0.5    # Viterbi penalty for changing chord


def _note_activations(y, sr, hop, log=print):
    """Chordino-style approximate transcription: log-frequency spectrum (CQT, 3 bins per
    semitone), spectral whitening, then a fixed-dictionary NMF with harmonic note templates.
    Removes the upper partials of low notes that otherwise fake chord tones (e.g. the 5th
    harmonic of a bass B looking like a D#, turning Bm into B)."""
    import librosa

    bpo, n_oct = 36, 7
    tuning = float(librosa.estimate_tuning(y=y, sr=sr, bins_per_octave=bpo))
    C = np.abs(librosa.cqt(y, sr=sr, hop_length=hop, fmin=librosa.note_to_hz("C1"),
                           n_bins=bpo * n_oct, bins_per_octave=bpo, tuning=tuning))
    nb = C.shape[0]
    V = np.sqrt(C)
    # whitening: remove the running mean over ~1 octave of frequency
    from scipy.ndimage import uniform_filter1d

    V = np.maximum(0.0, V - uniform_filter1d(V, size=bpo, axis=0, mode="nearest"))
    notes = np.arange(24, 96)  # C1 .. B6
    bins = np.arange(nb)[:, None]
    W = np.zeros((nb, len(notes)))
    for j, n in enumerate(notes):
        for h in range(1, 11):
            pos = 3 * (n - 24) + bpo * np.log2(h)
            if pos > nb:
                break
            W[:, j] += (HARM_DECAY ** (h - 1)) * np.exp(-0.5 * ((bins[:, 0] - pos) / 0.8) ** 2)
    W /= np.linalg.norm(W, axis=0, keepdims=True) + 1e-12
    H = np.full((len(notes), V.shape[1]), 0.1)
    WtV = W.T @ V
    WtW = W.T @ W
    for _ in range(80):
        H *= WtV / (WtW @ H + 1e-9)
    return notes, H


def _builtin(path, duration, log):
    import librosa
    from scipy.ndimage import median_filter

    sr, hop = 22050, 2048
    y, _ = load_audio(path, sr=sr)
    y_h = librosa.effects.harmonic(y, margin=3.0)
    notes, H = _note_activations(y_h, sr, hop, log)
    pc = notes % 12
    tw = np.where((notes >= 48) & (notes <= 84), 1.0, 0.0)  # treble C3..C6
    bw = np.clip(1.0 - np.abs(notes - 40) / 14.0, 0, 1)      # bass, centred on E2
    treble = np.stack([(H * tw[:, None])[pc == k].sum(0) for k in range(12)])
    bass = np.stack([(H * bw[:, None])[pc == k].sum(0) for k in range(12)])
    treble = median_filter(treble, size=(1, 5))
    bass = median_filter(bass, size=(1, 5))
    energy = treble.sum(0) + bass.sum(0)
    t_frames = librosa.frames_to_time(np.arange(H.shape[1]), sr=sr, hop_length=hop)

    # states: every root x quality, in root position and with each other chord tone in the bass
    labels, temps, prior, bass_pc = [], [], [], []
    qprior = QPRIOR
    for q, ivs in QUALITIES.items():
        for r in range(12):
            v = np.zeros(12)
            for i, iv in enumerate(ivs):
                v[(r + iv) % 12] = 1.0
            v -= v.mean()
            v /= np.linalg.norm(v)
            for bi, biv in enumerate(ivs):
                b = (r + biv) % 12
                temps.append(v)
                labels.append(chord_name(r, q, None if bi == 0 else b))
                prior.append(qprior[q] + (0.0 if bi == 0 else SLASH_PRIOR))
                bass_pc.append(b)
    T = np.array(temps)
    X = treble - treble.mean(0, keepdims=True)
    X = X / (np.linalg.norm(X, axis=0, keepdims=True) + 1e-9)
    bn = bass / (bass.max(0, keepdims=True) + 1e-9)
    em = T @ X + np.array(prior)[:, None] + BASS_W * bn[np.array(bass_pc)]
    ref = np.median(energy[energy > 0]) if np.any(energy > 0) else 1.0
    silent = energy < 0.05 * ref
    em = np.vstack([em, np.where(silent, 2.0, -0.3)[None]])
    labels.append("N")

    # Viterbi with a flat switching penalty
    S, F = em.shape
    pen = SWITCH_PEN
    delta = em[:, 0].copy()
    back = np.zeros((F, S), dtype=np.int32)
    ar = np.arange(S)
    for f in range(1, F):
        best = int(np.argmax(delta))
        switch = delta[best] - pen
        use_switch = switch > delta
        back[f] = np.where(use_switch, best, ar)
        delta = np.where(use_switch, switch, delta) + em[:, f]
    path = np.zeros(F, dtype=np.int32)
    path[-1] = int(np.argmax(delta))
    for f in range(F - 1, 0, -1):
        path[f - 1] = back[f, path[f]]

    segs, start = [], 0
    for f in range(1, F + 1):
        if f == F or path[f] != path[start]:
            t0 = float(t_frames[start])
            t1 = float(t_frames[f]) if f < F else duration
            segs.append((t0, t1, labels[path[start]]))
            start = f
    return segs


BACKENDS = {"chordino": _chordino, "madmom": _madmom, "autochord": _autochord, "builtin": _builtin}


def detect_chords(path, duration, backend="auto", log=print):
    order = ["chordino", "madmom", "autochord", "builtin"] if backend == "auto" else [backend]
    last = None
    for name in order:
        try:
            segs = BACKENDS[name](path, duration, log)
            if not segs:
                raise RuntimeError("no chords returned")
            segs = [(s, e, normalize_label(l)) for s, e, l in segs]
            log(f"  chord backend: {name} ({len(segs)} segments)")
            return segs, name
        except Exception as e:  # noqa: BLE001
            last = e
            log(f"  chord backend {name} unavailable: {type(e).__name__}: {str(e)[:200]}")
    raise RuntimeError(f"no chord backend worked: {last}")


# ------------------------------------------------------------------ snapping
def _majority(segs, a, b):
    acc = defaultdict(float)
    for s, e, lab in segs:
        ov = min(e, b) - max(s, a)
        if ov > 0:
            acc[lab] += ov
    if not acc:
        return "N"
    return max(acc.items(), key=lambda kv: kv[1])[0]


def snap_to_bars(segs, bars):
    """Per half bar take the chord with the longest coverage; merge if the bar is uniform."""
    for bar in bars:
        b = bar["beats"]
        n = len(b)
        if n >= 4 and n % 2 == 0:
            parts = [(0, b[0], b[n // 2]), (n // 2, b[n // 2], bar["end"])]
        else:
            parts = [(0, b[0], bar["end"])]
        labs = [(at, _majority(segs, s, e)) for at, s, e in parts]
        changes = [{"at_beat": labs[0][0], "chord": labs[0][1]}]
        for at, lab in labs[1:]:
            if lab != changes[-1]["chord"]:
                changes.append({"at_beat": at, "chord": lab})
        bar["chord"] = changes[0]["chord"]
        bar["chord_changes"] = changes
    return bars
