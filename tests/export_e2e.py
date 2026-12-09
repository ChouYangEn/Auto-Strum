"""End-to-end test of the export page (export.html) and the export API against a real server.py.

    python tests/export_e2e.py LIBRARY_DIR [shot_dir] [--port 8796] [--no-browser]

LIBRARY_DIR must contain an analysed `test_song/` (test_song.mp3 + .timeline.json + .lyrics.txt,
e.g. library/test_song); everything runs on a temporary copy (the library is never modified).
A second server on --port+1 serves an empty library. Needs selenium + Chrome.

Checks:
  API      describe / download / preview / preview file (Range) / ZIP job + file / cancel;
           400 for bad slug, unknown format, unknown or out-of-range parameter, duplicate parameter;
           403 for another Host / Origin / Sec-Fetch-Site; RFC 5987 file names; timeline upload
           (refused when fields are missing, library unchanged; backup + restore), export title;
           static whitelist (export.html served with CSP hashes, caches / backups not served)
  browser  entry points on the home page (card + workspace step 5 + four-step tutorial text);
           tabs and formats drawn from the API; options -> preview; downloads (direct + ZIP, file
           names with Chinese); remembered vs per-song options; package list + presets; locked
           tabs of an unanalysed song; upload / restore / title UI; JS chord + key transposition
           == Python (show.html / export.html functions); escaping; 390 px / 1280 px without
           horizontal overflow; mobile download bar; empty library; file:// banner; no JS / CSP errors
  score    (track_score; needs LIBRARY_DIR/test_song/test_song_work/vocals.wav, else SKIP) the staff-notation
           formats: listed and available, 需要重新分析 without vocals, MusicXML / MIDI / PDF / PNG / HTML jobs,
           static previews, ZIP, the vendored OSMD not served, a third server without a browser (fallback),
           the page: rows, preview iframe, carried key, job download, 390 px
Each export track adds its own section near the end (one function + one line in TRACKS).
"""
from __future__ import annotations

import argparse
import http.client
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from karastrum import sheet  # noqa: E402
from karastrum.export import build_mst  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("library")
ap.add_argument("shots", nargs="?", default=str(ROOT / "tests" / "out"))
ap.add_argument("--port", type=int, default=8796)
ap.add_argument("--no-browser", action="store_true")
args = ap.parse_args()
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
shots = Path(args.shots)
shots.mkdir(parents=True, exist_ok=True)
P = args.port
BASE = f"http://127.0.0.1:{P}"
fails: list[str] = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)
    if not cond:
        fails.append(name)
    return cond


# ------------------------------------------------------------------ fixtures
src = Path(args.library)
tmp = Path(tempfile.mkdtemp(prefix="karastrum_export_e2e_"))
lib = tmp / "library"
lib.mkdir()
d = lib / "test_song"
d.mkdir()
for f in ("test_song.mp3", "test_song.timeline.json", "test_song.lyrics.txt", "meta.json"):
    if (src / "test_song" / f).exists():
        shutil.copy2(src / "test_song" / f, d / f)
assert (d / "test_song.timeline.json").exists(), "LIBRARY_DIR needs an analysed test_song/"
TL = json.loads((d / "test_song.timeline.json").read_text(encoding="utf-8"))
META = json.loads((d / "meta.json").read_text(encoding="utf-8")) if (d / "meta.json").exists() else {"title": "test_song"}
TITLE = META.get("title") or "test_song"
KEY = TL.get("key") or ""
un = lib / "demo_un"
un.mkdir()
shutil.copy2(d / "test_song.mp3", un / "demo_un.mp3")
(un / "demo_un.lyrics.txt").write_text("[Verse]\n第一句\n第二句\n[Chorus]\n副歌\n", encoding="utf-8")
(un / "meta.json").write_text(json.dumps({"slug": "demo_un", "title": "未分析的示範", "duration": 55.4}, ensure_ascii=False), encoding="utf-8")
XSS = '<img src=x onerror="document.body.dataset.pwned=1">'
xs = lib / "xss_song"
xs.mkdir()
shutil.copy2(d / "test_song.mp3", xs / "xss_song.mp3")
(xs / "xss_song.timeline.json").write_text(json.dumps(dict(TL, title=XSS, key=XSS), ensure_ascii=False), encoding="utf-8")
(xs / "meta.json").write_text(json.dumps({"slug": "xss_song", "title": XSS, "duration": 55.4}, ensure_ascii=False), encoding="utf-8")
empty_lib = tmp / "empty"
empty_lib.mkdir()
dl = tmp / "downloads"
dl.mkdir()

env = dict(os.environ, PYTHONIOENCODING="utf-8")
slog = open(tmp / "server.log", "w", encoding="utf-8")
srv = subprocess.Popen([sys.executable, str(ROOT / "server.py"), "--port", str(P), "--quiet", "--library", str(lib)],
                       cwd=str(ROOT), env=env, stdout=slog, stderr=slog)
srv2 = subprocess.Popen([sys.executable, str(ROOT / "server.py"), "--port", str(P + 1), "--quiet", "--library", str(empty_lib)],
                        cwd=str(ROOT), env=env, stdout=slog, stderr=slog)
for port in (P, P + 1):
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/library", timeout=1).read()
            break
        except OSError:
            time.sleep(0.1)


def req(method, path, headers=None, body=None, port=P):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        h = dict(headers or {})
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            h.setdefault("Content-Type", "application/json")
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    finally:
        c.close()


def jget(path, **kw):
    st, h, b = req("GET", path, **kw)
    return st, (json.loads(b) if h.get("content-type", "").startswith("application/json") else b)


