"""Dependency sanity checks (requirements pins + single-weight alignment model download).

    python tests/deps_check.py                # versions satisfy requirements.txt, imports work,
                                              # transformers still has the auto-conversion switch
    python tests/deps_check.py --align zh     # + load the zh alignment model on CPU and check that
                                              #   only one weight file is in / added to the HF cache

For a first-time-download test point HF_HOME at an empty folder (costs one ~1.3 GB download):
    set HF_HOME=%TEMP%\\hf-empty && python tests/deps_check.py --align zh
"""
from __future__ import annotations

import argparse
import inspect
import os
import sys
import threading
from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# distribution name -> module to import (only where they differ)
IMPORT_NAME = {
    "beat-this": "beat_this",
    "opencc-python-reimplemented": "opencc",
    "yt-dlp": "yt_dlp",
    "imageio-ffmpeg": "imageio_ffmpeg",
    "python-pptx": "pptx",
    "Pillow": "PIL",
}
WEIGHT_SUFFIXES = (".bin", ".safetensors")
fails: list[str] = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)
    if not cond:
        fails.append(name)


def requirements(path: Path):
    from packaging.requirements import Requirement

    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line and not line.startswith("-"):
            yield Requirement(line)


def check_requirements():
    for req in requirements(ROOT / "requirements.txt"):
        try:
            got = version(req.name)
        except PackageNotFoundError:
            check(f"installed {req.name}", False, "not installed")
            continue
        ok = req.specifier.contains(got, prereleases=True)
        check(f"{req.name} {req.specifier or '(any)'}", ok, got)
        mod = IMPORT_NAME.get(req.name, req.name.replace("-", "_"))
        try:
            import_module(mod)
            check(f"import {mod}", True)
        except Exception as e:  # noqa: BLE001
            check(f"import {mod}", False, repr(e))
    import transformers.modeling_utils as mu

    check("transformers honours DISABLE_SAFETENSORS_CONVERSION",
          "DISABLE_SAFETENSORS_CONVERSION" in inspect.getsource(mu),
          "autostrum/align.py relies on it to avoid a second 1.2 GB download")


def scan(repo_dir: Path):
    """rel path -> (size, is_symlink) for everything in one HF cache repo folder."""
    out = {}
    if repo_dir.exists():
        for p in repo_dir.rglob("*"):
            if p.is_file():
                out[p.relative_to(repo_dir).as_posix()] = (p.stat().st_size, p.is_symlink())
    return out


def weights(files):
    return {k: v for k, v in files.items() if k.startswith("snapshots/") and k.endswith(WEIGHT_SUFFIXES)}


def check_align(lang: str):
    from huggingface_hub import constants
    import transformers.modeling_utils as mu
    from whisperx.alignment import DEFAULT_ALIGN_MODELS_HF

    repo = DEFAULT_ALIGN_MODELS_HF.get(lang)
    if repo is None:
        print(f"({lang}: alignment model is a torchaudio pipeline, not a HF repo; nothing to check)")
        return
    repo_dir = Path(constants.HF_HUB_CACHE) / ("models--" + repo.replace("/", "--"))
    print(f"HF cache: {constants.HF_HUB_CACHE}\nrepo dir: {repo_dir}")
    before = scan(repo_dir)

    calls = []
    orig = mu.auto_conversion

    def spy(*a, **k):
        calls.append(a[:1])
        return orig(*a, **k)

    mu.auto_conversion = spy  # the background thread looks the name up at call time
    from autostrum.align import AlignModel

    AlignModel(lang, "cpu")
    for t in threading.enumerate():  # let a (would-be) background download finish
        if t is not threading.current_thread() and not t.daemon:
            t.join(timeout=1800)
    mu.auto_conversion = orig
    after = scan(repo_dir)

    new = {k: v for k, v in after.items() if k not in before}
    stored = sum(s for s, link in new.values() if not link)
    print(f"new files ({len(new)}, {stored / 1e6:.1f} MB stored):")
    for k, (s, link) in sorted(new.items()):
        print(f"  {s:>14,d}  {k}{'  -> symlink' if link else ''}")
    print("weight files in cache now:")
    for k, (s, _) in sorted(weights(after).items()):
        print(f"  {s:>14,d}  {k}{'  (new)' if k in new else ''}")

    check("no safetensors auto-conversion thread", not calls, f"{len(calls)} call(s)")
    new_w = weights(new)
    if weights(before):
        check("cached model: nothing re-downloaded", not new_w, ", ".join(new_w) or "0 new weight files")
    else:
        check("first download: exactly one weight file", len(new_w) == 1, ", ".join(new_w))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--align", metavar="LANG", help="also load this language's alignment model (CPU)")
    a = ap.parse_args()
    check_requirements()
    if a.align:
        check_align(a.align)
    print(f"\n{len(fails)} failure(s)" if fails else "\nALL PASS")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
