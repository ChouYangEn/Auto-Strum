#!/usr/bin/env python
"""KaraStrum local server: static files + YouTube download + analysis jobs.

    python server.py [--port 8765] [--library DIR] [--open] [--timeout 30] [--max-duration 900]
                     [--max-filesize 100] [--max-queue 8] [--max-downloads 2] [--job-ttl 3600]

Then open http://127.0.0.1:8765/   (home: tutorial + library + per-song workspace)

Binds to 127.0.0.1 only. Standard library + yt-dlp / imageio-ffmpeg (imported lazily, only
when a download is requested). The library folder comes from karastrum/paths.py (development:
./library; installed: Documents\\KaraStrum\\library; --library / KARASTRUM_LIBRARY override it):

    library/<slug>/<slug>.mp3          slug = YouTube video id, or local_<10 hex> for an imported local file
    library/<slug>/meta.json           {"slug","title","url","video_id","duration","uploader","downloaded_at","description",
                                        "thumbnail" (yt-dlp's URL) [,"display_title"]}; local files: "source":"local",
                                        "filename","tag_title","tag_artist","youtube_match" (description = the file's
                                        embedded lyrics)
    library/<slug>/thumb.jpg           the video's thumbnail (16:9 JPEG, long side <= 480 px), shown on the library card
    library/<slug>/<slug>.lyrics.txt   written by /api/analyze when the text changed (analyze.py rewrites it when the
                                        lyrics had no [Section] headers: cleaned + in sung order; the original ->
                                        .lyrics.raw.txt)
    library/<slug>/<slug>.timeline.json (+ .lrc/.ass/.mst, <slug>_work/) from analyze.py
    library/<slug>/<slug>.timeline.orig.json  the analysis result, kept when a corrected timeline was uploaded
    library/<slug>/<slug>.reference.json  cleaned reference chords (POST /api/reference)
    library/<slug>/<slug>.compare.json    cached accuracy report (GET /api/compare/<slug>)
    library/<slug>/<slug>_export/      files made by the export page (cache, safe to delete)
    library/<slug>/meta.json.bak-v<N>  copy kept by a data migration (karastrum/migrate.py, docs/migrations.md)

At start the library (and settings.json in the installed version) is migrated to the schema versions this
program writes (karastrum/migrate.py); a song saved by a newer KaraStrum stays read-only (409 on changes).

API:
    POST /api/info      {"url"}            -> {"title","duration","thumbnail","uploader","video_id"}
    POST /api/download  {"url"}            -> {"job": id}
    POST /api/upload    (raw bytes, Content-Type: application/octet-stream, X-Filename: <percent-encoded name>)
                                           -> {"job": id, "slug"}   a local mp3 / mp4 ... -> library/local_<hash>/
    POST /api/identify  {"slug"[,"query"]} -> {"query","source","acoustid","candidates"}  YouTube original of a local file
    POST /api/analyze   {"slug","lyrics"[,"lang","strum"]}  -> {"job": id}   job result = null, or
                                           {"arranged": true,"sung_order","dropped"} if the lyrics were rewritten;
                                           strum: true = analyze.py --strum-analysis on (default false = off);
                                           without htdemucs_6s in the model cache its first use downloads it
    POST /api/lyrics/prepare {"slug","raw"[,"lang"]} -> {"job": id}   job result = arranged lyrics text (not saved)
    POST /api/reference {"slug","raw"}     -> {"summary","chart"}   saves <slug>.reference.json
    GET  /api/compare/<slug>               -> compare report (cached in <slug>.compare.json)
    GET  /api/song/<slug>[?fetch=1]        -> meta.json + flags ("lyrics","has_raw_lyrics","has_strum","thumb" ...) (+ YouTube
                                              description and thumb.jpg, fetched if missing and ?fetch=1)
    GET  /api/jobs/<id>                    -> {"status","progress","log","slug","error","kind","result"}
    GET  /api/languages                    -> [{"code","name"}] lyrics languages that can be aligned (languages.py)
    GET  /api/limits                       -> {"max_upload","max_duration"}  checked by the page before an upload
    GET  /api/library                      -> [{"slug","title","duration","audio","timeline","thumb","has_lyrics",
                                               "has_reference","accuracy" (majmin),"accuracy_exact",...}]
    POST /api/song/<slug>/timeline {"timeline"} | {"restore": true}  use a corrected timeline.json (the
                                               analysis result is kept as <slug>.timeline.orig.json) / undo
    POST /api/song/<slug>/title {"title"}  title for exports (meta.json display_title; "" = video title)
  export (formats live in karastrum/exporters/, see docs/export.md):
    GET  /api/export/<slug>                -> {"song","groups","formats","presets"}: drives export.html
    GET  /api/export/<slug>/<fmt>?opt=..   -> the file (direct formats), Content-Disposition with the song title
    GET  /api/export/<slug>/<fmt>/preview?opt=..  -> {"type","filename","info",...}  (/preview/file: audio/image)
    POST /api/export/<slug>/<fmt> {"options"}      -> {"job"}   background formats (PDF, video ...)
    POST /api/export/<slug>/zip {"items":[{"format","options"}]} -> {"job"}   ZIP of several formats
    GET  /api/jobs/<id>/file               -> the finished export;  POST /api/jobs/<id>/cancel
  setup / about (installed version; logic in karastrum/setup_api.py, see docs/api.md):
    GET  /api/setup/status                 -> hardware, components, models, active setup job
    POST /api/setup/estimate {plan}        -> download / disk space of an install plan
    POST /api/setup/install {"components","variant","asr","english"} -> {"job"}   (installed version only)
    POST /api/setup/update-ytdlp {}        -> {"job"}       POST /api/setup/open {"what"} opens a fixed folder
    POST /api/setup/check {}               -> {"job"}   self-check (tools/selfcheck.py); result in /api/setup/status
    GET  /api/about  (+ /api/about/license, /api/about/notices: text)   POST /api/about/check-update {}
    POST /api/quit {}  with X-KaraStrum-Control: <token from launcher.pyw> -> the server exits
  updates / data versions (karastrum/update.py, karastrum/migrate.py):
    GET  /api/update                       -> last update check (no network): latest, newer, url, installer, banner ...
    POST /api/update/check {}              -> check GitHub now (the settings page's 檢查更新 button)
    POST /api/update/dismiss {"version"}   -> no home page banner for this version   POST /api/update/settings {"auto"}
    GET  /api/migrations                   -> what the data-version check at start did (migrated / failed / newer files)

Security (a single-user / LAN tool; see docs/api.md):
    - static files are a whitelist: the pages (PAGES) + library/<slug>/<slug>.{mp3,timeline.json,lyrics.txt}
      + the exact VENDOR files (vendor/signalsmith-stretch: the audio pitch shifter, MIT)
    - every response has CSP (inline <script> allowed by sha256 hash only; 'wasm-unsafe-eval' on the
      player and sheet pages only, for the pitch shifter's WebAssembly), X-Frame-Options,
      nosniff, Referrer-Policy; error messages are generic, details go to the server's stderr
    - POST needs Content-Type: application/json, a plain Content-Length <= 1 MB, a same-origin Origin;
      connections that stall for --timeout seconds are closed. /api/upload is the one binary POST:
      application/octet-stream (never a CORS-simple type), Content-Length <= --max-upload, one at a time
    - downloads: single YouTube videos only (youtube extractor), no live streams, --max-duration /
      --max-filesize limits, at most --max-queue jobs; finished jobs are dropped after --job-ttl seconds
    - thumbnails: only the https://i.ytimg.com/ URLs yt-dlp reports, <= 4 MB, re-encoded by Pillow into the
      fixed file library/<slug>/thumb.jpg - the one image the static whitelist serves (exact name); the pages
      only ever show that same-origin file
"""
from __future__ import annotations

import argparse
import base64
import collections
import datetime as _dt
import email.utils
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlencode, urlparse

from karastrum import exporters as EXP  # standard library only (format modules import heavy packages lazily)
from karastrum import languages, migrate, paths
from karastrum import update as UPDATE  # update check (standard library only)
from karastrum import setup_api as SETUP  # first-run setup of the installed version (standard library only)

ROOT = Path(__file__).resolve().parent
LIBRARY = paths.library_dir()  # ./library unless installed / KARASTRUM_LIBRARY / --library
ANALYZE = ROOT / "analyze.py"

ALLOWED_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}
SLUG_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
LOCAL_PREFIX = "local_"  # slug of an imported local file: local_ + 10 hex of its sha1 (never 11 chars like a video id)
MAX_BODY = 1 << 20  # 1 MB is plenty for lyrics
UPLOAD_MAX = 8 << 20  # an uploaded timeline.json (POST /api/song/<slug>/timeline) may be bigger

# Resource limits; main() overrides them from the command line.
LIMITS = {
    "timeout": 30,                # s: a connection idle / stalled this long is closed (slowloris)
    "max_duration": 15 * 60,      # s: longest video that may be downloaded
    "max_filesize": 100 << 20,    # bytes: largest download
    "max_upload": 1 << 30,        # bytes: largest local file that may be imported (POST /api/upload)
    "max_queue": 8,               # queued + running jobs (all kinds) at most
    "job_ttl": 3600,              # s: finished jobs are forgotten after this
    "max_connections": 64,        # open connections (= handler threads) at most
}

# ------------------------------------------------------------------ errors / logging


class HttpError(Exception):
    """Abort the request with this status; the message is shown to the browser."""

    def __init__(self, code: int, msg: str):
        super().__init__(msg)
        self.code = code


class JobError(RuntimeError):
    """A job failure whose message is meant for the user (no paths, no internals)."""


GENERIC_ERROR = "伺服器內部錯誤（詳細內容已寫入伺服器記錄）"


def server_log(msg: str):
    """Details that must not reach the browser (tracebacks, absolute paths) go to the server's stderr."""
    try:
        sys.stderr.write(f"[{_dt.datetime.now():%H:%M:%S}] {msg.rstrip()}\n")
        sys.stderr.flush()
    except Exception:  # noqa: BLE001 - logging must never break a request
        pass


_REDACT: dict = {"key": None}
_WIN_PATH_RE = re.compile(r"(?:\b[A-Za-z]:[\\/]|\\\\[^\\/\s]+[\\/])[^\s\"'<>|*?]*")
_NIX_PATH_RE = re.compile(r"(?<![\w.~<>-])/(?:home|Users|usr|opt|var|tmp|root|mnt|srv|etc|private)/[^\s\"'<>|]*")


def redact(text) -> str:
    """Hide local absolute paths in text that is shown to the browser: the library, app and Python
    folders become <library>/<app>/<python>, the home folder ~, any other path just its file name."""
    text = str(text)
    if _REDACT["key"] != str(LIBRARY):
        pairs = {}
        for p, tag in ((Path.home(), "~"), (Path(sys.base_prefix), "<python>"), (Path(sys.prefix), "<python>"),
                       (ROOT, "<app>"), (LIBRARY, "<library>")):
            for s in (str(p), str(p).replace("\\", "/")):
                if len(s) > 3:
                    pairs[s.lower()] = tag
        keys = sorted(pairs, key=len, reverse=True)  # longest first: <library> wins over <app>
        _REDACT.update(key=str(LIBRARY), map=pairs, re=re.compile("|".join(map(re.escape, keys)), re.I))
    text = _REDACT["re"].sub(lambda m: _REDACT["map"][m.group(0).lower()], text)
    name = lambda m: "…" + re.split(r"[\\/]", m.group(0).rstrip("\\/"))[-1]  # noqa: E731
    return _NIX_PATH_RE.sub(name, _WIN_PATH_RE.sub(name, text))


def public_error(e: BaseException) -> str:
    """The message of an exception as it may be shown in the browser."""
    if isinstance(e, (HttpError, JobError, ValueError, EXP.ExportError)):
        msg = str(e)
    elif type(e).__module__.startswith("yt_dlp"):  # DownloadError etc.: the reason is useful ("Video unavailable")
        lines = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).strip().splitlines()
        msg = re.sub(r"^ERROR:\s*", "", lines[0]) if lines else ""
    else:
        return GENERIC_ERROR
    msg = redact(msg).strip() or e.__class__.__name__
    return msg if len(msg) <= 300 else msg[:300] + "…"


# ------------------------------------------------------------------ jobs

JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()
DOWNLOAD_SEM = threading.Semaphore(2)  # parallel downloads (--max-downloads)
ANALYZE_SEM = threading.Semaphore(1)   # one GPU analysis at a time
INFO_SEM = threading.BoundedSemaphore(4)  # concurrent /api/info and /api/identify look-ups
UPLOAD_SEM = threading.BoundedSemaphore(1)  # one local-file upload streaming in at a time


