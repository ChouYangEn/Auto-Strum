#!/usr/bin/env python
"""Self-check of the Python environment the analysis runs in (the installed version's first-run setup runs it
at the end of every install; setup.html shows the result). Also handy in a development checkout.

    python tools/selfcheck.py [--scope base|analysis] [--models] [--asr medium|large-v3] [--device auto|cpu|cuda]
                              [--machine]

  files     the third-party files the pages / exporters load (vendor/<name>/) match the sha256 list of their
            VERSION.txt (Signalsmith Stretch; OpenSheetMusicDisplay for the score export)
  imports   every package the program imports, one by one (the failing ones with their traceback); the optional
            ones (torchfcpe: the FCPE melody tracker) are tried only when installed, else listed as skipped
  native    ffmpeg (imageio-ffmpeg) runs; libsndfile writes / reads (mp3 too); PyTorch computes (+ on the GPU
            when there is one); torch / torchaudio / torchvision are the same build (+cpu / +cu126);
            onnxruntime runs faster-whisper's bundled VAD; ctranslate2 loads; SwiftF0 (melody) finds the pitch
            of a 1 s sine wave
  models    (--models) each model of tools/fetch_models.py the analysis loads, from the local cache only
            (HF_HUB_OFFLINE=1: nothing is downloaded), run on a few seconds of synthetic audio with the same
            loader the analysis uses: Demucs htdemucs, beat_this, Whisper (faster-whisper), the Chinese
            alignment model; Demucs htdemucs_6s (strum analysis) and the English alignment model only when
            downloaded (both optional)

--machine prints one "@check {json}" line per check ({"id","group","label","ok","detail","error","trace",
"seconds"}) and "@summary {json}" at the end, for karastrum/setup_api.py; otherwise "PASS / FAIL label".
Exit code 0 when every check passed.
"""
from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import traceback
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# (module, label, scope): what server.py / analyze.py / the exporters import
IMPORTS = [
    ("yt_dlp", "yt-dlp（YouTube 下載）", "base"),
    ("imageio_ffmpeg", "imageio-ffmpeg（ffmpeg）", "base"),
    ("pptx", "python-pptx（PowerPoint 匯出）", "base"),
    ("PIL", "Pillow（曲庫縮圖）", "base"),
    ("numpy", "NumPy", "analysis"),
    ("scipy", "SciPy", "analysis"),
    ("torch", "PyTorch", "analysis"),
    ("torchaudio", "torchaudio", "analysis"),
    ("torchvision", "torchvision", "analysis"),
    ("soundfile", "soundfile（libsndfile）", "analysis"),
    ("librosa", "librosa", "analysis"),
    ("demucs", "Demucs（人聲分離）", "analysis"),
    ("beat_this", "beat_this（節拍）", "analysis"),
    ("ctranslate2", "CTranslate2", "analysis"),
    ("onnxruntime", "ONNX Runtime", "analysis"),
    ("faster_whisper", "faster-whisper（語音辨識）", "analysis"),
    ("transformers", "transformers", "analysis"),
    ("whisperx", "WhisperX（歌詞對齊）", "analysis"),
    ("whisperx.alignment", "WhisperX 對齊模組", "analysis"),
    ("opencc", "OpenCC（繁簡轉換）", "analysis"),
    ("pypinyin", "pypinyin", "analysis"),
    ("swift_f0", "SwiftF0（主旋律音高）", "analysis"),
    ("karastrum.align", "AutoStrum 歌詞對齊", "analysis"),
    ("karastrum.separate", "AutoStrum 人聲分離", "analysis"),
    ("karastrum.beats", "AutoStrum 節拍", "analysis"),
    ("karastrum.chords", "AutoStrum 和弦", "analysis"),
    ("karastrum.strum", "AutoStrum 刷法", "analysis"),
    ("karastrum.lyrics_prep", "AutoStrum 歌詞整理", "analysis"),
    ("karastrum.melody", "AutoStrum 主旋律", "analysis"),
    ("karastrum.score", "AutoStrum 樂譜（MusicXML／MIDI）", "analysis"),
    ("karastrum.exporters.score", "AutoStrum 五線譜匯出", "analysis"),
]
# optional packages (not in requirements.txt): imported when installed, otherwise reported as skipped
OPTIONAL_IMPORTS = [
    ("torchfcpe", "torchfcpe（FCPE 音高追蹤，選用）", "analysis"),
]
# vendor/<name>/ folders the program needs (pages, exporters); VERSION.txt lists "<sha256>  <file>" lines
VENDOR = ("signalsmith-stretch", "opensheetmusicdisplay")
SR = 44100


