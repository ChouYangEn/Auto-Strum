"""Headless-Chrome end-to-end test of show.html (pip install selenium).

    python tests/show_e2e.py tests/data/test_song.wav tests/out/test_song.timeline.json [shot_dir] [prefix]

Checks: loading (files, ?timeline=&audio= query, /api/library picker), lead-sheet text and
chord placement against the Python build_mst, transpose/capo labels, chords/columns toggles,
click-to-seek, projection AUTO sync + karaoke, manual keys (→ ← PageUp/PageDown Home End
1-9 B), slide fitting at 1920x1080, operator→audience window sync; saves screenshots.
AUTO follows the slide list of the Python twin (autostrum.sheet.place_chords): a gap between two lines may show an
Interlude slide. The audio must be the song the timeline was made from (else exit code 2: a timeline longer than the
audio cannot reach its last lines). Header 匯出 link: SE-01 (file://, hidden), SE-02 (served library song).
Strum UI (docs/plans/2026-12-strum-ui-design.md 6.2): S-01..S-03 assert the hand-written fixture
(tests/data/strum_fixture.timeline.json); any other timeline with strum fields (analyze.py output) gets the data-driven
SD-01..SD-03, then S-04..S-12 run on a copy with one override so that a pattern shows.
Keys (docs/plans/2026-12-transpose-capo-design.md 6.2, KS-01..KS-09 = S-01..S-09 there) run at the end on a
temporary server.py (free port) with synthetic 440 Hz songs: labels, header / print / title slide, the real pitch
shift, the unsupported warning, the audience window (capo 10, bad values, no vendor/ request), shared memory with
the player and the same .mst as the player.
"""
from __future__ import annotations

import base64
import json
import re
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
from autostrum.sheet import place_chords  # noqa: E402