def wait_job(jid, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st, v = jget(f"/api/jobs/{jid}")
        if st == 200 and v["status"] in ("done", "error", "cancelled"):
            return v
        time.sleep(0.2)
    return {"status": "timeout"}


def cd_name(h):
    v = h.get("content-disposition", "")
    return unquote(v.split("filename*=UTF-8''", 1)[1]) if "filename*=UTF-8''" in v else ""


# ------------------------------------------------------------------ API
def sec_api():
    print("== API")
    st, info = jget("/api/export/test_song")
    check("describe: 200 + formats", st == 200 and len(info["formats"]) >= 6 and info["song"]["slug"] == "test_song")
    fm = {f["id"]: f for f in info["formats"]}
    check("describe: core formats available on an analysed song", all(fm[k]["available"] for k in ("mst", "mp3", "txt", "lrc", "ass", "timeline")))
    st, ui = jget("/api/export/demo_un")
    um = {f["id"]: f for f in ui["formats"]}
    check("unanalysed: timeline formats unavailable with a reason", all(not um[k]["available"] and um[k]["reason_kind"] == "analysis"
                                                                       and um[k]["reason"] for k in ("mst", "lrc", "ass", "timeline"))
          and um["txt"]["available"] and um["mp3"]["available"])
    for path, want in (("/api/export/bad.slug", 400), ("/api/export/a%2F..", 400), ("/api/export/" + "x" * 65, 400),
                       ("/api/export/nosuchsong", 404), ("/api/export/test_song/nope", 400), ("/api/export/test_song/MST", 400),
                       ("/api/export/test_song/mst?bogus=1", 400), ("/api/export/test_song/mst?transpose=12", 400),
                       ("/api/export/test_song/mst?capo=-1", 400), ("/api/export/test_song/mst?chords=x", 400),
                       ("/api/export/test_song/mst?capo=1&capo=2", 400), ("/api/export/test_song/txt?per_page=3", 400),
                       ("/api/export/test_song/lrc/preview?words=maybe", 400), ("/api/export/test_song?x=1", 400),
                       ("/api/export/demo_un/mst", 409), ("/api/export/test_song/mst/preview/x", 404)):
        st, _, b = req("GET", path)
        check(f"GET {path} -> {want}", st == want, f"{st} {b[:80]!r}")
    st, h, b = req("GET", "/api/export/test_song/mst")
    want_name = f"{TITLE} - 歌譜" + (f" ({KEY})" if KEY else "") + ".mst"
    check(".mst download: body == build_mst(timeline)", st == 200 and b.decode("utf-8") == build_mst(TL))
    check(".mst download: Content-Disposition attachment, RFC 5987 name", h.get("content-disposition", "").startswith("attachment;")
          and cd_name(h) == want_name and all(ord(c) < 128 for c in h["content-disposition"]), h.get("content-disposition"))
    check("download: no-store + nosniff + locked CSP", h.get("cache-control") == "no-store" and h.get("x-content-type-options") == "nosniff"
          and h.get("content-security-policy", "").startswith("default-src 'none'"))
    st, h, b = req("GET", "/api/export/test_song/mst?transpose=2&capo=3&chords=shape")
    sk = sheet.transpose_key(sheet.transpose_key(KEY or "C", 2), -3)
    check(".mst +2 capo 3: shape key header, file name", f"key: {sk}" in b.decode() and "capo: 3" in b.decode()
          and cd_name(h).endswith(f"({sheet.transpose_key(KEY or 'C', 2)}, Capo 3).mst"), cd_name(h))
    st, p = jget("/api/export/test_song/mst/preview?transpose=2&capo=3&chords=shape")
    check("preview JSON: text == download, filename, info", st == 200 and p["type"] == "text" and p["text"] == b.decode()
          and p["filename"] == cd_name(h) and "Capo 3" in p["info"])
    st, p = jget("/api/export/test_song/mp3/preview")
    check("mp3 preview: audio URL", st == 200 and p["type"] == "audio" and p["url"].startswith("/api/export/test_song/mp3/preview/file"))
    st, h, b = req("GET", p["url"], {"Range": "bytes=0-99"})
    check("mp3 preview file: Range 206, inline", st == 206 and len(b) == 100 and h.get("content-disposition", "").startswith("inline"))
    st, h, b = req("GET", "/api/export/test_song/mp3")
    check("mp3 download: the library file", st == 200 and b == (d / "test_song.mp3").read_bytes() and cd_name(h).endswith(" - 原曲.mp3"))
    # Host / Origin / Sec-Fetch-Site
    for hd, name in (({"Origin": "http://evil.example"}, "Origin evil"), ({"Origin": f"http://127.0.0.1:{P + 5}"}, "Origin other port"),
                     ({"Sec-Fetch-Site": "cross-site"}, "Sec-Fetch-Site cross-site"), ({"Sec-Fetch-Site": "same-site"}, "same-site"),
                     ({"Host": "evil.example"}, "Host evil")):
        for path in ("/api/export/test_song", "/api/export/test_song/mst", "/api/export/test_song/mst/preview"):
            st, _, _ = req("GET", path, hd)
            check(f"{name}: GET {path} -> 403", st == 403)
    st, _, _ = req("GET", "/api/export/test_song", {"Origin": BASE, "Sec-Fetch-Site": "same-origin"})
    check("own Origin accepted", st == 200)
    st, _, _ = req("POST", "/api/export/test_song/zip", {"Origin": "http://evil.example"}, {"items": [{"format": "lrc"}]})
    check("POST zip from another Origin -> 403", st == 403)
    st, _, _ = req("POST", "/api/export/test_song/zip", {"Content-Type": "text/plain"}, b'{"items":[{"format":"lrc"}]}')
    check("POST zip as text/plain -> 415", st == 415)
    st, _, b = req("POST", "/api/export/test_song/mst", None, {"options": {}})
    check("POST of a direct format -> 400", st == 400, b[:80])
    st, _, b = req("POST", "/api/export/test_song/zip", None, {"items": [{"format": "lrc", "options": {"words": "maybe"}}]})
    check("POST zip with a bad option -> 400", st == 400)
    st, _, b = req("POST", "/api/export/demo_un/zip", None, {"items": [{"format": "lrc"}]})
    check("POST zip of an unavailable format -> 409", st == 409)
    st, _, b = req("POST", "/api/export/test_song/zip", None, {"items": "x"})
    check("POST zip with a bad list -> 400", st == 400)
    items = [{"format": "mst", "options": {"transpose": 2}}, {"format": "lrc"}, {"format": "txt"}, {"format": "mp3"}, {"format": "timeline"}]
    st, _, b = req("POST", "/api/export/test_song/zip", None, {"items": items})
    jid = json.loads(b).get("job") if st == 200 else None
    v = wait_job(jid) if jid else {}
    check("ZIP job done", v.get("status") == "done" and v["result"]["url"] == f"/api/jobs/{jid}/file", v.get("error"))
    if v.get("status") == "done":
        st, h, zb = req("GET", v["result"]["url"])
        names = zipfile.ZipFile(io.BytesIO(zb)).namelist()
        check("ZIP file: 5 entries with the song title, attachment name", st == 200 and len(names) == 5
              and all(n.startswith(TITLE) for n in names) and cd_name(h) == f"{TITLE} - 匯出.zip", names)
        check("job view has no server path", "_file" not in v and "library" not in json.dumps(v["result"]))
        st, _, _ = req("GET", v["result"]["url"], {"Origin": "http://evil.example"})
        check("job file from another Origin -> 403", st == 403)
    st, _, _ = req("GET", "/api/jobs/0123456789abcdef0123456789abcdef/file")
    check("unknown job file -> 404", st == 404)
    st, _, _ = req("POST", "/api/jobs/0123456789abcdef0123456789abcdef/cancel", None, {})
    check("cancel unknown job -> 404", st == 404)
    # timeline upload
    tl_p, orig_p = d / "test_song.timeline.json", d / "test_song.timeline.orig.json"
    before = tl_p.read_bytes()
    for bad, name in (({"timeline": {"lyrics": []}}, "missing bars"), ({"timeline": dict(TL, lyrics=None)}, "missing lyrics"),
                      ({"timeline": "x"}, "not an object"), ({"timeline": dict(TL, duration=999)}, "other song (length)"),
                      ({}, "no timeline")):
        st, _, b = req("POST", "/api/song/test_song/timeline", None, bad)
        check(f"upload refused ({name}) -> 400, library unchanged", st == 400 and tl_p.read_bytes() == before and not orig_p.exists(),
              json.loads(b).get("error", "")[:60])
    st, _, _ = req("POST", "/api/song/demo_un/timeline", None, {"timeline": TL})
    check("upload for an unanalysed song -> 409", st == 409)
    st, _, _ = req("POST", "/api/song/test_song/timeline", {"Origin": "http://evil.example"}, {"timeline": TL})
    check("upload from another Origin -> 403", st == 403)
    fixed = json.loads(json.dumps(TL))
    fixed["bars"][1]["chord"] = "F#m7"
    fixed["bars"][1]["chord_changes"] = [{"at_beat": 0, "chord": "F#m7"}]
    st, _, b = req("POST", "/api/song/test_song/timeline", None, {"timeline": fixed})
    sj = json.loads(b) if st == 200 else {}
    check("upload: 200, source uploaded, backup kept", st == 200 and sj.get("timeline_source") == "uploaded"
          and orig_p.read_bytes() == before, b[:100])
    st, _, b2 = req("GET", "/api/export/test_song/mst")
    check("exports use the uploaded timeline", "F#m7" in b2.decode() and b2.decode() == build_mst(dict(fixed, title=fixed.get("title"))))
    st, _, b = req("GET", "/library/test_song/test_song.timeline.json")
    check("player URL serves the uploaded timeline", json.loads(b)["bars"][1]["chord"] == "F#m7")
    st, _, b = req("POST", "/api/song/test_song/timeline", None, {"timeline": TL})
    check("second upload keeps the first backup", st == 200 and orig_p.read_bytes() == before)
    st, _, b = req("POST", "/api/song/test_song/timeline", None, {"restore": True})
    check("restore: analysis back, backup gone", st == 200 and tl_p.read_bytes() == before and not orig_p.exists()
          and json.loads(b)["timeline_source"] == "analysis")
    st, _, _ = req("POST", "/api/song/test_song/timeline", None, {"restore": True})
    check("restore without backup -> 400", st == 400)
    st, _, b = req("POST", "/api/song/test_song/timeline", {"Content-Type": "application/json", "Content-Length": "9000000"}, b"")
    check("upload over 8 MB -> 413", st == 413)
    # title
    st, _, b = req("POST", "/api/song/test_song/title", None, {"title": "  主我神\n"})
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    check("title: display_title saved, video title kept", st == 200 and meta.get("display_title") == "主我神" and meta.get("title") == META.get("title"))
    st, h, b = req("GET", "/api/export/test_song/mst")
    check("title: used in file name and header", cd_name(h).startswith("主我神 - 歌譜") and "title: 主我神" in b.decode())
    st, _, _ = req("POST", "/api/song/test_song/title", None, {"title": ""})
    check("title '' -> back to the video title", "display_title" not in json.loads((d / "meta.json").read_text(encoding="utf-8")))
    st, _, _ = req("POST", "/api/song/test_song/title", None, {"title": 5})
    check("title must be a string -> 400", st == 400)
    # static whitelist
    st, h, b = req("GET", "/export.html")
    check("export.html served with a hashed-script CSP", st == 200 and "'sha256-" in h.get("content-security-policy", "")
          and "unsafe-inline" not in h["content-security-policy"].split("script-src", 1)[1].split(";", 1)[0])
    (d / "test_song_export").mkdir(exist_ok=True)
    (d / "test_song_export" / "x.zip").write_bytes(b"x")
    shutil.copy2(tl_p, orig_p)
    blocked = ["/library/test_song/test_song_export/x.zip", "/library/test_song/test_song.timeline.orig.json",
               "/library/test_song/test_song.lrc", "/library/test_song/test_song.mst", "/karastrum/exporters/basic.py",
               "/EXPORT.HTML", "/export.html.", "/library/test_song/test_song.timeline.upload.tmp"]
    bad = [(p, s) for p in blocked for s in [req("GET", p)[0]] if s != 404]
    check(f"static whitelist: {len(blocked)} export-related paths are 404", not bad, bad)
    orig_p.unlink()
    shutil.rmtree(d / "test_song_export", ignore_errors=True)


# ------------------------------------------------------------------ browser
def sec_browser():
    from selenium import webdriver

    print("== browser")
    opt = webdriver.ChromeOptions()
    for a in ("--headless=new", "--window-size=1280,1000", "--autoplay-policy=no-user-gesture-required", "--no-first-run"):
        opt.add_argument(a)
    opt.add_experimental_option("prefs", {"download.default_directory": str(dl), "download.prompt_for_download": False})
    opt.set_capability("goog:loggingPrefs", {"browser": "ALL"})
    drv = webdriver.Chrome(options=opt)
    drv.execute_cdp_cmd("Browser.setDownloadBehavior", {"behavior": "allow", "downloadPath": str(dl)})
    js = lambda code, *a: drv.execute_script(code, *a)  # noqa: E731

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

    def viewport(w, h):
        drv.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {"width": w, "height": h, "deviceScaleFactor": 1, "mobile": w < 600})
        time.sleep(0.3)

    def no_overflow():
        return js("return document.documentElement.scrollWidth <= window.innerWidth + 1")

    def wait_file(pred, timeout=20):
        t0 = time.time()
        while time.time() - t0 < timeout:
            for p in dl.iterdir():
                if not p.name.endswith((".crdownload", ".tmp")) and pred(p.name):
                    time.sleep(0.3)
                    return p
            time.sleep(0.2)
        return None

    def set_select(sel, value):
        js("const s=document.querySelector(arguments[0]); s.value=arguments[1]; s.dispatchEvent(new Event('change'))", sel, value)

    def tab(g):
        js("document.querySelector('.tab[data-g=\"' + arguments[0] + '\"]').click()", g)
        time.sleep(0.2)

    def pick(fid):
        js("const r=document.querySelector('#optPanel input[name=fmt][value=\"' + arguments[0] + '\"]'); r.click()", fid)
        time.sleep(0.2)

    def pv_text():
        return js("const p=document.querySelector('#pvText'); return p ? p.textContent : ''")

    def shot(name):
        drv.save_screenshot(str(shots / f"export_{name}.png"))

    try:
        viewport(1280, 1000)
        # ---- home page entry points
        drv.get(BASE + "/")
        check("home: card 匯出 link", wait("document.querySelector(\"#lib .card[data-slug=test_song] [data-act=export]\")")
              and js("return document.querySelector(\"#lib .card[data-slug=test_song] [data-act=export]\").getAttribute('href')") == "export.html?slug=test_song")
        check("home: unanalysed card also links to export", js("return document.querySelector(\"#lib .card[data-slug=demo_un] [data-act=export]\").getAttribute('href')")
              == "export.html?slug=demo_un")
        tut = js("return document.querySelector('#t-quick').textContent")
        for s in ("貼連結：貼上 YouTube 網址，自動下載成 mp3", "貼歌詞：直接貼影片說明的原文就好",
                  "按分析：自動抓拍點、偵測和弦，歌詞逐字對齊到歌聲上",
                  "開始彈：逐字變色的卡拉OK、和弦圖、跟著真實拍點亮起的刷法，還能放映給會眾看",
                  "免費（教會、團契、個人都能用）", "0 AI token 費用（AI 模型都在你的電腦上跑，歌曲不上傳、不需要 API key）",
                  "跟著原曲走（拍點和刷法照真實錄音的節奏）", "錯了自己改（點一下就能改和弦，改完匯出）"):
            check(f"tutorial quick start: {s[:10]}…", s in tut)
        check("tutorial: quick start is the first block", js("return document.querySelector('.tutBody').firstElementChild.id") == "t-quick")
        drv.get(BASE + "/#song=test_song")
        check("workspace step 5: 匯出 link + title", wait("document.querySelector('#goExport').getAttribute('href') === 'export.html?slug=test_song'")
              and "匯出" in js("return document.querySelector('#s5 h3').textContent"))
        js("document.querySelector('#goExport').click()")
        check("step 5 link opens the export page for the song", wait("location.pathname.endsWith('/export.html') && !!ST.info", 10)
              and js("return ST.slug") == "test_song")

        # ---- export page: drawn from the API
        drv.execute_script("localStorage.clear()")
        drv.get(BASE + "/export.html?slug=test_song")
        check("export page loads the song", wait("ST.info && document.querySelectorAll('.tab').length === 3", 10))
        api = json.loads(req("GET", "/api/export/test_song")[2])
        n = 0
        for g in ("sheet", "media", "lyrics"):
            tab(g)
            n += js("return document.querySelectorAll('#optPanel .fmt').length")
        check("every format of the API is drawn (all tabs)", n == len(api["formats"]), f"{n} vs {len(api['formats'])}")
        check("song panel: title, analysed badge, source", js("return document.querySelector('#titleIn').value") == TITLE
              and "已分析" in js("return document.querySelector('#songMeta').textContent")
              and "曲庫分析結果" in js("return document.querySelector('#srcText').textContent"))
        check("copyright note", "CCLI" in js("return document.querySelector('#songPanel .note').textContent"))
        tab("sheet")
        pick("mst")
        default_mst = req("GET", "/api/export/test_song/mst")[2].decode()
        check(".mst preview == API download", wait("document.querySelector('#pvText') && document.querySelector('#pvText').textContent === arguments[0]", 10, default_mst))
        check("transpose select labelled with keys", f"{KEY}（原調）" in js("return document.querySelector('#o_transpose').textContent") if KEY else True)
        check("chord mode hidden while capo is 0", js("return document.querySelector('[data-row=\"2\"]').hidden"))
        set_select("#o_transpose", "2")
        k2 = sheet.transpose_key(KEY or "C", 2)
        check("transpose +2 -> preview updates", wait("document.querySelector('#pvText').textContent.includes(arguments[0])", 10, f"key: {k2}"))
        check("file name line follows the options", wait("document.querySelector('#fname').textContent.includes(arguments[0])", 5, f"({k2}).mst"))
        set_select("#o_capo", "3")
        check("capo 3 -> chord mode shown, capo label names the shape", wait("!document.querySelector('[data-row=\"2\"]').hidden")
              and "指型" in js("return document.querySelector('#o_capo').selectedOptions[0].textContent"))
        api_shape = req("GET", "/api/export/test_song/mst?transpose=2&capo=3&chords=shape")[2].decode()
        check("capo 3 shape preview == API", wait("document.querySelector('#pvText').textContent === arguments[0]", 10, api_shape))
        js("document.querySelector('input[name=o_chords][data-ci=\"1\"]').click()")
        api_act = req("GET", "/api/export/test_song/mst?transpose=2&capo=3&chords=actual")[2].decode()
        check("chord mode actual -> preview == API", wait("document.querySelector('#pvText').textContent === arguments[0]", 10, api_act))
        check("preview header: group · format · key", "樂譜 · .mst · Key" in js("return document.querySelector('#pvTitle').textContent"))
        js("document.querySelector('#dlBtn').click()")
        want = f"{TITLE} - 歌譜 ({k2}, Capo 3).mst"
        f = wait_file(lambda n: n == want)
        check("direct download: Chinese file name from Content-Disposition", f is not None, [p.name for p in dl.iterdir()])
        check("downloaded .mst == API", f is not None and f.read_text(encoding="utf-8") == api_act)
        check("download message", wait("document.querySelector('#dlMsg').textContent.includes('已下載')", 5))
        shot("desktop_sheet")

        # ---- lyrics: remembered options, transpose per song
        tab("lyrics")
        pick("txt")
        js("document.querySelector('input[name=o_per_page][data-ci=\"1\"]').click()")
        api_txt = req("GET", "/api/export/test_song/txt?labels=1&per_page=2")[2].decode()
        check("txt per page 2 -> preview == API", wait("document.querySelector('#pvText').textContent === arguments[0]", 10, api_txt))
        drv.get(BASE + "/export.html?slug=test_song")
        wait("ST.info", 10)
        check("reload: last tab + format remembered", js("return [ST.tab, ST.sel.lyrics]") == ["lyrics", "txt"])
        check("reload: per_page remembered (localStorage)", js("return document.querySelector('input[name=o_per_page][data-ci=\"1\"]').checked"))
        tab("sheet")
        check("reload: transpose / capo back to 0 (per song)", js("return [document.querySelector('#o_transpose').value, document.querySelector('#o_capo').value]") == ["0", "0"])

        # ---- media: audio preview
        tab("media")
        pick("mp3")
        check("mp3: audio preview loads", wait("document.querySelector('#pvBody audio') && document.querySelector('#pvBody audio').readyState >= 1", 10))
        check("mp3: no options", "沒有選項" in js("return document.querySelector('#optForm').textContent"))

        # ---- package list + presets + ZIP
        for f_ in list(dl.iterdir()):
            f_.unlink()
        js("document.querySelector('#addBtn').click()")  # mp3
        tab("lyrics")
        pick("lrc")
        js("document.querySelector('#addBtn').click()")
        js("document.querySelector('#addBtn').click()")  # duplicate: refused
        check("package: duplicate not added", js("return ST.pack.length") == 2 and "已在" in js("return document.querySelector('#zipMsg').textContent"))
        presets = js("return [...document.querySelectorAll('#presetRow button')].map(b => b.textContent)")
        check("presets shown (練唱包)", any("練唱包" in p for p in presets), presets)
        js("[...document.querySelectorAll('#presetRow button')].find(b => b.textContent.includes('練唱包')).click()")
        check("preset adds the missing items only", js("return ST.pack.map(p => p.format).sort().join()") == "ass,lrc,mp3")
        tab("sheet")
        pick("mst")
        set_select("#o_transpose", "-2")
        time.sleep(0.4)
        js("document.querySelector('#addBtn').click()")
        check("package chips: 4, mst chip names the key", js("return document.querySelectorAll('#chips .chip').length") == 4
              and f"（{sheet.transpose_key(KEY or 'C', -2)}）" in js("return document.querySelector('#chips').textContent"))
        js("document.querySelectorAll('#chips .chip button')[0].click()")
        check("package: remove a chip", js("return ST.pack.length") == 3 and "3 個檔" in js("return document.querySelector('#zipBtn').textContent"))
        shot("desktop_package")
        js("document.querySelector('#zipBtn').click()")
        check("ZIP job progress shown", wait("!document.querySelector('#zipJob').hidden", 5))
        check("ZIP job finishes", wait("document.querySelector('#zipJob .jobst').textContent === '完成'", 60),
              js("return document.querySelector('#zipErr').textContent"))
        zf = wait_file(lambda n: n.endswith(".zip"))
        check("ZIP downloaded with the song title", zf is not None and zf.name == f"{TITLE} - 匯出.zip", zf and zf.name)
        if zf:
            names = zipfile.ZipFile(zf).namelist()
            check("ZIP: one file per chip", len(names) == 3 and any(n.endswith(".ass") for n in names)
                  and any(n.endswith(f"({sheet.transpose_key(KEY or 'C', -2)}).mst") for n in names), names)
        check("ZIP: 再下載一次 link", js("return !!document.querySelector('#zipMsg a[href^=\"/api/jobs/\"]')"))

        # ---- title + timeline upload UI
        js("const t=document.querySelector('#titleIn'); t.value='主我神'; t.dispatchEvent(new Event('change'))")
        check("title change -> file name line", wait("document.querySelector('#fname').textContent.includes('主我神 - 歌譜')", 10))
        check("title change -> 還原影片標題 shown", js("return !document.querySelector('#titleReset').hidden"))
        js("document.querySelector('#titleReset').click()")
        check("還原影片標題", wait("document.querySelector('#titleIn').value === arguments[0]", 10, TITLE))
        badf = tmp / "bad.timeline.json"
        badf.write_text('{"lyrics": []}', encoding="utf-8")
        before = (d / "test_song.timeline.json").read_bytes()
        js("document.querySelector('#tlFile').hidden = false")
        drv.find_element("id", "tlFile").send_keys(str(badf))
        check("upload of a bad file: error names what is missing", wait("document.querySelector('#songErr').textContent.includes('bars')", 10),
              js("return document.querySelector('#songErr').textContent"))
        check("...library unchanged", (d / "test_song.timeline.json").read_bytes() == before)
        fixed = json.loads(json.dumps(TL))
        fixed["bars"][1]["chord"] = "F#m7"
        fixed["bars"][1]["chord_changes"] = [{"at_beat": 0, "chord": "F#m7"}]
        goodf = tmp / "fixed.timeline.json"
        goodf.write_text(json.dumps(fixed, ensure_ascii=False), encoding="utf-8")
        drv.find_element("id", "tlFile").send_keys(str(goodf))
        check("upload: source line + restore button", wait("document.querySelector('#srcText').textContent.includes('修正過的') && !document.querySelector('#restoreBtn').hidden", 10))
        cur_t = js("return ST.vals.mst.transpose")
        fixed_mst = req("GET", f"/api/export/test_song/mst?transpose={cur_t}")[2].decode()
        fixed_chord = sheet.transpose_chord("F#m7", cur_t, sheet.transpose_key(KEY or "C", cur_t))
        check("upload: preview uses the corrected chords", f"[{fixed_chord}]" in fixed_mst
              and wait("document.querySelector('#pvText') && document.querySelector('#pvText').textContent === arguments[0]", 10, fixed_mst))
        js("window.confirm = () => true; document.querySelector('#restoreBtn').click()")
        check("restore: back to the analysis", wait("document.querySelector('#srcText').textContent.includes('曲庫分析結果')", 10)
              and (d / "test_song.timeline.json").read_bytes() == before)

        # ---- unanalysed song: locked tabs
        drv.get(BASE + "/export.html?slug=demo_un")
        wait("ST.info", 10)
        tab("sheet")
        check("unanalysed: sheet tab locked + 前往工作區", js("return !document.querySelector('#lockBox').hidden")
              and js("return document.querySelector('#goWs').getAttribute('href')") == "index.html#song=demo_un"
              and js("return document.querySelector('#dlBtn').disabled"))
        tab("lyrics")
        check("unanalysed: TXT available from lyrics.txt", js("return ST.sel.lyrics") == "txt"
              and wait("document.querySelector('#pvText') && document.querySelector('#pvText').textContent.includes('第一句')", 10))
        check("unanalysed: LRC disabled with 需要分析", js("return document.querySelector('#optPanel input[value=lrc]').disabled")
              and "需要分析" in js("return document.querySelector('.fmt[data-f=lrc]').textContent"))
        check("unanalysed: no upload button", js("return document.querySelector('#uploadBtn').hidden"))
        shot("desktop_unanalysed")

        # ---- escaping
        drv.get(BASE + "/export.html?slug=xss_song")
        wait("ST.info", 10)
        time.sleep(1)
        check("hostile title / key shown as text", js("return document.body.dataset.pwned || null") is None
              and js("return document.querySelectorAll('img').length") == 0
              and js("return document.querySelector('#titleIn').value").startswith("<img"))

        # ---- JS transposition == Python
        drv.get(BASE + "/show.html")
        wait("typeof transposeChord === 'function'", 10)
        chords = sorted({c for _, c in sheet.chord_events(TL["bars"])} | {"C", "D/F#", "Bbm7", "Ebmaj7", "F#sus4", "G7", "Asus2", "Cadd9",
                                                                          "Bdim", "E7sus4", "Abm", "C#m7b5", "N", "X"})
        js_out = js("""const out = {}; for(const k of arguments[1]) for(let n = -11; n <= 11; n++)
                         for(const c of arguments[0]) out[k + '|' + n + '|' + c] = transposeChord(c, n, transposeKey(k, n)) + '/' + transposeKey(k, n);
                       return out;""", chords, ["C", "D", "Bb", "F#m", "Ebm", KEY or "G"])
        bad = [(k, v, sheet.transpose_chord(k.split("|")[2], int(k.split("|")[1]), sheet.transpose_key(k.split("|")[0], int(k.split("|")[1])))
                + "/" + sheet.transpose_key(k.split("|")[0], int(k.split("|")[1])))
               for k, v in js_out.items()
               if v != sheet.transpose_chord(k.split("|")[2], int(k.split("|")[1]), sheet.transpose_key(k.split("|")[0], int(k.split("|")[1])))
               + "/" + sheet.transpose_key(k.split("|")[0], int(k.split("|")[1]))]
        check(f"show.html transposeChord / transposeKey == Python ({len(js_out)} cases)", not bad, bad[:3])
        drv.get(BASE + "/export.html")
        wait("typeof transposeKey === 'function'", 10)
        keys = ["C", "C#", "Db", "D", "Eb", "E", "F", "F#", "Gb", "G", "Ab", "A", "Bb", "B", "Am", "C#m", "Ebm", "F#m", "Bbm", "Gm", "Dm7", "Fmaj7"]
        jk = js("const o = {}; for(const k of arguments[0]) for(let n = -11; n <= 11; n++) o[k + '|' + n] = transposeKey(k, n); return o;", keys)
        badk = [k for k, v in jk.items() if v != sheet.transpose_key(k.split("|")[0], int(k.split("|")[1]))]
        check(f"export.html transposeKey == Python ({len(jk)} cases)", not badk, badk[:3])
        check("no slug: song picker shown, columns hidden", wait("document.querySelectorAll('#songSel option').length === 4")
              and js("return document.querySelector('#cols').hidden"))
        set_select("#songSel", "test_song")
        check("picking a song loads it and sets ?slug=", wait("ST.info && ST.info.song.slug === 'test_song'", 10) and "slug=test_song" in drv.current_url)

        # ---- generic preview renderers used by later formats (iframe / slides / none)
        drv.get(BASE + "/export.html?slug=test_song")
        wait("ST.info && document.querySelector('#pvText')", 10)
        drv.get_log("browser")
        F = {"group_label": "樂譜", "label": "X", "desc": "說明"}
        js("ST.pvSeq++; renderPreview(arguments[0], {type:'iframe', info:'共 1 頁', html:'<!doctype html><style>p{color:red}</style><p>靜態頁</p><script>parent.document.body.dataset.pwned=1</script>'})", F)
        time.sleep(0.8)
        check("iframe preview: sandboxed srcdoc, scripts inside do not run", js("const f=document.querySelector('#pvBody iframe'); return !!f && f.getAttribute('sandbox') === '' && f.srcdoc.includes('靜態頁')")
              and js("return document.body.dataset.pwned || null") is None)
        js("renderPreview(arguments[0], {type:'slides', theme:'white', total:9, slides:[{label:'Verse 1', lines:['第一行','<b>第二行</b>']},{label:'', lines:['三']}]})", F)
        check("slides preview: thumbnails, text escaped", js("return document.querySelectorAll('#pvBody .slide.white').length") == 2
              and js("return document.querySelectorAll('#pvBody .slide b').length") == 0 and "共 9 頁" in js("return document.querySelector('#pvBody').textContent"))
        js("renderPreview(arguments[0], {type:'none', text:''})", F)
        check("none preview: description shown", "說明" in js("return document.querySelector('#pvBody').textContent"))
        js("renderPreview(arguments[0], {type:'image', url:'/api/export/test_song/mp3/preview/file'})", F)
        check("image preview: <img> with the URL", js("return document.querySelector('#pvBody img').getAttribute('src')") == "/api/export/test_song/mp3/preview/file")
        csp_logs = [m["message"] for m in drv.get_log("browser") if "Content Security Policy" in m["message"]]
        check("generic previews: no CSP violation from our page", not [c for c in csp_logs if "srcdoc" not in c and "about:" not in c], csp_logs[:2])

        # ---- layouts
        viewport(1280, 900)
        drv.get(BASE + "/export.html?slug=test_song")
        wait("ST.info && document.querySelector('#pvText')", 10)
        check("1280 px: no horizontal overflow", no_overflow())
        check("1280 px: two columns", js("return document.querySelector('#pvPanel').getBoundingClientRect().left > document.querySelector('#optPanel').getBoundingClientRect().right"))
        viewport(390, 844)
        drv.get(BASE + "/export.html?slug=test_song")
        wait("ST.info", 10)
        time.sleep(0.6)
        check("390 px: no horizontal overflow", no_overflow(), js("return document.documentElement.scrollWidth"))
        check("390 px: download bar fixed at the bottom", js("const b=document.querySelector('#mobBar').getBoundingClientRect(); return getComputedStyle(document.querySelector('#mobBar')).position === 'fixed' && Math.abs(b.bottom - innerHeight) < 2"))
        check("390 px: preview collapsed until asked", js("return getComputedStyle(document.querySelector('#pvBody')).display") == "none")
        js("document.querySelector('#pvToggle').click()")
        check("390 px: 看預覽 opens it", js("return getComputedStyle(document.querySelector('#pvBody')).display") != "none")
        for g in ("sheet", "media", "lyrics"):
            tab(g)
            time.sleep(0.4)
            if not no_overflow():
                check(f"390 px: no overflow on tab {g}", False)
        drv.save_screenshot(str(shots / "export_mobile.png"))
        viewport(1280, 900)

        # ---- empty library, file://
        drv.get(f"http://127.0.0.1:{P + 1}/export.html")
        check("empty library: 還沒有歌曲 + back to home", wait("!document.querySelector('#emptyBox').hidden", 10)
              and js("return document.querySelector('#emptyBox a').getAttribute('href')") == "index.html#new")
        drv.get(BASE + "/export.html?slug=nosuch")
        check("unknown slug: message + picker", wait("document.querySelector('#songErr').textContent.includes('沒有這首歌')", 10))
        drv.get((ROOT / "export.html").as_uri())
        check("file:// shows 請用 start.bat 啟動", wait("!document.querySelector('#noServer').hidden", 5))
        drv.get(BASE + "/export.html?slug=test_song")
        wait("ST.info", 10)
        logs = drv.get_log("browser")
        errs = [m["message"] for m in logs if m["level"] == "SEVERE" and "favicon" not in m["message"]
                and "status of 4" not in m["message"] and "file://" not in m["message"] and "/export.html" not in m["message"].split(" ")[0]]
        csp = [m["message"] for m in logs if "Content Security Policy" in m["message"] or "Refused to" in m["message"]]
        check("no JS errors", not errs, "; ".join(e[:150] for e in errs[:3]))
        check("no CSP violations", not csp, "; ".join(c[:150] for c in csp[:3]))
    finally:
        drv.quit()


