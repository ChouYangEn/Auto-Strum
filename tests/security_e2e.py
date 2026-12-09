"""Security regression test for server.py and the four pages (see docs/api.md, "安全性").

    python tests/security_e2e.py [--port 8794] [--evil-port 8793] [--no-browser]

Starts server.py on a throwaway library in a temp folder (library/ is never touched), with
--timeout 2 so the slow-connection checks are quick, plus a fake "attacker" site on --evil-port.
Checks:
  - helpers (in-process): YouTube URL canonicalisation, live / length / size limits, yt-dlp options
    (youtube extractor only, offline), job queue cap + TTL, path redaction, generic errors,
    tracebacks kept out of job logs, --title= argument
  - HTTP: security headers + CSP hashes, static whitelist (.git, 8.3 short names, sources,
    _work/, meta.json, images other than library/<slug>/thumb.jpg ...), Content-Length / Content-Type / Transfer-Encoding / Origin handling,
    connection timeout + connection cap, generic error bodies
  - browser (selenium + Chrome): DOM-XSS payloads from a hostile timeline do not run and are shown
    as text, ?timeline= from another site is refused, cross-origin postMessage / iframe are refused,
    CSP blocks injected handlers - and the normal flow (home -> workspace -> player -> sheet /
    projection / audience window, download page) works under the CSP and the whitelist.
Nothing is downloaded: yt-dlp is only exercised offline.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import http.client
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import server  # noqa: E402  (helpers are checked in-process)

ap = argparse.ArgumentParser()
ap.add_argument("--port", type=int, default=8794)
ap.add_argument("--evil-port", type=int, default=8793)
ap.add_argument("--no-browser", action="store_true")
args = ap.parse_args()
P, EP = args.port, args.evil_port
BASE, EVIL = f"http://127.0.0.1:{P}", f"http://127.0.0.1:{EP}"
fails: list[str] = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)
    if not cond:
        fails.append(name)


def raises(fn, exc=Exception, match=None):
    try:
        fn()
    except exc as e:  # noqa: BLE001
        return match is None or re.search(match, str(e)) is not None
    return False


# ------------------------------------------------------------------ fixtures
MARK = "document.body.dataset.pwned=location.origin"
IMG = '<img src=x onerror="%s">' % MARK
ATTR = '"><img src=x onerror="%s">' % MARK  # attribute break-out
TITLE = "Song One"
LYRICS = "[Verse]\n你好世界\n平安喜樂\n"


def timeline(**over):
    bars = [{"start": 2.0 * i, "end": 2.0 * i + 2, "beats": [2.0 * i + 0.5 * k for k in range(4)], "bpm": 120.0,
             "chord": c, "chord_changes": [{"at_beat": 0, "chord": c}]} for i, c in enumerate(["C", "G", "Am"])]
    words = lambda text, t0: [{"text": ch, "start": round(t0 + 0.3 * k, 3), "end": round(t0 + 0.3 * k + 0.25, 3)}
                              for k, ch in enumerate(text)]  # noqa: E731
    t = {"title": TITLE, "key": "C", "time_signature": 4, "tempo": 120, "duration": 6.0, "strum": "D-DU-UDU",
         "analysis": {"chord_backend": "builtin"}, "bars": bars,
         "lyrics": [{"line": "你好世界", "section": "Verse", "words": words("你好世界", 0.2)},
                    {"line": "平安喜樂", "section": "Verse", "words": words("平安喜樂", 3.2)}]}
    t.update(over)
    return t


def xss_timeline():
    t = timeline(title=IMG, key=IMG, time_signature=IMG, capo=IMG, tempo=IMG, strum=IMG,
                 analysis={"chord_backend": IMG},
                 sections=[{"name": IMG, "label": IMG, "start": 0.0, "end": 6.0}])
    for ln in t["lyrics"]:
        ln["section"] = IMG
    t["lyrics"][0]["words"][1]["text"] = IMG
    return t


def xss_attr_timeline():  # numbers that are strings: they land in data-t="..." attributes
    t = timeline(title="attr")
    t["bars"][1]["beats"][0] = ATTR
    t["lyrics"][1]["words"][0]["start"] = ATTR
    return t


def xss_strum_timeline(source="guitar_stem"):  # strum fields (docs/strum.md): every string a payload, loaded via the file picker
    t = timeline(title="strum")
    t["strum_analysis"] = {"version": 1, "source": source if source else IMG, "reason": IMG, "error": IMG, "grid": IMG, "swing": IMG}
    t["sections"] = [
        {"name": "Verse", "label": "Verse", "start": 0.0, "end": 2.0, "strum_user": IMG,
         "strum": {"pattern": IMG, "grid": 8, "source": "auto", "confidence": 0.9, "level": "high"}},
        {"name": "Verse", "label": "Verse 2", "start": 2.0, "end": 4.0, "strum_user": {"pattern": IMG, "grid": 8},
         "strum": {"pattern": "D-DU-UDU", "grid": 8, "source": IMG, "confidence": 0.9, "level": IMG, "style": IMG, "detected": IMG, "reason": IMG}},
        {"name": "Verse", "label": "Verse 3", "start": 4.0, "end": 6.0, "strum_user": {"pattern": "D-D-DUDU", "grid": IMG},
         "strum": {"pattern": "D-DU-UDU", "grid": 8, "source": "auto", "confidence": 0.5, "level": "medium", "reason": IMG, "detected": "D-DU-UDU"}}]
    for i, b in enumerate(t["bars"]):
        b["strum"] = {"grid": 8, "conf": 0.8, "style": IMG, "pattern": IMG,
                      "events": [{"t": b["beats"][0], "slot": 0, "dir": IMG, "kind": IMG, "conf": 0.9},
                                 {"t": b["beats"][1], "slot": 2, "dir": "D", "kind": "mute", "conf": IMG, "vel": IMG}]}
    return t


tmp = Path(tempfile.mkdtemp(prefix="karastrum_sec_"))
lib = tmp / "library"
lib.mkdir()
mp3 = tmp / "tone.mp3"
import imageio_ffmpeg  # noqa: E402

subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=220:duration=6",
                "-ac", "1", "-ar", "22050", "-b:a", "64k", str(mp3)], check=True)


def song(slug, tl, meta, lyrics=None):
    d = lib / slug
    d.mkdir()
    shutil.copy(mp3, d / f"{slug}.mp3")
    (d / f"{slug}.timeline.json").write_text(json.dumps(tl, ensure_ascii=False), encoding="utf-8")
    (d / "meta.json").write_text(json.dumps(dict({"slug": slug, "duration": 6}, **meta), ensure_ascii=False), encoding="utf-8")
    if lyrics is not None:
        (d / f"{slug}.lyrics.txt").write_text(lyrics, encoding="utf-8")
    return d


def jpeg(p: Path):
    from PIL import Image

    Image.new("RGB", (160, 90), (30, 90, 160)).save(p, "JPEG")


d1 = song("song1", timeline(), {"title": TITLE, "uploader": "tester", "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                                "downloaded_at": "2026-12-01T10:00:00+08:00"}, LYRICS)
(d1 / "song1_work").mkdir()
(d1 / "song1_work" / "asr.json").write_text("{}", encoding="utf-8")
# the library card's thumbnail (whitelisted) next to other pictures that must stay private
for p in (d1 / "thumb.jpg", d1 / "other.jpg", d1 / "song1.jpg", d1 / "song1_work" / "thumb.jpg", lib / "thumb.jpg"):
    jpeg(p)
song("xss", xss_timeline(), {"title": IMG, "uploader": IMG, "url": "javascript:" + MARK,
                             "thumb": "javascript:" + MARK, "thumbnail": "javascript:" + MARK}, "x\n")
song("xssb", xss_attr_timeline(), {"title": "attr"})
song("broken", timeline(), {"title": "broken"})
(lib / "broken" / "broken.reference.json").write_text('{"bogus": 1}', encoding="utf-8")  # compare -> KeyError -> 500
(lib / ".hidden").mkdir()
(lib / ".hidden" / "secret.txt").write_text("secret", encoding="utf-8")
jpeg(lib / ".hidden" / "thumb.jpg")

# ------------------------------------------------------------------ 1. helpers (in-process)
print("== helpers")
check("defaults: 30 s timeout, 15 min, 100 MB, queue 8, TTL 1 h",
      server.LIMITS["timeout"] == 30 and server.Handler.timeout == 30 and server.LIMITS["max_duration"] == 900
      and server.LIMITS["max_filesize"] == 100 << 20 and server.LIMITS["max_queue"] == 8 and server.LIMITS["job_ttl"] == 3600)
VID = "dQw4w9WgXcQ"
CANON = f"https://www.youtube.com/watch?v={VID}"
for u in (CANON, f"youtu.be/{VID}?t=3", f"https://m.youtube.com/watch?v={VID}&list=RD{VID}&index=2",
          f"https://www.youtube.com/shorts/{VID}", f"https://music.youtube.com/watch?v={VID}&feature=share"):
    check(f"canonical URL: {u}", server.validate_url(u) == CANON, server.validate_url(u))
for u in ("https://www.youtube.com/playlist?list=PLabcdefghijk", "https://www.youtube.com/@somechannel",
          "https://www.youtube.com/redirect?q=http://127.0.0.1:1/", f"https://evil.example/watch?v={VID}",
          f"https://www.youtube.com@127.0.0.1:8797/watch?v={VID}", "http://127.0.0.1:8797\\@www.youtube.com/",
          f"https://www.youtube.com:8443/watch?v={VID}", "javascript:alert(1)//www.youtube.com/watch?v=" + VID,
          "https://www.youtube.com/watch?v=short", "", None, 42):
    check(f"URL rejected: {u!r}", raises(lambda: server.validate_url(u), ValueError))
ok_info = {"id": VID, "duration": 240, "live_status": "not_live", "filesize": 5 << 20}
check("normal video passes", server.video_problem(ok_info) is None)
for name, info, pat in (("live", dict(ok_info, is_live=True, live_status="is_live"), "直播"),
                        ("upcoming", dict(ok_info, live_status="is_upcoming"), "直播"),
                        ("unknown duration", dict(ok_info, duration=None), "長度"),
                        ("too long", dict(ok_info, duration=901), "太長"),
                        ("too big", dict(ok_info, filesize=101 << 20), "太大"),
                        ("playlist", {"_type": "playlist", "entries": []}, "播放清單")):
    check(f"video_problem: {name}", re.search(pat, server.video_problem(info) or "") is not None, server.video_problem(info))
check("yt-dlp match_filter uses the same limits", server._ydl_match_filter(dict(ok_info, duration=901)) and
      server._ydl_match_filter(dict(ok_info, duration=901), incomplete=True) is None)
o = server.ydl_opts()
check("ydl_opts: youtube extractor only, noplaylist, max_filesize",
      o["allowed_extractors"] == ["youtube"] and o["noplaylist"] and o["max_filesize"] == 100 << 20 and callable(o["match_filter"]))
import yt_dlp  # noqa: E402

jy = {"id": "t", "log": [], "kind": "test", "slug": None}
with yt_dlp.YoutubeDL(dict(server.ydl_opts(), logger=server._YdlLogger(jy))) as ydl:
    check("yt-dlp loads only the Youtube extractor", list(ydl._ies) == ["Youtube"], list(ydl._ies))
    for u in ("https://example.com/video.mp4", "https://www.youtube.com/playlist?list=PLabcdefghijk",
              "https://www.youtube.com/redirect?q=http%3A%2F%2F127.0.0.1%3A1%2F"):
        check(f"yt-dlp refuses offline: {u}", raises(lambda: ydl.extract_info(u, download=False), yt_dlp.utils.DownloadError))

vdir = ROOT / "vendor" / "signalsmith-stretch"
vsum = dict(reversed(m) for m in re.findall(r"^([0-9a-f]{64})  (\S+)$", (vdir / "VERSION.txt").read_text(encoding="utf-8"), re.M))
check("Z-07 vendor/signalsmith-stretch: VERSION.txt sha256 == the files in the repo",
      set(vsum) == {"SignalsmithStretch.mjs", "LICENSE.txt"}
      and all(hashlib.sha256((vdir / n).read_bytes()).hexdigest() == h for n, h in vsum.items()), str(vsum))
server.LIBRARY = lib
home = str(Path.home())
red = server.redact(f"open {lib / 'song1' / 'song1.mp3'} via {server.ROOT / 'analyze.py'} at {Path(home) / 'x.txt'} "
                    f"py {sys.executable} other D:\\private\\dir\\file.wav /home/bob/secret.py")
check("redact: no absolute paths left", home.lower() not in red.lower() and not re.search(r"[A-Za-z]:[\\/]", red)
      and "/home/bob" not in red and "<library>" in red and "file.wav" in red, red)
check("public_error: unexpected exception -> generic", server.public_error(KeyError(r"C:\x")) == server.GENERIC_ERROR)
check("public_error: our ValueError kept, paths redacted",
      server.public_error(ValueError(f"bad {lib / 'a.txt'}")) == "bad <library>\\a.txt".replace("\\", os.sep))
check("public_error: yt-dlp reason kept (first line, no ERROR:)",
      server.public_error(yt_dlp.utils.DownloadError("ERROR: [youtube] x: Video unavailable\nmore")) == "[youtube] x: Video unavailable")

server.LIMITS["max_queue"] = 2
server.JOBS.clear()
j1, j2 = server.new_job("download"), server.new_job("download")
over = None
try:
    server.new_job("download")
except server.HttpError as e:
    over = e.code
check("job queue cap -> 429", over == 429)
j1.update(status="done", finished=time.time() - server.LIMITS["job_ttl"] - 1)
check("finished job dropped after TTL", server.get_job(j1["id"]) is None and server.get_job(j2["id"]) is j2)
j3 = server.new_job("download")
check("queue frees up; job id is 128-bit", len(j3["id"]) == 32)
server.JOBS.clear()
server.LIMITS["max_queue"] = 8

jt = server.new_job("test")
err = io.StringIO()
code = ("import sys\nprint('[A1] working on', sys.executable, flush=True)\n"
        "def f():\n    raise RuntimeError('boom in ' + sys.executable)\nf()\n")
with contextlib.redirect_stderr(err):
    rc = server.run_proc(jt, [sys.executable, "-c", code], lambda line: server.job_log(jt, line))
log = "\n".join(jt["log"])
check("child traceback kept out of the job log", rc != 0 and "Traceback" not in log and 'File "' not in log
      and "RuntimeError: boom" in log and "[A1] working on" in log and sys.executable.lower() not in log.lower(), log)
check("child traceback written to the server log", "Traceback" in err.getvalue() and 'File "' in err.getvalue())
seen = []
real_run_proc = server.run_proc
server.run_proc = lambda job, cmd, on_line: seen.append(cmd) or 0
try:
    with contextlib.suppress(Exception):
        server.analyze_job("song1", "-dash title")(server.new_job("analyze", "song1"))
finally:
    server.run_proc = real_run_proc
check("title starting with '-' passed as --title=...", seen and "--title=-dash title" in seen[0] and "--title" not in seen[0], seen)
check("lang: 'auto' (the page's default) / missing -> auto, a code kept, anything else refused",
      server.body_lang({"lang": "auto"}) == "auto" and server.body_lang({}) == "auto" and server.body_lang({"lang": "zh"}) == "zh"
      and raises(lambda: server.body_lang({"lang": "<x>"}), ValueError) and raises(lambda: server.body_lang({"lang": 3}), ValueError))
server.JOBS.clear()

# ------------------------------------------------------------------ 2. HTTP (real server process)
print("== HTTP")
slog = open(tmp / "server.log", "w", encoding="utf-8")
env = dict(os.environ, PYTHONIOENCODING="utf-8")
srv = subprocess.Popen([sys.executable, str(ROOT / "server.py"), "--port", str(P), "--quiet", "--library", str(lib),
                        "--timeout", "2"], cwd=str(ROOT), env=env, stdout=slog, stderr=slog)
evil_hits: list[str] = []
EVIL_PAGE = """<!doctype html><body><iframe id="f" src="%s/show.html" width="300" height="200"></iframe><script>
const w = window.open('%s/show.html?audience=1', 'aud');
setTimeout(() => { try{ w.postMessage({__karastrum:1, type:'tl', tl:%s}, '*'); document.body.dataset.sent = '1'; }
                   catch(e){ document.body.dataset.sent = 'error ' + e; } }, 2500);