audio, tl_path = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
shots = (Path(sys.argv[3]) if len(sys.argv) > 3 else ROOT / "tests" / "out").resolve()   # absolute: file inputs need it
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
    # the projection / click-to-seek checks seek to the timeline's times: a timeline from another song (e.g. strum_pop's with
    # test_song.wav: its last line is after the end of the audio, so AUTO "fails") is a usage error, said so up front
    adur = js("return audio.duration")
    if not (adur and abs(adur - float(TL.get("duration") or adur)) <= max(2.0, 0.05 * adur)):
        print(f"FAIL audio and timeline are different songs (audio {adur:.1f} s, timeline {TL.get('duration')} s): "
              "run with the audio the timeline was made from, e.g. tests/out_songs/strum_pop.wav + its analysis")
        drv.quit()
        sys.exit(2)
    check("SE-01 file://: no 匯出 link (it needs a library song)", js("return document.querySelector('#navExport').hidden") is True)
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
    py_body = []   # sheet.place_chords in the same layout (the .mst itself is v2 now: bar lines, numbered sections)
    for g in place_chords(TL)["groups"]:
        if g["kind"] == "inst":
            py_body += (["", "[Outro]"] if g["mst"] == "Outro" else [f"[{g['mst']}]"])
            py_body += [" ".join(f"[{c}]" for c, _ in g["chords"][k:k + 8]) for k in range(0, len(g["chords"]), 8)]
            continue
        if g["header"]:
            if py_body and py_body[-1] != "":
                py_body.append("")
            py_body.append(f"[{g['name']}]")
        py_body += ["".join("".join(f"[{c}]" for c, _ in tk["chords"]) + tk["text"] for tk in r["tokens"])
                    + (" " + "".join(f"[{c}]" for c, _ in r["tail"]) if r["tail"] else "") for r in g["rows"]]
    check("DOM chord placement == sheet.place_chords", body == py_body,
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

    # ---- audio (song) key / shape / capo: on file:// the audio cannot be shifted, the sheet still follows (Q3)
    key0 = TL["key"]
    js("document.querySelector('#aKeyUp').click(); document.querySelector('#aKeyUp').click();")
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
       "document.querySelector('#aKeyDown').click(); document.querySelector('#aKeyDown').click();")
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
    # the slides as buildSlides() makes them, from the Python twin of buildSheet (autostrum.sheet.place_chords): an analysis can put
    # chords between two sung lines (an Interlude slide), so what shows in a gap comes from the data, not from "always line i"
    PSL = [("title", -1e9, None)]
    for g in place_chords(TL)["groups"]:
        if g["kind"] == "inst":
            PSL += [("inst", g["chords"][k][1], None) for k in range(0, len(g["chords"]), 8)]
        else:
            PSL += [("lyr", r["start"] - 0.6, [r["li"]]) for r in g["rows"]]
    for i in range(2, len(PSL)):
        if PSL[i][1] <= PSL[i - 1][1]:
            PSL[i] = (PSL[i][0], PSL[i - 1][1] + 0.001, PSL[i][2])
    jsl = js("return SLIDES.map(s => [s.kind, s.t, s.kind === 'lyr' ? s.rows.map(r => r.li) : null])")
    check("AUTO: the slide list (kind, start time, lines) == the place_chords() twin", len(jsl) == len(PSL) and all(
        a[0] == b[0] and abs(a[1] - b[1]) < 1e-6 and a[2] == b[2] for a, b in zip(jsl, PSL)), f"{len(jsl)} vs {len(PSL)}")
    ok_all, wrong, n_gap = True, [], 0
    for i, l in enumerate(LINES):
        at(l["words"][0]["start"] + 0.1)
        got = pslide_lines()
        if got != [l["line"]]:
            ok_all = False
            wrong.append((i, got))
        if i + 1 < len(LINES):  # just before the next line's lead-in: line i, or the Interlude slide between them
            nxt = LINES[i + 1]["words"][0]["start"] - 0.6 - 0.05
            if nxt > l["words"][-1]["end"]:
                at(nxt)
                exp = PSL[max(j for j, x in enumerate(PSL) if x[1] <= nxt)]
                got = pslide_lines() if exp[0] == "lyr" else js("return SLIDES[P.idx].kind")
                if got != ([LINES[j]["line"] for j in exp[2]] if exp[0] == "lyr" else "inst") or (exp[0] == "lyr" and exp[2] != [i]):
                    ok_all = False
                    wrong.append((i, "gap", exp[0], got))
                n_gap += exp[0] == "inst"
    check("AUTO: right line at every line's audio time (1 line/slide)" + (f"; {n_gap} gap(s) show their Interlude slide" if n_gap else ""),
          ok_all, str(wrong[:3]))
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
    e0 = js("const a = document.querySelector('#navExport'); return [a.hidden, a.getAttribute('href')]")
    js("setKeys({transpose: -3, capo: 2})")
    e1 = js("return document.querySelector('#navExport').getAttribute('href')")
    js("setKeys({transpose: 0, follow: true})")
    check("SE-02 library song: 匯出 in the header -> export.html?slug=song, carrying the key settings (exportQuery())",
          e0 == [False, "export.html?slug=song"] and e1 == "export.html?slug=song&transpose=-3&capo=2&chords=shape", f"{e0} {e1}")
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

    # ---- strum ui (docs/plans/2026-12-strum-ui-design.md 6.2)
    drv.get_log("browser")  # drop the http part's messages (favicon 404)
    HAS_STRUM = "strum_analysis" in TL
    tmpd = shots / "_strum_ui"
    tmpd.mkdir(parents=True, exist_ok=True)
    _n = [0]

    def write_tl(obj):
        _n[0] += 1
        p = tmpd / f"t{_n[0]}.timeline.json"
        p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        return p

    def load_show(path, with_audio=False, clear=False):
        drv.get((ROOT / "show.html").as_uri())
        if clear:
            js("localStorage.clear()")
            drv.get((ROOT / "show.html").as_uri())
        js("window.__errs = []; window.addEventListener('error', e => __errs.push(String(e.message)));"
           "document.querySelectorAll('input[type=file]').forEach(e=>e.hidden=false)")
        drv.find_element(By.ID, "fileJson").send_keys(str(path))
        if with_audio:
            drv.find_element(By.ID, "fileAudio").send_keys(str(audio))
        for _ in range(60):
            if js("return !!TL && !!SHEET" + (" && audio.readyState >= 1" if with_audio else "")):
                break
            time.sleep(0.1)
        js("document.querySelectorAll('input[type=file]').forEach(e=>e.hidden=true)")
        frames(2)

    SST = """return [...document.querySelectorAll('#sheet .grp')].map(g => { const h = g.querySelector('h3'), s = h && h.querySelector('.sst');
        return {name: g.dataset.name, kind: g.dataset.kind, label: h ? h.firstChild.textContent : null, sst: s ? s.textContent : null,
          vis: !!s && s.getClientRects().length > 0}; })"""

    def grp(rows, name):
        return next((g for g in rows if g["name"] == name and g["label"]), None)

    def strip_strum(tl):
        t = json.loads(json.dumps(tl))
        t.pop("strum_analysis", None)
        for s in t.get("sections", []):
            s.pop("strum", None)
            s.pop("strum_user", None)
        for b in t["bars"]:
            b.pop("strum", None)
        return t

    def old_sheet(path, label):
        """S-06: a timeline without strum analysis renders exactly as before."""
        load_show(path, clear=True)
        old = json.loads(Path(path).read_text(encoding="utf-8"))
        meta = js("return document.querySelector('#sMeta').textContent")
        check(f"S-06 old timeline ({label}): no .sst, no 刷法 button, header says 刷法, sheetMst() == build_mst()",
              js("return document.querySelectorAll('.sst').length") == 0 and js("return document.querySelector('#strumBtn').getClientRects().length") == 0
              and ("刷法" in meta) == bool(old.get("strum")) and "預設刷法" not in meta and js("return sheetMst()") == build_mst(old), meta)

    TAG_PY = {16: "·16分", 12: "·三連音"}

    def sheet_data(path, label):
        """SD-01 / SD-02 for ANY timeline with strum fields: every heading shows what its section resolves to (Python twins:
        autostrum.sheet.place_chords for the groups, strum_pattern.resolve_section_strum for the pattern), never from names."""
        from autostrum.strum_pattern import resolve_section_strum
        tl = json.loads(Path(path).read_text(encoding="utf-8"))
        load_show(path, with_audio=True, clear=True)
        rows = js(SST)
        secs = tl.get("sections") or []
        ts_ = max(1, round(float(tl.get("time_signature") or 4)))
        bar = 60 / max(30.0, float(tl["tempo"] if tl.get("tempo") is not None else 90)) * ts_
        default = tl["strum"] if tl.get("strum") is not None else "D-DU-UDU"
        ok = lambda x: isinstance(x, dict) and isinstance(x.get("start"), (int, float)) and isinstance(x.get("end"), (int, float))  # noqa: E731
        groups, gsec, want = place_chords(tl)["groups"], [], []
        for g in groups:   # sheetStrum(): the section holding the group's first time; a same-named neighbour within a bar wins
            t = g["chords"][0][1] if g["kind"] == "inst" else g["rows"][0]["start"]
            i = next((k for k, x in enumerate(secs) if ok(x) and x["start"] <= t < x["end"]), -1)
            name = g["mst"] if g["kind"] == "inst" else g["name"]
            if i >= 0 and name is not None and secs[i].get("name") != name:
                if i + 1 < len(secs) and ok(secs[i + 1]) and secs[i + 1].get("name") == name and secs[i + 1]["start"] - t <= bar:
                    i += 1
                elif i >= 1 and ok(secs[i - 1]) and secs[i - 1].get("name") == name and t - secs[i]["start"] <= bar:
                    i -= 1
            gsec.append(i)
            r = resolve_section_strum(secs[i], default, ts_) if i >= 0 and g["label"] else None
            if not r or r["source"] == "preset":
                want.append(None)
                continue
            want.append(r["pattern"] + TAG_PY.get(r["grid"], "") + ("·推測" if r["source"] == "auto" and r["level"] != "high" else "")
                        + ("·你改的" if r["source"] == "user" else ""))
        got = [re.sub(r"\s", "", x["sst"]) if x["sst"] else None for x in rows]
        check(f"SD-01 [{label}] every heading shows its section's resolved pattern, none for preset sections "
              f"({sum(w is not None for w in want)} of {len(want)} show one)",
              len(rows) == len(groups) and [x["label"] or "" for x in rows] == [g["label"] or "" for g in groups] and got == want,
              str(list(zip([g["label"] for g in groups], got, want))))
        meta = js("return document.querySelector('#sMeta').textContent")
        check(f"SD-02 [{label}] header: 預設刷法 + the song's pattern", "預設刷法" in meta and default in meta, meta)
        return rows, groups, gsec

    def ui_checks(ui_path, li, sfx, leak_pats):
        """S-12, S-04, S-05, S-07, S-08, S-10, S-09 on a timeline whose sheet shows at least one pattern (line li is in such a group)."""
        # S-12
        drv.find_elements(By.CSS_SELECTOR, "#sheet .lyl")[li].click()
        t = js("return audio.currentTime")
        frames(3)
        check(f"S-12{sfx} click-to-seek / live line unaffected (.sst outside rows)", js("return document.querySelectorAll('.row .sst').length") == 0
              and abs(t - (LINES[li]["words"][0]["start"] - 0.15)) < 0.05
              and js("return document.querySelectorAll('#sheet .lyl')[arguments[0]].classList.contains('live')", li), f"t={t:.2f}")
        js("window.scrollTo(0, 0)")
        b0 = js("const b = document.querySelector('#strumBtn'); return [b.getClientRects().length > 0, b.classList.contains('on')]")
        js("document.querySelector('#strumBtn').click()")
        off = js("return [document.querySelector('#sheet').classList.contains('nostrum'), [...document.querySelectorAll('.sst')].some(e => e.getClientRects().length > 0)]")
        load_show(ui_path)
        kept = js("return [document.querySelector('#sheet').classList.contains('nostrum'), document.querySelector('#strumBtn').classList.contains('on')]")
        js("document.querySelector('#strumBtn').click()")
        back = js("return [...document.querySelectorAll('.sst')].every(e => e.getClientRects().length > 0)")
        check(f"S-04{sfx} 刷法 toggle hides / shows the patterns and is remembered", b0 == [True, True] and off == [True, False] and kept == [True, False] and back,
              f"{b0} {off} {kept} {back}")
        js("document.querySelector('#chordsBtn').click()")
        nc = js("return [...document.querySelectorAll('.sst')].some(e => e.getClientRects().length > 0)")
        js("document.querySelector('#chordsBtn').click()")
        check(f"S-05{sfx} chords off hides the patterns too", nc is False and js("return [...document.querySelectorAll('.sst')].every(e => e.getClientRects().length > 0)"))
        js("window.scrollTo(0, 0)")
        drv.save_screenshot(str(shots / f"{prefix}_strum_leadsheet_1280x900.png"))
        # S-07
        js("window.__msgs = []; window.__send = send; send = m => { __msgs.push(Object.keys(m).sort()); __send(m); };")
        js("document.querySelector('#projBtn').click(); if(!P.chords) document.querySelector('#pChords').click();")
        leaks = []
        for i in range(js("return SLIDES.length")):
            js("gotoSlide(arguments[0])", i)
            txt = js("return document.querySelector('#proj').textContent")
            if js("return document.querySelectorAll('#proj .sst').length") or any(x in txt for x in ("D-DU", "16分", "推測", "你改的", "三連音") + leak_pats):
                leaks.append((i, txt[:60]))
        js("pushTL(); pushState()")
        keys = js("return __msgs")
        js("send = __send")
        key(Keys.ESCAPE)
        check(f"S-07{sfx} projection has no strum content; message fields unchanged", not leaks
              and all(k in (["blank", "capo", "chords", "idx", "kara", "lps", "mode", "preview", "simple", "theme", "transpose", "type", "view"], ["tl", "type"]) for k in keys)
              and ["tl", "type"] in keys, f"{leaks[:2]} {keys[:3]}")
        # S-08
        drv.execute_cdp_cmd("Emulation.setEmulatedMedia", {"media": "print"})
        pr = js("""return [...document.querySelectorAll('.sst')].map(e => { const r = e.getBoundingClientRect(), g = e.closest('.grp').getBoundingClientRect();
            return [e.getClientRects().length > 0, getComputedStyle(e).color, r.right <= g.right + 1]; })""")
        js("document.querySelector('#strumBtn').click()")
        pr_off = js("return [...document.querySelectorAll('.sst')].some(e => e.getClientRects().length > 0)")
        js("document.querySelector('#strumBtn').click()")
        drv.execute_cdp_cmd("Emulation.setEmulatedMedia", {"media": ""})
        check(f"S-08{sfx} print: patterns printed dark grey inside their column, and follow the 刷法 switch",
              pr and all(x[0] and x[1] == "rgb(51, 51, 51)" and x[2] for x in pr) and pr_off is False, f"{pr} {pr_off}")
        # S-10
        js("document.querySelector('#colsBtn').click()")
        frames(2)
        c2 = js("""return [...document.querySelectorAll('.sst')].map(e => { const h = e.closest('h3'), g = e.closest('.grp'), row = g.querySelector('.row');
            const r = e.getBoundingClientRect(), gr = g.getBoundingClientRect(), hr = h.getBoundingClientRect(), rr = row.getBoundingClientRect();
            return [r.right <= gr.right + 1, Math.abs(rr.left - hr.left) < 30 && rr.top >= hr.top]; })""")
        drv.save_screenshot(str(shots / f"{prefix}_strum_leadsheet_2col_1280x900.png"))
        js("document.querySelector('#colsBtn').click()")
        check(f"S-10{sfx} two columns: patterns stay in their column, heading stays with its first line", js("return getComputedStyle(document.querySelector('#sheet')).columnCount") in ("1", "auto")
              and c2 and all(a and b for a, b in c2), str(c2))
        # S-09
        js("window.scrollTo(0, 0)")
        viewport(390, 844)
        frames(2)
        m9 = js("""const m = document.querySelector('main').getBoundingClientRect();
            return [document.documentElement.scrollWidth <= innerWidth, [...document.querySelectorAll('.sst')].every(e => e.getBoundingClientRect().right <= m.right + 1)]""")
        drv.save_screenshot(str(shots / f"{prefix}_strum_leadsheet_mobile_390x844.png"))
        check(f"S-09{sfx} mobile 390x844: no horizontal overflow, patterns wrap inside main", m9 == [True, True], str(m9))
        viewport(1280, 900)

    IS_FIXTURE = HAS_STRUM and (TL.get("strum_analysis") or {}).get("backend") == "fixture"
    if not HAS_STRUM:
        print("  (strum ui: old timeline -> only S-06; run with tests/data/strum_fixture.timeline.json for S-01..S-12)")
        old_sheet(tl_path, tl_path.name)
    elif IS_FIXTURE:
        viewport(1280, 900)
        load_show(tl_path, with_audio=True, clear=True)
        rows = js(SST)
        v, p, c = grp(rows, "Verse"), grp(rows, "Pre-Chorus"), grp(rows, "Chorus")
        check("S-01 section patterns next to the section names", v and "D-DU-UDU" in (v["sst"] or "") and p and "16分" in (p["sst"] or "")
              and "推測" in p["sst"] and c and "D-DU-UDU" in (c["sst"] or "") and "你改的" in c["sst"] and "三連音" not in c["sst"], str(rows))
        intro = next((g for g in rows if g["label"] == "Intro"), None)
        check("S-02 preset sections show nothing (Bridge, Outro, Intro)", all(g["sst"] is None for g in rows if g["name"] in ("Bridge", "Outro", "Intro"))
              and intro is not None and intro["sst"] is None, str(rows))
        meta = js("return document.querySelector('#sMeta').textContent")
        check("S-03 header: 預設刷法 + the song's pattern", "預設刷法" in meta and TL["strum"] in meta, meta)
        li = next(i for i, l in enumerate(LINES) if l.get("section") == "Pre-Chorus")
        ui_path, sfx, leak_pats = tl_path, "", ()
        ui_checks(ui_path, li, sfx, leak_pats)
        # S-11
        IMG = '<img src=x onerror="document.body.dataset.pwned=1">'
        bad = json.loads(tl_path.read_text(encoding="utf-8"))
        vi = next(i for i, s in enumerate(bad["sections"]) if s["name"] == "Verse")
        bad["sections"][vi]["strum"]["pattern"] = IMG
        load_show(write_tl(bad))
        rows = js(SST)
        check("S-11 hostile pattern: no element injected, no .sst for that section, no JS error",
              js("return document.querySelectorAll('img').length") == 0 and not js("return document.body.dataset.pwned || null")
              and grp(rows, "Verse")["sst"] is None and grp(rows, "Pre-Chorus")["sst"] and not js("return __errs"), str(rows))
        # S-06
        out_tl = ROOT / "tests" / "out" / "test_song.timeline.json"
        old_path = out_tl if out_tl.exists() and "strum_analysis" not in json.loads(out_tl.read_text(encoding="utf-8")) else write_tl(strip_strum(TL))
        old_sheet(old_path, old_path.name)
    else:   # analysis output: the same checks, driven by the data (SD-01..SD-03), on a copy with one override so a pattern shows
        print("  (strum ui: analysis output -> data-driven SD-01..SD-03, then S-04..S-12 on a copy with one override; S-01..S-03 assert the fixture)")
        viewport(1280, 900)
        rows0, groups0, gsec = sheet_data(tl_path, tl_path.name)
        gi = next(k for k, g in enumerate(groups0) if g["kind"] == "lyr" and g["label"] and gsec[k] >= 0)
        si_inj, ts_ = gsec[gi], max(1, round(float(TL.get("time_signature") or 4)))
        inj = {"pattern": "D-DUX-DUD-DUX-DU", "grid": 16} if ts_ == 4 else {"pattern": ("D-DU" * ts_)[:2 * ts_], "grid": 8}
        ui = json.loads(json.dumps(TL))
        ui["sections"][si_inj]["strum_user"] = inj
        ui_path = write_tl(ui)
        load_show(ui_path, with_audio=True, clear=True)
        rows = js(SST)
        mine = [k for k in range(len(groups0)) if gsec[k] == si_inj and groups0[k]["label"]]
        sec_lab = ui["sections"][si_inj].get("label") or ui["sections"][si_inj].get("name")
        check(f"SD-03 [{tl_path.name}] ✎ override on {sec_lab!r}: its heading(s) show it with 你改的, the other headings are unchanged",
              len(rows) == len(rows0) and all(inj["pattern"] in re.sub(r"\s", "", rows[k]["sst"] or "") and "你改的" in rows[k]["sst"] for k in mine)
              and all(rows[k]["sst"] == rows0[k]["sst"] for k in range(len(rows0)) if k not in mine), str([(r["label"], r["sst"]) for r in rows]))
        li = groups0[gi]["rows"][0]["li"]
        sfx = f" [{tl_path.name}, override on {sec_lab}]"
        leak_pats = tuple({re.sub(r"\s", "", r["sst"]).split("·")[0] for r in rows if r["sst"]} - {""})
        ui_checks(ui_path, li, sfx, leak_pats)
        # S-11
        IMG = '<img src=x onerror="document.body.dataset.pwned=1">'
        bad = json.loads(json.dumps(TL))
        bad["sections"][si_inj]["strum_user"] = {"pattern": IMG, "grid": 8}
        if isinstance(bad["sections"][si_inj].get("strum"), dict):
            bad["sections"][si_inj]["strum"]["pattern"] = IMG
        load_show(write_tl(bad))
        rows = js(SST)
        check(f"S-11{sfx} hostile pattern / override: no element injected, no .sst for that section, the other headings unchanged, no JS error",
              js("return document.querySelectorAll('img').length") == 0 and not js("return document.body.dataset.pwned || null")
              and all(rows[k]["sst"] is None for k in mine) and all(rows[k]["sst"] == rows0[k]["sst"] for k in range(len(rows0)) if k not in mine)
              and not js("return __errs"), str([(r["label"], r["sst"]) for r in rows]))
        # S-06
        old_sheet(write_tl(strip_strum(TL)), "stripped " + tl_path.name)
    errs = [l for l in drv.get_log("browser") if l["level"] == "SEVERE" and l.get("source") != "intervention"]
    check("strum ui: no severe console errors", not errs, str(errs)[:300])
    shutil.rmtree(tmpd, ignore_errors=True)
