"""Headless-Chrome end-to-end test of player.html (pip install selenium).

    python tests/player_e2e.py tests/data/test_song.wav tests/out/test_song.timeline.json [shot_dir]

Checks: loading, beat-exact strum highlight, karaoke word state, chord display,
transpose/capo, chord editing, .mst export parity with the Python exporter, A-B loop,
real playback progress; saves desktop + mobile screenshots.

Strum UI (docs/plans/2026-12-strum-ui-design.md section 6.1, P-01..P-32): run it with the strum fixture
    python tests/player_e2e.py tests/data/test_song.wav tests/data/strum_fixture.timeline.json
With an old timeline (no strum_analysis) only P-24 "old timelines behave as before" applies. Any timeline with strum
fields (analyze.py output, or the fixture too) gets the data-driven D-01..D-13: what each section / bar shows is derived
from the file (strum_pattern.resolve_section_strum, grid.bar_slots), never from section names. P-01..P-32 assert the
hand-written fixture only (strum_analysis.backend == "fixture"). The audio must be the song the timeline was made from
(e.g. tests/out_songs/strum_pop.wav with its analysis), else the run stops with exit code 2.

Library song (feat/export-entry, E-01..E-11) at the end: a temporary server.py (free port) with this audio + timeline as
"song": the header 匯出 link with the key settings, 存回曲庫 (the backup .timeline.orig.json, reload, the sheet page
and the export page see the saved version), the unsaved-changes prompt, a refused save.

Keys (docs/plans/2026-12-transpose-capo-design.md section 6.1, K-01..K-23) run at the end in every mode: a temporary
server.py on a free port with synthetic 440 Hz songs (sinef in F, sinea in Am; ffmpeg), the real pitch shifter
(vendor/signalsmith-stretch) measured through window.__keyTap, a copy of the pages without vendor/ (load failure),
AudioWorkletNode removed (unsupported) and file://.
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
from karastrum import grid as G  # noqa: E402
from karastrum.export import build_mst  # noqa: E402

audio, tl_path = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
shots = (Path(sys.argv[3]) if len(sys.argv) > 3 else ROOT / "tests" / "out").resolve()   # absolute: file inputs need it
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
    # every check below seeks to times of the timeline: a timeline from another song (e.g. strum_pop's with test_song.wav) is a usage error
    adur = js("return audio.duration")
    if not (adur and abs(adur - float(TL.get("duration") or adur)) <= max(2.0, 0.05 * adur)):
        print(f"FAIL audio and timeline are different songs (audio {adur:.1f} s, timeline {TL.get('duration')} s): "
              "run with the audio the timeline was made from, e.g. tests/out_songs/strum_pop.wav + its analysis")
        drv.quit()
        sys.exit(2)
    check("E-01 file://: no 匯出 link, no 存回曲庫 (the download flow is unchanged)",
          js("return [document.querySelector('#expLink').hidden, document.querySelector('#saveLib').hidden,"
             " document.querySelector('#expJson').getClientRects().length > 0]") == [True, True, True])
    if js("return D.sx"):   # strum fields: the lane checks below are about the 8-slot lane of 固定 (= the old player);
        js("setStrumMode('fixed')")   # 段落 / 實際刷點 follow each section's grid and are checked by D-xx / P-xx below
    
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

    # ---- audio key / shape / capo (file://: the audio key is locked to the original; the K-xx section below runs on a server)
    at(b1["start"] + 0.3)
    check("file://: audio key locked, shape / capo usable", js("return [document.querySelector('#aKey').disabled, document.querySelector('#aKeyUp').disabled,"
          " document.querySelector('#shapeKey').disabled, document.querySelector('#capo').disabled, __keys.state]") == [True, True, False, False, "unsupported"])
    js("const c=document.querySelector('#capo'); c.value='2'; c.dispatchEvent(new Event('change'));")
    at(b1["start"] + 0.32)
    cap = js("return [document.querySelector('#chordName').textContent, document.querySelector('#chordSub').textContent]")
    want_shape = js("return transposeChord(arguments[0], -2, transposeKey(TL.key, -2))", b1["chord"])
    check("capo 2 shows the shape, real chord below", cap[0] == want_shape and "Capo 2" in cap[1] and f"實際：{b1['chord']}" in cap[1], str(cap))
    js("setKeys({transpose: 0, follow: true})")   # as the user would: also drops this song's remembered setting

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

    GLYPH_PY = {"D": "↓", "U": "↑", "X": "✕", "B": "●", "-": "·", "P": "◦", "N": "•"}
    TAG_PY = {8: "·8分", 16: "·16分", 12: "·三連音"}
    SEC_NOTE_PY = {"low_confidence": "信心不足", "arpeggio": "分解和弦", "no_strokes": "聽不到刷弦", "no_bars": "沒有可以分析的完整小節"}
    SONG_NOTE_PY = {"no_guitar": "偵測不到明顯的吉他", "error": "刷法分析沒有完成"}

    def strum_data(path, label):
        """D-01..D-13: data-driven strum ui checks for ANY timeline with strum fields (analyze.py output or the fixture).
        What every section / bar shows is derived from the file with the Python twins (strum_pattern.resolve_section_strum,
        grid.section_bars, grid.bar_slots), never from section names or known patterns."""
        from karastrum.strum_pattern import resolve_section_strum
        tl = json.loads(Path(path).read_text(encoding="utf-8"))
        tg = f"[{label}]"
        drv.set_window_size(1280, 1000)
        load(path, fresh=True, clear=True)
        ts_ = max(1, round(float(tl.get("time_signature") or 4)))
        secs, bars_ = tl.get("sections") or [], tl["bars"]
        sa = tl.get("strum_analysis") or {}
        guitar = sa.get("source") == "guitar_stem"
        default = js("return S.pattern")
        sb = G.section_bars(secs, bars_)
        bsec = [next((i for i, ix in enumerate(sb) if bi in ix), -1) for bi in range(len(bars_))]

        def res(si, sec=None):   # what the player plays in section si (-1: a bar outside every section)
            s = sec if sec is not None else secs[si] if si >= 0 else {}
            st = s.get("strum") if isinstance(s.get("strum"), dict) else {}
            r = resolve_section_strum(s, default, ts_)
            r.update(swing=0.5 if r["source"] == "preset" else (st.get("swing") or 0.5), reason=st.get("reason"), detected=st.get("detected"))
            return r

        def chip_word(r):
            return {"user": "你改的", "preset": "預設"}.get(r["source"]) or ("自動" if r["level"] == "high" else "推測")

        def preview(bi):   # nextSecPreview(): the last bar of a section followed by one that plays something else
            s, ns = bsec[bi], bsec[bi + 1] if bi + 1 < len(bars_) else -1
            if s < 0 or ns < 0 or ns == s:
                return None
            a, c = res(s), res(ns)
            if (a["pattern"], a["grid"]) == (c["pattern"], c["grid"]):
                return None
            return f"下一段 {secs[ns].get('label') or secs[ns].get('name') or ''}：{c['pattern']} {TAG_PY[c['grid']]}"

        def note_ok(s, r, si, bi):
            note, btns = s["note"] or "", s["btns"]
            if preview(bi):
                return note == preview(bi)
            if sa.get("reason") in SONG_NOTE_PY:
                return SONG_NOTE_PY[sa["reason"]] in note
            if si < 0:
                return s["note"] is None
            if r["source"] == "preset":
                if r["reason"] == "low_confidence" and r["detected"]:
                    return r["detected"] in note and "信心不足" in note and "用偵測到的" in btns
                return SEC_NOTE_PY[r["reason"]] in note if r["reason"] in SEC_NOTE_PY else s["note"] is None
            if r["source"] == "auto":
                return s["note"] is None if r["level"] == "high" else note == "推測的刷法，僅供參考。"
            return "你改過這一段的刷法" in note and "還原自動" in btns

        def bar_t(bi, d=0.05):
            b = bars_[bi]["beats"]
            return (b[1] if len(b) > 1 else b[0]) + d

        def regular(bi):
            b = bars_[bi]
            return len(b["beats"]) == ts_ and not b.get("beat_offset") and not b.get("irregular")

        # D-01
        r = js("const m = document.querySelector('#strumMode'), b = [...m.querySelectorAll('button')];"
               "return [m.getClientRects().length > 0, b.length, b[0].classList.contains('on'), S.strumMode, b[1].disabled]")
        check(f"D-01 {tg} three mode buttons, 段落 selected, 實際刷點 {'enabled' if guitar else 'disabled (no guitar stem)'}",
              r == [True, 3, True, "section", not guitar], str(r))
        # D-02
        got = json.loads(js("return JSON.stringify({map: D.barSec, sa: TL.strum_analysis ?? null,"
                            " secs: TL.sections.map(s => [s.strum ?? null, s.strum_user ?? null]), bars: TL.bars.map(b => b.strum ?? null)})"))
        want = {"map": bsec, "sa": tl.get("strum_analysis"), "secs": [[s.get("strum"), s.get("strum_user")] for s in secs],
                "bars": [b.get("strum") for b in bars_]}
        check(f"D-02 {tg} bars -> sections == grid.section_bars; the strum fields load unchanged (valid analysis output passes checkStrum as is)",
              got == want, str([k for k in want if got.get(k) != want[k]]))
        # D-03
        samples = [(ix[0], si) for si, ix in enumerate(sb) if ix]
        outside = next((bi for bi, si in enumerate(bsec) if si < 0), None)
        if outside is not None:
            samples.append((outside, -1))
        bad = []
        for bi, si in samples:
            r = res(si)
            s = st_at(bar_t(bi))
            name = js("return document.querySelector('#secName').textContent")
            times = G.bar_slots(bars_[bi], r["grid"], ts_, r["swing"])
            want_g = [GLYPH_PY[r["pattern"][k % len(r["pattern"])]] if times[k] == times[k] else "·" for k in range(len(times))]
            ok = (s["bar"] == bi and s["n"] == len(times) and s["pat"] == f"刷法 {r['pattern']}" and chip_word(r) in (s["chip"] or "")
                  and s["tag"] == TAG_PY[r["grid"]] and s["g"] == want_g and ["ghost" in c.split() for c in s["cls"]] == [t != t for t in times]
                  and note_ok(s, r, si, bi) and name == ((secs[si].get("label") or secs[si].get("name") or "") if si >= 0 else ""))
            if not ok:
                bad.append((bi, si, r["pattern"], r["grid"], r["source"], s["pat"], s["n"], s["chip"], s["tag"], s["note"], name))
        check(f"D-03 {tg} 段落 mode: every section shows its resolved pattern / grid / source / note ({len(samples)} sections"
              f"{', one bar outside them' if outside is not None else ''})", samples and not bad, str(bad[:2]))
        # D-04
        bad, tested = [], []
        for g in sorted({res(si)["grid"] for _, si in samples}):
            pick = None
            for _, si in samples:
                r = res(si)
                if r["grid"] != g:
                    continue
                for bi in (sb[si] if si >= 0 else [outside]):
                    if not regular(bi):
                        continue
                    times = G.bar_slots(bars_[bi], g, ts_, r["swing"])
                    k = next((k for k in range(1, len(times) - 1) if r["pattern"][k % len(r["pattern"])] != "-"
                              and times[k + 1] - times[k] > 0.02 and times[k] - times[k - 1] > 0.02), None)
                    if k is not None:
                        pick = (bi, k, float(times[k]))
                        break
                if pick:
                    break
            if not pick:
                continue
            bi, k, tk = pick
            at(tk - 0.005)
            before = lit_now()
            at(tk + 0.005)
            after, lb = lit_now(), js("return D.laneBar")
            tested.append(g)
            if not (lb == bi and k not in before and after == [k]):
                bad.append((g, bi, k, before, after, lb))
        check(f"D-04 {tg} every grid in use ({tested}) lights its slot at the grid time ±5 ms", tested and not bad, str(bad[:2]))
        # D-05
        jsg = js("return TL.bars.map(b => [8, 12, 16].map(g => [0.5, 0.6].map(s => barSlots(b, g, strumTs(TL), s))))")
        worst = 0.0
        for bi, bar in enumerate(bars_):
            for gi, g in enumerate((8, 12, 16)):
                for si, sw in enumerate((0.5, 0.6)):
                    py, jv = G.bar_slots(bar, g, ts_, sw), jsg[bi][gi][si]
                    if len(jv) != len(py):
                        worst = 1e9
                        continue
                    for a, c in zip(jv, py):
                        worst = max(worst, 0.0 if (a is None and c != c) else 1e9 if (a is None) != (c != c) else abs(a - c))
        check(f"D-05 {tg} JS barSlots() == grid.bar_slots() for every bar, grid and swing", worst < 0.0005, f"max diff {worst}")
        # D-06 / D-07
        if guitar:
            mode_btn("bars")
            evb = [bi for bi, b in enumerate(bars_) if isinstance(b.get("strum"), dict) and b["strum"].get("events") and b["strum"].get("style") != "none"]
            nob = [bi for bi, b in enumerate(bars_) if bi not in evb]
            bad = []
            for bi in evb[::max(1, len(evb) // 4)][:4] + nob[:1]:
                st = bars_[bi].get("strum") or {}
                times = G.bar_slots(bars_[bi], st.get("grid") or sa.get("grid") or 8, ts_)
                want, top = ["·"] * len(times), {}
                for e in (sorted(st.get("events") or [], key=lambda e: e["t"]) if bi in evb else []):
                    if e["slot"] not in top or e.get("conf", 0.5) > top[e["slot"]].get("conf", 0.5):
                        top[e["slot"]] = e
                for k, e in top.items():
                    want[k] = GLYPH_PY["X" if e.get("kind") == "mute" else "P" if e.get("kind") == "pluck" else (e.get("dir") or "N")]
                s = st_at(bar_t(bi))
                if not (s["mode"] == "bars" and s["n"] == len(times) and s["g"] == want and ("實際刷點" if top else "沒有刷點") in (s["chip"] or "")):
                    bad.append((bi, s["g"], want, s["chip"]))
            check(f"D-06 {tg} 實際刷點: sampled bars show their detected strokes (direction / mute / pluck, the surest per slot)", evb and not bad, str(bad[:2]))
            cand = None
            for bi in evb:
                evs = sorted(bars_[bi]["strum"]["events"], key=lambda e: e["t"])
                times = G.bar_slots(bars_[bi], bars_[bi]["strum"]["grid"], ts_)
                for j, e in enumerate(evs):
                    tgd = float(times[e["slot"]])
                    if (tgd == tgd and e["slot"] > 0 and e["t"] - tgd > 0.010 and (j == 0 or (evs[j - 1]["slot"] != e["slot"] and evs[j - 1]["t"] < tgd))
                            and (j + 1 == len(evs) or evs[j + 1]["t"] > e["t"] + 0.02)):
                        cand = (bi, e, tgd)
                        break
                if cand:
                    break
            if cand:
                bi, e, tgd = cand
                at(e["t"] - 0.005)
                l1 = lit_now()
                at(e["t"] + 0.005)
                l2 = lit_now()
                at(tgd + 0.005)
                l3 = lit_now()
                check(f"D-07 {tg} a detected stroke lights at its own time ±5 ms, not at its grid time", e["slot"] not in l1 and e["slot"] in l2 and e["slot"] not in l3,
                      f"bar {bi} slot {e['slot']} dt={e['t'] - tgd:.4f} {l1} {l2} {l3}")
            else:
                print(f"  D-07 {tg}: no stroke > 10 ms after its grid time with free neighbours - skipped")
            mode_btn("section")
        # D-08
        mode_btn("fixed")
        bi = samples[0][0]
        b = bars_[bi]
        s = st_at(bar_t(bi))
        check(f"D-08 {tg} 固定: 8-grid slots and the default pattern", s["mode"] == "fixed" and s["pat"] == f"刷法 {default}"
              and s["n"] == 2 * max(len(b["beats"]) + (b.get("beat_offset") or 0), ts_), str(s))
        mode_btn("section")
        # D-09 / D-10 / D-11
        si = next(i for i, ix in enumerate(sb) if ix)
        bi = sb[si][0]
        at(bar_t(bi))
        js("document.querySelector('#strumEdit').click()")
        d = js("return [document.querySelector('#strumDlg').open, document.querySelector('#sdSec').value]")
        grids = js("return [8, 12, 16].filter(g => libFor(g).length)")
        g = next((x for x in (16, 12, 8) if x in grids and x != res(si)["grid"]), grids[0])
        js("document.querySelector('#strumDlg input[name=sdGrid][value=\"' + arguments[0] + '\"]').click()", g)
        js("const l = document.querySelector('#sdLib'); l.selectedIndex = 0; l.dispatchEvent(new Event('change'))")
        p = js("return document.querySelector('#sdPat').value")
        nm = secs[si].get("name")
        targets = [si] + [j for j, x in enumerate(secs) if j != si and nm and x.get("name") == nm]
        js("document.querySelector('#sdOk').click()")
        s = st_at(bar_t(bi) + 0.001)
        su = js("return TL.sections.map(s => s.strum_user ?? null)")
        want_su = [{"pattern": p, "grid": g} if j in targets else secs[j].get("strum_user") for j in range(len(secs))]
        m1 = js("return buildMst()")
        ok9 = d == [True, str(si)] and su == want_su and s["n"] == G.bar_slot_count(bars_[bi], g, ts_) and "你改的" in (s["chip"] or "") \
            and s["pat"] == f"刷法 {p}" and js("return TL.edited === true")
        js("window.__dl = null; download = (n, t) => { window.__dl = t; }")
        js("document.querySelector('#expJson').click()")
        out = json.loads(js("return window.__dl"))
        kept = out.get("strum_analysis") == tl.get("strum_analysis") and all(out["sections"][j].get("strum") == secs[j].get("strum") for j in range(len(secs))) \
            and all(out["bars"][j].get("strum") == bars_[j].get("strum") for j in range(len(bars_)))
        load(write_tl(out))
        s2 = st_at(bar_t(bi))
        check(f"D-09 {tg} ✎ 改這段 ({len(targets)} section(s) named {nm!r}, {TAG_PY[g]} {p}) -> shown at once; exported with the analysis fields untouched; "
              "reloading the export keeps it", ok9 and kept and out["sections"][si].get("strum_user") == {"pattern": p, "grid": g}
              and "你改的" in (s2["chip"] or "") and s2["n"] == s["n"] and s2["pat"] == s["pat"], f"{d} {su[si]} {s['n']} {s['chip']} kept={kept} {s2['chip']}")
        js("document.querySelector('#strumEdit').click()")
        js("document.querySelector('#sdReset').click()")
        s3 = st_at(bar_t(bi) + 0.001)
        r0 = res(si, {k: v for k, v in secs[si].items() if k != "strum_user"})
        gone = js("return arguments[0].map(j => TL.sections[j].strum_user ?? null)", targets)
        check(f"D-10 {tg} 還原自動 removes the override from every target; the section shows the analysis result again",
              gone == [None] * len(targets) and chip_word(r0) in (s3["chip"] or "") and s3["pat"] == f"刷法 {r0['pattern']}", f"{gone} {s3['chip']} {s3['pat']}")
        want_attr = p != default and len(p) in (2 * ts_, 4 * ts_)   # .mst v2: @strum= on the edited section(s), header unchanged
        check(f"D-11 {tg} .mst: header strum unchanged, the edited section gets @strum= (when it is a valid {ts_}/4 pattern)",
              f"strum: {default}\n" in m1 and (f" @strum={p}" in m1) == want_attr, p)
        # D-12 (390x844)
        load(path, fresh=True, clear=True)
        viewport(390, 844, mobile=True)
        res12 = {}
        for _, si2 in samples:
            r = res(si2)
            bi2 = next((x for x in (sb[si2] if si2 >= 0 else [outside]) if regular(x)), None)
            if r["grid"] in res12 or bi2 is None:
                continue
            at(bar_t(bi2))
            res12[r["grid"]] = js("""const rows = [...document.querySelectorAll('#lane .laneRow')];
                const ws = [...document.querySelectorAll('#lane .slot:not(.ghost)')].map(e => e.getBoundingClientRect().width);
                const mb = [...document.querySelectorAll('#strumMode button')].map(b => b.getBoundingClientRect());
                return {fit: document.documentElement.scrollWidth <= innerWidth, minw: Math.min(...ws), rows: rows.map(r => r.querySelectorAll('.slot').length),
                  btns: mb.every(r => r.left >= 0 && r.right <= innerWidth)}""")
        want_rows = {8: [2 * ts_], 12: [3 * ts_], 16: [8, 8] if ts_ == 4 else None}
        check(f"D-12 {tg} phone 390x844, every grid in use ({sorted(res12)}): no overflow, slots >= 24 px, 16 grid in two rows of 8",
              res12 and all(x["fit"] and x["minw"] >= 24 and x["btns"] and (want_rows[g] is None or x["rows"] == want_rows[g]) for g, x in res12.items()), str(res12))
        drv.execute_cdp_cmd("Emulation.clearDeviceMetricsOverride", {})
        # D-13
        bad_tl = copy.deepcopy(tl)
        si_s = next((i for i, x in enumerate(secs) if isinstance(x.get("strum"), dict) and sb[i]), None)
        bi_e = next((i for i, x in enumerate(bars_) if len((x.get("strum") or {}).get("events") or []) >= 3), None)
        if si_s is not None:
            bad_tl["sections"][si_s]["strum"]["pattern"] = "D<U"
        n_ev = 0
        if bi_e is not None:
            ev = sorted(bad_tl["bars"][bi_e]["strum"]["events"], key=lambda e: e["t"])
            bad_tl["bars"][bi_e]["strum"]["events"] = ev
            n_ev = len(ev)
            ev[0]["kind"], ev[1]["slot"], ev[2]["t"] = "slap", 999, "x"
        js("window.__errs = []; window.addEventListener('error', e => __errs.push(String(e.message)))")
        load(write_tl(bad_tl))
        r13 = js("return [arguments[0] === null || TL.sections[arguments[0]].strum === undefined,"
                 " arguments[1] === null ? null : TL.bars[arguments[1]].strum.events.map(e => e.kind), window.__errs]", si_s, bi_e)
        chip13 = st_at(bar_t(sb[si_s][0]))["chip"] if si_s is not None else ""
        want13 = chip_word(res(si_s, {k: v for k, v in secs[si_s].items() if k != "strum"})) if si_s is not None else ""
        check(f"D-13 {tg} invalid strum fields are dropped (pattern 'D<U', kind 'slap' -> strum, slot 999 / t 'x' events removed), no JS error",
              r13[0] is True and (bi_e is None or (r13[1][0] == "strum" and len(r13[1]) == n_ev - 2)) and not r13[2] and want13 in (chip13 or ""),
              f"{r13} {chip13} want {want13}")

    IS_FIXTURE = HAS_STRUM and (TL.get("strum_analysis") or {}).get("backend") == "fixture"
    if HAS_STRUM:
        strum_data(tl_path, tl_path.name)
    if not HAS_STRUM:
        print("  (strum ui: old timeline -> only P-24; run with tests/data/strum_fixture.timeline.json for P-01..P-32)")
        old_behaviour(tl_path, tl_path.name)
    elif not IS_FIXTURE:
        print("  (strum ui: analysis output -> data-driven D-01..D-13 above + P-24 on the same timeline without strum fields;"
              " P-01..P-32 assert the hand-written fixture: tests/data/strum_fixture.timeline.json)")
        old_behaviour(write_tl(strip_strum(TL)), "stripped " + tl_path.name)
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
        from karastrum import strum_presets as SP
        lib = js("return STRUM_LIB")
        py_lib = [{"pattern": p.pattern, "grid": p.grid, "beats": p.ts, "name": p.name} for p in SP.PRESETS]
        pres = [tuple(x) for x in js("return PRESETS.map(([p, l]) => [p, l.split('　').slice(1).join('　')])")]
        check("P-20 STRUM_LIB == karastrum/strum_presets.py PRESETS (order, pattern, grid, beats, name); control-bar presets == PLAYER_PRESETS",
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
        pat_ = js("return S.pattern")
        check("P-22 .mst export: header strum unchanged, Verse gets @strum=D-D-DUDU", f"strum: {pat_}\n" in m_after
              and (" @strum=D-D-DUDU" in m_after) == (pat_ != "D-D-DUDU"))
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


# ==== keys: audio key / shape / capo + the audio pitch shifter (docs/plans/2026-12-transpose-capo-design.md 6.1, K-01..K-23)
def keys_fixture(tmpk):
    """A temporary library with two synthetic songs on a 440 Hz sine (12 s): sinef (key F) and sinea (key Am)."""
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
    from karastrum import sheet as SH

    def free_port():
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        p = s.getsockname()[1]
        s.close()
        return p

    def start_server(root, lib, log):
        port = free_port()
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=str(ROOT))
        p = subprocess.Popen([sys.executable, str(root / "server.py"), "--port", str(port), "--library", str(lib)],
                             cwd=str(root), env=env, stdout=log, stderr=log)
        for _ in range(100):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/library", timeout=1).read()
                break
            except OSError:
                time.sleep(0.1)
        return p, f"http://127.0.0.1:{port}"

    tmpk = Path(tempfile.mkdtemp(prefix="karastrum_keys_"))
    lib, mp3, TLS = keys_fixture(tmpk)
    slog_path = tmpk / "server.log"
    slog = open(slog_path, "w", encoding="utf-8")
    srv, B = start_server(ROOT, lib, slog)
    # K-18: the same server code and pages from a folder without vendor/ -> the shifter's files are 404
    root404 = tmpk / "no_vendor"
    root404.mkdir()
    for f in ("server.py", "index.html", "player.html", "show.html", "download.html", "export.html"):
        shutil.copy(ROOT / f, root404 / f)
    srv404, B404 = start_server(root404, lib, slog)
    o = webdriver.ChromeOptions()
    for a in ("--headless=new", "--autoplay-policy=no-user-gesture-required", "--window-size=1280,1000", "--allow-file-access-from-files"):
        o.add_argument(a)
    o.set_capability("goog:loggingPrefs", {"browser": "ALL"})
    kd = webdriver.Chrome(options=o)

    def kjs(code, *a):
        return kd.execute_script(code, *a)

    def url(slug, base=B):
        return f"{base}/player.html?audio=/library/{slug}/{slug}.mp3&timeline=/library/{slug}/{slug}.timeline.json"

    def kload(slug="sinef", base=B, clear=False):
        if clear:
            kd.get(base + "/player.html")
            kjs("localStorage.clear()")
        kd.get(url(slug, base))
        for _ in range(80):
            if kjs("return !!TL && audio.readyState >= 1"):
                break
            time.sleep(0.1)
        kjs("S.lead = 0; window.__errs = []; window.addEventListener('error', e => __errs.push(String(e.message)));"
            "window.addEventListener('unhandledrejection', e => __errs.push(String(e.reason)))")

    def sel(css, value):
        kjs("const s = document.querySelector(arguments[0]); s.value = arguments[1]; s.dispatchEvent(new Event('change'))", css, str(value))

    def keys():
        return kjs("return {state: __keys.state, t: __keys.transpose, mode: __keys.shapeMode, pc: __keys.shapePc, capo: __keys.capo, lag: __keys.stretchLag,"
                   " a: document.querySelector('#aKey').selectedOptions[0].textContent, s: document.querySelector('#shapeKey').selectedOptions[0].textContent,"
                   " sv: document.querySelector('#shapeKey').value, c: document.querySelector('#capo').value, note: document.querySelector('#keyNote').textContent}")

    def kat(t):
        kjs("audio.pause(); audio.currentTime = arguments[0];", t)
        kd.execute_async_script("const cb = arguments[0]; requestAnimationFrame(() => requestAnimationFrame(cb));")

    def chord_now(t):
        kat(t)
        return kjs("return [document.querySelector('#chordName').textContent, document.querySelector('#chordSub').textContent]")

    def wait_state(*states, timeout=12.0):
        t0 = time.time()
        while time.time() - t0 < timeout:
            if kjs("return __keys.state") in states:
                return True
            time.sleep(0.1)
        return False

    PEAK = """const an = __keyTap; an.smoothingTimeConstant = 0; const d = new Float32Array(an.frequencyBinCount); an.getFloatFrequencyData(d);
        let k = 1; for(let i = 1; i < d.length - 1; i++) if(d[i] > d[k]) k = i; const a = d[k-1], b = d[k], c = d[k+1];
        return (k + 0.5 * (a - c) / (a - 2 * b + c)) * an.context.sampleRate / an.fftSize;"""

    def peak_after(wait=1.2):
        time.sleep(wait)
        return kjs(PEAK)

    def vendor_hits():
        slog.flush()
        return sum("/vendor/" in ln for ln in slog_path.read_text(encoding="utf-8", errors="replace").splitlines())

    def stored():
        return kjs("try{ return JSON.parse(localStorage.getItem('autostrum.keys')); }catch(e){ return 'bad'; }")

    sig = lambda n: ("+" if n > 0 else "−") + str(abs(n))  # noqa: E731
    F = TLS["sinef"]
    try:
        # K-01
        v0 = vendor_hits()
        kload(clear=True)
        k = keys()
        check("K-01 original key F: F（原調）, follow, capo 無, note 原調 F", k["a"] == "F（原調）" and k["sv"] == "follow" and k["c"] == "0"
              and kjs("return document.querySelector('#capo').selectedOptions[0].textContent") == "無" and "原調 F" in k["note"] and k["state"] == "idle", str(k))
        # K-02
        sel("#shapeKey", 0)
        k = keys()
        cn = chord_now(0.3)
        check("K-02 shape C -> capo 5, shape shown, 實際 below", k["capo"] == 5 and k["s"] == "C（Capo 5）" and k["mode"] == "fixed"
              and cn[0] == SH.transpose_chord("F", -5, "C") == "C" and "Capo 5" in cn[1] and "實際：F" in cn[1], f"{k} {cn}")
        # K-16 (part 1: lazy) default audio key, playing, shape / capo changes: the shifter is never requested
        kjs("audio.currentTime = 0.5; audio.play()")
        time.sleep(1.0)
        sel("#capo", 3)
        sel("#shapeKey", 0)
        kjs("audio.pause()")
        lazy = (vendor_hits() == v0, kjs("return __keys.state"))
        # K-23 (strum panel untouched by key changes)
        kat(4.6)
        strum_dom = lambda: kjs("return ['#strumHead', '#strumInfo', '#lane', '#strumNote'].map(s => document.querySelector(s).outerHTML).join('|')")  # noqa: E731
        dom0 = strum_dom()
        # K-03
        sel("#aKey", -3)
        k = keys()
        check("K-03 audio key D (−3) with shape C -> capo 2, shape stays C", k["t"] == -3 and k["capo"] == 2 and k["pc"] == 0 and k["mode"] == "fixed"
              and k["a"] == "D（−3）" and k["s"] == "C（Capo 2）", str(k))
        q3 = kjs("return exportQuery()")
        # K-20 (part 1: remembered per song)
        rec = stored()
        ok20a = isinstance(rec, dict) and rec.get("v") == 1 and rec["songs"].get("sinef", {}).get("t") == -3 and rec["songs"]["sinef"].get("s") == 0
        # K-04
        sel("#aKey", -5)
        k = keys()
        check("K-04 audio key C -> capo 0, shape still C, still fixed", k["t"] == -5 and k["capo"] == 0 and k["pc"] == 0 and k["mode"] == "fixed"
              and k["s"] == "C（Capo 0）" and k["c"] == "0", str(k))
        # K-05
        sel("#aKey", 0)
        sel("#capo", 3)
        k = keys()
        check("K-05 capo 3 over F -> shape D", k["capo"] == 3 and k["pc"] == 2 and k["s"] == "D（Capo 3）" and k["mode"] == "fixed", str(k))
        # K-06
        sel("#capo", 0)
        kjs("document.querySelector('#aKeyDown').click(); document.querySelector('#aKeyDown').click()")
        k = keys()
        cn = chord_now(0.3)
        check("K-06 capo 無 -> follow; audio −2 -> capo 0, chords in Eb", k["mode"] == "follow" and k["t"] == -2 and k["capo"] == 0
              and kjs("return curKey()") == "Eb" and cn[0] == "Eb" and kjs("return [...document.querySelectorAll('#bars .bar .c span')].map(e => e.textContent)")
              == [SH.transpose_chord(c, -2, "Eb") for c in [b["chord"] for b in F["bars"]]], f"{k} {cn}")
        # K-07
        sel("#aKey", -5)
        k = keys()
        ok7 = k["t"] == -5 and k["a"] == "C（−5）" and kjs("return [...document.querySelectorAll('#aKey option')].every(o => o.value !== '7')")
        for _ in range(3):
            kjs("document.querySelector('#aKeyDown').click()")
        dn = kjs("return [__keys.transpose, document.querySelector('#aKeyDown').disabled, document.querySelector('#aKeyUp').disabled]")
        for _ in range(14):
            kjs("const b = document.querySelector('#aKeyUp'); if(!b.disabled) b.click()")
        up = kjs("return [__keys.transpose, document.querySelector('#aKeyDown').disabled, document.querySelector('#aKeyUp').disabled]")
        check("K-07 F -> C is −5 (no +7); − stops at −6, ＋ at +6", ok7 and dn == [-6, True, False] and up == [6, False, True], f"{k} {dn} {up}")
        # K-23
        sel("#shapeKey", 7)
        kat(4.6 + kjs("return __keys.stretchLag") / 1000)   # the same heard time (the shifter delays what you hear)
        dom1 = strum_dom()
        check("K-23 strum panel DOM unchanged by key / shape changes", dom0 == dom1)
        # K-08
        opts = kjs("return [...document.querySelectorAll('#aKey option')].map(o => [o.value, o.textContent])")
        want = [[str(n), f"{SH.transpose_key('F', n)}（{'原調' if n == 0 else sig(n)}）"] for n in range(6, -7, -1)]
        check("K-08 13 audio key options (original marked, spelling = transposeKey)", opts == want, str(opts))
        # K-09
        sel("#aKey", 0)
        sel("#capo", 9)
        k = keys()
        hi = kjs("return [[...document.querySelectorAll('#capo option')].filter(o => +o.value >= 8).every(o => o.textContent.includes('（太高）')),"
                 " [...document.querySelectorAll('#capo option')].filter(o => +o.value < 8).some(o => o.textContent.includes('太高')),"
                 " [...document.querySelectorAll('#shapeKey option')].filter(o => /Capo (8|9|10|11)）/.test(o.textContent)).every(o => o.textContent.includes('，太高')),"
                 " document.querySelector('#keySuggest') && document.querySelector('#keySuggest').textContent]")
        kjs("document.querySelector('#keySuggest').click()")
        k2 = keys()
        check("K-09 capo 9: 太高 marks, suggestion E (capo 1) applies", k["capo"] == 9 and "Capo 9 太高" in k["note"] and hi[:3] == [True, False, True]
              and hi[3] == "指型 E（Capo 1）" and k2["pc"] == 4 and k2["capo"] == 1 and k2["mode"] == "fixed", f"{k} {hi} {k2}")
        # K-10
        sel("#aKey", -2)
        had = "sinef" in (stored() or {}).get("songs", {})
        vis_reset = kjs("return !document.querySelector('#keyReset').hidden")
        kjs("document.querySelector('#keyReset').click()")
        k = keys()
        check("K-10 還原 -> original key, follow, capo 無, record removed", had and vis_reset and k["t"] == 0 and k["mode"] == "follow" and k["capo"] == 0
              and "sinef" not in (stored() or {}).get("songs", {}) and kjs("return document.querySelector('#keyReset').hidden"), str(k))
        # K-11
        sel("#shapeKey", 0)
        kat(0.3)
        chart = kjs("return [...document.querySelectorAll('#bars .bar .c span')].map(e => e.textContent)")
        want = [SH.transpose_chord(b["chord"], -5, "C") for b in F["bars"]]
        head = kjs("return document.querySelector('#chartHead').textContent")
        kjs("document.querySelector('#editBtn').click()")
        kjs("openEditor(1)")
        help_ = kjs("return [document.querySelector('#edHelp').textContent, document.querySelector('#edInput').value]")
        kjs("document.querySelector('#edInput').value = 'G'; applyEdit(); document.querySelector('#editBtn').click()")
        kjs("window.__dl = null; download = (n, t) => { window.__dl = t; }; document.querySelector('#expJson').click()")
        out = json.loads(kjs("return window.__dl"))
        check("K-11 chart shows shapes with a capo; a shape typed in the editor is saved in the original key",
              chart == want and "指型 C（Capo 5）" in head and "指型 C，Capo 5" in help_[0] and help_[1] == "F"
              and out["bars"][1]["chord"] == "C" and out["bars"][1]["chord_changes"] == [{"at_beat": 0, "chord": "C"}] and out["key"] == "F",
              f"{chart} {head!r} {help_} {out['bars'][1]}")
        kjs("TL.edited = false")
        # K-12 + X-02 (player)
        kload(clear=True)
        x0 = kjs("return exportQuery()")
        sel("#aKey", -3)
        sel("#shapeKey", 0)
        m_cap = kjs("return buildMst()")
        py_cap = build_mst(SH.transform_timeline(F, SH.Voicing("F", -3, 2, "shape")))
        sel("#shapeKey", "follow")
        m_fol = kjs("return buildMst()")
        py_fol = build_mst(SH.transform_timeline(F, SH.Voicing("F", -3, 0, "shape")))
        check("K-12 buildMst(): capo 2 shape C -> key: C, capo: 2, shapes; follow −3 -> key: D, capo: 0 (== Python transform_timeline + build_mst)",
              m_cap == py_cap and "key: C\n" in m_cap and "capo: 2\n" in m_cap and m_fol == py_fol and "key: D\n" in m_fol and "capo: 0\n" in m_fol,
              "" if (m_cap, m_fol) == (py_cap, py_fol) else "\n".join([m_cap, py_cap, m_fol, py_fol]))
        check("X-02 player exportQuery(): defaults -> '', K-03 state -> transpose=-3&capo=2&chords=shape", x0 == "" and q3 == "transpose=-3&capo=2&chords=shape", f"{x0!r} {q3!r}")
        # K-16 (part 2) + K-13 + K-14 on a fresh page: idle -> loading -> ready, real pitch, real speed
        check("K-16 default audio key (playing, shape / capo changed) never requests vendor/ (lazy loading)", lazy == (True, "idle"), str(lazy))
        kload(clear=True)
        nb = vendor_hits()
        kjs("window.__st = []; const _ks = keysStatus; keysStatus = s => { __st.push(__keys.state); _ks(s); };")
        kjs("audio.currentTime = 0.5; audio.play()")
        sel("#aKey", 2)
        ready = wait_state("ready", "error")
        n1 = vendor_hits()
        st = kjs("return [__st, __keys.state, __keys.stretchLag]")
        p2 = peak_after(1.4)
        check("K-13 audio key +2: 440 Hz sine peaks at 493.9 Hz ±1.5% (live, through the shifter)", ready and st[1] == "ready" and abs(p2 / 493.88 - 1) < 0.015, f"{p2:.2f} Hz {st}")
        sel("#aKey", -5)
        p5 = peak_after(1.2)
        sel("#aKey", 0)
        p0 = peak_after(1.2)
        check("K-13 −5 -> 329.6 Hz ±1.5%; back to 0 -> 440 Hz ±0.5% (dry)", abs(p5 / 329.63 - 1) < 0.015 and abs(p0 / 440 - 1) < 0.005 and kjs("return __keys.stretchLag") == 0,
              f"{p5:.2f} {p0:.2f}")
        check("K-16 states idle -> loading -> ready; back to 0 makes no new vendor/ request", st[0] == ["loading", "ready"] and n1 > nb and vendor_hits() == n1,
              f"{st} hits {nb}->{n1}->{vendor_hits()}")
        print(f"  shifter latency reported: {st[2]:.0f} ms; peaks +2 {p2:.2f} / −5 {p5:.2f} / 0 {p0:.2f} Hz")
        sel("#aKey", 2)
        kjs("audio.currentTime = 0.5; audio.play()")
        time.sleep(0.3)
        c0, w0 = kjs("return audio.currentTime"), time.time()
        time.sleep(3.0)
        c1, w1 = kjs("return audio.currentTime"), time.time()
        d1 = (c1 - c0) / (w1 - w0) * 3
        kjs("const s = document.querySelector('#speed'); s.value = 0.5; s.dispatchEvent(new Event('input'))")
        time.sleep(0.3)
        c0, w0 = kjs("return audio.currentTime"), time.time()
        time.sleep(3.0)
        c1, w1 = kjs("return audio.currentTime"), time.time()
        d2 = (c1 - c0) / (w1 - w0) * 3
        p2s = kjs(PEAK)
        kjs("audio.pause(); const s = document.querySelector('#speed'); s.value = 1; s.dispatchEvent(new Event('input'))")
        check("K-14 speed unchanged by the shift: 3 s wall -> +3.0 ±0.15 s; at 0.5× -> +1.5 ±0.1 s and still 493.9 Hz ±1.5%",
              abs(d1 - 3.0) <= 0.15 and abs(d2 - 1.5) <= 0.1 and abs(p2s / 493.88 - 1) < 0.015, f"{d1:.3f} {d2:.3f} {p2s:.2f}")
        # K-19 (node ready, audio −3, shape C capo 2: the synth plays what a capo'd guitar sounds like = the audio key)
        sel("#aKey", -3)
        sel("#shapeKey", 0)
        plucks = kjs("""ensureAudioCtx(); const res = [], _p = pluck; let cur = null;
            pluck = (m, w, g, d) => { if(cur) cur.push(m); };
            try{ for(let bi = 0; bi < 4; bi++){ cur = []; playStrum({t: TL.bars[bi].start + 0.01, sym: 'D'}, actx.currentTime + 0.05, 1); res.push(cur); } }
            finally{ pluck = _p; }
            return res;""")
        want19 = []
        for bi in range(4):
            c = SH.parse_chord(SH.transpose_chord(F["bars"][bi]["chord"], -3, "D"))
            tones = {(c[0] + x) % 12 for x in {"": (0, 4, 7), "m": (0, 3, 7)}[c[1]]}
            want19.append((c[0], tones))
        ok19 = kjs("return __keys.state") == "ready" and all(p and min(p) % 12 == r and {m % 12 for m in p} == tones for p, (r, tones) in zip(plucks, want19))
        check("K-19 synth guitar: shape C + capo 2 sounds in D (lowest note = root, chord tones of the audio-key chord)", ok19, f"{plucks} {want19}")
        # K-15 (offline, reproducible)
        off = kd.execute_async_script("""const cb = arguments[arguments.length - 1];
            (async () => { const u = new URL('vendor/signalsmith-stretch/SignalsmithStretch.mjs', location.href).href;
              const SS = (await import(u)).default; SS.moduleUrl = u; const out = {};
              for(const n of [2, -5, 6, -6]){
                const sr = 44100, oc = new OfflineAudioContext(1, sr * 3, sr); await oc.audioWorklet.addModule(u);
                const node = await SS(oc), b = oc.createBuffer(1, sr * 3, sr), d = b.getChannelData(0);
                for(let i = 0; i < d.length; i++) d[i] = 0.5 * Math.sin(2 * Math.PI * 440 * i / sr);
                const s = oc.createBufferSource(); s.buffer = b; s.connect(node); node.connect(oc.destination);
                await node.start(0); await node.schedule({semitones: n}); s.start(0);
                const y = (await oc.startRendering()).getChannelData(0); let zc = 0, f0 = -1, f1 = -1;
                for(let i = sr + 1; i < y.length; i++) if(y[i - 1] < 0 && y[i] >= 0){ const x = i - 1 + y[i - 1] / (y[i - 1] - y[i]); zc++; if(f0 < 0) f0 = x; f1 = x; }
                out[n] = (zc - 1) * sr / (f1 - f0); }
              return out; })().then(cb, e => cb({err: String(e)}));""")
        errs15 = {n: abs(off.get(str(n), 0) / (440 * 2 ** (n / 12)) - 1) for n in (2, -5, 6, -6)} if "err" not in off else {}
        check("K-15 offline render (OfflineAudioContext): +2 −5 +6 −6 within 1% of 440·2^(n/12)", bool(errs15) and all(e < 0.01 for e in errs15.values()),
              f"{off} {errs15}")
        # K-20 (part 2: reload keeps the song's setting; another song starts from defaults; garbage is ignored)
        kload()
        k = keys()
        ok20b = k["t"] == -3 and k["mode"] == "fixed" and k["pc"] == 0 and k["capo"] == 2 and "按播放後開始變調" in k["note"] and k["state"] == "idle"
        kload("sinea")
        ka = keys()
        bad = []
        for junk in ("not json", json.dumps({"v": 1, "songs": {"sinef": {"t": 99, "s": "x", "at": 1}}}), json.dumps({"v": 1, "songs": []}),
                     json.dumps({"v": 2, "songs": {"sinef": {"t": -3, "s": 0}}}), json.dumps([1, 2]), json.dumps({"v": 1, "songs": {"sinef": {"t": -3, "s": 12}}})):
            kjs("localStorage.setItem('autostrum.keys', arguments[0])", junk)
            kload()
            kk = keys()
            if kk["t"] != 0 or kk["mode"] != "follow" or kjs("return __errs.length"):
                bad.append((junk[:40], kk, kjs("return __errs")))
        check("K-20 per-song memory: reload restores (play starts the shift), another song = defaults, garbage = defaults without errors",
              ok20a and ok20b and ka["t"] == 0 and ka["mode"] == "follow" and not bad, f"{ok20a} {k} {ka} {bad[:2]}")
        # K-08 (minor song)
        kload("sinea")
        rec_m = kjs("return [...document.querySelectorAll('#shapeKey optgroup')[0].querySelectorAll('option')].map(o => o.textContent.split('（')[0])")
        minor_all = kjs("return [...document.querySelectorAll('#aKey option')].every(o => /m（/.test(o.textContent))")
        check("K-08 minor song: recommended shapes Am / Em / Dm, every audio key minor", sorted(rec_m) == ["Am", "Dm", "Em"] and minor_all, f"{rec_m} {minor_all}")
        # K-21 (390x844)
        kd.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 1, "mobile": True})
        time.sleep(0.4)
        m21 = kjs("""const r = ['#aKey', '#shapeKey', '#capo'].map(s => document.querySelector(s).getBoundingClientRect());
            return {tops: r.map(x => Math.round(x.top)), widths: r.map(x => Math.round(x.width)), fit: document.documentElement.scrollWidth <= innerWidth}""")
        kd.save_screenshot(str(shots / "player_keys_mobile.png"))
        kd.execute_cdp_cmd("Emulation.clearDeviceMetricsOverride", {})
        check("K-21 mobile 390x844: one control per line, selects >= 180 px, no horizontal scroll",
              len(set(m21["tops"])) == 3 and m21["tops"] == sorted(m21["tops"]) and min(m21["widths"]) >= 180 and m21["fit"], str(m21))
        kload()
        kd.save_screenshot(str(shots / "player_keys_desktop.png"))
        # K-17 (no AudioWorklet: unsupported)
        sid = kd.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": "delete window.AudioWorkletNode;"})["identifier"]
        try:
            kload(clear=True)
            k = keys()
            dis = kjs("return ['#aKey', '#aKeyDown', '#aKeyUp'].map(s => document.querySelector(s).disabled)")
            sel("#shapeKey", 0)
            k2 = keys()
            cn = chord_now(0.3)
            check("K-17 no AudioWorklet: audio key + ± disabled with the reason; shape / capo still work", k["state"] == "unsupported" and dis == [True, True, True]
                  and "不支援即時變調" in k["note"] and "不支援" in (kjs("return document.querySelector('#aKey').title") or "")
                  and k2["capo"] == 5 and cn[0] == "C" and "實際：F" in cn[1], f"{k} {dis} {k2} {cn}")
        finally:
            kd.execute_cdp_cmd("Page.removeScriptToEvaluateOnNewDocument", {"identifier": sid})
        # K-18 (the shifter's files are 404)
        kload(base=B404, clear=True)
        kjs("audio.currentTime = 0.5; audio.play()")
        sel("#aKey", 2)
        err = wait_state("error", timeout=10)
        k = keys()
        t0 = kjs("return audio.currentTime")
        time.sleep(1.0)
        t1 = kjs("return audio.currentTime")
        retry = kjs("return !!document.querySelector('#keyRetry')")
        kjs("document.querySelector('#keyRetry').click()")
        again = kjs("return __keys.state") in ("loading", "error") and wait_state("error", timeout=10)
        kjs("audio.pause()")
        check("K-18 load failure: state error, back to the original key, audio still plays, 重試 shown (and retries)",
              err and k["t"] == 0 and k["capo"] == 0 and "變調元件載入失敗" in k["note"] and retry and t1 - t0 > 0.6 and again
              and kjs("return document.querySelector('#aKey').disabled"), f"{k} {t0:.2f}->{t1:.2f} retry={retry} again={again}")
        # K-22 (file://)
        kd.get((ROOT / "player.html").as_uri())
        kd.get_log("browser")
        kjs("document.querySelectorAll('input[type=file]').forEach(e => e.hidden = false)")
        kd.find_element(By.ID, "fileAudio").send_keys(str(mp3))
        kd.find_element(By.ID, "fileJson").send_keys(str(lib / "sinef" / "sinef.timeline.json"))
        for _ in range(60):
            if kjs("return !!TL && audio.readyState >= 1"):
                break
            time.sleep(0.1)
        k = keys()
        sel("#shapeKey", 0)
        logs = [m["message"] for m in kd.get_log("browser") if m["level"] == "SEVERE"]
        check("K-22 file://: audio key disabled with the file:// note, no uncaught errors", k["state"] == "unsupported" and "file://" in k["note"]
              and kjs("return document.querySelector('#aKey').disabled") and keys()["capo"] == 5 and not logs, f"{k} {logs[:2]}")
    finally:
        kd.quit()
        for p in (srv, srv404):
            p.terminate()
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()
        slog.close()
        shutil.rmtree(tmpk, ignore_errors=True)


keys_tests()


# ==== a library song: the header 匯出 link and 存回曲庫 (feat/export-entry, docs/export.md), E-02..E-11
def library_tests():
    """A temporary server.py (free port) on a temporary library holding this run's audio + timeline as the song "song"."""
    import os
    import socket
    import subprocess
    import tempfile
    import urllib.request
    import imageio_ffmpeg

    tmpl = Path(tempfile.mkdtemp(prefix="karastrum_lib_"))
    d = tmpl / "library" / "song"
    d.mkdir(parents=True)
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-y", "-i", str(audio), "-ac", "1", "-b:a", "96k", str(d / "song.mp3")], check=True)
    orig_bytes = tl_path.read_bytes()
    tlp, origp = d / "song.timeline.json", d / "song.timeline.orig.json"
    tlp.write_bytes(orig_bytes)
    (d / "meta.json").write_text(json.dumps({"slug": "song", "title": TL.get("title") or "song", "duration": TL.get("duration")},
                                            ensure_ascii=False), encoding="utf-8")
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    slog = open(tmpl / "server.log", "w", encoding="utf-8")
    srv = subprocess.Popen([sys.executable, str(ROOT / "server.py"), "--port", str(port), "--library", str(tmpl / "library")],
                           cwd=str(ROOT), env=dict(os.environ, PYTHONIOENCODING="utf-8"), stdout=slog, stderr=slog)
    B = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(B + "/api/library", timeout=1).read()
            break
        except OSError:
            time.sleep(0.1)
    o = webdriver.ChromeOptions()
    for a in ("--headless=new", "--autoplay-policy=no-user-gesture-required", "--window-size=1280,1000"):
        o.add_argument(a)
    ed = webdriver.Chrome(options=o)
    q = "?audio=/library/song/song.mp3&timeline=/library/song/song.timeline.json"
    saved = lambda: json.loads(tlp.read_text(encoding="utf-8"))  # noqa: E731
    LIBUI = ("return [document.querySelector('#expLink').hidden, document.querySelector('#expLink').getAttribute('href'),"
             " document.querySelector('#saveLib').hidden, document.querySelector('#saveLib').disabled, isDirty()]")

    def ejs(code, *a):
        return ed.execute_script(code, *a)

    def ewait(cond, timeout=10.0, *a):
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                if ejs("return !!(" + cond + ")", *a):
                    return True
            except Exception:  # noqa: BLE001  (page still loading)
                pass
            time.sleep(0.1)
        return False

    def pload():
        ed.get(f"{B}/player.html{q}")
        ewait("typeof TL !== 'undefined' && !!TL && audio.readyState >= 1")
        ejs("S.lead = 0")

    def unload_blocked():   # what leaving would do: the page's beforeunload handler
        return ejs("const e = new Event('beforeunload', {cancelable: true}); window.dispatchEvent(e); return e.defaultPrevented")

    def sel(css, value):
        ejs("const s = document.querySelector(arguments[0]); s.value = arguments[1]; s.dispatchEvent(new Event('change'))", css, str(value))

    def edit(bi, chord):   # the chord dialog, as typed by the user; returns what the bar now holds
        ejs("openEditor(arguments[0]); document.querySelector('#edInput').value = arguments[1]; document.querySelector('#edOk').click()", bi, chord)
        return ejs("return TL.bars[arguments[0]].chord_changes[0].chord", bi)

    lines = [ln for ln in TL["lyrics"] if ln["words"]]
    t0 = lines[0]["words"][0]["start"]
    k = max(i for i, b in enumerate(TL["bars"]) if b["start"] <= t0 + 0.05)   # the bar the first sung line starts in
    used = {c["chord"] for b in TL["bars"] for c in (b.get("chord_changes") or [{"chord": b.get("chord")}])}
    from karastrum import sheet as SH   # chords this song does not use, spelled as the player stores them in its key (F#m7 / Gbm7)
    fresh = [x for x in (SH.transpose_chord(c, 0, TL.get("key") or "C") for c in ("F#m7", "G#7", "C#m7", "Ebmaj7", "Bbm7", "Abmaj7")) if x not in used]
    secs = TL.get("sections") or []
    si = next((i for i, x in enumerate(secs) if x["start"] <= t0 < x["end"]), None) if "strum_analysis" in TL else None
    FIRST_SST = ("const g = [...document.querySelectorAll('#sheet .grp')].find(g => g.querySelector('.lyl')), s = g && g.querySelector('h3 .sst');"
                 " return s ? s.textContent : null")
    try:
        ed.get(B + "/player.html")
        ejs("localStorage.clear()")
        pload()
        r = ejs(LIBUI)
        check("E-02 library song: header 匯出 -> export.html?slug=song; 存回曲庫 shown, disabled (nothing to save); leaving is not blocked",
              r == [False, "export.html?slug=song", False, True, False] and not unload_blocked(), str(r))
        sel("#aKey", -3)
        sel("#capo", 2)
        href = ejs("return document.querySelector('#expLink').getAttribute('href')")
        ejs("document.querySelector('#expLink').click()")
        ok = ewait("location.pathname.endsWith('/export.html') && !!ST.info && !!cur()")
        ex = ejs("const f = fmtById('pdf'), v = vals(f); return [ST.slug, cur().id, v.transpose, v.capo, v.chords]") if ok else None
        check("E-03 匯出 carries the key settings and opens the sheet tab on PDF", href == "export.html?slug=song&transpose=-3&capo=2&chords=shape"
              and ex == ["song", "pdf", -3, 2, "shape"], f"{href} {ex}")
        pload()
        ejs("setKeys({transpose: 0, follow: true})")
        # E-04
        main = ed.current_window_handle
        ed.switch_to.new_window("tab")
        show_tab = ed.current_window_handle
        ed.get(f"{B}/show.html{q}")
        ewait("typeof SHEET !== 'undefined' && !!TL && !!SHEET")
        old_n = ejs("return document.querySelectorAll('#sheet .cl[data-c=\"' + arguments[0] + '\"]').length", fresh[0])
        old_sst = ejs(FIRST_SST)
        ed.switch_to.window(main)
        c1 = edit(k, fresh[0])
        if si is not None:
            ejs("setUserStrum([arguments[0]], {pattern: 'D-D-DUDU', grid: 8})", si)
        r = ejs(LIBUI)
        check("E-04 an edit marks the song unsaved: 存回曲庫 enabled and highlighted, leaving asks first",
              r[3] is False and r[4] is True and ejs("return document.querySelector('#saveLib').classList.contains('on')") and unload_blocked(), str(r))
        # E-05
        ejs("document.querySelector('#saveLib').click()")
        ok = ewait("!isDirty() && !D.saving")
        sv = saved()
        check("E-05 存回曲庫: chord + section override stored, the analysis kept as .timeline.orig.json, nothing unsaved any more",
              ok and sv["bars"][k]["chord_changes"][0]["chord"] == c1 and sv.get("edited") is True and origp.read_bytes() == orig_bytes
              and (si is None or sv["sections"][si].get("strum_user") == {"pattern": "D-D-DUDU", "grid": 8})
              and not unload_blocked() and ejs("return document.querySelector('#saveLib').disabled")
              and "已存回曲庫" in ejs("return document.querySelector('#toast').textContent"),
              f"{ok} {sv['bars'][k].get('chord_changes')} {origp.exists()}")
        # E-06
        ed.switch_to.window(show_tab)
        ed.refresh()
        ewait("typeof SHEET !== 'undefined' && !!TL && !!SHEET")
        new_n = ejs("return document.querySelectorAll('#sheet .cl[data-c=\"' + arguments[0] + '\"]').length", c1)
        new_sst = ejs(FIRST_SST)
        check("E-06 the sheet page, reloaded after 存回曲庫, shows the corrected chord" + (" and the section override (✎ 你改的)" if si is not None else ""),
              old_n == 0 and new_n > 0 and (si is None or ("你改的" in (new_sst or "") and "你改的" not in (old_sst or ""))), f"{old_n} {new_n} {old_sst!r} -> {new_sst!r}")
        ed.close()
        ed.switch_to.window(main)
        # E-07
        pload()
        r = ejs("return [TL.bars[arguments[0]].chord_changes[0].chord, isDirty(), document.querySelector('#saveLib').disabled,"
                " arguments[1] === null ? null : TL.sections[arguments[1]].strum_user]", k, si)
        check("E-07 reopening the player loads the saved version, with nothing unsaved", r[:3] == [c1, False, True]
              and (si is None or r[3] == {"pattern": "D-D-DUDU", "grid": 8}) and not unload_blocked(), str(r))
        # E-08
        c2 = edit(k, fresh[1])
        ejs("document.querySelector('#showLink').click()")
        a8 = ejs("return [document.querySelector('#leaveDlg').open, location.pathname]")
        ejs("document.querySelector('#lvCancel').click()")
        b8 = ejs("return [document.querySelector('#leaveDlg').open, location.pathname, isDirty()]")
        ejs("document.querySelector('#expLink').click()")
        c8 = ejs("return document.querySelector('#leaveDlg').open")
        ejs("document.querySelector('#lvGo').click()")
        ok = ewait("location.pathname.endsWith('/export.html') && !!ST.info")
        check("E-08 leaving with unsaved edits asks first: 取消 stays, 不存，直接前往 leaves without saving",
              a8 == [True, "/player.html"] and b8 == [False, "/player.html", True] and c8 and ok
              and saved()["bars"][k]["chord_changes"][0]["chord"] == c1, f"{a8} {b8} {c8} {ok}")
        # E-09
        pload()
        c2 = edit(k, fresh[1])
        ejs("document.querySelector('#showLink').click()")
        ejs("document.querySelector('#lvSave').click()")
        ok = ewait("location.pathname.endsWith('/show.html') && typeof SHEET !== 'undefined' && !!SHEET", 15)
        n9 = ejs("return document.querySelectorAll('#sheet .cl[data-c=\"' + arguments[0] + '\"]').length", c2) if ok else 0
        check("E-09 存回並前往: saved, then the sheet page shows it; the backup still holds the analysis",
              ok and n9 > 0 and saved()["bars"][k]["chord_changes"][0]["chord"] == c2 and origp.read_bytes() == orig_bytes, f"{ok} {n9}")
        # E-10
        ed.get(B + "/export.html?slug=song")
        ewait("!!ST.info")
        src = ejs("return [document.querySelector('#srcText').textContent, document.querySelector('#restoreBtn').hidden]")
        mst = urllib.request.urlopen(B + "/api/export/song/mst", timeout=10).read().decode("utf-8")
        ejs("window.confirm = () => true; document.querySelector('#restoreBtn').click()")
        restored = ewait("document.querySelector('#srcText').textContent.includes('曲庫分析結果')")
        check("E-10 the export page uses the saved version (修正過的, .mst has the chord); 還原分析結果 puts the analysis back byte for byte",
              "修正過的" in src[0] and src[1] is False and f"[{c2}]" in mst and restored and tlp.read_bytes() == orig_bytes and not origp.exists(),
              f"{src} {restored}")
        # E-11
        pload()
        c3 = edit(k, fresh[2])
        ejs("window.__d = TL.duration; TL.duration = TL.duration * 3 + 60; document.querySelector('#saveLib').click()")
        ewait("!D.saving && document.querySelector('#toast').textContent.includes('沒有存回曲庫')")
        r = ejs("const r = [isDirty(), document.querySelector('#toast').textContent, document.querySelector('#saveLib').disabled]; TL.duration = window.__d; return r")
        check("E-11 a refused save (400) says why and keeps the edits unsaved; the library is untouched",
              r[0] is True and "沒有存回曲庫" in r[1] and "長度" in r[1] and r[2] is False and tlp.read_bytes() == orig_bytes and bool(c3), str(r))
    finally:
        ed.quit()
        srv.terminate()
        try:
            srv.wait(5)
        except subprocess.TimeoutExpired:
            srv.kill()
        slog.close()
        shutil.rmtree(tmpl, ignore_errors=True)


