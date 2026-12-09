"""Library thumbnails: library/<slug>/thumb.jpg from the URLs yt-dlp reports (unit tests + an in-process server.py).

    python tests/thumb_test.py

No network: yt_dlp.YoutubeDL is replaced by a fake that reports fixed video info (thumbnail URLs on i.ytimg.com and
elsewhere), server.http_get_thumb by a stand-in that serves images made here with Pillow; the library is a temp folder.

Checks: which thumbnail URLs are accepted (https on i*.ytimg.com only), best-first order and falling back to the next
URL, the saved file (JPEG, 16:9 centre crop with YouTube's letterbox bars gone, long side <= 480, WebP / PNG input,
no metadata), refusals (not an image, GIF, absurd size, all URLs failing) leave nothing behind, the download job stores
meta.json "thumbnail" + thumb.jpg (also for a song already in the library, and never fails because of the picture),
GET /api/library and /api/song "thumb", the static thumb.jpg, ?fetch=1 for an older download (thumbnail and / or
description, offline, nothing missing = no yt-dlp call, local file), ?fetch=1 from another site refused.
"""
from __future__ import annotations

import copy
import http.client
import io
import json
import shutil
import sys
import tempfile
import threading
import urllib.error
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import server  # noqa: E402
import yt_dlp  # noqa: E402

fails: list[str] = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""), flush=True)
    if not cond:
        fails.append(name)


def image(size, fmt="JPEG", color=(200, 30, 30), bars=0, mode="RGB", **save) -> bytes:
    """An image of `size`; bars = height of black bars above and below (YouTube's 4:3 letterboxed sizes)."""
    im = Image.new(mode, size, color)
    if bars:
        im.paste((0, 0, 0), (0, 0, size[0], bars))
        im.paste((0, 0, 0), (0, size[1] - bars, size[0], size[1]))
    b = io.BytesIO()
    im.save(b, fmt, **save)
    return b.getvalue()


def look(p: Path) -> Image.Image:
    with Image.open(p) as im:
        im.load()
        return im


VID = "Abc_def-123"
YT = "https://i.ytimg.com/vi/" + VID
YW = "https://i.ytimg.com/vi_webp/" + VID
# what yt-dlp reports for a YouTube video: "thumbnails" sorted by preference (best last), "thumbnail" = the best one
MW, M, B = YW + "/maxresdefault.webp", YT + "/maxresdefault.jpg", YW + "/sddefault.webp"
HW, H, C, F = YW + "/hqdefault.webp", YT + "/hqdefault.jpg?sqp=-oaymwEj&rs=AOn4CLC", YT + "/mqdefault.jpg", YT + "/3.jpg"
EVIL = "https://evil.example/" + VID + ".jpg"
YTINFO = {"thumbnail": MW, "thumbnails": [{"url": F}, {"url": C}, {"url": "http://i.ytimg.com/vi/x/0.jpg"}, {"url": EVIL}, "junk",
                                          {"id": "no url"}, {"url": H}, {"url": HW}, {"url": B}, {"url": M}, {"url": MW}]}

# ------------------------------------------------------------------ URLs
print("== thumbnail URLs")
for u in (MW, M, B, H, "https://i9.ytimg.com/vi/x/hq720.jpg?sqp=-oaymwE&rs=AOn4", "https://I.YTIMG.COM/vi/x/a.jpg",
          "https://i.ytimg.com:443/vi/x/a.jpg"):
    check(f"accepted: {u}", server.thumb_url_ok(u))
for u in ("http://i.ytimg.com/vi/x/a.jpg", EVIL, "https://ytimg.com/vi/x/a.jpg", "https://i.ytimg.com.evil.example/a.jpg",
          "https://evil.example/https://i.ytimg.com/a.jpg", "https://i.ytimg.com@evil.example/a.jpg",
          "https://x:y@i.ytimg.com/a.jpg", "https://i.ytimg.com:8443/a.jpg", "https://i.ytimg.com:bad/a.jpg",
          "https://img.youtube.com/vi/x/0.jpg", "file:///C:/Windows/win.ini", "javascript:alert(1)//i.ytimg.com/",
          "https://i.ytimg.com\\@evil.example/a.jpg", "https://i.ytimg.com/a b.jpg", "https://i.ytimg.com/" + "x" * 2000,
          "", None, 42, {"url": M}):
    check(f"refused: {u!r:.60}", not server.thumb_url_ok(u))
