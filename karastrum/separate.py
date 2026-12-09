"""Step A1: vocal separation with demucs htdemucs -> vocals.wav / no_vocals.wav.

Step A5 (strum analysis) adds separate_stems(): a second pass with the 6-source model
htdemucs_6s for the guitar stem (plus piano / bass / other for chord work), cached in the work
folder, and how much guitar the song has (guitar_presence). Vocals stay with htdemucs (A1).

Reproducible: demucs' test-time shift (`shifts`) moves the song by a random offset of up to
0.5 s drawn from Python's global `random`, so two separations of the same song differed (and
with them beats, chords and strokes downstream). Both separations draw it from a fixed seed
(SEED) and leave the caller's random state as it was (_seeded).
"""
from __future__ import annotations

import contextlib
import json
import random
from pathlib import Path

import numpy as np

from .audio import load_audio, save_wav

SEED = 0  # demucs' random shift offsets: the same stems every time a song is separated


@contextlib.contextmanager
def _seeded(seed: int = SEED):
    """Python's global random seeded for the block (demucs.apply draws its shift offsets from
    it), then restored, so callers' random sequences are not affected."""
    state = random.getstate()
    random.seed(seed)
    try:
        yield
    finally:
        random.setstate(state)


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
    with torch.no_grad(), _seeded():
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


# ------------------------------------------------------------------ A5: htdemucs_6s stems
STEMS_6S = ("guitar", "piano", "bass", "other")  # saved by default; vocals come from A1, drums unused
STEMS_JSON = "stems6.json"
# guitar presence (see guitar_presence): measured on the guitar stem against the sum of all stems
FRAME_S = 0.25        # analysis frame
LOUD_DB = -30.0       # a frame counts when the mix is within this of the song's loud level (95th pct)
ACTIVE_DB = -20.0     # ... and the guitar is "playing" in it when within this of the mix
FULL_SHARE = 0.05     # guitar energy share that counts as fully present (real songs: 6-13 %)
PRESENT_MIN = 0.25    # guitar_presence below this: no usable guitar, strum analysis falls back


def guitar_presence(sources: dict, sr: int) -> dict:
    """How much usable guitar a song has, from its 6-source separation.

    sources: {name: (channels, n) or (n,) array} for ALL stems of the model.
    Returns {"share", "activity", "presence", "present", "shares"}:
      shares    energy share of every stem (sums to 1)
      share     the guitar's energy share
      activity  share of the song's non-silent frames in which the guitar stem is within
                ACTIVE_DB of the mix
      presence  0..1 = activity x min(1, share / FULL_SHARE)
      present   presence >= PRESENT_MIN
    """
    mono = {k: (np.asarray(v, np.float32).mean(0) if np.ndim(v) == 2 else np.asarray(v, np.float32))
            for k, v in sources.items()}  # float32: six stems of a 7-minute song are ~0.5 GB already
    energy = {k: float(np.sum(v * v, dtype=np.float64)) for k, v in mono.items()}
    total = sum(energy.values()) or 1e-12
    shares = {k: round(e / total, 4) for k, e in energy.items()}
    g = mono.get("guitar")
    if g is None:
        return {"share": 0.0, "activity": 0.0, "presence": 0.0, "present": False, "shares": shares}
    mix = sum(mono.values())
    hop = max(1, int(FRAME_S * sr))
    nf = len(mix) // hop
    if nf == 0:
        return {"share": shares["guitar"], "activity": 0.0, "presence": 0.0, "present": False, "shares": shares}

    def rms(x):
        return np.sqrt(np.mean(x[: nf * hop].reshape(nf, hop) ** 2, axis=1) + 1e-20)

    mr, gr = rms(mix), rms(g)
    loud = mr > np.percentile(mr, 95) * 10 ** (LOUD_DB / 20)
    act = float(np.mean(gr[loud] > mr[loud] * 10 ** (ACTIVE_DB / 20))) if loud.any() else 0.0
    share = float(energy["guitar"] / total)
    presence = act * min(1.0, share / FULL_SHARE)
    return {"share": round(share, 4), "activity": round(act, 3), "presence": round(presence, 3),
            "present": bool(presence >= PRESENT_MIN), "shares": shares}


def separate_stems(audio_path: Path, out_dir: Path, device: str = "cpu", model_name: str = "htdemucs_6s",
                   stems=STEMS_6S, shifts: int = 1, force: bool = False, log=print):
    """Separate with the 6-source model and save the requested stems as mono 16-bit wav
    (`<out_dir>/guitar.wav`, `piano.wav` ...; mono is all the analysis needs, half the disk).

    Cached like separate(): reused while every stem file is newer than the song and
    `<out_dir>/stems6.json` was written for the same model / shifts / stems.
    Returns ({stem: path}, info), info = {"model", "shifts", "stems", "sr", "guitar": guitar_presence()}.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stems = tuple(stems)
    paths = {s: out_dir / f"{s}.wav" for s in stems}
    meta_p = out_dir / STEMS_JSON
    key = f"{model_name}|{shifts}|{','.join(sorted(stems))}"
    src_mtime = Path(audio_path).stat().st_mtime
    if not force and meta_p.exists() and all(p.exists() and p.stat().st_mtime > src_mtime for p in paths.values()):
        try:
            info = json.loads(meta_p.read_text(encoding="utf-8"))
            if info.get("_key") == key:
                log(f"  [cache] {', '.join(p.name for p in paths.values())}")
                info.pop("_key", None)
                return paths, info
        except (OSError, ValueError):
            pass

    import torch
    from demucs.apply import apply_model
    from demucs.pretrained import get_model

    model = get_model(model_name)
    model.eval()
    names = list(model.sources)
    missing = [s for s in stems if s not in names]
    if missing:
        raise ValueError(f"{model_name} has no stem {missing} (it has {names})")
    sr = model.samplerate
    wav, _ = load_audio(audio_path, sr=sr, mono=False)
    if wav.shape[0] == 1:
        wav = np.repeat(wav, 2, axis=0)
    elif wav.shape[0] > 2:
        wav = wav[:2]
    x = torch.from_numpy(wav)
    ref = x.mean(0)
    mean, std = ref.mean(), ref.std() + 1e-8
    x = (x - mean) / std
    with torch.no_grad(), _seeded():
        sources = apply_model(model, x[None], device=device, shifts=shifts, split=True,
                              overlap=0.25, progress=False)[0]
    sources = (sources * std + mean).cpu().numpy()
    del model, x
    if device != "cpu":
        torch.cuda.empty_cache()
    src = {n: sources[i] for i, n in enumerate(names)}
    info = {"model": model_name, "shifts": shifts, "stems": list(stems), "sr": sr,
            "guitar": guitar_presence(src, sr)}
    for s, p in paths.items():
        save_wav(p, src[s].mean(0), sr)
    meta_p.write_text(json.dumps(dict(info, _key=key), ensure_ascii=False), encoding="utf-8")
    return paths, info
