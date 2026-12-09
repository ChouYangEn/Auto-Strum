"""Core formats that need no extra package: .mst, LRC, ASS, TXT lyrics, timeline.json, MP3 (original).

They are produced on the fly from the current timeline and the chosen options (the files that
analyze.py wrote next to the song are not used).
"""
from __future__ import annotations

import json

from ..export import build_ass, build_lrc, build_mst
from ..sheet import lyric_blocks
from . import Exporter, Option, chord_timeline, key_options


def _fmt_dur(s) -> str:
    s = int(round(s or 0))
    return f"{s // 60}:{s % 60:02d}"


# ------------------------------------------------------------------ .mst
def _mst(song, opts, ctx):
    return build_mst(chord_timeline(song, opts))


# ------------------------------------------------------------------ LRC / ASS
def _lrc(song, opts, ctx):
    return build_lrc(song.export_timeline(), words=opts["words"])


def _lrc_info(song, opts):
    n = sum(1 for ln in song.timeline()["lyrics"] if ln.get("words"))
    return f"{n} 句・{'逐字時間' if opts['words'] else '每句一個時間'}"


def _ass(song, opts, ctx):
    return build_ass(song.export_timeline()).encode("utf-8-sig")  # BOM: what analyze.py writes, players like it


def _ass_info(song, opts):
    n = sum(1 for ln in song.timeline()["lyrics"] if ln.get("words"))
    return f"{n} 句・1280×720・微軟正黑體"


# ------------------------------------------------------------------ TXT
def build_txt(blocks, labels: bool = True, per_page: int = 0) -> str:
    """Plain lyrics in sung order: a blank line between sections (= a new slide in ProPresenter /
    FreeShow), optional [Section] labels, optional extra blank line every ``per_page`` lines."""
    out = []
    for b in blocks:
        if out:
            out.append("")
        if labels and b["label"]:
            out.append(f"[{b['label']}]")
        for i, line in enumerate(b["lines"]):
            if per_page and i and i % per_page == 0:
                out.append("")
            out.append(line)
    return "\n".join(out) + "\n" if out else ""


def _txt(song, opts, ctx):
    return build_txt(lyric_blocks(song.lyric_lines()), opts["labels"], opts["per_page"])


def _txt_info(song, opts):
    lines = song.lyric_lines()
    src = "" if song.has_timeline else "・來自歌詞檔（尚未分析）"
    return f"{len(lines)} 行・{len(lyric_blocks(lines))} 段{src}"


# ------------------------------------------------------------------ timeline.json / MP3
def _timeline(song, opts, ctx):
    return json.dumps(song.timeline(), ensure_ascii=False, indent=1)


def _timeline_name(song, opts):
    return f"{song.title[:90]}.timeline"


def _mp3(song, opts, ctx):
    return song.audio_path


def _mp3_info(song, opts):
    d = song.meta.get("duration")
    try:
        mb = song.audio_path.stat().st_size / 2**20
    except OSError:
        mb = 0
    return (f"{_fmt_dur(d)}・" if isinstance(d, (int, float)) else "") + f"{mb:.1f} MB"


EXPORTERS = [
    Exporter(id="mst", group="sheet", label=".mst", kind="歌譜", ext="mst", order=70,
             desc="Mustisheet 吉他譜（和弦標在字前）", needs=("timeline",), options=key_options(),
             build=_mst),
    Exporter(id="mp3", group="media", label="MP3 原曲", kind="原曲", ext="mp3", order=10,
             desc="下載的原始音檔（練唱、練團用）", needs=("audio",), preview="audio",
             build=_mp3, info=_mp3_info),
    Exporter(id="txt", group="lyrics", label="純文字 TXT", kind="歌詞", ext="txt", order=20,
             desc="給 ProPresenter、FreeShow，或直接貼上", needs=("lyrics",), build=_txt, info=_txt_info,
             options=[Option("labels", "段落標籤", "bool", True, section="內容",
                             help="每段前面加 [Verse 1]、[Chorus]"),
                      Option("per_page", "每頁行數", "choice", 0, section="內容",
                             choices=[(0, "不分頁"), (2, "2 行"), (4, "4 行")],
                             help="多加空行分頁（放映軟體以空行換頁）；不分頁＝一段一頁")]),
    Exporter(id="lrc", group="lyrics", label="LRC", kind="歌詞", ext="lrc", order=50,
             desc="音樂播放器歌詞", needs=("timeline",), build=_lrc, info=_lrc_info,
             options=[Option("words", "逐字時間", "bool", True, section="內容",
                             help="關掉＝每句只有一個時間，舊的播放器也能讀")]),
    Exporter(id="ass", group="lyrics", label="ASS", kind="卡拉OK字幕", ext="ass", order=60,
             desc="卡拉OK字幕（逐字變色），給 VLC 或剪輯軟體", needs=("timeline",), build=_ass, info=_ass_info),
    Exporter(id="timeline", group="lyrics", label="timeline.json", kind="分析結果", ext="json", order=90,
             desc="KaraStrum 分析結果（原調；可在別台電腦的播放器開啟）", needs=("timeline",), advanced=True,
             preview="none", build=_timeline, filename=_timeline_name),
]
