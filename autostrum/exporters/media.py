"""Music / video formats: MP3 伴奏／人聲 (``mp3_stems``) and MP4 字幕影片 (``mp4``).

mp3_stems  the separated tracks the analysis leaves in ``<slug>_work/`` (htdemucs ``no_vocals.wav`` /
           ``vocals.wav``) encoded to MP3. Without them the format is unavailable: re-analyse the song.
mp4        a practice video: a plain background (dark grey / black / light), the karaoke lyrics of the
           timeline (the ``\\kf`` events of the .ass export: every word fills while it is sung, two
           alternating rows) and the original song or the instrumental. 1080p / 720p, 30 fps, H.264 + AAC.
           No moving backgrounds (docs/scope.md).

Both run ffmpeg (imageio-ffmpeg) as a background job: progress, cancel (kills ffmpeg), cached per options.
The original YouTube video is a separate format (youtube_video.py, ``mp4_video``).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import time
from pathlib import Path

from ..export import build_ass
from ._base import ExportError, clean_text
from ._ffmpeg import caps, duration_of, pick_encoder, run_ffmpeg
from . import Exporter, Option

# ------------------------------------------------------------------ shared
STEMS = {  # option value -> (stem file in <slug>_work, word in file names, label)
    "instrumental": ("no_vocals", "伴奏", "伴奏（去人聲）"),
    "vocals": ("vocals", "人聲", "只有人聲"),
}
NO_STEMS = "沒有分軌檔，請重新分析這首歌"
NO_STEM_CHOICE = "沒有這個分軌（重新分析這首歌後就有）"


def _fmt_dur(s) -> str:
    s = int(round(s or 0))
    return f"{s // 60}:{s % 60:02d}"


def _song_duration(song) -> float | None:
    tl = song.timeline()
    for d in (song.meta.get("duration"), (tl or {}).get("duration")):
        if isinstance(d, (int, float)) and not isinstance(d, bool) and d > 0:
            return float(d)
    return None


# ------------------------------------------------------------------ MP3 伴奏／人聲
def _stems_options(song) -> list[Option]:
    choices, first = [], None
    for v, (stem, _, label) in STEMS.items():
        ok = song.stem(stem) is not None
        choices.append({"value": v, "label": label, "disabled": None if ok else NO_STEM_CHOICE})
        if ok and first is None:
            first = v
    return [Option("content", "內容", "choice", first or "instrumental", choices=choices, section="分軌",
                   help="分析時用 AI 分出的分軌；伴奏＝去掉人聲，練唱用")]


def _stems_check(song):
    if any(song.stem(s) is not None for s, _, _ in STEMS.values()):
        return None
    if not song.has_timeline:
        return {"kind": "analysis", "reason": "分析完成後才能匯出（分析時會留下伴奏與人聲分軌）"}
    return {"kind": "other", "reason": NO_STEMS}


def _stem_path(song, opts) -> Path:
    stem = STEMS[opts["content"]][0]
    p = song.stem(stem)
    if p is None:
        raise ExportError(NO_STEMS)
    return p


def _stems_build(song, opts, ctx):
    src = _stem_path(song, opts)
    word = STEMS[opts["content"]][1]
    ctx.progress(0.02, f"把{word}分軌轉成 MP3 …")
    dur = duration_of(src) or _song_duration(song)
    out = ctx.temp(".mp3")
    run_ffmpeg(ctx, ["-i", str(src), "-map", "0:a:0", "-vn", *pick_encoder("mp3"), "-b:a", "192k",
                     "-id3v2_version", "3", "-metadata", f"title={song.title[:150]} ({word})",
                     "-metadata", "comment=AutoStrum", str(out)],
               duration=dur, lo=0.05, hi=0.98, timeout=600)
    if not out.is_file() or out.stat().st_size < 1000:
        raise ExportError("MP3 沒有產生出來")
    return out


def _stems_preview(song, opts, ctx):
    return {"type": "audio", "path": _stem_path(song, opts), "mime": "audio/wav"}


def _stems_info(song, opts):
    d = _song_duration(song)
    return STEMS[opts["content"]][2] + (f"・{_fmt_dur(d)}" if d else "") + "・192 kbps"


def _stems_name(song, opts):
    return f"{song.title[:90]} - {STEMS[opts['content']][1]}"


# ------------------------------------------------------------------ MP4 字幕影片
SIZES = {1080: (1920, 1080), 720: (1280, 720)}
FPS = 30
# colours as RRGGBB; sung = the fill colour of \kf, unsung = before it is sung
THEMES = {
    "dark": {"label": "深灰", "bg": "202020", "unsung": "FFFFFF", "sung": "FFC800", "outline": "101010", "title": "B4B4B4"},
    "black": {"label": "黑", "bg": "000000", "unsung": "FFFFFF", "sung": "FFC800", "outline": "000000", "title": "B4B4B4"},
    "light": {"label": "淺色", "bg": "F2F2F2", "unsung": "303030", "sung": "D9480F", "outline": "FFFFFF", "title": "6E6E6E"},
}
AUDIO = {"original": "原曲", "instrumental": "伴奏"}
FONT_SIZE = 60          # in the script's 1280x720 coordinates (libass scales to the video size)
ROW_GAP = 24            # px between the two rows (720p coordinates)
MP4_VERSION = "1"

# CJK fonts in order of preference: (file names, family name). libass (DirectWrite on Windows,
# fontconfig elsewhere) also falls back per glyph, so a missing font still renders Chinese.
CJK_FONTS = [
    (("msjh.ttc", "msjhbd.ttc"), "Microsoft JhengHei"),
    (("msyh.ttc", "msyhbd.ttc"), "Microsoft YaHei"),
    (("NotoSansTC-VF.ttf", "NotoSansTC-Regular.otf", "NotoSansTC-Regular.ttf"), "Noto Sans TC"),
    (("NotoSansCJK-Regular.ttc", "NotoSansCJKtc-Regular.otf"), "Noto Sans CJK TC"),
    (("PingFang.ttc",), "PingFang TC"),
    (("mingliu.ttc",), "PMingLiU"),
    (("simsun.ttc",), "SimSun"),
]
DEFAULT_FONT = "Microsoft JhengHei"
_FONT_CACHE: dict = {}


def font_dirs() -> list[Path]:
    out = []
    win = os.environ.get("WINDIR") or os.environ.get("SystemRoot")
    if win:
        out.append(Path(win) / "Fonts")
    la = os.environ.get("LOCALAPPDATA")
    if la:
        out.append(Path(la) / "Microsoft" / "Windows" / "Fonts")
    out += [Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), Path.home() / ".fonts",
            Path("/System/Library/Fonts"), Path("/Library/Fonts")]
    return out


def _font_files(d: Path, depth: int = 3) -> set[str]:
    names: set[str] = set()
    base = len(d.parts)
    try:
        for root, sub, files in os.walk(d):
            if len(Path(root).parts) - base >= depth:
                sub[:] = []
            names.update(f.lower() for f in files)
    except OSError:
        pass
    return names


def pick_font(dirs: list[Path] | None = None) -> str:
    """Family name of the first installed CJK font of CJK_FONTS (DEFAULT_FONT when none is found).
    The name only steers the first choice: libass falls back per glyph to any font with Chinese."""
    key = None if dirs is None else tuple(str(d) for d in dirs)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    have: set[str] = set()
    for d in (font_dirs() if dirs is None else dirs):
        if d.is_dir():
            have |= _font_files(d)
    found = next((fam for files, fam in CJK_FONTS if any(f.lower() in have for f in files)), DEFAULT_FONT)
    _FONT_CACHE[key] = found
    return found


def _ass_colour(rgb: str, alpha: int = 0) -> str:
    return f"&H{alpha:02X}{rgb[4:6]}{rgb[2:4]}{rgb[0:2]}".upper()


def _ass_text(s: str) -> str:
    """Plain text inside an ASS event: no override blocks, no escapes."""
    return clean_text(s, 200).replace("{", "(").replace("}", ")").replace("\\", "＼")


def lyric_rows(tl: dict) -> list[dict]:
    return [ln for ln in tl.get("lyrics") or [] if ln.get("words")]


def video_ass(tl: dict, theme: str = "dark", font: str | None = None, title: str | None = None) -> str:
    """The subtitle script of the video: the karaoke events of build_ass (same \\kf timing as the
    .ass export) with styles for a plain background - two rows around the middle (row A grows up,
    row B grows down, so wrapped lines never overlap) - plus the song title before the first line."""
    th = THEMES[theme]
    font = font or pick_font()
    sung, unsung, outline = _ass_colour(th["sung"]), _ass_colour(th["unsung"]), _ass_colour(th["outline"])
    mv = 360 + ROW_GAP // 2
    ow = 2.5
    head = "\n".join([
        "[Script Info]",
        f"Title: {_ass_text(title if title is not None else tl.get('title') or '')}",
        "ScriptType: v4.00+", "PlayResX: 1280", "PlayResY: 720", "WrapStyle: 0", "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding",
        f"Style: KaraokeA,{font},{FONT_SIZE},{sung},{unsung},{outline},&H80000000,-1,0,0,0,100,100,0,0,1,{ow},0,2,60,60,{mv},1",
        f"Style: KaraokeB,{font},{FONT_SIZE},{sung},{unsung},{outline},&H80000000,-1,0,0,0,100,100,0,0,1,{ow},0,8,60,60,{mv},1",
        f"Style: Title,{font},44,{_ass_colour(th['title'])},{_ass_colour(th['title'])},{outline},&H80000000,-1,0,0,0,"
        f"100,100,0,0,1,{ow},0,5,80,80,0,1",
        "",
    ])
    events = build_ass(tl, font).split("[Events]", 1)[1].lstrip("\n")
    rows = lyric_rows(tl)
    first_show = None
    m = re.search(r"^Dialogue: 0,(\d+):(\d\d):(\d\d\.\d\d),", events, re.M)
    if m:
        first_show = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    name = _ass_text(title if title is not None else tl.get("title") or "")
    intro = ""
    if name and rows and first_show is not None and first_show - 0.3 >= 1.5:
        end = first_show - 0.3
        intro = (f"Dialogue: 1,0:00:00.30,{_ass_t(end)},Title,,0,0,0,,{{\\fad(300,300)}}{name}\n")
    return head + "\n[Events]\n" + events.split("\n", 1)[0] + "\n" + intro + events.split("\n", 1)[1]


def _ass_t(t: float) -> str:
    cs = int(round(max(0.0, t) * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _mp4_options(song) -> list[Option]:
    has_inst = song.stem("no_vocals") is not None
    return [
        Option("size", "解析度", "choice", 1080, choices=[(1080, "1080p"), (720, "720p")], section="畫面",
               help="1080p 畫質較好；720p 檔案產生較快"),
        Option("bg", "背景", "choice", "dark", choices=[(k, v["label"]) for k, v in THEMES.items()], section="畫面",
               help="純色背景（不做動態背景）"),
        Option("audio", "聲音", "choice", "original", section="聲音",
               choices=[{"value": "original", "label": "原曲"},
                        {"value": "instrumental", "label": "伴奏（去人聲）",
                         "disabled": None if has_inst else NO_STEM_CHOICE}],
               help="伴奏＝分析時分出的去人聲分軌，練唱用"),
    ]


def _mp4_check(song):
    tl = song.timeline()
    if tl is not None and not lyric_rows(tl):
        return {"kind": "lyrics", "reason": "這首歌沒有逐字歌詞時間（需要歌詞）"}
    try:
        c = caps()
    except ExportError as e:
        return {"kind": "component", "reason": str(e)}
    if c["filters"] and "ass" not in c["filters"]:
        return {"kind": "component", "reason": "這個 ffmpeg 沒有字幕（libass）功能，請重新安裝 imageio-ffmpeg"}
    return None


def _audio_src(song, opts) -> Path:
    if opts["audio"] == "instrumental":
        p = song.stem("no_vocals")
        if p is None:
            raise ExportError(NO_STEMS)
        return p
    return song.audio_path


def _mp4_build(song, opts, ctx):
    tl = song.export_timeline()
    w, h = SIZES[opts["size"]]
    th = THEMES[opts["bg"]]
    audio = _audio_src(song, opts)
    ctx.progress(0.01, "讀取音檔長度 …")
    dur = duration_of(audio) or _song_duration(song)
    if not dur:
        raise ExportError("讀不到音檔長度")
    ass = ctx.temp(".ass")
    ass.write_text(video_ass(tl, opts["bg"], title=song.title), encoding="utf-8")
    out = ctx.temp(".mp4")
    ctx.progress(0.03, f"產生字幕影片（{w}×{h}，{_fmt_dur(dur)}）…")
    # the ass filter gets a bare file name (run inside its folder): no Windows path escaping in the filtergraph
    vf = f"ass={ass.name}"
    run_ffmpeg(ctx, ["-f", "lavfi", "-i", f"color=c=0x{th['bg']}:s={w}x{h}:r={FPS}:d={dur:.3f}",
                     "-i", str(audio), "-map", "0:v:0", "-map", "1:a:0", "-vf", vf,
                     *pick_encoder("h264"), "-pix_fmt", "yuv420p", "-r", str(FPS),
                     *pick_encoder("aac"), "-b:a", "192k", "-ac", "2",
                     "-t", f"{dur:.3f}", "-movflags", "+faststart",
                     "-metadata", f"title={song.title[:150]}", "-metadata", "comment=AutoStrum", str(out)],
               duration=dur, lo=0.05, hi=0.98, cwd=ass.parent, timeout=300 + 4 * dur)
    if not out.is_file() or out.stat().st_size < 1000:
        raise ExportError("影片沒有產生出來")
    return out


def preview_time(tl: dict) -> float:
    """A moment in the middle of the song while a line is half sung (the preview frame)."""
    rows = lyric_rows(tl)
    if not rows:
        return float(tl.get("duration") or 0) / 2
    w = rows[len(rows) // 2]["words"]
    return (w[0]["start"] + w[-1]["end"]) / 2


def _mp4_preview(song, opts, ctx):
    """One frame (720p) at the middle of the song, cached next to the job results."""
    tl = song.export_timeline()
    d = song.cache_dir / "preview"
    key = hashlib.sha256(json.dumps(["mp4", MP4_VERSION, opts["bg"], song.fingerprint()],
                                    ensure_ascii=False).encode("utf-8")).hexdigest()[:20]
    png = d / f"mp4-{key}.png"
    if png.is_file():
        return {"type": "image", "path": png, "mime": "image/png"}
    d.mkdir(parents=True, exist_ok=True)
    t = preview_time(tl)
    tag = secrets.token_hex(8)  # two requests drawing the same preview do not share temp files
    ass = d / f".tmp-{tag}.ass"
    tmp = d / f".tmp-{tag}.png"
    try:
        ass.write_text(video_ass(tl, opts["bg"], title=song.title), encoding="utf-8")
        run_ffmpeg(ctx, ["-f", "lavfi", "-i", f"color=c=0x{THEMES[opts['bg']]['bg']}:s=1280x720:r=1:d=1",
                         "-vf", f"setpts=PTS+{t:.3f}/TB,ass={ass.name}", "-frames:v", "1", "-update", "1",
                         "-f", "image2", "-c:v", "png", tmp.name],
                   cwd=d, timeout=60)
        os.replace(tmp, png)
    finally:
        for p in (ass, tmp):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
    _prune(d, 12)
    return {"type": "image", "path": png, "mime": "image/png"}


def _prune(d: Path, keep: int):
    """Keep the newest ``keep`` preview frames; drop temp files left by a crash (older than a day)."""
    try:
        files = sorted((p for p in d.glob("mp4-*.png")), key=lambda p: p.stat().st_mtime, reverse=True)
        stale = [p for p in d.glob(".tmp-*") if time.time() - p.stat().st_mtime > 86400]
    except OSError:
        return
    for p in files[keep:] + stale:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def _mp4_info(song, opts):
    w, h = SIZES[opts["size"]]
    d = _song_duration(song)
    return (f"{w}×{h}・{THEMES[opts['bg']]['label']}背景・{AUDIO[opts['audio']]}" + (f"・{_fmt_dur(d)}" if d else "")
            + "・預覽為歌曲中段的一格畫面")


def _mp4_name(song, opts):
    return f"{song.title[:90]} - 字幕影片" + (" (伴奏)" if opts["audio"] == "instrumental" else "")


EXPORTERS = [
    Exporter(id="mp3_stems", group="media", label="MP3 伴奏／人聲", kind="伴奏", ext="mp3", order=20, mode="job",
             desc="去掉人聲的伴奏，或只有人聲（分析時分出的分軌；練唱、練團用）", needs=("audio",),
             requires=("imageio_ffmpeg",), preview="audio", make_preview=_stems_preview, options=_stems_options,
             check=_stems_check, info=_stems_info, filename=_stems_name, build=_stems_build),
    Exporter(id="mp4", group="media", label="MP4 字幕影片", kind="字幕影片", ext="mp4", order=30, mode="job",
             desc="純色背景＋逐字變色歌詞＋音樂（練唱用，不是原影片）", needs=("timeline", "audio"),
             requires=("imageio_ffmpeg",), preview="image", make_preview=_mp4_preview, options=_mp4_options,
             check=_mp4_check, info=_mp4_info, filename=_mp4_name, build=_mp4_build, version=MP4_VERSION),
]
