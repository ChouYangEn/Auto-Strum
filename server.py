#!/usr/bin/env python
"""AutoStrum local server: static files + YouTube download + analysis jobs.

    python server.py [--port 8765] [--library DIR] [--open]

Then open http://127.0.0.1:8765/   (home: tutorial + library + per-song workspace)

Binds to 127.0.0.1 only. Standard library + yt-dlp / imageio-ffmpeg (imported lazily, only
when a download is requested). Library layout (relative to this file):

    library/<slug>/<slug>.mp3          slug = YouTube video id
    library/<slug>/meta.json           {"slug","title","url","video_id","duration","uploader","downloaded_at","description"}
    library/<slug>/<slug>.lyrics.txt   written by /api/analyze
    library/<slug>/<slug>.timeline.json (+ .lrc/.ass/.mst, <slug>_work/) from analyze.py
    library/<slug>/<slug>.reference.json  cleaned reference chords (POST /api/reference)
    library/<slug>/<slug>.compare.json    cached accuracy report (GET /api/compare/<slug>)

API:
    POST /api/info      {"url"}            -> {"title","duration","thumbnail","uploader","video_id"}
    POST /api/download  {"url"}            -> {"job": id}
    POST /api/analyze   {"slug","lyrics"}  -> {"job": id}
    POST /api/lyrics/prepare {"slug","raw"} -> {"job": id}   job result = arranged lyrics text (not saved)
    POST /api/reference {"slug","raw"}     -> {"summary","chart"}   saves <slug>.reference.json
    GET  /api/compare/<slug>               -> compare report (cached in <slug>.compare.json)
    GET  /api/song/<slug>[?fetch=1]        -> meta.json + flags (+ YouTube description, fetched if ?fetch=1)
    GET  /api/jobs/<id>                    -> {"status","progress","log","slug","error","kind","result"}
    GET  /api/library                      -> [{"slug","title","duration","audio","timeline","has_lyrics",
                                               "has_reference","accuracy" (majmin),"accuracy_exact",...}]
"""
from __future__ import annotations

import argparse
import collections
import datetime as _dt
import email.utils
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent
LIBRARY = ROOT / "library"
ANALYZE = ROOT / "analyze.py"

ALLOWED_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}
SLUG_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MIME = {
    ".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8", ".json": "application/json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8", ".md": "text/plain; charset=utf-8",
    ".lrc": "text/plain; charset=utf-8", ".ass": "text/plain; charset=utf-8", ".mst": "text/plain; charset=utf-8",
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".flac": "audio/flac", ".ogg": "audio/ogg",
    ".m4a": "audio/mp4", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".svg": "image/svg+xml", ".ico": "image/x-icon",
}
MAX_BODY = 1 << 20  # 1 MB is plenty for lyrics

# ------------------------------------------------------------------ jobs

JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()
DOWNLOAD_SEM = threading.Semaphore(2)  # parallel downloads
ANALYZE_SEM = threading.Semaphore(1)   # one GPU analysis at a time


def new_job(kind: str, slug: str | None = None) -> dict:
    job = {"id": uuid.uuid4().hex[:12], "kind": kind, "status": "queued", "progress": 0.0,
           "log": collections.deque(maxlen=300), "slug": slug, "error": None, "result": None,
           "created": time.time()}
    with JOBS_LOCK:
        JOBS[job["id"]] = job
    return job


def job_log(job: dict, line: str):
    line = line.rstrip()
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
            job["status"] = "running"
            try:
                fn(job)
                job["progress"] = 1.0
                job["status"] = "done"
            except Exception as e:  # noqa: BLE001 - report every failure to the UI
                job["error"] = str(e) or e.__class__.__name__
                job_log(job, "ERROR: " + job["error"])
                job["status"] = "error"

    threading.Thread(target=target, daemon=True).start()


# ------------------------------------------------------------------ YouTube