def prune_jobs(now: float | None = None):
    """Forget finished jobs older than LIMITS['job_ttl'] (caller holds JOBS_LOCK)."""
    now = time.time() if now is None else now
    for jid in [jid for jid, j in JOBS.items() if j.get("finished") and now - j["finished"] > LIMITS["job_ttl"]]:
        del JOBS[jid]


def new_job(kind: str, slug: str | None = None, video_id: str | None = None) -> dict:
    """Register a job, or raise HttpError(429) when LIMITS['max_queue'] jobs are already waiting/running."""
    with JOBS_LOCK:
        prune_jobs()
        active = sum(1 for j in JOBS.values() if j["status"] in ("queued", "running"))
        if active >= LIMITS["max_queue"]:
            raise HttpError(429, f"目前已有 {active} 個工作在排隊或執行（上限 {LIMITS['max_queue']}），請等前面的完成再試")
        job = {"id": secrets.token_hex(16), "kind": kind, "status": "queued", "progress": 0.0,
               "log": collections.deque(maxlen=300), "slug": slug, "error": None, "result": None,
               "created": time.time(), "finished": None, "video_id": video_id}
        JOBS[job["id"]] = job
    return job


def get_job(jid: str) -> dict | None:
    with JOBS_LOCK:
        prune_jobs()
        return JOBS.get(jid)


def job_log(job: dict, line: str):
    line = redact(line.rstrip())  # child output / yt-dlp messages may hold local paths
    if line:
        with JOBS_LOCK:
            job["log"].append(line)


def job_view(job: dict, n: int = 40) -> dict:
    with JOBS_LOCK:
        return {"id": job["id"], "kind": job["kind"], "status": job["status"],
                "progress": round(float(job["progress"]), 4), "log": list(job["log"])[-n:],
                "slug": job["slug"], "error": job["error"], "result": job.get("result")}


def run_job(job: dict, sem: threading.Semaphore, fn):
    def target():
        with sem:
            if job.get("cancel"):  # cancelled while still queued
                job.update(status="cancelled", error="已取消", finished=time.time())
                job_log(job, "已取消")
                return
            job["status"] = "running"
            try:
                fn(job)
                job["progress"] = 1.0
                job["status"] = "done"
            except EXP.ExportCancelled:
                job["error"] = "已取消"
                job_log(job, "已取消")
                job["status"] = "cancelled"
            except Exception as e:  # noqa: BLE001 - report every failure to the UI
                job["error"] = public_error(e)  # details (traceback, paths) only in the server log
                job_log(job, "ERROR: " + job["error"])
                server_log(f"job {job['id']} ({job['kind']}, {job['slug']}) failed:\n" + traceback.format_exc())
                job["status"] = "error"
            finally:
                job["finished"] = time.time()

    threading.Thread(target=target, daemon=True).start()


# ------------------------------------------------------------------ YouTube

def youtube_video_id(url) -> str:
    """The video id of a single-video YouTube URL; anything else (other sites, playlists, channels,
    user-info / port tricks) raises ValueError."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("請貼上 YouTube 網址")
    url = url.strip()
    if len(url) > 2000 or re.search(r"[\s\x00-\x1f]", url):
        raise ValueError("網址格式不正確")
    p = urlparse(url if "://" in url else "https://" + url)
    try:
        port = p.port
    except ValueError:
        port = -1
    host = (p.hostname or "").lower()
    if p.scheme not in ("http", "https") or host not in ALLOWED_HOSTS or p.username or p.password \
            or port not in (None, 80, 443):
        raise ValueError("只接受 youtube.com / youtu.be / music.youtube.com 的網址")
    parts = [s for s in p.path.split("/") if s]
    vid = ""
    if host == "youtu.be":
        vid = parts[0] if parts else ""
    elif parts == ["watch"]:
        vid = (parse_qs(p.query).get("v") or [""])[0]
    elif len(parts) >= 2 and parts[0] in ("shorts", "live", "embed", "v", "e"):
        vid = parts[1]
    if not YT_ID_RE.match(vid):
        raise ValueError("請貼單一影片的網址（例如 https://www.youtube.com/watch?v=…）；不接受播放清單或頻道")
    return vid


def validate_url(url) -> str:
    """Canonical https://www.youtube.com/watch?v=<id> (drops list=, index= ... so yt-dlp only ever
    sees one video)."""
    return f"https://www.youtube.com/watch?v={youtube_video_id(url)}"


def _fmt_dur(s: float) -> str:
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def video_problem(info: dict) -> str | None:
    """Why this video may not be downloaded (None = fine): playlists, live streams, unknown or too
    long duration, too big a file."""
    if info.get("_type") in ("playlist", "multi_video") or "entries" in info:
        return "這是播放清單；請貼單一影片的網址"
    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming", "post_live"):
        return "不支援直播（或尚未開始、剛結束還在處理的直播）；請等它變成一般影片再下載"
    dur = info.get("duration")
    if not isinstance(dur, (int, float)) or dur <= 0:
        return "無法得知影片長度；為了避免下載過大的檔案而停止"
    if dur > LIMITS["max_duration"]:
        return (f"影片太長（{_fmt_dur(dur)}）；上限是 {_fmt_dur(LIMITS['max_duration'])}"
                "（啟動伺服器時可用 --max-duration 調整）")
    size = info.get("filesize") or info.get("filesize_approx")
    if isinstance(size, (int, float)) and size > LIMITS["max_filesize"]:
        return (f"檔案太大（約 {size / 2**20:.0f} MB）；上限是 {LIMITS['max_filesize'] / 2**20:.0f} MB"
                "（啟動伺服器時可用 --max-filesize 調整）")
    return None


def _ydl_match_filter(info, *, incomplete=False):
    """yt-dlp match_filter: a second line of defence right before the actual download."""
    return None if incomplete else video_problem(info)


def ffmpeg_exe() -> str:
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


class _YdlLogger:
    def __init__(self, job):
        self.job = job

    def debug(self, msg):
        if not msg.startswith("[debug] ") and not msg.startswith("[download]"):
            job_log(self.job, msg)

    def info(self, msg):
        job_log(self.job, msg)

    def warning(self, msg):
        job_log(self.job, "WARNING: " + msg)

    def error(self, msg):
        job_log(self.job, msg)


def ydl_opts(job=None) -> dict:
    o = {"noplaylist": True, "quiet": True, "no_warnings": False, "noprogress": True,
         "socket_timeout": 30, "retries": 3,
         # only the single-video YouTube extractor: no generic / redirect / tab extractors
         "allowed_extractors": ["youtube"],
         "match_filter": _ydl_match_filter, "max_filesize": LIMITS["max_filesize"]}
    if job is not None:
        o["logger"] = _YdlLogger(job)
    return o


def fetch_info(url: str, check: bool = False) -> dict:
    """yt-dlp metadata of one video; check=True also applies the download limits (video_problem)."""
    import yt_dlp

    with yt_dlp.YoutubeDL(dict(ydl_opts(), skip_download=True)) as ydl:
        info = ydl.extract_info(url, download=False)
    if info.get("_type") in ("playlist", "multi_video") or "entries" in info:
        raise ValueError("這是播放清單；請貼單一影片的網址")
    problem = video_problem(info) if check else None
    if problem:
        raise ValueError(problem)
    return info


THUMB_NAME = "thumb.jpg"   # library/<slug>/thumb.jpg (fixed name; the only image the static whitelist serves)
THUMB_MAX = 480            # px: long side of thumb.jpg
THUMB_FETCH_MAX = 4 << 20  # bytes: a bigger download is not a thumbnail
THUMB_TRIES = 4            # thumbnail URLs tried at most (yt-dlp lists sizes that may not exist, e.g. maxresdefault)
THUMB_HOST_RE = re.compile(r"i\d{0,2}\.ytimg\.com")  # YouTube's image host (i.ytimg.com, i9.ytimg.com ...)
# YouTube's names for the uploader's thumbnail, tried in this order: hqdefault always exists and is 480 px wide (4:3 with
# the 16:9 picture inside); yt-dlp ranks maxresdefault / hq720 first, but older or SD videos do not have them
THUMB_PREFER = ("hqdefault", "hq720", "sddefault", "maxresdefault", "mqdefault")


def thumb_url_ok(url) -> bool:
    """A thumbnail URL we may download: https on YouTube's image host only (no user-info / port tricks)."""
    if not isinstance(url, str) or len(url) > 2000 or re.search(r"[\s\x00-\x1f\\]", url):
        return False
    p = urlparse(url)
    try:
        port = p.port
    except ValueError:
        return False
    return (p.scheme == "https" and bool(THUMB_HOST_RE.fullmatch(p.hostname or "")) and not p.username
            and not p.password and port in (None, 443))


def thumbnail_urls(info: dict) -> list[str]:
    """The thumbnail URLs yt-dlp reported for a video (only thumb_url_ok ones, no duplicates) in the order they are
    tried: THUMB_PREFER names first, otherwise yt-dlp's preference ("thumbnail", then "thumbnails" from the end)."""
    cand = [info.get("thumbnail")]
    if isinstance(info.get("thumbnails"), list):
        cand += [t.get("url") for t in reversed(info["thumbnails"]) if isinstance(t, dict)]
    out: list[str] = []
    for u in cand:
        if thumb_url_ok(u) and u not in out:
            out.append(u)

    def rank(u: str) -> int:
        name = urlparse(u).path.rsplit("/", 1)[-1].split(".", 1)[0]
        return THUMB_PREFER.index(name) if name in THUMB_PREFER else len(THUMB_PREFER)

    return sorted(out, key=rank)  # stable: yt-dlp's order (webp before jpg) within one name


def http_get_thumb(url: str) -> bytes:
    """GET one thumbnail image (redirects only to the same image host, at most THUMB_FETCH_MAX bytes)."""
    import urllib.request

    class Redirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return super().redirect_request(req, fp, code, msg, headers, newurl) if thumb_url_ok(newurl) else None

    rq = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "image/*"})
    with urllib.request.build_opener(Redirect).open(rq, timeout=15) as r:
        data = r.read(THUMB_FETCH_MAX + 1)
    if len(data) > THUMB_FETCH_MAX:
        raise ValueError("縮圖檔太大")
    return data