finally:
    drv.quit()


# ==== keys on the sheet page (docs/plans/2026-12-transpose-capo-design.md 6.2; S-01..S-09 there = KS-01..KS-09 here,
#      the S-xx names above belong to the strum ui)
def keys_fixture(tmpk):
    """The same synthetic songs as tests/player_e2e.py: a 440 Hz sine (12 s) as sinef (key F) and sinea (key Am)."""
    import subprocess
    import imageio_ffmpeg
    lib = tmpk / "library"
    mp3 = tmpk / "sine440.mp3"
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=12:sample_rate=44100",
                    "-ac", "1", "-b:a", "192k", str(mp3)], check=True)
    out = {}
    for slug, key, chords in (("sinef", "F", ["F", "Bb", "C", "Dm", "F", "C", "Bb", "F"]), ("sinea", "Am", ["Am", "Dm", "E", "Am", "F", "G", "E", "Am"])):
        d = lib / slug
        d.mkdir(parents=True)
        shutil.copy(mp3, d / f"{slug}.mp3")
        bars = [{"start": 1.5 * i, "end": 1.5 * i + 1.5, "beats": [1.5 * i + 0.375 * k for k in range(4)], "bpm": 160.0, "chord": c,
                 "chord_changes": [{"at_beat": 0, "chord": c}]} for i, c in enumerate(chords)]
        words = lambda text, t0: [{"text": ch, "start": round(t0 + 0.4 * k, 3), "end": round(t0 + 0.4 * k + 0.3, 3)} for k, ch in enumerate(text)]  # noqa: E731
        tl = {"title": f"Sine {key}", "key": key, "time_signature": 4, "tempo": 160, "duration": 12.0, "strum": "D-DU-UDU", "bars": bars,
              "lyrics": [{"line": "奇異恩典何等甘甜", "section": "Verse", "words": words("奇異恩典何等甘甜", 0.2)},
                         {"line": "我罪已得赦免", "section": "Chorus", "words": words("我罪已得赦免", 6.2)}]}
        (d / f"{slug}.timeline.json").write_text(json.dumps(tl, ensure_ascii=False), encoding="utf-8")
        (d / "meta.json").write_text(json.dumps({"slug": slug, "title": tl["title"], "duration": 12}, ensure_ascii=False), encoding="utf-8")
        out[slug] = tl
    return lib, mp3, out