check("thumbnail_urls: only i.ytimg.com, no duplicates; hqdefault (always there, 480 px) first, then sddefault /"
      " maxresdefault / mqdefault, other names last; yt-dlp's order (webp first) within a name",
      server.thumbnail_urls(YTINFO) == [HW, H, B, MW, M, C, F], server.thumbnail_urls(YTINFO))
check("thumbnail_urls: no standard name -> yt-dlp's order ('thumbnail', then the list from the end)",
      server.thumbnail_urls({"thumbnail": F, "thumbnails": [{"url": YT + "/1.jpg"}, {"url": YT + "/2.jpg"}]})
      == [F, YT + "/2.jpg", YT + "/1.jpg"])
check("thumbnail_urls: nothing usable -> []", server.thumbnail_urls({"thumbnail": EVIL, "thumbnails": None}) == []
      and server.thumbnail_urls({}) == [])

# ------------------------------------------------------------------ the saved file
print("== thumb.jpg")
tmp = Path(tempfile.mkdtemp(prefix="karastrum_thumb_"))
lib = tmp / "library"
lib.mkdir()
d0 = tmp / "unit"
d0.mkdir()
dest = d0 / "thumb.jpg"
LOG: list[str] = []
server.server_log = lambda m: LOG.append(m)  # failures are logged, not printed

exif = Image.Exif()
exif[0x010E] = "private note"  # ImageDescription
exif[0x0131] = "camera app"    # Software
src = image((1280, 720), exif=exif.tobytes())
check("fixture: the source JPEG carries EXIF", Image.open(io.BytesIO(src)).getexif().get(0x010E) == "private note")
server.make_thumb(src, dest)
im = look(dest)
check("1280x720 JPEG -> 480x270 JPEG", im.format == "JPEG" and im.size == (480, 270), f"{im.format} {im.size}")
check("re-encoded: no EXIF / other metadata", "exif" not in im.info and not im.getexif(), im.info.keys())
server.make_thumb(image((480, 360), "PNG", bars=45, color=(20, 180, 40)), dest)
im = look(dest).convert("RGB")
px = [im.getpixel(p) for p in ((240, 1), (240, im.size[1] - 2), (2, 135))]
check("4:3 letterboxed (hqdefault) -> 16:9 centre crop, black bars gone", im.size == (480, 270)
      and all(g > 120 and r < 90 for r, g, _ in px), f"{im.size} {px}")
server.make_thumb(image((640, 360), "WEBP"), dest)
check("WebP input -> JPEG 480x270", look(dest).format == "JPEG" and look(dest).size == (480, 270))
server.make_thumb(image((320, 180), "PNG", mode="RGBA", color=(1, 2, 3, 128)), dest)
check("small PNG (RGBA) -> JPEG, not enlarged", look(dest).format == "JPEG" and look(dest).size == (320, 180), look(dest).size)
server.make_thumb(image((360, 640)), dest)
w, h = look(dest).size
check("portrait (Shorts) -> 16:9 crop", w <= 480 and h <= 480 and abs(w / h - 16 / 9) < 0.02, (w, h))
good = dest.read_bytes()
for name, data in (("not an image", b"<html>not an image</html>"), ("GIF", image((320, 180), "GIF", mode="P", color=1)),
                   ("truncated JPEG", image((1280, 720))[:300]), ("too small", image((8, 8))),
                   ("absurd size (5000x5000)", image((5000, 5000), "PNG", mode="1", color=1)), ("empty", b"")):
    try:
        server.make_thumb(data, dest)
        refused = False
    except Exception:  # noqa: BLE001
        refused = True
    check(f"refused: {name}; the old thumb.jpg stays, no temp file", refused and dest.read_bytes() == good
          and sorted(p.name for p in d0.iterdir()) == ["thumb.jpg"], sorted(p.name for p in d0.iterdir()))

# ------------------------------------------------------------------ fetching (best first, fallback)
print("== save_thumbnail")
IMAGES: dict[str, object] = {}
GOT: list[str] = []


def fake_get(url):
    GOT.append(url)
    v = IMAGES.get(url)
    if v is None:
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
    if isinstance(v, Exception):
        raise v
    return v


