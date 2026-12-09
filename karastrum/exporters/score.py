"""Staff notation (round 3 M2, experimental; docs/melody.md, docs/export.md): the lead sheet (melody +
lyrics + chord symbols) and the piano score (right hand = melody, left hand from the chords in three
difficulties) as PDF / PNG / HTML, plus MusicXML (MuseScore) and MIDI. Only the two PDFs are in the
sheet tab's main list (one more row per score); PNG, HTML, MusicXML and MIDI are under 進階.

The melody comes from the analysis' separated vocals (karastrum/melody.py, cached in
<slug>.melody.json; first time a few seconds), the scores from karastrum/score.py. PDF / PNG / HTML
are engraved by OpenSheetMusicDisplay in the system's Edge / Chrome into SVG and put into one static
page without script (_score_render.py): the preview, the HTML file, the page printed to PDF and the one
captured as PNG are that page. The engraved pages are cached in <slug>_export/score/ (key: format,
options, song.fingerprint(), the code), the finished files by the export framework in <slug>_export/.

Without a browser the formats stay listed: the preview and the preview header say why, the download
fails with the same sentence, and the link under the button opens the MusicXML format instead.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import time
from pathlib import Path
from urllib.parse import urlencode

from .. import headless
from . import ExportError, Exporter, ExportUnavailable, Option, chord_timeline, footer_option, voicing_for
from . import _score_render as R

KIND = {"lead": "主旋律譜", "piano": "鋼琴譜"}
PREFIX = {"lead": "melody", "piano": "piano"}   # format ids: melody_pdf, piano_png ...
DIFFICULTY = [("easy", "簡易"), ("standard", "標準"), ("broken", "分解")]
DIFF_LABEL = dict(DIFFICULTY)
DRAFT = "依歌聲自動推測的草稿，不確定的音符是灰色；請用 MuseScore 開 MusicXML 修改"
REANALYSE = "需要重新分析"
MXL_MIME = "application/vnd.recordare.musicxml+xml"
RENDER_KEEP = 16           # engraved scores kept per song (<slug>_export/score/)
PNG_MAX_CSS_HEIGHT = 12000
NO_BROWSER = "這台電腦找不到 Microsoft Edge 或 Google Chrome，無法自動排版五線譜"
WAY_OUT = "：請按下方「改用 MusicXML」，下載後用 MuseScore 開啟、修改或列印。"


def _code_hash() -> str:
    """The code that shapes the output (cached files of an older version are not reused)."""
    h = hashlib.sha256()
    base = Path(__file__).resolve().parents[1]
    for p in (base / "score.py", base / "melody.py", base / "grid.py", base / "chordutil.py", base / "sheet.py",
              Path(__file__), Path(R.__file__), R.OSMD_JS):
        try:
            h.update(p.read_bytes())
        except OSError:
            h.update(b"-")
    return h.hexdigest()[:12]


VERSION = "1-" + _code_hash()


# ------------------------------------------------------------------ availability, melody, MusicXML
def _check(song):
    tl = song.timeline()
    if tl is None:
        return None  # needs=("timeline",) says 分析完成後才能匯出
    if song.stem("vocals") is None:
        return {"kind": "other", "reason": REANALYSE}
    if not any(isinstance(ln, dict) and ln.get("words") for ln in tl.get("lyrics") or []):
        return {"kind": "other", "reason": "沒有歌詞時間，無法推測旋律"}
    return None


def _unavailable(e) -> ExportUnavailable:
    r = getattr(e, "reason", "")
    if r in ("no_timeline", "no_vocals"):
        return ExportUnavailable(REANALYSE, "other")
    if r == "no_tracker":
        from ._service import install_hint

        return ExportUnavailable("需要安裝元件（swift-f0）", "component", install_hint(["swift-f0"]))
    return ExportUnavailable(str(e) or "無法推測旋律", "other")


def melody_of(song, ctx) -> dict:
    """melody.json of the song (made on first use: the pitch tracker runs once, then it is a cache hit)."""
    from ..melody import MelodyUnavailable, ensure_melody

    try:
        return ensure_melody(song.dir, log=ctx.log)
    except MelodyUnavailable as e:
        raise _unavailable(e) from None


def _difficulty(opts) -> str:
    d = opts.get("difficulty", "easy")
    return d if d in DIFF_LABEL else "easy"


def subtitle(song, opts, kind: str) -> str:
    """The line under the title of the engraved sheet: what it is, the key, that it is a draft."""
    parts = [KIND[kind] + (f"（{DIFF_LABEL[_difficulty(opts)]}）" if kind == "piano" else "")]
    v = voicing_for(song, opts)
    if v is not None and v.orig_key:
        parts.append(f"調 {v.actual_key}" + (f"（原調 {v.orig_key}）" if v.transpose else ""))
    parts.append("依歌聲自動推測的草稿")
    return "・".join(parts)


def score_xml(song, opts, ctx, kind: str, *, subtitle_text: str | None = None, rights: str | None = None) -> str:
    """MusicXML of the lead sheet / piano score with these options (transpose moves melody and chords)."""
    from .. import score

    mel = melody_of(song, ctx)
    ctx.check()
    tl = chord_timeline(song, opts)
    kw = dict(title=song.title, lyrics=bool(opts.get("lyrics", True)), chords=bool(opts.get("show_chords", True)),
              transpose=int(opts.get("transpose", 0)), subtitle=subtitle_text, rights=rights or None)
    if kind == "piano":
        return score.piano_score(tl, mel, difficulty=_difficulty(opts), **kw)
    return score.lead_sheet(tl, mel, **kw)


# ------------------------------------------------------------------ engraving (cached per song)
def _render_path(song, opts, kind: str, paged: bool) -> Path:
    keep = {k: opts.get(k) for k in ("transpose", "lyrics", "show_chords") if k in opts}
    if kind == "piano":
        keep["difficulty"] = _difficulty(opts)
    raw = json.dumps([kind, paged, keep, song.fingerprint(), VERSION, R.FONT], sort_keys=True, ensure_ascii=False)
    key = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]
    return song.cache_dir / "score" / f"{kind}-{'a4' if paged else 'long'}-{key}.json"


def _load(p: Path) -> dict | None:
    try:
        r = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(r, dict) and r.get("pages") and len(r["pages"]) == len(r.get("heights") or []):
            try:
                os.utime(p)
            except OSError:
                pass
            return r
    except (OSError, ValueError):
        pass
    return None


def _prune(d: Path, keep: int = RENDER_KEEP):
    try:
        files = sorted((p for p in d.glob("*.json") if p.is_file()), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return
    for p in files[keep:]:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass
    now = time.time()
    for p in d.glob(".tmp-*"):
        try:
            if now - p.stat().st_mtime > 3600:
                p.unlink(missing_ok=True)
        except OSError:
            pass


def rendered(song, opts, ctx, kind: str, *, paged: bool, lo: float = 0.0, hi: float = 1.0) -> dict:
    """The engraved score ({"pages", "heights", "version"}; _score_render.render), from the cache when the
    same options were engraved before for this version of the song."""
    p = _render_path(song, opts, kind, paged)
    r = _load(p) if p.is_file() else None
    if r is not None:
        return r
    exe = headless.find_browser()
    if exe is None:
        raise ExportError(NO_BROWSER + WAY_OUT)
    ctx.progress(lo, "推測旋律…")
    xml = score_xml(song, opts, ctx, kind, subtitle_text=subtitle(song, opts, kind))
    ctx.check()
    ctx.progress(lo + 0.4 * (hi - lo), f"用 {headless.browser_label(exe)} 排版五線譜…")
    t0 = time.time()
    try:
        r = R.render(xml, exe=exe, run=ctx.run, temp=ctx.temp, paged=paged, title=song.title, log=ctx.log)
    except R.RenderError as e:
        raise ExportError(str(e)) from None
    ctx.log(f"排版完成：{len(r['pages'])} 頁（{time.time() - t0:.1f} 秒）" if paged else f"排版完成（{time.time() - t0:.1f} 秒）")
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".tmp-{secrets.token_hex(6)}.json")
    tmp.write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)
    _prune(p.parent)
    ctx.progress(hi)
    return r


def sheet_page(song, opts, ctx, kind: str, *, paged: bool, lo: float = 0.0, hi: float = 1.0) -> tuple[str, dict]:
    r = rendered(song, opts, ctx, kind, paged=paged, lo=lo, hi=hi)
    return R.page_html(r, title=song.title, kind=KIND[kind], footer=opts.get("footer", ""), paged=paged), r


def cached_pages(song, opts, kind: str) -> int | None:
    """Pages of the A4 engraving of these options when it is in the cache (preview header)."""
    p = _render_path(song, opts, kind, True)
    try:
        if p.is_file():
            r = json.loads(p.read_text(encoding="utf-8"))
            return len(r.get("pages") or []) or None
    except (OSError, ValueError):
        pass
    return None


def _browser_or_fail() -> Path:
    exe = headless.find_browser()
    if exe is None:
        raise ExportError(NO_BROWSER + WAY_OUT)
    return exe


def pdf_page_count(data: bytes) -> int:
    counts = [int(m) for m in re.findall(rb"/Type\s*/Pages\b[^>]*?/Count\s+(\d+)", data)]
    counts += [int(m) for m in re.findall(rb"/Count\s+(\d+)[^>]*?/Type\s*/Pages\b", data)]
    return max(counts) if counts else 0


# ------------------------------------------------------------------ builds
def _pdf_build(kind):
    def build(song, opts, ctx):
        ctx.progress(0.02, "準備…")
        exe = _browser_or_fail()
        html, r = sheet_page(song, opts, ctx, kind, paged=True, lo=0.05, hi=0.7)
        ctx.check()
        src = ctx.temp(".html")
        src.write_bytes(html.encode("utf-8"))
        ctx.progress(0.75, f"用 {headless.browser_label(exe)} 產生 PDF…")
        out = ctx.temp(".pdf")
        try:
            headless.print_pdf(exe, src, out, run=ctx.run)
        except headless.BrowserError as e:
            raise ExportError(str(e)) from None
        n = pdf_page_count(out.read_bytes())
        ctx.progress(0.97, f"PDF 共 {n or '?'} 頁")
        return out
    return build


def _png_build(kind):
    def build(song, opts, ctx):
        ctx.progress(0.02, "準備…")
        exe = _browser_or_fail()
        html, r = sheet_page(song, opts, ctx, kind, paged=False, lo=0.05, hi=0.7)
        height = R.png_height(r, opts.get("footer", ""))
        if height > PNG_MAX_CSS_HEIGHT:
            raise ExportError("樂譜太長，一張圖放不下：請改用 PDF")
        ctx.check()
        src = ctx.temp(".html")
        src.write_bytes(html.encode("utf-8"))
        ctx.progress(0.75, f"用 {headless.browser_label(exe)} 擷取長圖…")
        shot = ctx.temp(".png")
        scale = int(opts.get("scale", 2))
        try:
            headless.screenshot(exe, src, shot, width=R.PAGE_W, height=height, scale=scale, run=ctx.run)
        except headless.BrowserError as e:
            raise ExportError(str(e)) from None
        ctx.progress(0.92, "裁掉下方空白…")
        return _crop_bottom(shot, ctx.temp(".png"), 32 * scale)
    return build


def _crop_bottom(src: Path, out: Path, margin: int) -> Path:
    """The capture without the white below the notation (OSMD's endless page ends with a margin)."""
    from PIL import Image, ImageOps

    with Image.open(src) as im:
        im.load()
        box = ImageOps.invert(im.convert("L")).point(lambda x: 255 if x > 8 else 0).getbbox()
        keep = min(im.size[1], (box[3] if box else im.size[1]) + margin)
        im.crop((0, 0, im.size[0], keep)).convert("RGB").save(out, "PNG", optimize=True)
    return out


def _html_build(kind):
    def build(song, opts, ctx):
        _browser_or_fail()
        return sheet_page(song, opts, ctx, kind, paged=True, lo=0.05, hi=0.95)[0]
    return build


def _xml_build(song, opts, ctx):
    ctx.progress(0.05, "推測旋律…")
    return score_xml(song, opts, ctx, opts.get("score", "lead"), rights=opts.get("footer", ""))


def _midi_build(song, opts, ctx):
    from .. import score

    ctx.progress(0.05, "推測旋律…")
    mel = melody_of(song, ctx)
    tl = chord_timeline(song, opts)
    n = int(opts.get("transpose", 0))
    if opts.get("score") == "piano":
        return score.piano_midi(tl, mel, difficulty=_difficulty(opts), transpose=n)
    return score.midi_file(tl, mel, transpose=n)


# ------------------------------------------------------------------ previews, info, file names, fallback
def _no_browser_text() -> str:
    return NO_BROWSER + "。仍可下載「進階」的 MusicXML（MuseScore 可開）或 MIDI。"


def _sheet_preview(kind, paged):
    def preview(song, opts, ctx):
        if headless.find_browser() is None:
            return {"type": "none", "text": _no_browser_text()}
        try:
            html, _ = sheet_page(song, opts, ctx, kind, paged=paged)
        except ExportUnavailable:
            raise
        except ExportError as e:
            return {"type": "none", "text": f"{e}"}
        return {"type": "iframe", "html": html}
    return preview


def _xml_preview(song, opts, ctx):
    return {"type": "text", "text": score_xml(song, opts, ctx, opts.get("score", "lead"), rights=opts.get("footer", ""))}


def _midi_preview(song, opts, ctx):
    from .. import score

    mel = melody_of(song, ctx)
    notes = mel.get("notes") or []
    s = f"旋律 {len(notes)} 個音（{sum(1 for n in notes if n.get('low'))} 個不確定）"
    if opts.get("score") == "piano":
        lh = score.left_hand(chord_timeline(song, opts), _difficulty(opts))
        s += f"＋鋼琴左手（{DIFF_LABEL[_difficulty(opts)]}）{sum(len(e['pitches']) for e in lh)} 個音"
    return {"type": "none", "text": s + "。速度跟著原曲的真實拍點，可以和原曲同步播放；用 MuseScore 或任何 MIDI 播放器開啟。"}


def _key_text(song, opts) -> str:
    v = voicing_for(song, opts)
    return f"調 {v.actual_key}" if v is not None and v.orig_key else ""


def _join(*parts) -> str:
    return "・".join(p for p in parts if p)


def _sheet_info(kind, paged, png=False):
    def info(song, opts):
        if headless.find_browser() is None:
            return NO_BROWSER
        extra = ""
        if paged:
            n = cached_pages(song, opts, kind)
            extra = f"共 {n} 頁" if n else ""
        elif png:
            extra = f"一張長圖・寬 {R.PAGE_W * int(opts.get('scale', 2))} px"
        return _join(DRAFT, _key_text(song, opts), extra)
    return info


def _plain_info(song, opts):
    return _join(DRAFT, _key_text(song, opts))


def _filename(fixed: str | None = None):
    def name(song, opts):
        kind = fixed or opts.get("score", "lead")
        base = f"{song.title[:90]} - {KIND[kind]}"
        if kind == "piano":
            base += f"（{DIFF_LABEL[_difficulty(opts)]}）"
        v = voicing_for(song, opts)
        if v is not None and song.key:
            base += f" ({v.actual_key})"
        return base
    return name


def _fallback(song, opts):
    missing = headless.find_browser() is None
    q = {"slug": song.slug, "fmt": "musicxml"}
    if opts.get("transpose"):
        q["transpose"] = int(opts["transpose"])
    return {"label": "改用 MusicXML", "url": "/export.html?" + urlencode(q),
            "note": ("這台電腦無法自動排版五線譜：" if missing else "自動排版失敗時：")
            + "下載 MusicXML，用 MuseScore 開啟、修改或列印"}


# ------------------------------------------------------------------ options
def _transpose() -> Option:
    return Option("transpose", "調", "transpose", 0, section="調", persist=False,
                  help="相對原調升降幾個半音（旋律與和弦一起移；不改音檔）")


def _content() -> list[Option]:
    return [Option("lyrics", "歌詞", "bool", True, section="內容"),
            Option("show_chords", "和弦記號", "bool", True, section="內容", help="五線譜上方的和弦名稱")]


def _difficulty_option(when=None) -> Option:
    return Option("difficulty", "難度", "choice", "easy", choices=DIFFICULTY, section="鋼琴左手", when=when,
                  help="簡易＝每小節彈根音；標準＝根音＋五度，再接柱式和弦；分解＝8 分音符 1-5-8-5")


def _scale() -> Option:
    return Option("scale", "解析度", "choice", 2, choices=[(1, "一般"), (2, "高")], section="版面",
                  help="高＝2 倍像素，放大也清楚")


def sheet_options(kind: str, png: bool = False) -> list[Option]:
    opts = ([_difficulty_option()] if kind == "piano" else []) + [_transpose()] + _content() + [footer_option()]
    return opts + ([_scale()] if png else [])


def _score_option(label_piano: str) -> Option:
    return Option("score", "內容", "choice", "lead", choices=[("lead", "主旋律譜"), ("piano", label_piano)], section="內容")


def xml_options() -> list[Option]:
    return [_score_option("鋼琴譜"), _difficulty_option({"id": "score", "eq": "piano"}), _transpose()] + _content() + [
        Option("footer", "版權文字", "text", "", maxlen=120, section="內容", help="例如 CCLI 授權號；寫進 MusicXML 的版權欄")]


def midi_options() -> list[Option]:
    return [_score_option("主旋律＋鋼琴左手"), _difficulty_option({"id": "score", "eq": "piano"}), _transpose()]


# ------------------------------------------------------------------ registry (after .mst = 70: the sheet tab still opens on PDF)
def _sheet_formats(kind: str, order: int, what: str) -> list[Exporter]:
    common = dict(group="sheet", kind=KIND[kind], mode="job", preview="iframe", needs=("timeline",), check=_check,
                  fallback=_fallback, filename=_filename(kind), version=VERSION)
    return [
        Exporter(id=f"{PREFIX[kind]}_pdf", label=f"{KIND[kind]} PDF", ext="pdf",
                 order=order, desc=f"實驗・{what}，A4 可列印", options=sheet_options(kind), build=_pdf_build(kind),
                 make_preview=_sheet_preview(kind, True), info=_sheet_info(kind, True), **common),
        Exporter(id=f"{PREFIX[kind]}_png", label=f"{KIND[kind]} PNG", ext="png",
                 order=order + 1, desc=f"實驗・{what}，一張長圖", options=sheet_options(kind, png=True), advanced=True,
                 requires=("PIL",), build=_png_build(kind), make_preview=_sheet_preview(kind, False),
                 info=_sheet_info(kind, False, png=True), **common),
        Exporter(id=f"{PREFIX[kind]}_html", label=f"{KIND[kind]} HTML", ext="html",
                 order=order + 2, desc=f"實驗・{what}，單檔網頁", options=sheet_options(kind), advanced=True,
                 build=_html_build(kind),
                 make_preview=_sheet_preview(kind, True), info=_sheet_info(kind, True), **common),
    ]


EXPORTERS = [
    *_sheet_formats("lead", 80, "旋律＋歌詞＋和弦"),
    *_sheet_formats("piano", 84, "右手旋律、左手伴奏"),
    Exporter(id="musicxml", group="sheet", label="MusicXML", kind="主旋律譜", ext="musicxml", mime=MXL_MIME, order=90,
             mode="job", preview="text", advanced=True, desc="實驗・MuseScore 可開、可再修改（主旋律譜或鋼琴譜）",
             needs=("timeline",), check=_check, options=xml_options(), build=_xml_build, make_preview=_xml_preview,
             info=_plain_info, filename=_filename(), version=VERSION),
    Exporter(id="midi", group="sheet", label="MIDI", kind="主旋律", ext="mid", mime="audio/midi", order=92,
             mode="job", preview="none", advanced=True, desc="實驗・旋律（＋鋼琴左手），速度跟著原曲，可同步播放",
             needs=("timeline",), check=_check, options=midi_options(), build=_midi_build, make_preview=_midi_preview,
             info=_plain_info, filename=_filename(), version=VERSION),
]
