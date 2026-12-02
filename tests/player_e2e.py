"""Headless-Chrome end-to-end test of player.html (pip install selenium).

    python tests/player_e2e.py tests/data/test_song.wav tests/out/test_song.timeline.json [shot_dir]

Checks: loading, beat-exact strum highlight, karaoke word state, chord display,
transpose/capo, chord editing, .mst export parity with the Python exporter, A-B loop,
real playback progress; saves desktop + mobile screenshots.

Strum UI (docs/plans/2026-12-strum-ui-design.md section 6.1, P-01..P-32): run it with the strum fixture
    python tests/player_e2e.py tests/data/test_song.wav tests/data/strum_fixture.timeline.json
With an old timeline (no strum_analysis) only P-24 "old timelines behave as before" applies.
"""
from __future__ import annotations

import copy
import json
import shutil
import sys
import time
from pathlib import Path

from selenium import webdriver
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from autostrum import grid as G  # noqa: E402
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

    # ---- strum ui (docs/plans/2026-12-strum-ui-design.md 6.1)
    HAS_STRUM = "strum_analysis" in TL
    tmpd = shots / "_strum_ui"
    tmpd.mkdir(parents=True, exist_ok=True)
    _n = [0]

    def write_tl(obj):
        _n[0] += 1
        p = tmpd / f"t{_n[0]}.timeline.json"
        p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        return p

    def load(path, fresh=False, clear=False):
        if fresh:
            if clear:
                js("localStorage.clear()")
            drv.get((ROOT / "player.html").as_uri())
        js("document.querySelectorAll('input[type=file]').forEach(e=>e.hidden=false); TL = null;")
        if fresh:
            drv.find_element(By.ID, "fileAudio").send_keys(str(audio))
        drv.find_element(By.ID, "fileJson").send_keys(str(path))
        for _ in range(80):
            if js("return !!TL && audio.readyState >= 1"):
                break
            time.sleep(0.1)
        js("document.querySelectorAll('input[type=file]').forEach(e=>e.hidden=true)")

    def viewport(w, h, mobile=False):
        drv.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {"width": w, "height": h, "deviceScaleFactor": 1, "mobile": mobile})
        time.sleep(0.3)

    ST = """const q = s => document.querySelector(s), vis = e => !!e && e.getClientRects().length > 0;
      const sl = [...document.querySelectorAll('#lane .slot')];
      return {n: sl.length, cls: sl.map(e => e.className), g: sl.map(e => (e.querySelector('.g') || e).textContent),
        bn: sl.map(e => e.querySelector('.bn').textContent), hit: sl.map((e, i) => e.classList.contains('hit') ? i : -1).filter(i => i >= 0),
        rows: document.querySelectorAll('#lane .laneRow').length, bar: D.laneBar, pat: q('#patLabel').textContent,
        chip: vis(q('#srcChip')) ? q('#srcChip').textContent : null, tag: vis(q('#gridTag')) ? q('#gridTag').textContent : null,
        note: vis(q('#strumNote')) ? q('#strumNote').textContent : null, mode: S.strumMode, eff: strumMode(),
        btns: [...document.querySelectorAll('#strumNote button')].map(b => b.textContent), pattern: S.pattern}"""

    def st_at(t):
        at(t)
        return js(ST)

    def note_btn(label):
        js("[...document.querySelectorAll('#strumNote button')].find(b => b.textContent === arguments[0]).click()", label)

    def mode_btn(m):
        js("document.querySelector('#strumMode [data-mode=' + arguments[0] + ']').click()", m)

    def press(k):
        ActionChains(drv).send_keys(k).perform()
        time.sleep(0.05)

    def fx_sections(tl):
        return {s["name"]: i for i, s in enumerate(tl["sections"])}, G.section_bars(tl["sections"], tl["bars"])

    def strip_strum(tl):
        t = copy.deepcopy(tl)
        t.pop("strum_analysis", None)
        for s in t.get("sections", []):
            s.pop("strum", None)
            s.pop("strum_user", None)
        for b in t["bars"]:
            b.pop("strum", None)
        return t

    def lit_now():
        return js("return [...document.querySelectorAll('#lane .slot')].map((e, i) => e.classList.contains('hit') ? i : -1).filter(i => i >= 0)")

    def old_behaviour(path, label):
        """P-24: a timeline without strum analysis looks and behaves exactly as before."""
        load(path, fresh=True, clear=True)
        old = json.loads(Path(path).read_text(encoding="utf-8"))
        bars_ = [b for b in old["bars"] if not b.get("pickup")]
        at(bars_[3]["beats"][1] + 0.05)
        hidden = js("const vis = e => !!e && e.getClientRects().length > 0; return ['#strumMode', '#srcChip', '#gridTag', '#strumEdit', '#strumNote', '#strumInfo']"
                    ".filter(s => vis(document.querySelector(s)))")
        s = js(ST)
        check(f"P-24 old timeline ({label}): no strum ui, 8 slots, '刷法 <S.pattern>' in the head row",
              not hidden and s["n"] == 8 and s["pat"] == f"刷法 {s['pattern']}" and s["rows"] == 1
              and js("return document.querySelector('#patLabel').parentNode.id") == "strumHead"
              and js("return document.querySelector('#lane').className") == ""
              and js("return document.querySelector('#strum').classList.contains('sx')") is False
              and js("return document.querySelector('#patSel').previousElementSibling.textContent") == "刷法", f"{hidden} {s}")
        pat, bad = s["pattern"], []
        for b in bars_[2:6]:   # every beat / off-beat lights the slot the old player lit, at the same time
            off, n = b.get("beat_offset", 0) or 0, len(b["beats"])
            for i in range(n):
                t1 = b["beats"][i + 1] if i + 1 < n else b["end"]
                for k, t in ((2 * i, b["beats"][i]), (2 * i + 1, (b["beats"][i] + t1) / 2)):
                    want = [k + 2 * off] if pat[(k + 2 * off) % len(pat)] != "-" else []
                    at(t + 0.004)
                    got = lit_now()
                    at(t - 0.012)
                    early = lit_now()
                    if got != want or (want and want[0] in early):
                        bad.append((b["start"], k, want, got, early))
        check(f"P-24 old timeline ({label}): slots light at the same beats/times as before", not bad, str(bad[:3]))
        js("window.__dl = null; download = (n, t) => { window.__dl = t; }")
        js("document.querySelector('#expJson').click()")
        out = json.loads(js("return window.__dl"))
        check(f"P-24 old timeline ({label}): exported JSON gains no strum fields", "strum_analysis" not in out
              and not any("strum_user" in x or "strum" in x for x in out.get("sections", []))
              and not any("strum" in b for b in out["bars"]) and set(out) <= set(old) | {"sections", "edited"}, str(set(out) - set(old)))

    if not HAS_STRUM:
        print("  (strum ui: old timeline -> only P-24; run with tests/data/strum_fixture.timeline.json for P-01..P-32)")
        old_behaviour(tl_path, tl_path.name)
    else:
        drv.set_window_size(1280, 1000)
        FX = TL
        SEC, SB = fx_sections(FX)
        verse, pre, cho, bri, outro, intro = (SB[SEC[k]] for k in ("Verse", "Pre-Chorus", "Chorus", "Bridge", "Outro", "Intro"))
        fb = FX["bars"]
        tb = lambda bi, beat=1, d=0.05: fb[bi]["beats"][beat] + d  # noqa: E731
        load(tl_path, fresh=True, clear=True)
        # P-01
        r = js("const m = document.querySelector('#strumMode'), b = [...m.querySelectorAll('button')];"
               "return [m.getClientRects().length > 0, b.length, b[0].classList.contains('on'), b[0].getAttribute('aria-checked'), S.strumMode]")
        check("P-01 default state: three mode buttons, 段落 selected", r == [True, 3, True, "true", "section"], str(r))
        # P-02
        s = st_at(tb(verse[1]))
        check("P-02 section mode, 8 grid, high confidence (Verse)", s["n"] == 8 and s["pat"] == "刷法 D-DU-UDU" and "自動" in (s["chip"] or "")
              and s["note"] is None, str(s))
        # P-03
        s = st_at(tb(pre[1]))
        check("P-03 section mode, 16 grid, medium confidence (Pre-Chorus)", s["n"] == 16 and "mute" in s["cls"][4].split() and s["g"][4] == "✕"
              and s["bn"] == ["1", "e", "&", "a", "2", "e", "&", "a", "3", "e", "&", "a", "4", "e", "&", "a"] and "16分" in s["tag"]
              and "推測" in s["chip"] and s["note"] == "推測的刷法，僅供參考。", str(s))
        drv.save_screenshot(str(shots / "player_strum_16_desktop.png"))
        # P-04
        b = fb[pre[1]]
        ts7 = float(G.bar_slots(b, 16, 4, 0.5)[7])
        at(ts7 - 0.005)
        before = lit_now()
        at(ts7 + 0.005)
        after = lit_now()
        check("P-04 16-grid slot lights at its grid time ±5 ms", 7 not in before and after == [7], f"{before} {after}")
        # P-05
        s = st_at(tb(cho[1]))
        check("P-05 user override wins (Chorus)", s["n"] == 8 and s["pat"] == "刷法 D-DU-UDU" and "你改的" in s["chip"] and "還原自動" in s["btns"], str(s))
        # P-06
        note_btn("還原自動")
        s = st_at(tb(cho[1]) + 0.001)
        check("P-06 還原自動 -> triplets", js("return TL.sections[arguments[0]].strum_user === undefined && TL.edited === true", SEC["Chorus"])
              and s["n"] == 12 and s["bn"][:6] == ["1", "&", "a", "2", "&", "a"] and "三連音" in s["tag"] and "自動" in s["chip"], str(s))
        # P-07
        b = fb[cho[1]]
        ts5 = float(G.bar_slots(b, 12, 4)[5])
        at(ts5 - 0.005)
        before = lit_now()
        at(ts5 + 0.005)
        after = lit_now()
        check("P-07 triplet slot lights at its grid time ±5 ms", 5 not in before and after == [5], f"{before} {after}")
        jsg = js("return TL.bars.map(b => [8, 12, 16].map(g => [0.5, 0.6].map(s => barSlots(b, g, strumTs(TL), s))))")
        worst = 0.0
        for bi, bar in enumerate(fb):
            for gi, g in enumerate((8, 12, 16)):
                for si, sw in enumerate((0.5, 0.6)):
                    py = G.bar_slots(bar, g, 4, sw)
                    jv = jsg[bi][gi][si]
                    if len(jv) != len(py):
                        worst = 1e9
                        continue
                    for a, c in zip(jv, py):
                        worst = max(worst, 0.0 if (a is None and c != c) else 1e9 if (a is None) != (c != c) else abs(a - c))
        check("P-07 JS barSlots() == grid.bar_slots() for every bar, grid and swing", worst < 0.0005, f"max diff {worst}")
        # P-08
        s = st_at(tb(bri[1]))
        check("P-08 arpeggio section falls back to the default", s["n"] == 8 and s["pat"] == f"刷法 {s['pattern']}" and "預設" in s["chip"]
              and "分解和弦" in (s["note"] or ""), str(s))
        # P-09
        s = st_at(tb(outro[0]))
        ok9 = s["pat"] == f"刷法 {s['pattern']}" and "D---D---" in (s["note"] or "") and "信心不足" in s["note"] and "用偵測到的" in s["btns"]
        note_btn("用偵測到的")
        s = st_at(tb(outro[0]) + 0.001)
        check("P-09 low confidence: shows the guess, 用偵測到的 -> strum_user",
              ok9 and js("return TL.sections[arguments[0]].strum_user", SEC["Outro"]) == {"pattern": "D---D---", "grid": 8} and "你改的" in s["chip"], str(s))
        # P-10
        s = st_at(tb(intro[0]))
        check("P-10 section without analysable bars", s["pat"] == f"刷法 {s['pattern']}" and "沒有可以分析的完整小節" in (s["note"] or ""), str(s))
        # P-11
        js("const p = document.querySelector('#patSel'); p.value = 'DUDUDUDU'; p.dispatchEvent(new Event('change'))")
        sb_, sv_ = st_at(tb(bri[1])), st_at(tb(verse[1]))
        check("P-11 fallback uses the current default pattern", sb_["pat"] == "刷法 DUDUDUDU" and sv_["pat"] == "刷法 D-DU-UDU", f"{sb_['pat']} {sv_['pat']}")
        js("const p = document.querySelector('#patSel'); p.value = 'D-DU-UDU'; p.dispatchEvent(new Event('change'))")
        # P-32
        s_last, s_next = st_at(tb(verse[-1])), st_at(tb(pre[0]))
        check("P-32 last bar of a section previews the next one", "下一段 Pre-Chorus" in (s_last["note"] or "") and "D-DUX-DUD-DUX-DU" in s_last["note"]
              and "下一段" not in (s_next["note"] or ""), f"{s_last['note']} | {s_next['note']}")
        # P-12
        mode_btn("bars")
        s = st_at(tb(verse[1]))
        evs = fb[verse[1]]["strum"]["events"]
        want = ["·"] * 8
        for e in evs:
            want[e["slot"]] = {"D": "↓", "U": "↑"}[e["dir"]]
        check("P-12 實際刷點 shows the detected strokes", s["mode"] == "bars" and s["g"] == want and "實際刷點" in s["chip"], str(s))
        # P-13 (every fixture event is ~12 ms after its grid time)
        b = fb[verse[1]]
        e = next(x for x in b["strum"]["events"] if x["slot"] == 2)
        tg = float(G.bar_slots(b, 8, 4)[2])
        at(e["t"] - 0.005)
        l1 = lit_now()
        at(e["t"] + 0.005)
        l2 = lit_now()
        at(tg + 0.005)
        l3 = lit_now()
        check("P-13 detected stroke lights at its own time ±5 ms, not at the grid time", e["t"] - tg > 0.010 and 2 not in l1 and 2 in l2 and 2 not in l3,
              f"dt={e['t'] - tg:.4f} {l1} {l2} {l3}")
        # P-14
        s = st_at(tb(pre[1]))
        mutes = [x["slot"] for x in fb[pre[1]]["strum"]["events"] if x["kind"] == "mute"]
        s2 = st_at(tb(bri[1]))
        pl = [x["slot"] for x in fb[bri[1]]["strum"]["events"] if x["kind"] == "pluck"]
        check("P-14 mute / pluck strokes", mutes and all("mute" in s["cls"][k].split() for k in mutes)
              and pl and all("pluck" in s2["cls"][k].split() and s2["g"][k] == "◦" for k in pl), f"{s['cls']} {s2['cls']}")
        drv.save_screenshot(str(shots / "player_strum_bars_desktop.png"))
        # P-15
        mode_btn("fixed")
        sp, sc = st_at(tb(pre[1])), st_at(tb(cho[1]))
        check("P-15 固定: 8 slots, default pattern, 改這段 still there", sp["mode"] == "fixed" and sp["n"] == 8 and sc["n"] == 8
              and sp["pat"] == f"刷法 {sp['pattern']}" and sc["pat"] == sp["pat"]
              and js("return document.querySelector('#strumEdit').getClientRects().length > 0"), f"{sp} {sc}")
        # P-16
        load(tl_path, fresh=True)
        m1 = js("return [S.strumMode, JSON.parse(localStorage.getItem('autostrum.settings')).strumMode]")
        js("const s = JSON.parse(localStorage.getItem('autostrum.settings')); s.strumMode = '<b>x'; localStorage.setItem('autostrum.settings', JSON.stringify(s))")
        load(tl_path, fresh=True)
        m2 = js("return [S.strumMode, document.querySelector('#strumMode [data-mode=section]').classList.contains('on')]")
        check("P-16 mode is remembered; an invalid stored value means 段落", m1 == ["fixed", "fixed"] and m2 == ["section", True], f"{m1} {m2}")
        # P-20
        from autostrum import strum_presets as SP
        lib = js("return STRUM_LIB")
        py_lib = [{"pattern": p.pattern, "grid": p.grid, "beats": p.ts, "name": p.name} for p in SP.PRESETS]
        pres = [tuple(x) for x in js("return PRESETS.map(([p, l]) => [p, l.split('　').slice(1).join('　')])")]
        check("P-20 STRUM_LIB == autostrum/strum_presets.py PRESETS (order, pattern, grid, beats, name); control-bar presets == PLAYER_PRESETS",
              lib == py_lib and pres == [tuple(x) for x in SP.PLAYER_PRESETS] and not SP.validate()
              and all(any(x["pattern"] == p and x["grid"] == 8 and x["name"] == n for x in lib) for p, n in pres),
              f"{len(lib)} vs {len(py_lib)}; first diff {next(((a, b) for a, b in zip(lib, py_lib) if a != b), None)}; {pres}")
        # P-17
        fx2 = copy.deepcopy(FX)
        fx2["sections"][SEC["Bridge"]].update(name="Verse", label="Verse 2")
        p17 = write_tl(fx2)
        load(p17)
        at(tb(verse[1]))
        js("document.querySelector('#strumEdit').click()")
        d = js("return [document.querySelector('#strumDlg').open, document.querySelector('#sdSec').value, document.querySelector('#sdSame').getClientRects().length > 0,"
               " document.querySelector('#sdSameChk').checked, document.querySelector('#sdSameTxt').textContent, document.activeElement.id]")
        js("document.querySelector('#strumDlg input[name=sdGrid][value=\"16\"]').click()")
        js("const l = document.querySelector('#sdLib'); l.selectedIndex = 0; l.dispatchEvent(new Event('change'))")
        p16 = js("return STRUM_LIB.find(x => x.grid === 16 && x.beats === 4).pattern")
        ok17 = js("return document.querySelector('#sdPat').value") == p16
        drv.save_screenshot(str(shots / "player_strum_dialog_desktop.png"))
        js("document.querySelector('#sdOk').click()")
        toast17 = js("return document.querySelector('#toast').textContent")
        s = st_at(tb(verse[1]) + 0.001)
        su = js("return [TL.sections[arguments[0]].strum_user, TL.sections[arguments[1]].strum_user, document.querySelector('#strumDlg').open]", SEC["Verse"], SEC["Bridge"])
        check("P-17 dialog: library pattern applied to both 'Verse' sections", d[:4] == [True, str(SEC["Verse"]), True, True] and "1 個「Verse」" in d[4]
              and d[5] == "sdLib" and ok17 and su[0] == su[1] == {"pattern": p16, "grid": 16} and su[2] is False and s["n"] == 16
              and "2 個段落" in toast17 and "你改的" in s["chip"], f"{d} {su} {toast17} n={s['n']}")
        # P-18
        before = js("return JSON.stringify(TL.sections)")
        js("document.querySelector('#strumEdit').click()")
        js("document.querySelector('#strumDlg input[name=sdGrid][value=\"8\"]').click()")
        inp = drv.find_element(By.ID, "sdPat")
        inp.clear()
        inp.send_keys("d-du xudu")
        a18 = js("return [document.querySelector('#sdPat').value, document.querySelectorAll('#sdPrev .slot').length, document.querySelector('#sdLib').value]")
        inp.clear()
        inp.send_keys("D-Q")
        b18 = js("return [document.querySelector('#sdOk').disabled, document.querySelector('#sdMsg').hidden, document.querySelector('#sdMsg').textContent]")
        inp.clear()
        inp.send_keys("D-DU")
        c18 = js("return [document.querySelector('#sdOk').disabled, document.querySelector('#sdMsg').hidden, document.querySelector('#sdMsg').textContent]")
        js("document.querySelector('#sdCancel').click()")
        check("P-18 dialog: custom input is normalised and validated, 取消 changes nothing",
              a18[:2] == ["D-DUXUDU", 8] and a18[2] != "__custom" and b18[0] is True and b18[1] is False and "D U X B -" in b18[2]
              and c18[0] is False and c18[1] is False and "循環套用" in c18[2] and js("return JSON.stringify(TL.sections)") == before
              and not js("return document.querySelector('#strumDlg').open"), f"{a18} {b18} {c18}")
        # P-19
        js("window.__dl = null; download = (n, t) => { window.__dl = t; }")
        js("document.querySelector('#expJson').click()")
        out = json.loads(js("return window.__dl"))
        same = all(out["sections"][i].get("strum") == fx2["sections"][i].get("strum") for i in range(len(fx2["sections"]))) \
            and all(out["bars"][i].get("strum") == fx2["bars"][i].get("strum") for i in range(len(fx2["bars"]))) \
            and out.get("strum_analysis") == fx2["strum_analysis"]
        p19 = write_tl(out)
        load(p19)
        s = st_at(tb(verse[1]))
        check("P-19 overrides survive export -> reload; analysis fields untouched",
              out["sections"][SEC["Verse"]]["strum_user"] == {"pattern": p16, "grid": 16} and same and "你改的" in s["chip"] and s["n"] == 16
              and s["pat"] == f"刷法 {p16}", f"same={same} {s}")
        # P-21
        js("document.querySelector('#strumEdit').click()")
        r21a = js("return document.querySelector('#sdReset').disabled")
        js("document.querySelector('#sdReset').click()")
        s = st_at(tb(verse[1]) + 0.001)
        gone = js("return [TL.sections[arguments[0]].strum_user, TL.sections[arguments[1]].strum_user]", SEC["Verse"], SEC["Bridge"])
        js("document.querySelector('#strumEdit').click()")
        r21b = js("return document.querySelector('#sdReset').disabled")
        js("document.querySelector('#sdCancel').click()")
        check("P-21 dialog 還原自動 (with same-name sections)", r21a is False and gone == [None, None] and s["n"] == 8 and "自動" in s["chip"] and r21b is True,
              f"{r21a} {gone} {r21b} {s['chip']}")
        # P-22
        m_before = js("return buildMst()")
        js("setUserStrum([arguments[0]], {pattern: 'D-D-DUDU', grid: 8})", SEC["Verse"])
        m_after = js("return buildMst()")
        check("P-22 .mst export ignores section overrides", m_before == m_after and f"strum: {js('return S.pattern')}\n" in m_after)
        # P-29
        load(tl_path, fresh=True, clear=True)
        mode_btn("bars")
        js("""S.synth = true; ensureAudioCtx(); S.latency = 0;
              window.__orig = [playStrum, pluck, noiseChuck]; window.__rec = []; window.__cur = null; window.__t = 0;
              playStrum = function(ev, when, rate){ const exp = Math.max(0, (ev.t - __t) / rate);
                __cur = {t: ev.t, bar: ev.bar, sym: ev.sym, kind: ev.kind || null, dt: when - actx.currentTime - exp, plucks: 0, chucks: 0};
                __rec.push(__cur); __orig[0](ev, when, rate); __cur = null; };
              pluck = function(m, w, g, d){ if(__cur) __cur.plucks++; __orig[1](m, w, g, d); };
              noiseChuck = function(w, k){ if(__cur) __cur.chucks++; __orig[2](w, k); };
              window.__drive = (t0, t1) => { __rec = []; audio.currentTime = t0; resetSynthCursor();
                synthIdx = Math.max(0, bsearch(D.strums, t0 - 0.001, s => s.t) + 1);
                Object.defineProperty(audio, 'paused', {get: () => false, configurable: true});
                try{ for(let t = t0; t < t1; t += 0.1){ __t = t; scheduleSynth(t); } } finally { delete audio.paused; }
                return __rec; };""")
        rb = []
        for bi in (pre[1], bri[1]):
            rec = [x for x in js("return __drive(arguments[0], arguments[1])", fb[bi]["start"] - 0.05, fb[bi]["end"]) if x["bar"] == bi]
            rb.append((bi, rec))
        evt = {bi: sorted(e["t"] for e in fb[bi]["strum"]["events"]) for bi, _ in rb}
        ok29 = all(sorted(x["t"] for x in rec) == evt[bi] and all(abs(x["dt"]) < 0.005 for x in rec) for bi, rec in rb)
        mute_ok = all(x["chucks"] == 1 and x["plucks"] == 0 for _, rec in rb for x in rec if x["kind"] == "mute")
        pl_ok = all(x["plucks"] == 1 for _, rec in rb for x in rec if x["kind"] == "pluck") and any(x["kind"] == "pluck" for _, rec in rb for x in rec)
        mode_btn("section")
        rec = [x for x in js("return __drive(arguments[0], arguments[1])", fb[pre[1]]["start"] - 0.05, fb[pre[1]]["end"]) if x["bar"] == pre[1]]
        js("[playStrum, pluck, noiseChuck] = __orig; S.synth = false;")
        check("P-29 synth follows the detected strokes (time ±5 ms, mute -> chuck, pluck -> one note); 16 grid section plays every non-rest slot",
              ok29 and mute_ok and pl_ok and len(rec) == sum(c != "-" for c in "D-DUX-DUD-DUX-DU") and all(abs(x["dt"]) < 0.005 for x in rec),
              f"{ok29} {mute_ok} {pl_ok} section={len(rec)} {[(bi, len(r)) for bi, r in rb]}")
        # P-30
        js("document.activeElement.blur(); window.scrollTo(0, 0)")
        seq = []
        for _ in range(3):
            press("m")
            seq.append(js("return strumMode()"))
        press("s")
        dlg = js("return document.querySelector('#strumDlg').open")
        press(Keys.ESCAPE)
        dlg_closed = not js("return document.querySelector('#strumDlg').open")
        js("document.querySelector('#patCustom').focus()")
        press("m")
        press("s")
        in_input = js("return [strumMode(), document.querySelector('#strumDlg').open]")
        js("document.activeElement.blur()")
        check("P-30 keys: M cycles the modes, S opens the dialog, not while typing", seq == ["bars", "fixed", "section"] and dlg and dlg_closed
              and in_input == ["section", False], f"{seq} {dlg} {dlg_closed} {in_input}")
        # P-31
        bad = copy.deepcopy(FX)
        bad["sections"][SEC["Verse"]]["strum"]["pattern"] = "D<U"
        bad["sections"][SEC["Pre-Chorus"]]["strum"]["grid"] = 7
        ev = bad["bars"][verse[0]]["strum"]["events"]
        ev[0]["kind"] = "slap"
        ev[1]["slot"] = 999
        ev[2]["t"] = "x"
        n_ev = len(ev)
        js("window.__errs = []; window.addEventListener('error', e => __errs.push(String(e.message)))")
        load(write_tl(bad))
        sv = st_at(tb(verse[1]))
        r31 = js("return [TL.sections[arguments[0]].strum === undefined, TL.sections[arguments[1]].strum.grid, TL.bars[arguments[2]].strum.events.map(e => e.kind),"
                 " window.__errs]", SEC["Verse"], SEC["Pre-Chorus"], verse[0])
        mode_btn("bars")
        sb31 = st_at(tb(verse[0]))
        mode_btn("section")
        check("P-31 invalid strum fields are cleaned, nothing breaks", r31[0] is True and r31[1] == 16 and r31[2][0] == "strum" and len(r31[2]) == n_ev - 2
              and not r31[3] and "預設" in sv["chip"] and sb31["g"][ev[0]["slot"]] in ("↓", "↑"), f"{r31} {sv['chip']} {sb31['g']}")
        # P-25
        irr = copy.deepcopy(FX)
        b7 = irr["bars"][pre[1]]
        b7["end"] = b7["beats"][2]
        b7["beats"] = b7["beats"][:2]
        b7["irregular"] = True
        load(write_tl(irr))
        s = st_at(b7["beats"][0] + 0.05)
        check("P-25 irregular 2-beat bar keeps the full 16 grid", s["n"] == 16 and all("ghost" in c.split() for c in s["cls"][8:])
              and not any("ghost" in c.split() for c in s["cls"][:8]) and "不規則" in js("return document.querySelector('#bpmLabel').textContent")
              and "dashed" in js("return document.querySelector('#lane').style.outline"), str(s["cls"]))
        # P-26
        pk = copy.deepcopy(FX)
        b6 = pk["bars"][pre[0]]
        b6["beats"] = b6["beats"][3:]
        b6["start"] = b6["beats"][0]
        b6["beat_offset"] = 3
        load(write_tl(pk))
        at(b6["beats"][0] - 0.005)
        e26 = js("return D.laneBar === arguments[0] && laneSlots[12] ? laneSlots[12].classList.contains('hit') : false", pre[0])
        s = st_at(b6["beats"][0] + 0.005)
        check("P-26 pickup bar (beat_offset 3) on the 16 grid", s["bar"] == pre[0] and s["n"] == 16 and all("ghost" in c.split() for c in s["cls"][:12])
              and s["hit"] == [12] and e26 is False, f"{s['hit']} {s['cls'][:13]} early={e26}")
        # P-23 (+ P-30: M skips 實際刷點)
        ng = copy.deepcopy(FX)
        ng["strum_analysis"].update(source="none", reason="no_guitar")
        for b in ng["bars"]:
            b.pop("strum", None)
        for sct in ng["sections"]:
            sct.pop("strum_user", None)
            sct["strum"] = {"pattern": "D-DU-UDU", "grid": 8, "source": "preset", "confidence": 0.0, "level": "low", "style": "none",
                            "detected": None, "swing": 0.5, "bars_used": 0, "reason": "no_guitar"}
        js("const s = JSON.parse(localStorage.getItem('autostrum.settings') || '{}'); s.strumMode = 'bars'; localStorage.setItem('autostrum.settings', JSON.stringify(s))")
        load(write_tl(ng), fresh=True)
        s = st_at(tb(verse[1]))
        r23 = js("return [document.querySelector('#strumMode [data-mode=bars]').disabled, document.querySelector('#strumMode [data-mode=section]').classList.contains('on')]")
        js("document.activeElement.blur()")
        seq = []
        for _ in range(2):
            press("m")
            seq.append(js("return strumMode()"))
        check("P-23 no guitar: 實際刷點 disabled, default everywhere, song-level note, stored 'bars' shown as 段落",
              r23 == [True, True] and s["mode"] == "bars" and s["eff"] == "section" and s["n"] == 8 and s["pat"] == f"刷法 {s['pattern']}"
              and s["note"] == "這首歌偵測不到明顯的吉他，全曲使用預設刷法。", f"{r23} {s}")
        check("P-30 keys: M skips 實際刷點 when there is none", seq == ["fixed", "section"], str(seq))
        # P-27 / P-28 (390x844)
        fx3 = copy.deepcopy(FX)
        fx3["sections"][SEC["Chorus"]].pop("strum_user", None)
        load(write_tl(fx3), fresh=True, clear=True)
        viewport(390, 844, mobile=True)
        res27 = {}
        for name, bi in (("8", verse[1]), ("12", cho[1]), ("16", pre[1])):
            at(tb(bi, 2))
            res27[name] = js("""const q = s => document.querySelector(s), rows = [...document.querySelectorAll('#lane .laneRow')];
                const ws = [...document.querySelectorAll('#lane .slot:not(.ghost)')].map(e => e.getBoundingClientRect().width);
                const mb = [...document.querySelectorAll('#strumMode button')].map(b => b.getBoundingClientRect());
                return {fit: document.documentElement.scrollWidth <= innerWidth, minw: Math.min(...ws), rows: rows.map(r => r.querySelectorAll('.slot').length),
                  btns: mb.every(r => r.left >= 0 && r.right <= innerWidth), cur: rows.indexOf(q('#cursor').parentNode)}""")
            if name == "16":
                drv.save_screenshot(str(shots / "player_strum_16_mobile.png"))
        r8, r12, r16 = res27["8"], res27["12"], res27["16"]
        check("P-27 mobile 390x844: no overflow, slots >= 24 px, 16 grid in 2 rows of 8, triplets in 1 row, cursor in the current row",
              all(r["fit"] and r["minw"] >= 24 and r["btns"] for r in res27.values()) and r16["rows"] == [8, 8] and r12["rows"] == [12]
              and r8["rows"] == [8] and r16["cur"] == 1 and r12["cur"] == 0, str(res27))
        at(tb(pre[1]))
        js("document.querySelector('#strumEdit').click()")
        r28 = js("""const d = document.querySelector('#strumDlg').getBoundingClientRect(), ok = document.querySelector('#sdOk'), o = ok.getBoundingClientRect();
            const pv = document.querySelector('#sdPrev'), pr = pv.querySelector('.laneRow').getBoundingClientRect();
            return {dw: d.width <= innerWidth && d.left >= 0, ok: document.elementFromPoint(o.left + o.width / 2, o.top + o.height / 2) === ok && o.bottom <= innerHeight,
              prev: pv.querySelectorAll('.slot').length, pfit: pr.right <= d.right && pv.scrollWidth <= pv.clientWidth}""")
        drv.save_screenshot(str(shots / "player_strum_dialog_mobile.png"))
        js("document.querySelector('#sdCancel').click()")
        check("P-28 mobile dialog fits, 套用 reachable, 16-slot preview inside", r28["dw"] and r28["ok"] and r28["prev"] == 16 and r28["pfit"], str(r28))
        drv.execute_cdp_cmd("Emulation.clearDeviceMetricsOverride", {})
        # P-24
        out_dir_tl = ROOT / "tests" / "out" / "test_song.timeline.json"
        old_path = out_dir_tl if out_dir_tl.exists() and "strum_analysis" not in json.loads(out_dir_tl.read_text(encoding="utf-8")) else write_tl(strip_strum(FX))
        old_behaviour(old_path, old_path.name)
    # (the reloads above leave pages with unsaved edits: Chrome logs its blocked beforeunload prompt as an "intervention")
    errs = [l for l in drv.get_log("browser") if l["level"] == "SEVERE" and l.get("source") != "intervention"] if hasattr(drv, "get_log") else []
    check("strum ui: no severe console errors", not errs, str(errs)[:300])
    shutil.rmtree(tmpd, ignore_errors=True)
finally:
    drv.quit()

print(f"\n{len(fails)} failure(s)" if fails else "\nALL PASS")
sys.exit(1 if fails else 0)
