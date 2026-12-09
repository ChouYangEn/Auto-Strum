"""PowerPoint lyrics slides (.pptx) for churches that project with PowerPoint / Keynote / Google Slides.

python-pptx (MIT) is imported inside the build function and declared in ``requires``: without it
the format shows "需要安裝元件" and the server still starts. Static slides only - no animation,
transition or moving background (docs/scope.md).

Deck (16:9, 13.333 x 7.5 in):
  - lyrics: ``per_page`` sung lines per slide (default 2), never across sections; one paragraph per
    line, centred, bold, Microsoft JhengHei (微軟正黑體) for both East Asian and Latin text with
    its Big5 charset / panose, so PowerPoint substitutes another Traditional Chinese font where it
    is missing (Mac, Google Slides); one font size for the whole deck - by default the largest at
    which the longest line fits on one line (estimated from character widths, see ``text_em``)
  - the text sits in the layout placeholders (lyrics = body placeholder of the layout "歌詞",
    song title = title placeholder) and the colours come from the slide master: the black theme
    swaps the master colour map (bg1 = dk1, tx1 = lt1) like PowerPoint's own dark background
    styles. Slides pasted into a church's own deck with "Use Destination Theme" therefore take
    that deck's background and colours
  - section name of every lyrics slide in the speaker notes (for the person running the slides)
  - options: title slide, section names (corner / own slide), blank slide between sections,
    font size, white theme, footer (copyright line on the last slide)
"""
from __future__ import annotations

import io
import unicodedata
from datetime import datetime, timezone

from .. import __version__
from . import Exporter, Option, clean_text, footer_option, lyric_blocks
from .lyrics import guess_lang

EMU_IN = 914400
EMU_PT = 12700
SLIDE_W, SLIDE_H = 12192000, 6858000                  # 16:9
OLD_W = 9144000                                        # python-pptx's default template is 4:3
MARGIN_X = int(0.4 * EMU_IN)
BODY_TOP, BODY_BOTTOM = int(0.7 * EMU_IN), int(6.6 * EMU_IN)   # lyrics box (centred text inside)
LABEL_TOP, LABEL_H = int(0.15 * EMU_IN), int(0.5 * EMU_IN)     # corner section name
FOOTER_TOP, FOOTER_H = int(6.8 * EMU_IN), int(0.5 * EMU_IN)    # copyright line, last slide
INSET_X, INSET_Y = 91440, 45720                        # default text frame insets (0.1 / 0.05 in)

FONT = "Microsoft JhengHei"                            # 微軟正黑體 (Windows Vista+, Office for Mac)
FONT_ZH = "微軟正黑體"
FONT_ATTRS = {"panose": "020B0604030504040204", "pitchFamily": "34", "charset": "-120"}  # -120 = Big5
LINE_H = 1.35                                          # line height / font size of JhengHei, single spacing
MAX_PT = {1: 72, 2: 66, 3: 60, 4: 54}                  # auto size cap per lines per slide
MIN_PT = 28
LABEL_PT, FOOTER_PT, SECTION_PT, TITLE_PT = 20, 14, 60, 60
KEEP_LAYOUTS = {"Title Slide": "歌名", "Title and Content": "歌詞", "Section Header": "段落標題", "Blank": "空白"}


FIT = 0.95                                             # slack: PowerPoint lays text out ~2 % wider than the advances


# ------------------------------------------------------------------ layout maths (no python-pptx needed)
def char_em(ch: str) -> float:
    """Width of one character in em of the font size. Measured on msjhbd.ttc (JhengHei Bold): CJK and
    full-width 1.0, space 0.25, a-z 0.55 on average, A-Z 0.68, digits 0.6 - rounded up here."""
    if ch.isspace():
        return 0.3
    if unicodedata.east_asian_width(ch) in ("W", "F", "A"):
        return 1.0
    if ch in ",.;:'!|`":
        return 0.3
    return 0.72 if ch.isupper() else 0.6