def keys_tests():
    import os
    import socket
    import subprocess
    import tempfile
    import urllib.request
    from autostrum import sheet as SH

    s_ = socket.socket()
    s_.bind(("127.0.0.1", 0))
    port = s_.getsockname()[1]
    s_.close()
    tmpk = Path(tempfile.mkdtemp(prefix="autostrum_show_keys_"))
    lib, mp3, TLS = keys_fixture(tmpk)
    slog_path = tmpk / "server.log"
    slog = open(slog_path, "w", encoding="utf-8")
    srv = subprocess.Popen([sys.executable, str(ROOT / "server.py"), "--port", str(port), "--library", str(lib)], cwd=str(ROOT),
                           env=dict(os.environ, PYTHONIOENCODING="utf-8"), stdout=slog, stderr=slog)
    B = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(B + "/api/library", timeout=1).read()
            break
        except OSError:
            time.sleep(0.1)
    o = webdriver.ChromeOptions()
    for a in ("--headless=new", "--autoplay-policy=no-user-gesture-required", "--window-size=1280,900", "--disable-popup-blocking", "--allow-file-access-from-files"):
        o.add_argument(a)
    o.set_capability("goog:loggingPrefs", {"browser": "ALL"})
    kd = webdriver.Chrome(options=o)

    def kjs(code, *a):
        return kd.execute_script(code, *a)

    def kload(page="show", slug="sinef", audio_=True, clear=False):
        if clear:
            kd.get(f"{B}/{page}.html")
            kjs("localStorage.clear()")
        q = f"timeline=/library/{slug}/{slug}.timeline.json" + (f"&audio=/library/{slug}/{slug}.mp3" if audio_ else "")
        kd.get(f"{B}/{page}.html?{q}" if page == "show" else f"{B}/player.html?audio=/library/{slug}/{slug}.mp3&timeline=/library/{slug}/{slug}.timeline.json")
        for _ in range(80):
            if kjs("return !!TL" + (" && audio.readyState >= 1" if audio_ else "")):
                break
            time.sleep(0.1)

    def sel(css, value):
        kjs("const s = document.querySelector(arguments[0]); s.value = arguments[1]; s.dispatchEvent(new Event('change'))", css, str(value))

    def keys():
        return kjs("return {state: __keys.state, t: __keys.transpose, mode: __keys.shapeMode, pc: __keys.shapePc, capo: __keys.capo}")

    def labels():
        return kjs("return [...document.querySelectorAll('#sheet .cl')].map(e => [e.dataset.c, e.textContent])")

    def want_label(key, t, capo, c):
        ak = SH.transpose_key(key, t)
        return SH.transpose_chord(c, t - capo, SH.transpose_key(ak, -capo)) if capo else SH.transpose_chord(c, t, ak)

    def wait_state(*states, timeout=12.0):
        t0 = time.time()
        while time.time() - t0 < timeout:
            if kjs("return __keys.state") in states:
                return True
            time.sleep(0.1)
        return False

    def vendor_hits():
        slog.flush()
        return sum("/vendor/" in ln for ln in slog_path.read_text(encoding="utf-8", errors="replace").splitlines())

    PEAK = """const an = __keyTap; an.smoothingTimeConstant = 0; const d = new Float32Array(an.frequencyBinCount); an.getFloatFrequencyData(d);
        let k = 1; for(let i = 1; i < d.length - 1; i++) if(d[i] > d[k]) k = i; const a = d[k-1], b = d[k], c = d[k+1];
        return (k + 0.5 * (a - c) / (a - 2 * b + c)) * an.context.sampleRate / an.fftSize;"""
    try:
        # KS-01 (S-01) no audio: 歌曲 Key, nothing disabled, the same chord labels as the player's formulas for K-02..K-07
        kload(audio_=False, clear=True)
        v0 = vendor_hits()
        lab0 = kjs("return [document.querySelector('#aKeyLab').textContent, ['#aKey', '#aKeyDown', '#aKeyUp', '#shapeKey', '#capo'].map(s => document.querySelector(s).disabled)]")
        steps = [("shape C", lambda: sel("#shapeKey", 0), 0, 5), ("audio −3", lambda: sel("#aKey", -3), -3, 2), ("audio −5", lambda: sel("#aKey", -5), -5, 0),
                 ("audio 0 + capo 3", lambda: (sel("#aKey", 0), sel("#capo", 3)), 0, 3),
                 ("capo 0 + −2", lambda: (sel("#capo", 0), kjs("document.querySelector('#aKeyDown').click(); document.querySelector('#aKeyDown').click()")), -2, 0)]
        bad = []
        for name, act, t, capo in steps:
            act()
            k, ls = keys(), labels()
            if (k["t"], k["capo"]) != (t, capo) or not ls or any(txt != want_label("F", t, capo, c) for c, txt in ls):
                bad.append((name, k, ls[:4]))
        check("KS-01 no audio: 歌曲 Key, controls enabled, K-02..K-07 give the same labels as the player's formulas",
              lab0 == ["歌曲 Key", [False] * 5] and not bad, f"{lab0} {bad[:2]}")
        # KS-02 (S-02) + X-02 (show)
        x0 = kjs("setKeys({transpose: 0, follow: true}); return exportQuery()")
        sel("#aKey", -3)
        sel("#shapeKey", 0)
        meta = kjs("return document.querySelector('#sMeta').textContent")
        q = kjs("return exportQuery()")
        check("KS-02 header: 調 D（原調 F，−3） · Capo 2（指型 C）", "調 D（原調 F，−3）" in meta and "Capo 2（指型 C）" in meta and "音檔未變調" not in meta, meta)
        check("X-02 show exportQuery(): defaults -> '', audio −3 + shape C -> transpose=-3&capo=2&chords=shape", x0 == "" and q == "transpose=-3&capo=2&chords=shape", f"{x0!r} {q!r}")
        # KS-03 (S-03) print header + projection title slide
        kd.execute_cdp_cmd("Emulation.setEmulatedMedia", {"media": "print"})
        pm = kjs("const m = document.querySelector('#sMeta'); return [m.getClientRects().length > 0, m.textContent]")
        kd.execute_cdp_cmd("Emulation.setEmulatedMedia", {"media": ""})
        kjs("document.querySelector('#projBtn').click(); if(!P.chords) document.querySelector('#pChords').click(); gotoSlide(0)")
        title = kjs("const e = document.querySelector('#pSlide .pmeta'); return e ? e.textContent : null")
        kjs("exitProjection()")
        sel("#capo", 0)
        meta0 = kjs("return document.querySelector('#sMeta').textContent")
        check("KS-03 print: header prints Capo 2（指型 C）; title slide 調 D（原調 F，−3）　Capo 2（指型 C）; capo 0 -> no Capo",
              pm[0] and "Capo 2（指型 C）" in pm[1] and title and "調 D（原調 F，−3）　Capo 2（指型 C）" in title and "Capo" not in meta0, f"{pm} {title!r} {meta0!r}")
        # KS-07 (S-07) + KS-06 (S-06): audience window (the operator has no audio here)
        sel("#shapeKey", 0)
        main = kd.current_window_handle
        kjs("document.querySelector('#projBtn').click(); if(!P.chords) document.querySelector('#pChords').click()")
        kjs("gotoSlide(SLIDES.findIndex(s => s.kind === 'lyr'))")
        kjs("document.querySelector('#pAud').click()")
        time.sleep(1.0)
        others = [h for h in kd.window_handles if h != main]
        ok6 = ok7 = False
        detail = ""
        if others:
            kd.switch_to.window(others[0])
            for _ in range(40):
                if kjs("return !!TL && SLIDES.length > 0 && S.capo === 2"):
                    break
                time.sleep(0.1)
            time.sleep(0.3)
            a1 = kjs("return [S.transpose, S.capo, [...document.querySelectorAll('#pSlide .cl')].map(e => [e.dataset.c, e.textContent])]")
            ok7 = kjs("return [document.querySelector('#aKey').getClientRects().length, document.querySelector('#toolbar').getClientRects().length]") == [0, 0]
            kd.switch_to.window(main)
            sel("#shapeKey", 4)   # shape E over D: capo 10
            kd.switch_to.window(others[0])
            time.sleep(0.5)
            a2 = kjs("return [S.transpose, S.capo, [...document.querySelectorAll('#pSlide .cl')].map(e => [e.dataset.c, e.textContent])]")
            kd.switch_to.window(main)
            kjs("new BroadcastChannel('autostrum-show').postMessage({type: 'state', idx: P.idx, mode: 'manual', theme: 'black', chords: true, kara: false, lps: 2,"
                " preview: true, blank: false, transpose: 'x', capo: 99})")
            kd.switch_to.window(others[0])
            time.sleep(0.4)
            a3 = kjs("return [S.transpose, S.capo]")
            ok6 = (a1[:2] == [-3, 2] and a1[2] and all(t == want_label("F", -3, 2, c) for c, t in a1[2])
                   and a2[:2] == [-3, 10] and a2[2] and all(t == want_label("F", -3, 10, c) for c, t in a2[2]) and a3 == [0, 0])
            detail = f"{a1} {a2} {a3}"
            kd.close()
            kd.switch_to.window(main)
        kjs("exitProjection()")
        check("KS-06 audience window: shape C chords (band mode), capo 10 arrives as 10, capo 99 / transpose 'x' -> 0", ok6, detail)
        check("KS-07 audience window: no vendor/ request, no visible key controls", ok7 and vendor_hits() == v0, f"{ok7} {v0}->{vendor_hits()}")
        # KS-04 (S-04) with audio: 音檔 Key, the audio really changes
        kload(clear=True)
        lab = kjs("return document.querySelector('#aKeyLab').textContent")
        kjs("audio.currentTime = 0.5; audio.play()")
        sel("#aKey", 2)
        ready = wait_state("ready", "error")
        time.sleep(1.4)
        p2 = kjs(PEAK)
        kjs("audio.pause()")
        check("KS-04 with audio: 音檔 Key; +2 -> 493.9 Hz ±1.5%", lab == "音檔 Key" and ready and kjs("return __keys.state") == "ready" and abs(p2 / 493.88 - 1) < 0.015,
              f"{lab} {kjs('return __keys.state')} {p2:.2f}")
        # KS-08 (S-08) + KS-09 (S-09): the player's setting shows up on the sheet page; same .mst
        kload("player", clear=True)
        sel("#aKey", -3)
        sel("#shapeKey", 0)
        pk = kjs("return [__keys.transpose, __keys.shapeMode, __keys.shapePc, __keys.capo]")
        pm_ = kjs("return buildMst()")
        kload()
        sk = kjs("return [__keys.transpose, __keys.shapeMode, __keys.shapePc, __keys.capo]")
        sm_ = kjs("return buildMst()")
        check("KS-08 player setting (−3, shape C) restored on the sheet page (shared autostrum.keys)", pk == sk == [-3, "fixed", 0, 2], f"{pk} {sk}")
        check("KS-09 sheet buildMst() == player buildMst() in the same state", sm_ == pm_ and "key: C\n" in sm_ and "capo: 2\n" in sm_,
              "" if sm_ == pm_ else "\n" + sm_ + "\n" + pm_)
        # KS-05 (S-05) audio but no AudioWorklet: controls stay, the sheet changes key, header warns (not printed)
        sid = kd.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": "delete window.AudioWorkletNode;"})["identifier"]
        try:
            kload(clear=True)
            sel("#aKey", 2)
            k, ls = keys(), labels()
            dis = kjs("return ['#aKey', '#aKeyDown', '#aKeyUp', '#shapeKey', '#capo'].map(s => document.querySelector(s).disabled)")
            warn = kjs("const w = document.querySelector('#sMeta .kwarn'); return w ? [w.textContent, w.getClientRects().length > 0] : null")
            kd.execute_cdp_cmd("Emulation.setEmulatedMedia", {"media": "print"})
            wprint = kjs("const w = document.querySelector('#sMeta .kwarn'); return w ? w.getClientRects().length > 0 : null")
            kd.execute_cdp_cmd("Emulation.setEmulatedMedia", {"media": ""})
            check("KS-05 audio + no AudioWorklet: controls enabled, sheet in G, 音檔未變調 warning (screen only)",
                  k["state"] == "unsupported" and k["t"] == 2 and dis == [False] * 5 and ls and all(t == want_label("F", 2, 0, c) for c, t in ls)
                  and warn == ["音檔未變調，與歌譜不同調", True] and wprint is False, f"{k} {dis} {warn} {wprint}")
        finally:
            kd.execute_cdp_cmd("Page.removeScriptToEvaluateOnNewDocument", {"identifier": sid})
        logs = [m["message"] for m in kd.get_log("browser") if m["level"] == "SEVERE" and "favicon" not in m["message"]]
        check("keys (sheet page): no severe console errors", not logs, str(logs[:2]))
    finally:
        kd.quit()
        srv.terminate()
        try:
            srv.wait(5)
        except subprocess.TimeoutExpired:
            srv.kill()
        slog.close()
        shutil.rmtree(tmpk, ignore_errors=True)