</script>""" % (BASE, BASE, json.dumps(xss_timeline()))


class Evil(BaseHTTPRequestHandler):
    def do_GET(self):
        evil_hits.append(self.path)
        if self.path.startswith("/key.json"):
            body, ct = json.dumps(timeline(key=IMG)).encode(), "application/json"
        elif self.path.startswith("/ts.json"):
            body, ct = json.dumps(timeline(time_signature=IMG, capo=IMG)).encode(), "application/json"
        else:
            body, ct = EVIL_PAGE.encode(), "text/html"
        self.send_response(200)
        self.send_header("Content-Type", ct)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class EvilServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass  # the browser drops connections when the test moves on


evil = EvilServer(("127.0.0.1", EP), Evil)
threading.Thread(target=evil.serve_forever, daemon=True).start()


def req(method, path, headers=None, body=None, timeout=10):
    c = http.client.HTTPConnection("127.0.0.1", P, timeout=timeout)
    try:
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    finally:
        c.close()


def raw(data: bytes, timeout=5.0):
    """Send raw bytes, return (response bytes, seconds until the server closed or the timeout)."""
    s = socket.create_connection(("127.0.0.1", P))
    s.settimeout(timeout)
    t0, out = time.time(), b""
    try:
        s.sendall(data)
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            out += chunk
    except (socket.timeout, ConnectionError):
        pass
    finally:
        s.close()
    return out, time.time() - t0


def post(path, obj, headers=None):
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    return req("POST", path, h, json.dumps(obj).encode())


try:
    for _ in range(100):
        try:
            urllib.request.urlopen(BASE + "/api/library", timeout=1).read()
            break
        except OSError:
            time.sleep(0.1)

    # ---- headers
    for page in ("/", "/index.html", "/player.html", "/show.html", "/download.html", "/export.html"):
        st, h, body = req("GET", page)
        html = body.decode("utf-8")
        scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
        csp = h.get("content-security-policy", "")
        script_src = next((d for d in csp.split(";") if d.strip().startswith("script-src")), "")
        want = ["'sha256-%s'" % base64.b64encode(hashlib.sha256(s.encode()).digest()).decode() for s in scripts]
        check(f"{page}: 200 + CSP hash of its inline script", st == 200 and scripts and all(w in script_src for w in want), script_src[:90])
        toks = script_src.split()[1:]
        wasm_page = page in ("/player.html", "/show.html")
        check(f"{page}: no unsafe-inline/eval for scripts, frame-ancestors 'self'",
              all(t in ("'self'", "'wasm-unsafe-eval'") or t.startswith("'sha256-") for t in toks) and "frame-ancestors 'self'" in csp and "object-src 'none'" in csp,
              script_src[:120])
        check(f"Z-01 {page}: 'wasm-unsafe-eval' {'only here' if wasm_page else 'absent'} (no 'unsafe-eval' / 'unsafe-inline' / blob: / data:)",
              ("'wasm-unsafe-eval'" in toks) == wasm_page and not any(t in ("'unsafe-eval'", "'unsafe-inline'") or t.startswith(("blob:", "data:")) for t in toks))
        check(f"{page}: XFO / nosniff / Referrer-Policy / COOP",
              h.get("x-frame-options") == "SAMEORIGIN" and h.get("x-content-type-options") == "nosniff"
              and h.get("referrer-policy") == "no-referrer" and h.get("cross-origin-opener-policy") == "same-origin")
        check(f"{page}: Server header without Python version", h.get("server") == "AutoStrum/1", h.get("server"))
    st, h, body = req("GET", "/api/library")
    check("API: JSON + nosniff + locked-down CSP", st == 200 and h.get("x-content-type-options") == "nosniff"
          and h.get("content-security-policy", "").startswith("default-src 'none'") and h.get("server") == "AutoStrum/1")
    check("/api/library lists the songs", sorted(e["slug"] for e in json.loads(body)) == ["broken", "song1", "xss", "xssb"])
    thumbs = {e["slug"]: e.get("thumb") for e in json.loads(body)}
    check("/api/library thumb: same-origin library/<slug>/thumb.jpg only where the file exists (meta.json values ignored)",
          thumbs == {"song1": "/library/song1/thumb.jpg", "xss": None, "xssb": None, "broken": None}, str(thumbs))
    st, _, body = req("GET", "/api/song/xss")
    check("/api/song thumb: a hostile meta.json 'thumb' is replaced by the server's own value", st == 200 and json.loads(body)["thumb"] is None)

    # ---- static whitelist
    blocked = ["/server.py", "/analyze.py", "/PROGRESS.md", "/README.md", "/music_answer", "/download_for_me",
               "/requirements.txt", "/start.bat", "/tests/security_e2e.py", "/docs/api.md", "/karastrum/__init__.py",
               "/.git", "/.git/HEAD", "/GIT~1", "/GIT~1/HEAD", "/GIT~1/config", "/.gitignore", "/GITIGN~1", "/GITATT~1",
               "/.venv/pyvenv.cfg", "/VENV~1/pyvenv.cfg", "/server.py.", "/server.py%20", "/server.py::$DATA",
               "/index.html.", "/INDEX.HTML", "/index.html::$DATA", "/%2e%2e/%2e%2e/Windows/win.ini", "/C:/Windows/win.ini",
               "/library/", "/library/song1/", "/library/song1/meta.json", "/library/song1/song1_work/asr.json",
               "/library/song1/SONG1_~1/asr.json", "/library/broken/broken.reference.json", "/library/HIDDEN~1/secret.txt",
               "/library/.hidden/secret.txt", "/library/song1/song1.mp3.", "/library/song1/song1.mp3%20",
               "/library/song1/song1.mp3::$DATA", "/library/SONG1/SONG1.mp3", "/library/song1/song1.MP3",
               "/library/song1/xss.mp3", "/library/song1/../xss/xss.mp3", "/library/..%2fserver.py", "/library/..%5cserver.py",
               "/LIBRARY/song1/song1.mp3", "/favicon.ico/../server.py", "//server.py",
               "/%5c%5c127.0.0.1%5cc$%5cWindows%5cwin.ini", "/index.html/", "/library/song1/song1.timeline.json/x"]
    bad = [(p, s) for p in blocked for s in [req("GET", p)[0]] if s != 404]
    check(f"static whitelist: {len(blocked)} non-whitelisted paths are 404", not bad, str(bad))
    # thumbnails: exactly library/<slug>/thumb.jpg; other pictures in the same folder, other names / spellings: 404
    T = "/library/song1/"
    blocked_t = [T + "other.jpg", T + "song1.jpg", T + "THUMB.JPG", T + "Thumb.jpg", T + "thumb.JPG", T + "thumb.jpeg",
                 T + "thumb.png", T + "thumb.jpg.", T + "thumb.jpg%20", T + "thumb.jpg::$DATA", T + "thumb.jpg%00", T + "THUMB~1.JPG",
                 T + "thumb.jpg/", T + "thumb.jpg/x", T + "song1_work/thumb.jpg", T + "SONG1_~1/thumb.jpg", T + "../song1/thumb.jpg",
                 T + "..%2fsong1%2fthumb.jpg", T + "%2e%2e/song1/thumb.jpg", "/library/song1/../../library/song1/thumb.jpg",
                 "/library/..%2fthumb.jpg", "/library/thumb.jpg", "/library/.hidden/thumb.jpg", "/library/HIDDEN~1/thumb.jpg",
                 "/library/SONG1/thumb.jpg", "/LIBRARY/song1/thumb.jpg", "/library/xss/thumb.jpg", "/library/nosuch/thumb.jpg",
                 "/thumb.jpg", "/library/song1/song1.mp3/thumb.jpg"]
    bad = [(p, s) for p in blocked_t for s in [req("GET", p)[0]] if s != 404]
    check(f"thumbnail whitelist: {len(blocked_t)} other images / spellings / '../' are 404", not bad, str(bad))
    for p, ct in (("/library/song1/song1.mp3", "audio/mpeg"), ("/library/song1/song1.timeline.json", "application/json"),
                  ("/library/song1/song1.lyrics.txt", "text/plain"), ("/library/song1/thumb.jpg", "image/jpeg")):
        st, h, _ = req("GET", p)
        check(f"whitelisted: {p}", st == 200 and h.get("content-type", "").startswith(ct), f"{st} {h.get('content-type')}")
    st, h, b = req("GET", "/library/song1/thumb.jpg")
    check("thumb.jpg: the file itself, CSP_OTHER + nosniff", b == (d1 / "thumb.jpg").read_bytes()
          and h.get("content-security-policy") == server.CSP_OTHER and h.get("x-content-type-options") == "nosniff")
    st, h, b = req("GET", "/library/song1/song1.mp3", {"Range": "bytes=0-99"})
    check("Range request still works", st == 206 and len(b) == 100 and h.get("content-range", "").startswith("bytes 0-99/"))
    # ---- vendor files (the pitch shifter, docs/licensing.md): exact paths only
    V = "/vendor/signalsmith-stretch/"
    for p, ct in ((V + "SignalsmithStretch.mjs", "text/javascript"), (V + "LICENSE.txt", "text/plain"), (V + "LICENSE.txt?v=1", "text/plain")):
        st, h, b = req("GET", p)
        check(f"Z-03 whitelisted vendor file: {p} (type, CSP_OTHER, nosniff)", st == 200 and h.get("content-type", "").startswith(ct)
              and h.get("content-security-policy") == server.CSP_OTHER and h.get("x-content-type-options") == "nosniff", f"{st} {h.get('content-type')}")
    st, h, b = req("GET", V + "LICENSE.txt")
    check("Z-03 LICENSE.txt readable, MIT, names the copyright holder", st == 200 and b"MIT License" in b and b"Signalsmith Audio" in b)
    blocked_v = ["/vendor", "/vendor/", "/vendor/signalsmith-stretch", V, V + "VERSION.txt", V + "../server.py", V + "../../server.py",
                 V + "..%2f..%2fserver.py", V + "%2e%2e/%2e%2e/server.py", "/vendor/%2e%2e/server.py", V + "..%5c..%5cserver.py",
                 "/VENDOR/signalsmith-stretch/SignalsmithStretch.mjs", "/Vendor/signalsmith-stretch/LICENSE.txt", V + "signalsmithstretch.mjs",
                 V + "SIGNALSMITHSTRETCH.MJS", V + "license.txt", "/vendor/SIGNAL~1/SignalsmithStretch.mjs", "/VENDOR~1/signalsmith-stretch/LICENSE.txt",
                 V + "SIGNAL~1.MJS", V + "LICENS~1.TXT", V + "VERSION~1.TXT", V + "SignalsmithStretch.mjs/", V + "SignalsmithStretch.mjs.",
                 V + "SignalsmithStretch.mjs%20", V + "SignalsmithStretch.mjs::$DATA", V + "LICENSE.txt/x", V + "LICENSE.txt%00",
                 V + "SignalsmithStretch.js", V + "package.json", "/vendor/signalsmith-stretch/SignalsmithStretch.mjs%2f"]
    bad = [(p, s) for p in blocked_v for s in [req("GET", p)[0]] if s != 404]
    check(f"Z-04 vendor/: {len(blocked_v)} other spellings / folders / VERSION.txt are 404", not bad, str(bad))
    st, _, _ = req("GET", "/favicon.ico")
    check("favicon -> 204", st == 204)
    st, _, b = req("GET", "//?/C:/Windows/win.ini")  # http.server folds "//" to "/": this is "/" + a query string
    check("//?/C:/... is just the home page", st == 200 and b == req("GET", "/")[2])

    # ---- request handling
    R = b"POST /api/info HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
    out, dt = raw(R + b"Content-Length: -1\r\n\r\n")
    check("Content-Length -1 -> 400 at once (no read-until-EOF)", out.startswith(b"HTTP/1.1 400") and dt < 1.5, f"{out[:40]!r} {dt:.1f}s")
    for v in (b"abc", b"+5", b"1e3", b"5, 5", b" 0x10"):
        out, _ = raw(R + b"Content-Length: " + v + b"\r\n\r\n")
        check(f"Content-Length {v.decode()!r} -> 400", out.startswith(b"HTTP/1.1 400"), out[:40])
    out, _ = raw(R + b"Content-Length: 2\r\nContent-Length: 2\r\n\r\n{}")
    check("duplicate Content-Length -> 400", out.startswith(b"HTTP/1.1 400"), out[:40])
    out, _ = raw(R + b"\r\n")
    check("missing Content-Length -> 411", out.startswith(b"HTTP/1.1 411"), out[:40])
    out, _ = raw(R + b"Content-Length: 2000000\r\n\r\n")
    check("2 MB Content-Length -> 413 without reading", out.startswith(b"HTTP/1.1 413"), out[:40])
    out, _ = raw(R + b"Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n")
    check("Transfer-Encoding -> 501", out.startswith(b"HTTP/1.1 501"), out[:40])
    for ct in ("text/plain; x=application/json", "application/jsonx", "text/plain", "application/x-www-form-urlencoded"):
        st, _, b = req("POST", "/api/info", {"Content-Type": ct}, b'{"url":"https://evil.example/"}')
        check(f"Content-Type {ct!r} -> 415", st == 415, f"{st} {b[:60]!r}")
    st, _, b = req("POST", "/api/info", {"Content-Type": "application/json; charset=utf-8"}, b'{"url":"https://evil.example/"}')
    check("application/json; charset=utf-8 accepted (then URL check -> 400)", st == 400 and "youtube" in json.loads(b)["error"])
    for origin in ("http://evil.example", "null", f"http://127.0.0.1:{EP}", "http://localhost:1"):
        st, _, _ = post("/api/info", {"url": "x"}, {"Origin": origin})
        check(f"Origin {origin} -> 403", st == 403)
    st, _, _ = post("/api/info", {"url": "https://evil.example/"}, {"Origin": BASE})
    check("own Origin accepted", st == 400)
    st, _, _ = req("GET", "/api/song/song1?fetch=1", {"Sec-Fetch-Site": "same-site"})
    check("?fetch=1 from another port (same-site) -> 403", st == 403)
    st, _, b = post("/api/download", {"url": "https://www.youtube.com/playlist?list=PLabcdefghijk"})
    check("download of a playlist URL refused up front", st == 400 and "單一影片" in json.loads(b)["error"])
    st, _, b = post("/api/download", {"url": "https://evil.example/x"})
    check("download of another site refused", st == 400)
    st, _, b = post("/api/nope", {})
    check("unknown POST endpoint -> 404", st == 404)
    st, _, b = req("POST", "/api/info", {"Content-Type": "application/json", "Content-Length": "5"}, b"{bad}")
    check("bad JSON -> 400, short message", st == 400 and json.loads(b)["error"] == "JSON 格式不正確")
    st, _, b = req("GET", "/api/compare/broken")
    e = json.loads(b).get("error", "")
    check("500 body is generic (no exception text, no paths)", st == 500 and "KeyError" not in e and "Traceback" not in e
          and ":\\" not in e and str(tmp) not in e, e)
    slog.flush()
    time.sleep(0.3)
    slog_text = (tmp / "server.log").read_text(encoding="utf-8", errors="replace")
    check("...while the server log has the traceback", "Traceback" in slog_text and "KeyError" in slog_text)
    st, _, _ = req("GET", "/api/jobs/0123456789abcdef0123456789abcdef")
    check("unknown job -> 404", st == 404)

    # ---- 存回曲庫 (the player's save button = POST /api/song/<slug>/timeline, docs/api.md): a song made just for this, removed after
    sv_dir = song("save1", timeline(), {"title": "save"})
    sv_tl, sv_orig = sv_dir / "save1.timeline.json", sv_dir / "save1.timeline.orig.json"
    sv_before = sv_tl.read_bytes()
    good = timeline(edited=True, sections=[{"name": "Verse", "label": "Verse", "start": 0.0, "end": 6.0, "strum_user": {"pattern": "D-D-DUDU", "grid": 8}}])
    good["bars"][1].update(chord="F#m7", chord_changes=[{"at_beat": 0, "chord": "F#m7"}])

    def hostile(edit):
        t = json.loads(json.dumps(good))
        edit(t)
        return t

    def bar_strum(**ev):
        return {"grid": 8, "conf": 0.8, "style": "strum", "pattern": "D-------", "events": [dict({"t": 0.0, "slot": 0, "dir": "D", "kind": "strum", "conf": 0.9}, **ev)]}

    cases = {
        "strum_user markup": lambda t: t["sections"][0].update(strum_user=IMG),
        "strum_user.pattern markup": lambda t: t["sections"][0].update(strum_user={"pattern": IMG, "grid": 8}),
        "strum_user.grid": lambda t: t["sections"][0].update(strum_user={"pattern": "D-D-DUDU", "grid": IMG}),
        "sections[].strum.pattern": lambda t: t["sections"][0].update(strum={"pattern": IMG, "grid": 8, "source": "auto", "confidence": 0.9, "level": "high"}),
        "sections[].strum.source": lambda t: t["sections"][0].update(strum={"pattern": "D-DU-UDU", "grid": 8, "source": IMG, "confidence": 0.9, "level": "high"}),
        "sections[].strum.confidence string": lambda t: t["sections"][0].update(strum={"pattern": "D-DU-UDU", "grid": 8, "source": "auto", "confidence": IMG, "level": "high"}),
        "section name an object": lambda t: t["sections"][0].update(name={"x": IMG}),
        "sections not a list": lambda t: t.update(sections=IMG),
        "strum_analysis.error markup": lambda t: t.update(strum_analysis={"version": 1, "source": "none", "reason": "error", "error": IMG}),
        "strum_analysis.source": lambda t: t.update(strum_analysis={"version": 1, "source": IMG}),
        "bars[].strum.events[].kind": lambda t: t["bars"][0].update(strum=bar_strum(kind=IMG)),
        "bars[].strum.events[].dir": lambda t: t["bars"][0].update(strum=bar_strum(dir=IMG)),
        "bars[].strum.events[].slot": lambda t: t["bars"][0].update(strum=bar_strum(slot="0")),
        "bars[].strum.pattern": lambda t: t["bars"][0].update(strum=dict(bar_strum(), pattern=IMG)),
        "every strum field a payload (xss_strum_timeline)": lambda t: t.update(xss_strum_timeline()),
        "bar without beats": lambda t: t["bars"][0].update(beats=IMG),
        "chord_changes at_beat markup": lambda t: t["bars"][0].update(chord_changes=[{"at_beat": IMG, "chord": "C"}]),
    }
    bad = []
    for name, edit in cases.items():
        st, _, b = post("/api/song/save1/timeline", {"timeline": hostile(edit)}, {"Origin": BASE})
        if st != 400 or sv_tl.read_bytes() != sv_before or sv_orig.exists() or "<img" in b.decode("utf-8", "replace"):
            bad.append((name, st, b[:120]))
    check(f"Z-08 存回: hostile / malformed fields refused with 400 ({len(cases)} cases), the library untouched, no backup made, the payload not echoed",
          not bad, str(bad[:3]))
    st1, _, _ = post("/api/song/save1/timeline", {"timeline": good}, {"Origin": "http://evil.example"})
    st2, _, _ = req("POST", "/api/song/save1/timeline", {"Content-Type": "text/plain", "Origin": BASE}, json.dumps({"timeline": good}).encode())
    st3, _, _ = post("/api/song/save1/timeline", {"timeline": good}, {"Origin": f"http://127.0.0.1:{EP}"})
    check("Z-09 存回 from another site (Origin) -> 403, text/plain (CORS-simple) -> 415, the library untouched",
          [st1, st2, st3] == [403, 415, 403] and sv_tl.read_bytes() == sv_before and not sv_orig.exists(), f"{st1} {st2} {st3}")
    st, _, b = post("/api/song/save1/timeline", {"timeline": good}, {"Origin": BASE})
    saved1 = json.loads(sv_tl.read_text(encoding="utf-8"))
    good2 = json.loads(json.dumps(good))
    good2["bars"][2].update(chord="Bbmaj7", chord_changes=[{"at_beat": 0, "chord": "Bbmaj7"}])
    st_b, _, _ = post("/api/song/save1/timeline", {"timeline": good2}, {"Origin": BASE})
    check("Z-10 a valid save is stored (chord + override); the first save keeps the analysis as .timeline.orig.json, a second save keeps that backup",
          st == 200 and st_b == 200 and saved1["bars"][1]["chord"] == "F#m7" and saved1["sections"][0]["strum_user"] == {"pattern": "D-D-DUDU", "grid": 8}
          and json.loads(sv_tl.read_text(encoding="utf-8"))["bars"][2]["chord"] == "Bbmaj7" and sv_orig.read_bytes() == sv_before, f"{st} {st_b}")
    st_g, _, _ = req("GET", "/library/save1/save1.timeline.orig.json")
    st_r, _, _ = post("/api/song/save1/timeline", {"restore": True}, {"Origin": BASE})
    check("Z-11 the backup is not served (404); {restore: true} puts the analysis back byte for byte",
          st_g == 404 and st_r == 200 and sv_tl.read_bytes() == sv_before and not sv_orig.exists(), f"{st_g} {st_r}")
    shutil.rmtree(sv_dir, ignore_errors=True)

    # ---- timeouts / connection cap (server runs with --timeout 2)
    out, dt = raw(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n", timeout=10)
    check("half-sent headers: connection closed after the timeout", out == b"" and 1.5 < dt < 5, f"{dt:.1f}s")
    out, dt = raw(R + b"Content-Length: 50\r\n\r\n{\"url\":", timeout=10)
    check("half-sent body: connection closed after the timeout", out == b"" and 1.5 < dt < 5, f"{dt:.1f}s")
    socks = [socket.create_connection(("127.0.0.1", P)) for _ in range(20)]
    for k in socks:
        k.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n")
        k.settimeout(6)
    t0 = time.time()
    closed = 0
    for k in socks:
        try:
            closed += k.recv(10) == b""
        except (socket.timeout, ConnectionError):
            pass
        k.close()
    check("slowloris: 20 half-open connections all closed", closed == 20 and time.time() - t0 < 6, f"{closed}/20")
    socks = []
    for _ in range(server.LIMITS["max_connections"] + 8):  # one by one, so the OS listen backlog never overflows
        socks.append(socket.create_connection(("127.0.0.1", P)))
        time.sleep(0.01)
    time.sleep(0.3)
    held = dropped = 0
    for k in socks:
        k.setblocking(False)
        try:
            dropped += k.recv(10) == b""
        except BlockingIOError:
            held += 1  # accepted, a handler thread is waiting for the request
        except ConnectionError:
            dropped += 1
    for k in socks:
        k.close()
    check("connection cap: at most 64 handler threads, the rest dropped", held <= 64 and dropped >= 8, f"{held} held, {dropped} dropped")
    time.sleep(2.5)
    check("server still answers after the flood", req("GET", "/api/library")[0] == 200)

    # ------------------------------------------------------------------ 3. browser
    if not args.no_browser:
        print("== browser")
        from selenium import webdriver

        opt = webdriver.ChromeOptions()
        for a in ("--headless=new", "--window-size=1280,900", "--autoplay-policy=no-user-gesture-required",
                  "--disable-popup-blocking", "--no-first-run"):
            opt.add_argument(a)
        opt.set_capability("goog:loggingPrefs", {"browser": "ALL"})
        drv = webdriver.Chrome(options=opt)
        main = None

        def js(code, *a):
            return drv.execute_script(code, *a)

        def wait(cond, timeout=10.0, *a):
            t0 = time.time()
            while time.time() - t0 < timeout:
                try:
                    if js("return !!(" + cond + ")", *a):
                        return True
                except Exception:  # noqa: BLE001
                    pass
                time.sleep(0.15)
            return False

        def pwned():
            return js("return document.body.dataset.pwned || null")

        # <img> elements that are not the library's own thumbnails (same-origin library/<slug>/thumb.jpg in a .thumb / .th box)
        STRAY_IMG = ("return [...document.querySelectorAll('img:not(#pvThumb)')].filter(i => !(i.closest('.thumb, .th')"
                     " && new URL(i.src).origin === location.origin && /^\\/library\\/[A-Za-z0-9_-]+\\/thumb\\.jpg$/.test(new URL(i.src).pathname))).length")

        def csp_logs(entries):
            return [m["message"] for m in entries if "Content Security Policy" in m["message"] or "Refused to" in m["message"]]

        try:
            # ---- normal flow under CSP + whitelist
            drv.get(BASE + "/")
            main = drv.current_window_handle
            check("home: library cards", wait("document.querySelectorAll('#lib .card[data-slug]').length === 4"))
            check("home: song1 card shows its thumb.jpg (img-src 'self'), the others the placeholder",
                  wait("(i => i && i.complete && i.naturalWidth > 0)(document.querySelector('#lib .card[data-slug=song1] .thumb img'))", 10)
                  and js("return document.querySelectorAll('#lib .card .thumb img').length") == 1
                  and js("return new URL(document.querySelector('#lib .card[data-slug=song1] .thumb img').src).pathname") == "/library/song1/thumb.jpg")
            drv.get(BASE + "/#song=song1")
            check("workspace opens", wait("document.querySelector('#wsTitle').textContent === arguments[0]", 10, TITLE))
            check("workspace: lyrics loaded", wait("document.querySelector('#lyrics').value === arguments[0]", 5, LYRICS))
            check("workspace: YouTube link (https) shown", js("const a=document.querySelector('#wsSub a'); return a && a.href") == CANON)
            js("const a=document.querySelector('#wsAudio'); a.preload='auto'; a.load()")  # preload="none" on the page
            check("workspace: audio loads (media-src 'self')", wait("document.querySelector('#wsAudio').readyState >= 1", 10))
            href = js("return document.querySelector('#goPlayer').href")
            check("workspace: player link", "player.html?audio=%2Flibrary%2Fsong1" in href, href)
            drv.get(href)
            check("player: timeline + audio loaded", wait("!!TL && audio.readyState >= 1 && document.querySelector('#welcome').style.display === 'none'", 10))
            check("player: chord chart rendered", js("return document.querySelectorAll('#bars .bar').length") == 3)
            js("audio.play()")
            time.sleep(1.5)
            check("player: audio plays", js("return audio.currentTime") > 0.4, js("return audio.currentTime"))
            check("player: strum lane + meta", js("return document.querySelectorAll('#lane .slot').length") == 8
                  and "C" in js("return document.querySelector('#keyLab').textContent"))
            js("audio.pause(); document.querySelector('#showLink').click()")
            check("player -> show keeps the song", wait("location.pathname.endsWith('show.html') && !!TL", 10)
                  and "timeline=" in drv.current_url)
            check("show: lead sheet rendered", wait("document.querySelectorAll('#sheet .lyl').length === 2", 5))
            js("document.querySelector('#projBtn').click()")
            check("show: projection slide", wait("document.querySelector('#pSlide').textContent.length > 0", 5))
            js("document.querySelector('#pAud').click()")
            time.sleep(1.0)
            others = [h for h in drv.window_handles if h != main]
            check("show: audience window opened", len(others) == 1)
            if others:
                drv.switch_to.window(others[0])
                check("audience receives the song over postMessage/BroadcastChannel (COOP same-origin)",
                      wait("!!TL && TL.title === arguments[0] && SLIDES.length > 0", 10, TITLE))
                js("window.dispatchEvent(new MessageEvent('message', {data:{__karastrum:1, type:'tl', tl:arguments[0]}, origin:'http://evil.example', source:window.opener}))", xss_timeline())
                js("window.dispatchEvent(new MessageEvent('message', {data:{__karastrum:1, type:'tl', tl:arguments[0]}, origin:location.origin, source:window}))", xss_timeline())
                time.sleep(0.3)
                check("audience ignores messages from another origin / another window", js("return TL.title") == TITLE and not pwned())
                drv.switch_to.window(main)
                js("new BroadcastChannel('karastrum-show').postMessage({type:'state', idx:'1', mode:'auto', theme:'x\" onmouseover=\"alert(1)', "
                   "chords:true, kara:true, lps:'<b>', preview:true, blank:'yes', transpose:'<img src=x>', capo:'<img src=x onerror=alert(1)>'})")
                drv.switch_to.window(others[0])
                time.sleep(0.4)
                st_ = js("return [P.theme, P.lps, S.transpose, S.capo, P.idx, P.blank]")
                check("audience validates state messages", st_[5] is True and st_[0] in ("black", "dark", "light")
                      and st_[1] in (1, 2) and st_[2] == 0 and st_[3] == 0 and isinstance(st_[4], int) and not pwned(), st_)
                drv.close()
                drv.switch_to.window(main)
            drv.get(BASE + "/download.html")
            check("download page: library list", wait("document.querySelectorAll('#lib .item').length === 4", 10))
            js("document.querySelector('#lib .item[data-slug=song1] .pick').click()")
            check("download page: saved lyrics read from /library/song1/song1.lyrics.txt",
                  wait("document.querySelector('#lyrics').value === arguments[0]", 5, LYRICS))
            js("localStorage.removeItem('autostrum.export.sel'); localStorage.removeItem('autostrum.export.tab')")
            drv.get(BASE + "/export.html?slug=song1")
            check("export page: formats + PDF (the sheet tab's default) preview under the CSP: sandboxed static iframe",
                  wait("ST.info && cur() && cur().id === 'pdf' && document.querySelector('#pvBody iframe')"
                       " && document.querySelector('#pvBody iframe').getAttribute('sandbox') === ''"
                       " && document.querySelector('#pvBody iframe').srcdoc.includes('你好世界')", 10))
            drv.get(BASE + "/export.html?slug=song1&fmt=mst")
            check("export page: text preview (.mst picked explicitly) under the CSP",
                  wait("document.querySelector('#pvText') && document.querySelector('#pvText').textContent.includes('你好世界')", 10))
            drv.get(BASE + "/export.html?slug=xss")
            check("export page: hostile title shown as text", wait("!!ST.info", 10) and not pwned()
                  and js("return document.querySelectorAll('img').length") == 0)
            normal_logs = csp_logs(drv.get_log("browser"))
            check("normal flow: no CSP violations", not normal_logs, "; ".join(normal_logs)[:300])

            # ---- the pitch shifter under the CSP (Z-05) and a tampered autostrum.keys (Z-06)
            hook = drv.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source":
                "window.__csp = []; document.addEventListener('securitypolicyviolation', e => __csp.push(e.violatedDirective + ' ' + e.blockedURI));"
                "window.__errs = []; addEventListener('error', e => __errs.push(String(e.message))); addEventListener('unhandledrejection', e => __errs.push(String(e.reason)));"})["identifier"]
            try:
                for page in ("player", "show"):
                    drv.get(f"{BASE}/{page}.html?audio=/library/song1/song1.mp3&timeline=/library/song1/song1.timeline.json")
                    wait("!!TL && audio.readyState >= 1", 10)
                    drv.get_log("browser")
                    js("audio.play(); const a = document.querySelector('#aKey'); a.value = '2'; a.dispatchEvent(new Event('change'))")
                    ready = wait("__keys.state === 'ready'", 12)
                    time.sleep(1.0)
                    logs = csp_logs(drv.get_log("browser"))
                    viol = js("return [window.__csp, window.__errs]")
                    js("audio.pause()")
                    check(f"Z-05 {page}: the audio key shift runs under the CSP (same-origin worklet + WASM), no CSP violation",
                          ready and viol == [[], []] and not logs, f"{js('return __keys.state')} {viol} {logs[:2]}")
                songs = {f"s{i}": ({"t": i % 13 - 6, "s": None, "at": i} if i % 3 == 0 else {"t": "x", "s": {"a": 1}, "at": "y"}) for i in range(30000)}
                songs["__proto__"] = {"t": 1, "s": None}
                songs["song1"] = {"t": 2, "s": 99}
                bad = []
                for junk, want_t in ((json.dumps({"v": 1, "songs": songs}), 0), ("[]", 0), ('"x"', 0), ('{"v":1,"songs":"x"}', 0),
                                     ('{"v":1,"songs":{"song1":[1,2]}}', 0), ("null", 0), ("{", 0),
                                     ('{"v":1,"songs":{"song1":{"t":-2,"s":null,"at":"<img src=x onerror=alert(1)>"}}}', -2)):
                    js("localStorage.setItem('autostrum.keys', arguments[0])", junk)
                    drv.get(f"{BASE}/player.html?audio=/library/song1/song1.mp3&timeline=/library/song1/song1.timeline.json")
                    ok = wait("!!TL", 10)
                    k = js("return [__keys.transpose, __keys.shapeMode, window.__errs]")
                    js("const s = document.querySelector('#shapeKey'); s.value = '0'; s.dispatchEvent(new Event('change'))")
                    n = js("try{ return Object.keys(JSON.parse(localStorage.getItem('autostrum.keys')).songs).length; }catch(e){ return -1; }")
                    if not ok or k != [want_t, "follow", []] or not (0 < n <= 200) or pwned():
                        bad.append((junk[:40], ok, k, n))
                check("Z-06 tampered autostrum.keys (30000 entries, wrong types, broken JSON): no crash, bad records ignored, pruned to <= 200",
                      not bad, str(bad[:3]))
            finally:
                drv.execute_cdp_cmd("Page.removeScriptToEvaluateOnNewDocument", {"identifier": hook})

            # ---- hostile timeline from another site
            drv.get(f"{BASE}/player.html?audio=/library/song1/song1.mp3&timeline={EVIL}/key.json")
            time.sleep(2)
            check("player ?timeline=<other site>: refused, nothing fetched", not pwned() and js("return TL") is None
                  and not any(p.startswith("/key.json") for p in evil_hits), str(evil_hits))
            drv.get(f"{BASE}/player.html?audio={BASE}/library/song1/song1.mp3&timeline={BASE}/library/song1/song1.timeline.json")
            check("player: absolute same-origin URLs still accepted", wait("!!TL", 5))
            drv.get(f"{BASE}/show.html?timeline={EVIL}/ts.json")
            time.sleep(2)
            check("show ?timeline=<other site>: refused, nothing fetched", not pwned() and js("return TL") is None
                  and not any(p.startswith("/ts.json") for p in evil_hits), str(evil_hits))

            # ---- hostile timeline in the library (same origin): escaped, shown as text
            drv.get(f"{BASE}/player.html?audio=/library/xss/xss.mp3&timeline=/library/xss/xss.timeline.json")
            check("player loads the hostile timeline", wait("!!TL", 5))
            time.sleep(1.5)
            check("player: payload not executed, no element injected", not pwned() and js("return document.querySelectorAll('img').length") == 0)
            check("player: key / title shown as text", js("return document.querySelector('#meta').textContent").count("<img src=x") >= 2)
            check("player: section label shown as text", "<img src=x" in js("return document.querySelector('#bars .bar .s').textContent"))
            check("player: numeric fields sanitised", js("return [TL.time_signature, TL.capo, TL.strum, TL.tempo]") == [None, None, None, None])
            k6 = js("""return [['#aKey', '#shapeKey', '#capo', '#keyNote'].map(s => [...document.querySelector(s).querySelectorAll('*')]
                .filter(e => !['OPTION', 'OPTGROUP', 'SPAN', 'BUTTON', 'BR'].includes(e.tagName)).length),
                document.querySelectorAll('#aKey option').length, document.querySelector('#keyNote').textContent]""")
            check("Z-06 player: hostile key -> key selects and #keyNote hold text only (read as C for the choices)",
                  k6[0] == [0, 0, 0, 0] and k6[1] == 13 and "<img src=x" in k6[2] and not pwned()
                  and js("return document.querySelector('#aKey').selectedOptions[0].textContent") == "C（原調）", str(k6))
            drv.get(f"{BASE}/show.html?audio=/library/xss/xss.mp3&timeline=/library/xss/xss.timeline.json")
            check("show loads the hostile timeline", wait("!!TL && document.querySelectorAll('#sheet .lyl').length > 0", 5))
            js("document.querySelector('#projBtn').click(); if(!P.chords) document.querySelector('#pChords').click(); gotoSlide(0)")
            time.sleep(1.5)
            check("show: payload not executed, no element injected", not pwned() and js(STRAY_IMG) == 0)
            check("show: key / section / title / word shown as text",
                  "<img src=x" in js("return document.querySelector('#sMeta').textContent")
                  and "<img src=x" in js("return document.querySelector('#sheet h3').textContent")
                  and "<img src=x" in js("return document.querySelector('#pSlide').textContent")
                  and "<img src=x" in js("return document.querySelector('#sheet .lyl').textContent"))
            drv.get(f"{BASE}/show.html?timeline=/library/xssb/xssb.timeline.json")
            check("show loads the attribute-payload timeline", wait("!!TL", 5))
            time.sleep(1)
            check("show: data-t attribute payload stays inside the attribute", not pwned()
                  and js(STRAY_IMG) == 0
                  and js("return [...document.querySelectorAll('[data-t]')].some(e => e.dataset.t.includes('<img'))"))
            drv.get(BASE + "/#song=xss")
            check("home: hostile song opens", wait("document.querySelector('#wsTitle').textContent.includes('<img')", 10))
            time.sleep(1)
            check("home: titles escaped, javascript: URL not linked", not pwned()
                  and js(STRAY_IMG) == 0
                  and js("return [...document.querySelectorAll('img')].every(i => !/^javascript:/i.test(i.getAttribute('src') || ''))")
                  and js("const t = document.querySelector('#wsThumb'); return !t.hidden && !t.querySelector('img') && !t.classList.contains('fetch')")
                  and js("return document.querySelectorAll('#wsSub a').length") == 0
                  and "<img src=x" in js("return document.querySelector('#lib .card[data-slug=xss] .ct').textContent"))
            drv.get(BASE + "/download.html")
            wait("document.querySelectorAll('#lib .item').length === 4", 10)
            js("document.querySelector('#lib .item[data-slug=xss] .pick').click()")
            time.sleep(1)
            check("download: titles escaped, javascript: URL not linked", not pwned()
                  and js("return document.querySelectorAll('img:not(#pvThumb)').length") == 0
                  and js("return document.querySelectorAll('#songSub a').length") == 0)

            # ---- hostile strum fields (docs/strum.md), loaded through the file picker: escaped / cleaned, never run
            STRUM_CLEAN = """const s = TL.sections, a = TL.strum_analysis, b = TL.bars[0].strum, e = b.events;
                return [s[0].strum === undefined, s[0].strum_user === undefined, s[1].strum.source, s[1].strum.level, s[1].strum.style,
                  s[1].strum.detected, s[1].strum.reason === undefined, s[1].strum_user === undefined, s[2].strum.reason === undefined,
                  JSON.stringify(s[2].strum_user), a.source, a.reason === undefined, a.grid === undefined, a.swing, b.style, b.pattern,
                  e[0].dir, e[0].kind, e[1].conf, e[1].vel === undefined]"""
            STRUM_WANT = [True, True, "preset", "high", "strum", None, True, True, True, '{"pattern":"D-D-DUDU","grid":8}',
                          "guitar_stem", True, True, 0.5, "strum", "", None, "strum", 0.5, True]
            for k, src in enumerate(("guitar_stem", None)):
                sp = tmp / f"strum_xss{k}.timeline.json"
                sp.write_text(json.dumps(xss_strum_timeline(src), ensure_ascii=False), encoding="utf-8")
                for page in ("player", "show"):
                    drv.get(f"{BASE}/{page}.html")
                    js("document.querySelectorAll('input[type=file]').forEach(e => e.hidden = false)")
                    drv.find_element("id", "fileJson").send_keys(str(sp))
                    loaded = wait("!!TL && TL.title === 'strum'", 5)
                    if page == "player" and loaded:   # every mode, every bar, the override dialog for every section
                        js("""for(const m of ['section', 'bars', 'fixed']){ setStrumMode(m); for(const t of [0.5, 2.5, 4.5]){ D.laneBar = -1; updateStrum(t); } }
                              setStrumMode('section'); D.laneBar = -1; updateStrum(4.5);
                              window.__strumUi = [document.querySelectorAll('#lane .slot').length, document.querySelector('#strum').classList.contains('sx'),
                                document.querySelector('#patLabel').textContent];
                              openStrumDlg(); [0, 1, 2].forEach(i => sdLoad(i));
                              document.querySelector('#strumDlg').close(); renderChart();""")
                    elif loaded:
                        js("document.querySelector('#projBtn').click(); for(let i = 0; i < SLIDES.length; i++) gotoSlide(i);")
                    time.sleep(0.5)
                    got = js(STRUM_CLEAN) if loaded else None
                    want = STRUM_WANT if src else STRUM_WANT[:10] + ["none"] + STRUM_WANT[11:]
                    check(f"{page}: hostile strum fields (strum_analysis.source={'ok' if src else 'payload'}) cleaned, nothing injected or shown",
                          loaded and not pwned() and js(STRAY_IMG) == 0
                          and "<img" not in js("return [...document.querySelectorAll('main, #strumDlg, #proj, header')].map(e => e.textContent).join(' ')")
                          and got == want, f"{got}")
                    if page == "player" and loaded and src:
                        ui = js("return window.__strumUi")
                        check("player: strum ui rendered from the cleaned fields", ui == [8, True, "刷法 D-D-DUDU"], str(ui))

            # ---- CSP is a second line of defence: injected handlers do not run even if markup gets in
            drv.get(BASE + "/player.html")
            drv.get_log("browser")
            js("document.body.insertAdjacentHTML('beforeend', '<img id=probe src=x onerror=\"document.body.dataset.csp=1\">');"
               "const a=document.createElement('a'); a.href='javascript:document.body.dataset.csp=2'; document.body.appendChild(a); a.click();")
            time.sleep(1)
            logs = csp_logs(drv.get_log("browser"))
            check("CSP blocks an injected onerror handler / javascript: URL", js("return document.body.dataset.csp || null") is None
                  and js("return !!document.querySelector('#probe')") and logs, "; ".join(logs)[:200])

            # ---- another site: cross-origin postMessage into the audience window, framing
            drv.get(EVIL + "/attacker.html")
            time.sleep(5)
            frame_logs = [m["message"] for m in drv.get_log("browser") if "frame-ancestors" in m["message"] or "X-Frame-Options" in m["message"]]
            aud = None
            for hnd in drv.window_handles:
                drv.switch_to.window(hnd)
                if "audience=1" in drv.current_url:
                    aud = hnd
                    check("audience window opened by another site: no payload, no timeline", not pwned() and js("return TL") is None)
            check("attacker could open the audience window", aud is not None)
            check("show.html refused inside a cross-origin iframe", bool(frame_logs), "no frame-ancestors / XFO console message")
        finally:
            drv.quit()
finally:
    srv.terminate()
    try:
        srv.wait(5)
    except subprocess.TimeoutExpired:
        srv.kill()
    evil.shutdown()
    slog.close()
    shutil.rmtree(tmp, ignore_errors=True)

# ------------------------------------------------------------------ 3. analysis switch (strum) + unchanged lyrics
print("== analysis switch")
tmp3 = Path(tempfile.mkdtemp(prefix="karastrum_sec3_"))
lib3 = tmp3 / "library"
s3 = lib3 / "song3"
s3.mkdir(parents=True)
(s3 / "song3.mp3").write_bytes(b"ID3" + b"\0" * 64)
(s3 / "meta.json").write_text(json.dumps({"slug": "song3", "title": "song3", "duration": 6}), encoding="utf-8")
seen = []
real_run_proc = server.run_proc
server.run_proc = lambda job, cmd, on_line: seen.append(cmd) or 0
try:
    for on in (False, True):
        with contextlib.suppress(Exception):  # no timeline.json is written: JobError after the command
            server.analyze_job("song1", None, "auto", on)(server.new_job("analyze", "song1"))
    with contextlib.suppress(Exception):
        server.analyze_job("song1", None)(server.new_job("analyze", "song1"))
finally:
    server.run_proc = real_run_proc
    server.JOBS.clear()
flags = [[a for a in c if a.startswith("--strum-analysis")] for c in seen]
check("analyze_job: --strum-analysis always explicit (off / on / default off)",
      flags == [["--strum-analysis=off"], ["--strum-analysis=on"], ["--strum-analysis=off"]], str(flags))
check("strum: missing -> false, booleans kept, anything else refused",
      server.body_strum({}) is False and server.body_strum({"strum": True}) is True and server.body_strum({"strum": False}) is False
      and all(raises(lambda v=v: server.body_strum({"strum": v}), ValueError) for v in ("true", "on", 1, 0, None, [], {})))
check("STAGES has [A5] between [A3] and done", [t for t, _ in server.STAGES] == ["[A1]", "[A2]", "[A4]", "[A3]", "[A5]", "done:"]
      and dict(server.STAGES)["[A3]"] < dict(server.STAGES)["[A5]"] < dict(server.STAGES)["done:"])
# the same lyrics again (other line endings / surrounding blanks): the file and its time stay, the kept original too
lt, raw3 = s3 / "song3.lyrics.txt", s3 / "song3.lyrics.raw.txt"
first = server.save_lyrics(s3, "song3", "[Verse]\nline one\nline two")
raw3.write_text("raw text as pasted", encoding="utf-8")
os.utime(lt, (1_000_000_000, 1_000_000_000))
again = server.save_lyrics(s3, "song3", "\r\n[Verse]\r\nline one\r\nline two\r\n\r\n")
check("save_lyrics: unchanged lyrics not rewritten (mtime kept, .lyrics.raw.txt kept)",
      first and not again and lt.stat().st_mtime == 1_000_000_000 and raw3.exists())
changed = server.save_lyrics(s3, "song3", "[Verse]\nline one\nline 2")
check("save_lyrics: other lyrics written, the old original dropped",
      changed and lt.read_text(encoding="utf-8") == "[Verse]\nline one\nline 2\n" and not raw3.exists())
tl3 = s3 / "song3.timeline.json"
tl3.write_text(json.dumps(timeline()), encoding="utf-8")
no = server.timeline_has_strum(tl3)
tl3.write_text(json.dumps(dict(timeline(), strum_analysis={"version": 1, "source": "none", "reason": "no_guitar"})), encoding="utf-8")
check("has_strum: false without strum_analysis, true with it (re-read when the file changes)",
      no is False and server.timeline_has_strum(tl3) is True and server.timeline_has_strum(s3 / "nothing.json") is False)
tl3.unlink()
P3 = P + 9  # free of the other tests' default ports (8794-8798)
slog3 = open(tmp3 / "server.log", "w", encoding="utf-8")
srv3 = subprocess.Popen([sys.executable, str(ROOT / "server.py"), "--port", str(P3), "--quiet", "--library", str(lib3)],
                        cwd=str(ROOT), env=dict(os.environ, PYTHONIOENCODING="utf-8"), stdout=slog3, stderr=slog3)
try:
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{P3}/api/library", timeout=1).read()
            break
        except OSError:
            time.sleep(0.1)

    def post3(obj):
        c = http.client.HTTPConnection("127.0.0.1", P3, timeout=10)
        try:
            c.request("POST", "/api/analyze", body=json.dumps(obj).encode(), headers={"Content-Type": "application/json"})
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()

    before = lt.read_text(encoding="utf-8")
    bad = [(v, st) for v in ("true", "on", 1, 0, None, [], {"x": 1}) for st, _ in [post3({"slug": "song3", "lyrics": "x", "strum": v})]
           if st != 400]
    check("/api/analyze: a non-boolean strum is 400, no job, lyrics untouched",
          not bad and lt.read_text(encoding="utf-8") == before, str(bad))
    c3 = http.client.HTTPConnection("127.0.0.1", P3, timeout=10)
    c3.request("GET", "/api/song/song3")
    r3 = c3.getresponse()
    sv = json.loads(r3.read())
    c3.close()
    check("/api/song: has_strum false before any analysis", r3.status == 200 and sv.get("has_strum") is False, str(sv.get("has_strum")))
finally:
    srv3.terminate()
    try:
        srv3.wait(5)
    except subprocess.TimeoutExpired:
        srv3.kill()
    slog3.close()
    shutil.rmtree(tmp3, ignore_errors=True)

print(f"\n{'ALL PASS' if not fails else str(len(fails)) + ' FAIL: ' + ', '.join(fails)}")
sys.exit(1 if fails else 0)
