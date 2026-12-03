"""Local audio / video files -> a library song (the 「使用本機檔案」 path of step 1).

Standard library only; ffmpeg is the bundled imageio-ffmpeg binary (the same one yt-dlp uses), run as a
separate process. Nothing here goes online: song identification is autostrum/identify.py.

    probe(path)          -> {"duration", "tags": {"title","artist","album","lyrics"...}, "has_audio"}
    to_mp3(src, dst)     -> mp3 the analysis can read (soundfile); mp3 input is remuxed without re-encoding
    title_from(tags, filename) -> display title ("Artist - Title" file names are split)
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

# what the file picker offers and the server accepts (by extension; ffmpeg decides whether it is really media)
AUDIO_EXT = (".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus", ".wma")
VIDEO_EXT = (".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi")
MEDIA_EXT = AUDIO_EXT + VIDEO_EXT

DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")
AUDIO_STREAM_RE = re.compile(r"Stream #\d+:\d+(?:\[[^\]]*\])?(?:\([^)]*\))?: Audio:")
# tag keys we keep (lower-cased ffmetadata keys); lyrics tags are "lyrics", "lyrics-eng", "unsyncedlyrics" ...
TAG_KEYS = ("title", "artist", "album_artist", "album", "date", "comment")
MAX_TAG = 300          # characters kept per ordinary tag
MAX_LYRICS = 20000     # characters kept from an embedded lyrics tag


class MediaError(RuntimeError):
    """A problem with the file the user can act on (message shown in the job log, no paths)."""


def _ffmpeg(ffmpeg: str | None) -> str:
    if ffmpeg:
        return ffmpeg
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


def _run(cmd: list, timeout: float) -> subprocess.CompletedProcess:
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, **kw)


def parse_ffmetadata(text: str) -> dict:
    """ffmpeg's ;FFMETADATA1 output -> {key: value} of the global section (escapes \\= \\; \\# \\\\ and
    backslash-newline undone). Stream / chapter sections ([STREAM], [CHAPTER]) are ignored."""
    out = {}
    lines = text.replace("\r\n", "\n").split("\n")
    i = 0

    def unescape(s: str) -> str:
        return re.sub(r"\\(.)", r"\1", s)

    while i < len(lines):
        line = lines[i]
        i += 1
        if line.startswith(";") or not line.strip():
            continue
        if line.startswith("["):  # [STREAM] / [CHAPTER]: global metadata is over
            break
        # a value continues on the next line when the line ends with an odd number of backslashes
        while (len(line) - len(line.rstrip("\\"))) % 2 == 1 and i < len(lines):
            line = line[:-1] + "\n" + lines[i]
            i += 1
        m = re.match(r"((?:[^=\\]|\\.)+)=(.*)", line, re.S)
        if not m:
            continue
        key, val = unescape(m.group(1)).strip().lower(), unescape(m.group(2))
        if key and key not in out:
            out[key] = val
    return out


def clean_tags(raw: dict) -> dict:
    """Keep the tags AutoStrum uses, trimmed; any lyrics tag becomes "lyrics"."""
    tags = {}
    for k in TAG_KEYS:
        v = raw.get(k)
        if isinstance(v, str) and v.strip():
            tags[k] = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", v).strip()[:MAX_TAG]
    for k, v in raw.items():
        if (k.startswith("lyrics") or k in ("unsyncedlyrics", "uslt")) and isinstance(v, str) and v.strip():
            tags["lyrics"] = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", v).replace("\r\n", "\n").strip()[:MAX_LYRICS]
            break
    if "artist" not in tags and "album_artist" in tags:
        tags["artist"] = tags["album_artist"]
    tags.pop("album_artist", None)
    return tags


def probe(path: Path, ffmpeg: str | None = None, timeout: float = 60) -> dict:
    """Duration, whether there is an audio stream, and the tags of a media file (ffmpeg only, no ffprobe)."""
    exe = _ffmpeg(ffmpeg)
    r = _run([exe, "-hide_banner", "-nostdin", "-i", str(path), "-f", "ffmetadata", "-"], timeout)
    err = r.stderr.decode("utf-8", "replace")
    m = DURATION_RE.search(err)
    duration = None
    if m:
        duration = round(int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)), 3)
    has_audio = bool(AUDIO_STREAM_RE.search(err))
    if not m and not has_audio:
        raise MediaError("看不懂這個檔案（不是音訊或影片，或檔案已損壞）")
    tags = clean_tags(parse_ffmetadata(r.stdout.decode("utf-8", "replace"))) if r.returncode == 0 else {}
    return {"duration": duration, "has_audio": has_audio, "tags": tags}


def to_mp3(src: Path, dst: Path, ffmpeg: str | None = None, timeout: float = 900, log=None) -> str:
    """Write dst (.mp3) from any media file. An mp3 is remuxed (first audio stream, no cover art, no
    re-encoding); everything else - or an mp3 the remux cannot copy - is encoded at 192 kbit/s.
    Returns "copy" or "encode"."""
    exe = _ffmpeg(ffmpeg)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.stem + ".part.mp3")
    base = [exe, "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-i", str(src),
            "-map", "0:a:0", "-vn", "-sn", "-dn", "-map_metadata", "-1"]
    attempts = []
    if src.suffix.lower() == ".mp3":
        attempts.append(("copy", ["-c:a", "copy", "-f", "mp3"]))
    attempts.append(("encode", ["-c:a", "libmp3lame", "-b:a", "192k", "-f", "mp3"]))
    last = ""
    for how, extra in attempts:
        tmp.unlink(missing_ok=True)
        r = _run(base + extra + [str(tmp)], timeout)
        if r.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
            os.replace(tmp, dst)
            return how
        last = r.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
        last = last[0]
        if log:
            log(f"ffmpeg {how} 失敗：{last[:200]}")
    tmp.unlink(missing_ok=True)
    raise MediaError("轉成 mp3 失敗（檔案裡沒有可用的聲音？）")


SPLIT_RE = re.compile(r"\s+[-–—|]\s+")
NOISE_RE = re.compile(r"[\[(（【]\s*(official|offical|mv|m/v|music\s*video|lyrics?|lyric\s*video|audio|hd|4k|"
                      r"官方|完整版|歌詞版|動態歌詞|高音質|中字)[^\])）】]*[\])）】]", re.I)


def clean_name(name: str) -> str:
    """A file stem made readable: underscores to spaces, (Official MV)-style noise removed."""
    s = re.sub(r"[_]+", " ", name)
    s = NOISE_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip(" -–—_.")
    return s or name


def title_from(tags: dict, filename: str) -> tuple[str, str | None]:
    """(title, artist) for meta.json: the tags when present, else the file name ("Artist - Title" split)."""
    stem = clean_name(Path(filename).stem)
    title, artist = tags.get("title"), tags.get("artist")
    if not title:
        parts = SPLIT_RE.split(stem, maxsplit=1)
        if len(parts) == 2 and not artist:
            artist, title = parts[0].strip(), parts[1].strip()
        else:
            title = stem
    return title[:MAX_TAG], (artist[:MAX_TAG] if artist else None)