server.http_get_thumb = fake_get
dest.unlink()
IMAGES.update({HW: image((480, 360), "WEBP", bars=45)})
GOT.clear()
check("first URL works -> one request; True", server.save_thumbnail(d0, YTINFO) and GOT == [HW], GOT)
check("hqdefault 480x360 (letterboxed WebP) -> 480x270", look(dest).size == (480, 270))
dest.unlink()
IMAGES.clear()
IMAGES.update({B: image((640, 480), "WEBP", bars=60), C: image((320, 180))})
GOT.clear()
check("404 -> next URL; True", server.save_thumbnail(d0, YTINFO) and GOT == [HW, H, B], GOT)
check("saved from the third URL (WebP 640x480 -> 480x270)", look(dest).size == (480, 270))
check("the URL outside i.ytimg.com is never requested", EVIL not in GOT)
check("failure logged (server log only)", any("404" in m and HW in m for m in LOG), LOG[-2:])
dest.unlink()
IMAGES.clear()
IMAGES.update({HW: b"<html>", H: OSError("offline"), B: image((300, 300), "GIF", mode="P"), MW: image((8, 8)), M: image((1280, 720))})
GOT.clear()
check(f"every URL fails (not an image, offline, GIF, too small) -> False after {server.THUMB_TRIES} tries, no thumb.jpg, no temp file",
      not server.save_thumbnail(d0, YTINFO) and GOT == [HW, H, B, MW] and not list(d0.iterdir()), (GOT, list(d0.iterdir())))
many = {"thumbnails": [{"url": f"{YT}/{i}.jpg"} for i in range(10)]}
GOT.clear()
check(f"at most {server.THUMB_TRIES} URLs tried", not server.save_thumbnail(d0, many) and len(GOT) == server.THUMB_TRIES, len(GOT))
GOT.clear()
check("no i.ytimg.com URL -> False without a request", not server.save_thumbnail(d0, {"thumbnail": EVIL}) and not GOT)

# ------------------------------------------------------------------ download job (fake yt-dlp)
print("== download job")


