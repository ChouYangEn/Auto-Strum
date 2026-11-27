"""Step A5: timeline.json, LRC (enhanced), ASS (\\kf karaoke) and Mustisheet .mst."""
from __future__ import annotations

import json
from pathlib import Path

DEFAULT_STRUM = "D-DU-UDU"


# ------------------------------------------------------------------ helpers
def _lrc_t(t):
    t = max(0.0, t)
    m = int(t // 60)
    return f"{m:02d}:{t - 60 * m:05.2f}"


def _ass_t(t):
    t = max(0.0, t)
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def chord_events(bars):
    """(time, chord) at every chord change (consecutive duplicates removed, N dropped)."""
    ev, last = [], None
    for bar in bars:
        for ch in bar.get("chord_changes") or [{"at_beat": 0, "chord": bar.get("chord", "N")}]:
            ab = min(int(ch.get("at_beat", 0)), len(bar["beats"]) - 1)
            t = bar["beats"][ab]
            c = ch["chord"]
            if c in ("N", "", None):
                last = None
                continue
            if c != last:
                ev.append((t, c))
                last = c
    return ev


def compute_sections(lyrics, bars, duration):
    """Contiguous section runs (by lyric section label) -> loop regions snapped to bars."""
    def bar_start_at(t):
        cand = [b["start"] for b in bars if b["start"] <= t + 1e-6]
        return cand[-1] if cand else 0.0

    runs = []
    for ln in lyrics:
        if not ln["words"]:
            continue
        name = ln.get("section") or "Song"
        t = ln["words"][0]["start"]
        if not runs or runs[-1]["name"] != name:
            runs.append({"name": name, "start": round(bar_start_at(t), 3)})
    out = []
    if runs and bars and runs[0]["start"] - bars[0]["start"] > 4.0:
        out.append({"name": "Intro", "start": 0.0})
    out += runs
    for i, r in enumerate(out):
        r["end"] = out[i + 1]["start"] if i + 1 < len(out) else round(duration, 3)
    # number repeated names: Verse, Verse 2 ...
    seen = {}
    for r in out:
        seen[r["name"]] = seen.get(r["name"], 0) + 1
        r["label"] = r["name"] if seen[r["name"]] == 1 else f"{r['name']} {seen[r['name']]}"
    return out


# ------------------------------------------------------------------ writers
def write_timeline(path: Path, tl: dict):
    Path(path).write_text(json.dumps(tl, ensure_ascii=False, indent=1), encoding="utf-8")


def write_lrc(path: Path, tl: dict):
    out = [f"[ti:{tl.get('title', '')}]", "[re:AutoStrum]", f"[length:{_lrc_t(tl['duration'])[:5]}]"]
    for ln in tl["lyrics"]:
        w = ln["words"]
        if not w:
            continue
        body = "".join(f"<{_lrc_t(x['start'])}>{x['text']}" for x in w)
        out.append(f"[{_lrc_t(w[0]['start'])}]{body}<{_lrc_t(w[-1]['end'])}>")
    Path(path).write_text("\n".join(out) + "\n", encoding="utf-8")


def write_ass(path: Path, tl: dict, font="Microsoft JhengHei"):
    head = f"""[Script Info]
Title: {tl.get('title', '')}
ScriptType: v4.00+
PlayResX: 1280
PlayResY: 720
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: KaraokeA,{font},56,&H0000C8FF,&H00FFFFFF,&H00202020,&H80000000,-1,0,0,0,100,100,0,0,1,3,1,2,40,40,130,1
Style: KaraokeB,{font},56,&H0000C8FF,&H00FFFFFF,&H00202020,&H80000000,-1,0,0,0,100,100,0,0,1,3,1,2,40,40,50,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    rows = []
    prev_end = 0.0
    lines = [l for l in tl["lyrics"] if l["words"]]
    for i, ln in enumerate(lines):
        w = ln["words"]
        first, last = w[0]["start"], w[-1]["end"]
        show = max(prev_end if i % 2 == 0 else 0.0, first - 1.5, 0.0)
        show = min(show, first)
        hide = last + 0.4
        if i + 1 < len(lines):
            hide = min(max(hide, last + 0.1), max(last + 0.1, lines[i + 1]["words"][0]["start"] + 0.5))
        parts, cur = [], int(round(show * 100))
        lead = int(round(first * 100)) - cur
        if lead > 0:
            parts.append(f"{{\\k{lead}}}")
            cur += lead
        for j, x in enumerate(w):
            s = int(round(x["start"] * 100))
            if s > cur:
                parts.append(f"{{\\k{s - cur}}}")
                cur = s
            e = int(round(x["end"] * 100))
            if j + 1 < len(w):
                e = min(e, int(round(w[j + 1]["start"] * 100)))
            d = max(1, e - cur)
            text = x["text"].replace("{", "(").replace("}", ")")
            parts.append(f"{{\\kf{d}}}{text}")
            cur += d
        style = "KaraokeA" if i % 2 == 0 else "KaraokeB"
        rows.append(f"Dialogue: 0,{_ass_t(show)},{_ass_t(hide)},{style},,0,0,0,karaoke,{''.join(parts)}")
        prev_end = hide
    Path(path).write_text(head + "\n".join(rows) + "\n", encoding="utf-8-sig")


def build_mst(tl: dict) -> str:
    bars = tl["bars"]
    ts = tl.get("time_signature", 4)
    beat = 60.0 / max(30.0, float(tl.get("tempo", 90)))
    tol = 0.6 * beat
    bar_len = beat * ts
    head = [
        f"title: {tl.get('title', '')}",
        f"key: {tl.get('key', '')}",
        f"time: {ts}/4",
        f"tempo: {int(round(tl.get('tempo', 90)))}",
        f"capo: {tl.get('capo', 0)}",
        f"strum: {tl.get('strum', DEFAULT_STRUM)}",
        "",
    ]
    lines = [l for l in tl["lyrics"] if l["words"]]
    events = chord_events(bars)
    inline = [[] for _ in lines]  # per line: (token_index | len(words) for line end, chord)
    pre = [[] for _ in lines]     # chord-only line printed before line i (Intro / Interlude)
    post = []                     # chord-only line after the last line (Outro)
    gaps = {}                     # gap index g (= index of the following line) -> events
    for t, c in events:
        i = next((k for k, l in enumerate(lines)
                  if l["words"][0]["start"] - tol <= t <= l["words"][-1]["end"] + tol), None)
        if i is not None:  # inside a sung line: before the first word starting at/after it
            w = lines[i]["words"]
            k = next((j for j, x in enumerate(w) if x["start"] >= t - tol), len(w))
            inline[i].append((k, c))
            continue
        g = next((k for k, l in enumerate(lines) if l["words"][0]["start"] > t), len(lines))
        gaps.setdefault(g, []).append((t, c))
    for g, evs in gaps.items():
        ns = lines[g]["words"][0]["start"] if g < len(lines) else None
        pe = lines[g - 1]["words"][-1]["end"] if g > 0 else None
        has_start = any(k == 0 for k, _ in inline[g]) if g < len(lines) else True
        if ns is not None and not has_start and ns - evs[-1][0] <= bar_len + tol:
            inline[g].insert(0, (0, evs[-1][1]))  # the chord still sounding when the line starts
            evs = evs[:-1]
        for t, c in evs:
            if pe is not None and t - pe <= bar_len:
                inline[g - 1].append((len(lines[g - 1]["words"]), c))
            elif g < len(lines):
                pre[g].append(c)
            else:
                post.append(c)

    def chord_line(cs):
        rows = []
        for k in range(0, len(cs), 8):
            rows.append(" ".join(f"[{c}]" for c in cs[k:k + 8]))
        return rows

    body, section = [], None
    for i, ln in enumerate(lines):
        if pre[i]:
            body.append("[Intro]" if i == 0 else "[Interlude]")
            body += chord_line(pre[i])
            section = None
        sec = ln.get("section")
        if sec and sec != section:
            if body and body[-1] != "":
                body.append("")
            body.append(f"[{sec}]")
            section = sec
        w = ln["words"]
        ins = {}
        for k, c in inline[i]:
            ins.setdefault(k, []).append(c)
        s = ""
        for j, x in enumerate(w):
            for c in ins.get(j, []):
                s += f"[{c}]"
            s += x["text"]
        if len(w) in ins:
            s += " " + "".join(f"[{c}]" for c in ins[len(w)])
        body.append(s)
    if post:
        body += ["", "[Outro]"] + chord_line(post)
    return "\n".join(head + body) + "\n"


def write_mst(path: Path, tl: dict):
    Path(path).write_text(build_mst(tl), encoding="utf-8")
