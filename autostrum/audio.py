"""Audio I/O without ffmpeg: soundfile (libsndfile >= 1.1 reads mp3) with librosa fallback."""
from __future__ import annotations

import numpy as np


def load_audio(path, sr: int | None = None, mono: bool = True):
    """Return (samples, sr). samples: (n,) if mono else (channels, n), float32."""
    try:
        import soundfile as sf

        data, file_sr = sf.read(str(path), dtype="float32", always_2d=True)
        data = data.T  # (ch, n)
    except Exception:
        import librosa

        data, file_sr = librosa.load(str(path), sr=None, mono=False)
        data = np.atleast_2d(data).astype(np.float32)
    if mono:
        data = data.mean(axis=0)
    if sr is not None and sr != file_sr:
        import librosa

        data = librosa.resample(data, orig_sr=file_sr, target_sr=sr, res_type="soxr_hq")
        file_sr = sr
    return np.ascontiguousarray(data, dtype=np.float32), file_sr


def save_wav(path, samples, sr):
    import soundfile as sf

    arr = np.asarray(samples)
    if arr.ndim == 2 and arr.shape[0] < arr.shape[1]:
        arr = arr.T  # soundfile wants (n, ch)
    sf.write(str(path), arr, sr, subtype="PCM_16")


def pick_device(requested: str = "auto") -> str:
    if requested != "auto":
        return requested
    try:
        import torch

        return "cuda" if torch.cuda.is_available() else "cpu"
    except Exception:
        return "cpu"
