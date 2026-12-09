"""Headless-Chrome end-to-end test of the home hub (index.html) against a real server.py.

    python tests/home_e2e.py LIBRARY_DIR [shot_dir] [--reference FILE] [--port 8798] [--skip-analyze] [--skip-prepare]
        [--real SLUG --real-reference FILE --expect-order "Verse 1 → ..."]

LIBRARY_DIR must contain an analyzed song folder `test_song/` (test_song.mp3 + test_song.lyrics.txt,
e.g. a copy of library/test_song). A second, unanalyzed song is made from its mp3.
--real SLUG also copies a real YouTube song from LIBRARY_DIR (mp3, meta.json without "description",
timeline, <slug>_work stems/ASR cache) and tests: 「從影片說明帶入」 via yt-dlp (network), 「整理歌詞」
on that description (sung order), and the reference compare with --real-reference (e.g. Chordify HTML).
Everything runs on a temporary copy, so the original library is never modified.

Checks: home + tutorial, library cards and badges, card / workspace thumbnails (picture, ♪ placeholder, fixed 16:9 box:
nothing moves when the picture loads; an older YouTube song's ♪ box fetches it - the ?fetch=1 answer is faked, no
network), workspace stepper lock/unlock states,
「從影片說明帶入」 error path, 「整理歌詞」 job → textarea + undo, analyze end-to-end,
step 3's 「🎸 吉他刷法分析」 switch (the only new control; off by default, remembered in localStorage, on for a song
whose analysis has strum = has_strum, 「▶ 補上刷法分析」 when it is on and the song has none, "strum" in the
/api/analyze body - faked first, then the real analysis runs with it on; nothing else moves on the page),
reference → summary + compare report (+ only-mismatch filter, library accuracy badge),
step-5 links, 390 px / 1280 px layouts without horizontal overflow, file:// message.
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

from selenium import webdriver
from selenium.webdriver.common.by import By

ROOT = Path(__file__).resolve().parents[1]

ap = argparse.ArgumentParser()
ap.add_argument("library")
ap.add_argument("shots", nargs="?", default=str(ROOT / "tests" / "out"))
ap.add_argument("--reference", help="reference answer to paste in step 4 (default: chord chart built from the timeline)")
ap.add_argument("--port", type=int, default=8798)
ap.add_argument("--skip-analyze", action="store_true")
ap.add_argument("--skip-prepare", action="store_true")
ap.add_argument("--real")
ap.add_argument("--real-reference")
ap.add_argument("--expect-order")
args = ap.parse_args()
shots = Path(args.shots)
shots.mkdir(parents=True, exist_ok=True)

src = Path(args.library)
tmp = Path(tempfile.mkdtemp(prefix="karastrum_home_"))
lib = tmp / "library"
lib.mkdir()
shutil.copytree(src / "test_song", lib / "test_song")
for f in ("test_song.reference.json", "test_song.compare.json"):
    (lib / "test_song" / f).unlink(missing_ok=True)
demo = lib / "demo_unanalyzed"
demo.mkdir()
shutil.copy2(src / "test_song" / "test_song.mp3", demo / "demo_unanalyzed.mp3")
(demo / "meta.json").write_text(json.dumps({"slug": "demo_unanalyzed", "title": "未分析的示範歌曲", "duration": 55.4,
                                            "downloaded_at": "2026-01-01T00:00:00+08:00"}, ensure_ascii=False), encoding="utf-8")


def make_jpeg(p: Path, size, color):
    from PIL import Image

    Image.new("RGB", size, color).save(p, "JPEG")


# thumbnails: test_song has one (deliberately not 16:9: the box must not depend on the picture), demo_unanalyzed none;
# zz_youtube_old = an older YouTube download without thumb.jpg (the ♪ box fetches it; the test fakes that request)
make_jpeg(lib / "test_song" / "thumb.jpg", (300, 100), (40, 120, 200))
old_yt = lib / "zz_youtube_old"
old_yt.mkdir()
shutil.copy2(src / "test_song" / "test_song.mp3", old_yt / "zz_youtube_old.mp3")
(old_yt / "meta.json").write_text(json.dumps({"slug": "zz_youtube_old", "title": "舊的 YouTube 下載", "duration": 55.4,
                                              "url": "https://www.youtube.com/watch?v=zzzzzzzzzzz", "description": "說明",
                                              "downloaded_at": "2025-12-01T00:00:00+08:00"}, ensure_ascii=False), encoding="utf-8")
if args.real:
    rs, rd = args.real, lib / args.real
    rd.mkdir()
    for f in (f"{rs}.mp3", f"{rs}.timeline.json"):
        shutil.copy2(src / rs / f, rd / f)
    if (src / rs / f"{rs}_work").is_dir():
        shutil.copytree(src / rs / f"{rs}_work", rd / f"{rs}_work")
    m = json.loads((src / rs / "meta.json").read_text(encoding="utf-8"))
    m.pop("description", None)
    (rd / "meta.json").write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
assert (lib / "test_song" / "test_song.mp3").exists(), "LIBRARY_DIR needs test_song/test_song.mp3"
SONGS = sorted(p.name for p in lib.iterdir() if (p / f"{p.name}.mp3").exists())
TL = json.loads((lib / "test_song" / "test_song.timeline.json").read_text(encoding="utf-8"))
LYRICS = (lib / "test_song" / "test_song.lyrics.txt").read_text(encoding="utf-8")

if args.reference:
    REF = Path(args.reference).read_text(encoding="utf-8")
else:  # a plain chord chart of our own timeline, with a few bars changed so mismatches exist
    cells = []
    for i, b in enumerate(x for x in TL["bars"] if not x.get("pickup")):
        c = b.get("chord") or "N"
        cells.append("Em" if i % 5 == 2 else c)
    REF = "\n".join("| " + " | ".join(cells[i:i + 4]) + " |" for i in range(0, len(cells), 4))

BASE = f"http://127.0.0.1:{args.port}"
env = dict(os.environ, PYTHONIOENCODING="utf-8")
srv = subprocess.Popen([sys.executable, str(ROOT / "server.py"), "--port", str(args.port), "--quiet", "--library", str(lib)],
                       cwd=str(ROOT), env=env)
for _ in range(100):
    try:
        urllib.request.urlopen(BASE + "/api/library", timeout=1).read()
        break
    except OSError:
        time.sleep(0.1)

opt = webdriver.ChromeOptions()
opt.add_argument("--headless=new")
opt.add_argument("--window-size=1280,900")
opt.add_argument("--autoplay-policy=no-user-gesture-required")
opt.set_capability("goog:loggingPrefs", {"browser": "ALL"})
drv = webdriver.Chrome(options=opt)
fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)
    if not cond:
        fails.append(name)


def js(code, *a):
    return drv.execute_script(code, *a)


def wait(cond_js, timeout=10.0, *a):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if js("return !!(" + cond_js + ")", *a):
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


def shot(name, full=True):
    p = shots / f"home_{name}.png"
    if full:
        h = js("return Math.min(6000, document.documentElement.scrollHeight)")
        w = js("return window.innerWidth")
        drv.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {"width": w, "height": h, "deviceScaleFactor": 1, "mobile": w < 600})
        time.sleep(0.3)
    drv.save_screenshot(str(p))
    print("  shot", p)


def click(sel):
    js("document.querySelector(arguments[0]).click()", sel)


def step_class(n):
    return js("return document.querySelector('#s'+arguments[0]).className", n)


STRUM_LS = "autostrum.home.strum"


def strum_state():
    """[switch checked, analyze button text, localStorage value]"""
    return js("return [document.querySelector('#strumChk').checked, document.querySelector('#anBtn').textContent, "
              "localStorage.getItem(arguments[0])]", STRUM_LS)


def set_strum(on):
    js("const c = document.querySelector('#strumChk'); if(c.checked !== arguments[0]) c.click()", on)


def song_api(slug):
    return json.loads(urllib.request.urlopen(f"{BASE}/api/song/{slug}").read())


# /api/analyze answered here (400, so no job starts): window.__an collects the request bodies
FAKE_ANALYZE = """window.__an = []; const real = window.__realFetch = window.fetch;
    window.fetch = (u, o) => { if(String(u) === '/api/analyze'){ __an.push(JSON.parse(o.body));
      return Promise.resolve(new Response(JSON.stringify({error: 'test: not started'}), {status: 400, headers: {'Content-Type': 'application/json'}})); }
      return real(u, o); };"""
# the same, but the request goes through to the server
SPY_ANALYZE = """window.__an = []; const real = window.__realFetch = window.fetch;
    window.fetch = (u, o) => { if(String(u) === '/api/analyze') __an.push(JSON.parse(o.body)); return real(u, o); };"""
# boxes of the workspace and the library: the strum switch (last in the analyze button's row) must not move any of them
GEO = """return ['#ws','#s1','#s2','#s3','#s4','#s5','#anBtn','#anHint','#anErr','#library'].map(s => {
    const r = document.querySelector(s).getBoundingClientRect();
    return [s, r.left + window.scrollX, r.top + window.scrollY, r.width, r.height]; })"""  # page coordinates


def settled_geo(timeout=5.0, still=5):
    """GEO once window.scrollY has stopped changing (`still` equal samples in a row): opening a song smooth-scrolls
    to #ws, and #anHint / #anErr have no box (all-zero rect), so their page top is just scrollY. Measured mid-scroll,
    the two snapshots differed by 1-9 px."""
    t0, last, same = time.time(), None, 0
    while time.time() - t0 < timeout and same < still:
        y = js("return window.scrollY")
        same = same + 1 if y == last else 0
        last = y
        time.sleep(0.05)
    return js(GEO)


try:
    viewport(1280, 900)
    drv.get(BASE + "/")
    check("home loads at /", "KaraStrum" in drv.title and js("return !!document.querySelector('.hero')"))
    check("no server banner when served", js("return document.querySelector('#noServer').hidden"))
    check("library cards render", wait("document.querySelectorAll('#lib .card[data-slug]').length === arguments[0]", 10, len(SONGS)),
          str(js("return document.querySelectorAll('#lib .card[data-slug]').length")) + f" vs {len(SONGS)}")

    # ---- thumbnails on the library cards
    lib_json = json.loads(urllib.request.urlopen(BASE + "/api/library").read())
    th = {e["slug"]: e.get("thumb") for e in lib_json}
    check("/api/library thumb: test_song has one, the others null", th.get("test_song") == "/library/test_song/thumb.jpg"
          and th.get("demo_unanalyzed") is None and th.get("zz_youtube_old") is None, str(th))
    TH = "#lib .card[data-slug='{}'] .thumb"
    check("card with thumb.jpg: picture shown (same origin)",
          wait("(i => i && i.complete && i.naturalWidth > 0)(document.querySelector(arguments[0]))", 10, TH.format("test_song") + " img")
          and js("return new URL(document.querySelector(arguments[0]).src).pathname", TH.format("test_song") + " img") == "/library/test_song/thumb.jpg")
    ph = js("const t = document.querySelector(arguments[0]); return [!!t.querySelector('img'), t.textContent, getComputedStyle(t, '::before').content]",
            TH.format("demo_unanalyzed"))
    check("card without thumb.jpg: neutral placeholder (no picture, no text, CSS ♪)", ph == [False, "", '"♪"'], str(ph))
    geo = js("""return [...document.querySelectorAll('#lib .card[data-slug]')].map(c => {
        const t = c.querySelector('.thumb').getBoundingClientRect(), r = c.getBoundingClientRect(), ct = c.querySelector('.ct').getBoundingClientRect(),
              i = c.querySelector('.thumb img'), ir = i && i.getBoundingClientRect();
        return {slug: c.dataset.slug, w: t.width, h: t.height, dx: Math.round(t.left - r.left), tx: Math.round(ct.left - r.left),
                fill: !i || (Math.abs(ir.width - t.width) < 1 && Math.abs(ir.height - t.height) < 1 && getComputedStyle(i).objectFit === 'cover')}; })""")
    check("thumb box: same 96x54 (16:9) on every card, picture or not; picture fills it (object-fit: cover)",
          all(g["w"] == 96 and g["h"] == 54 and g["fill"] for g in geo), str(geo))
    check("thumb on the left, title right of it at the same x on every card",
          len({(g["dx"], g["tx"]) for g in geo}) == 1 and geo[0]["tx"] >= geo[0]["dx"] + 96, str([(g["dx"], g["tx"]) for g in geo]))
    jump = js("""const c = document.querySelector("#lib .card[data-slug='test_song']"), box = c.querySelector('.thumb');
        const m = () => { const a = c.getBoundingClientRect(), t = c.querySelector('.ct').getBoundingClientRect(), b = c.querySelector('.badges').getBoundingClientRect();
                          return [a.height, t.left, t.top, b.top]; };
        setThumb(box, ''); const before = m();
        setThumb(box, '/library/test_song/thumb.jpg'); return [before, box.querySelector('img') ? 1 : 0];""")
    check("picture loads without moving anything", wait("(i => i && i.complete && i.naturalWidth > 0)(document.querySelector(arguments[0]))", 10,
                                                        TH.format("test_song") + " img")
          and js("""const c = document.querySelector("#lib .card[data-slug='test_song']"), a = c.getBoundingClientRect(),
                     t = c.querySelector('.ct').getBoundingClientRect(), b = c.querySelector('.badges').getBoundingClientRect();
                     return [a.height, t.left, t.top, b.top]""") == jump[0], str(jump))
    js("const b = document.querySelector(arguments[0]); setThumb(b, '/library/test_song/thumb.jpg?broken')", TH.format("demo_unanalyzed"))
    check("only library/<slug>/thumb.jpg is ever used as a picture (anything else -> placeholder)",
          not js("return !!document.querySelector(arguments[0])", TH.format("demo_unanalyzed") + " img"))
    check("tutorial collapsed by default", not js("return document.querySelector('#tut').open"))
    click("#openTutBtn")
    check("tutorial expands", js("return document.querySelector('#tut').open"))
    js("document.querySelector('#t-show').open = true")
    check("tutorial covers shortcuts", "PageDown" in js("return document.querySelector('#t-show').innerText"))
    tut = js("return document.querySelector('#tut').textContent")
    for kw in ("start.bat", "YouTube", "整理歌詞", "4.5 GB", "35 秒", "2.5 分鐘", "觀眾視窗", "library/", "yt-dlp", "匯出",
               "🎸 吉他刷法分析", "補上刷法分析"):
        check(f"tutorial mentions {kw}", kw in tut)
    check("desktop: no horizontal overflow", no_overflow())
    shot("desktop_tutorial")
    viewport(1280, 900)
    js("document.querySelector('#tut').open = false; document.querySelector('#t-show').open = false")

    card = "#lib .card[data-slug='test_song']"
    check("test_song card badges", all(b in js(f"return document.querySelector(\"{card}\").innerText") for b in ("已下載", "有歌詞", "已分析")))
    check("test_song card player link", "player.html?audio=" in js(f"return document.querySelector(\"{card} [data-act=player]\").href"))
    check("test_song card show link", "show.html?audio=" in js(f"return document.querySelector(\"{card} [data-act=show]\").href"))
    other = [s for s in SONGS if s != "test_song" and not (lib / s / f"{s}.timeline.json").exists()]
    if other:
        oc = f"#lib .card[data-slug='{other[0]}']"
        check("unanalyzed card: player disabled", "off" in js(f"return document.querySelector(\"{oc} [data-act=player]\").className"))
        check("unanalyzed card badge 未分析", "未分析" in js(f"return document.querySelector(\"{oc}\").innerText"))

        # ---- workspace for an unanalyzed song
        js(f"document.querySelector(\"{oc} [data-act=ws]\").click()")
        check("workspace opens", wait("!document.querySelector('#ws').hidden && document.querySelector('#s1').classList.contains('done')"))
        check("hash route set", drv.current_url.endswith("#song=" + other[0]))
        check("workspace head: placeholder box for a song without thumbnail (no URL: not clickable)",
              js("const t = document.querySelector('#wsThumb'); return !t.hidden && !t.querySelector('img') && !t.classList.contains('fetch') && !t.title"))
        check("unanalyzed: step 2 current", "cur" in step_class(2), step_class(2))
        check("unanalyzed: analyze disabled without lyrics", js("return document.querySelector('#anBtn').disabled"))
        h = js("const b = document.querySelector('#anBtn').getBoundingClientRect(), e = document.querySelector('#anHint'), r = e.getBoundingClientRect(),"
               " l = document.querySelector('#strumLab').getBoundingClientRect(); return [e.hidden, e.textContent, r.left - b.right, l.left - r.right]")
        check("no lyrics: the hint right of the button (where it was), the strum switch after it",
              h[:2] == [False, "請先在步驟 2 填好歌詞"] and abs(h[2] - 8) < 0.5 and abs(h[3] - 8) < 0.5, str(h))
        check("unanalyzed: step 4 locked", "locked" in step_class(4))
        check("unanalyzed: step 5 locked + link off", "locked" in step_class(5) and "off" in js("return document.querySelector('#goPlayer').className"))
        js("const t=document.querySelector('#lyrics'); t.value='第一句\\n第二句'; t.dispatchEvent(new Event('input'))")
        check("typing lyrics enables analyze + prepare", not js("return document.querySelector('#anBtn').disabled || document.querySelector('#prepBtn').disabled"))
        check("line counter", "2 行歌詞" in js("return document.querySelector('#lyrCount').textContent"))

        # ---- step 3: the strum switch (the one new control), off by default, remembered
        ctl = js("return [...document.querySelectorAll('#s3 fieldset button, #s3 fieldset input, #s3 fieldset select, "
                 "#s3 fieldset textarea, #s3 fieldset a')].map(e => e.id)")
        check("step 3: one control besides the analyze button: the strum switch", ctl == ["anBtn", "strumChk"], str(ctl))
        sw = js("""const c = document.querySelector('#strumChk'), l = c.closest('label');
                   return [c.type, l.id, l.textContent.trim(), l.title, l.parentElement === document.querySelector('#anBtn').parentElement,
                           l === l.parentElement.lastElementChild]""")
        check("switch: a checkbox labelled 🎸 吉他刷法分析, last in the analyze button's row, tooltip explains the cost",
              sw[0] == "checkbox" and sw[1] == "strumLab" and sw[2] == "🎸 吉他刷法分析（較慢，和弦也更準）"
              and sw[3].startswith("多跑一次吉他分軌：偵測每段刷法，和弦改讀分軌。4 分鐘的歌約多") and sw[4] and sw[5], str(sw))
        b = js("const b = document.querySelector('#anBtn').getBoundingClientRect(), l = document.querySelector('#strumLab').getBoundingClientRect();"
               "return [b.top, b.bottom, (l.top + l.bottom) / 2, l.left - b.right]")
        check("desktop: switch on the analyze button's row, 8 px right of it (the empty hint takes no room)",
              b[0] < b[2] < b[1] and abs(b[3] - 8) < 0.5, str(b))
        check("switch off by default (nothing remembered yet), button 「▶ 分析」", strum_state() == [False, "▶ 分析", None], str(strum_state()))
        set_strum(True)
        check("switch on: remembered, an unanalyzed song still shows 「▶ 分析」", strum_state() == [True, "▶ 分析", "1"], str(strum_state()))
        js(FAKE_ANALYZE)
        click("#anBtn")
        wait("window.__an.length === 1 && document.querySelector('#anErr').textContent", 5)
        set_strum(False)
        click("#anBtn")
        wait("window.__an.length === 2", 5)
        an = js("return window.__an")
        check("/api/analyze body carries the switch as a boolean strum (on, then off)",
              len(an) == 2 and an[0].get("strum") is True and an[1].get("strum") is False
              and all(a.get("slug") == other[0] and a.get("lyrics") == "第一句\n第二句" for a in an), str(an))
        js("window.fetch = window.__realFetch; document.querySelector('#anErr').textContent = ''")
        set_strum(True)
        drv.refresh()
        check("reload: switch comes back on (localStorage)", wait("document.querySelector('#s1').classList.contains('done')", 10)
              and wait("document.querySelector('#strumChk').checked", 5) and strum_state()[2] == "1", str(strum_state()))
        set_strum(False)
        drv.refresh()
        check("reload: switch comes back off", wait("document.querySelector('#s1').classList.contains('done')", 10)
              and strum_state()[:1] == [False] and strum_state()[2] == "0", str(strum_state()))
        js("const t=document.querySelector('#lyrics'); t.value='第一句\\n第二句'; t.dispatchEvent(new Event('input'))")
        shot("desktop_ws_unanalyzed")
        viewport(1280, 900)

    # ---- new-song mode
    click("#newSongBtn")
    check("new song: only step 1 active", wait("document.querySelector('#s1').classList.contains('cur')")
          and all("locked" in step_class(n) for n in (2, 3, 4, 5)))
    check("new song: url box visible", js("return !document.querySelector('#s1new').hidden"))
    check("new song: no thumbnail box", js("return document.querySelector('#wsThumb').hidden"))
    js("document.querySelector('#url').value='https://example.com/x'")
    click("#dlBtn")
    check("bad url rejected", wait("document.querySelector('#urlErr').textContent.includes('youtube')", 5),
          js("return document.querySelector('#urlErr').textContent"))

    # ---- an older YouTube download without thumb.jpg: the ♪ box fetches it (?fetch=1, answered here: no network)
    drv.get(BASE + "/#song=zz_youtube_old")
    check("old YouTube song: ♪ box clickable (button, tooltip), no picture",
          wait("document.querySelector('#wsThumb').classList.contains('fetch')", 10)
          and js("const t = document.querySelector('#wsThumb'); return [t.getAttribute('role'), t.tabIndex, t.title.includes('補抓縮圖'), !!t.querySelector('img')]")
          == ["button", 0, True, False])
    make_jpeg(old_yt / "thumb.jpg", (480, 270), (200, 60, 40))  # what ?fetch=1 saves on the server
    js("""window.__fetched = []; const real = window.__realFetch = window.fetch;
          window.fetch = (u, o) => { if(String(u).includes('?fetch=1')){ __fetched.push(String(u));
            return Promise.resolve(new Response(JSON.stringify({slug: 'zz_youtube_old', thumb: '/library/zz_youtube_old/thumb.jpg'}),
                                                {status: 200, headers: {'Content-Type': 'application/json'}})); }
            return real(u, o); };""")
    click("#wsThumb")
    ok = wait("(i => i && i.complete && i.naturalWidth > 0)(document.querySelector('#wsThumb img'))"
              " && (i => i && i.complete && i.naturalWidth > 0)(document.querySelector(\"#lib .card[data-slug='zz_youtube_old'] .thumb img\"))", 10)
    check("click ♪ -> one ?fetch=1 -> picture in the workspace head and on the card, box no longer clickable",
          ok and js("return __fetched") == ["/api/song/zz_youtube_old?fetch=1"]
          and js("const t = document.querySelector('#wsThumb'); return !t.classList.contains('fetch') && !t.getAttribute('role') && !t.title"),
          str(js("return __fetched")))
    js("window.fetch = window.__realFetch")

    # ---- test_song workspace
    drv.get(BASE + "/#song=test_song")
    check("hash opens workspace", wait("document.querySelector('#wsTitle').textContent.includes('test_song')"))
    check("workspace head: thumbnail of the song",
          wait("(i => i && i.complete && i.naturalWidth > 0)(document.querySelector('#wsThumb img'))", 10)
          and js("return new URL(document.querySelector('#wsThumb img').src).pathname") == "/library/test_song/thumb.jpg"
          and js("const r = document.querySelector('#wsThumb').getBoundingClientRect(); return [r.width, r.height]") == [112, 63])
    check("analyzed: steps 1-3 done", wait("['#s1','#s2','#s3'].every(s => document.querySelector(s).classList.contains('done'))"))
    check("analyzed: step 4 open, 5 current", "locked" not in step_class(4) and "cur" in step_class(5))
    check("lyrics loaded into textarea", js("return document.querySelector('#lyrics').value").strip() == LYRICS.strip())
    check("step 5 player link", "player.html?audio=%2Flibrary%2Ftest_song" in js("return document.querySelector('#goPlayer').href"))
    check("step 5 show link", "show.html?audio=" in js("return document.querySelector('#goShow').href"))

    # ---- strum switch on a song analyzed without strum (an old timeline: has_strum false), last choice off
    check("/api/song: test_song's timeline has no strum (has_strum false)", song_api("test_song").get("has_strum") is False)
    check("analyzed without strum: switch off, 「↻ 重新分析」 (as before)", strum_state()[:2] == [False, "↻ 重新分析"], str(strum_state()))
    with_sw = settled_geo()
    js("document.querySelector('#strumLab').style.display = 'none'")
    without_sw = settled_geo()
    js("document.querySelector('#strumLab').style.display = ''")
    check("desktop: the switch moves nothing (workspace, steps, library at the same place as without it)",
          with_sw == without_sw, str([(a, b) for a, b in zip(with_sw, without_sw) if a != b][:3]))
    check("no strum wording anywhere outside step 3 and the tutorial (no new badge on the cards)",
          "刷法" not in js("return document.querySelector('#library').innerText + document.querySelector('#s1').innerText"
                         " + document.querySelector('#s2').innerText + document.querySelector('#s4').innerText + document.querySelector('#s5').innerText"))
    set_strum(True)
    check("switch on, the song has no strum: button 「▶ 補上刷法分析」", strum_state()[:2] == [True, "▶ 補上刷法分析"], str(strum_state()))
    set_strum(False)
    check("switch off again: 「↻ 重新分析」", strum_state()[:2] == [False, "↻ 重新分析"], str(strum_state()))

    click("#descBtn")
    check("description: no-URL song shows error", wait("document.querySelector('#lyrErr').textContent.length > 0", 15),
          js("return document.querySelector('#lyrErr').textContent"))

    if not args.skip_prepare:
        raw = "Lyrics / 가사\nSome English intro line\n" + LYRICS + "\n한국어 가사 한 줄\n"
        js("const t=document.querySelector('#lyrics'); t.value=arguments[0]; t.dispatchEvent(new Event('input'))", raw)
        click("#prepBtn")
        check("prepare job shows progress", wait("!document.querySelector('#prepJob').hidden", 5))
        ok = wait("document.querySelector('#prepJob .jobst').textContent === '完成' || document.querySelector('#lyrErr').textContent", 900)
        check("prepare job finishes", ok and not js("return document.querySelector('#lyrErr').textContent"),
              js("return document.querySelector('#lyrErr').textContent"))
        got = js("return document.querySelector('#lyrics').value")
        check("prepared lyrics replace textarea", got != raw and "한국어" not in got, got[:80])
        check("undo button shown", not js("return document.querySelector('#undoBtn').hidden"))
        print("  prepared lyrics:\n" + "\n".join("    " + ln for ln in got.splitlines()[:40]))
        click("#undoBtn")
        check("undo restores raw text", js("return document.querySelector('#lyrics').value") == raw)
        check("prepared lyrics not saved to disk",
              (lib / "test_song" / "test_song.lyrics.txt").read_text(encoding="utf-8") == LYRICS)
        js("const t=document.querySelector('#lyrics'); t.value=arguments[0]; t.dispatchEvent(new Event('input'))", LYRICS)

    tl_path = lib / "test_song" / "test_song.timeline.json"
    if not args.skip_analyze:
        tl_mtime = tl_path.stat().st_mtime
        set_strum(True)  # 「▶ 補上刷法分析」: the real analysis runs with strum on
        js(SPY_ANALYZE)
        click("#anBtn")
        check("analyze job starts", wait("!document.querySelector('#anJob').hidden", 5))
        check("analyze button + strum switch disabled while running",
              js("return document.querySelector('#anBtn').disabled && document.querySelector('#strumChk').disabled"))
        ok = wait("document.querySelector('#anJob .jobst').textContent === '完成' || document.querySelector('#anErr').textContent", 900)
        check("analyze finishes", ok and not js("return document.querySelector('#anErr').textContent"),
              js("return document.querySelector('#anErr').textContent"))
        check("analyze request: strum true", [a.get("strum") for a in js("return window.__an")] == [True], str(js("return window.__an")))
        js("window.fetch = window.__realFetch")
        check("timeline rewritten", tl_path.stat().st_mtime > tl_mtime)
        log = js("return document.querySelector('#anJob .log').textContent")
        check("analyze log shown, with the strum step [A5]", "analyze.py" in log and "[A5]" in log)
        check("steps done after analyze", wait("document.querySelector('#s3').classList.contains('done') && !document.querySelector('#anBtn').disabled", 10))
        check("after the strum analysis: has_strum, switch still on, 「↻ 重新分析」",
              wait("W.song && W.song.has_strum === true", 10) and strum_state()[:2] == [True, "↻ 重新分析"]
              and "strum_analysis" in json.loads(tl_path.read_text(encoding="utf-8")), str(strum_state()))
    else:  # what a strum analysis leaves in the timeline (docs/strum.md; no guitar found still counts)
        t = json.loads(tl_path.read_text(encoding="utf-8"))
        t["strum_analysis"] = {"version": 1, "source": "none", "reason": "no_guitar"}
        tl_path.write_text(json.dumps(t, ensure_ascii=False), encoding="utf-8")

    # ---- a song analyzed with strum (has_strum): the switch opens on, whatever the last choice was
    js("localStorage.setItem(arguments[0], '0')", STRUM_LS)
    drv.refresh()
    check("/api/song: has_strum true", song_api("test_song").get("has_strum") is True)
    check("analyzed with strum, last choice off: switch on, 「↻ 重新分析」",
          wait("document.querySelector('#s3').classList.contains('done') && document.querySelector('#strumChk').checked", 15)
          and strum_state() == [True, "↻ 重新分析", "0"], str(strum_state()))
    set_strum(False)
    check("switch off on a song with strum: still 「↻ 重新分析」 (no new button)", strum_state() == [False, "↻ 重新分析", "0"], str(strum_state()))

    # ---- reference + compare
    js("document.querySelector('#refRaw').value = arguments[0]", REF)
    click("#refBtn")
    check("reference summary renders", wait("!document.querySelector('#refSum').hidden && document.querySelector('#refSum pre.chart').textContent.includes('|')", 30),
          js("return document.querySelector('#refErr').textContent"))
    check("reference saved", (lib / "test_song" / "test_song.reference.json").exists())
    check("compare report renders", wait("!document.querySelector('#report').hidden && document.querySelectorAll('#report table.cmp tbody tr').length > 0", 60),
          js("return document.querySelector('#refErr').textContent"))
    n_rows = js("return document.querySelectorAll('#report table.cmp tbody tr').length")
    n_bad = js("return document.querySelectorAll('#report table.cmp tbody tr:not(.ok)').length")
    n_red = js("return document.querySelectorAll('#report table.cmp tbody tr.bad').length")
    rep = json.loads((lib / "test_song" / "test_song.compare.json").read_text(encoding="utf-8"))
    check("compare cached + rows match", n_rows == len(rep["rows"]) and n_bad == sum(1 for r in rep["rows"] if not r["match"])
          and n_red == sum(1 for r in rep["rows"] if not r["match"] and not r.get("majmin_match")),
          f"{n_rows} rows, {n_bad} differ, {n_red} wrong")
    main_pct = js("return document.querySelector('#report .stat.main .v').textContent")
    check("headline = majmin %", main_pct == f"{round(100 * rep['beat_accuracy']['majmin'])}%", main_pct)
    js("const c=document.querySelector('#onlyBad'); c.checked=true; c.dispatchEvent(new Event('change'))")
    vis = js("return [...document.querySelectorAll('#report table.cmp tbody tr')].filter(r => !r.hidden).length")
    check("only-mismatch filter", vis == n_bad, f"{vis} visible")
    js("const c=document.querySelector('#onlyBad'); c.checked=false; c.dispatchEvent(new Event('change'))")
    check("step 4 done + accuracy", "done" in step_class(4) and "準確率" in js("return document.querySelector('#s4 .st').textContent"))
    check("library card accuracy badge", wait(f"document.querySelector(\"{card}\").innerText.includes('準確率')", 5)
          and "有解答" in js(f"return document.querySelector(\"{card}\").innerText"))
    lib_json = json.loads(urllib.request.urlopen(BASE + "/api/library").read())
    e = next(x for x in lib_json if x["slug"] == "test_song")
    check("/api/library accuracy + has_reference", e["has_reference"] and abs((e["accuracy"] or -1) - rep["beat_accuracy"]["majmin"]) < 1e-9
          and abs((e["accuracy_exact"] or -1) - rep["beat_accuracy"]["exact"]) < 1e-9)
    check("desktop workspace: no horizontal overflow", no_overflow())
    js("document.querySelector('#ws').scrollIntoView()")
    shot("desktop_ws_report")

    # reload: reference + report come back without re-pasting
    viewport(1280, 900)
    drv.get(BASE + "/#song=test_song")
    check("reload restores reference + report", wait("!document.querySelector('#report').hidden && !document.querySelector('#refSum').hidden", 15))
    shot("desktop_home")

    # ---- real song: description via yt-dlp, prepare lyrics, Chordify reference
    if args.real:
        rs = args.real
        viewport(1280, 900)
        drv.get(BASE + "/#song=" + rs)
        check("real: workspace opens", wait("document.querySelector('#s1').classList.contains('done')", 15))
        check("real: lyrics empty (no lyrics.txt)", js("return document.querySelector('#lyrics').value") == "")
        click("#descBtn")
        ok = wait("document.querySelector('#lyrics').value.length > 50 || document.querySelector('#lyrErr').textContent", 120)
        check("real: description fetched into textarea", ok and not js("return document.querySelector('#lyrErr').textContent"),
              js("return document.querySelector('#lyrErr').textContent"))
        meta = json.loads((lib / rs / "meta.json").read_text(encoding="utf-8"))
        check("real: description stored in meta.json", len(meta.get("description") or "") > 50
              and meta["description"].strip() == js("return document.querySelector('#lyrics').value").strip())
        raw = js("return document.querySelector('#lyrics').value")
        t0 = time.time()
        click("#prepBtn")
        ok = wait("document.querySelector('#prepJob .jobst').textContent === '完成' || document.querySelector('#lyrErr').textContent", 900)
        log = js("return document.querySelector('#prepJob .log').textContent")
        check("real: prepare finishes", ok and not js("return document.querySelector('#lyrErr').textContent"),
              f"{time.time() - t0:.1f}s " + js("return document.querySelector('#lyrErr').textContent"))
        print("  prepare log:\n" + "\n".join("    " + ln for ln in log.splitlines()[-12:]))
        order = next((ln.split("sung order:", 1)[1].strip() for ln in log.splitlines() if "sung order:" in ln), "")
        if args.expect_order:
            check("real: sung order", order == args.expect_order.strip(), order)
        got = js("return document.querySelector('#lyrics').value")
        check("real: prepared lyrics in textarea, raw text replaced", got.strip() and got != raw and "[" in got)
        check("real: prepared lyrics not written to disk", not (lib / rs / f"{rs}.lyrics.txt").exists())
        check("real: temp files cleaned", not list((lib / rs / f"{rs}_work").glob("_prep_*")))
        print("  prepared lyrics (head):\n" + "\n".join("    " + ln for ln in got.splitlines()[:12]))
        if args.real_reference:
            js("document.querySelector('#refRaw').value = arguments[0]", Path(args.real_reference).read_text(encoding="utf-8"))
            click("#refBtn")
            ok = wait("!document.querySelector('#report').hidden && document.querySelectorAll('#report table.cmp tbody tr').length > 0", 60)
            check("real: Chordify reference → report", ok, js("return document.querySelector('#refErr').textContent"))
            rrep = json.loads((lib / rs / f"{rs}.compare.json").read_text(encoding="utf-8"))
            kinds = js("return ['ok','near','bad'].map(k => document.querySelectorAll('#report table.cmp tbody tr.' + k).length)")
            check("real: row colours match report", kinds == [sum(1 for r in rrep["rows"] if r["match"]),
                                                             sum(1 for r in rrep["rows"] if not r["match"] and r["majmin_match"]),
                                                             sum(1 for r in rrep["rows"] if not r["majmin_match"])], kinds)
            print(f"  real accuracy: majmin {rrep['beat_accuracy']['majmin']:.3f}, exact {rrep['beat_accuracy']['exact']:.3f}, "
                  f"root {rrep['beat_accuracy']['root']:.3f}, bars {rrep['bar_accuracy']:.3f}, mode {rrep.get('mode')}")
            print("  ref summary: " + js("return document.querySelector('#refSum .kv').innerText"))
            check("real: no horizontal overflow", no_overflow())
            js("document.querySelector('#s4').scrollIntoView()")
            shot("desktop_real_report")
            viewport(390, 844)
            drv.get(BASE + "/#song=" + rs)
            wait("!document.querySelector('#report').hidden", 15)
            check("real mobile: no horizontal overflow", no_overflow())
            js("document.querySelector('#s4').scrollIntoView()")
            drv.save_screenshot(str(shots / "home_mobile_real_report.png"))

    # ---- mobile
    viewport(390, 844)
    drv.get(BASE + "/")
    wait("document.querySelectorAll('#lib .card[data-slug]').length > 0")
    check("mobile home: no horizontal overflow", no_overflow(), js("return document.documentElement.scrollWidth"))
    wait("(i => i && i.complete && i.naturalWidth > 0)(document.querySelector(\"#lib .card[data-slug='test_song'] .thumb img\"))", 10)
    mob = js("""return [...document.querySelectorAll('#lib .card[data-slug]')].map(c => {
        const r = c.getBoundingClientRect(), t = c.querySelector('.thumb').getBoundingClientRect(), i = c.querySelector('.cinfo').getBoundingClientRect();
        return [c.dataset.slug, c.scrollWidth <= c.clientWidth, t.left >= r.left && i.right <= r.right + 0.5, t.width, t.height, Math.round(i.width)]; })""")
    check("mobile 390 px: cards do not overflow, thumb 96x54 + text inside the card",
          all(m[1] and m[2] and m[3] == 96 and m[4] == 54 and m[5] > 120 for m in mob), str(mob))
    hdr = js("const h=document.querySelector('header').getBoundingClientRect(); return h.height")
    check("mobile header compact", hdr < 110, hdr)
    js("document.querySelector('#tut').open = true; document.querySelector('#t-show').open = true")
    check("mobile tutorial: no horizontal overflow", no_overflow())
    shot("mobile_home")
    viewport(390, 844)
    drv.get(BASE + "/#song=test_song")
    wait("!document.querySelector('#report').hidden", 15)
    check("mobile workspace: no horizontal overflow", no_overflow(), js("return document.documentElement.scrollWidth"))
    check("mobile workspace head: smaller thumbnail 80x45",
          js("const r = document.querySelector('#wsThumb').getBoundingClientRect(); return [r.width, r.height]") == [80, 45])
    lay = js("const b = document.querySelector('#anBtn').getBoundingClientRect(), l = document.querySelector('#strumLab').getBoundingClientRect(),"
             " f = document.querySelector('#s3 fieldset').getBoundingClientRect(); return [b.bottom, l.top, l.left, l.right, f.left, f.right]")
    check("mobile 390 px: the strum switch wraps under the analyze button, inside the step", lay[1] >= lay[0] and lay[2] >= lay[4] and lay[3] <= lay[5], str(lay))
    js("document.querySelector('#ws').scrollIntoView()")
    shot("mobile_ws")
    viewport(390, 844)
    drv.get(BASE + "/#new")
    wait("!document.querySelector('#ws').hidden")
    check("mobile new-song: no horizontal overflow", no_overflow())
    drv.save_screenshot(str(shots / "home_mobile_new.png"))

    # ---- file:// fallback
    viewport(1280, 900)
    drv.get((ROOT / "index.html").as_uri())
    check("file:// shows 請用 start.bat 啟動", wait("!document.querySelector('#noServer').hidden")
          and "start.bat" in js("return document.querySelector('#noServer').innerText"))
    drv.save_screenshot(str(shots / "home_file_url.png"))

    # ---- download.html (the old one-page version): analyzes without strum, its log points to the home page
    # (/api/analyze and the job answered here: nothing runs)
    drv.get(BASE + "/download.html")
    wait("document.querySelectorAll(\"#lib .item[data-slug='demo_unanalyzed'] .pick\").length === 1", 10)
    click("#lib .item[data-slug='demo_unanalyzed'] .pick")
    wait("document.querySelector('#song').style.display === 'block'", 5)
    js("document.querySelector('#lyrics').value = '第一句'")
    js("""window.__an = []; const real = window.fetch;
          const J = x => Promise.resolve(new Response(JSON.stringify(x), {status: 200, headers: {'Content-Type': 'application/json'}}));
          window.fetch = (u, o) => { const s = String(u);
            if(s === '/api/analyze'){ __an.push(JSON.parse(o.body)); return J({job: 'fakejob'}); }
            if(s === '/api/jobs/fakejob') return J({id: 'fakejob', kind: 'analyze', status: 'error', progress: 0.05, log: ['執行 analyze.py …'], error: 'test'});
            return real(u, o); };""")
    click("#anBtn")
    ok = wait("document.querySelector('#anJob .log').textContent.includes('執行 analyze.py')", 5)
    dlog = js("return document.querySelector('#anJob .log').textContent")
    check("download.html: /api/analyze with strum false; the log's first line sends strum analysis to the home page",
          ok and js("return __an") == [{"slug": "demo_unanalyzed", "lyrics": "第一句", "strum": False}]
          and dlog.split("\n")[0] == "（這一頁不做吉他刷法分析；刷法分析請到首頁工作區）", f"{js('return __an')} {dlog!r}")

    # ---- nav links on the other pages
    for page in ("player.html", "show.html", "download.html"):
        drv.get(BASE + "/" + page)
        check(f"{page} links to 首頁", js("return [...document.querySelectorAll('header a')].some(a => a.getAttribute('href') === 'index.html' && a.textContent.includes('首頁'))"))

    errs = [m for m in drv.get_log("browser") if m["level"] == "SEVERE" and "favicon" not in m["message"]
            and "404" not in m["message"] and "400" not in m["message"]]
    check("no JS errors", not errs, "; ".join(m["message"][:160] for m in errs[:3]))
finally:
    drv.quit()
    srv.terminate()
    try:
        srv.wait(5)
    except subprocess.TimeoutExpired:
        srv.kill()
    shutil.rmtree(tmp, ignore_errors=True)

print(f"\n{'ALL PASS' if not fails else str(len(fails)) + ' FAIL'}")
sys.exit(1 if fails else 0)
