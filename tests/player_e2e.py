"""Headless-Chrome end-to-end test of player.html (pip install selenium).

    python tests/player_e2e.py tests/data/test_song.wav tests/out/test_song.timeline.json [shot_dir]

Checks: loading, beat-exact strum highlight, karaoke word state, chord display,
transpose/capo, chord editing, .mst export parity with the Python exporter, A-B loop,
real playback progress; saves desktop + mobile screenshots.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from selenium import webdriver
from selenium.webdriver.common.by import By

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from autostrum.export import build_mst  # noqa: E402

audio, tl_path = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
shots = Path(sys.argv[3]) if len(sys.argv) > 3 else ROOT / "tests" / "out"
TL = json.loads(tl_path.read_text(encoding="utf-8"))

opt = webdriver.ChromeOptions()
opt.add_argument("--headless=new")
opt.add_argument("--autoplay-policy=no-user-gesture-required")
opt.add_argument("--window-size=1280,1000")
opt.add_argument("--allow-file-access-from-files")
drv = webdriver.Chrome(options=opt)
fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail else ""))
    if not cond:
        fails.append(name)


def js(code, *a):
    return drv.execute_script(code, *a)


def at(t):
    """Seek (paused) and let two animation frames render."""
    js("audio.pause(); audio.currentTime = arguments[0];", t)
    drv.execute_async_script("const cb=arguments[0]; requestAnimationFrame(()=>requestAnimationFrame(cb));")


try:
    drv.get((ROOT / "player.html").as_uri())
    js("document.querySelectorAll('input[type=file]').forEach(e=>e.hidden=false)")
    drv.find_element(By.ID, "fileAudio").send_keys(str(audio))
    drv.find_element(By.ID, "fileJson").send_keys(str(tl_path))
    for _ in range(50):
        if js("return !!TL && audio.readyState >= 1"):
            break
        time.sleep(0.1)
    check("loads audio + timeline", js("return document.querySelector('#welcome').style.display") == "none")
    
    # ---- strum highlight lands exactly on detected beats
    bars = [b for b in TL["bars"] if not b.get("pickup")]
    b = bars[5]
    t_beat = b["beats"][1]  # beat 2 -> slot 2 ("D" in D-DU-UDU)
    at(t_beat - 0.012)
    before = js("return [...document.querySelectorAll('#lane .slot')].findIndex(e=>e.classList.contains('hit'))")
    at(t_beat + 0.004)
    after = js("return [...document.querySelectorAll('#lane .slot')].findIndex(e=>e.classList.contains('hit'))")
    pat = js("return S.pattern")
    exp_slot = 2  # 2 slots per beat
    check("strum slot lights exactly at beat time", after == exp_slot and before != exp_slot,
          f"pattern {pat}: before={before} after={after}")
    # off-beat slot = linear interpolation between real beats
    t_and = (b["beats"][2] + b["beats"][3]) / 2
    at(t_and + 0.004)
    check("off-beat slot at interpolated time", js(
        "return [...document.querySelectorAll('#lane .slot')].findIndex(e=>e.classList.contains('hit'))") == 5)

    # ---- karaoke word state
    line = TL["lyrics"][2]
    w3 = line["words"][3]
    at(w3["start"] + 0.01)
    ps = js("return [...document.querySelectorAll('#lyCur .w')].map(e=>+getComputedStyle(e).getPropertyValue('--p'))")
    txt = js("return document.querySelector('#lyCur').textContent")
    check("current line shown", txt == line["line"], txt)
    check("words before are sung, current word wiping, later unsung",
          all(p == 1 for p in ps[:3]) and 0 < ps[3] < 0.5 and all(p == 0 for p in ps[4:]), str(ps))
    check("next line preview", js("return document.querySelector('#lyNext').textContent") == TL["lyrics"][3]["line"])

    # ---- chord display + lead
    b1 = bars[0]
    js("S.lead = 0")
    at(b1["start"] + 0.3)
    c0 = js("return document.querySelector('#chordName').textContent")
    check("current chord shown", c0 == b1["chord"], c0)
    check("chord diagram rendered", js("return !!document.querySelector('#diagram svg')"))
    nxt = bars[1]["chord_changes"][0]["chord"]
    js("S.lead = 400")
    at(bars[1]["start"] - 0.3)
    check("chord lead switches early", js("return document.querySelector('#chordName').textContent") == nxt)
    js("S.lead = 0")

    # ---- transpose / capo
    at(b1["start"] + 0.3)
    js("document.querySelector('#tUp').click(); document.querySelector('#tUp').click();")
    at(b1["start"] + 0.31)
    tr = js("return document.querySelector('#chordName').textContent")
    check("transpose +2 changes display", tr == js("return transposeChord(arguments[0], 2, curKey())", b1["chord"]), tr)
    js("const c=document.querySelector('#capo'); c.value='2'; c.dispatchEvent(new Event('change'));")
    at(b1["start"] + 0.32)
    cap = js("return [document.querySelector('#chordName').textContent, document.querySelector('#chordSub').textContent]")
    check("capo 2 shows shape of original chord", cap[0] == b1["chord"] and tr in cap[1], str(cap))
    js("S.transpose=0; S.capo=0; updateTransposeUI();")

    # ---- every chord in the song has a diagram
    missing = js("return [...new Set(D.events.map(e=>e.chord))].filter(c=>parseChord(c) && !shapeFor(c))")
    check("diagram for every detected chord", not missing, str(missing))

    # ---- .mst parity with Python exporter (before editing)
    mst_js = js("return buildMst()")
    check(".mst export identical to Python build_mst", mst_js == build_mst(TL),
          "" if mst_js == build_mst(TL) else "\n" + mst_js)

    # ---- edit a bar, export, compare
    js("document.querySelector('#editBtn').click()")
    drv.find_elements(By.CSS_SELECTOR, ".bar")[4].click()
    inp = drv.find_element(By.ID, "edInput")
    inp.clear()
    inp.send_keys("Em7 A7")
    drv.find_element(By.ID, "edOk").click()
    ch = js("return TL.bars[4].chord_changes")
    check("edit applies half-bar chords", [c["chord"] for c in ch] == ["Em7", "A7"] and ch[1]["at_beat"] == 2, str(ch))
    edited = json.loads(js("return JSON.stringify(TL)"))
    mst_js = js("return buildMst()")
    check("edited .mst matches Python exporter on edited timeline", mst_js == build_mst(edited))
    check("edited timeline marked", edited.get("edited") is True)
    js("document.querySelector('#editBtn').click()")
    js("window.scrollTo(0, 0)")  # selenium's click scrolled the bar into view

    # ---- A-B loop by section
    secs = TL["sections"]
    js("document.querySelector('#loopA').value='1'; document.querySelector('#loopB').value='1';"
       "document.querySelector('#loopBtn').click();")
    lp = js("return D.loop")
    check("A-B loop set from section", abs(lp["a"] - secs[1]["start"]) < 1e-6 and abs(lp["b"] - secs[1]["end"]) < 1e-6, str(lp))
    js("audio.currentTime = arguments[0]; audio.play();", lp["b"] - 0.3)
    time.sleep(1.2)
    t_now = js("return audio.currentTime")
    check("loop wraps to A", lp["a"] <= t_now < lp["a"] + 1.5, f"t={t_now:.2f}")
    js("document.querySelector('#loopBtn').click(); audio.pause();")

    # ---- real playback + speed
    js("audio.currentTime = 6; audio.playbackRate = 0.5; audio.play();")
    time.sleep(2.0)
    t1 = js("return audio.currentTime")
    check("plays at 0.5x with preservesPitch", 6.6 < t1 < 7.6 and js("return audio.preservesPitch") is True, f"t={t1:.2f}")
    js("audio.playbackRate = 1;")
    time.sleep(0.6)
    js("audio.pause()")

    # ---- synth guitar schedules strums
    js("document.querySelector('#synthBtn').click(); audio.currentTime = 10; audio.play();")
    time.sleep(1.5)
    js("audio.pause()")
    check("synth scheduler advanced", js("return synthIdx") > 0 and js("return S.synth") is True)
    js("document.querySelector('#synthBtn').click();")

    check("playback never scrolls the page (chart scrolls itself)", js("return window.scrollY") == 0,
          str(js("return window.scrollY")))
    # ---- next-chord countdown counts real beats
    half = next((x for x in bars if len(x["chord_changes"]) == 2), None)
    if half:
        at(half["beats"][1] + 0.01)
        check("next chord countdown", js("return document.querySelector('#nextIn').textContent") == "1 拍後",
              js("return document.querySelector('#nextIn').textContent"))

    # ---- irregular bars (beats != time signature): lane shows the real beats, labelled
    ts = TL.get("time_signature", 4)
    k = next(i for i in range(10, len(TL["bars"]) - 1)
             if len(TL["bars"][i]["beats"]) == ts and len(TL["bars"][i + 1]["beats"]) == ts)
    js("""const k = arguments[0], a = TL.bars[k], b = TL.bars[k + 1]; window._bk = JSON.stringify(TL.bars);
          b.beats = a.beats.slice(2).concat(b.beats); b.start = b.beats[0]; b.irregular = true;
          a.beats = a.beats.slice(0, 2); a.end = b.start; a.irregular = true;
          rebuildEvents(); rebuildStrums();""", k)
    a, b2 = js("return [TL.bars[arguments[0]], TL.bars[arguments[0] + 1]]", k)
    lane_js = ("const s = [...document.querySelectorAll('#lane .slot')];"
               "return [s.length, s.filter(e => !e.classList.contains('ghost')).length,"
               " s.findIndex(e => e.classList.contains('hit')), document.querySelector('#bpmLabel').textContent,"
               " document.querySelector('#lane').style.outline,"
               " parseFloat(document.querySelector('#cursor').style.left.replace('calc(', ''))]")
    at(a["beats"][1] + 0.004)
    short = js(lane_js)
    at((a["beats"][1] + a["end"]) / 2)
    cur = js(lane_js)[5]
    at(b2["beats"][4] + 0.004)
    long_ = js(lane_js)
    at(bars[5]["beats"][1] + 0.004)
    normal = js(lane_js)
    check("irregular 2-beat bar: 4 strum slots on the full-bar grid, beat 2 lights, labelled",
          short[:3] == [2 * ts, 4, 2] and "不規則：本小節 2 拍" in short[3] and "dashed" in short[4], str(short))
    check("irregular 2-beat bar: cursor moves over its 2 beats only", abs(cur - 100 * 1.5 / ts) < 0.05, str(cur))
    check("irregular 6-beat bar: 12 strum slots, beat 5 lights, labelled",
          long_[:3] == [12, 12, 8] and "不規則：本小節 6 拍" in long_[3], str(long_))
    check("regular bar: no beat-count label, no outline", "拍" not in normal[3] and "dashed" not in normal[4]
          and normal[:2] == [2 * ts, 2 * ts], str(normal))
    js("TL.bars = JSON.parse(window._bk); rebuildEvents(); rebuildStrums();")

    # ---- screenshots
    at(bars[8]["beats"][1] + 0.01)
    shots.mkdir(parents=True, exist_ok=True)
    drv.save_screenshot(str(shots / "player_desktop.png"))
    drv.set_window_size(390, 844)
    time.sleep(0.3)
    at(bars[8]["beats"][1] + 0.02)
    drv.save_screenshot(str(shots / "player_mobile.png"))
    errs = [l for l in drv.get_log("browser") if l["level"] == "SEVERE"] if hasattr(drv, "get_log") else []
    check("no severe console errors", not errs, str(errs)[:300])
finally:
    drv.quit()

print(f"\n{len(fails)} failure(s)" if fails else "\nALL PASS")
sys.exit(1 if fails else 0)