def make_thumb(data: bytes, dest: Path):
    """Image bytes (JPEG / WebP / PNG) -> dest: a 16:9 centre crop (YouTube's 4:3 sizes carry black bars above and
    below the picture), long side <= THUMB_MAX, re-encoded as a plain JPEG (only pixels reach the library)."""
    import io

    from PIL import Image

    with Image.open(io.BytesIO(data), formats=["JPEG", "WEBP", "PNG"]) as src:
        w, h = src.size
        if w < 16 or h < 16 or w * h > 4096 * 4096:
            raise ValueError(f"縮圖尺寸不合理：{w}x{h}")
        img = src.convert("RGB")  # first frame of an animated WebP
    if w * 9 > h * 16:
        nw = round(h * 16 / 9)
        img = img.crop(((w - nw) // 2, 0, (w - nw) // 2 + nw, h))
    else:
        nh = round(w * 9 / 16)
        img = img.crop((0, (h - nh) // 2, w, (h - nh) // 2 + nh))
    img.thumbnail((THUMB_MAX, THUMB_MAX), Image.Resampling.LANCZOS)
    tmp = dest.with_name(f".{dest.name}.{secrets.token_hex(4)}.tmp")  # a download and a ?fetch=1 may race
    try:
        img.save(tmp, "JPEG", quality=85, optimize=True)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


def save_thumbnail(d: Path, info: dict) -> bool:
    """Best effort: d/thumb.jpg from the first of yt-dlp's thumbnail URLs that works. Never raises (nothing depends
    on the picture); False = no thumbnail (details in the server log)."""
    urls = thumbnail_urls(info)
    for url in urls[:THUMB_TRIES]:
        try:
            make_thumb(http_get_thumb(url), d / THUMB_NAME)
            return True
        except Exception as e:  # noqa: BLE001 - 404 for a size that does not exist, offline, not an image ...
            server_log(f"thumbnail of {d.name} from {url}: {e!r}")
    if not urls:
        server_log(f"thumbnail of {d.name}: yt-dlp reported no i.ytimg.com URL")
    return False


def download_job(url: str):
    def fn(job):
        import yt_dlp

        def hook(d):
            if d.get("status") == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                if total:
                    job["progress"] = 0.9 * min(1.0, d.get("downloaded_bytes", 0) / total)
            elif d.get("status") == "finished":
                job["progress"] = 0.9
                job_log(job, "下載完成，轉成 mp3 …")

        opts = dict(ydl_opts(job),
                    format="bestaudio/best",
                    # yt-dlp fills in the (already validated) video id; one folder per video
                    outtmpl={"default": str(LIBRARY / "%(id)s" / "%(id)s.%(ext)s")},
                    ffmpeg_location=ffmpeg_exe(),
                    progress_hooks=[hook],
                    postprocessors=[{"key": "FFmpegExtractAudio", "preferredcodec": "mp3",
                                     "preferredquality": "192"}],
                    keepvideo=False, overwrites=True)
        info = None
        for attempt in (1, 2):
            # One YoutubeDL instance for extract + download: the signed stream URLs are tied to it.
            with yt_dlp.YoutubeDL(opts) as ydl:
                job_log(job, f"讀取影片資訊：{url}")
                info = ydl.extract_info(url, download=False)
                problem = video_problem(info)  # playlist / live / too long / too big
                if problem:
                    raise ValueError(problem)
                vid = info["id"]
                if not SLUG_RE.match(vid):
                    raise ValueError(f"無法使用的影片 id：{vid!r}")
                job["slug"] = vid
                out = LIBRARY / vid
                mp3 = out / f"{vid}.mp3"
                job_log(job, f"{info.get('title')}（{info.get('duration')} 秒）")
                if mp3.exists() and mp3.stat().st_size > 0:
                    job_log(job, "已在曲庫中，略過下載")
                    break
                out.mkdir(parents=True, exist_ok=True)
                try:
                    ydl.process_ie_result(info, download=True)
                    break
                except yt_dlp.utils.DownloadError as e:
                    if attempt == 2 or "403" not in str(e):
                        raise
                    job_log(job, "HTTP 403，重新取得串流網址再試一次 …")
                    job["progress"] = 0.0
        if not mp3.exists():
            raise JobError("找不到轉出的 mp3（ffmpeg 轉檔失敗，或檔案超過大小上限？）")
        meta = {"slug": vid, "title": info.get("title") or vid, "url": info.get("webpage_url") or url,
                "video_id": vid, "duration": info.get("duration"), "uploader": info.get("uploader"),
                "downloaded_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                "description": info.get("description") or "",
                "thumbnail": (thumbnail_urls(info) or [None])[0]}
        old = read_meta(out)
        if old.get("downloaded_at") and mp3.exists():
            meta["downloaded_at"] = old["downloaded_at"]
        write_meta(out, meta)
        if not (out / THUMB_NAME).is_file() and not save_thumbnail(out, info):
            job_log(job, "沒有取得影片縮圖（不影響使用）")
        job_log(job, f"完成：library/{vid}/{vid}.mp3")

    return fn


# ------------------------------------------------------------------ local files (mp3 / mp4 ...)

def upload_name(raw) -> str:
    """The file name sent in X-Filename (percent-encoded UTF-8) -> a plain base name (only shown and used for
    the title / extension; the stored file is always library/<slug>/<slug>.mp3)."""
    name = unquote(raw or "", errors="replace")
    name = re.split(r"[\\/]", name)[-1]
    name = re.sub(r"[\x00-\x1f\x7f<>:\"|?*]", "", name).strip().strip(".")
    if len(name) > 200:
        stem, dot, ext = name.rpartition(".")
        name = (stem[:190] + dot + ext[-9:]) if dot else name[:200]
    return name


def write_meta(d: Path, meta: dict):
    """meta.json: atomic, stamped with its schema version (karastrum/migrate.py). A meta.json written by a
    newer KaraStrum is never rewritten: 409 with a message for the user."""
    try:
        migrate.write_json("meta", d / "meta.json", meta)
    except migrate.NewerSchema:
        raise HttpError(409, migrate.NEWER_SONG_MESSAGE) from None


def check_writable(d: Path, slug: str):
    """Downgrade protection: a song whose meta.json / timeline.json a newer KaraStrum wrote is read-only."""
    if migrate.song_is_newer(d, slug):
        raise HttpError(409, migrate.NEWER_SONG_MESSAGE)


def identify_song(slug: str, query: str | None = None, log=None) -> dict:
    """Search YouTube for the original of a local file; the result is kept in meta.json "youtube_match"."""
    from karastrum import identify

    d = song_dir(slug)
    meta = read_meta(d)
    res = identify.identify(d / f"{slug}.mp3", meta, query=query, log=log or server_log)
    meta = read_meta(d)  # re-read: the search took a while
    meta["youtube_match"] = res
    write_meta(d, meta)
    return res


def import_job(slug: str, src: Path, filename: str):
    """Background part of POST /api/upload: probe, convert to mp3, write meta.json, then look for the
    YouTube original (best effort: offline or nothing found just leaves the local file to analyse)."""
    def fn(job):
        from karastrum import media_import as MI

        d = LIBRARY / slug
        mp3 = d / f"{slug}.mp3"
        try:
            if mp3.exists() and mp3.stat().st_size > 0 and read_meta(d).get("source") == "local":
                job_log(job, "這個檔案已經在曲庫中，略過轉檔")
            else:
                ff = ffmpeg_exe()
                job["progress"] = 0.05
                job_log(job, f"讀取檔案：{filename}")
                info = MI.probe(src, ff)
                if not info["has_audio"]:
                    raise JobError("這個檔案裡沒有聲音")
                dur = info["duration"]
                if dur is not None and dur > LIMITS["max_duration"]:
                    raise JobError(f"檔案太長（{_fmt_dur(dur)}）；上限是 {_fmt_dur(LIMITS['max_duration'])}"
                                   "（啟動伺服器時可用 --max-duration 調整）")
                job["progress"] = 0.15
                job_log(job, "轉成 mp3 …" if src.suffix.lower() != ".mp3" else "整理 mp3（不重新壓縮）…")
                d.mkdir(parents=True, exist_ok=True)
                MI.to_mp3(src, mp3, ff, log=lambda m: job_log(job, m))
                dur = MI.probe(mp3, ff).get("duration") or dur
                tags = info["tags"]
                title, artist = MI.title_from(tags, filename)
                meta = {"slug": slug, "title": title, "url": None, "video_id": None, "duration": dur,
                        "uploader": artist, "source": "local", "filename": filename,
                        "downloaded_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                        "description": tags.get("lyrics", "")}
                if tags.get("title"):
                    meta["tag_title"] = tags["title"]
                if tags.get("artist"):
                    meta["tag_artist"] = tags["artist"]
                write_meta(d, meta)
                job_log(job, f"完成：{title}（{_fmt_dur(dur) if dur else '?'}）" +
                        ("；檔案內嵌歌詞，可在步驟 2「帶入」" if tags.get("lyrics") else ""))
        finally:
            src.unlink(missing_ok=True)
        job["slug"] = slug
        job["progress"] = 0.8
        job_log(job, "在 YouTube 找原曲 …")
        try:
            res = identify_song(slug, log=lambda m: job_log(job, m))
            n = len(res["candidates"])
            job_log(job, f"找到 {n} 個可能的版本（搜尋「{res['query']}」）" if n else
                    f"YouTube 上沒有找到（搜尋「{res['query']}」）；直接用你的檔案繼續即可")
        except Exception as e:  # noqa: BLE001 - offline / yt-dlp problems must not fail the import
            server_log(f"identify {slug}: {e!r}")
            job_log(job, f"沒辦法搜尋 YouTube（{public_error(e)}）；直接用你的檔案繼續即可")

    return fn


# ------------------------------------------------------------------ analysis

STAGES = [("[A1]", 0.05), ("[A2]", 0.35), ("[A4]", 0.45), ("[A3]", 0.85), ("[A5]", 0.90), ("done:", 0.98)]
# lines analyze.py / tools/prepare_lyrics.py print when they cleaned and ordered raw lyrics (no [Section]
# headers) with the ASR: "sung order: Verse 1 → Chorus → ..." and "not heard in the recording (dropped): a | b"
SUNG_ORDER_RE = re.compile(r"sung order:\s*(.*)")
DROPPED_RE = re.compile(r"not heard.*?\(dropped\):\s*(.*)")
# analyze.py tries the optional backends first (madmom, Chordino via vamp, autochord: not in requirements.txt nor in
# the installer) and logs "... unavailable: ModuleNotFoundError ..." before using the built-in one. In the job log
# that reads like a failure on every analysis; show what it means instead (the original line goes to the server log)
OPTIONAL_BACKEND_RE = re.compile(r"(beat|chord) backend (\w+) unavailable: ModuleNotFoundError: No module named '([\w.]+)'")
# analyze.py's lines when the htdemucs_6s separation (A3 chord stems, A5 strum) fails; with the model not downloaded
# yet that is a failed download (offline): analyze_job shows one plain sentence instead of e.g. a urllib error
STEMS6_FAILED_RE = re.compile(r"(htdemucs_6s separation failed|strum analysis failed): ")
# ... and the downloaders' own noise meanwhile (server log only): huggingface_hub's retry warnings, hf_xet's hint,
# torch.hub's line when demucs falls back to Meta's server after Hugging Face failed
DOWNLOAD_NOISE_RE = re.compile(r"thrown while requesting \w+ https?://huggingface\.co/|^Retrying in \d+s \[Retry \d+/\d+\]"
                               r"|hf_xet|Xet Storage|^Downloading: \"https://dl\.fbaipublicfiles\.com/")


def arranged_result(job: dict, line: str) -> bool:
    """Keep the "sung order" / "dropped" lines in job["result"] = {"arranged": True, "sung_order": str,
    "dropped": [str]}. True if the line was one of them."""
    m = SUNG_ORDER_RE.match(line)
    d = None if m else DROPPED_RE.match(line)
    if not (m or d):
        return False
    res = job["result"] if isinstance(job.get("result"), dict) else {"arranged": True, "sung_order": "", "dropped": []}
    if m:
        res["sung_order"] = m.group(1).strip()
    else:
        res["dropped"] = [t.strip() for t in d.group(1).split(" | ") if t.strip()]
    job["result"] = res
    return True


def run_proc(job: dict, cmd: list, on_line) -> int:
    """Run a Python helper as a child process (so GPU memory is freed when it ends), streaming
    its output lines (tqdm \r-bars split) to on_line(line). Returns the exit code.
    Python tracebacks (absolute paths, source lines) go to the server log only; the job log gets
    the final "SomeError: message" line."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                            bufsize=1, **kw)
    job["pid"] = proc.pid
    in_tb = False
    for line in proc.stdout:
        for part in line.split("\r"):  # tqdm bars
            if not part.strip():
                continue
            if part.startswith("Traceback (most recent call last)"):
                in_tb = True
            if in_tb:
                server_log(f"[job {job['id']}] {part.rstrip()}")
                if part.startswith("Traceback") or part[:1] in (" ", "\t"):
                    continue  # frames + source lines
                in_tb = False  # the exception line itself is shown (paths redacted by job_log)
                job_log(job, "（Python 錯誤；完整 traceback 已寫入伺服器記錄）")
            on_line(part.strip())
    return proc.wait()


def save_lyrics(d: Path, slug: str, lyrics: str) -> bool:
    """/api/analyze: write <slug>.lyrics.txt unless it already holds this text (line endings and surrounding
    whitespace aside). An unchanged file keeps its time, so analyze.py's align.json (cached when newer than the
    lyrics) still holds and A4 is not run again, e.g. when only the strum switch changed; the original kept next
    to it (<slug>.lyrics.raw.txt: analyze.py arranged these lyrics) still describes it. Returns True if written."""
    text = lyrics.replace("\r\n", "\n").replace("\r", "\n").strip() + "\n"
    p = d / f"{slug}.lyrics.txt"
    try:
        old = p.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        old = None
    if old is not None and old.replace("\r\n", "\n").replace("\r", "\n").strip() + "\n" == text:
        return False
    p.write_text(text, encoding="utf-8")
    # analyze.py writes a new one if it rewrites these lyrics; an old one would describe other text
    (d / f"{slug}.lyrics.raw.txt").unlink(missing_ok=True)
    return True


def body_strum(body: dict) -> bool:
    """The "strum" switch of an analyze request: true / false, missing = false (the page's default)."""
    strum = body.get("strum", False)
    if not isinstance(strum, bool):
        raise ValueError("strum 必須是 true 或 false")
    return strum


def analyze_job(slug: str, title: str | None, lang: str = "auto", strum: bool = False):
    def fn(job):
        d = LIBRARY / slug
        # --strum-analysis always explicit: the server never depends on analyze.py's default
        cmd = [sys.executable, "-u", str(ANALYZE), str(d / f"{slug}.mp3"), str(d / f"{slug}.lyrics.txt"),
               "--out-dir", str(d), f"--lang={lang}", f"--strum-analysis={'on' if strum else 'off'}"]
        if title:
            cmd.append(f"--title={title}")  # "--title", "-x" would make argparse read "-x" as an option
        asr = paths.load_settings().get("asr_model") if paths.is_installed() else None
        if asr in SETUP.ASR_MODELS:  # installed version: the Whisper size chosen in setup.html
            cmd.append(f"--asr-model={asr}")
        job_log(job, "執行 analyze.py …")
        # htdemucs_6s is optional in the installer's setup: the first strum analysis downloads it (demucs, from
        # Hugging Face into the model cache); offline, the strum part is skipped and the rest finishes
        m6 = SETUP.strum_model_missing() if strum else None
        if m6:
            job_log(job, f"第一次需要下載吉他分軌模型（約 {m6['size'] / 2**20:.0f} MB），之後就不用再下載")
        said = {"6s": False}

        def on_line(part):
            m = OPTIONAL_BACKEND_RE.search(part)
            if m:
                server_log(f"[job {job['id']}] {part}")
                part = f"（選用的 {m.group(3)} 沒有安裝，{'節拍' if m.group(1) == 'beat' else '和弦'}改用其他方法；這不是錯誤）"
            elif m6 and DOWNLOAD_NOISE_RE.search(part):
                server_log(f"[job {job['id']}] {part}")
                return  # retries / fallbacks while downloading the model: the outcome is said below (or not needed)
            elif m6 and STEMS6_FAILED_RE.match(part):
                server_log(f"[job {job['id']}] {part}")
                if SETUP.strum_model_missing() is None:
                    job_log(job, part)  # downloaded after all: some other error, shown as it is
                elif not said["6s"]:  # the download failed (A3 and A5 both try: say it once)
                    said["6s"] = True
                    job_log(job, "沒辦法下載吉他分軌模型（請確認網路連線）：這次先不做刷法分析，和弦改用一般方式，"
                                 "其餘照常完成；連上網路後再分析一次即可")
                return
            job_log(job, part)
            arranged_result(job, part)  # raw lyrics were cleaned / ordered and <slug>.lyrics.txt rewritten
            for tag, p in STAGES:
                if part.startswith(tag):
                    job["progress"] = max(job["progress"], p)

        rc = run_proc(job, cmd, on_line)
        if rc != 0:
            raise JobError(f"analyze.py 結束碼 {rc}")
        if not (d / f"{slug}.timeline.json").exists():
            raise JobError("analyze.py 沒有產生 timeline.json")
        # a fresh analysis replaced any uploaded timeline: its backup no longer means "the analysis"
        (d / f"{slug}.timeline.orig.json").unlink(missing_ok=True)

    return fn


PREPARE = ROOT / "tools" / "prepare_lyrics.py"


def lyrics_prep_job(slug: str, raw: str, lang: str = "auto", title: str | None = None):
    def fn(job):
        d = LIBRARY / slug
        work = d / f"{slug}_work"  # same work dir as analyze.py: stems + asr.json are shared
        work.mkdir(parents=True, exist_ok=True)
        raw_p, out_p = work / f"_prep_{job['id']}.raw.txt", work / f"_prep_{job['id']}.out.txt"
        raw_p.write_text(raw, encoding="utf-8")
        cmd = [sys.executable, "-u", str(PREPARE), str(d / f"{slug}.mp3"), str(raw_p), "-o", str(out_p),
               "--work-dir", str(work), f"--lang={lang}"]
        if title:
            cmd.append(f"--title={title}")  # "=" form: a title starting with "-" is not read as an option
        asr = paths.load_settings().get("asr_model") if paths.is_installed() else None
        if asr in SETUP.ASR_MODELS:  # installed version: the same Whisper size as analyze_job (shared asr.json)
            cmd.append(f"--asr-model={asr}")
        job["progress"] = 0.02
        which = "自動判斷語言" if lang == "auto" else languages.name(lang)
        job_log(job, f"整理歌詞（{which}）：擷取歌詞行，並用語音辨識排出實際演唱順序 …")
        st = {"stage": "sep", "done": False}

        def on_line(line):
            if st["done"]:  # the script echoes the result text after "sung order"; keep the log short
                if line.startswith("->") or DROPPED_RE.match(line):
                    job_log(job, line)
                return
            job_log(job, line)
            if line.startswith("sung order:") or "sung order:" in line[:20]:
                job["progress"] = max(job["progress"], 0.97)
            elif line.startswith("not heard in the recording"):
                job["progress"] = max(job["progress"], 0.97)
            elif line.startswith("->"):  # the result file was written: the rest of the output is the text itself
                st["done"] = True
            elif "lyric lines" in line or "stanza(s)" in line:  # "N lyric lines (zh) after cleaning"
                job["progress"] = max(job["progress"], 0.03)
            elif "[cache] vocals" in line:
                st["stage"] = "asr"
                job["progress"] = max(job["progress"], 0.40)
            elif "[cache] asr" in line:
                st["stage"] = "match"
                job["progress"] = max(job["progress"], 0.85)
            elif line.startswith("stanza "):
                st["stage"] = "match"
                job["progress"] = min(0.96, max(job["progress"], 0.85) + 0.02)
            elif st["stage"] == "sep":
                m = re.search(r"(\d{1,3})%\|", line)  # demucs tqdm bar
                if m:
                    job["progress"] = max(job["progress"], 0.40 * min(100, int(m.group(1))) / 100)
                    if int(m.group(1)) >= 100:
                        st["stage"] = "asr"
            elif st["stage"] == "asr":  # no fine-grained ASR progress: creep towards 85 %
                job["progress"] = max(job["progress"], min(0.84, max(job["progress"], 0.42) + 0.01))

        try:
            rc = run_proc(job, cmd, on_line)
            if rc != 0:
                raise JobError(f"prepare_lyrics.py 結束碼 {rc}")
            text = out_p.read_text(encoding="utf-8") if out_p.exists() else ""
        finally:
            raw_p.unlink(missing_ok=True)
            out_p.unlink(missing_ok=True)
        if not text.strip():
            raise JobError("整理結果是空的")
        job["result"] = text.replace("\r\n", "\n").strip() + "\n"
        n = sum(1 for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("["))
        job_log(job, f"完成：{n} 行歌詞（尚未存檔，請檢查後再按「分析」）")

    return fn


# ------------------------------------------------------------------ export (formats: karastrum/exporters/)

EXPORT_SEM = threading.Semaphore(2)  # export jobs (PDF, video, ZIP ...) running at the same time


def export_job(song, exp=None, opts=None, items=None):
    """Background export of one format (exp + opts) or a ZIP (items); the file stays in the song's
    export cache and is served by GET /api/jobs/<id>/file."""
    def fn(job):
        def progress(p):
            job["progress"] = max(float(job["progress"]), min(0.99, float(p)))

        ctx = EXP.ExportContext(on_progress=progress, on_log=lambda line: job_log(job, line),
                                is_cancelled=lambda: bool(job.get("cancel")), work_dir=song.cache_dir)
        if items is not None:
            job_log(job, f"打包 {len(items)} 個檔案 …")
            out = EXP.export_zip(song, items, ctx)
        else:
            job_log(job, f"產生 {exp.group_label} {exp.label} …")
            out = EXP.export_to_file(exp, song, opts, ctx)
        job["_file"], job["_mime"] = out.path, out.mime
        job["result"] = {"url": f"/api/jobs/{job['id']}/file", "filename": out.filename, "size": out.size}
        job_log(job, f"完成：{out.filename}")

    return fn


# Strum fields / sections of a timeline that is stored (the player's 存回曲庫, the export page's upload): every value
# the pages read must follow docs/strum.md; markup in a pattern, an unknown source, a string for a number... is refused
STRUM_PAT_RE = re.compile(r"[DUXBdubx-]{1,64}")
STRUM_GRIDS = (8, 12, 16)
STRUM_ENUMS = {"source": ("auto", "preset"), "level": ("high", "medium", "low"), "style": ("strum", "arpeggio", "mixed", "none"),
               "reason": ("no_guitar", "no_bars", "no_strokes", "low_confidence", "arpeggio", "error")}
STRUM_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}")  # strum_analysis.error / backend names; event kinds (lower case)


def strum_problems(tl: dict) -> list[str]:
    """Where the strum fields / sections of `tl` break docs/strum.md ([] = fine). Analysis output and what the
    player writes (its checkStrum() cleans every field on load) always pass."""
    out = []
    num = lambda v, lo=0.0, hi=1.0: isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi  # noqa: E731
    pat = lambda v: isinstance(v, str) and STRUM_PAT_RE.fullmatch(v) is not None  # noqa: E731
    word = lambda v: isinstance(v, str) and STRUM_WORD_RE.fullmatch(v) is not None  # noqa: E731

    def enums(d, where, *keys):
        out.extend(f"{where}.{k}" for k in keys if d.get(k) is not None and d[k] not in STRUM_ENUMS[k])

    sa = tl.get("strum_analysis")
    if sa is not None:
        if not isinstance(sa, dict):
            out.append("strum_analysis")
        else:
            if sa.get("source") not in ("guitar_stem", "none"):
                out.append("strum_analysis.source")
            if sa.get("reason") not in (None, "no_guitar", "error"):
                out.append("strum_analysis.reason")
            if "grid" in sa and sa["grid"] not in STRUM_GRIDS:
                out.append("strum_analysis.grid")
            out.extend(f"strum_analysis.{k}" for k in ("swing", "guitar_presence", "guitar_share", "guitar_activity")
                       if k in sa and not num(sa[k]))
            out.extend(f"strum_analysis.{k}" for k in ("error", "backend", "pattern_backend", "separation")
                       if sa.get(k) is not None and not word(sa[k]))
    secs = tl.get("sections")
    if secs is not None and (not isinstance(secs, list) or len(secs) > 2000):
        out.append("sections")
        secs = []
    for i, s in enumerate(secs or []):
        w = f"sections[{i}]"
        if not isinstance(s, dict):
            out.append(w)
            continue
        out.extend(f"{w}.{k}" for k in ("name", "label") if s.get(k) is not None and not (isinstance(s[k], str) and len(s[k]) <= 200))
        out.extend(f"{w}.{k}" for k in ("start", "end") if k in s and not num(s[k], -1.0, 1e6))
        st = s.get("strum")
        if st is not None:
            if not isinstance(st, dict) or not pat(st.get("pattern")) or st.get("grid") not in STRUM_GRIDS:
                out.append(f"{w}.strum")
            else:
                enums(st, f"{w}.strum", "source", "level", "style", "reason")
                if st.get("detected") is not None and not pat(st["detected"]):
                    out.append(f"{w}.strum.detected")
                if st.get("detected_grid") is not None and st["detected_grid"] not in STRUM_GRIDS:
                    out.append(f"{w}.strum.detected_grid")
                out.extend(f"{w}.strum.{k}" for k in ("confidence", "swing") if k in st and not num(st[k]))
                if "bars_used" in st and not (isinstance(st["bars_used"], int) and not isinstance(st["bars_used"], bool) and st["bars_used"] >= 0):
                    out.append(f"{w}.strum.bars_used")
        u = s.get("strum_user")
        if u is not None and not (pat(u) or isinstance(u, dict) and pat(u.get("pattern")) and u.get("grid") in (None,) + STRUM_GRIDS):
            out.append(f"{w}.strum_user")
    for i, b in enumerate(tl.get("bars") or []):
        st = b.get("strum") if isinstance(b, dict) else None
        if st is None:
            continue
        w = f"bars[{i}].strum"
        if not isinstance(st, dict) or st.get("grid") not in STRUM_GRIDS:
            out.append(w)
            continue
        enums(st, w, "style")
        if st.get("pattern") not in (None, "") and not pat(st["pattern"]):
            out.append(f"{w}.pattern")
        if "conf" in st and not num(st["conf"]):
            out.append(f"{w}.conf")
        ev = st.get("events")
        if ev is not None and (not isinstance(ev, list) or len(ev) > 256 or any(
                not isinstance(e, dict) or not num(e.get("t"), -1.0, 1e6) or e.get("dir") not in (None, "D", "U")
                or not (isinstance(e.get("slot"), int) and not isinstance(e.get("slot"), bool) and 0 <= e["slot"] < 256)
                or (e.get("kind") is not None and not (word(e["kind"]) and e["kind"].islower()))
                or any(k in e and not num(e[k]) for k in ("conf", "vel")) for e in ev)):
            out.append(f"{w}.events")
        if len(out) > 20:
            break
    return out


def set_timeline(slug: str, body: dict) -> dict:
    """POST /api/song/<slug>/timeline: use a corrected timeline.json (the player's 存回曲庫 or an upload on the
    export page; the analysis result is kept as <slug>.timeline.orig.json, once), or {"restore": true} to go back to it."""
    d = song_dir(slug)
    if not (d / f"{slug}.mp3").exists():
        raise HttpError(404, "曲庫中沒有這首歌")
    if job_busy(slug, ("analyze",)):
        raise HttpError(409, "這首歌正在分析中，請等分析完成")
    check_writable(d, slug)
    tl_p, orig = d / f"{slug}.timeline.json", d / f"{slug}.timeline.orig.json"
    if body.get("restore") is True:
        if not orig.is_file():
            raise ValueError("沒有可還原的分析結果")
        os.replace(orig, tl_p)
        os.utime(tl_p, None)  # newer than any cached compare report / export
    else:
        if not tl_p.is_file():
            raise HttpError(409, "這首歌還沒分析；請先在工作區分析，再換上修正過的 timeline.json")
        tl = EXP.validate_timeline(body.get("timeline"))
        probs = strum_problems(tl)
        if probs:
            raise ValueError("timeline.json 的刷法／段落欄位不對（見 docs/strum.md）：" + "、".join(probs[:5])
                             + ("…" if len(probs) > 5 else ""))
        dur = read_meta(d).get("duration")
        if isinstance(dur, (int, float)) and dur > 0 and abs(dur - tl["duration"]) > max(15.0, 0.1 * dur):
            raise ValueError(f"這個 timeline.json 的長度（{_fmt_dur(tl['duration'])}）和這首歌（{_fmt_dur(dur)}）"
                             "差太多，可能是別首歌的")
        if not orig.exists():
            shutil.copy2(tl_p, orig)
        tmp = d / f".{slug}.timeline.upload.tmp"
        tmp.write_text(json.dumps(tl, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, tl_p)
    (d / f"{slug}.compare.json").unlink(missing_ok=True)
    return EXP.song_json(EXP.load_song(LIBRARY, slug))


def set_title(slug: str, body: dict) -> dict:
    """POST /api/song/<slug>/title: the title used by exports (file names, headers); "" = video title."""
    d = song_dir(slug)
    if not (d / f"{slug}.mp3").exists():
        raise HttpError(404, "曲庫中沒有這首歌")
    check_writable(d, slug)
    t = body.get("title")
    if not isinstance(t, str):
        raise ValueError("請輸入歌名")
    t = EXP.clean_title(t)
    meta = read_meta(d)
    if t and t != EXP.clean_text(meta.get("title") or "", 300):
        meta["display_title"] = t
    else:
        meta.pop("display_title", None)
    write_meta(d, meta)
    return EXP.song_json(EXP.load_song(LIBRARY, slug))


def job_busy(slug: str, kinds=("analyze", "lyrics")) -> bool:
    with JOBS_LOCK:
        return any(j["kind"] in kinds and j["slug"] == slug and j["status"] in ("queued", "running")
                   for j in JOBS.values())


def body_lang(body: dict) -> str:
    """The "lang" of an analyze / lyrics request: "auto" (default) or a code of karastrum/languages.py."""
    lang = body.get("lang", "auto")
    if lang in (None, "", "auto"):  # the page's default (語言：自動判斷); languages.valid() only knows real codes
        return "auto"
    if not isinstance(lang, str) or not languages.valid(lang):
        raise ValueError("不支援這個語言")
    return lang


def active_jobs(slug: str) -> list[dict]:
    """Queued/running jobs of a song, so a reloaded page can resume showing their progress."""
    with JOBS_LOCK:
        jobs = [j for j in JOBS.values() if j["slug"] == slug and j["status"] in ("queued", "running")]
    return [{"id": j["id"], "kind": j["kind"], "status": j["status"]} for j in jobs]


# ------------------------------------------------------------------ setup (installed version; karastrum/setup_api.py)

SETUP_SEM = threading.Semaphore(1)  # one setup / yt-dlp update at a time
CONTROL = {"token": None, "server": None}  # launcher.pyw's token for POST /api/quit (installed version only)


def setup_job(fn_name: str, plan: dict | None = None):
    """Background job around setup_api.run_install / check_job / update_ytdlp: SetupError -> its message,
    Cancelled -> "已取消"; the full pip output and the self-check's tracebacks are in logs/setup.log."""
    def fn(job):
        ctx = SETUP.Ctx(log=lambda line: job_log(job, line),
                        progress=lambda p: job.__setitem__("progress", max(float(job["progress"]), min(0.999, p))),
                        cancelled=lambda: bool(job.get("cancel")),
                        step=lambda info: job.__setitem__("result", info))  # shown while running
        try:
            run = {"install": lambda: SETUP.run_install(plan, ctx), "check": lambda: SETUP.check_job(ctx),
                   "ytdlp": lambda: SETUP.update_ytdlp(ctx)}[fn_name]
            job["result"] = run()
        except SETUP.Cancelled:
            raise EXP.ExportCancelled() from None
        except SETUP.SetupError as e:
            raise JobError(str(e)) from None

    return fn


def setup_status() -> dict:
    st = SETUP.status()
    with JOBS_LOCK:
        act = [j for j in JOBS.values() if j["kind"] in ("setup", "ytdlp") and j["status"] in ("queued", "running")]
        st["busy"] = any(j["status"] in ("queued", "running")
                         and j["kind"] in ("analyze", "lyrics", "download", "import", "export") for j in JOBS.values())
    st["job"] = {"id": act[0]["id"], "kind": act[0]["kind"]} if act else None
    return st


def quit_server():
    """POST /api/quit: stop the child processes of running jobs (by PID), then the server."""
    with JOBS_LOCK:
        pids = [j["pid"] for j in JOBS.values() if j.get("pid") and j["status"] in ("queued", "running")]
        for j in JOBS.values():
            j["cancel"] = True
    for pid in pids:
        SETUP.kill_tree(pid)
    SETUP.kill_running()
    srv = CONTROL["server"]
    if srv is not None:
        srv.shutdown()


# ------------------------------------------------------------------ library

def song_dir(slug) -> Path:
    if not isinstance(slug, str) or not SLUG_RE.match(slug):
        raise ValueError("slug 不合法")
    return LIBRARY / slug


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def cached_compare(d: Path, slug: str):
    """The cached compare report if it is newer than both inputs, else None."""
    c = d / f"{slug}.compare.json"
    t = _mtime(c)
    if not t or t < _mtime(d / f"{slug}.timeline.json") or t < _mtime(d / f"{slug}.reference.json"):
        return None
    return read_json(c)


def compare_song(slug: str) -> dict | None:
    d = song_dir(slug)
    tl_p, ref_p = d / f"{slug}.timeline.json", d / f"{slug}.reference.json"
    if not tl_p.exists() or not ref_p.exists():
        return None
    rep = cached_compare(d, slug)
    if rep is None:
        from karastrum.compare import compare_timeline

        tl, ref = read_json(tl_p), read_json(ref_p)
        if tl is None or ref is None:
            raise ValueError("timeline.json 或 reference.json 讀取失敗")
        rep = compare_timeline(tl, ref)
        (d / f"{slug}.compare.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    return rep


def accuracy_of(rep, kind: str = "majmin") -> float | None:
    """Headline accuracy: per-beat chord match at major/minor level (the reference vocabulary is
    simpler than ours, so 'exact' is shown as a secondary number)."""
    try:
        return float(rep["beat_accuracy"][kind])
    except (TypeError, KeyError, ValueError):
        return None


def reference_view(d: Path, slug: str) -> dict | None:
    ref = read_json(d / f"{slug}.reference.json")
    if ref is None:
        return None
    from karastrum import reference

    return {"summary": reference.summary(ref), "chart": reference.chart_text(ref)}


META_LOCK = threading.Lock()  # ?fetch=1 re-reads and rewrites meta.json after a slow look-up


def fetch_missing(d: Path, meta: dict, thumb: bool) -> dict:
    """GET /api/song/<slug>?fetch=1: what an older download lacks - the video description (if empty) and, with
    thumb=True, thumb.jpg - from yt-dlp. Returns the updated meta.json; ValueError when there is no YouTube URL."""
    url = meta.get("url")
    if not url:
        if meta.get("source") == "local":
            raise ValueError("本機檔案沒有影片說明，檔案裡也沒有內嵌歌詞；請自己貼上歌詞，"
                             "或在步驟 1 改用找到的 YouTube 原曲")
        raise ValueError("這首歌沒有 YouTube 網址，無法取得影片說明")
    info = fetch_info(validate_url(url))
    with META_LOCK:
        meta = read_meta(d) or meta  # re-read: the look-up took a while (title / language may have changed)
        new = {}
        if not meta.get("description"):
            new["description"] = info.get("description") or ""
        if not meta.get("thumbnail") and thumbnail_urls(info):
            new["thumbnail"] = thumbnail_urls(info)[0]
        if new:
            meta.update(new)
            write_meta(d, meta)
    if thumb and not (d / THUMB_NAME).is_file():
        save_thumbnail(d, info)
    return meta


def thumb_path(d: Path, slug: str) -> str | None:
    """Same-origin URL of library/<slug>/thumb.jpg, None when there is none."""
    return f"/library/{slug}/{THUMB_NAME}" if (d / THUMB_NAME).is_file() else None


_HAS_STRUM: dict[str, tuple] = {}  # timeline path -> ((mtime_ns, size), has strum_analysis)


def timeline_has_strum(p: Path) -> bool:
    """True when the timeline holds a strum analysis (analyze.py --strum-analysis on: "strum_analysis", also when
    it found no guitar). The file is read once per version (mtime + size)."""
    try:
        st = p.stat()
    except OSError:
        return False
    sig = (st.st_mtime_ns, st.st_size)
    hit = _HAS_STRUM.get(str(p))
    if hit and hit[0] == sig:
        return hit[1]
    tl = read_json(p)
    has = isinstance(tl, dict) and "strum_analysis" in tl
    _HAS_STRUM[str(p)] = (sig, has)
    return has


def song_view(slug: str, fetch: bool = False) -> dict | None:
    d = song_dir(slug)
    if not (d / f"{slug}.mp3").exists():
        return None
    m = read_meta(d)
    m["newer_schema"] = migrate.song_is_newer(d, slug)  # saved by a newer KaraStrum: read-only
    err = None
    need_desc = not m.get("description")
    need_thumb = bool(m.get("url")) and not (d / THUMB_NAME).is_file()
    if fetch and (need_desc or need_thumb):
        try:
            m = fetch_missing(d, m, need_thumb)
        except Exception as e:  # noqa: BLE001 - shown to the user (only when the description was asked for)
            if need_desc:
                err = public_error(e)
            server_log(f"?fetch=1 of {slug}: {e!r}")
    out = dict(m)
    out.setdefault("slug", slug)
    out.setdefault("title", slug)
    tl = d / f"{slug}.timeline.json"
    lyr = d / f"{slug}.lyrics.txt"
    out.update({
        "audio": f"/library/{slug}/{slug}.mp3",
        "timeline": f"/library/{slug}/{slug}.timeline.json" if tl.exists() else None,
        "has_strum": timeline_has_strum(tl),  # the last analysis ran with the strum switch on
        "thumb": thumb_path(d, slug),
        "has_lyrics": lyr.exists(),
        "lyrics": lyr.read_text(encoding="utf-8") if lyr.exists() else "",
        # the analysis rewrote the saved lyrics (cleaned + sung order); the pasted original is kept
        "has_raw_lyrics": (d / f"{slug}.lyrics.raw.txt").exists(),
        "description_error": err,
        "has_reference": (d / f"{slug}.reference.json").exists(),
        "jobs": active_jobs(slug),
    })
    rep = cached_compare(d, slug) if tl.exists() else None
    out["accuracy"] = accuracy_of(rep)
    out["accuracy_exact"] = accuracy_of(rep, "exact")
    if out["has_reference"]:
        try:
            out["reference"] = reference_view(d, slug)
        except Exception as e:  # noqa: BLE001 - module missing / bad file: UI just hides the summary
            out["reference"] = None
            out["reference_error"] = public_error(e)
            server_log(f"reference of {slug}: {e!r}")
    return out



def read_meta(d: Path) -> dict:
    """meta.json in the current schema (an older one is migrated in memory; one of a newer KaraStrum is read
    as it is - it stays read-only, see check_writable)."""
    try:
        m = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(m, dict):
        return {}
    try:
        return migrate.upgrade("meta", m)
    except migrate.MigrationError:
        return m


def library_list() -> list[dict]:
    out = []
    if not LIBRARY.is_dir():
        return out
    for d in LIBRARY.iterdir():
        slug = d.name
        if not d.is_dir() or not SLUG_RE.match(slug) or not (d / f"{slug}.mp3").exists():
            continue
        m = read_meta(d)
        tl = d / f"{slug}.timeline.json"
        out.append({
            "slug": slug, "title": m.get("title") or slug, "duration": m.get("duration"),
            "uploader": m.get("uploader"), "url": m.get("url"), "downloaded_at": m.get("downloaded_at"),
            "source": m.get("source") or "youtube",
            "audio": f"/library/{slug}/{slug}.mp3",
            "timeline": f"/library/{slug}/{slug}.timeline.json" if tl.exists() else None,
            "thumb": thumb_path(d, slug),
            "has_lyrics": (d / f"{slug}.lyrics.txt").exists(),
            "has_reference": (d / f"{slug}.reference.json").exists(),
            # saved by a newer KaraStrum (meta.json now, timeline.json as found at start): read-only
            "newer_schema": migrate.is_newer("meta", m) or slug in MIGRATION["summary"]["newer_songs"],
            "_rep": cached_compare(d, slug) if tl.exists() else None,
            "_t": m.get("downloaded_at") or "",
        })
    for e in out:
        r = e.pop("_rep")
        e["accuracy"], e["accuracy_exact"] = accuracy_of(r), accuracy_of(r, "exact")
    out.sort(key=lambda e: e.pop("_t"), reverse=True)
    return out


# ------------------------------------------------------------------ static files

PAGES = ("index.html", "player.html", "show.html", "download.html", "export.html", "setup.html", "about.html")
# third-party files the pages load (docs/licensing.md): exact paths only, no folder prefix / pattern
VENDOR = {"/vendor/signalsmith-stretch/SignalsmithStretch.mjs": "text/javascript; charset=utf-8",
          "/vendor/signalsmith-stretch/LICENSE.txt": "text/plain; charset=utf-8"}
# pages that may compile WebAssembly (the audio pitch shifter in vendor/signalsmith-stretch, docs/transpose-capo.md)
WASM_PAGES = ("player.html", "show.html")
# library files the pages use: audio, analysis result, saved lyrics (download.html reads them back)
LIB_PATH_RE = re.compile(r"/library/([A-Za-z0-9_-]{1,64})/([A-Za-z0-9_-]{1,64})(\.mp3|\.timeline\.json|\.lyrics\.txt)")
# + the library card's picture: exactly library/<slug>/thumb.jpg (no other image, no other name)
LIB_THUMB_RE = re.compile(r"/library/([A-Za-z0-9_-]{1,64})/" + re.escape(THUMB_NAME))
LIB_TYPES = {".mp3": "audio/mpeg", ".json": "application/json; charset=utf-8", ".txt": "text/plain; charset=utf-8",
             ".jpg": "image/jpeg"}


def static_file(url_path: str) -> Path | None:
    """Whitelist of static files: the pages (PAGES), the VENDOR files and library/<slug>/<slug>{.mp3,
    .timeline.json,.lyrics.txt}. Everything else - source, docs, .git / .venv (also as 8.3 short names
    like GIT~1), music_answer, <slug>_work/, meta.json, symlinks, other spellings of the same file - is None."""
    p = unquote(url_path)
    if p == "/":
        p = "/index.html"
    if p[1:] in PAGES:
        return ROOT / p[1:]
    if p in VENDOR:
        want = ROOT / p[1:]
        try:
            real = want.resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        return real if str(real) == str(want) and real.is_file() else None
    m = LIB_PATH_RE.fullmatch(p)
    if m:
        if m.group(1) != m.group(2):
            return None
        name = m.group(1) + m.group(3)
    else:  # + library/<slug>/thumb.jpg, exactly (no other image, no other name)
        m = LIB_THUMB_RE.fullmatch(p)
        if not m:
            return None
        name = THUMB_NAME
    base = LIBRARY.resolve()
    want = base / m.group(1) / name
    try:
        real = want.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    # exact same spelling after resolving: no symlink / junction out of the library, no case aliases
    return real if str(real) == str(want) and real.is_file() else None


_SCRIPT_RE = re.compile(r"<script\b([^>]*)>(.*?)</script\s*>", re.I | re.S)
_CSP_CACHE: dict[str, tuple] = {}
# non-HTML responses (JSON, mp3, text): nothing may run even if a browser renders them directly
CSP_OTHER = ("default-src 'none'; media-src 'self'; img-src 'self'; style-src 'unsafe-inline'; "
             "frame-ancestors 'self'; base-uri 'none'; form-action 'none'")


def page_csp(page: Path) -> str:
    """CSP of a page: its inline <script> blocks are allowed by their sha256 hash, so injected
    markup (onerror=..., javascript: URLs, new <script>) never runs. Recomputed when the file changes."""
    st = page.stat()
    key = (st.st_mtime_ns, st.st_size)
    hit = _CSP_CACHE.get(str(page))
    if hit and hit[0] == key:
        return hit[1]
    hashes = []
    for attrs, body in _SCRIPT_RE.findall(page.read_text(encoding="utf-8")):
        if not re.search(r"\bsrc\s*=", attrs, re.I):
            body = body.replace("\r\n", "\n").replace("\r", "\n")  # what the HTML parser hands to the hash
            hashes.append("'sha256-%s'" % base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode())
    csp = "; ".join([
        "default-src 'self'",
        # 'wasm-unsafe-eval' lets WebAssembly compile (the pitch shifter's AudioWorklet); it does not allow eval()
        "script-src 'self' " + ("'wasm-unsafe-eval' " if page.name in WASM_PAGES else "") + " ".join(hashes),
        "style-src 'self' 'unsafe-inline'",              # style="" attributes are used throughout
        "img-src 'self' data: blob: https://*.ytimg.com",  # YouTube thumbnails in the download preview
        "media-src 'self' blob:",                          # library audio, or a local file (blob:)
        "connect-src 'self'",
        "font-src 'self'",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'none'",
        "frame-ancestors 'self'",
    ])
    _CSP_CACHE[str(page)] = (key, csp)
    return csp


# ------------------------------------------------------------------ HTTP

POST_ROUTES = ("/api/info", "/api/download", "/api/analyze", "/api/lyrics/prepare", "/api/reference", "/api/identify")
# export routes capture any segment; slug / format are then validated (malformed -> 400, see _song / _exporter)
POST_EXPORT_RE = re.compile(r"/api/export/([^/]{1,200})/([^/]{1,200})")
POST_SONG_RE = re.compile(r"/api/song/([A-Za-z0-9_-]{1,64})/(timeline|title)")
POST_CANCEL_RE = re.compile(r"/api/jobs/([0-9a-f]{1,32})/cancel")
POST_SETUP_ROUTES = ("/api/setup/install", "/api/setup/estimate", "/api/setup/update-ytdlp", "/api/setup/open",
                     "/api/setup/check", "/api/about/check-update", "/api/quit",
                     "/api/update/check", "/api/update/dismiss", "/api/update/settings")
GET_EXPORT_RE = re.compile(r"/api/export/([^/]{1,200})(?:/([^/]{1,200})(/preview(?:/file)?)?)?")
FMT_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
LOOPBACK = ("127.0.0.1", "localhost", "::1")


class Handler(BaseHTTPRequestHandler):
    server_version = "KaraStrum/1"
    protocol_version = "HTTP/1.1"
    timeout = LIMITS["timeout"]  # socket timeout: closes idle / half-sent connections (main() sets --timeout)
    _csp = None                  # CSP for the response being sent (page_csp for pages, else CSP_OTHER)
    _body_done = True            # False while a POST body has not been read: the connection must close

    def version_string(self):
        return self.server_version  # no "Python/3.x" in the Server header

    def log_message(self, fmt, *args):
        if not self.server.quiet:
            sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))

    def log_error(self, fmt, *args):
        if not str(fmt).startswith("Request timed out"):  # idle keep-alive connections: normal
            super().log_error(fmt, *args)

    def end_headers(self):
        csp, self._csp = self._csp, None
        self.send_header("Content-Security-Policy", csp or CSP_OTHER)
        if csp:
            self.send_header("Cross-Origin-Opener-Policy", "same-origin")  # pages opened by other sites lose window.opener
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        super().end_headers()

    # ---- helpers
    def _send(self, code, body: bytes, ctype: str, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        if not self._body_done:  # unread request body: do not try to parse it as the next request
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _err(self, code, msg):
        self._json({"error": redact(msg)}, code)

    def _host_ok(self) -> bool:
        """Reject DNS-rebinding style requests: Host must be loopback."""
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
        return host in LOOPBACK

    def _origin_ok(self) -> bool:
        """No Origin (non-browser client, same-origin GET) or exactly this server's origin; another
        port on 127.0.0.1 is a different site and is rejected."""
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        port = self.server.server_address[1]
        ok = {f"http://{h}:{port}" for h in ("127.0.0.1", "localhost", "[::1]")}
        if port == 80:
            ok |= {f"http://{h}" for h in ("127.0.0.1", "localhost", "[::1]")}
        return origin.strip().lower() in ok

    def _same_site(self) -> bool:
        """A request from our own pages (or a typed URL / non-browser client): Origin absent or ours and
        Sec-Fetch-Site same-origin / none / absent. Export reads use it so other sites cannot embed them."""
        return self._origin_ok() and self.headers.get("Sec-Fetch-Site") in (None, "same-origin", "none")

    def _body(self, limit: int = MAX_BODY) -> dict:
        if self.headers.get("Transfer-Encoding"):
            raise HttpError(501, "不支援 Transfer-Encoding；請送 Content-Length")
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":  # exact MIME type: "text/plain; x=application/json" is a CORS-simple request
            raise HttpError(415, "Content-Type 必須是 application/json")
        lens = self.headers.get_all("Content-Length") or []
        if not lens:
            raise HttpError(411, "缺少 Content-Length")
        if len(lens) > 1 or not re.fullmatch(r"[0-9]{1,10}", lens[0].strip()):
            raise HttpError(400, "Content-Length 不正確")
        n = int(lens[0])
        if n > limit:
            raise HttpError(413, "request too large")
        raw = self.rfile.read(n)  # the socket timeout ends a body that never arrives
        self._body_done = True
        if len(raw) != n:
            self.close_connection = True
            raise HttpError(400, "request body 不完整")
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except UnicodeDecodeError:
            raise HttpError(400, "請用 UTF-8 編碼") from None
        except ValueError:
            raise HttpError(400, "JSON 格式不正確") from None
        if not isinstance(data, dict):
            raise HttpError(400, "JSON object expected")
        return data

    def _guard(self, fn):
        """Run a verb: HttpError -> its status; anything unexpected -> generic 500, traceback in the log."""
        try:
            fn()
        except HttpError as e:
            self._err(e.code, str(e))
        except (ConnectionError, TimeoutError):
            raise  # client went away / stalled: nothing to answer
        except Exception:  # noqa: BLE001
            server_log(f"{self.command} {self.path[:200]} failed:\n{traceback.format_exc()}")
            self._err(500, GENERIC_ERROR)

    # ---- verbs
    def do_GET(self):
        self._body_done = True
        if self.headers.get("Transfer-Encoding") or (self.headers.get("Content-Length") or "0").strip() != "0":
            self.close_connection = True  # a GET with a body: never parse that body as the next request
        self._guard(self._get)

    do_HEAD = do_GET

    def do_POST(self):
        self._body_done = False
        self._guard(self._post)

    def _target(self) -> tuple[str, str]:
        """(path, query) of the request target, split by hand: urlparse would read "//x/..." as a host."""
        path, _, query = self.path.split("#", 1)[0].partition("?")
        return path, query

    def _get(self):
        if not self._host_ok():
            raise HttpError(403, "forbidden host")
        path, query = self._target()
        if path == "/api/library":
            return self._json(library_list())
        if path == "/api/languages":
            return self._json(languages.choices())
        if path == "/api/limits":  # the home page checks a local file against these before uploading it
            return self._json({"max_upload": LIMITS["max_upload"], "max_duration": LIMITS["max_duration"]})
        m = re.fullmatch(r"/api/song/([A-Za-z0-9_-]{1,64})", path)
        if m:
            fetch = parse_qs(query).get("fetch") == ["1"]
            # ?fetch=1 goes online and writes meta.json: only from our own pages (or a typed URL)
            if fetch and (not self._origin_ok()
                          or self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none")):
                raise HttpError(403, "forbidden origin")
            v = song_view(m.group(1), fetch=fetch)
            return self._json(v) if v else self._err(404, "曲庫中沒有這首歌")
        m = re.fullmatch(r"/api/compare/([A-Za-z0-9_-]{1,64})", path)
        if m:
            try:
                rep = compare_song(m.group(1))
            except ValueError as e:
                raise HttpError(400, str(e)) from None
            except Exception:  # noqa: BLE001
                server_log(f"compare {m.group(1)} failed:\n{traceback.format_exc()}")
                raise HttpError(500, "比對失敗（詳細內容已寫入伺服器記錄）") from None
            return self._json(rep) if rep is not None else self._err(404, "需要先分析並貼上參考解答")
        m = re.fullmatch(r"/api/jobs/([0-9a-f]{1,32})", path)
        if m:
            job = get_job(m.group(1))
            return self._json(job_view(job)) if job else self._err(404, "no such job")
        m = GET_EXPORT_RE.fullmatch(path)
        if m:
            return self._export_get(m.group(1), m.group(2), m.group(3), query)
        m = re.fullmatch(r"/api/jobs/([0-9a-f]{1,32})/file", path)
        if m:
            return self._job_file(m.group(1))
        if path.startswith(("/api/setup/", "/api/about")) or path in ("/api/update", "/api/migrations"):
            return self._setup_get(path, query)
        if path.startswith("/api/"):
            return self._err(404, "unknown endpoint")
        if path == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")
        return self._static(path)

    # ---- export
    def _song(self, slug: str):
        try:
            return EXP.load_song(LIBRARY, slug)
        except ValueError:
            raise HttpError(400, "slug 不合法") from None
        except EXP.SongNotFound:
            raise HttpError(404, "曲庫中沒有這首歌") from None

    @staticmethod
    def _exporter(fmt: str):
        exp = EXP.get(fmt) if FMT_ID_RE.fullmatch(fmt) else None
        if exp is None:
            raise HttpError(400, "沒有這種匯出格式")
        return exp

    @staticmethod
    def _query_options(query: str) -> dict:
        try:
            q = parse_qs(query, keep_blank_values=True, max_num_fields=40)
        except ValueError:
            raise HttpError(400, "參數太多") from None
        if any(len(v) > 1 for v in q.values()):
            raise HttpError(400, "參數重複")
        return {k: v[0] for k, v in q.items()}

    def _export_get(self, slug: str, fmt: str | None, sub: str | None, query: str):
        if not self._same_site():
            raise HttpError(403, "forbidden origin")
        song = self._song(slug)
        if fmt is None:
            if query:
                raise HttpError(400, "未知的參數")
            return self._json(EXP.describe(song))
        exp = self._exporter(fmt)
        try:
            opts = EXP.parse_options(exp, song, self._query_options(query))
            if sub == "/preview":
                p = EXP.make_preview(exp, song, opts)
                if p.pop("file", False):
                    qs = urlencode({k: (int(v) if isinstance(v, bool) else v) for k, v in opts.items()})
                    p["url"] = f"/api/export/{slug}/{fmt}/preview/file" + (f"?{qs}" if qs else "")
                return self._json(p)
            if sub == "/preview/file":
                fp, mime = EXP.preview_file(exp, song, opts)
                cd = EXP.content_disposition(EXP.filename_for(exp, song, opts), "inline")
                return self._send_file(fp, mime, {"Content-Disposition": cd}, cache="no-store")
            if exp.mode != "direct":
                raise HttpError(400, f"{exp.label} 要在背景產生：請用 POST /api/export/{slug}/{fmt}")
            out = EXP.produce(exp, song, opts)
        except ValueError as e:
            raise HttpError(400, public_error(e)) from None
        except EXP.ExportUnavailable as e:
            raise HttpError(409, public_error(e)) from None
        except EXP.ExportError as e:
            server_log(f"export {slug}/{fmt} failed:\n{traceback.format_exc()}")
            raise HttpError(500, public_error(e)) from None
        cd = EXP.content_disposition(out.filename)
        if out.path is not None:
            return self._send_file(out.path, out.mime, {"Content-Disposition": cd}, cache="no-store")
        return self._send(200, out.data, out.mime, {"Content-Disposition": cd})

    def _job_file(self, jid: str):
        if not self._same_site():
            raise HttpError(403, "forbidden origin")
        job = get_job(jid)
        p = job.get("_file") if job and job.get("kind") == "export" and job["status"] == "done" else None
        if p is None or not p.is_file():
            raise HttpError(404, "找不到這個檔案（可能已過期），請重新產生")
        cd = EXP.content_disposition(job["result"]["filename"])
        return self._send_file(p, job["_mime"], {"Content-Disposition": cd}, cache="no-store")

    def _export_post(self, slug: str, fmt: str, body: dict):
        song = self._song(slug)
        items = exp = opts = None
        try:
            if fmt == "zip":
                items = EXP.parse_zip_items(song, body.get("items"))
                key = ("zip", slug, json.dumps([(e.id, o) for e, o in items], sort_keys=True, ensure_ascii=False))
            else:
                exp = self._exporter(fmt)
                o = body.get("options")
                if o is not None and not isinstance(o, dict):
                    raise ValueError("options 必須是物件")
                opts = EXP.parse_options(exp, song, o or {})
                EXP.require(exp, song)
                if exp.mode != "job":
                    raise HttpError(400, f"{exp.label} 直接下載即可：GET /api/export/{slug}/{fmt}")
                key = (fmt, slug, json.dumps(opts, sort_keys=True, ensure_ascii=False))
        except EXP.ExportUnavailable as e:
            raise HttpError(409, public_error(e)) from None
        with JOBS_LOCK:  # the same export already queued / running: follow that job
            dup = next((j for j in JOBS.values() if j["kind"] == "export" and j.get("export_key") == key
                        and j["status"] in ("queued", "running") and not j.get("cancel")), None)
        if dup:
            return self._json({"job": dup["id"]})
        job = new_job("export", slug)
        job["export_key"] = key
        run_job(job, EXPORT_SEM, export_job(song, exp, opts, items))
        return self._json({"job": job["id"]})

    # ---- setup / about (karastrum/setup_api.py)
    def _setup_get(self, path: str, query: str):
        if not self._same_site():
            raise HttpError(403, "forbidden origin")
        if query:
            raise HttpError(400, "未知的參數")
        if path == "/api/setup/status":
            return self._json(setup_status())
        if path == "/api/update":
            return self._json(UPDATE.status())
        if path == "/api/migrations":
            return self._json(MIGRATION["summary"])
        if path == "/api/about":
            return self._json(SETUP.about())
        if path in ("/api/about/license", "/api/about/notices"):
            text = SETUP.license_text() if path.endswith("license") else SETUP.notices_text()
            if text is None:
                raise HttpError(404, "開發版沒有安裝包的第三方授權檔（建置安裝檔時產生）")
            return self._send(200, text.encode("utf-8"), "text/plain; charset=utf-8")
        raise HttpError(404, "unknown endpoint")

    def _setup_post(self, path: str, body: dict):
        if path == "/api/quit":
            token = CONTROL["token"]
            if not token:
                raise HttpError(404, "unknown endpoint")
            if not secrets.compare_digest(self.headers.get("X-KaraStrum-Control") or "", token):
                raise HttpError(403, "forbidden")
            self._json({"ok": True})
            threading.Thread(target=quit_server, daemon=True).start()
            return None
        if path == "/api/setup/open":
            what = body.get("what")
            if set(body) - {"what"} or not isinstance(what, str):
                raise ValueError("請指定 what")
            SETUP.open_folder(what, LIBRARY if what == "library" else None)
            return self._json({"ok": True})
        if path == "/api/update/check":
            if body:
                raise ValueError("不需要參數")
            return self._json(UPDATE.check(force=True))
        if path == "/api/update/dismiss":
            v = body.get("version")
            if set(body) - {"version"} or not isinstance(v, str):
                raise ValueError("請指定 version")
            return self._json(UPDATE.dismiss(v))
        if path == "/api/update/settings":
            on = body.get("auto")
            if set(body) - {"auto"} or not isinstance(on, bool):
                raise ValueError("auto 必須是 true 或 false")
            if not paths.is_installed():
                raise HttpError(409, "開發版不會自動檢查更新（可以按「檢查更新」手動查）")
            try:
                UPDATE.set_auto(on)
            except SETUP.SetupError as e:
                raise HttpError(409, str(e)) from None
            return self._json(UPDATE.status())
        if path == "/api/about/check-update":
            if body:
                raise ValueError("不需要參數")
            try:
                return self._json(SETUP.check_update())
            except SETUP.SetupError as e:
                raise HttpError(502, str(e)) from None
        if path == "/api/setup/estimate":
            return self._json(SETUP.estimate(SETUP.parse_plan(body)))
        # install / check / update-ytdlp: background jobs, one at a time
        if path != "/api/setup/check" and not SETUP.can_install():
            raise HttpError(409, "開發版請照 README 用 pip 安裝元件（安裝版才會在這裡安裝）")
        with JOBS_LOCK:
            busy = next((j for j in JOBS.values() if j["kind"] in ("setup", "ytdlp")
                         and j["status"] in ("queued", "running")), None)
        if busy:
            raise HttpError(409, "已經有一個安裝工作在進行中")
        if path == "/api/setup/install":
            plan = SETUP.parse_plan(body)
            try:
                SETUP.check_space(plan)
            except SETUP.SetupError as e:
                raise HttpError(507, str(e)) from None
            job = new_job("setup")
            run_job(job, SETUP_SEM, setup_job("install", plan))
        elif path == "/api/setup/check":
            if body:
                raise ValueError("不需要參數")
            job = new_job("setup")  # shown like an install on setup.html
            run_job(job, SETUP_SEM, setup_job("check"))
        else:
            if body:
                raise ValueError("不需要參數")
            job = new_job("ytdlp")
            run_job(job, SETUP_SEM, setup_job("ytdlp"))
        return self._json({"job": job["id"]})

    def _cancel(self, jid: str):
        job = get_job(jid)
        if not job:
            raise HttpError(404, "no such job")
        if job["kind"] not in ("export", "setup", "ytdlp"):
            raise HttpError(400, "這個工作不能取消")
        if job["status"] in ("queued", "running"):
            job["cancel"] = True
        return self._json({"ok": True, "status": job["status"]})

    def _post(self):
        if not self._host_ok() or not self._origin_ok():
            raise HttpError(403, "forbidden origin")
        path = self._target()[0]
        if path == "/api/upload":
            return self._upload()
        m_exp, m_song, m_cancel = POST_EXPORT_RE.fullmatch(path), POST_SONG_RE.fullmatch(path), POST_CANCEL_RE.fullmatch(path)
        if path not in POST_ROUTES and path not in POST_SETUP_ROUTES and not (m_exp or m_song or m_cancel):
            raise HttpError(404, "unknown endpoint")
        body = self._body(UPLOAD_MAX if m_song and m_song.group(2) == "timeline" else MAX_BODY)
        try:
            if path in POST_SETUP_ROUTES:
                return self._setup_post(path, body)
            if m_exp:
                return self._export_post(m_exp.group(1), m_exp.group(2), body)
            if m_song:
                fn = set_timeline if m_song.group(2) == "timeline" else set_title
                return self._json(fn(m_song.group(1), body))
            if m_cancel:
                return self._cancel(m_cancel.group(1))
            if path == "/api/info":
                url = validate_url(body.get("url"))
                if not INFO_SEM.acquire(blocking=False):
                    raise HttpError(429, "同時查詢的影片太多，請稍後再試")
                try:
                    i = fetch_info(url, check=True)  # also reports "too long" / live before downloading
                except ValueError:
                    raise
                except Exception as e:  # noqa: BLE001
                    server_log(f"/api/info {url}: {e!r}")
                    raise HttpError(502, f"讀不到影片資訊：{public_error(e)}") from None
                finally:
                    INFO_SEM.release()
                vid = i.get("id")
                return self._json({"video_id": vid, "title": i.get("title"), "duration": i.get("duration"),
                                   "uploader": i.get("uploader"), "thumbnail": i.get("thumbnail"),
                                   "in_library": bool(vid and SLUG_RE.match(vid)
                                                      and (LIBRARY / vid / f"{vid}.mp3").exists())})
            if path == "/api/download":
                vid = youtube_video_id(body.get("url"))
                with JOBS_LOCK:  # same video already downloading: follow that job
                    dup = next((j for j in JOBS.values() if j["kind"] == "download" and j.get("video_id") == vid
                                and j["status"] in ("queued", "running")), None)
                if dup:
                    return self._json({"job": dup["id"]})
                job = new_job("download", video_id=vid)
                run_job(job, DOWNLOAD_SEM, download_job(f"https://www.youtube.com/watch?v={vid}"))
                return self._json({"job": job["id"]})
            if path == "/api/analyze":
                slug = body.get("slug")
                lyrics = body.get("lyrics")
                if not isinstance(slug, str) or not SLUG_RE.match(slug):
                    raise ValueError("slug 不合法")
                d = LIBRARY / slug
                if not (d / f"{slug}.mp3").exists():
                    return self._err(404, "曲庫中沒有這首歌")
                if not isinstance(lyrics, str) or not lyrics.strip():
                    raise ValueError("請先貼上歌詞")
                check_writable(d, slug)
                strum = body_strum(body)
                if job_busy(slug):
                    return self._err(409, "這首歌正在分析／整理歌詞中")
                lang = body_lang(body)
                meta = read_meta(d)
                if meta and meta.get("lang", "auto") != lang:  # the workspace's language picker remembers it
                    if lang == "auto":
                        meta.pop("lang", None)
                    else:
                        meta["lang"] = lang
                    write_meta(d, meta)
                save_lyrics(d, slug, lyrics)
                job = new_job("analyze", slug)
                run_job(job, ANALYZE_SEM, analyze_job(slug, read_meta(d).get("title"), lang, strum))
                return self._json({"job": job["id"]})
            if path == "/api/lyrics/prepare":
                slug, raw = body.get("slug"), body.get("raw")
                d = song_dir(slug)
                if not (d / f"{slug}.mp3").exists():
                    return self._err(404, "曲庫中沒有這首歌")
                if not isinstance(raw, str) or not raw.strip():
                    raise ValueError("請先貼上（或從影片說明帶入）原始歌詞")
                lang = body_lang(body)
                if job_busy(slug):
                    return self._err(409, "這首歌正在分析／整理歌詞中")
                job = new_job("lyrics", slug)
                run_job(job, ANALYZE_SEM, lyrics_prep_job(slug, raw, lang, read_meta(d).get("title")))  # GPU slot
                return self._json({"job": job["id"]})
            if path == "/api/identify":
                slug = body.get("slug")
                d = song_dir(slug)
                if not (d / f"{slug}.mp3").exists():
                    return self._err(404, "曲庫中沒有這首歌")
                if read_meta(d).get("source") != "local":
                    raise ValueError("只有本機匯入的檔案需要找 YouTube 原曲")
                check_writable(d, slug)
                query = body.get("query")
                if query is not None:
                    from karastrum.identify import clean_query

                    query = clean_query(query)
                    if not query:
                        raise ValueError("請輸入要搜尋的歌名")
                if not INFO_SEM.acquire(blocking=False):
                    raise HttpError(429, "同時查詢太多，請稍後再試")
                try:
                    return self._json(identify_song(slug, query))
                except Exception as e:  # noqa: BLE001
                    server_log(f"/api/identify {slug}: {e!r}")
                    raise HttpError(502, f"沒辦法搜尋 YouTube：{public_error(e)}（離線也沒關係，直接用你的檔案繼續）") from None
                finally:
                    INFO_SEM.release()
            if path == "/api/reference":
                slug, raw = body.get("slug"), body.get("raw")
                d = song_dir(slug)
                if not (d / f"{slug}.mp3").exists():
                    return self._err(404, "曲庫中沒有這首歌")
                if not isinstance(raw, str) or not raw.strip():
                    raise ValueError("請先貼上參考解答")
                from karastrum import reference

                try:
                    ref = reference.clean_reference(raw)
                except ValueError:
                    raise
                except Exception:  # noqa: BLE001
                    server_log(f"reference of {slug} failed:\n{traceback.format_exc()}")
                    raise ValueError("看不懂這份解答，請確認貼上的內容（細節已寫入伺服器記錄）") from None
                (d / f"{slug}.reference.json").write_text(json.dumps(ref, ensure_ascii=False, indent=1),
                                                          encoding="utf-8")
                (d / f"{slug}.compare.json").unlink(missing_ok=True)
                return self._json({"summary": reference.summary(ref), "chart": reference.chart_text(ref)})
        except ValueError as e:
            return self._err(400, public_error(e))
        return self._err(404, "unknown endpoint")

    def _upload(self):
        """POST /api/upload: a local audio / video file as the raw request body (streamed to disk, never held in
        memory) -> library/local_<sha1>/ via import_job. The same file imported twice is the same song."""
        if self.headers.get("Transfer-Encoding"):
            raise HttpError(501, "不支援 Transfer-Encoding；請送 Content-Length")
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/octet-stream":
            raise HttpError(415, "Content-Type 必須是 application/octet-stream")
        lens = self.headers.get_all("Content-Length") or []
        if not lens:
            raise HttpError(411, "缺少 Content-Length")
        if len(lens) > 1 or not re.fullmatch(r"[0-9]{1,12}", lens[0].strip()):
            raise HttpError(400, "Content-Length 不正確")
        n = int(lens[0])
        if n > LIMITS["max_upload"]:
            raise HttpError(413, f"檔案太大；上限是 {LIMITS['max_upload'] >> 20} MB（啟動伺服器時可用 --max-upload 調整）")
        if n == 0:
            raise HttpError(400, "檔案是空的")
        from karastrum.media_import import MEDIA_EXT

        name = upload_name(self.headers.get("X-Filename"))
        ext = Path(name).suffix.lower()
        if not name or ext not in MEDIA_EXT:
            raise HttpError(400, "只接受音訊或影片檔（" + "、".join(e[1:] for e in MEDIA_EXT) + "）")
        if not UPLOAD_SEM.acquire(blocking=False):
            raise HttpError(429, "已經有一個檔案在上傳中，請等它完成")
        tmp_dir = LIBRARY / ".uploads"  # a dot name is never a slug: not listed, not served
        tmp = tmp_dir / (secrets.token_hex(8) + ext)
        try:
            tmp_dir.mkdir(parents=True, exist_ok=True)
            h, left = hashlib.sha1(), n
            with open(tmp, "wb") as f:
                while left > 0:
                    chunk = self.rfile.read(min(1 << 20, left))  # the socket timeout ends a stalled upload
                    if not chunk:
                        break
                    h.update(chunk)
                    f.write(chunk)
                    left -= len(chunk)
            self._body_done = left == 0
            if left:
                self.close_connection = True
                raise HttpError(400, "檔案沒有傳完整")
            slug = LOCAL_PREFIX + h.hexdigest()[:10]
            with JOBS_LOCK:  # the same file already importing: follow that job
                dup = next((j for j in JOBS.values() if j["kind"] == "import" and j["slug"] == slug
                            and j["status"] in ("queued", "running")), None)
            if dup:
                tmp.unlink(missing_ok=True)
                return self._json({"job": dup["id"], "slug": slug})
            job = new_job("import", slug)
            run_job(job, DOWNLOAD_SEM, import_job(slug, tmp, name))
            tmp = None  # the job owns (and deletes) the file now
            return self._json({"job": job["id"], "slug": slug})
        finally:
            UPLOAD_SEM.release()
            if tmp is not None:
                tmp.unlink(missing_ok=True)

    # ---- static files (whitelist) with Range support
    def _static(self, path: str):
        target = static_file(path)
        if target is None:
            raise HttpError(404, "not found")
        if target.suffix == ".html":
            ctype = "text/html; charset=utf-8"
            self._csp = page_csp(target)
        else:  # vendor files and library files get CSP_OTHER (nothing may run if opened directly)
            ctype = VENDOR.get(unquote(path)) or LIB_TYPES[target.suffix]
        self._send_file(target, ctype)

    def _send_file(self, target: Path, ctype: str, extra: dict | None = None, cache: str = "no-cache"):
        """Send a file (Range requests too, so <audio> can seek) with extra headers."""
        st = target.stat()
        size = st.st_size
        start, end = 0, size - 1
        code = 200
        rng = self.headers.get("Range")
        if rng:
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng.strip())
            if not m or (m.group(1) == "" and m.group(2) == ""):
                return self._send(416, b"", "text/plain", {"Content-Range": f"bytes */{size}"})
            if m.group(1) == "":
                n = int(m.group(2))
                start = max(0, size - n)
            else:
                start = int(m.group(1))
                if m.group(2):
                    end = min(int(m.group(2)), size - 1)
            if start >= size or start > end:
                return self._send(416, b"", "text/plain", {"Content-Range": f"bytes */{size}"})
            code = 206
        length = end - start + 1
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Last-Modified", email.utils.formatdate(st.st_mtime, usegmt=True))
        self.send_header("Cache-Control", cache)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            with open(target, "rb") as f:
                f.seek(start)
                left = length
                while left > 0:
                    chunk = f.read(min(256 * 1024, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            pass  # browser aborted (normal when seeking)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets a second server bind the same port silently; we want EADDRINUSE.
    allow_reuse_address = os.name != "nt"

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.quiet = False
        self.slots = threading.BoundedSemaphore(LIMITS["max_connections"])  # one handler thread per connection

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):  # too many open connections: drop, do not spawn a thread
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        # browsers routinely abort <audio> range requests when seeking: not an error
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def already_running(port: int) -> bool:
    """True if a KaraStrum server answers on this port."""
    import http.client

    try:
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        c.request("GET", "/api/library")
        r = c.getresponse()
        r.read()
        return (r.getheader("Server") or "").startswith(("KaraStrum", "AutoStrum"))  # AutoStrum: legacy name
    except OSError:
        return False


MIGRATION = {"summary": migrate.Report().summary()}


def run_migrations():
    """Start: bring the library (and settings.json / update.json of the installed version) to the schema
    versions this program writes (karastrum/migrate.py). Never stops the server; problems are reported on the
    home page (GET /api/migrations) and in the log."""
    try:
        rep = migrate.run(library=LIBRARY, local=paths.local_dir() if paths.is_installed() else None, log=server_log)
    except Exception:  # noqa: BLE001 - the data check must never keep the program from starting
        server_log(f"data migration failed:\n{traceback.format_exc()}")
        return
    MIGRATION["summary"] = rep.summary()
    if rep.migrated or not rep.ok:
        print(f"資料版本：檢查 {rep.checked} 個檔案，更新 {len(rep.migrated)} 個"
              + (f"，失敗 {len(rep.failed)} 個（已還原）" if rep.failed else "")
              + (f"，{len(rep.newer)} 個是較新版本的 KaraStrum 存的（不修改）" if rep.newer else "")
              + (f"，{len(rep.unreadable)} 個讀不懂（不修改）" if rep.unreadable else ""), flush=True)


def _positive(kind):
    def conv(s):
        v = kind(s)
        if v <= 0:
            raise argparse.ArgumentTypeError("must be > 0")
        return v
    return conv


def main(argv=None):
    global LIBRARY, DOWNLOAD_SEM
    ap = argparse.ArgumentParser(description="KaraStrum local server (127.0.0.1 only)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--quiet", action="store_true", help="no access log")
    ap.add_argument("--library", default=str(LIBRARY),
                    help="song library folder (default: ./library; installed: Documents\\KaraStrum\\library; "
                         "KARASTRUM_LIBRARY / KARASTRUM_DATA override it, see karastrum/paths.py)")
    ap.add_argument("--open", action="store_true",
                    help="open the browser; if KaraStrum already runs on the port, just open it and exit")
    ap.add_argument("--timeout", type=_positive(float), default=LIMITS["timeout"],
                    help="seconds before an idle or stalled connection is closed (default %(default)s)")
    ap.add_argument("--max-duration", type=_positive(int), default=LIMITS["max_duration"],
                    help="longest video that may be downloaded, in seconds (default %(default)s = 15 min)")
    ap.add_argument("--max-filesize", type=_positive(int), default=LIMITS["max_filesize"] >> 20,
                    help="largest download, in MB (default %(default)s)")
    ap.add_argument("--max-upload", type=_positive(int), default=LIMITS["max_upload"] >> 20,
                    help="largest local file that may be imported, in MB (default %(default)s)")
    ap.add_argument("--max-queue", type=_positive(int), default=LIMITS["max_queue"],
                    help="queued + running jobs at most (default %(default)s)")
    ap.add_argument("--max-downloads", type=_positive(int), default=2,
                    help="downloads running at the same time (default %(default)s)")
    ap.add_argument("--job-ttl", type=_positive(int), default=LIMITS["job_ttl"],
                    help="seconds a finished job's progress/log stays available (default %(default)s)")
    args = ap.parse_args(argv)
    LIMITS.update(timeout=args.timeout, max_duration=args.max_duration, max_filesize=args.max_filesize << 20,
                  max_upload=args.max_upload << 20, max_queue=args.max_queue, job_ttl=args.job_ttl)
    Handler.timeout = args.timeout
    DOWNLOAD_SEM = threading.Semaphore(args.max_downloads)
    LIBRARY = Path(args.library).resolve()
    LIBRARY.mkdir(parents=True, exist_ok=True)
    url = f"http://127.0.0.1:{args.port}/"
    try:
        srv = Server(("127.0.0.1", args.port), Handler)
    except OSError as e:
        if already_running(args.port):
            print(f"KaraStrum 已經在執行中：{url}", flush=True)
            if args.open:
                import webbrowser

                webbrowser.open(url)
            return 0
        print(f"無法使用埠 {args.port}（{e}）。請改用 --port 其他號碼。", file=sys.stderr, flush=True)
        return 1
    srv.daemon_threads = True
    srv.quiet = args.quiet
    if paths.is_installed():  # started by launcher.pyw: models in %LOCALAPPDATA%\KaraStrum, its quit token
        SETUP.configure_environment()
        CONTROL["token"] = os.environ.pop("KARASTRUM_CONTROL_TOKEN", None) or None
    CONTROL["server"] = srv
    print(f"KaraStrum server: {url}  (Ctrl+C 結束)", flush=True)
    print(f"曲庫資料夾：{LIBRARY}", flush=True)
    run_migrations()
    UPDATE.start_background()  # installed version, at most once per 24 h, in the background
    if args.open:
        import webbrowser

        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