keys_tests()


# ==== unsure chords on the sheet page (docs/plans/2026-12-round3.md 2.2-2.3, CP-B; US-01..US-10)
def rgb_of(css):
    """[r, g, b] of a computed colour "rgb(1, 2, 3)" / "rgba(1, 2, 3, 0.5)"."""
    return [float(x) for x in css[css.index("(") + 1:css.index(")")].split(",")[:3]]


def contrast(a, b):
    """WCAG 2 contrast ratio of two sRGB colours."""
    def lum(c):
        ch = [v / 255 for v in c]
        ch = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in ch]
        return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2]
    hi, lo = sorted([lum(a), lum(b)], reverse=True)
    return (hi + 0.05) / (lo + 0.05)


# the background an element is drawn on: its own and its ancestors' background colours composited (rgba layers too)
EFFBG = """const layers = []; for(let e = arguments[0]; e; e = e.parentElement){
  const m = getComputedStyle(e).backgroundColor.match(/[\\d.]+/g).map(Number); if(m.length < 4) m.push(1);
  if(m[3] > 0) layers.push(m); if(m[3] >= 1) break; }
let c = [255, 255, 255]; for(const l of layers.reverse()) c = c.map((v, i) => v * (1 - l[3]) + l[i] * l[3]); return c;"""