library_tests()


# ==== unsure chords (docs/plans/2026-12-round3.md 2.2-2.3, CP-B; U-01..U-13): chord confidence on the player
CHORD_LOW = 0.45   # = karastrum/chords.py CHORD_LOW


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
    t = copy.deepcopy(tl)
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


def unsure_tests():
    import io
    import subprocess
    import tempfile
    from PIL import Image, ImageChops
    from karastrum.sheet import parse_chord
    tmpu = Path(tempfile.mkdtemp(prefix="karastrum_unsure_"))
    old = strip_conf_strum(TL)
    bars = old["bars"]
    single = [i for i, b in enumerate(bars) if not b.get("pickup") and len(b["beats"]) == 4 and len(b.get("chord_changes") or []) == 1
              and parse_chord(b["chord_changes"][0]["chord"])]
    two = [i for i, b in enumerate(bars) if not b.get("pickup") and len(b["beats"]) == 4 and len(b.get("chord_changes") or []) == 2
           and b["chord_changes"][1]["at_beat"] == 2 and parse_chord(b["chord_changes"][1]["chord"])]
    nbar = next((i for i, b in enumerate(bars) if any(c["chord"] == "N" for c in b.get("chord_changes") or [])), None)
    if len(single) < 5 or not two:
        check("U-00 the timeline has 5 one-chord bars and a half-bar change to mark", False, (len(single), len(two)))
        return
    ub, db, xb, ib1, ib2 = single[2], single[3], single[4], single[0], single[1]
    hb = two[0]
    conf = copy.deepcopy(old)
    conf.setdefault("analysis", {})["chord_confidence"] = 1
    for b in conf["bars"]:
        for c in b.get("chord_changes") or []:
            c["conf"] = 0.9
    other = lambda c: "Bm" if not str(c).startswith("B") else "G"  # noqa: E731   an alt, spelled like the analysis does
    cu = conf["bars"][ub]["chord_changes"][0]
    cu.update(conf=0.31, alt=other(cu["chord"]))
    ch = conf["bars"][hb]["chord_changes"][1]
    ch.update(conf=0.2, alt=other(ch["chord"]))
    X = conf["bars"][db]["chord_changes"][0]["chord"]
    Y = "Am7" if str(X).startswith("E") else "Em7"
    conf["bars"][db]["chord_changes"] = [{"at_beat": 0, "chord": X, "conf": 0.9}, {"at_beat": 3, "chord": Y, "conf": 0.3, "alt": "C"}]
    conf["bars"][xb]["chord_changes"][0].update(conf=0.3, alt='<img src=x onerror="document.body.dataset.pwned=1">')
    conf["bars"][ib1]["chord_changes"][0]["conf"] = "0.2"
    conf["bars"][ib2]["chord_changes"][0]["conf"] = -0.1
    if nbar is not None:
        next(c for c in conf["bars"][nbar]["chord_changes"] if c["chord"] == "N").update(conf=0.1, alt="D")
    want = {(ub, 0), (hb, 1), (db, 1), (xb, 0)}
    pconf, pold = tmpu / "conf.timeline.json", tmpu / "old.timeline.json"
    pconf.write_text(json.dumps(conf, ensure_ascii=False), encoding="utf-8")
    pold.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")

    o = webdriver.ChromeOptions()
    o.add_argument("--headless=new")
    o.add_argument("--window-size=1280,1000")
    o.add_argument("--allow-file-access-from-files")
    o.set_capability("goog:loggingPrefs", {"browser": "ALL"})
    u = webdriver.Chrome(options=o)
    ujs = u.execute_script

    def frames():
        u.execute_async_script("const cb=arguments[0]; requestAnimationFrame(()=>requestAnimationFrame(cb));")

    def open_page(page, tl_file):
        u.get(page.as_uri())
        ujs("document.querySelectorAll('input[type=file]').forEach(e=>e.hidden=false)")
        u.find_element(By.ID, "fileAudio").send_keys(str(audio))
        u.find_element(By.ID, "fileJson").send_keys(str(tl_file))
        for _ in range(80):
            if ujs("return !!TL && audio.readyState >= 1"):
                break
            time.sleep(0.1)
        ujs("document.querySelectorAll('input[type=file]').forEach(e=>e.hidden=true)")

    def seek(t):
        ujs("audio.pause(); audio.currentTime = arguments[0];", t)
        frames()

    def marked():
        return {tuple(x) for x in ujs("return [...document.querySelectorAll('#bars .bar')].flatMap(b => [...b.querySelectorAll('.c span')]"
                                      ".map((s, j) => s.classList.contains('unsure') ? [+b.dataset.i, j] : null).filter(Boolean))")}

    def span(bi, j):
        return u.find_elements(By.CSS_SELECTOR, f'#bars .bar[data-i="{bi}"] .c span')[j]

    try:
        open_page(ROOT / "player.html", pconf)
        got = marked()
        check("U-01 chart: exactly the chords with conf < CHORD_LOW are marked (not N, not a bad conf, not the certain ones)",
              got == want and ujs("return CHORD_LOW") == CHORD_LOW, f"{sorted(got)} vs {sorted(want)}")
        el = span(ub, 0)
        col, bg = rgb_of(ujs("return getComputedStyle(arguments[0]).color", el)), ujs(EFFBG, el)
        norm = rgb_of(ujs("return getComputedStyle(arguments[0]).color", span(single[5] if len(single) > 5 else ib1, 0)))
        cr = contrast(col, bg)
        print(f"  U-02 contrast --unsure {col} on the chart {[round(v) for v in bg]}: {cr:.2f}:1 (normal chord {contrast(norm, bg):.2f}:1)")
        deco = ujs("const s=getComputedStyle(arguments[0]); return [s.textDecorationLine, s.textDecorationStyle]", el)
        check("U-02 chart: --unsure #8fa3b8, contrast >= 4.5:1 on the bar, one step dimmer than a normal chord (also in grey), dotted underline",
              col == [143, 163, 184] and cr >= 4.5 and gray(col) < gray(norm) - 40 and deco == ["underline", "dotted"], f"{cr:.2f} {deco}")
        ok, det = dotted_in_gray(u, el)
        check("U-03 chart: the dotted underline shows in greyscale", ok, det)
        check("U-04 chart hint: confidence and how to edit", el.get_attribute("title") == "不太確定（信心 31%），按「✎ 編輯和弦」後點一下可以修改"
              and not span(single[5] if len(single) > 5 else ib1, 0).get_attribute("title"), el.get_attribute("title"))
        # the chord being played: --hl stays, only the dotted underline
        seek(bars[ub]["start"] + 0.05)
        cn = u.find_element(By.ID, "chordName")
        st = ujs("const s=getComputedStyle(arguments[0]); return [arguments[0].className, s.color, s.textDecorationLine, s.textDecorationStyle, arguments[0].title]", cn)
        check("U-05 current chord: stays --hl with a dotted underline, the hint says click to edit",
              st[0] == "unsure" and rgb_of(st[1]) == [255, 181, 71] and st[2:4] == ["underline", "dotted"]
              and st[4] == "不太確定（信心 31%），點一下可以修改", str(st))
        ok, det = dotted_in_gray(u, cn)
        check("U-06 current chord: the dotted underline shows in greyscale", ok, det)
        seek(bars[single[0]]["start"] + 0.05)
        st = ujs("const s=getComputedStyle(arguments[0]); return [arguments[0].className, s.textDecorationLine, arguments[0].title]", cn)
        check("U-05b a certain chord: no mark, the old hint", st == ["", "none", "點擊修改這一小節的和弦"], str(st))
        # bad values: dropped, never shown, nothing injected
        cl = ujs("return [TL.bars[arguments[0]].chord_changes[0], TL.bars[arguments[1]].chord_changes[0], TL.bars[arguments[2]].chord_changes[0]]", ib1, ib2, xb)
        check("U-07 bad conf / alt dropped on load (no mark, no injected element)", "conf" not in cl[0] and "conf" not in cl[1]
              and cl[2].get("conf") == 0.3 and "alt" not in cl[2] and not ujs("return document.querySelectorAll('img').length")
              and not ujs("return document.body.dataset.pwned || null"), str(cl))
        # 簡化和弦: the simplified chord keeps the confidence of the chords it stands for; a dropped unsure chord leaves no mark
        ujs("setSimple(true)")
        frames()
        got = {bi for bi, _ in marked()}
        hint = ujs("return document.querySelector('#bars .unsure').title")
        seek(bars[ub]["start"] + 0.05)
        cn_s = ujs("return [document.querySelector('#chordName').className, document.querySelector('#chordName').title]")
        simp = ujs("return [curBars()[arguments[0]].chord_changes, curBars()[arguments[1]].chord_changes]", ub, db)
        check("U-08 簡化和弦: a simplified chord keeps the conf of the chord it stands for, a dropped unsure chord leaves no mark, "
              "no edit hint while it is on", got == {ub, hb, xb} and hint == "不太確定（信心 31%）"
              and cn_s == ["unsure", "不太確定（信心 31%），簡化和弦開啟中：先關閉再修改"]
              and simp[0][0].get("conf") == 0.31 and [c.get("conf") for c in simp[1]] == [0.9], f"{sorted(got)} {hint!r} {cn_s} {simp}")
        ujs("setSimple(false)")
        frames()
        # edit dialog: the runner-up first; 套用 without a change = confirmed (conf gone, the bar is an edited bar)
        u.find_element(By.ID, "editBtn").click()
        el = span(ub, 0)
        check("U-09 edit mode: the hint says click", el.get_attribute("title") == "不太確定（信心 31%），點一下可以修改", el.get_attribute("title"))
        ujs("arguments[0].scrollIntoView({block:'center'})", el)
        u.find_elements(By.CSS_SELECTOR, "#bars .bar")[ub].click()
        frames()
        opts = ujs("return [...document.querySelectorAll('#chordList option')].map(o => o.value)")
        alt_vis = ujs("return vis(arguments[0])", cu["alt"])
        check("U-10 the runner-up (alt) is the first choice of the chord list", opts[:1] == [alt_vis] and opts.count(alt_vis) == 1, opts[:4])
        u.find_element(By.ID, "edOk").click()
        frames()
        chs = ujs("return TL.bars[arguments[0]].chord_changes", ub)
        col = rgb_of(ujs("return getComputedStyle(document.querySelector('#bars .bar[data-i=\"' + arguments[0] + '\"] .c span')).color", ub))
        seek(bars[ub]["start"] + 0.05)
        cn_c = ujs("return document.querySelector('#chordName').className")
        saved = json.loads(ujs("return JSON.stringify(TL)"))
        check("U-11 套用 without a change confirms: no conf / alt, no mark (green edited bar wins), the current chord unmarked, other confs kept",
              chs == [{"at_beat": 0, "chord": cu["chord"]}] and marked() == want - {(ub, 0)} and col == [98, 211, 148] and cn_c == ""
              and saved["bars"][hb]["chord_changes"][1].get("conf") == 0.2, f"{chs} {sorted(marked())} {col} {cn_c!r}")
        xb_opts = None
        u.find_elements(By.CSS_SELECTOR, "#bars .bar")[xb].click()
        frames()
        xb_opts = ujs("return [...document.querySelectorAll('#chordList option')].map(o => o.value)")
        ujs("document.querySelector('#editDlg').close()")
        check("U-07b a dropped hostile alt never reaches the chord list", not any("<" in x or "img" in x for x in xb_opts)
              and not ujs("return document.querySelectorAll('img').length"), xb_opts[:3])
        u.find_element(By.ID, "editBtn").click()
        # strum: a guessed (◐ medium) section's arrows and weak detected strokes in --unsure; preset / user / high unchanged
        FX = ROOT / "tests" / "data" / "strum_fixture.timeline.json"
        fx = json.loads(FX.read_text(encoding="utf-8"))
        adur = ujs("return audio.duration")
        if abs(adur - float(fx["duration"])) <= 2:
            open_page(ROOT / "player.html", FX)
            ujs("setStrumMode('section')")

            def lane(t):   # [classes, colour] of every slot of the bar at t
                seek(t)
                return ujs("return [...document.querySelectorAll('#lane .slot')].map(e => [e.className, getComputedStyle(e).color])")

            def is_arrow(c):   # a strum arrow (the glyph of D / U / a stroke without a direction), not ✕ / ● / a pluck
                cl = set(c.split())
                return bool(cl & {"down", "up"}) and not cl & {"mute", "bass", "pluck", "ghost", "rest"}
            res = ujs("return D.secRes.map(r => r && [r.source, r.level])")
            spans = ujs("return TL.sections.map(s => [s.start, s.end])")
            guess_ok, plain_ok, seen = True, True, []
            for si, r in enumerate(res):
                b0 = next((b for b in fx["bars"] if r and spans[si][0] - 1e-3 <= b["start"] < spans[si][1] - 1e-3), None)
                if b0 is None:
                    continue
                sl = lane(b0["start"] + 0.001)
                arr = [(c, col) for c, col in sl if is_arrow(c)]
                if r[0] == "auto" and r[1] != "high":   # the ◐ 推測 chip
                    seen.append(si)
                    guess_ok &= bool(arr) and all("unsure" in c and ("hit" in c or rgb_of(col) == [143, 163, 184]) for c, col in arr) \
                        and not any("unsure" in c for c, _ in sl if not is_arrow(c))
                else:
                    plain_ok &= not any("unsure" in c for c, _ in sl)
            bgs = ujs(EFFBG, u.find_element(By.CSS_SELECTOR, "#lane .slot:not(.hit)"))
            cr = contrast([143, 163, 184], bgs)
            print(f"  U-12 strum arrows --unsure on a slot {[round(v) for v in bgs]}: {cr:.2f}:1 (large glyphs)")
            check("U-12 段落: ◐ guessed sections draw their arrows in --unsure (not ✕ / ● / pluck); preset, user and high sections unchanged",
                  bool(seen) and guess_ok and plain_ok and cr >= 3, f"guessed sections {seen} ok={guess_ok}, others ok={plain_ok}, {res}")
            ujs("setStrumMode('bars')")
            weak = [b for b in fx["bars"] if b.get("strum") and any(e["conf"] < 0.5 for e in b["strum"]["events"])]
            strong = [b for b in fx["bars"] if b.get("strum") and b["strum"]["style"] == "strum" and b["strum"]["events"]
                      and all(e["conf"] >= 0.5 for e in b["strum"]["events"])]
            wl = lane(weak[0]["start"] + 0.001) if weak else []
            sl = lane(strong[0]["start"] + 0.001) if strong else []
            check("U-12b 實際刷點: a stroke with conf < 0.5 is drawn in --unsure (with its dashed .weak box), conf >= 0.5 is not",
                  bool(weak and strong) and any("unsure" in c for c, _ in wl)
                  and all(("unsure" in c) == ("weak" in c) for c, _ in wl if is_arrow(c)) and not any("unsure" in c for c, _ in sl),
                  ([c for c, _ in wl][:3], [c for c, _ in sl][:3]))
            ujs("setStrumMode('section')")
        else:
            print(f"  U-12 skipped: the strum fixture is made for test_song.wav ({fx['duration']} s), this audio is {adur:.1f} s")
        errs = [x for x in u.get_log("browser") if x["level"] == "SEVERE"]
        check("U-13 unsure chords: no severe console errors", not errs, str(errs)[:300])
        # CP-B (1): an old timeline (no conf, no strum) looks exactly like main
        ref, same = git_base("player.html")
        if ref is None:
            print("  U-14 skipped: no git (the page of main is not available)")
        else:
            # both pages side by side in one folder (Chrome may rasterise a page at another path a little differently)
            cmp_dir = tmpu / "cmp"
            cmp_dir.mkdir()
            (cmp_dir / "main.html").write_bytes(subprocess.run(["git", "-C", str(ROOT), "show", f"{ref}:player.html"], capture_output=True, check=True).stdout)
            shutil.copyfile(ROOT / "player.html", cmp_dir / "branch.html")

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
                u.set_window_size(1280, 1000)
                open_page(page, pold)
                seek(bars[ub]["start"] + 0.05)
                time.sleep(2.2)   # no toast left
                out = [grab()]
                ujs("document.querySelector('#chart').scrollIntoView()")
                frames()
                out.append(grab())
                u.set_window_size(390, 844)
                time.sleep(0.3)
                ujs("window.scrollTo(0, 0)")
                seek(bars[ub]["start"] + 0.06)
                out.append(grab())
                u.set_window_size(1280, 1000)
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
            print(f"  U-14 renders per page: {len(ra)}")
            for i, y in enumerate(b):
                y.save(shots / f"player_unsure_old_{i}.png")
            check(f"U-14 an old timeline (no conf, no strum): pixel-identical to main ({ref[:8]}{' = this page: compared with itself' if same else ''}): top, chart, mobile",
                  diffs == [None, None, None], str(diffs))
        # a screenshot with the marks, for eyeballing
        open_page(ROOT / "player.html", pconf)
        seek(bars[ub]["start"] + 0.05)
        time.sleep(2.2)
        ujs("document.querySelector('#chart').scrollIntoView({block:'end'})")
        frames()
        u.save_screenshot(str(shots / "player_unsure_desktop.png"))
    finally:
        u.quit()
        shutil.rmtree(tmpu, ignore_errors=True)


unsure_tests()

print(f"\n{len(fails)} failure(s)" if fails else "\nALL PASS")
sys.exit(1 if fails else 0)