def track_keys():
    """Key settings carried in from the player / sheet page: export.html?slug=..&transpose=&capo=&chords=
    (docs/plans/2026-12-transpose-capo-design.md 6.3, X-01..X-06; X-02 also runs in player_e2e / show_e2e)."""
    if args.no_browser:
        return
    print("== keys carried into the export page")
    from selenium import webdriver

    opt = webdriver.ChromeOptions()
    for a in ("--headless=new", "--window-size=1280,900", "--autoplay-policy=no-user-gesture-required"):
        opt.add_argument(a)
    opt.set_capability("goog:loggingPrefs", {"browser": "ALL"})
    drv = webdriver.Chrome(options=opt)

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

    # chord formats = the ones with the key AND capo options (the staff-notation formats have a key but no capo: track_score)
    KV = """return ST.info.formats.filter(f => f.options.some(o => o.id === 'transpose') && f.options.some(o => o.id === 'capo'))""" \
         """.map(f => [f.id, vals(f).transpose, vals(f).capo, vals(f).chords])"""
    K0 = KEY or "C"
    try:
        drv.get(BASE + "/export.html?slug=test_song")
        wait("ST.info", 10)
        stored0 = js("return localStorage.getItem('autostrum.export.opts')")
        # X-01
        drv.get(BASE + "/export.html?slug=test_song&fmt=chordpro&transpose=-3&capo=2&chords=shape")
        wait("ST.info && cur()", 10)
        kv = js(KV)
        desc = sheet.Voicing(K0, -3, 2, "shape").describe()
        ctl = js("return [document.querySelector('#o_transpose').value, document.querySelector('#o_capo').value,"
                 " document.querySelector('input[name=o_chords][data-ci=\"0\"]').checked, cur().id]")
        api = req("GET", "/api/export/test_song/chordpro?transpose=-3&capo=2&chords=shape")[2].decode()
        ok_pv = wait("document.querySelector('#pvTitle').textContent.includes(arguments[0]) && document.querySelector('#pvText')"
                     " && document.querySelector('#pvText').textContent === arguments[1]", 10, desc, api)
        check("X-01 ?transpose=-3&capo=2&chords=shape: every chord format takes −3 / 2 / 指型; ChordPro preview header == Voicing.describe()",
              kv and all(x[1:] == [-3, 2, "shape"] for x in kv) and ctl == ["-3", "2", True, "chordpro"] and ok_pv,
              f"{kv[:3]} {ctl} {js('return document.querySelector(arguments[0]).textContent', '#pvTitle')!r} want {desc!r}")
        # X-04
        stored1 = js("return localStorage.getItem('autostrum.export.opts')")
        drv.get(BASE + "/export.html?slug=test_song&fmt=chordpro")
        wait("ST.info && cur()", 10)
        kv2 = js(KV)
        check("X-04 carried values are not remembered: localStorage unchanged, a plain reload is back to 0 / 0",
              stored1 == stored0 and all(x[1:3] == [0, 0] for x in kv2), f"{stored0!r} {stored1!r} {kv2[:2]}")
        # X-03
        drv.get_log("browser")
        drv.get(BASE + "/export.html?slug=test_song&fmt=mst&transpose=99&capo=-1&chords=%3Cscript%3Ealert(1)%3C%2Fscript%3E")
        wait("ST.info && cur()", 10)
        time.sleep(0.5)
        kv3 = js(KV)
        errs = [m["message"] for m in drv.get_log("browser") if m["level"] == "SEVERE" and "favicon" not in m["message"]]
        check("X-03 bad values (transpose=99, capo=-1, chords=<script>) ignored, defaults, no errors",
              all(x[1:3] == [0, 0] and x[3] in ("shape", "actual") for x in kv3) and not errs and js("return document.querySelectorAll('script').length") == 1,
              f"{kv3[:2]} {errs[:2]}")
        # X-05
        drv.get(BASE + "/export.html?slug=test_song&fmt=mst&capo=10&chords=shape")
        wait("ST.info && cur()", 10)
        st10, _, b10 = req("GET", "/api/export/test_song/mst?capo=10&chords=shape")
        ok5 = js("return vals(fmtById('mst')).capo") == 10 and st10 == 200 and "capo: 10\n" in b10.decode() \
            and f"key: {sheet.transpose_key(K0, -10)}\n" in b10.decode() \
            and wait("document.querySelector('#pvText') && document.querySelector('#pvText').textContent === arguments[0]", 10, b10.decode())
        drv.get(BASE + "/export.html?slug=test_song&fmt=mst&capo=12")
        wait("ST.info && cur()", 10)
        check("X-05 capo=10 carried in and exported (limit 11); capo=12 ignored", ok5 and js("return vals(fmtById('mst')).capo") == 0
              and req("GET", "/api/export/test_song/mst?capo=12")[0] == 400 and req("GET", "/api/export/test_song/mst?capo=11")[0] == 200, f"{st10}")
        # X-06 (+ X-02): the player's .mst and the export of the same settings agree
        drv.get(BASE + "/player.html?audio=/library/test_song/test_song.mp3&timeline=/library/test_song/test_song.timeline.json")
        wait("!!TL", 10)
        q0 = js("return exportQuery()")
        js("const a = document.querySelector('#aKey'); a.value = '-3'; a.dispatchEvent(new Event('change'));"
           "const c = document.querySelector('#capo'); c.value = '2'; c.dispatchEvent(new Event('change'));")
        q = js("return exportQuery()")
        pm = js("return buildMst()").split("\n")
        ex = req("GET", f"/api/export/test_song/mst?{q}")[2].decode().split("\n")
        drv.get(f"{BASE}/export.html?slug=test_song&fmt=mst&{q}")
        wait("ST.info && cur()", 10)
        same_pv = wait("document.querySelector('#pvText') && document.querySelector('#pvText').textContent === arguments[0]", 10, "\n".join(ex))
        check("X-02 player exportQuery(): '' by default, then transpose=-3&capo=2&chords=shape", q0 == "" and q == "transpose=-3&capo=2&chords=shape", f"{q0!r} {q!r}")
        check("X-06 player buildMst() and the export with the same query agree on key: / capo: / chords (and the preview shows it)",
              [x for x in pm if x.startswith(("key:", "capo:"))] == [x for x in ex if x.startswith(("key:", "capo:"))] == [f"key: {sheet.transpose_key(K0, -5)}", "capo: 2"]
              and pm[7:] == ex[7:] and same_pv, f"{pm[:7]} {ex[:7]}")
    finally:
        drv.quit()