class FakeYDL:
    info: dict = {}
    calls: list = []
    fail: Exception | None = None

    def __init__(self, params=None):
        self.params = params or {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def extract_info(self, url, download=False):
        FakeYDL.calls.append(("extract", url))
        if FakeYDL.fail:
            raise FakeYDL.fail
        return copy.deepcopy(FakeYDL.info)

    def process_ie_result(self, info, download=True):
        FakeYDL.calls.append(("download", info["id"]))
        out = Path(self.params["outtmpl"]["default"].replace("%(id)s", info["id"]).replace("%(ext)s", "mp3"))
        out.write_bytes(b"ID3 fake mp3")
        return info


real_ydl = yt_dlp.YoutubeDL
yt_dlp.YoutubeDL = FakeYDL
server.LIBRARY = lib
URL = f"https://www.youtube.com/watch?v={VID}"
FakeYDL.info = {"id": VID, "title": "測試歌", "duration": 200, "webpage_url": URL, "uploader": "上傳者",
                "description": "第一句", "live_status": "not_live", **copy.deepcopy(YTINFO)}
PICS = {H: image((480, 360), bars=45), B: image((640, 480), bars=60), M: image((1280, 720)), C: image((320, 180))}
IMAGES.clear()
IMAGES.update(PICS)


def run_download():
    job = server.new_job("download", video_id=VID)
    try:
        server.download_job(URL)(job)
    finally:
        job.update(status="done", finished=0.0)  # not left "queued" (the queue cap counts those)
    return job


try:
    FakeYDL.calls, GOT[:] = [], []
    job = run_download()
    sd = lib / VID
    meta = json.loads((sd / "meta.json").read_text(encoding="utf-8"))
    check("download: mp3 + meta.json 'thumbnail' = the first URL in try order",
          (sd / f"{VID}.mp3").exists() and meta.get("thumbnail") == HW and meta.get("description") == "第一句", meta.get("thumbnail"))
    check("download: thumb.jpg 480x270 JPEG (hqdefault.webp 404 -> hqdefault.jpg)", look(sd / "thumb.jpg").size == (480, 270)
          and GOT == [HW, H], GOT)
    check("download: folder holds only mp3 + meta.json + thumb.jpg (fixed name, no temp files)",
          sorted(p.name for p in sd.iterdir()) == sorted([f"{VID}.mp3", "meta.json", "thumb.jpg"]), sorted(p.name for p in sd.iterdir()))
    FakeYDL.calls, GOT[:] = [], []
    run_download()
    check("again with thumb.jpg present: no download, no thumbnail request",
          "download" not in [c[0] for c in FakeYDL.calls] and not GOT, (FakeYDL.calls, GOT))
    (sd / "thumb.jpg").unlink()
    FakeYDL.calls, GOT[:] = [], []
    job = run_download()
    check("already in the library but no thumb.jpg: the picture is fetched, the audio is not",
          "download" not in [c[0] for c in FakeYDL.calls] and (sd / "thumb.jpg").is_file() and "已在曲庫中" in " ".join(job["log"]))
    (sd / "thumb.jpg").unlink()
    IMAGES.clear()
    job = run_download()
    check("no picture available: the download still succeeds, a short note in the job log",
          not (sd / "thumb.jpg").exists() and any("沒有取得影片縮圖" in ln for ln in job["log"])
          and (sd / "meta.json").exists(), list(job["log"])[-3:])
    IMAGES.update(PICS)
    run_download()

    # ------------------------------------------------------------------ HTTP (in-process server)
    print("== HTTP")
    mp3 = (sd / f"{VID}.mp3").read_bytes()

    def song(slug, **meta):
        d = lib / slug
        d.mkdir()
        (d / f"{slug}.mp3").write_bytes(mp3)
        (d / "meta.json").write_text(json.dumps(dict({"slug": slug, "title": slug, "duration": 200}, **meta), ensure_ascii=False),
                                     encoding="utf-8")
        return d

    old = song("oldsong", url="https://www.youtube.com/watch?v=OLDsong0001", description="舊的說明", display_title="我改過的歌名",
               lang="ko", thumbnail=EVIL)
    nodesc = song("nodesc", url="https://youtu.be/NODESC00001")
    off1 = song("offline1", url="https://www.youtube.com/watch?v=OFFLINE0001")
    off2 = song("offline2", url="https://www.youtube.com/watch?v=OFFLINE0002", description="有說明")
    local = song("local_0123456789", source="local", url=None, description="")
    shutil.copy(sd / "thumb.jpg", song("hasall", url="https://www.youtube.com/watch?v=HASALL00001", description="x") / "thumb.jpg")
    (lib / "oldsong" / "other.jpg").write_bytes(good)

    httpd = server.Server(("127.0.0.1", 0), server.Handler)
    httpd.quiet = True
    P = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def req(path, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", P, timeout=30)
        try:
            c.request("GET", path, headers=headers or {})
            r = c.getresponse()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
        finally:
            c.close()

    def jget(path, headers=None):
        st, h, b = req(path, headers)
        return st, json.loads(b)

    try:
        st, items = jget("/api/library")
        by = {e["slug"]: e for e in items}
        check("/api/library: thumb = same-origin path when thumb.jpg exists",
              st == 200 and by[VID]["thumb"] == f"/library/{VID}/thumb.jpg" and by["hasall"]["thumb"] == "/library/hasall/thumb.jpg")
        check("/api/library: thumb = null without thumb.jpg (meta.json's YouTube URL is never used)",
              all(by[s]["thumb"] is None for s in ("oldsong", "nodesc", "offline1", "offline2", "local_0123456789")),
              {s: by[s]["thumb"] for s in by})
        st, s = jget(f"/api/song/{VID}")
        check("/api/song: thumb", st == 200 and s["thumb"] == f"/library/{VID}/thumb.jpg")
        st, h, b = req(f"/library/{VID}/thumb.jpg")
        check("static thumb.jpg: 200 image/jpeg, nosniff, locked-down CSP", st == 200 and h.get("content-type") == "image/jpeg"
              and h.get("x-content-type-options") == "nosniff" and h.get("content-security-policy") == server.CSP_OTHER
              and b == (sd / "thumb.jpg").read_bytes(), f"{st} {h.get('content-type')}")
        for p in ("/library/oldsong/other.jpg", "/library/oldsong/thumb.jpg", f"/library/{VID}/{VID}.jpg",
                  f"/library/{VID}/THUMB.JPG", f"/library/{VID}/thumb.jpeg", f"/library/{VID}/thumb.jpg.",
                  "/library/thumb.jpg", f"/library/{VID}/../hasall/thumb.jpg"):
            check(f"static 404: {p}", req(p)[0] == 404)

        FakeYDL.calls, GOT[:] = [], []
        st, s = jget("/api/song/hasall?fetch=1")
        check("?fetch=1 with description + thumb.jpg: no yt-dlp call", st == 200 and not FakeYDL.calls and not GOT, FakeYDL.calls)
        FakeYDL.calls = []
        st, s = jget("/api/song/oldsong?fetch=1")
        m = json.loads((old / "meta.json").read_text(encoding="utf-8"))
        check("?fetch=1 old download: thumb.jpg saved, thumb in the answer", st == 200 and s["thumb"] == "/library/oldsong/thumb.jpg"
              and look(old / "thumb.jpg").size == (480, 270), s.get("thumb"))
        check("?fetch=1: yt-dlp asked for the canonical URL once", FakeYDL.calls == [("extract", "https://www.youtube.com/watch?v=OLDsong0001")],
              FakeYDL.calls)
        check("?fetch=1: description, title, language and the stored URL kept",
              m["description"] == "舊的說明" and m["display_title"] == "我改過的歌名" and m["lang"] == "ko" and m["thumbnail"] == EVIL
              and s["description"] == "舊的說明" and s["description_error"] is None, m)
        FakeYDL.calls = []
        st, s = jget("/api/song/oldsong?fetch=1")
        check("?fetch=1 again: nothing missing, no yt-dlp call", st == 200 and not FakeYDL.calls)
        st, s = jget("/api/song/nodesc?fetch=1")
        m = json.loads((nodesc / "meta.json").read_text(encoding="utf-8"))
        check("?fetch=1 without description: description + thumbnail URL + thumb.jpg",
              s["description"] == "第一句" and m["description"] == "第一句" and m["thumbnail"] == HW
              and s["thumb"] == "/library/nodesc/thumb.jpg" and (nodesc / "thumb.jpg").is_file(), m)
        IMAGES.clear()
        FakeYDL.calls = []
        st, s = jget("/api/song/offline2?fetch=1")
        check("?fetch=1 picture unavailable: 200, thumb null, no description_error (the description was there)",
              st == 200 and s["thumb"] is None and s["description_error"] is None and FakeYDL.calls, s.get("description_error"))
        FakeYDL.fail = yt_dlp.utils.DownloadError("ERROR: [youtube] OFFLINE0001: Unable to download API page: offline")
        st, s = jget("/api/song/offline1?fetch=1")
        check("?fetch=1 offline: 200, description_error shown, thumb null",
              st == 200 and s["thumb"] is None and "Unable to download" in (s["description_error"] or ""), s.get("description_error"))
        st, s = jget("/api/song/offline2?fetch=1")
        check("?fetch=1 offline, only the picture missing: no description_error", st == 200 and s["description_error"] is None
              and s["description"] == "有說明")
        check("offline: meta.json not rewritten", "thumbnail" not in json.loads((off1 / "meta.json").read_text(encoding="utf-8")))
        FakeYDL.fail, FakeYDL.calls = None, []
        st, s = jget("/api/song/local_0123456789?fetch=1")
        check("?fetch=1 local file: no yt-dlp call, the usual message, placeholder", st == 200 and not FakeYDL.calls
              and "本機檔案" in (s["description_error"] or "") and s["thumb"] is None, s.get("description_error"))
        st, s = jget("/api/song/offline1?fetch=1", {"Origin": "http://evil.example", "Sec-Fetch-Site": "cross-site"})
        check("?fetch=1 from another site: 403, no yt-dlp call", st == 403 and not FakeYDL.calls)
        st, s = jget("/api/song/offline1?fetch=1", {"Sec-Fetch-Site": "cross-site"})
        check("?fetch=1 cross-site without Origin: 403", st == 403 and not FakeYDL.calls)
    finally:
        httpd.shutdown()
        httpd.server_close()
finally:
    yt_dlp.YoutubeDL = real_ydl
    shutil.rmtree(tmp, ignore_errors=True)

print(f"\n{'ALL PASS' if not fails else str(len(fails)) + ' FAIL'}")
sys.exit(1 if fails else 0)
