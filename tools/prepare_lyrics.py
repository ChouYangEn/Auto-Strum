#!/usr/bin/env python
"""Raw lyrics (e.g. a multilingual YouTube description) -> lyrics.txt in SUNG order.

    python tools/prepare_lyrics.py song.mp3 description.txt -o song.lyrics.txt [--work-dir DIR] [--title "..."]
                                   [--asr-model large-v3|medium] [--offline auto|on|off]

The work dir defaults to <song dir>/<stem>_work, i.e. the same one analyze.py uses, so the
vocal stems and Whisper transcript are reused by the analysis afterwards (the transcript cache
is keyed by the Whisper model: give the same --asr-model as analyze.py; server.py passes the
installed version's choice from setup.html to both). --offline: as analyze.py's (the models here: htdemucs
and the Whisper model; default auto = Hugging Face offline mode when both are downloaded).
"""
import argparse
import os
import sys
import warnings
from pathlib import Path

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
warnings.filterwarnings("ignore")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from autostrum.lyrics_prep import prepare_lyrics  # noqa: E402
from autostrum.setup_api import hub_offline  # noqa: E402

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("audio", type=Path)
ap.add_argument("raw", type=Path)
ap.add_argument("-o", "--out", type=Path)
ap.add_argument("--work-dir", type=Path)
ap.add_argument("--device", default="auto")
ap.add_argument("--lang", default="auto")
ap.add_argument("--title", default=None, help="song title (the description's title line is then not a lyric)")
ap.add_argument("--asr-model", default="large-v3", help="Whisper model for the sung order (same as analyze.py)")
ap.add_argument("--offline", default="auto", choices=["auto", "on", "off"],
                help="Hugging Face offline mode: auto = when htdemucs and the Whisper model are downloaded")
a = ap.parse_args()
hub_offline(a.offline, lambda m: print(m, flush=True), asr=a.asr_model, beats=False)  # before demucs / Whisper load
work = a.work_dir or a.audio.resolve().parent / f"{a.audio.stem}_work"
txt = prepare_lyrics(a.audio, a.raw.read_text(encoding="utf-8-sig"), work, a.device, a.lang,
                     asr_model=a.asr_model, title=a.title, log=lambda m: print(m, flush=True))
if a.out:
    a.out.write_text(txt, encoding="utf-8")
    print(f"-> {a.out.name}")
print(txt)