def track_score():
    """Staff notation (round 3 M2): lead sheet / piano score PDF, PNG, HTML, MusicXML, MIDI (karastrum/exporters/score.py)."""
    import re

    print("== staff notation")
    voc = src / "test_song" / "test_song_work" / "vocals.wav"
    if not voc.is_file():
        print("SKIP staff notation: LIBRARY_DIR/test_song/test_song_work/vocals.wav is missing (an analysed test_song)")
        return
    sc = lib / "sc_song"
    (sc / "sc_song_work").mkdir(parents=True)
    for f, g in (("test_song.mp3", "sc_song.mp3"), ("test_song.timeline.json", "sc_song.timeline.json"), ("test_song.lyrics.txt", "sc_song.lyrics.txt")):
        shutil.copy2(d / f, sc / g)
    shutil.copy2(voc, sc / "sc_song_work" / "vocals.wav")
    (sc / "meta.json").write_text(json.dumps({"slug": "sc_song", "title": "五線譜測試", "duration": 55.4}, ensure_ascii=False), encoding="utf-8")
    sx = lib / "sc_xss"
    shutil.copytree(sc, sx, ignore=shutil.ignore_patterns("*.melody.json", "*_export"))
    for f in list(sx.iterdir()):
        if f.name.startswith("sc_song"):
            f.rename(sx / f.name.replace("sc_song", "sc_xss"))
    (sx / "meta.json").write_text(json.dumps({"slug": "sc_xss", "title": XSS, "duration": 55.4}, ensure_ascii=False), encoding="utf-8")
    ids = ("melody_pdf", "melody_png", "melody_html", "piano_pdf", "piano_png", "piano_html", "musicxml", "midi")
    k = KEY or "C"

    def job(slug, fmt, options, port=P, timeout=120):
        st, _, b = req("POST", f"/api/export/{slug}/{fmt}", None, {"options": options}, port=port)
        if st != 200:
            return {"status": f"http {st}", "error": b[:200]}
        jid = json.loads(b)["job"]
        t0 = time.time()
        while time.time() - t0 < timeout:
            st, v = jget(f"/api/jobs/{jid}", port=port)
            if st == 200 and v["status"] in ("done", "error", "cancelled"):
                return v
            time.sleep(0.25)
        return {"status": "timeout"}

    # ---- API
    st, info = jget("/api/export/sc_song")
    fm = {f["id"]: f for f in info["formats"]}
    check("score: the 8 formats are described in the sheet tab and available (analysed + vocals)",
          all(i in fm and fm[i]["group"] == "sheet" and fm[i]["available"] and fm[i]["mode"] == "job" and "實驗" in fm[i]["desc"] for i in ids),
          {i: (fm.get(i) or {}).get("reason") for i in ids})
    check("score: only the two PDFs in the main list, PNG / HTML / MusicXML / MIDI under 進階; options per format (difficulty only for the piano, no capo)",
          [i for i in ids if not fm[i]["advanced"]] == ["melody_pdf", "piano_pdf"] and fm["piano_pdf"]["options"][0]["id"] == "difficulty"
          and not any(o["id"] == "difficulty" for o in fm["melody_pdf"]["options"])
          and not any(o["id"] in ("capo", "chords") for i in ids for o in fm[i]["options"]))
    um = {f["id"]: f for f in jget("/api/export/test_song")[1]["formats"]}
    check("score: a song without _work/vocals.wav -> 需要重新分析 (and the other sheet formats stay available)",
          all(not um[i]["available"] and um[i]["reason"] == "需要重新分析" for i in ids) and um["pdf"]["available"])
    st, _, _ = req("GET", "/api/export/sc_song/musicxml")
    check("score: GET of a job format -> 400", st == 400)
    st, _, b = req("POST", "/api/export/test_song/melody_pdf", None, {"options": {}})
    check("score: POST for a song without vocals -> 409 需要重新分析", st == 409 and "重新分析" in json.loads(b).get("error", ""))
    st, _, _ = req("POST", "/api/export/sc_song/piano_pdf", None, {"options": {"difficulty": "hard"}})
    check("score: bad difficulty -> 400", st == 400)
    t0 = time.time()
    v = job("sc_song", "musicxml", {"score": "piano", "difficulty": "standard", "transpose": 2})
    st, h, xb = req("GET", v["result"]["url"]) if v.get("status") == "done" else (0, {}, b"")
    xml = xb.decode("utf-8", "replace")
    check(f"score: MusicXML job (piano, +2) -> file with the song title, two staves ({time.time() - t0:.1f}s, first time with the pitch tracker)",
          st == 200 and xml.startswith("<?xml") and "<staves>2</staves>" in xml
          and cd_name(h) == f"五線譜測試 - 鋼琴譜（標準） ({sheet.transpose_key(k, 2)}).musicxml", f"{v.get('status')} {v.get('error')} {cd_name(h)}")
    from karastrum import score as SC

    tl_sc = json.loads((sc / "sc_song.timeline.json").read_text(encoding="utf-8"))
    check("score: the downloaded MusicXML has every measure right", xml and not SC.check_measures(xml, tl_sc))
    try:
        import music21

        s = music21.converter.parse(xml, format="musicxml")
        check("score: music21 parses the downloaded MusicXML (2 staves)", len(s.parts) == 2)
    except ImportError:
        print("SKIP music21 parse: music21 is not installed")
    v = job("sc_song", "midi", {})
    st, h, mb = req("GET", v["result"]["url"]) if v.get("status") == "done" else (0, {}, b"")
    check("score: MIDI job -> a .mid (MThd) with the melody", st == 200 and mb[:4] == b"MThd" and cd_name(h).endswith(".mid")
          and len(SC.read_midi(mb)["notes"]) > 10)
    st, p = jget("/api/export/sc_song/melody_pdf/preview?footer=CCLI%20%23777")
    html = p.get("html", "") if st == 200 else ""
    check("score: lead sheet preview = static iframe page (SVG, no script, footer), header with the draft sentence",
          p.get("type") == "iframe" and "<svg" in html and "<script" not in html.lower() and "CCLI #777" in html
          and "草稿" in p.get("info", "") and "共 " in p.get("info", ""), f"{st} {p.get('type')} {p.get('info')}")
    check("score: the preview's fallback opens the MusicXML format", p.get("fallback", {}).get("url") == "/export.html?slug=sc_song&fmt=musicxml")
    pdfs = {}
    for fmt, opts in (("melody_pdf", {}), ("piano_pdf", {"difficulty": "broken"})):
        t0 = time.time()
        v = job("sc_song", fmt, opts)
        st, h, pb = req("GET", v["result"]["url"]) if v.get("status") == "done" else (0, {}, b"")
        from karastrum.exporters import score as XS

        pdfs[fmt] = XS.pdf_page_count(pb) if pb[:5] == b"%PDF-" else 0
        check(f"score: {fmt} job -> PDF of {pdfs[fmt]} page(s) ({time.time() - t0:.1f}s)", st == 200 and pdfs[fmt] >= 1, f"{v.get('status')} {v.get('error')}")
    v = job("sc_song", "piano_png", {"scale": 1})
    st, h, gb = req("GET", v["result"]["url"]) if v.get("status") == "done" else (0, {}, b"")
    check("score: piano PNG job -> PNG 794 px wide", st == 200 and gb[:4] == b"\x89PNG" and int.from_bytes(gb[16:20], "big") == 794)
    v = job("sc_song", "melody_html", {})
    st, h, hb = req("GET", v["result"]["url"]) if v.get("status") == "done" else (0, {}, b"")
    check("score: HTML job -> the static page (no script)", st == 200 and b"<svg" in hb and b"<script" not in hb.lower() and cd_name(h).endswith(".html"))
    st, _, b = req("POST", "/api/export/sc_song/zip", None, {"items": [{"format": "melody_pdf"}, {"format": "musicxml"}, {"format": "midi"},
                                                                         {"format": "piano_pdf", "options": {"difficulty": "broken"}}]})
    v = wait_job(json.loads(b)["job"], timeout=120) if st == 200 else {}
    names = []
    if v.get("status") == "done":
        names = zipfile.ZipFile(io.BytesIO(req("GET", v["result"]["url"])[2])).namelist()
    check("score: ZIP with the new formats", sorted(n.rsplit(".", 1)[1] for n in names) == ["mid", "musicxml", "pdf", "pdf"], names)
    st, p = jget("/api/export/sc_xss/melody_pdf/preview")
    hx = p.get("html", "")
    check("score: a title with markup stays text in the engraved page", st == 200 and "<svg" in hx and "<img" not in hx.lower()
          and not re.search(r"<[^>]*\son\w+=", hx) and "&lt;img" in hx, f"{st} {p.get('type')}")
    bad = [(u, req("GET", u)[0]) for u in ("/vendor/opensheetmusicdisplay/opensheetmusicdisplay.min.js", "/vendor/opensheetmusicdisplay/LICENSE.txt",
                                           "/vendor/opensheetmusicdisplay/VERSION.txt", "/library/sc_song/sc_song.melody.json",
                                           "/library/sc_song/sc_song_export/score/")]
    check("score: the vendored OSMD, melody.json and the engraving cache are not served", all(s == 404 for _, s in bad), bad)

    # ---- a server that finds no browser: the formats stay listed, the reason + fallback instead of an error
    env3 = dict(env, AUTOSTRUM_BROWSER="none")
    P3 = P + 7  # clear of the other tests' default ports (8793-8798)
    srv3 = subprocess.Popen([sys.executable, str(ROOT / "server.py"), "--port", str(P3), "--quiet", "--library", str(lib)],
                            cwd=str(ROOT), env=env3, stdout=slog, stderr=slog)
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{P3}/api/library", timeout=1).read()
                break
            except OSError:
                time.sleep(0.1)
        st, info3 = jget("/api/export/sc_song", port=P3)
        f3 = {f["id"]: f for f in info3["formats"]} if st == 200 else {}
        check("no browser: score formats still available (listed)", all(f3.get(i, {}).get("available") for i in ids))
        st, p3 = jget("/api/export/sc_song/piano_pdf/preview?difficulty=standard", port=P3)
        check("no browser: preview = the reason (not an error), fallback to MusicXML",
              st == 200 and p3["type"] == "none" and "找不到" in p3.get("text", "") and p3.get("fallback", {}).get("url", "").endswith("fmt=musicxml"),
              f"{st} {p3}")
        v = job("sc_song", "melody_pdf", {"footer": "x"}, port=P3)
        check("no browser: the PDF job ends with the sentence (改用 MusicXML), no traceback",
              v.get("status") == "error" and "改用 MusicXML" in (v.get("error") or "") and "Traceback" not in (v.get("error") or ""), str(v.get("error")))
        v = job("sc_song", "musicxml", {"lyrics": False}, port=P3)
        check("no browser: MusicXML still made", v.get("status") == "done")
    finally:
        srv3.terminate()
        try:
            srv3.wait(5)
        except subprocess.TimeoutExpired:
            srv3.kill()
    if args.no_browser:
        return

    # ---- the page
    from selenium import webdriver

    opt = webdriver.ChromeOptions()
    for a in ("--headless=new", "--window-size=1280,1000", "--no-first-run"):
        opt.add_argument(a)
    opt.add_experimental_option("prefs", {"download.default_directory": str(dl), "download.prompt_for_download": False})
    opt.set_capability("goog:loggingPrefs", {"browser": "ALL"})
    drv = webdriver.Chrome(options=opt)
    drv.execute_cdp_cmd("Browser.setDownloadBehavior", {"behavior": "allow", "downloadPath": str(dl)})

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

    try:
        drv.get(BASE + "/export.html?slug=sc_song&fmt=melody_pdf&transpose=2&capo=3&chords=shape")
        check("page: opens on 主旋律譜 PDF (fmt=), the carried key applies (no capo option)",
              wait("ST.info && cur() && cur().id === 'melody_pdf'", 10) and js("return vals(cur()).transpose") == 2
              and js("return vals(cur()).capo") is None and js("return ST.tab") == "sheet")
        rows = js("return [...document.querySelectorAll('#fmtList .fmt')].map(r => [r.dataset.f, r.querySelector('.fl').textContent, r.querySelector('.fd').textContent])")
        adv = js("return [...document.querySelectorAll('#advList .fmt')].map(r => r.dataset.f)")
        check("page: the sheet tab's main list = the 5 sheet formats + 主旋律譜 PDF + 鋼琴譜 PDF (7 rows, 實驗); the other six under 進階",
              [r[0] for r in rows] == ["pdf", "png", "html", "chordpro", "mst", "melody_pdf", "piano_pdf"]
              and all("實驗" in r[2] for r in rows if r[0] in ids)
              and [a for a in adv if a in ids] == ["melody_png", "melody_html", "piano_png", "piano_html", "musicxml", "midi"], f"{rows} {adv}")
        check("page: preview = sandboxed iframe with the engraved sheet, header with the draft sentence",
              wait("document.querySelector('#pvBody iframe') && document.querySelector('#pvBody iframe').srcdoc.includes('<svg')", 30)
              and js("return document.querySelector('#pvBody iframe').getAttribute('sandbox')") == ""
              and "草稿" in js("return document.querySelector('#pvTitle').textContent")
              and f"調 {sheet.transpose_key(k, 2)}" in js("return document.querySelector('#pvTitle').textContent"))
        check("page: fallback link to MusicXML under the button", wait("!document.querySelector('#fbLink').hidden", 5)
              and "fmt=musicxml" in js("return document.querySelector('#fbLink a').getAttribute('href')"))
        js("document.querySelector('#optPanel input[name=fmt][value=\"piano_pdf\"]').click()")
        check("page: 鋼琴譜 PDF has the difficulty choice (簡易／標準／分解)", wait("cur().id === 'piano_pdf' && document.querySelector('input[name=o_difficulty]')", 5)
              and js("return [...document.querySelectorAll('input[name=o_difficulty]')].map(i => i.parentNode.textContent.trim())") == ["簡易", "標準", "分解"])
        js("document.querySelector('input[name=o_difficulty][data-ci=\"2\"]').click()")
        check("page: difficulty 分解 -> the preview is engraved again", wait("document.querySelector('#pvBody iframe') && document.querySelector('#pvBody iframe').srcdoc.includes('鋼琴譜（分解）')", 30))
        for f in list(dl.iterdir()):
            f.unlink()
        js("document.querySelector('#dlBtn').click()")
        want = f"五線譜測試 - 鋼琴譜（分解） ({sheet.transpose_key(k, 2)}).pdf"
        t0 = time.time()
        got = None
        while time.time() - t0 < 90 and got is None:
            got = next((p for p in dl.iterdir() if p.name == want), None)
            time.sleep(0.3)
        check("page: 產生並下載 -> the PDF arrives with its Chinese name", got is not None and got.read_bytes()[:5] == b"%PDF-", [p.name for p in dl.iterdir()])
        drv.get(BASE + "/export.html?slug=test_song")
        wait("ST.info", 10)
        js("document.querySelector('.tab[data-g=\"sheet\"]').click()")
        time.sleep(0.3)
        sc_rows = js("return [...document.querySelectorAll('#optPanel .fmt')].filter(r => arguments[0].includes(r.dataset.f))"
                     ".map(r => [r.dataset.f, r.classList.contains('off'), (r.querySelector('.badge') || {}).textContent])", list(ids))
        check("page: a song without vocals shows 需要重新分析 on all 8 score rows (disabled; 2 in the list, 6 under 進階)",
              len(sc_rows) == 8 and all(r[1] and r[2] == "需要重新分析" for r in sc_rows), str(sc_rows))
        drv.get(BASE + "/export.html?slug=sc_song&fmt=melody_png")
        check("page: fmt=melody_png opens 進階 with the long-image preview",
              wait("ST.info && cur() && cur().id === 'melody_png' && document.querySelector('#advBox').open"
                   " && document.querySelector('#pvBody iframe') && document.querySelector('#pvBody iframe').srcdoc.includes('<svg')", 30))
        drv.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 1, "mobile": True})
        drv.get(BASE + "/export.html?slug=sc_song&fmt=piano_pdf")
        wait("ST.info && cur()", 10)
        time.sleep(0.5)
        check("page: 390 px wide without horizontal overflow (score rows)", js("return document.documentElement.scrollWidth <= window.innerWidth + 1"))
        logs = drv.get_log("browser")
        errs = [m["message"] for m in logs if m["level"] == "SEVERE" and "favicon" not in m["message"]]
        csp = [m["message"] for m in logs if "Content Security Policy" in m["message"] or "Refused to" in m["message"]]
        check("page: no JS errors / CSP violations with the score formats", not errs and not csp, "; ".join((errs + csp)[:3]))
    finally:
        drv.quit()


# export tracks: add one function + one line here
TRACKS: list = [("keys", track_keys), ("score", track_score)]

try:
    sec_api()
    if not args.no_browser:
        sec_browser()
    for name, fn in TRACKS:
        fn()
finally:
    for s in (srv, srv2):
        s.terminate()
        try:
            s.wait(5)
        except subprocess.TimeoutExpired:
            s.kill()
    slog.close()
    if fails:
        print("---- server log (tail)")
        print("\n".join((tmp / "server.log").read_text(encoding="utf-8", errors="replace").splitlines()[-30:]))
    shutil.rmtree(tmp, ignore_errors=True)

print(f"\n{'ALL PASS' if not fails else str(len(fails)) + ' FAIL: ' + ', '.join(fails)}")
sys.exit(1 if fails else 0)
