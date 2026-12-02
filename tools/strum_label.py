"""Label the strums of a real song by hand -> a strum truth file for tests/strum_eval.py.

    python tools/strum_label.py page TIMELINE [-o OUT.html] [--bars 6]
    python tools/strum_label.py snap TRUTH AUDIO [-o OUT] [--max-shift 0.06]
    python tools/strum_label.py check TRUTH

page   writes ONE offline HTML file (default: next to the timeline, <stem>.strum_label.html).
       Open it in a browser straight from disk (no server), pick the audio (best: the guitar
       stem <out-dir>/<stem>_work/guitar.wav; the song itself works too). For every section it
       shows --bars bars spread over the section: play a bar in a loop at 0.5x / 0.75x / 1x,
       click its slots (or type D / U / X / - on a slot) on the section's grid (8 / 12 / 16),
       tick "labelled" for a bar that has no strokes, set the section's representative pattern
       ("from bars" takes the most common labelled bar) and style. "Download" saves
       <stem>.strum_truth.json (docs/strum.md truth format: strokes at the slot times, the
       section patterns, and `regions` = the labelled bars, so unlabelled bars do not count).
       Work in progress stays in the browser (localStorage) and a saved truth can be loaded back.
       The page only reads numbers and section names from the timeline, inserts them as text,
       and allows nothing but its own inline script (CSP by hash); it never talks to a server.
snap   moves every stroke of a truth file to the attack of the nearest onset in AUDIO within
       --max-shift (labels are at grid slot times; real strokes are early or late by tens of
       ms). Optional: it uses a simple onset function, so check a few by ear.
check  prints what a truth file holds and whether it follows the format.

Score an analysis against it:  python tests/strum_eval.py <stem>.timeline.json <stem>.strum_truth.json -v
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import sys
from pathlib import Path

GRIDS = (8, 12, 16)
PAT_RE = re.compile(r"^[DUX-]+$")


# ------------------------------------------------------------------ page
def page_data(tl: dict, n_bars: int) -> dict:
    """What the page needs from a timeline: numbers and section names only."""
    ts = int(tl.get("time_signature", 4) or 4)
    sa = tl.get("strum_analysis") or {}
    song_grid = sa.get("grid") if sa.get("grid") in GRIDS else 8
    bars = []
    for i, b in enumerate(tl.get("bars", [])):
        bars.append({"i": i, "start": float(b["start"]), "end": float(b["end"]),
                     "beats": [float(x) for x in b.get("beats", [])],
                     "off": int(b.get("beat_offset", 0) or 0), "pickup": bool(b.get("pickup")),
                     "irregular": bool(b.get("irregular"))})
    secs = tl.get("sections") or [{"name": "Song", "start": bars[0]["start"] if bars else 0.0,
                                   "end": bars[-1]["end"] if bars else 0.0}]
    out = []
    for s in secs:
        mine = [b["i"] for b in bars if s["start"] - 1e-3 <= b["start"] < s["end"] - 1e-3]
        regular = [i for i in mine if not bars[i]["pickup"] and len(bars[i]["beats"]) == ts] or mine
        if len(regular) > n_bars:  # spread the sample over the section
            step = len(regular) / n_bars
            regular = [regular[int(k * step + step / 2)] for k in range(n_bars)]
        st = s.get("strum") if isinstance(s.get("strum"), dict) else {}
        g = st.get("grid") if st.get("grid") in GRIDS else song_grid
        out.append({"name": str(s.get("label") or s.get("name") or "?")[:60], "start": float(s["start"]),
                    "end": float(s["end"]), "bars": regular, "grid": g})
    return {"title": str(tl.get("title") or "")[:200], "ts": ts, "bars": bars, "sections": out}


def _hash(text: str) -> str:
    return "'sha256-%s'" % base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode()


def build_page(data: dict, stem: str) -> str:
    """The page: data as an inert JSON block (<, >, & escaped), the script allowed by its hash."""
    name = re.sub(r"[^\w.-]", "_", stem)[:80] or "song"  # goes into a JS string literal
    script = PAGE_JS.replace("@STEM@", name)
    blob = json.dumps(data, ensure_ascii=True).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    csp = (f"default-src 'none'; script-src {_hash(script)}; style-src {_hash(PAGE_CSS)}; media-src blob:; "
           "img-src 'none'; connect-src 'none'; base-uri 'none'; form-action 'none'")
    parts = {"CSP": csp, "CSS": PAGE_CSS, "DATA": blob, "JS": script}
    return re.sub(r"@(CSP|CSS|DATA|JS)@", lambda m: parts[m.group(1)], PAGE_HTML)  # one pass: no re-substitution


PAGE_CSS = """
:root{--bg:#fff;--fg:#1d1d1f;--mut:#6b6b70;--line:#d9d9de;--acc:#2f6fdb;--d:#1f7a45;--u:#b5531a;--x:#7a3fb0;--cur:#ffe9a8}
@media (prefers-color-scheme:dark){:root{--bg:#17171a;--fg:#ececf0;--mut:#9a9aa3;--line:#3a3a40;--acc:#7aa7ff;--d:#5fd08f;--u:#ff9a5c;--x:#c79bff;--cur:#5a4a12}}
body{background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,sans-serif;margin:0;padding:0 16px 48px}
header{position:sticky;top:0;background:var(--bg);border-bottom:1px solid var(--line);padding:10px 0;display:flex;flex-wrap:wrap;gap:8px 14px;align-items:center;z-index:2}
h1{font-size:17px;margin:0 8px 0 0}h2{font-size:16px;margin:22px 0 6px}
.mut{color:var(--mut);font-size:13px}
button,select,input{font:inherit;color:inherit;background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:3px 8px}
button.pri{background:var(--acc);color:#fff;border-color:var(--acc)}
.sec{border:1px solid var(--line);border-radius:10px;padding:8px 12px 12px;margin-top:14px}
.row{display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin:6px 0}
.slots{display:flex;flex-wrap:wrap;gap:2px}
.slot{width:30px;height:30px;padding:0;font-weight:600;font-family:ui-monospace,monospace}
.slot.beat{margin-left:8px}.slot.beat0{margin-left:0}
.slot.D{color:var(--d);border-color:var(--d)}.slot.U{color:var(--u);border-color:var(--u)}.slot.X{color:var(--x);border-color:var(--x)}
.slot.cur{background:var(--cur)}.slot:disabled{opacity:.3}
.pat{font-family:ui-monospace,monospace;width:13em}
.bad{border-color:#d33}
"""

PAGE_HTML = """<!doctype html>
<html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="@CSP@">
<title>刷法標註</title>
<style>@CSS@</style></head>
<body>
<header>
 <h1 id="title">刷法標註</h1>
 <label>音檔 <input type="file" id="file" accept="audio/*"></label>
 <label>速度 <select id="rate"><option value="0.5">0.5×</option><option value="0.75">0.75×</option><option value="1">1×</option></select></label>
 <label><input type="checkbox" id="loop" checked> 循環</label>
 <button id="stop">停止</button>
 <button id="dl" class="pri">下載標準答案</button>
 <label class="mut">載入已存的標註 <input type="file" id="load" accept=".json,application/json"></label>
 <span id="status" class="mut"></span>
</header>
<p class="mut">點格子切換 - → D → U → X（悶音），或在格子上按 D／U／X／-（空白鍵也是 -）。沒有刷的小節請勾「已標」，沒勾的小節不計分。
建議音檔選分析資料夾裡的 <code>&lt;歌名&gt;_work/guitar.wav</code>（吉他分離軌）。進度會暫存在這個瀏覽器。</p>
<main id="main"></main>
<script type="application/json" id="data">@DATA@</script>
<script>@JS@</script>
</body></html>
"""

PAGE_JS = r"""
"use strict";
const DATA = JSON.parse(document.getElementById("data").textContent);
const STEM = "@STEM@";
const TS = DATA.ts, GRIDS = [8, 12, 16];
const KEY = "strum_label:" + STEM + ":" + DATA.bars.length + ":" + (DATA.bars.length ? DATA.bars[0].start.toFixed(2) : "");
const audio = new Audio();
let state = {bars: {}, sections: {}};   // bars[i] = {grid, slots: "D-DU...", done}; sections[k] = {grid, pattern, style}
let playing = null;                     // {bar, el}

function el(tag, attrs, text) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, v);
  if (text !== undefined) e.textContent = text;
  return e;
}
function perBeat(g) { return g / 4; }
function slotCount(b, g) { return perBeat(g) * Math.max(b.beats.length + b.off, TS); }
function barSlots(b, g) {          // autostrum/grid.py bar_slots (straight)
  const n = perBeat(g), out = new Array(slotCount(b, g)).fill(null);
  const frac = n === 2 ? [0, 0.5] : n === 4 ? [0, 0.25, 0.5, 0.75] : [0, 1 / 3, 2 / 3];
  b.beats.forEach((t0, i) => {
    const t1 = i + 1 < b.beats.length ? b.beats[i + 1] : b.end;
    for (let j = 0; j < n; j++) out[(i + b.off) * n + j] = t0 + frac[j] * (t1 - t0);
  });
  return out;
}
function pendulum(g, k) { return perBeat(g) === 3 ? (k % 3 === 0 ? "D" : "U") : (k % 2 === 0 ? "D" : "U"); }
function fmtT(t) { const m = Math.floor(t / 60); return m + ":" + (t - 60 * m).toFixed(1).padStart(4, "0"); }
function save() { try { localStorage.setItem(KEY, JSON.stringify(state)); } catch (e) { /* private mode */ } }
function status(msg) { document.getElementById("status").textContent = msg; }

function barState(i, g) {
  const b = DATA.bars[i];
  let s = state.bars[i];
  if (!s || s.grid !== g) {
    const n = slotCount(b, g);
    s = {grid: g, slots: "-".repeat(n), done: false};
    state.bars[i] = s;
  }
  return s;
}
function secState(k) {
  if (!state.sections[k]) state.sections[k] = {grid: DATA.sections[k].grid, pattern: "", style: "strum"};
  return state.sections[k];
}

function render() {
  const main = document.getElementById("main");
  main.replaceChildren();
  DATA.sections.forEach((sec, k) => main.appendChild(renderSection(sec, k)));
}

function renderSection(sec, k) {
  const ss = secState(k);
  const box = el("section", {class: "sec"});
  box.appendChild(el("h2", {}, sec.name));
  box.appendChild(el("div", {class: "mut"}, fmtT(sec.start) + " – " + fmtT(sec.end) + "，抽 " + sec.bars.length + " 小節"));
  const ctl = el("div", {class: "row"});
  const gsel = el("select", {"aria-label": "格線"});
  for (const g of GRIDS) {
    const o = el("option", {value: String(g)}, g === 8 ? "8 分" : g === 16 ? "16 分" : "三連音（12）");
    if (g === ss.grid) o.selected = true;
    gsel.appendChild(o);
  }
  gsel.addEventListener("change", () => { ss.grid = Number(gsel.value); save(); render(); });
  const style = el("select", {"aria-label": "樣式"});
  for (const [v, t] of [["strum", "刷奏"], ["arpeggio", "分解"], ["mixed", "混合"], ["none", "沒有吉他"]]) {
    const o = el("option", {value: v}, t);
    if (v === ss.style) o.selected = true;
    style.appendChild(o);
  }
  style.addEventListener("change", () => { ss.style = style.value; save(); });
  const pat = el("input", {class: "pat", placeholder: "代表刷法，例 D-DU-UDU", "aria-label": "代表刷法"});
  pat.value = ss.pattern;
  const n = TS * perBeat(ss.grid);
  const check = () => {
    const v = pat.value.trim().toUpperCase();
    const ok = v === "" || (/^[DUX-]+$/.test(v) && v.length === n);
    pat.classList.toggle("bad", !ok);
    if (ok) { ss.pattern = v; save(); }
  };
  pat.addEventListener("input", check);
  const fromBars = el("button", {}, "取最常見的小節");
  fromBars.addEventListener("click", () => {
    const cnt = {};
    for (const i of sec.bars) {
      const bs = state.bars[i];
      if (bs && bs.done && bs.grid === ss.grid) {
        const p = bs.slots.slice(DATA.bars[i].off * perBeat(ss.grid)).padStart(n, "-").slice(0, n);
        cnt[p] = (cnt[p] || 0) + 1;
      }
    }
    const best = Object.entries(cnt).sort((a, b) => b[1] - a[1])[0];
    if (best) { pat.value = best[0]; check(); } else status("這段還沒有標好的小節");
  });
  ctl.append("格線 ", gsel, " 樣式 ", style, " 代表刷法 ", pat, fromBars);
  box.appendChild(ctl);
  for (const i of sec.bars) box.appendChild(renderBar(i, ss.grid));
  return box;
}

function renderBar(i, g) {
  const b = DATA.bars[i], bs = barState(i, g);
  const row = el("div", {class: "row"});
  const play = el("button", {"aria-label": "播放第 " + (i + 1) + " 小節"}, "▶");
  play.addEventListener("click", () => playBar(i, row));
  const done = el("input", {type: "checkbox", "aria-label": "已標"});
  done.checked = bs.done;
  done.addEventListener("change", () => { bs.done = done.checked; save(); });
  const slots = el("div", {class: "slots"});
  const times = barSlots(b, g), per = perBeat(g);
  const set = (k, sym, btn) => {
    bs.slots = bs.slots.slice(0, k) + sym + bs.slots.slice(k + 1);
    btn.textContent = sym; btn.className = slotClass(k, per, sym);
    bs.done = true; done.checked = true; save();
  };
  times.forEach((t, k) => {
    const sym = bs.slots[k] || "-";
    const btn = el("button", {class: slotClass(k, per, sym), "data-k": String(k),
                              title: t === null ? "" : fmtT(t) + "（往下刷位置：" + pendulum(g, k) + "）"}, sym);
    if (t === null) btn.disabled = true;
    btn.addEventListener("click", () => {
      const order = ["-", "D", "U", "X"];
      set(k, order[(order.indexOf(bs.slots[k]) + 1) % 4], btn);
    });
    btn.addEventListener("keydown", (ev) => {
      const m = {d: "D", u: "U", x: "X", "-": "-", " ": "-", backspace: "-"}[ev.key.toLowerCase()];
      if (m) {
        ev.preventDefault(); set(k, m, btn);
        const nxt = slots.children[k + 1]; if (nxt && !nxt.disabled) nxt.focus();
      } else if (ev.key === "ArrowRight" || ev.key === "ArrowLeft") {
        const nx = slots.children[k + (ev.key === "ArrowRight" ? 1 : -1)]; if (nx) nx.focus();
      }
    });
    slots.appendChild(btn);
  });
  const copy = el("button", {title: "複製這段上一個抽樣小節"}, "同上");
  copy.addEventListener("click", () => {
    const sec = DATA.sections.find((s) => s.bars.includes(i)), at = sec.bars.indexOf(i);
    if (at < 1) return;
    const prev = state.bars[sec.bars[at - 1]];
    if (!prev || prev.grid !== g || prev.slots.length !== bs.slots.length) return;
    bs.slots = prev.slots; bs.done = true; save(); render();
  });
  const clear = el("button", {}, "清除");
  clear.addEventListener("click", () => { bs.slots = "-".repeat(bs.slots.length); bs.done = false; save(); render(); });
  row.append(play, el("span", {class: "mut"}, "第 " + (i + 1) + " 小節 " + fmtT(b.start)), slots, done, "已標", copy, clear);
  return row;
}
function slotClass(k, per, sym) {
  return "slot " + (sym !== "-" ? sym : "") + (k % per === 0 ? (k === 0 ? " beat0" : " beat") : "");
}

function playBar(i, row) {
  if (!audio.src) { status("先選音檔"); return; }
  const b = DATA.bars[i];
  playing = {bar: i, row: row};
  audio.playbackRate = Number(document.getElementById("rate").value);
  audio.currentTime = Math.max(0, b.start - 0.05);
  audio.play().catch(() => status("無法播放這個音檔"));
}
function tick() {
  if (playing && !audio.paused) {
    const b = DATA.bars[playing.bar], t = audio.currentTime;
    if (t >= b.end) {
      if (document.getElementById("loop").checked) audio.currentTime = Math.max(0, b.start - 0.05);
      else { audio.pause(); }
    }
    const g = (state.bars[playing.bar] || {}).grid || 8, times = barSlots(b, g);
    let cur = -1;
    times.forEach((s, k) => { if (s !== null && s <= t + 0.01) cur = k; });
    for (const btn of playing.row.querySelectorAll(".slot")) btn.classList.toggle("cur", Number(btn.dataset.k) === cur);
  }
  requestAnimationFrame(tick);
}

function truth() {
  const strums = [], regions = [], sections = [];
  const ids = Object.keys(state.bars).map(Number).sort((a, b) => a - b);
  for (const i of ids) {
    const bs = state.bars[i], b = DATA.bars[i];
    if (!bs.done) continue;
    const sec = DATA.sections.find((s) => s.bars.includes(i));
    if (!sec || secState(DATA.sections.indexOf(sec)).grid !== bs.grid) continue;
    const times = barSlots(b, bs.grid);
    [...bs.slots].forEach((sym, k) => {
      if (sym === "-" || times[k] === null) return;
      strums.push({time: Math.round(times[k] * 1e4) / 1e4, dir: sym === "X" ? pendulum(bs.grid, k) : sym,
                   kind: sym === "X" ? "mute" : "strum", bar: i, slot: k, grid: bs.grid});
    });
    const last = regions[regions.length - 1];
    if (last && Math.abs(last[1] - b.start) < 1e-6) last[1] = b.end; else regions.push([b.start, b.end]);
  }
  DATA.sections.forEach((sec, k) => {
    const ss = secState(k);
    const s = {name: sec.name, start: sec.start, end: sec.end, style: ss.style};
    if (ss.pattern) { s.pattern = ss.pattern; s.grid = ss.grid; }
    if (ss.pattern || ss.style !== "strum") sections.push(s);
  });
  strums.sort((a, b) => a.time - b.time);
  return {version: 1, source: "tools/strum_label.py (manual labels; stroke times are grid slots)",
          title: DATA.title, time_signature: TS, strums: strums, sections: sections, regions: regions};
}
function loadTruth(d) {
  if (!d || !Array.isArray(d.strums)) throw new Error("not a strum truth file");
  const next = {bars: {}, sections: {}};
  for (const s of d.strums) {
    const i = s.bar, g = s.grid, b = DATA.bars[i];
    if (!Number.isInteger(i) || !b || !GRIDS.includes(g) || !Number.isInteger(s.slot)) continue;
    const bs = next.bars[i] || (next.bars[i] = {grid: g, slots: "-".repeat(slotCount(b, g)), done: true});
    const sym = s.kind === "mute" ? "X" : (s.dir === "U" ? "U" : "D");
    if (bs.grid === g && s.slot >= 0 && s.slot < bs.slots.length)
      bs.slots = bs.slots.slice(0, s.slot) + sym + bs.slots.slice(s.slot + 1);
  }
  for (const r of d.regions || []) {
    DATA.bars.forEach((b, i) => {
      if (b.start >= r[0] - 1e-3 && b.end <= r[1] + 1e-3 && !next.bars[i]) {
        const sec = DATA.sections.find((s) => s.bars.includes(i));
        if (sec) next.bars[i] = {grid: sec.grid, slots: "-".repeat(slotCount(b, sec.grid)), done: true};
      }
    });
  }
  (d.sections || []).forEach((s) => {
    const k = DATA.sections.findIndex((x) => Math.abs(x.start - s.start) < 0.05);
    if (k < 0) return;
    const p = typeof s.pattern === "string" && /^[DUX-]+$/.test(s.pattern) ? s.pattern : "";
    next.sections[k] = {grid: GRIDS.includes(s.grid) ? s.grid : DATA.sections[k].grid, pattern: p,
                        style: ["strum", "arpeggio", "mixed", "none"].includes(s.style) ? s.style : "strum"};
  });
  for (const [i, bs] of Object.entries(next.bars)) {   // a section's grid follows its labelled bars
    const k = DATA.sections.findIndex((s) => s.bars.includes(Number(i)));
    if (k >= 0 && !next.sections[k]) next.sections[k] = {grid: bs.grid, pattern: "", style: "strum"};
  }
  state = next; save(); render();
}

document.getElementById("title").textContent = "刷法標註：" + (DATA.title || STEM);
document.getElementById("file").addEventListener("change", (ev) => {
  const f = ev.target.files[0];
  if (!f) return;
  if (audio.src) URL.revokeObjectURL(audio.src);
  audio.src = URL.createObjectURL(f);
  status("音檔：" + f.name);
});
document.getElementById("rate").addEventListener("change", (ev) => { audio.playbackRate = Number(ev.target.value); });
document.getElementById("stop").addEventListener("click", () => { audio.pause(); playing = null; });
document.getElementById("dl").addEventListener("click", () => {
  const t = truth();
  const url = URL.createObjectURL(new Blob([JSON.stringify(t, null, 1)], {type: "application/json"}));
  const a = el("a", {href: url, download: STEM + ".strum_truth.json"});
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  status("已下載：" + t.strums.length + " 個刷點、" + t.regions.length + " 段標註範圍");
});
document.getElementById("load").addEventListener("change", (ev) => {
  const f = ev.target.files[0];
  if (!f) return;
  f.text().then((txt) => { loadTruth(JSON.parse(txt)); status("已載入 " + f.name); })
         .catch(() => status("這不是刷法標準答案檔"));
});
try { const s = JSON.parse(localStorage.getItem(KEY) || "null"); if (s && s.bars && s.sections) state = s; } catch (e) { /* none */ }
render();
requestAnimationFrame(tick);
"""


def cmd_page(a):
    tl = json.loads(a.timeline.read_text(encoding="utf-8"))
    stem = a.timeline.name.replace(".timeline.json", "") if a.timeline.name.endswith(".timeline.json") else a.timeline.stem
    data = page_data(tl, a.bars)
    out = a.out or a.timeline.with_name(f"{stem}.strum_label.html")
    out.write_text(build_page(data, stem), encoding="utf-8", newline="\n")
    n = sum(len(s["bars"]) for s in data["sections"])
    print(f"wrote {out} ({len(data['sections'])} sections, {n} bars to label). Open it in a browser; "
          f"save the result as {stem}.strum_truth.json")
    return 0


# ------------------------------------------------------------------ snap / check
def cmd_snap(a):
    import librosa
    import numpy as np

    d = json.loads(a.truth.read_text(encoding="utf-8"))
    sr, hop = 22050, 64
    y, _ = librosa.load(str(a.audio), sr=sr, mono=True)
    env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop, lag=2, max_size=3)
    ft = librosa.frames_to_time(np.arange(len(env)), sr=sr, hop_length=hop)
    ref = float(np.percentile(env, 99)) or 1.0
    moved = []
    for s in d.get("strums", []):
        t = float(s["time"])
        lo, hi = np.searchsorted(ft, t - a.max_shift), np.searchsorted(ft, t + a.max_shift, side="right")
        if hi <= lo:
            continue
        j = lo + int(np.argmax(env[lo:hi]))
        if env[j] < a.min_strength * ref:
            continue
        i = j
        while i > 0 and j - i < 12 and env[i - 1] < env[i]:  # back to the foot of the rise
            i -= 1
        new = float(ft[i])
        s["grid_time"] = s.get("grid_time", t)
        s["time"] = round(new, 4)
        moved.append(new - t)
    d["strums"].sort(key=lambda s: s["time"])
    d["snapped"] = {"audio": a.audio.name, "max_shift": a.max_shift, "moved": len(moved)}
    out = a.out or a.truth
    out.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    if moved:
        m = np.abs(np.array(moved)) * 1000
        print(f"wrote {out}: {len(moved)}/{len(d['strums'])} strokes moved, median {np.median(m):.0f} ms, "
              f"max {m.max():.0f} ms")
    else:
        print(f"wrote {out}: nothing moved")
    return 0


def check_truth(d: dict) -> list[str]:
    errs = []
    if not isinstance(d.get("strums"), list):
        return ["no strums list"]
    last = -1.0
    for j, s in enumerate(d["strums"]):
        t = s.get("time")
        if not isinstance(t, (int, float)):
            errs.append(f"strums[{j}].time {t!r}")
            continue
        if t < last:
            errs.append(f"strums[{j}] not in time order")
        last = t
        kind = s.get("kind") or ("mute" if s.get("mute") else "strum")
        if kind not in ("strum", "mute", "pluck"):
            errs.append(f"strums[{j}].kind {kind!r}")
        if s.get("dir") not in ("D", "U", None):
            errs.append(f"strums[{j}].dir {s.get('dir')!r}")
    ts = int(d.get("time_signature", 4) or 4)
    for k, s in enumerate(d.get("sections", [])):
        if not (isinstance(s.get("start"), (int, float)) and isinstance(s.get("end"), (int, float)) and s["start"] < s["end"]):
            errs.append(f"sections[{k}] start / end")
        p = s.get("pattern")
        if p is not None:
            g = s.get("grid", 8)
            if not (isinstance(p, str) and PAT_RE.match(p)):
                errs.append(f"sections[{k}].pattern {p!r}")
            elif g not in GRIDS or len(p) != ts * g // 4:
                errs.append(f"sections[{k}].pattern {p!r} is not one bar of grid {g!r} in {ts}/4")
        if s.get("style") not in (None, "strum", "arpeggio", "mixed", "none"):
            errs.append(f"sections[{k}].style {s.get('style')!r}")
    for r in d.get("regions") or []:
        if not (isinstance(r, list) and len(r) == 2 and r[0] < r[1]):
            errs.append(f"regions {r!r}")
    return errs


def cmd_check(a):
    d = json.loads(a.truth.read_text(encoding="utf-8"))
    errs = check_truth(d)
    st = d.get("strums", [])
    kinds = {}
    for s in st:
        k = s.get("kind") or ("mute" if s.get("mute") else "strum")
        kinds[k] = kinds.get(k, 0) + 1
    dirs = {x: sum(1 for s in st if s.get("dir") == x) for x in ("D", "U")}
    regions = d.get("regions")
    span = sum(r[1] - r[0] for r in regions) if regions else None
    print(f"{a.truth.name}: {len(st)} strokes {kinds}, D {dirs['D']} / U {dirs['U']}, "
          f"{len(d.get('sections', []))} sections"
          + (f", {len(regions)} labelled regions ({span:.0f} s)" if regions else ", no regions (the whole song counts)"))
    for s in d.get("sections", []):
        print(f"  {s.get('name', '?'):<14} {s.get('start', 0):7.2f}-{s.get('end', 0):7.2f}  "
              f"{s.get('style', '-'):<9} {s.get('pattern') or '-'} ({s.get('grid', '-')})")
    print("format OK" if not errs else f"{len(errs)} problem(s):\n  " + "\n  ".join(errs[:20]))
    return 1 if errs else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("page", help="write the offline labelling page for a timeline")
    p.add_argument("timeline", type=Path)
    p.add_argument("-o", "--out", type=Path)
    p.add_argument("--bars", type=int, default=6, help="bars to label per section (spread over it)")
    s = sub.add_parser("snap", help="move labelled strokes to the nearest onset")
    s.add_argument("truth", type=Path)
    s.add_argument("audio", type=Path)
    s.add_argument("-o", "--out", type=Path)
    s.add_argument("--max-shift", type=float, default=0.06)
    s.add_argument("--min-strength", type=float, default=0.05, help="onset peak vs the song's 99th percentile")
    c = sub.add_parser("check", help="summary and format check of a truth file")
    c.add_argument("truth", type=Path)
    a = ap.parse_args(argv)
    return {"page": cmd_page, "snap": cmd_snap, "check": cmd_check}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