def gray(c):
    """The grey level of a colour (PIL "L": ITU-R 601-2 luma)."""
    return c[0] * 299 / 1000 + c[1] * 587 / 1000 + c[2] * 114 / 1000


def dotted_in_gray(d, el):
    """The dotted underline of el still shows in a greyscale screenshot: the grey crop with the decoration and without it
    (same colour) differ, and the row that differs most holds separate dots (>= 2 runs; a solid line is one). Returns (ok, detail)."""
    import io
    from PIL import Image, ImageChops
    d.execute_script("arguments[0].scrollIntoView({block: 'center'})", el)
    d.execute_async_script("const cb=arguments[0]; requestAnimationFrame(()=>requestAnimationFrame(cb));")
    r = d.execute_script("const r=arguments[0].getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom, devicePixelRatio]", el)
    k = r[4]
    box = (int((r[0] - 2) * k), int(r[1] * k), int((r[2] + 2) * k), int((r[3] + 14) * k))
    shot = lambda: Image.open(io.BytesIO(d.get_screenshot_as_png())).convert("L").crop(box)  # noqa: E731
    a = shot()
    d.execute_script("arguments[0].style.textDecorationLine = 'none'", el)
    d.execute_async_script("const cb=arguments[0]; requestAnimationFrame(()=>requestAnimationFrame(cb));")
    b = shot()
    d.execute_script("arguments[0].style.textDecorationLine = ''", el)
    diff = ImageChops.difference(a, b)
    w, h = diff.size
    px = diff.load()
    rows = [sum(1 for x in range(w) if px[x, y] > 40) for y in range(h)]
    y = max(range(h), key=rows.__getitem__)
    runs, prev = 0, False
    for x in range(w):
        on = px[x, y] > 40
        runs += on and not prev
        prev = on
    return rows[y] > 0 and runs >= 2, f"{runs} dots in the greyscale row {y} of {h}"


def git_base(path):
    """(ref, same): the commit this branch started from (merge-base with main) and whether the page there is the page here
    (after the merge, or before any change: then the comparison is with itself and proves nothing)."""
    import subprocess
    try:
        ref = subprocess.run(["git", "-C", str(ROOT), "merge-base", "HEAD", "main"], capture_output=True, text=True, check=True).stdout.strip()
        same = subprocess.run(["git", "-C", str(ROOT), "diff", "--quiet", ref, "--", path], capture_output=True).returncode == 0
        return ref, same
    except (OSError, subprocess.CalledProcessError):
        return None, False


