"""Browser test of the home page's local-file import, YouTube-original candidates and lyrics language picker.

    python tests/import_e2e.py [shot_dir] [--port 8796] [--chrome PATH]

Uses Playwright for Python (`pip install playwright`; the browser is Chrome / Edge / Chromium: --chrome PATH or
AUTOSTRUM_CHROME, else Playwright's own Chromium or the installed Chrome). No network, no models: a runner
starts the real server.py with the YouTube search and the YouTube download replaced by local stand-ins.

Checks: 「使用本機檔案」 upload → import job → workspace of the new local song, step-1 summary, candidate list
(length match, most likely, YouTube links), library badge, 「帶入」 of embedded lyrics, editing the search,
「改用這個版本」 → download → the YouTube song's workspace, 「下載 mp3」 from a URL, language picker (options from /api/languages,
sent with 分析, remembered per song after a reload), a file over --max-upload refused before uploading,
390 px layout without horizontal overflow.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from karastrum import media_import as MI  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("shots", nargs="?", default=str(ROOT / "tests" / "out"))
ap.add_argument("--port", type=int, default=8796)
ap.add_argument("--chrome", default=os.environ.get("AUTOSTRUM_CHROME"))
args = ap.parse_args()
shots = Path(args.shots)
shots.mkdir(parents=True, exist_ok=True)
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""), flush=True)
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="karastrum_import_e2e_"))
lib = tmp / "library"
lib.mkdir()
ff = MI._ffmpeg(None)


def make(name, *a):
    p = tmp / name
    subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", *a, str(p)], check=True)
    return p


mp4 = make("讚美之泉 - 主我神.mp4", "-f", "lavfi", "-i", "sine=frequency=440:duration=30", "-f", "lavfi",
           "-i", "color=c=blue:s=160x120:d=30", "-shortest", "-metadata", "title=主我神", "-metadata", "artist=讚美之泉",
           "-metadata", "lyrics=[Verse]\n主我神 我讚美你\n你是我的主", "-c:v", "libx264", "-c:a", "aac")
yt_mp3 = make("yt.mp3", "-f", "lavfi", "-i", "sine=frequency=330:duration=30", "-c:a", "libmp3lame")
big = tmp / "big.mp3"
big.write_bytes(b"\0" * (2 << 20))

CANDS = [{"id": "bbbbbbbbbbb", "title": "主我神 讚美之泉 官方MV", "duration": 30, "channel": "讚美之泉"},
         {"id": "aaaaaaaaaaa", "title": "主我神 cover", "duration": 200, "channel": "someone"}]
runner = tmp / "run_server.py"
runner.write_text(f"""import json, sys, shutil
sys.path.insert(0, {str(ROOT)!r})
from karastrum import identify
CANDS = {json.dumps(CANDS, ensure_ascii=False)}
identify.youtube_search = lambda q, n=5, timeout=30: [dict(c, title=c["title"] + (" " + q if q.endswith("live") else "")) for c in CANDS]
import server

def fake_download(url):  # instead of yt-dlp: the video id's folder from a local mp3
    def fn(job):
        vid = server.youtube_video_id(url)
        d = server.LIBRARY / vid
        d.mkdir(parents=True, exist_ok=True)
        shutil.copy({str(yt_mp3)!r}, d / f"{{vid}}.mp3")
        (d / "meta.json").write_text(json.dumps({{"slug": vid, "title": "主我神 (YouTube)", "url": url, "video_id": vid,
            "duration": 30, "description": "主我神 我讚美你"}}, ensure_ascii=False), encoding="utf-8")
        job["slug"] = vid
        server.job_log(job, "fake download done")
    return fn

server.download_job = fake_download
sys.exit(server.main(sys.argv[1:]))
""", encoding="utf-8")
env = dict(os.environ, PYTHONIOENCODING="utf-8")
env.pop("AUTOSTRUM_ACOUSTID_KEY", None)
srv = subprocess.Popen([sys.executable, str(runner), "--port", str(args.port), "--quiet", "--library", str(lib),
                        "--max-upload", "1"], cwd=str(ROOT), env=env)
BASE = f"http://127.0.0.1:{args.port}"
for _ in range(100):
    try:
        urllib.request.urlopen(BASE + "/api/library", timeout=1).read()
        break
    except OSError:
        time.sleep(0.1)

pw = sync_playwright().start()
launch = {"executable_path": args.chrome} if args.chrome else {}
for cand in ([] if args.chrome else ["/opt/pw-browsers/chromium-1243/chrome-linux64/chrome"]):
    if Path(cand).exists():
        launch = {"executable_path": cand}
try:
    browser = pw.chromium.launch(**launch)
except Exception:  # noqa: BLE001 - no Playwright browser downloaded: the installed Chrome
    browser = pw.chromium.launch(channel="chrome")
page = browser.new_page(viewport={"width": 1280, "height": 900})
errors = []
page.on("pageerror", lambda e: errors.append(str(e)))
page.on("dialog", lambda d: d.accept())

def wait(expr, timeout=10000):
    """page.wait_for_function would eval a string, which the page's CSP forbids: poll page.evaluate instead."""
    end = time.time() + timeout / 1000
    while time.time() < end:
        if page.evaluate(expr):
            return
        time.sleep(0.1)
    raise TimeoutError(expr)