def text_em(s: str) -> float:
    return sum(char_em(c) for c in s)


def box_pt() -> tuple[float, float]:
    """Usable width and height (pt) of the lyrics text box."""
    w = (SLIDE_W - 2 * MARGIN_X - 2 * INSET_X) / EMU_PT
    h = (BODY_BOTTOM - BODY_TOP - 2 * INSET_Y) / EMU_PT
    return w, h


def auto_size(lines, per_page: int) -> int:
    """Largest font size (pt) at which every line fits on one line and ``per_page`` lines fit the box."""
    w, h = box_pt()
    longest = max((text_em(x) for x in lines), default=1.0) or 1.0
    return max(MIN_PT, min(MAX_PT.get(per_page, 54), int(w * FIT / longest), int(h / (per_page * LINE_H))))


def title_size(title: str) -> int:
    w, _ = box_pt()
    return max(32, min(TITLE_PT, int(2 * w * FIT / max(1.0, text_em(title)))))  # up to two lines


def plan(song, opts) -> tuple[list[dict], int]:
    """The slides in order: {"kind": title|section|lyrics|blank, "label", "lines"} and the lyrics font size."""
    blocks = lyric_blocks(song.lyric_lines())
    n = int(opts["per_page"])
    slides = []
    if opts["title_slide"]:
        slides.append({"kind": "title", "label": "", "lines": [clean_text(song.title, 200) or song.slug]})
    for bi, b in enumerate(blocks):
        if bi and opts["blank"]:
            slides.append({"kind": "blank", "label": "", "lines": []})
        if opts["labels"] == "slide" and b["label"]:
            slides.append({"kind": "section", "label": b["label"], "lines": [b["label"]]})
        for k in range(0, len(b["lines"]), n):
            slides.append({"kind": "lyrics", "label": b["label"], "lines": b["lines"][k:k + n]})
    size = int(opts["font_size"]) or auto_size([x for b in blocks for x in b["lines"]], n)
    return slides, size


def lang_tag(song) -> str:
    lang = guess_lang(song, [ln["text"] for ln in song.lyric_lines()])
    return {"zh": "zh-TW", "en": "en-US", "ja": "ja-JP", "ko": "ko-KR"}.get(lang, lang)


# ------------------------------------------------------------------ python-pptx
def _deck(dark: bool):
    """A 16:9 presentation with four layouts (歌名 / 歌詞 / 段落標題 / 空白), JhengHei theme fonts and
    the master colour map set for the theme."""
    from lxml import etree
    from pptx import Presentation
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    from pptx.oxml.ns import qn

    prs = Presentation()
    prs.slide_width, prs.slide_height = SLIDE_W, SLIDE_H
    for lay in list(prs.slide_layouts):
        if lay.name not in KEEP_LAYOUTS:
            prs.slide_layouts.remove(lay)
    master = prs.slide_master
    k = SLIDE_W / OLD_W
    for shapes in [master.shapes] + [lay.shapes for lay in prs.slide_layouts]:
        for sh in shapes:
            if sh._element.find(qn("p:spPr") + "/" + qn("a:xfrm")) is not None:
                sh.left, sh.width = int(round(sh.left * k)), int(round(sh.width * k))
    for lay in prs.slide_layouts:
        lay._element.cSld.set("name", KEEP_LAYOUTS[lay.name])
    if dark:
        cm = master._element.find(qn("p:clrMap"))
        cm.set("bg1", "dk1")
        cm.set("tx1", "lt1")
        cm.set("bg2", "dk2")
        cm.set("tx2", "lt2")
    theme = master.part.part_related_by(RT.THEME)
    root = etree.fromstring(theme.blob)
    for scheme in ("a:majorFont", "a:minorFont"):
        for f in root.iter(qn(scheme)):
            for tag in ("a:latin", "a:ea"):
                el = f.find(qn(tag))
                if el is not None:
                    el.set("typeface", FONT)
                    for a, v in FONT_ATTRS.items():
                        el.set(a, v)
            for el in f.findall(qn("a:font")):
                if el.get("script") == "Hant":
                    el.set("typeface", FONT_ZH)
    theme._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    return prs


