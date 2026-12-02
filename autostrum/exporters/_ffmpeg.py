"""ffmpeg helpers for the music / video formats (media.py, youtube_video.py).

ffmpeg is the executable of the imageio-ffmpeg package (a GPL build the user's pip fetches; it is
never shipped in this repository). It always runs as a child process through ``ctx.run`` - an
argument list, no shell - so cancelling a job or a timeout kills its whole process tree.
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
from pathlib import Path

from ._base import ExportContext, ExportError, ExportUnavailable

_CAPS: dict = {}
_CAPS_LOCK = threading.Lock()
_NOWIN = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}


def ffmpeg_exe() -> str:
    """Path of imageio-ffmpeg's ffmpeg; ExportUnavailable when the package or the binary is missing."""
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        raise ExportUnavailable("需要安裝元件（imageio-ffmpeg）", "component") from None
    except Exception:  # noqa: BLE001 - RuntimeError when the binary is missing
        raise ExportUnavailable("找不到 ffmpeg（請重新安裝 imageio-ffmpeg）", "component") from None
    return exe


def _list(exe: str, what: str) -> set[str]:
    try:
        r = subprocess.run([exe, "-hide_banner", what], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=30, stdin=subprocess.DEVNULL, **_NOWIN)
    except (OSError, subprocess.SubprocessError):
        return set()
    names = set()
    for line in r.stdout.splitlines():
        m = re.match(r"\s*[A-Z.|]{2,8}\s+([A-Za-z0-9_]+)\s", line)
        if m:
            names.add(m.group(1))
    return names


def caps() -> dict:
    """{"exe", "encoders", "filters"} of the ffmpeg in use (asked once per executable)."""
    exe = ffmpeg_exe()
    with _CAPS_LOCK:
        if exe not in _CAPS:
            _CAPS[exe] = {"exe": exe, "encoders": _list(exe, "-encoders"), "filters": _list(exe, "-filters")}
        return _CAPS[exe]


def pick_encoder(kind: str) -> list[str]:
    """ffmpeg arguments for the best available encoder: kind "h264" | "aac" | "mp3"."""
    enc = caps()["encoders"] or {"libx264", "libmp3lame"}  # list unreadable: assume the usual GPL build
    if kind == "h264":
        if "libx264" in enc:
            return ["-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage", "-crf", "23"]
        if "h264_mf" in enc:  # Windows Media Foundation (LGPL builds have no libx264)
            return ["-c:v", "h264_mf", "-b:v", "3M"]
        raise ExportUnavailable("這個 ffmpeg 沒有 H.264 編碼器（請重新安裝 imageio-ffmpeg）", "component")
    if kind == "mp3":
        for e in ("libmp3lame", "mp3_mf"):
            if e in enc:
                return ["-c:a", e]
        raise ExportUnavailable("這個 ffmpeg 沒有 MP3 編碼器（請重新安裝 imageio-ffmpeg）", "component")
    if kind == "aac":
        return ["-c:a", "aac"]
    raise ValueError(kind)


# ------------------------------------------------------------------ probing (ffmpeg -i; no ffprobe in imageio-ffmpeg)
_DUR_RE = re.compile(r"Duration:\s*(\d+):(\d\d):(\d\d(?:\.\d+)?)")
_STREAM_RE = re.compile(r"Stream #\d+:\d+[^:]*:\s*(Video|Audio|Subtitle|Data):\s*([A-Za-z0-9_]+)(.*)")


def probe(path) -> dict:
    """{"duration": seconds | None, "streams": [{"type": "video"|"audio"|..., "codec", "width", "height",
    "rate"}]} parsed from ``ffmpeg -i`` (enough to check what an export produced)."""
    exe = ffmpeg_exe()
    try:
        r = subprocess.run([exe, "-hide_banner", "-nostdin", "-i", str(path)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60, stdin=subprocess.DEVNULL, **_NOWIN)
        text = r.stderr
    except (OSError, subprocess.SubprocessError):
        return {"duration": None, "streams": []}
    m = _DUR_RE.search(text)
    dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else None
    streams = []
    for line in text.splitlines():
        s = _STREAM_RE.search(line)
        if not s:
            continue
        st = {"type": s.group(1).lower(), "codec": s.group(2), "width": None, "height": None, "rate": None}
        wh = re.search(r",\s*(\d{2,5})x(\d{2,5})[\s,\[]", s.group(3) + " ")
        if wh:
            st["width"], st["height"] = int(wh.group(1)), int(wh.group(2))
        hz = re.search(r"(\d{4,6}) Hz", s.group(3))
        if hz:
            st["rate"] = int(hz.group(1))
        streams.append(st)
    return {"duration": dur, "streams": streams}


def duration_of(path) -> float | None:
    d = probe(path)["duration"]
    return d if isinstance(d, (int, float)) and d > 0 else None


# ------------------------------------------------------------------ running
_KV_RE = re.compile(r"[a-z_0-9]+=.*")  # "bitrate= 189.1kbits/s", "speed=  21x" have spaces


def run_ffmpeg(ctx: ExportContext, args: list, *, duration: float | None = None, lo: float = 0.0, hi: float = 1.0,
               cwd: Path | None = None, timeout: float | None = None) -> None:
    """Run ffmpeg with ``args`` (after the global options) through ctx.run: progress lo..hi from its
    ``-progress`` output, errors to the job log. ExportError when it fails, ExportCancelled on cancel."""
    exe = ffmpeg_exe()
    cmd = [exe, "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-nostats", "-progress", "pipe:1", *args]
    errors: list[str] = []

    def on_line(line: str):
        if line.startswith(("out_time_us=", "out_time_ms=")):
            try:
                us = int(line.split("=", 1)[1])
            except ValueError:
                return
            if duration:
                ctx.progress(lo + (hi - lo) * min(1.0, max(0.0, us / 1e6 / duration)))
        elif _KV_RE.fullmatch(line):
            return  # the other -progress keys (frame=, fps=, progress=continue ...)
        else:
            errors.append(line)
            if len(errors) <= 20:
                ctx.log(line)

    rc = ctx.run(cmd, cwd=cwd, timeout=timeout, on_line=on_line)
    if rc != 0:
        last = errors[-1] if errors else f"結束代碼 {rc}"
        raise ExportError("ffmpeg 轉檔失敗：" + last[:200])
