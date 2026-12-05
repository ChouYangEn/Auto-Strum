"""Output files of an analysis: timeline.json, LRC (enhanced), ASS (\\kf karaoke) and Mustisheet .mst.

``build_*`` return the text (the export page generates files on the fly from them, see
autostrum/exporters/); ``write_*`` write the same text to a file (analyze.py). Chord placement
lives in autostrum/sheet.py (``place_chords``), shared with the other chord formats.
"""
from __future__ import annotations

import json
from pathlib import Path

from .sheet import chord_events, mst_body, place_chords  # noqa: F401  (chord_events: public API)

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
    # number repeated names: Verse, Verse 2 ... (a name that already ends in a digit - "Chorus 1",
    # "Verse 2" - is repeated as it is: "Verse 1 2" would read as a third verse)
    seen = {}
    for r in out:
        seen[r["name"]] = seen.get(r["name"], 0) + 1
        numbered = r["name"][-1:].isdigit()
        r["label"] = r["name"] if seen[r["name"]] == 1 or numbered else f"{r['name']} {seen[r['name']]}"
    return out


# ------------------------------------------------------------------ writers
def write_timeline(path: Path, tl: dict):
    Path(path).write_text(json.dumps(tl, ensure_ascii=False, indent=1), encoding="utf-8")


def build_lrc(tl: dict, words: bool = True) -> str:
    """Enhanced LRC (a <mm:ss.xx> stamp before every word); words=False: one stamp per line."""
    out = [f"[ti:{tl.get('title', '')}]", "[re:AutoStrum]", f"[length:{_lrc_t(tl['duration'])[:5]}]"]
    for ln in tl["lyrics"]:
        w = ln["words"]
        if not w:
            continue
        if words:
            body = "".join(f"<{_lrc_t(x['start'])}>{x['text']}" for x in w)
            out.append(f"[{_lrc_t(w[0]['start'])}]{body}<{_lrc_t(w[-1]['end'])}>")
        else:
            out.append(f"[{_lrc_t(w[0]['start'])}]" + "".join(x["text"] for x in w))
    return "\n".join(out) + "\n"


def write_lrc(path: Path, tl: dict):
    Path(path).write_text(build_lrc(tl), encoding="utf-8")


def build_ass(tl: dict, font="Microsoft JhengHei") -> str:
    """ASS karaoke subtitles (\\kf: every word fills while it is sung), two alternating rows."""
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
    return head + "\n".join(rows) + "\n"


def write_ass(path: Path, tl: dict, font="Microsoft JhengHei"):
    Path(path).write_text(build_ass(tl, font), encoding="utf-8-sig")


def build_mst(tl: dict) -> str:
    """Mustisheet text: header + lyrics with [Chord] before the syllable it is played on.
    The reference for player.html buildMst / show.html sheetMst (the e2e tests compare them)."""
    ts = tl.get("time_signature", 4)
    head = [
        f"title: {tl.get('title', '')}",
        f"key: {tl.get('key', '')}",
        f"time: {ts}/4",
        f"tempo: {int(round(tl.get('tempo', 90)))}",
        f"capo: {tl.get('capo', 0)}",
        f"strum: {tl.get('strum', DEFAULT_STRUM)}",
        "",
    ]
    return "\n".join(head + mst_body(place_chords(tl)["groups"])) + "\n"


def write_mst(path: Path, tl: dict):
    Path(path).write_text(build_mst(tl), encoding="utf-8")
