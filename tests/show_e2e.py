"""Headless-Chrome end-to-end test of show.html (pip install selenium).

    python tests/show_e2e.py tests/data/test_song.wav tests/out/test_song.timeline.json [shot_dir] [prefix]

Checks: loading (files, ?timeline=&audio= query, /api/library picker), lead-sheet text and
chord placement against the Python build_mst, transpose/capo labels, chords/columns toggles,
click-to-seek, projection AUTO sync + karaoke, manual keys (→ ← PageUp/PageDown Home End
1-9 B), slide fitting at 1920x1080, operator→audience window sync; saves screenshots.
"""
from __future__ import annotations

import base64
import json
import shutil
import sys
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from selenium import webdriver
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from autostrum.export import build_mst, chord_events  # noqa: E402

audio, tl_path = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
shots = Path(sys.argv[3]) if len(sys.argv) > 3 else ROOT / "tests" / "out"
prefix = sys.argv[4] if len(sys.argv) > 4 else "show"
shots.mkdir(parents=True, exist_ok=True)
TL = json.loads(tl_path.read_text(encoding="utf-8"))
LINES = [l for l in TL["lyrics"] if l["words"]]

opt = webdriver.ChromeOptions()
opt.add_argument("--headless=new")
opt.add_argument("--autoplay-policy=no-user-gesture-required")
opt.add_argument("--window-size=1280,900")
opt.add_argument("--allow-file-access-from-files")
opt.add_argument("--disable-popup-blocking")
opt.set_capability("goog:loggingPrefs", {"browser": "ALL"})
drv = webdriver.Chrome(options=opt)
fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail else ""))
    if not cond:
        fails.append(name)


def js(code, *a):
    return drv.execute_script(code, *a)


def frames(n=2):
    drv.execute_async_script(
        "const cb=arguments[arguments.length-1]; let n=arguments[0]; (function f(){ if(n--<=0) cb(); else requestAnimationFrame(f); })();", n)


def at(t):
    js("audio.pause(); audio.currentTime = arguments[0];", t)
    frames(3)


def key(k, n=1):
    for _ in range(n):
        ActionChains(drv).send_keys(k).perform()
    frames(2)


def viewport(w, h):
    drv.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {"width": w, "height": h, "deviceScaleFactor": 1, "mobile": w < 600})
    time.sleep(0.3)


def shot(name, w, h):
    viewport(w, h)
    frames(3)
    p = shots / f"{prefix}_{name}.png"
    drv.save_screenshot(str(p))
    vp = js("return [innerWidth, innerHeight]")
    print(f"  screenshot {p}  viewport={vp}")
    return vp


WALK = """
function walk(row){ if(row.classList.contains('chordrow')) return [...row.querySelectorAll('.cl')].map(e=>'['+e.dataset.c+']').join(' '); let s=''; const rec=n=>{ for(const ch of n.childNodes){
  if(ch.nodeType===3) s+=ch.nodeValue;
  else if(ch.classList.contains('tail')) s+=' '+[...ch.querySelectorAll('.cl')].map(e=>'['+e.dataset.c+']').join('');
  else if(ch.classList.contains('cl')) s+='['+ch.dataset.c+']';
  else rec(ch); } }; rec(row); return s; }
"""


OVERLAPS = """return [...document.querySelectorAll(arguments[0])].flatMap(line=>{
  const r=[...line.querySelectorAll('.cls')].map(e=>e.getBoundingClientRect()); const bad=[];
  for(let i=1;i<r.length;i++) if(Math.abs(r[i].top-r[i-1].top)<2 && r[i].left < r[i-1].right) bad.push(line.textContent);
  return bad;})"""


def pslide_lines():
    return js("return [...document.querySelectorAll('#pSlide .pl')].map(e=>{const c=e.cloneNode(true);"
              "c.querySelectorAll('.cls').forEach(x=>x.remove()); return c.textContent;})")


def pslide_ok():
    return js("const b=document.querySelector('#pStage'), e=document.querySelector('#pSlide');"
              "return [e.scrollWidth<=b.clientWidth+1 && e.offsetHeight<=b.clientHeight+1, parseFloat(e.style.fontSize), b.clientWidth, b.clientHeight]")