def not_fetched():
    raise FileNotFoundError("還沒下載（請在設定頁安裝模型）")


class Checks:
    def __init__(self, machine: bool):
        self.machine = machine
        self.items: list[dict] = []

    def skip(self, cid: str, group: str, label: str, why: str):
        """An optional part that is not there: listed, passes (not a failure)."""
        item = {"id": cid, "group": group, "label": label, "ok": True, "skip": True, "detail": why, "error": "",
                "trace": "", "seconds": 0.0}
        self.items.append(item)
        if self.machine:
            print("@check " + json.dumps(item, ensure_ascii=False), flush=True)
        else:
            print(f"SKIP {label}  [{why}]", flush=True)

    def run(self, cid: str, group: str, label: str, fn) -> bool:
        t0 = time.time()
        item = {"id": cid, "group": group, "label": label, "ok": False, "detail": "", "error": "", "trace": ""}
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                detail = fn()
            item.update(ok=True, detail=str(detail or "")[:300])
        except BaseException as e:  # noqa: BLE001 - every failure is a result (SystemExit / KeyboardInterrupt too)
            if isinstance(e, KeyboardInterrupt):
                raise
            item["error"] = f"{type(e).__name__}: {str(e).strip()}"[:600]
            item["trace"] = "".join(traceback.format_exception(type(e), e, e.__traceback__))[-4000:]
        item["seconds"] = round(time.time() - t0, 2)
        self.items.append(item)
        if self.machine:
            print("@check " + json.dumps(item, ensure_ascii=False), flush=True)
        else:
            print(("PASS " if item["ok"] else "FAIL ") + label + (f"  [{item['detail']}]" if item["detail"] else "")
                  + (f"\n     {item['error']}" if item["error"] else ""), flush=True)
        return item["ok"]


def synth(seconds: float, sr: int = SR, seed: int = 0):
    """A few seconds of 'music': a chord with clicks on the beat (120 BPM) + a little noise, stereo float32."""
    import numpy as np

    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * sr)) / sr
    x = sum(0.15 * np.sin(2 * np.pi * f * t) for f in (196.0, 246.9, 293.7))
    clicks = np.zeros_like(t)
    for b in np.arange(0, seconds, 0.5):
        i = int(b * sr)
        clicks[i:i + 400] = np.hanning(800)[400:] * 0.8
    x = x + clicks + 0.01 * rng.standard_normal(len(t))
    return np.stack([x, x]).astype(np.float32)