try:
    # the upload limit here is 1 MB (--max-upload 1), so make the test file smaller if needed
    if mp4.stat().st_size > 1 << 20:
        print("note: test mp4 bigger than 1 MB")
    page.goto(BASE + "/#new")
    page.wait_for_selector("#fileBtn", state="visible")
    check("step 1 offers a local file", "本機檔案" in page.inner_text("#s1 h3") and page.is_visible("#fileBtn"))
    wait("document.querySelectorAll('#lang option').length > 5")
    opts = page.eval_on_selector_all("#lang option", "os => os.map(o => o.value)")
    check("language picker: auto first, aligned languages from the server", opts[0] == "auto"
          and {"zh", "en", "ko", "es"} <= set(opts) and "vi" not in opts, repr(opts))

    page.set_input_files("#fileIn", str(big))
    wait("document.querySelector('#fileErr').textContent.length > 0")
    check("file over --max-upload refused before uploading", "太大" in page.inner_text("#fileErr")
          and not list((lib / ".uploads").glob("*")) if (lib / ".uploads").exists() else "太大" in page.inner_text("#fileErr"))

    page.set_input_files("#fileIn", str(mp4))
    wait("location.hash.startsWith('#song=local_')", timeout=30000)
    slug = page.evaluate("location.hash.slice(6)")
    page.wait_for_selector("#ytm:not([hidden]) .ytc", timeout=10000)
    check("workspace opens the imported song", page.inner_text("#wsTitle") == "主我神", page.inner_text("#wsTitle"))
    check("step 1 summary names the file", "已匯入本機檔案" in page.inner_text("#s1done") and mp4.name in page.inner_text("#s1done"))
    rows = page.query_selector_all("#ytList .ytc")
    check("two candidates listed", len(rows) == 2)
    first = rows[0].inner_text() if rows else ""
    check("best candidate: length match + most likely", "長度相符" in first and "最可能" in first, first)
    check("candidate thumbnail on ytimg", (rows[0].query_selector("img").get_attribute("src") or "").startswith("https://i.ytimg.com/"))
    check("search box holds the query from the tags", page.input_value("#ytQ") == "讚美之泉 主我神", page.input_value("#ytQ"))
    check("note says where the query came from", "歌名標籤" in page.inner_text("#ytList"))
    check("library card badge 本機檔案", "本機檔案" in page.inner_text(f'#lib .card[data-slug="{slug}"]'))
    check("step 2 unlocked", "locked" not in (page.get_attribute("#s2", "class") or ""))

    page.click("#descBtn")
    wait("document.querySelector('#lyrics').value.includes('主我神')")
    check("「帶入」 puts the embedded lyrics in", "你是我的主" in page.input_value("#lyrics")
          and "內嵌" in page.inner_text("#lyrMsg"), page.inner_text("#lyrMsg"))

    page.fill("#ytQ", "主我神 live")
    page.click("#ytSearch")
    wait("document.querySelector('#ytList').textContent.includes('主我神 live')")
    check("edited search re-lists candidates", "你輸入的文字" in page.inner_text("#ytList"))

    page.select_option("#lang", "ko")
    with page.expect_request(lambda r: r.url.endswith("/api/analyze")) as rq:
        page.click("#anBtn")
    body = json.loads(rq.value.post_data or "{}")
    check("分析 sends the chosen language", body.get("lang") == "ko", repr(body))
    time.sleep(0.5)
    meta = json.loads((lib / slug / "meta.json").read_text(encoding="utf-8"))
    check("language remembered in meta.json", meta.get("lang") == "ko", repr(meta.get("lang")))

    page.set_viewport_size({"width": 390, "height": 844})
    page.reload()
    page.wait_for_selector("#ytm:not([hidden]) .ytc", timeout=10000)
    wait("document.querySelector('#lang').value === 'ko'", timeout=5000)
    check("language restored after a reload", page.input_value("#lang") == "ko")
    ow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check("390 px: no horizontal overflow", ow <= 1, ow)
    page.screenshot(path=str(shots / "import_390.png"), full_page=True)
    page.set_viewport_size({"width": 1280, "height": 900})
    page.locator("#s1").screenshot(path=str(shots / "import_step1.png"))

    page.locator("#ytList .ytc button").first.click()
    wait("location.hash === '#song=bbbbbbbbbbb' && document.querySelector('#wsTitle').textContent.includes('YouTube')", timeout=15000)
    check("「改用這個版本」 downloads and opens the YouTube song", page.inner_text("#wsTitle") == "主我神 (YouTube)"
          and page.is_hidden("#ytm"))
    check("local song still in the library", page.query_selector(f'#lib .card[data-slug="{slug}"]') is not None)
    page.click("#anotherBtn")
    page.fill("#url", "https://youtu.be/ccccccccccc")
    page.click("#dlBtn")
    wait("location.hash === '#song=ccccccccccc' && document.querySelector('#wsTitle').textContent.includes('YouTube')", timeout=15000)
    check("「下載 mp3」 (YouTube URL) still downloads and opens the song", "已下載" in page.inner_text("#s1done")
          and page.is_hidden("#ytm") and page.is_enabled("#dlBtn"))
    check("no page errors", not errors, repr(errors))
finally:
    browser.close()
    pw.stop()
    srv.terminate()
    try:
        srv.wait(10)
    except subprocess.TimeoutExpired:
        srv.kill()
    shutil.rmtree(tmp, ignore_errors=True)

print()
print("ALL PASS" if not fails else f"{len(fails)} FAIL: " + ", ".join(fails))
sys.exit(1 if fails else 0)
