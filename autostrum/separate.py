"""Step A1: vocal separation with demucs htdemucs -> vocals.wav / no_vocals.wav."""
from __future__ import annotations

from pathlib import Path

import numpy as np

from .audio import load_audio, save_wav


def separate(audio_path: Path, out_dir: Path, device: str = "cpu", model_name: str = "htdemucs",
             shifts: int = 1, force: bool = False, log=print):
    out_dir.mkdir(parents=True, exist_ok=True)
    vocals_p, rest_p = out_dir / "vocals.wav", out_dir / "no_vocals.wav"
    src_mtime = Path(audio_path).stat().st_mtime
    if (not force and vocals_p.exists() and rest_p.exists()
            and vocals_p.stat().st_mtime > src_mtime):
        log(f"  [cache] {vocals_p.name}, {rest_p.name}")
        return vocals_p, rest_p

    import torch
    from demucs.apply import apply_model
    from demucs.pretrained import get_model

    model = get_model(model_name)
    model.eval()
    wav, sr = load_audio(audio_path, sr=model.samplerate, mono=False)
    if wav.shape[0] == 1:
        wav = np.repeat(wav, 2, axis=0)
    elif wav.shape[0] > 2:
        wav = wav[:2]
    x = torch.from_numpy(wav)
    ref = x.mean(0)
    mean, std = ref.mean(), ref.std() + 1e-8
    x = (x - mean) / std
    with torch.no_grad():
        sources = apply_model(model, x[None], device=device, shifts=shifts, split=True,
                              overlap=0.25, progress=True)[0]
    sources = sources * std + mean
    names = list(model.sources)
    vi = names.index("vocals")
    vocals = sources[vi].cpu().numpy()
    rest = sum(sources[i] for i in range(len(names)) if i != vi).cpu().numpy()
    save_wav(vocals_p, vocals, sr)
    save_wav(rest_p, rest, sr)
    return vocals_p, rest_p