def validate_url(url) -> str:
    if not isinstance(url, str) or not url.strip():
        raise ValueError("請貼上 YouTube 網址")
    url = url.strip()
    p = urlparse(url if "://" in url else "https://" + url)
    if p.scheme not in ("http", "https") or (p.hostname or "").lower() not in ALLOWED_HOSTS:
        raise ValueError("只接受 youtube.com / youtu.be / music.youtube.com 的網址")
    return p.geturl()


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
         "socket_timeout": 30, "retries": 3}
    if job is not None:
        o["logger"] = _YdlLogger(job)
    return o


def fetch_info(url: str) -> dict:
    import yt_dlp

    with yt_dlp.YoutubeDL(dict(ydl_opts(), skip_download=True)) as ydl:
        info = ydl.extract_info(url, download=False)
    if info.get("_type") == "playlist" or "entries" in info:
        raise ValueError("這是播放清單；請貼單一影片的網址")
    return info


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
                if info.get("_type") == "playlist" or "entries" in info:
                    raise ValueError("這是播放清單；請貼單一影片的網址")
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
            raise RuntimeError("找不到轉出的 mp3（ffmpeg 轉檔失敗？）")
        meta = {"slug": vid, "title": info.get("title") or vid, "url": info.get("webpage_url") or url,
                "video_id": vid, "duration": info.get("duration"), "uploader": info.get("uploader"),
                "downloaded_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                "description": info.get("description") or ""}
        old = read_meta(out)
        if old.get("downloaded_at") and mp3.exists():
            meta["downloaded_at"] = old["downloaded_at"]
        (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        job_log(job, f"完成：library/{vid}/{vid}.mp3")

    return fn


# ------------------------------------------------------------------ analysis

STAGES = [("[A1]", 0.05), ("[A2]", 0.35), ("[A4]", 0.45), ("[A3]", 0.85), ("done:", 0.98)]


def run_proc(job: dict, cmd: list, on_line) -> int:
    """Run a Python helper as a child process (so GPU memory is freed when it ends), streaming
    its output lines (tqdm \r-bars split) to on_line(line). Returns the exit code."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                            bufsize=1, **kw)
    job["pid"] = proc.pid
    for line in proc.stdout:
        for part in line.split("\r"):  # tqdm bars
            part = part.strip()
            if part:
                on_line(part)
    return proc.wait()


def analyze_job(slug: str, title: str | None):
    def fn(job):
        d = LIBRARY / slug
        cmd = [sys.executable, "-u", str(ANALYZE), str(d / f"{slug}.mp3"), str(d / f"{slug}.lyrics.txt"),
               "--out-dir", str(d)]
        if title:
            cmd += ["--title", title]
        job_log(job, "執行 analyze.py …")

        def on_line(part):
            job_log(job, part)
            for tag, p in STAGES:
                if part.startswith(tag):
                    job["progress"] = max(job["progress"], p)

        rc = run_proc(job, cmd, on_line)
        if rc != 0:
            raise RuntimeError(f"analyze.py 結束碼 {rc}")
        if not (d / f"{slug}.timeline.json").exists():
            raise RuntimeError("analyze.py 沒有產生 timeline.json")

    return fn


PREPARE = ROOT / "tools" / "prepare_lyrics.py"


def lyrics_prep_job(slug: str, raw: str):
    def fn(job):
        d = LIBRARY / slug
        work = d / f"{slug}_work"  # same work dir as analyze.py: stems + asr.json are shared
        work.mkdir(parents=True, exist_ok=True)
        raw_p, out_p = work / f"_prep_{job['id']}.raw.txt", work / f"_prep_{job['id']}.out.txt"
        raw_p.write_text(raw, encoding="utf-8")
        cmd = [sys.executable, "-u", str(PREPARE), str(d / f"{slug}.mp3"), str(raw_p), "-o", str(out_p),
               "--work-dir", str(work)]
        job["progress"] = 0.02
        job_log(job, "整理歌詞：擷取中文歌詞行，並用語音辨識排出實際演唱順序 …")
        st = {"stage": "sep", "done": False}

        def on_line(line):
            if st["done"]:  # the script echoes the result text after "sung order"; keep the log short
                if line.startswith("->"):
                    job_log(job, line)
                return
            job_log(job, line)
            if line.startswith("sung order:") or "sung order:" in line[:20]:
                job["progress"] = max(job["progress"], 0.97)
                st["done"] = True
            elif "stanza(s)" in line:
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
                raise RuntimeError(f"prepare_lyrics.py 結束碼 {rc}")
            text = out_p.read_text(encoding="utf-8") if out_p.exists() else ""
        finally:
            raw_p.unlink(missing_ok=True)
            out_p.unlink(missing_ok=True)
        if not text.strip():
            raise RuntimeError("整理結果是空的")
        job["result"] = text.replace("\r\n", "\n").strip() + "\n"
        n = sum(1 for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("["))
        job_log(job, f"完成：{n} 行歌詞（尚未存檔，請檢查後再按「分析」）")

    return fn


def job_busy(slug: str, kinds=("analyze", "lyrics")) -> bool:
    with JOBS_LOCK:
        return any(j["kind"] in kinds and j["slug"] == slug and j["status"] in ("queued", "running")
                   for j in JOBS.values())


def active_jobs(slug: str) -> list[dict]:
    """Queued/running jobs of a song, so a reloaded page can resume showing their progress."""
    with JOBS_LOCK:
        jobs = [j for j in JOBS.values() if j["slug"] == slug and j["status"] in ("queued", "running")]
    return [{"id": j["id"], "kind": j["kind"], "status": j["status"]} for j in jobs]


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
        from autostrum.compare import compare_timeline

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
    from autostrum import reference

    return {"summary": reference.summary(ref), "chart": reference.chart_text(ref)}


def fetch_description(d: Path, meta: dict) -> str:
    url = meta.get("url")
    if not url:
        raise ValueError("這首歌沒有 YouTube 網址，無法取得影片說明")
    info = fetch_info(validate_url(url))
    meta["description"] = info.get("description") or ""
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return meta["description"]


def song_view(slug: str, fetch: bool = False) -> dict | None:
    d = song_dir(slug)
    if not (d / f"{slug}.mp3").exists():
        return None
    m = read_meta(d)
    out = dict(m)
    out.setdefault("slug", slug)
    out.setdefault("title", slug)
    err = None
    if fetch and not m.get("description"):
        try:
            fetch_description(d, m)
            out["description"] = m["description"]
        except Exception as e:  # noqa: BLE001 - shown to the user
            err = str(e) or e.__class__.__name__
    tl = d / f"{slug}.timeline.json"
    lyr = d / f"{slug}.lyrics.txt"
    out.update({
        "audio": f"/library/{slug}/{slug}.mp3",
        "timeline": f"/library/{slug}/{slug}.timeline.json" if tl.exists() else None,
        "has_lyrics": lyr.exists(),
        "lyrics": lyr.read_text(encoding="utf-8") if lyr.exists() else "",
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
            out["reference_error"] = str(e)
    return out



def read_meta(d: Path) -> dict:
    try:
        return json.loads((d / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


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
            "audio": f"/library/{slug}/{slug}.mp3",
            "timeline": f"/library/{slug}/{slug}.timeline.json" if tl.exists() else None,
            "has_lyrics": (d / f"{slug}.lyrics.txt").exists(),
            "has_reference": (d / f"{slug}.reference.json").exists(),
            "_rep": cached_compare(d, slug) if tl.exists() else None,
            "_t": m.get("downloaded_at") or "",
        })
    for e in out:
        r = e.pop("_rep")
        e["accuracy"], e["accuracy_exact"] = accuracy_of(r), accuracy_of(r, "exact")
    out.sort(key=lambda e: e.pop("_t"), reverse=True)
    return out


# ------------------------------------------------------------------ HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "AutoStrum/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if not self.server.quiet:
            sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))

    # ---- helpers
    def _send(self, code, body: bytes, ctype: str, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _err(self, code, msg):
        self._json({"error": msg}, code)

    def _host_ok(self) -> bool:
        """Reject DNS-rebinding style requests: Host must be loopback."""
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
        return host in ("127.0.0.1", "localhost", "::1")

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        h = (urlparse(origin).hostname or "").lower()
        return h in ("127.0.0.1", "localhost", "::1")

    def _body(self) -> dict:
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            raise ValueError("Content-Type 必須是 application/json")
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ValueError("request too large")
        data = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        if not isinstance(data, dict):
            raise ValueError("JSON object expected")
        return data

    # ---- verbs
    def do_GET(self):
        if not self._host_ok():
            return self._err(403, "forbidden host")
        path = urlparse(self.path).path
        if path == "/api/library":
            return self._json(library_list())
        m = re.fullmatch(r"/api/song/([A-Za-z0-9_-]{1,64})", path)
        if m:
            fetch = "fetch=1" in (urlparse(self.path).query or "")
            if fetch and (not self._origin_ok() or self.headers.get("Sec-Fetch-Site") == "cross-site"):
                return self._err(403, "forbidden origin")
            v = song_view(m.group(1), fetch=fetch)
            return self._json(v) if v else self._err(404, "曲庫中沒有這首歌")
        m = re.fullmatch(r"/api/compare/([A-Za-z0-9_-]{1,64})", path)
        if m:
            try:
                rep = compare_song(m.group(1))
            except ValueError as e:
                return self._err(400, str(e))
            except Exception as e:  # noqa: BLE001
                return self._err(500, f"比對失敗：{e}")
            return self._json(rep) if rep is not None else self._err(404, "需要先分析並貼上參考解答")
        m = re.fullmatch(r"/api/jobs/([0-9a-f]{1,32})", path)
        if m:
            job = JOBS.get(m.group(1))
            return self._json(job_view(job)) if job else self._err(404, "no such job")
        if path.startswith("/api/"):
            return self._err(404, "unknown endpoint")
        if path == "/favicon.ico" and not (ROOT / "favicon.ico").exists():
            return self._send(204, b"", "image/x-icon")
        return self._static(path)

    do_HEAD = do_GET

    def do_POST(self):
        if not self._host_ok() or not self._origin_ok():
            return self._err(403, "forbidden origin")
        path = urlparse(self.path).path
        try:
            body = self._body()
        except (ValueError, UnicodeDecodeError) as e:
            return self._err(400, str(e))
        try:
            if path == "/api/info":
                url = validate_url(body.get("url"))
                try:
                    i = fetch_info(url)
                except ValueError:
                    raise
                except Exception as e:  # noqa: BLE001
                    return self._err(502, f"讀不到影片資訊：{e}")
                vid = i.get("id")
                return self._json({"video_id": vid, "title": i.get("title"), "duration": i.get("duration"),
                                   "uploader": i.get("uploader"), "thumbnail": i.get("thumbnail"),
                                   "in_library": bool(vid and SLUG_RE.match(vid)
                                                      and (LIBRARY / vid / f"{vid}.mp3").exists())})
            if path == "/api/download":
                url = validate_url(body.get("url"))
                job = new_job("download")
                run_job(job, DOWNLOAD_SEM, download_job(url))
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
                if job_busy(slug):
                    return self._err(409, "這首歌正在分析／整理歌詞中")
                text = lyrics.replace("\r\n", "\n").replace("\r", "\n").strip() + "\n"
                (d / f"{slug}.lyrics.txt").write_text(text, encoding="utf-8")
                job = new_job("analyze", slug)
                run_job(job, ANALYZE_SEM, analyze_job(slug, read_meta(d).get("title")))
                return self._json({"job": job["id"]})
            if path == "/api/lyrics/prepare":
                slug, raw = body.get("slug"), body.get("raw")
                d = song_dir(slug)
                if not (d / f"{slug}.mp3").exists():
                    return self._err(404, "曲庫中沒有這首歌")
                if not isinstance(raw, str) or not raw.strip():
                    raise ValueError("請先貼上（或從影片說明帶入）原始歌詞")
                if job_busy(slug):
                    return self._err(409, "這首歌正在分析／整理歌詞中")
                job = new_job("lyrics", slug)
                run_job(job, ANALYZE_SEM, lyrics_prep_job(slug, raw))  # shares the GPU slot
                return self._json({"job": job["id"]})
            if path == "/api/reference":
                slug, raw = body.get("slug"), body.get("raw")
                d = song_dir(slug)
                if not (d / f"{slug}.mp3").exists():
                    return self._err(404, "曲庫中沒有這首歌")
                if not isinstance(raw, str) or not raw.strip():
                    raise ValueError("請先貼上參考解答")
                from autostrum import reference

                try:
                    ref = reference.clean_reference(raw)
                except ValueError:
                    raise
                except Exception as e:  # noqa: BLE001
                    raise ValueError(f"看不懂這份解答：{e}") from e
                (d / f"{slug}.reference.json").write_text(json.dumps(ref, ensure_ascii=False, indent=1),
                                                          encoding="utf-8")
                (d / f"{slug}.compare.json").unlink(missing_ok=True)
                return self._json({"summary": reference.summary(ref), "chart": reference.chart_text(ref)})
        except ValueError as e:
            return self._err(400, str(e))
        return self._err(404, "unknown endpoint")

    # ---- static files with Range support
    def _static(self, path: str):
        rel = unquote(path).lstrip("/") or "index.html"
        parts = [p for p in rel.replace("\\", "/").split("/") if p]
        if any(p in ("..", ".") or p.startswith(".") or ":" in p for p in parts):
            return self._err(404, "not found")
        base = ROOT
        if parts and parts[0] == "library":  # the song library may live elsewhere (--library)
            base, parts = LIBRARY.resolve(), parts[1:]
        target = (base.joinpath(*parts)).resolve() if parts else base / "index.html"
        try:
            target.relative_to(base)
        except ValueError:
            return self._err(404, "not found")
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            return self._err(404, "not found")
        ctype = MIME.get(target.suffix.lower(), "application/octet-stream")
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
        self.send_header("Cache-Control", "no-cache")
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

    def handle_error(self, request, client_address):
        # browsers routinely abort <audio> range requests when seeking: not an error
        import sys as _sys

        if isinstance(_sys.exc_info()[1], (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def already_running(port: int) -> bool:
    """True if an AutoStrum server answers on this port."""
    import http.client

    try:
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        c.request("GET", "/api/library")
        r = c.getresponse()
        r.read()
        return (r.getheader("Server") or "").startswith("AutoStrum")
    except OSError:
        return False


def main(argv=None):
    global LIBRARY
    ap = argparse.ArgumentParser(description="AutoStrum local server (127.0.0.1 only)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--quiet", action="store_true", help="no access log")
    ap.add_argument("--library", default=str(LIBRARY), help="song library folder (default: ./library)")
    ap.add_argument("--open", action="store_true",
                    help="open the browser; if AutoStrum already runs on the port, just open it and exit")
    args = ap.parse_args(argv)
    LIBRARY = Path(args.library).resolve()
    LIBRARY.mkdir(parents=True, exist_ok=True)
    url = f"http://127.0.0.1:{args.port}/"
    try:
        srv = Server(("127.0.0.1", args.port), Handler)
    except OSError as e:
        if already_running(args.port):
            print(f"AutoStrum 已經在執行中：{url}", flush=True)
            if args.open:
                import webbrowser

                webbrowser.open(url)
            return 0
        print(f"無法使用埠 {args.port}（{e}）。請改用 --port 其他號碼。", file=sys.stderr, flush=True)
        return 1
    srv.daemon_threads = True
    srv.quiet = args.quiet
    print(f"AutoStrum server: {url}  (Ctrl+C 結束)", flush=True)
    print(f"曲庫資料夾：{LIBRARY}", flush=True)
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