def vendor_files(name: str) -> str:
    """vendor/<name>/: every file VERSION.txt lists is there with that sha256 (what tests/export_test.py and
    tests/security_e2e.py check in the repository; here: the installed copy)."""
    import hashlib
    import re

    d = ROOT / "vendor" / name
    ver = d / "VERSION.txt"
    if not ver.is_file():
        raise FileNotFoundError(f"vendor/{name}/VERSION.txt 不存在")
    want = re.findall(r"^([0-9a-f]{64})\s+(\S+)\s*$", ver.read_text(encoding="utf-8", errors="replace"), re.M)
    if not want:
        raise RuntimeError(f"vendor/{name}/VERSION.txt 沒有 sha256 清單")
    bad = []
    for sha, fn in want:
        f = d / fn
        if not f.is_file():
            bad.append(f"{fn}（不存在）")
        elif hashlib.sha256(f.read_bytes()).hexdigest() != sha:
            bad.append(f"{fn}（sha256 不符）")
    if bad:
        raise RuntimeError("、".join(bad))
    return f"{len(want)} 個檔案 sha256 相符"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--scope", choices=("base", "analysis"), default="analysis")
    ap.add_argument("--models", action="store_true", help="also load + run every model the analysis uses")
    ap.add_argument("--asr", default="auto", help="Whisper size to check (auto: the installed version's setting)")
    ap.add_argument("--device", default="auto", choices=("auto", "cpu", "cuda"))
    ap.add_argument("--machine", action="store_true")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    os.environ["HF_HUB_OFFLINE"] = "1"  # a model the setup did not fetch must fail here, not download later
    os.environ.setdefault("DISABLE_SAFETENSORS_CONVERSION", "true")
    C = Checks(a.machine)
    tmp = Path(tempfile.mkdtemp(prefix="karastrum_selfcheck_"))
    info = {"python": sys.version.split()[0], "executable": sys.executable}

    # ---- the Microsoft Visual C++ runtime every analysis package needs (not part of Windows)
    def vcrt():
        import ctypes

        for dll in ("msvcp140.dll", "msvcp140_1.dll"):
            try:
                ctypes.WinDLL(dll)
            except OSError as e:
                raise OSError(f"{dll} 載入失敗（{e}）：請安裝 Microsoft Visual C++ 執行階段 "
                              "https://aka.ms/vs/17/release/vc_redist.x64.exe") from None
        from karastrum.setup_api import vc_runtime

        v = vc_runtime()
        return f"{v['version'] or '?'}" + ("（版本較舊，建議更新）" if v["old"] else "")

    if os.name == "nt" and a.scope == "analysis":
        C.run("native:vcrt", "native", "Microsoft Visual C++ 執行階段", vcrt)

    # ---- third-party files of the pages / exporters (installed as they are, sha256 in their VERSION.txt)
    for name in VENDOR:
        C.run(f"files:vendor:{name}", "files", f"vendor/{name} 檔案完整", lambda name=name: vendor_files(name))

    # ---- imports, one by one
    mods = [m for m in IMPORTS if a.scope == "analysis" or m[2] == "base"]
    for mod, label, _ in mods:
        C.run(f"import:{mod}", "import", f"import {mod}（{label}）",
              lambda mod=mod: getattr(importlib.import_module(mod), "__version__", ""))
    for mod, label, scope in OPTIONAL_IMPORTS:
        if a.scope != "analysis" and scope != "base":
            continue
        if importlib.util.find_spec(mod) is None:
            C.skip(f"import:{mod}", "import", f"import {mod}（{label}）", "沒有安裝（選用，略過）")
        else:
            C.run(f"import:{mod}", "import", f"import {mod}（{label}）",
                  lambda mod=mod: getattr(importlib.import_module(mod), "__version__", ""))
    have = lambda m: m in sys.modules  # noqa: E731

    # ---- native parts
    def ffmpeg():
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        r = subprocess.run([exe, "-hide_banner", "-version"], capture_output=True, timeout=60,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if r.returncode != 0:
            raise RuntimeError(f"ffmpeg -version exit {r.returncode}: {r.stderr.decode('utf-8', 'replace')[-300:]}")
        return r.stdout.decode("utf-8", "replace").splitlines()[0][:80]

    if have("imageio_ffmpeg"):
        C.run("native:ffmpeg", "native", "ffmpeg 執行檔可以執行", ffmpeg)

    if a.scope == "analysis":
        def audio_io():
            import numpy as np
            import soundfile as sf

            from karastrum.audio import load_audio

            wav = tmp / "t.wav"
            sf.write(str(wav), synth(2.0).T, SR)
            got = f"libsndfile {sf.__libsndfile_version__}"
            if have("imageio_ffmpeg"):  # the library's files are mp3: decode one the way analyze.py does
                import imageio_ffmpeg

                mp3 = tmp / "t.mp3"
                subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(wav), str(mp3)],
                               check=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                y, sr = load_audio(mp3, sr=22050)
                if sr != 22050 or abs(len(y) / sr - 2.0) > 0.2 or not np.isfinite(y).all():
                    raise RuntimeError(f"mp3 decoded wrong: {len(y)} samples at {sr} Hz")
                got += ", mp3 → 22050 Hz ok"
            return got

        C.run("native:audio", "native", "讀寫音檔（wav、mp3）", audio_io)

        def torch_cpu():
            import torch

            x = torch.arange(12, dtype=torch.float32).reshape(3, 4)
            v = float((x @ x.T).sum())
            if v != 1134.0:  # |sum of the rows|^2
                raise RuntimeError(f"wrong result {v}")
            info["torch"] = torch.__version__
            info["cuda"] = bool(torch.cuda.is_available())
            return f"torch {torch.__version__}, CUDA {'可用' if info['cuda'] else '不可用'}"

        if have("torch"):
            C.run("native:torch", "native", "PyTorch 可以計算", torch_cpu)

        def same_build():
            import torch
            import torchaudio
            import torchvision

            labels = {n: m.__version__.partition("+")[2] or "pypi" for n, m in
                      (("torch", torch), ("torchaudio", torchaudio), ("torchvision", torchvision))}
            if len(set(labels.values())) != 1:
                raise RuntimeError("PyTorch 套件版本混裝：" + "、".join(f"{k} {v}" for k, v in labels.items()))
            return f"{labels['torch']} build"

        if have("torch") and have("torchaudio") and have("torchvision"):
            C.run("native:torch-build", "native", "torch／torchaudio／torchvision 是同一種版本", same_build)

        def torch_gpu():
            import torch

            x = torch.ones(256, 256, device="cuda")
            v = float((x @ x).sum())
            if v != 256.0 ** 3:
                raise RuntimeError(f"wrong result {v}")
            return torch.cuda.get_device_name(0)

        if have("torch") and info.get("cuda"):
            C.run("native:cuda", "native", "顯示卡（CUDA）可以計算", torch_gpu)

        def vad():
            import numpy as np
            from faster_whisper.vad import VadOptions, get_speech_timestamps

            get_speech_timestamps(np.zeros(16000 * 2, dtype=np.float32), VadOptions())
            return "faster-whisper 內建 Silero VAD（ONNX）"

        if have("faster_whisper") and have("onnxruntime"):
            C.run("native:vad", "native", "ONNX Runtime 執行人聲偵測（VAD）", vad)

        def ct2():
            import ctranslate2

            n = ctranslate2.get_cuda_device_count()
            return f"ctranslate2 {ctranslate2.__version__}, CUDA 裝置 {n} 個"

        if have("ctranslate2"):
            C.run("native:ctranslate2", "native", "CTranslate2 可以載入", ct2)

        def swiftf0():
            import numpy as np

            from karastrum.melody import SR_TRACK, track_array

            hz = 220.0  # A3, inside a singer's range
            t = np.arange(SR_TRACK) / SR_TRACK  # 1 s at 16 kHz, the way melody.py runs it on the vocals
            f0 = track_array((0.3 * np.sin(2 * np.pi * hz * t)).astype(np.float32), "swiftf0")
            v = f0.voiced()
            if v.sum() < 10:
                raise RuntimeError(f"只有 {int(v.sum())} 個有聲音框（{len(f0.hz)} 框）")
            got = float(np.median(f0.hz[v]))
            if abs(12 * np.log2(got / hz)) > 0.5:  # more than half a semitone off
                raise RuntimeError(f"音高 {got:.1f} Hz，應為 {hz:.0f} Hz")
            return f"SwiftF0 {f0.version}：{hz:.0f} Hz 正弦波 → {got:.1f} Hz"

        if have("swift_f0") and have("karastrum.melody"):
            C.run("native:swiftf0", "native", "SwiftF0 找出正弦波的音高", swiftf0)

    # ---- models (from the local cache only)
    if a.models and a.scope == "analysis" and have("torch"):
        import torch

        from karastrum.audio import pick_device

        device = pick_device(a.device)
        info["device"] = device
        fm_spec = importlib.util.spec_from_file_location("karastrum_fetch_models_sc", ROOT / "tools" / "fetch_models.py")
        fm = importlib.util.module_from_spec(fm_spec)
        fm_spec.loader.exec_module(fm)
        asr = fm.default_asr() if a.asr == "auto" else a.asr
        present = {m["id"] for m in fm.MODELS if fm.present(m)}
        info["models_present"] = sorted(present)
        mix = synth(6.0)

        def demucs(name):
            def fn():
                from demucs.apply import apply_model
                from demucs.pretrained import get_model

                model = get_model(name)  # the same loader as karastrum/separate.py
                model.eval()
                x = torch.from_numpy(mix[:, : SR * 4])[None]
                with torch.no_grad():  # the same call as karastrum/separate.py
                    out = apply_model(model, x, device=device, shifts=1, split=True, overlap=0.25, progress=False)
                if tuple(out.shape[:2]) != (1, len(model.sources)) or not torch.isfinite(out).all():
                    raise RuntimeError(f"unexpected output {tuple(out.shape)}")
                return f"{name}: {', '.join(model.sources)}"
            return fn

        for mid in ("htdemucs", "htdemucs_6s"):  # htdemucs_6s: optional (strum analysis), checked once downloaded
            if mid in present:
                C.run(f"model:{mid}", "model", f"模型 {fm.BY_ID[mid]['label']}", demucs(mid))

        def beat_this():
            import numpy as np
            from beat_this.inference import Audio2Beats

            import librosa

            y = librosa.resample(mix[0], orig_sr=SR, target_sr=22050)
            a2b = Audio2Beats(checkpoint_path="final0", device=device, dbn=False)  # as karastrum/beats.py
            beats, downbeats = a2b(np.asarray(y, dtype=np.float32), 22050)
            return f"{len(beats)} 拍"

        if "beat_this" in present:
            C.run("model:beat_this", "model", f"模型 {fm.BY_ID['beat_this']['label']}", beat_this)

        def whisper():
            import numpy as np
            from faster_whisper import WhisperModel

            compute = "float16" if device == "cuda" else "int8"  # as karastrum/align.run_asr
            model = WhisperModel(asr, device=device, compute_type=compute)
            rng = np.random.default_rng(1)
            audio = (0.05 * rng.standard_normal(16000 * 3)).astype(np.float32)
            segs, _ = model.transcribe(audio, language="zh", beam_size=1, vad_filter=False,
                                       condition_on_previous_text=False, word_timestamps=True)
            list(segs)  # runs the decoder (+ word timestamps) once
            return f"Whisper {asr}（{device}, {compute}）"

        wid = f"whisper-{asr}"
        if wid in fm.BY_ID:
            if wid in present:
                C.run(f"model:{wid}", "model", f"模型 {fm.BY_ID[wid]['label']}", whisper)
            else:
                C.run(f"model:{wid}", "model", f"模型 {fm.BY_ID[wid]['label']}", not_fetched)

        def align(lang):
            def fn():
                import numpy as np

                from karastrum.align import AlignModel

                m = AlignModel(lang, device, log=lambda s: None)
                em = m.emissions(np.zeros(16000 * 2, dtype=np.float32), offsets=(0.0,))
                if em.ndim != 2 or not np.isfinite(em).all():
                    raise RuntimeError(f"unexpected emissions {em.shape}")
                return f"{m.kind}，{em.shape[0]} 幀"
            return fn

        for lang, mid in (("zh", "align-zh"), ("en", "align-en")):
            if mid in present:
                C.run(f"model:{mid}", "model", f"模型 {fm.BY_ID[mid]['label']}", align(lang))
            elif mid == "align-zh":
                C.run(f"model:{mid}", "model", f"模型 {fm.BY_ID[mid]['label']}", not_fetched)

    failed = [c for c in C.items if not c["ok"]]
    summary = {"ok": not failed, "count": len(C.items), "failed": len(failed), **info}
    if a.machine:
        print("@summary " + json.dumps(summary, ensure_ascii=False), flush=True)
    else:
        print(f"\n{'ALL PASS' if not failed else f'{len(failed)} FAIL'} ({len(C.items)} checks)")
        for c in failed:
            print(f"\n---- {c['label']}\n{c['trace']}")
    try:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)
    except Exception:  # noqa: BLE001
        pass
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