def _font(run, size: int, lang: str, bold: bool = True):
    from lxml import etree
    from pptx.oxml.ns import qn
    from pptx.util import Pt

    f = run.font
    f.size = Pt(size)
    f.bold = bold
    f.name = FONT
    rpr = run._r.get_or_add_rPr()
    rpr.set("lang", lang)
    rpr.set("altLang", "en-US")
    rpr.set("cap", "none")  # the section header layout writes titles in capitals
    latin = rpr.find(qn("a:latin"))
    for a, v in FONT_ATTRS.items():
        latin.set(a, v)
    ea = etree.SubElement(rpr, qn("a:ea"), typeface=FONT, **FONT_ATTRS)
    latin.addnext(ea)


def _para(p, text: str, size: int, lang: str, *, bold: bool = True, align: str = "ctr"):
    """One paragraph: no bullet, no indent, single spacing, one run."""
    from lxml import etree
    from pptx.enum.text import PP_ALIGN
    from pptx.oxml.ns import qn
    from pptx.util import Pt

    p.alignment = PP_ALIGN.CENTER if align == "ctr" else PP_ALIGN.LEFT
    p.line_spacing = 1.0
    p.space_before = Pt(0)
    p.space_after = Pt(0)
    ppr = p._p.get_or_add_pPr()
    ppr.set("marL", "0")
    ppr.set("indent", "0")
    if ppr.find(qn("a:buNone")) is None:
        ppr.insert_element_before(etree.Element(qn("a:buNone")), "a:tabLst", "a:defRPr", "a:extLst")
    run = p.add_run()
    run.text = text
    _font(run, size, lang, bold)
    return run


def _fill(shape, lines, size: int, lang: str, *, box=None, anchor: str = "middle", bold: bool = True,
          align: str = "ctr"):
    from pptx.enum.text import MSO_ANCHOR

    if box:
        shape.left, shape.top, shape.width, shape.height = box
    tf = shape.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE if anchor == "middle" else MSO_ANCHOR.TOP
    for i, line in enumerate(lines):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        _para(p, line, size, lang, bold=bold, align=align)
    return tf


def _dim(run, dark: bool):
    """Secondary text (corner name, footer): the text colour, toned down."""
    from pptx.enum.dml import MSO_THEME_COLOR

    run.font.color.theme_color = MSO_THEME_COLOR.TEXT_1
    run.font.color.brightness = -0.35 if dark else 0.4


def _drop(ph):
    ph._element.getparent().remove(ph._element)