def strip_conf_strum(tl):
    """An old timeline: no chord confidence, no strum analysis."""
    t = json.loads(json.dumps(tl))
    t.pop("strum_analysis", None)
    if isinstance(t.get("analysis"), dict):
        t["analysis"].pop("chord_confidence", None)
    for s in t.get("sections", []):
        s.pop("strum", None)
        s.pop("strum_user", None)
    for b in t["bars"]:
        b.pop("strum", None)
        for c in b.get("chord_changes") or []:
            c.pop("conf", None)
            c.pop("alt", None)
    return t


def unsure_labels(tl):
    """(chord, time) of every chord the sheet marks: place_chords(with_conf=True) below CHORD_LOW, readable chords only."""
    from autostrum.sheet import is_unsure, parse_chord
    out = []
    for g in place_chords(tl, with_conf=True)["groups"]:
        xs = g["chords"] if g["kind"] == "inst" else [x for r in g["rows"] for x in [c for tk in r["tokens"] for c in tk["chords"]] + r["tail"]]
        out += [(c, round(t, 4)) for c, t, f in xs if is_unsure(f) and parse_chord(c)]
    return sorted(out)


def unsure_sheet_tests():
    import io
    import subprocess
    import tempfile
    from PIL import Image, ImageChops
    from autostrum.sheet import parse_chord
    tmpu = Path(tempfile.mkdtemp(prefix="autostrum_unsure_show_"))
    old = strip_conf_strum(TL)
    bars = old["bars"]
    single = [i for i, b in enumerate(bars) if not b.get("pickup") and len(b["beats"]) == 4 and len(b.get("chord_changes") or []) == 1
              and parse_chord(b["chord_changes"][0]["chord"])]
    two = [i for i, b in enumerate(bars) if not b.get("pickup") and len(b["beats"]) == 4 and len(b.get("chord_changes") or []) == 2
           and b["chord_changes"][1]["at_beat"] == 2 and parse_chord(b["chord_changes"][1]["chord"])]
    if len(single) < 5 or not two:
        check("US-00 the timeline has 5 one-chord bars and a half-bar change to mark", False, (len(single), len(two)))
        return
    ub, db, xb, ib1, ib2 = single[2], single[3], single[4], single[0], single[1]
    hb = two[0]
    conf = json.loads(json.dumps(old))
    conf.setdefault("analysis", {})["chord_confidence"] = 1
    for b in conf["bars"]:
        for c in b.get("chord_changes") or []:
            c["conf"] = 0.9
    other = lambda c: "Bm" if not str(c).startswith("B") else "G"  # noqa: E731
    conf["bars"][ub]["chord_changes"][0].update(conf=0.31, alt=other(conf["bars"][ub]["chord_changes"][0]["chord"]))
    conf["bars"][hb]["chord_changes"][1].update(conf=0.2, alt=other(conf["bars"][hb]["chord_changes"][1]["chord"]))
    X = conf["bars"][db]["chord_changes"][0]["chord"]
    Y = "Am7" if str(X).startswith("E") else "Em7"
    conf["bars"][db]["chord_changes"] = [{"at_beat": 0, "chord": X, "conf": 0.9}, {"at_beat": 3, "chord": Y, "conf": 0.3, "alt": "C"}]
    conf["bars"][xb]["chord_changes"][0].update(conf=0.3, alt='<img src=x onerror="document.body.dataset.pwned=1">')
    conf["bars"][ib1]["chord_changes"][0]["conf"] = "0.2"
    conf["bars"][ib2]["chord_changes"][0]["conf"] = -0.1
    for b in conf["bars"]:
        for c in b.get("chord_changes") or []:
            if c["chord"] == "N":
                c.update(conf=0.1, alt="D")
    want = unsure_labels(conf)
    pconf, pold = tmpu / "conf.timeline.json", tmpu / "old.timeline.json"
    pconf.write_text(json.dumps(conf, ensure_ascii=False), encoding="utf-8")
    pold.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")

    o = webdriver.ChromeOptions()
    o.add_argument("--headless=new")
    o.add_argument("--window-size=1280,900")
    o.add_argument("--allow-file-access-from-files")
    o.set_capability("goog:loggingPrefs", {"browser": "ALL"})
    u = webdriver.Chrome(options=o)
    ujs = u.execute_script

    def fr(n=2):
        u.execute_async_script("const cb=arguments[arguments.length-1]; let n=arguments[0]; (function f(){ if(n--<=0) cb(); else requestAnimationFrame(f); })();", n)

    def open_page(page, tl_file):
        u.get(page.as_uri())
        ujs("document.querySelectorAll('input[type=file]').forEach(e=>e.hidden=false)")
        u.find_element(By.ID, "fileJson").send_keys(str(tl_file))
        u.find_element(By.ID, "fileAudio").send_keys(str(audio))
        for _ in range(80):
            if ujs("return !!TL && audio.readyState >= 1"):
                break
            time.sleep(0.1)
        ujs("document.querySelectorAll('input[type=file]').forEach(e=>e.hidden=true); window.scrollTo(0, 0)")
        fr(3)

    def media(m):
        u.execute_cdp_cmd("Emulation.setEmulatedMedia", {"media": m})
        fr(2)

    def dom_unsure():
        return sorted((c, round(t, 4)) for c, t in ujs("return [...document.querySelectorAll('#sheet .cl.unsure')].map(e => [e.dataset.c, +e.dataset.t])"))

    try:
        open_page(ROOT / "show.html", pconf)
        got = dom_unsure()
        titles = ujs("return [...document.querySelectorAll('#sheet .cl.unsure')].map(e => e.title)")
        check("US-01 sheet: exactly the chords place_chords(with_conf) puts below CHORD_LOW are marked (incl. chord-only rows), with a hint",
              got == want and len(want) >= 3 and all(t.startswith("不太確定（信心 ") for t in titles)
              and "不太確定（信心 31%）" in titles and ujs("return CHORD_LOW") == 0.45, f"{got} vs {want}")
        el = u.find_element(By.CSS_SELECTOR, "#sheet .cl.unsure")
        norm = u.find_element(By.CSS_SELECTOR, "#sheet .cl:not(.unsure)")
        col, bg = rgb_of(ujs("return getComputedStyle(arguments[0]).color", el)), ujs(EFFBG, el)
        ncol = rgb_of(ujs("return getComputedStyle(arguments[0]).color", norm))
        deco = ujs("const s=getComputedStyle(arguments[0]); return [s.textDecorationLine, s.textDecorationStyle]", el)
        cr = contrast(col, bg)
        print(f"  US-02 contrast --unsure {col} on the sheet {[round(v) for v in bg]}: {cr:.2f}:1 (a normal chord {ncol}: {contrast(ncol, bg):.2f}:1)")
        check("US-02 screen: --unsure #8fa3b8 (contrast >= 4.5:1), dimmer than a normal chord also in grey, dotted underline",
              col == [143, 163, 184] and cr >= 4.5 and gray(col) < gray(ncol) and deco == ["underline", "dotted"], f"{cr:.2f} {deco}")
        ok, det = dotted_in_gray(u, el)
        check("US-03 screen: the dotted underline shows in greyscale", ok, det)
        # print: white paper, #6b6b6b + the dotted underline
        media("print")
        pcol, pbg = rgb_of(ujs("return getComputedStyle(arguments[0]).color", el)), ujs(EFFBG, el)
        pdeco = ujs("const s=getComputedStyle(arguments[0]); return [s.textDecorationLine, s.textDecorationStyle]", el)
        pn = rgb_of(ujs("return getComputedStyle(arguments[0]).color", norm))
        pcr = contrast(pcol, pbg)
        print(f"  US-04 print contrast {pcol} on {[round(v) for v in pbg]}: {pcr:.2f}:1")
        ok, det = dotted_in_gray(u, el)
        check("US-04 print: #6b6b6b on white (contrast >= 4.5:1), normal chords black, the dotted underline shows in greyscale",
              pcol == [107, 107, 107] and pbg == [255, 255, 255] and pcr >= 4.5 and pn == [0, 0, 0] and pdeco == ["underline", "dotted"] and ok,
              f"{pcr:.2f} {pdeco} {det}")
        media("")
        check("US-07 bad conf / alt dropped on load, nothing injected", not ujs("return document.querySelectorAll('img').length")
              and not ujs("return document.body.dataset.pwned || null")
              and ujs("return ['conf' in TL.bars[arguments[0]].chord_changes[0], 'conf' in TL.bars[arguments[1]].chord_changes[0],"
                      " 'alt' in TL.bars[arguments[2]].chord_changes[0]]", ib1, ib2, xb) == [False, False, False])
        # projection (every view, every slide): never marked
        u.find_element(By.ID, "projBtn").click()
        fr(2)
        res = {}
        for v in ("audience", "band", "practice"):
            res[v] = ujs("""setView(arguments[0]); let n = 0, cl = 0, bad = [];
                const ref = document.createElement('span'); ref.style.color = 'var(--pch)'; document.querySelector('#proj').append(ref);
                const pch = getComputedStyle(ref).color; ref.remove();
                for(let i = 0; i < SLIDES.length; i++){ gotoSlide(i, false);
                  n += document.querySelectorAll('#proj .unsure, #proj [title^="不太確定"]').length;
                  document.querySelectorAll('#pSlide .cl, #pSlide .pchords span').forEach(e => { cl++; const s = getComputedStyle(e);
                    if(s.textDecorationLine !== 'none' || s.color !== pch) bad.push(e.textContent); }); }
                return [n, cl, bad.length];""", v)
        check("US-05 放映模式 (會眾 / 樂團 / 練習, every slide): no unsure mark, the chords keep the projection colour, no underline",
              all(r[0] == 0 and r[2] == 0 for r in res.values()) and res["band"][1] > 0 and res["practice"][1] > 0 and res["audience"][1] == 0, str(res))
        ujs("setView('audience')")
        u.find_element(By.ID, "pExit").click()
        fr(2)
        # 簡化和弦: the sheet of the simplified bars marks what place_chords marks on them; the dropped chord leaves no mark
        u.find_element(By.ID, "simpleBtn").click()
        fr(2)
        sbars = ujs("return curBars()")
        swant = unsure_labels(dict(conf, bars=sbars))
        sgot = dom_unsure()
        t_ub, t_db3 = round(bars[ub]["beats"][0], 4), round(bars[db]["beats"][3], 4)
        check("US-06 簡化和弦: marks == place_chords on the simplified bars; the simplified chord of an unsure one stays marked, a dropped one leaves none",
              sgot == swant and any(t == t_ub for _, t in sgot) and not any(t == t_db3 for _, t in sgot) and sbars[db]["chord_changes"][0].get("conf") == 0.9,
              f"{sgot} vs {swant}")
        u.find_element(By.ID, "simpleBtn").click()
        fr(2)
        u.set_window_size(1280, 900)
        ujs("document.querySelector('#sheet .cl.unsure').scrollIntoView({block: 'center'})")
        fr(2)
        u.save_screenshot(str(shots / f"{prefix}_unsure_leadsheet_1280x900.png"))
        (shots / f"{prefix}_unsure_print.pdf").write_bytes(base64.b64decode(u.print_page()))
        errs = [x for x in u.get_log("browser") if x["level"] == "SEVERE"]
        check("US-09 unsure chords: no severe console errors", not errs, str(errs)[:300])
        # CP-B (1): an old timeline (no conf, no strum) looks exactly like main: screen, print, mobile
        ref, same = git_base("show.html")
        if ref is None:
            print("  US-10 skipped: no git (the page of main is not available)")
        else:
            # both pages side by side in one folder (Chrome may rasterise a page at another path a little differently)
            cmp_dir = tmpu / "cmp"
            cmp_dir.mkdir()
            (cmp_dir / "main.html").write_bytes(subprocess.run(["git", "-C", str(ROOT), "show", f"{ref}:show.html"], capture_output=True, check=True).stdout)
            shutil.copyfile(ROOT / "show.html", cmp_dir / "branch.html")

            def grab():   # the same pixels twice in a row: Chrome may still be rasterising (e.g. right after a resize)
                prev = None
                for _ in range(15):
                    im = Image.open(io.BytesIO(u.get_screenshot_as_png())).convert("RGB")
                    if prev is not None and prev.size == im.size and ImageChops.difference(prev, im).getbbox() is None:
                        return im
                    prev = im
                    time.sleep(0.2)
                return im

            def shots_of(page):
                u.set_window_size(1280, 900)
                open_page(page, pold)
                time.sleep(2.2)   # no toast left
                out = [grab()]
                ujs("window.scrollTo(0, 600)")
                fr(2)
                out.append(grab())
                media("print")
                ujs("window.scrollTo(0, 0)")
                fr(2)
                out.append(grab())
                media("")
                u.set_window_size(390, 844)
                time.sleep(0.3)
                ujs("window.scrollTo(0, 0)")
                fr(3)
                out.append(grab())
                u.set_window_size(1280, 900)
                return out
            # headless Chrome sometimes anti-aliases a rounded corner differently from one load to the next (the same page too):
            # a view passes when some render of main and some render of this branch are pixel-identical (up to 3 each)
            ra, rb = [shots_of(cmp_dir / "main.html")], [shots_of(cmp_dir / "branch.html")]

            def same_view(i):
                return any(x[i].size == y[i].size and ImageChops.difference(x[i], y[i]).getbbox() is None for x in ra for y in rb)
            while not all(same_view(i) for i in range(len(ra[0]))) and len(ra) < 3:
                ra.append(shots_of(cmp_dir / "main.html"))
                rb.append(shots_of(cmp_dir / "branch.html"))
            a, b = ra[0], rb[0]
            diffs = [None if same_view(i) else ImageChops.difference(a[i], b[i]).getbbox() if a[i].size == b[i].size else "size" for i in range(len(a))]
            print(f"  US-10 renders per page: {len(ra)}")
            for i, y in enumerate(b):
                y.save(shots / f"{prefix}_unsure_old_{i}.png")
            check(f"US-10 an old timeline (no conf, no strum): pixel-identical to main ({ref[:8]}{' = this page: compared with itself' if same else ''}): sheet, scrolled, print, mobile",
                  diffs == [None, None, None, None], str(diffs))
    finally:
        u.quit()
        shutil.rmtree(tmpu, ignore_errors=True)


unsure_sheet_tests()

print(f"\n{len(fails)} failure(s)" if fails else "\nALL PASS")
sys.exit(1 if fails else 0)