try:
    drv.get((ROOT / "show.html").as_uri())
    check("library picker hidden on file://", js("return document.querySelector('#lib').hidden") is True)
    js("document.querySelectorAll('input[type=file]').forEach(e=>e.hidden=false)")
    drv.find_element(By.ID, "fileJson").send_keys(str(tl_path))
    drv.find_element(By.ID, "fileAudio").send_keys(str(audio))
    for _ in range(60):
        if js("return !!TL && audio.readyState >= 1"):
            break
        time.sleep(0.1)
    js("document.querySelectorAll('input[type=file]').forEach(e=>e.hidden=true)")
    check("loads timeline + audio", js("return document.querySelector('#welcome').style.display") == "none"
          and js("return haveAudio && !!SHEET"))
    check("header shows title/key/tempo", TL.get("title", "") in js("return document.querySelector('#sTitle').textContent")
          and f"調 {TL['key']}" in js("return document.querySelector('#sMeta').textContent"))

    # ---- lead sheet text = lyric lines exactly
    got = js("return [...document.querySelectorAll('#sheet .lyl')].map(e=>{const c=e.cloneNode(true);"
             "c.querySelectorAll('.cls').forEach(x=>x.remove()); return c.textContent;})")
    check("lead-sheet lyric text == lyric lines", got == [l["line"] for l in LINES],
          "" if got == [l["line"] for l in LINES] else str(got))

    # ---- chord placement == Python build_mst (built from the rendered DOM)
    groups = js(WALK + """return [...document.querySelectorAll('#sheet .grp')].map(g=>({kind:g.dataset.kind, name:g.dataset.name,
        header:g.dataset.header==='1', rows:[...g.querySelectorAll('.row')].map(walk)}));""")
    body = []
    for g in groups:
        if g["kind"] == "inst":
            body += (["", "[Outro]"] if g["name"] == "Outro" else [f"[{g['name']}]"]) + g["rows"]
            continue
        if g["header"]:
            if body and body[-1] != "":
                body.append("")
            body.append(f"[{g['name']}]")
        body += g["rows"]
    py = build_mst(TL)
    py_body = py.split("\n")[7:-1]
    check("DOM chord placement == build_mst body", body == py_body,
          "" if body == py_body else "\nDOM:\n" + "\n".join(body) + "\nPY:\n" + "\n".join(py_body))
    check("sheetMst() == build_mst()", js("return sheetMst()") == py)
    n_labels = js("return document.querySelectorAll('#sheet .cl').length")
    n_ev = len(chord_events(TL["bars"]))
    check("every chord event rendered exactly once", n_labels == n_ev, f"{n_labels} vs {n_ev}")
    # chords sit above the exact token: label box left edge == token left edge
    off = js("""return [...document.querySelectorAll('#sheet .lyl .cw:not(.tail)')].map(cw=>{
        const a=cw.querySelector('.cls').getBoundingClientRect(), b=cw.querySelector('.w').getBoundingClientRect();
        return [Math.abs(a.left-b.left), b.top - a.bottom];})""")
    check("chord label above its character (same left edge, above baseline)",
          all(dx < 1 and dy > -2 for dx, dy in off), str(off[:4]))

    ov = js(OVERLAPS, "#sheet .lyl")
    check("no overlapping chord labels in lead sheet", not ov, str(ov[:3]))
    gaps = js("return [...document.querySelectorAll('#sheet .lyl .cw')].filter(e=>e.style.marginLeft).length")
    print(f"  tokens widened to avoid label clashes: {gaps}")

    # ---- transpose / capo
    key0 = TL["key"]
    js("document.querySelector('#tUp').click(); document.querySelector('#tUp').click();")
    bad = js("return [...document.querySelectorAll('#sheet .cl')].filter(e=>e.textContent!==transposeChord(e.dataset.c,2,transposeKey(arguments[0],2))).length", key0)
    first = js("return document.querySelector('#sheet .cl').textContent")
    check("transpose +2 relabels every chord", bad == 0 and js("return curKey()") == js("return transposeKey(arguments[0],2)", key0), first)
    check("header key follows transpose", f"調 {js('return curKey()')}" in js("return document.querySelector('#sMeta').textContent"))
    js("const c=document.querySelector('#capo'); c.value='2'; c.dispatchEvent(new Event('change'));")
    caps = js("return [...document.querySelectorAll('#sheet .cl')].map(e=>[e.dataset.c, e.textContent])")
    check("capo 2 after +2 shows original-key shapes", all(t == js("return transposeChord(arguments[0],0,arguments[1])", c, key0) for c, t in caps), str(caps[:4]))
    check("header shows capo + shape key", "Capo 2" in js("return document.querySelector('#sMeta').textContent"))
    js("document.querySelector('#diagBtn').click()")
    check("chord diagrams (shapes)", js("return document.querySelectorAll('#diagrams svg').length") > 0
          and js("return getComputedStyle(document.querySelector('#diagrams')).display") == "flex")
    js("document.querySelector('#diagBtn').click()")
    js("const c=document.querySelector('#capo'); c.value='0'; c.dispatchEvent(new Event('change'));"
       "document.querySelector('#tDown').click(); document.querySelector('#tDown').click();")
    check("back to original labels", js("return [...document.querySelectorAll('#sheet .cl')].every(e=>e.textContent===transposeChord(e.dataset.c,0,TL.key))"))

    # ---- toggles
    js("document.querySelector('#chordsBtn').click()")
    check("chords off hides labels + chord-only lines", js("return getComputedStyle(document.querySelector('#sheet .cls')).display") == "none"
          and all(js("return [...document.querySelectorAll('#sheet .grp.inst')].map(e=>getComputedStyle(e).display==='none')") or [True]))
    js("document.querySelector('#chordsBtn').click()")
    fs0 = js("return parseFloat(getComputedStyle(document.querySelector('#sheet')).fontSize)")
    js("document.querySelector('#fUp').click()")
    check("font size +", js("return parseFloat(getComputedStyle(document.querySelector('#sheet')).fontSize)") == fs0 + 2)
    js("document.querySelector('#fDown').click()")
    js("document.querySelector('#colsBtn').click()")
    check("two columns on wide screen", js("return getComputedStyle(document.querySelector('#sheet')).columnCount") == "2")
    js("document.querySelector('#colsBtn').click()")

    # ---- click a line seeks audio
    li = 2
    drv.find_elements(By.CSS_SELECTOR, "#sheet .lyl")[li].click()
    t = js("return audio.currentTime")
    check("click line seeks audio", abs(t - (LINES[li]["words"][0]["start"] - 0.15)) < 0.05, f"t={t:.2f}")
    frames(3)
    check("clicked line marked live", js("return document.querySelectorAll('#sheet .lyl')[arguments[0]].classList.contains('live')", li))
    js("window.scrollTo(0,0)")
    at(LINES[li]["words"][2]["start"] + 0.05)
    shot("leadsheet_1280x900", 1280, 900)
    js("document.querySelector('#colsBtn').click()")
    shot("leadsheet_2col_1280x900", 1280, 900)
    js("document.querySelector('#colsBtn').click()")

    # ---- projection, AUTO mode
    viewport(1920, 1080)
    js("document.querySelector('#projBtn').click()")
    frames(2)
    check("projection view opens", js("return document.body.classList.contains('projecting') && getComputedStyle(document.querySelector('#proj')).display==='block'"))
    js("document.querySelector('#pL1').click()")
    if js("return P.mode") != "auto":
        js("document.querySelector('#pMode').click()")
    check("AUTO mode with audio", js("return P.mode") == "auto")
    ok_all, wrong = True, []
    for i, l in enumerate(LINES):
        at(l["words"][0]["start"] + 0.1)
        got = pslide_lines()
        if got != [l["line"]]:
            ok_all = False
            wrong.append((i, got))
        if i + 1 < len(LINES):  # just before the next line's lead-in it still shows line i
            nxt = LINES[i + 1]["words"][0]["start"] - 0.6 - 0.05
            if nxt > l["words"][-1]["end"]:
                at(nxt)
                if pslide_lines() != [l["line"]]:
                    ok_all = False
                    wrong.append((i, "gap", pslide_lines()))
    check("AUTO: right line at every line's audio time (1 line/slide)", ok_all, str(wrong[:3]))
    at(LINES[0]["words"][0]["start"] - 0.3)
    check("AUTO: next line shown 0.6 s early", pslide_lines() == [LINES[0]["line"]])
    js("document.querySelector('#pL2').click()")
    at(LINES[1]["words"][0]["start"] + 0.1)
    got = pslide_lines()
    check("AUTO 2 lines/slide shows the pair containing the line", LINES[1]["line"] in got and len(got) <= 2, str(got))
    nl = js("return document.querySelector('#pNext').textContent")
    check("dim preview of next line", nl in [l["line"] for l in LINES] or nl.startswith("—"), nl)
    # karaoke: word wipe
    js("document.querySelector('#pL1').click()")
    L = LINES[2]
    at(L["words"][3]["start"] + 0.01)
    ps = js("return [...document.querySelectorAll('#pSlide .w')].map(e=>+e.style.getPropertyValue('--p'))")
    check("karaoke: sung / wiping / unsung", all(p == 1 for p in ps[:3]) and 0 < ps[3] < 0.5 and all(p == 0 for p in ps[4:]), str(ps))
    check("karaoke class on", js("return document.querySelector('#proj').classList.contains('kara')"))
    # real playback advances slides
    js("audio.currentTime = arguments[0]; audio.play();", LINES[0]["words"][-1]["end"] - 0.2)
    time.sleep(1.6)
    js("audio.pause()")
    frames(2)
    exp = js("return slideAt(audio.currentTime)")
    check("AUTO follows real playback (rAF + currentTime)", js("return P.idx") == exp and exp > 0, f"idx={js('return P.idx')} exp={exp}")

    # ---- fitting + screenshots at 1920x1080
    at(LINES[4]["words"][1]["start"])
    js("document.querySelector('#pL2').click()")
    frames(2)
    for theme in ("black", "light", "dark"):
        for ch in (False, True):
            js(f"document.querySelector('#pCtl [data-th={theme}]').click()")
            if js("return P.chords") != ch:
                js("document.querySelector('#pChords').click()")
            js("poke()")
            frames(2)
            okfit = pslide_ok()
            check(f"slide fits 1920x1080 ({theme}, chords={ch})", okfit[0] and okfit[1] > 70, str(okfit))
            if ch:
                ov = js(OVERLAPS, "#pSlide .pl")
                check(f"no overlapping chord labels in slide ({theme})", not ov, str(ov))
            if theme != "dark":
                shot(f"proj_{theme}_{'chords' if ch else 'lyrics'}_1920x1080", 1920, 1080)
    js("document.querySelector('#pCtl [data-th=black]').click(); document.querySelector('#proj').classList.add('idle')")
    shot("proj_black_idle_1920x1080", 1920, 1080)
    check("controls hidden + cursor hidden when idle", js("return getComputedStyle(document.querySelector('#pCtl')).opacity") == "0"
          and js("return getComputedStyle(document.querySelector('#proj')).cursor") == "none")
    js("poke()")
    time.sleep(2.4)
    check("controls auto-hide after ~2 s idle", js("return document.querySelector('#proj').classList.contains('idle')"))
    # chords above characters in projection, 2 lines
    js("if(!P.chords) document.querySelector('#pChords').click()")
    check("band mode shows chord labels in slide", js("return document.querySelectorAll('#pSlide .cl').length") > 0)
    js("document.querySelector('#pChords').click()")
    check("audience mode: lyrics only", js("return document.querySelectorAll('#pSlide .cl').length") == 0)

    # ---- MANUAL mode keys
    js("document.querySelector('#pMode').click()")
    check("switch to MANUAL", js("return P.mode") == "manual")
    js("document.querySelector('#pL1').click()")
    key(Keys.HOME)
    check("Home -> title slide", js("return P.idx") == 0 and js("return SLIDES[0].kind") == "title")
    t_before = js("return audio.currentTime")
    key(Keys.ARROW_RIGHT)
    check("→ next", js("return P.idx") == 1)
    key(Keys.SPACE)
    key(Keys.PAGE_DOWN)
    check("Space + PageDown next", js("return P.idx") == 3)
    key(Keys.PAGE_UP)
    key(Keys.ARROW_LEFT)
    check("PageUp + ← previous", js("return P.idx") == 1)
    check("manual keys don't move audio", js("return audio.currentTime") == t_before)
    key(Keys.END)
    check("End -> last slide", js("return P.idx") == js("return SLIDES.length-1"))
    key("2")
    check("number key jumps to section 2", js("return P.idx") == js("return GROUP_START[1]"))
    lyr_idx = js("return SLIDES.findIndex(s=>s.kind==='lyr')")
    js("gotoSlide(arguments[0])", lyr_idx)
    check("manual slide shows its line", pslide_lines() == [LINES[0]["line"]], str(pslide_lines()))
    key("b")
    check("B blanks the screen", js("return P.blank") is True and js("return getComputedStyle(document.querySelector('#pStage')).visibility") == "hidden")
    shot("proj_blank_1920x1080", 1920, 1080)
    key("b")
    check("B again un-blanks", js("return P.blank") is False and js("return getComputedStyle(document.querySelector('#pStage')).visibility") == "visible")

    # ---- fullscreen button (real click = user gesture)
    js("poke()")
    drv.find_element(By.ID, "pFs").click()
    time.sleep(0.4)
    fs = js("return !!document.fullscreenElement")
    print(f"  fullscreen after click: {fs}")
    if fs:
        js("document.exitFullscreen()")
        time.sleep(0.3)

    # ---- operator -> audience window
    main = drv.current_window_handle
    js("document.querySelector('#pAud').click()")
    time.sleep(1.0)
    others = [h for h in drv.window_handles if h != main]
    check("audience window opened", len(others) == 1)
    if others:
        aud = others[0]
        drv.switch_to.window(aud)
        viewport(1920, 1080)
        for _ in range(30):
            if js("return !!TL && SLIDES.length>0"):
                break
            time.sleep(0.1)
        frames(2)
        check("audience received timeline", js("return !!TL"))
        check("audience shows only projection (no controls)", js("return getComputedStyle(document.querySelector('#pCtl')).display") == "none"
              and js("return document.body.classList.contains('audience') && getComputedStyle(document.querySelector('#proj')).display") == "block")
        a_lines = pslide_lines()
        drv.switch_to.window(main)
        o_lines = pslide_lines()
        check("audience mirrors operator slide", a_lines == o_lines, f"{a_lines} vs {o_lines}")
        key(Keys.ARROW_RIGHT)
        key(Keys.ARROW_RIGHT)
        js("document.querySelector('#pCtl [data-th=light]').click(); if(!P.chords) document.querySelector('#pChords').click();")
        o_idx, o_lines = js("return P.idx"), pslide_lines()
        time.sleep(0.3)
        drv.switch_to.window(aud)
        frames(2)
        check("audience follows slide index", js("return P.idx") == o_idx and pslide_lines() == o_lines, f"{js('return P.idx')} vs {o_idx}")
        check("audience follows theme + chords", js("return document.querySelector('#proj').classList.contains('t-light') && document.querySelectorAll('#pSlide .cl').length>0"))
        js("document.querySelector('#proj').classList.add('idle')")
        drv.save_screenshot(str(shots / f"{prefix}_audience_light_chords_1920x1080.png"))
        drv.switch_to.window(main)
        key("b")
        time.sleep(0.3)
        drv.switch_to.window(aud)
        check("audience follows blank", js("return P.blank") is True and js("return document.querySelector('#proj').classList.contains('blank')"))
        drv.switch_to.window(main)
        key("b")
        # auto mode drives the audience too
        js("document.querySelector('#pMode').click()")
        at(LINES[3]["words"][0]["start"] + 0.1)
        time.sleep(0.3)
        o_idx = js("return P.idx")
        drv.switch_to.window(aud)
        frames(2)
        check("audience follows AUTO slides", js("return P.idx") == o_idx)
        drv.close()
        drv.switch_to.window(main)
    js("document.querySelector('#pCtl [data-th=black]').click()")

    # ---- Esc exits projection
    key(Keys.ESCAPE)
    check("Esc exits projection", js("return document.body.classList.contains('projecting')") is False)

    # ---- print stylesheet (white page, sections kept whole) -> PDF for eyeballing
    viewport(1280, 900)
    js("document.querySelector('#colsBtn').click()")
    (shots / f"{prefix}_print_2col.pdf").write_bytes(base64.b64decode(drv.print_page()))
    js("document.querySelector('#colsBtn').click()")
    print(f"  print preview {shots / (prefix + '_print_2col.pdf')}")

    # ---- mobile
    js("window.scrollTo(0,0)")
    shot("leadsheet_mobile_390x844", 390, 844)
    check("mobile: no horizontal scroll", js("return document.documentElement.scrollWidth <= innerWidth + 1"),
          str(js("return [document.documentElement.scrollWidth, innerWidth]")))
    js("document.querySelector('#projBtn').click()")
    shot("proj_mobile_390x844", 390, 844)
    check("mobile projection fits", pslide_ok()[0], str(pslide_ok()))
    key(Keys.ESCAPE)

    errs = [l for l in drv.get_log("browser") if l["level"] == "SEVERE"]
    check("no severe console errors (file://)", not errs, str(errs)[:400])

    # ---- served over http: ?timeline=&audio= and /api/library
    srv_dir = shots / "_srv"
    if srv_dir.exists():
        shutil.rmtree(srv_dir)
    (srv_dir / "library" / "song").mkdir(parents=True)
    shutil.copy(ROOT / "show.html", srv_dir / "show.html")
    shutil.copy(tl_path, srv_dir / "library" / "song" / "song.timeline.json")
    shutil.copy(audio, srv_dir / "library" / "song" / f"song{audio.suffix}")
    lib = [{"slug": "song", "title": TL.get("title") or "song", "duration": TL.get("duration"), "audio": f"/library/song/song{audio.suffix}",
            "timeline": "/library/song/song.timeline.json", "has_lyrics": True},
           {"slug": "raw", "title": "未分析的歌", "duration": 100, "audio": "/library/raw/raw.mp3", "timeline": None, "has_lyrics": False}]

    class H(SimpleHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/api/library"):
                b = json.dumps(lib).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
                return
            super().do_GET()

        def log_message(self, *a):
            pass

    class Srv(ThreadingHTTPServer):
        def handle_error(self, *a):  # the browser aborting audio range reads is fine
            pass

    httpd = Srv(("127.0.0.1", 0), partial(H, directory=str(srv_dir)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    viewport(1280, 900)
    drv.get(f"{base}/show.html?timeline=/library/song/song.timeline.json&audio=/library/song/song{audio.suffix}")
    for _ in range(50):
        if js("return !!TL"):
            break
        time.sleep(0.1)
    check("?timeline=&audio= query loading", js("return !!TL && haveAudio && document.querySelector('#welcome').style.display==='none'"))
    drv.get(f"{base}/show.html")
    for _ in range(30):
        if not js("return document.querySelector('#lib').hidden"):
            break
        time.sleep(0.1)
    items = js("return [...document.querySelectorAll('#libList button')].map(b=>[b.textContent, b.disabled])")
    check("library picker from /api/library", len(items) == 2 and items[0][1] is False and items[1][1] is True, str(items))
    drv.save_screenshot(str(shots / f"{prefix}_welcome_library.png"))
    drv.find_elements(By.CSS_SELECTOR, "#libList button")[0].click()
    for _ in range(50):
        if js("return !!TL"):
            break
        time.sleep(0.1)
    check("picking a library song loads it", js("return !!TL && haveAudio && SHEET.lines.length") == len(LINES))
    httpd.shutdown()
    shutil.rmtree(srv_dir, ignore_errors=True)
finally:
    drv.quit()

print(f"\n{len(fails)} failure(s)" if fails else "\nALL PASS")
sys.exit(1 if fails else 0)
