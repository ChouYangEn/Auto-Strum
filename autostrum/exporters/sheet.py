"""Chord-sheet formats: HTML (one static file), PDF and PNG (the same HTML printed / captured by
the system's Edge or Chrome, see autostrum/headless.py) and ChordPro.

All four put every chord on the syllable ``place_chords`` gives (the .mst rules) and take the
shared transpose / capo / chords options, so a PDF, the HTML, the ChordPro file and the .mst of the
same options name and place every chord identically.

PNG is one long image (the whole sheet at the width of an A4 page): what people paste into LINE
or a handout; paging is what the PDF is for (a multi-page PNG would have to be a ZIP).

HTML / PDF / PNG of a timeline with chord confidence also have "mark_unsure" (進階, on by default):
chords below CHORD_LOW in grey with a dotted underline. The option only exists for such a song, so an
old timeline has exactly the options and the output it had before. ChordPro never marks anything.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
from pathlib import Path
from urllib.parse import urlencode

from .. import headless
from ..sheet import chord_rows, has_chord_confidence, place_chords, section_kind
from . import ExportError, Exporter, Option, chord_timeline, clean_text, footer_option, key_options, voicing_for
from ._sheet_html import FONT_LABEL, FONT_PX, PAPER, render, used_chords

HTML_MIME = "text/html; charset=utf-8"
PRINT_KEEP = 4             # browser-print copies of the sheet kept per song (fallback link)
PNG_MAX_CSS_HEIGHT = 12000  # CSS px (24000 px at 2x); a longer sheet: 2 columns, a smaller font or the PDF


# ------------------------------------------------------------------ options
def unsure_option() -> Option:
    return Option("mark_unsure", "標示不確定的和弦", "bool", True, section="進階", when={"id": "show_chords", "eq": True},
                  help="自動辨識比較沒把握的和弦印成灰色加點線，提醒樂手確認；在播放器改過或確認過的和弦不標")


def sheet_options(png: bool = False, song=None) -> list[Option]:
    """The options of html / pdf / png; ``song``: the song they are for (mark_unsure only when its
    timeline has chord confidence)."""
    opts = key_options() + [
        Option("font", "字級", "choice", "m", choices=[(k, v) for k, v in FONT_LABEL.items()], section="版面"),
        Option("cols", "欄數", "choice", 1, choices=[(1, "1 欄"), (2, "2 欄")], section="版面",
               help="兩欄比較省紙；在手機上看會自動變成一欄"),
        Option("paper", "寬度" if png else "紙張", "choice", "portrait",
               choices=[(k, v[2]) for k, v in PAPER.items()], section="版面",
               help="長圖的寬度＝A4 直式或橫式的寬" if png else "列印用的紙張方向"),
        Option("show_chords", "和弦", "bool", True, section="內容", help="關掉＝只有歌詞（例如給唱詩班）"),
        Option("diagrams", "和弦圖", "bool", False, section="內容", when={"id": "show_chords", "eq": True},
               help="歌名下方列出用到的和弦按法（依譜上寫的和弦）"),
        Option("labels", "段落名稱", "bool", True, section="內容", help="Verse、Chorus 等小標題"),
        footer_option(),
    ]
    if png:
        opts.append(Option("scale", "解析度", "choice", 2, choices=[(1, "一般"), (2, "高")], section="版面",
                           help="高＝2 倍像素，放大也清楚"))
    if song is not None and has_chord_confidence(song.timeline()):
        opts.append(unsure_option())
    return opts


def _sheet_opts(song) -> list[Option]:
    return sheet_options(song=song)


def _png_opts(song) -> list[Option]:
    return sheet_options(png=True, song=song)


HTML_OPTION_IDS = [o.id for o in sheet_options()] + ["mark_unsure"]


def sheet_html(song, opts) -> str:
    tl = chord_timeline(song, opts)
    return render(tl, voicing_for(song, opts), font=opts.get("font", "m"), cols=opts.get("cols", 1),
                  paper=opts.get("paper", "portrait"), show_chords=opts.get("show_chords", True),
                  diagrams=opts.get("diagrams", False), labels=opts.get("labels", True), footer=opts.get("footer", ""),
                  mark_unsure=opts.get("mark_unsure", False))


def _layout_info(opts) -> str:
    return "・".join([PAPER.get(opts.get("paper"), PAPER["portrait"])[2], f"{opts.get('cols', 1)} 欄",
                      f"字級{FONT_LABEL.get(opts.get('font'), '中')}"])


def _key_info(song, opts) -> str:
    v = voicing_for(song, opts)
    return v.describe() if v is not None else ""


def _join(*parts) -> str:
    return "・".join(p for p in parts if p)


# ------------------------------------------------------------------ HTML
def _html_build(song, opts, ctx):
    return sheet_html(song, opts)


def _print_copy(song, html: str) -> Path:
    """The sheet saved in the song's export folder, served inline by /api/export/<slug>/html/preview/file
    (the "改用瀏覽器列印" link). Only the newest few are kept."""
    d = song.cache_dir
    d.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(html.encode("utf-8")).hexdigest()[:16]
    p = d / f"print-{key}.html"
    if not p.is_file():
        tmp = d / f".tmp-print-{key}-{secrets.token_hex(6)}.html"
        tmp.write_bytes(html.encode("utf-8"))  # no newline translation: served as is
        os.replace(tmp, p)
    else:
        try:
            os.utime(p)
        except OSError:
            pass
    old = sorted((q for q in d.glob("print-*.html") if q != p), key=lambda q: q.stat().st_mtime, reverse=True)
    for q in old[PRINT_KEEP - 1:]:
        try:
            q.unlink(missing_ok=True)
        except OSError:
            pass
    return p


def _html_preview(song, opts, ctx):
    html = sheet_html(song, opts)
    return {"type": "iframe", "html": html, "path": _print_copy(song, html), "mime": HTML_MIME}


def _sheet_preview(song, opts, ctx):
    return {"type": "iframe", "html": sheet_html(song, opts)}


def _html_info(song, opts):
    return _join(_key_info(song, opts), "單檔網頁，可直接用瀏覽器開啟或列印")


def print_url(song, opts) -> str:
    """Same-origin URL that shows the sheet (with these options) as a page the browser can print."""
    q = {}
    for k in HTML_OPTION_IDS:
        if k in opts:
            v = opts[k]
            q[k] = ("1" if v else "0") if isinstance(v, bool) else v
    return f"/api/export/{song.slug}/html/preview/file?" + urlencode(q)


# ------------------------------------------------------------------ PDF / PNG (system browser)
NO_BROWSER = "這台電腦找不到 Microsoft Edge 或 Google Chrome，無法自動產生{what}"


WAY_OUT = {" PDF": "：請按下方「改用瀏覽器列印」，在瀏覽器裡按 Ctrl+P 另存成 PDF。",
           " PNG": "：請按下方「改用瀏覽器開啟」，開啟歌譜後截圖或列印。"}


def _browser_or_fail(what: str) -> Path:
    exe = headless.find_browser()
    if exe is None:
        raise ExportError(NO_BROWSER.format(what=what) + WAY_OUT[what])
    return exe


def _write_temp_html(song, opts, ctx) -> Path:
    p = ctx.temp(".html")
    p.write_bytes(sheet_html(song, opts).encode("utf-8"))
    return p


def _pdf_build(song, opts, ctx):
    ctx.progress(0.05, "產生歌譜…")
    exe = _browser_or_fail(" PDF")
    src = _write_temp_html(song, opts, ctx)
    ctx.check()
    ctx.progress(0.2, f"用 {headless.browser_label(exe)} 產生 PDF…")
    out = ctx.temp(".pdf")
    try:
        headless.print_pdf(exe, src, out, run=ctx.run)
    except headless.BrowserError as e:
        raise ExportError(str(e)) from None
    ctx.progress(0.95, f"PDF 共 {pdf_page_count(out.read_bytes()) or '?'} 頁")
    return out


def pdf_page_count(data: bytes) -> int:
    """Number of pages of a PDF made by Chrome / Edge (the /Count of the page tree)."""
    counts = [int(m) for m in re.findall(rb"/Type\s*/Pages\b[^>]*?/Count\s+(\d+)", data)]
    counts += [int(m) for m in re.findall(rb"/Count\s+(\d+)[^>]*?/Type\s*/Pages\b", data)]
    if not counts:
        counts = [int(m) for m in re.findall(rb"/Count\s+(\d+)", data)]
    return max(counts) if counts else 0


def _estimate_height(song, opts) -> int:
    """A generous guess of the sheet's height in CSS px (the capture is retried taller when cut)."""
    tl = chord_timeline(song, opts)
    fs = FONT_PX.get(opts.get("font"), 19)
    width = PAPER.get(opts.get("paper"), PAPER["portrait"])[1] - 64
    cols = opts.get("cols", 1)
    colw = (width - 44) / 2 if cols == 2 else width
    chords = opts.get("show_chords", True)
    chord_h = 0.83 * fs if chords else 0
    total, tallest = 0.0, 0.0
    for g in place_chords(tl)["groups"]:
        if g["kind"] == "inst":
            if not chords:
                continue
            h = 1.2 * fs + len(chord_rows(g["chords"])) * 0.8 * fs * 1.6
        else:
            h = 1.2 * fs
            for r in g["rows"]:
                w = sum((0.55 if ord(ch) < 0x2e80 else 1.0) * fs for ch in r["text"]) * 1.15
                h += (int(w // max(colw, 50)) + 1) * (1.4 * fs + chord_h) + 0.12 * fs
        total += h
        tallest = max(tallest, h)
    if cols == 2:
        total = total / 2 + tallest
    head = 220
    if opts.get("diagrams") and chords:
        per_row = max(1, int(width // 74))
        head += -(-len(used_chords(tl)) // per_row) * 110
    return int((head + total) * 1.3) + 300


def _png_build(song, opts, ctx):
    from PIL import Image

    ctx.progress(0.05, "產生歌譜…")
    exe = _browser_or_fail(" PNG")
    src = _write_temp_html(song, opts, ctx)
    width = PAPER.get(opts.get("paper"), PAPER["portrait"])[1]
    scale = int(opts.get("scale", 2))
    height = min(PNG_MAX_CSS_HEIGHT, max(800, _estimate_height(song, opts)))
    shot = ctx.temp(".png")
    too_long = ExportError("歌譜太長，一張圖放不下：請改成 2 欄或較小的字級，或改用 PDF")
    for attempt in range(6):
        ctx.check()
        ctx.progress(0.15 + 0.12 * attempt, f"用 {headless.browser_label(exe)} 擷取長圖…")
        try:
            headless.screenshot(exe, src, shot, width=width, height=height, scale=scale, run=ctx.run)
        except headless.BrowserError as e:
            raise ExportError(str(e)) from None
        with Image.open(shot) as im:
            im.load()
            bottom = content_bottom(im)
            size = im.size
        if bottom <= size[1] - 24 * scale:  # white below the content: nothing was cut off
            break
        if height >= PNG_MAX_CSS_HEIGHT:
            raise too_long
        height = min(PNG_MAX_CSS_HEIGHT, height * 2)  # the guess was too small: capture again, taller
    else:
        raise too_long
    ctx.progress(0.9, "裁掉下方空白…")
    out = ctx.temp(".png")
    keep = min(size[1], bottom + 32 * scale)
    with Image.open(shot) as im:
        im.crop((0, 0, size[0], keep)).convert("RGB").save(out, "PNG", optimize=True)
    return out


def content_bottom(im) -> int:
    """Pixel row just below the last non-white pixel (0 for an empty image)."""
    from PIL import ImageOps

    box = ImageOps.invert(im.convert("L")).point(lambda x: 255 if x > 8 else 0).getbbox()
    return box[3] if box else 0


def _no_browser_note(what: str) -> str:
    return NO_BROWSER.format(what=what) + "，請改用瀏覽器列印"


def _pdf_info(song, opts):
    if headless.find_browser() is None:
        return _no_browser_note(" PDF")
    return _join(_key_info(song, opts), _layout_info(opts))


def _png_info(song, opts):
    if headless.find_browser() is None:
        return _no_browser_note(" PNG")
    w = PAPER.get(opts.get("paper"), PAPER["portrait"])[1] * int(opts.get("scale", 2))
    return _join(_key_info(song, opts), f"一張長圖・寬 {w} px", f"{opts.get('cols', 1)} 欄")


def _pdf_fallback(song, opts):
    missing = headless.find_browser() is None
    return {"label": "改用瀏覽器列印", "url": print_url(song, opts),
            "note": ("這台電腦無法自動產生 PDF：" if missing else "自動產生失敗時：")
            + "開啟歌譜後按 Ctrl+P，選「另存為 PDF」或直接列印"}


def _png_fallback(song, opts):
    missing = headless.find_browser() is None
    return {"label": "改用瀏覽器開啟", "url": print_url(song, opts),
            "note": ("這台電腦無法自動產生 PNG：" if missing else "自動產生失敗時：")
            + "開啟歌譜後可截圖，或按 Ctrl+P 列印"}


# ------------------------------------------------------------------ ChordPro
_CHO_ENV = {"c": "chorus", "b": "bridge"}


def _cho_value(s) -> str:
    return clean_text(s, 200).replace("{", "(").replace("}", ")")


# lyric text that a ChordPro reader would not show as lyrics: [x] is a chord, {x} a directive and
# a line starting with # a comment (seen in real songs whose lyrics came from a video description)
_CHO_LYRIC = str.maketrans({"[": "(", "]": ")", "{": "(", "}": ")"})


def cho_lyric(text: str, first: bool = False) -> str:
    """A word's text as ChordPro lyrics: brackets / braces -> parentheses, a leading # (first word
    of the line) -> the full-width ＃, so the reader shows it instead of dropping it."""
    t = str(text).translate(_CHO_LYRIC)
    return "＃" + t[1:] if first and t.startswith("#") else t


def cho_row(r: dict) -> str:
    """A sung line with [Chord] before its syllable - the .mst line, with the lyric text made safe
    for ChordPro (cho_lyric); a line without [ ] { } or a leading # is the .mst line byte for byte."""
    s = ""
    for i, tk in enumerate(r["tokens"]):
        for c, _ in tk["chords"]:
            s += f"[{c}]"
        s += cho_lyric(tk["text"], first=i == 0)
    if r["tail"]:
        s += " " + "".join(f"[{c}]" for c, _ in r["tail"])
    return s


def build_chordpro(tl: dict) -> str:
    """ChordPro: {title} {key} {capo} {tempo} {time} + sections as {start_of_verse: Verse 2} /
    {start_of_chorus} / {start_of_bridge}; Intro / Interlude / Outro as {comment} + chord-only lines.
    Lyric lines and chord rows are exactly the .mst body lines."""
    sh = place_chords(tl)
    out = [f"{{title: {_cho_value(tl.get('title') or '')}}}"]
    key = tl.get("key")
    if isinstance(key, str) and key.strip():
        out.append(f"{{key: {_cho_value(key)}}}")
    capo = tl.get("capo")
    if isinstance(capo, int) and not isinstance(capo, bool) and capo > 0:
        out.append(f"{{capo: {capo}}}")
    tempo = tl.get("tempo")
    if isinstance(tempo, (int, float)) and not isinstance(tempo, bool) and 1 <= tempo <= 1000:
        out.append(f"{{tempo: {int(round(tempo))}}}")
    ts = tl.get("time_signature", 4)
    if isinstance(ts, (int, float)) and not isinstance(ts, bool) and 1 <= ts <= 32:
        out.append(f"{{time: {int(ts)}/4}}")
    out.append("")
    for g in sh["groups"]:
        if g["kind"] == "inst":
            out.append(f"{{comment: {_cho_value(g['label'])}}}")
            out += [" ".join(f"[{c}]" for c, _ in row) for row in chord_rows(g["chords"])]
            out.append("")
            continue
        env = None
        if g["header"] and g["name"]:
            env = _CHO_ENV.get(section_kind(g["name"]), "verse")
            out.append(f"{{start_of_{env}: {_cho_value(g['label'] or g['name'])}}}")
        out += [cho_row(r) for r in g["rows"]]
        if env:
            out.append(f"{{end_of_{env}}}")
        out.append("")
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out) + "\n"


def _cho_build(song, opts, ctx):
    return build_chordpro(chord_timeline(song, opts))


# ------------------------------------------------------------------ registry
# order: after .mst (50), which stays the sheet tab's default (its text preview is what the
# existing page tests read first)
EXPORTERS = [
    Exporter(id="pdf", group="sheet", label="PDF", kind="歌譜", ext="pdf", order=60, mode="job", preview="iframe",
             desc="可列印、最常用（A4，段落不跨頁）", needs=("timeline",), options=_sheet_opts,
             build=_pdf_build, make_preview=_sheet_preview, info=_pdf_info, fallback=_pdf_fallback),
    Exporter(id="png", group="sheet", label="PNG", kind="歌譜", ext="png", order=62, mode="job", preview="iframe",
             desc="一張長圖，貼到 LINE／講義", needs=("timeline",), options=_png_opts,
             requires=("PIL",), build=_png_build, make_preview=_sheet_preview, info=_png_info, fallback=_png_fallback),
    Exporter(id="html", group="sheet", label="HTML", kind="歌譜", ext="html", order=64, preview="iframe",
             desc="單檔網頁，手機也能開、可直接列印", needs=("timeline",), options=_sheet_opts,
             build=_html_build, make_preview=_html_preview, info=_html_info),
    Exporter(id="chordpro", group="sheet", label="ChordPro", kind="歌譜", ext="cho", order=66,
             desc="給 OpenLP／FreeShow 與和弦譜 App", needs=("timeline",), options=key_options(), build=_cho_build),
]