def build_pptx(song, opts) -> bytes:
    dark = opts["theme"] == "black"
    slides, size = plan(song, opts)
    lang = lang_tag(song)
    prs = _deck(dark)
    lay = {lt.name: lt for lt in prs.slide_layouts}
    full = (MARGIN_X, BODY_TOP, SLIDE_W - 2 * MARGIN_X, BODY_BOTTOM - BODY_TOP)
    made = []
    for spec in slides:
        kind = spec["kind"]
        if kind == "blank":
            s = prs.slides.add_slide(lay["空白"])
        elif kind == "title":
            s = prs.slides.add_slide(lay["歌名"])
            title, sub = s.placeholders[0], s.placeholders[1]
            _fill(title, spec["lines"], title_size(spec["lines"][0]), lang, box=full)
            _drop(sub)
        elif kind == "section":
            s = prs.slides.add_slide(lay["段落標題"])
            _fill(s.placeholders[0], spec["lines"], SECTION_PT, lang, box=full)
            _drop(s.placeholders[1])
        else:
            s = prs.slides.add_slide(lay["歌詞"])
            title, body = s.placeholders[0], s.placeholders[1]
            _fill(body, spec["lines"], size, lang, box=full)
            if opts["labels"] == "corner" and spec["label"]:
                tf = _fill(title, [spec["label"]], LABEL_PT, lang, bold=False, align="l", anchor="top",
                           box=(MARGIN_X, LABEL_TOP, int(SLIDE_W * 0.5), LABEL_H))
                _dim(tf.paragraphs[0].runs[0], dark)
            else:
                _drop(title)
            if spec["label"]:
                s.notes_slide.notes_text_frame.text = spec["label"]
        made.append(s)
    footer = clean_text(opts.get("footer", ""), 200)
    if footer and made:
        tb = made[-1].shapes.add_textbox(MARGIN_X, FOOTER_TOP, SLIDE_W - 2 * MARGIN_X, FOOTER_H)
        tb.name = "Footer"
        tf = _fill(tb, [footer], FOOTER_PT, lang, bold=False, anchor="top")
        _dim(tf.paragraphs[0].runs[0], dark)
    cp = prs.core_properties
    now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    cp.title = clean_text(song.title, 200)
    cp.subject = "歌詞投影片"
    cp.author = cp.last_modified_by = "KaraStrum"
    cp.comments = f"KaraStrum {__version__} 產生；{len(made)} 頁"
    cp.keywords = ""
    cp.revision = 1
    cp.created = cp.modified = now
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


# ------------------------------------------------------------------ exporter
def _build(song, opts, ctx):
    return build_pptx(song, opts)


def _preview(song, opts, ctx):
    slides, _ = plan(song, opts)
    out = []
    for s in slides:
        if s["kind"] == "blank":
            out.append({"label": "空白頁", "lines": []})
        elif s["kind"] == "lyrics":
            out.append({"label": s["label"] if opts["labels"] == "corner" else "", "lines": s["lines"]})
        else:
            out.append({"label": "", "lines": s["lines"]})
    return {"type": "slides", "slides": out, "theme": opts["theme"], "total": len(slides)}


def _info(song, opts):
    slides, size = plan(song, opts)
    auto = "（自動）" if not int(opts["font_size"]) else ""
    theme = "黑底白字" if opts["theme"] == "black" else "白底黑字"
    return f"共 {len(slides)} 頁・每頁 {opts['per_page']} 行・{size} pt{auto}・{theme}・16:9"


def _options():
    footer = footer_option()
    footer.section = "內容"
    footer.help = "例如 CCLI 授權號；印在最後一頁底部，預設空白"
    return [
        Option("per_page", "每頁行數", "choice", 2, section="版面",
               choices=[(1, "1 行"), (2, "2 行"), (3, "3 行"), (4, "4 行")], help="每頁最多幾行；不會跨段落"),
        Option("font_size", "字級", "choice", 0, section="版面",
               choices=[(0, "自動"), (72, "72 pt"), (60, "60 pt"), (48, "48 pt"), (40, "40 pt")],
               help="自動＝依最長的一行決定，整份同一個大小、每行不換行"),
        Option("theme", "配色", "choice", "black", section="版面",
               choices=[("black", "黑底白字"), ("white", "白底黑字")]),
        Option("title_slide", "第一頁放歌名", "bool", True, section="內容"),
        Option("labels", "段落名稱", "choice", "none", section="內容",
               choices=[("none", "不顯示"), ("corner", "角落小字"), ("slide", "段落標題頁")],
               help="不顯示時，段落名稱仍寫在每頁的備忘稿（簡報者檢視畫面看得到）"),
        Option("blank", "段落之間加空白頁", "bool", False, section="內容", help="間奏時畫面留空"),
        footer,
    ]


EXPORTERS = [
    Exporter(id="pptx", group="lyrics", label="PowerPoint PPTX", kind="歌詞", ext="pptx", order=30,
             desc="黑底大字投影片（每頁 2 行），給 PowerPoint、Keynote、Google 簡報", needs=("lyrics",),
             requires=("pptx",), preview="slides", make_preview=_preview, info=_info, options=_options(),
             build=_build),
]
