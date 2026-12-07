"""Staff notation as static pages: MusicXML -> OpenSheetMusicDisplay -> SVG -> one HTML page without script.

The export preview is a sandboxed iframe under CSP ``default-src 'none'``: no script runs there, so the
notation is engraved beforehand. A throwaway page (file://, in the song's export folder) loads the
vendored OSMD (``vendor/opensheetmusicdisplay``, BSD-3-Clause, VexFlow inside, MIT; never served by
server.py) and the MusicXML, renders it in the system's Edge / Chrome (``headless.dump_dom``), serialises
the SVG pages (XMLSerializer) and leaves only a marked, base64-encoded result and a done flag in its
DOM. The result is checked (flag, length, JSON) and every SVG is sanitised (element / attribute
allowlist, no links, no event handlers) before it goes into the page that the preview, the HTML export,
the PDF (printed by headless.print_pdf) and the PNG (headless.screenshot) all use.

    pages = render(xml, exe=exe, run=ctx.run, temp=ctx.temp, paged=True, title=song.title)
    html = page_html(pages, title=..., footer=..., paged=True)
"""
from __future__ import annotations

import base64
import binascii
import html as _html
import json
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable

from .. import headless
from ._sheet_html import FONT_STACK, esc

ROOT = Path(__file__).resolve().parents[2]
OSMD_DIR = ROOT / "vendor" / "opensheetmusicdisplay"
OSMD_JS = OSMD_DIR / "opensheetmusicdisplay.min.js"
PAGE_W = 794                 # CSS px: A4 width at 96 dpi; OSMD lays the notation out for this width
ZOOM = 0.75                  # OSMD's 1.0 is a large staff (10 px spaces); 0.75 ~ printed music (2 mm spaces)
FONT = "Microsoft JhengHei"  # the family OSMD measures and writes (Windows always has it) ...
TEXT_FONTS = ",".join([f'"{FONT}"'] + [f for f in FONT_STACK.split(",") if f.strip('"') != FONT])  # ... first in the SVG text too
BUDGETS_MS = (20000, 60000)  # virtual-time budgets of the two tries (the second only when no result came back)
SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG_NS)
_ALLOWED = {"svg", "g", "path", "rect", "line", "circle", "ellipse", "polyline", "polygon", "text", "tspan",
            "title", "desc", "defs"}
_DECIMALS = re.compile(r"(-?\d+\.\d\d)\d+")
_RESULT = re.compile(r'<pre id="osmd-result" data-state="(done|error)" data-n="(\d+)">([A-Za-z0-9+/=]*)</pre>')
_BAD_STYLE = re.compile(r"url\s*\(|expression|@import|javascript:|behavior", re.I)


class RenderError(Exception):
    """The notation could not be engraved (message for people)."""


# ------------------------------------------------------------------ the throwaway page
_JS = r"""
(function () {
  "use strict";
  var root = document.documentElement;
  function finish(state, payload) {
    var s = JSON.stringify(payload), b = new TextEncoder().encode(s), bin = "";
    for (var i = 0; i < b.length; i += 32768) bin += String.fromCharCode.apply(null, b.subarray(i, i + 32768));
    var b64 = btoa(bin);
    document.querySelectorAll("script").forEach(function (x) { x.remove(); });
    document.body.innerHTML = '<pre id="osmd-result" data-state="' + state + '" data-n="' + b64.length + '">' + b64 + "</pre>";
    root.setAttribute("data-osmd", state);
  }
  function fail(e) { finish("error", {error: String((e && (e.message || e)) || "error").slice(0, 400)}); }
  try {
    var cfg = JSON.parse(document.getElementById("cfg").textContent);
    if (typeof opensheetmusicdisplay === "undefined") { fail("OpenSheetMusicDisplay did not load"); return; }
    var osmd = new opensheetmusicdisplay.OpenSheetMusicDisplay("osmd", {
      backend: "svg", autoResize: false, pageFormat: cfg.paged ? "A4_P" : "Endless", pageBackgroundColor: "#FFFFFF",
      defaultFontFamily: cfg.font, drawPartNames: false, drawPartAbbreviations: false, drawTitle: true,
      drawSubtitle: true, drawComposer: true, drawLyricist: true, drawCredits: true, drawMeasureNumbers: true,
      coloringEnabled: true, colorStemsLikeNoteheads: true, disableCursor: true, autoBeam: false});
    var R = osmd.EngravingRules;
    var ctx = document.createElement("canvas").getContext("2d");
    ctx.font = "40px " + cfg.font;
    var w = ctx.measureText(cfg.title || "").width * cfg.zoom, room = cfg.width - 20 * R.PageLeftMargin * cfg.zoom - 24;
    if (w > room) R.SheetTitleHeight = Math.max(1.8, R.SheetTitleHeight * room / w);
    R.PageBottomMargin = Math.max(R.PageBottomMargin, 6);
    osmd.load(cfg.xml).then(function () {
      osmd.Zoom = cfg.zoom;
      osmd.render();
      var ser = new XMLSerializer(), pages = [];
      document.querySelectorAll("#osmd svg").forEach(function (s) { if (!s.parentNode.closest("svg")) pages.push(ser.serializeToString(s)); });
      if (!pages.length) { fail("no page was drawn"); return; }
      finish("done", {pages: pages, version: String(osmd.Version || "")});
    }).catch(fail);
  } catch (e) { fail(e); }
})();
"""


def _page(xml: str, *, paged: bool, title: str) -> str:
    cfg = json.dumps({"xml": xml, "paged": paged, "title": title, "font": FONT, "width": PAGE_W, "zoom": ZOOM},
                     ensure_ascii=True).replace("<", "\\u003c").replace(">", "\\u003e")
    return ('<!doctype html><html><head><meta charset="utf-8">'
            f'<style>html,body{{margin:0;background:#fff}}#osmd{{width:{PAGE_W}px}}</style>'
            f'<script src="{_html.escape(OSMD_JS.resolve().as_uri(), quote=True)}"></script></head>'
            f'<body><div id="osmd"></div><script id="cfg" type="application/json">{cfg}</script>'
            f"<script>{_JS}</script></body></html>")


def parse_result(dom: str) -> dict | None:
    """The page's result in a --dump-dom output: {"pages": [svg]} / {"error"}; None when there is none
    or it is damaged (unfinished page, browser messages mixed into the output ...)."""
    m = _RESULT.search(dom or "")
    if not m or int(m.group(2)) != len(m.group(3)):
        return None
    try:
        res = json.loads(base64.b64decode(m.group(3), validate=True).decode("utf-8"))
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(res, dict):
        return None
    if m.group(1) == "error":
        return {"error": str(res.get("error") or "error")}
    pages = res.get("pages")
    if not isinstance(pages, list) or not pages or not all(isinstance(p, str) for p in pages):
        return None
    return {"pages": pages, "version": str(res.get("version") or "")}


def available() -> bool:
    return OSMD_JS.is_file()


def render(xml: str, *, exe: Path, run: Callable | None, temp: Callable, paged: bool = True, title: str = "",
           log: Callable | None = None) -> dict:
    """{"pages": [sanitised SVG], "heights": [CSS px at PAGE_W], "version"} of a MusicXML string, engraved
    by OSMD in the browser `exe` (A4 portrait pages, or one endless page). RenderError when it fails;
    a cancelled / timed-out run raises what `run` raises."""
    if not available():
        raise RenderError("找不到五線譜排版元件（vendor/opensheetmusicdisplay），請重新安裝 AutoStrum")
    page = temp(".html")
    page.write_bytes(_page(xml, paged=paged, title=title).encode("utf-8"))
    res = None
    for k, budget in enumerate(BUDGETS_MS):
        dom = headless.dump_dom(exe, page, run=run, budget_ms=budget)
        res = parse_result(dom)
        if res is not None:
            break
        if log:
            log(f"排版沒有回傳結果（第 {k + 1} 次），再試一次…" if k + 1 < len(BUDGETS_MS) else "排版沒有回傳結果")
    if res is None:
        raise RenderError("五線譜排版沒有完成（瀏覽器沒有回傳結果）")
    if "error" in res:
        raise RenderError("五線譜排版失敗：" + res["error"][:200])
    pages, heights = [], []
    for s in res["pages"]:
        svg, h = sanitize_svg(s)
        pages.append(svg)
        heights.append(h)
    return {"pages": pages, "heights": heights, "version": res["version"]}


# ------------------------------------------------------------------ sanitising
def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def sanitize_svg(s: str) -> tuple[str, float]:
    """(SVG markup safe to inline, its height in CSS px at PAGE_W wide). Only drawing elements of the SVG
    namespace are kept (no script, foreignObject, image, a, use ...), no event handler, no link, no style
    with url() / expressions; decimals cut to two places; the root's width / height go (the page sizes it
    with CSS, the viewBox keeps the proportions)."""
    try:
        root = ET.fromstring(s)
    except ET.ParseError as e:
        raise RenderError(f"五線譜排版的結果無法讀取（{e}）") from None
    if root.tag != f"{{{SVG_NS}}}svg":
        raise RenderError("五線譜排版的結果不是 SVG")

    def clean(el):
        for k in list(el.attrib):
            name = _local(k).lower()
            v = el.attrib[k]
            if name.startswith("on") or name == "href" or (name == "style" and _BAD_STYLE.search(v)):
                del el.attrib[k]
                continue
            el.attrib[k] = _DECIMALS.sub(r"\1", v)
        for ch in list(el):
            if not isinstance(ch.tag, str) or not ch.tag.startswith(f"{{{SVG_NS}}}") or _local(ch.tag) not in _ALLOWED:
                el.remove(ch)
            else:
                clean(ch)

    clean(root)
    vb = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", root.get("viewBox") or "")]
    if len(vb) != 4 or vb[2] <= 0 or vb[3] <= 0:
        try:
            vb = [0.0, 0.0, float(root.get("width")), float(root.get("height"))]
        except (TypeError, ValueError):
            raise RenderError("五線譜排版的結果沒有大小") from None
        root.set("viewBox", f"0 0 {vb[2]:g} {vb[3]:g}")
    for k in ("width", "height"):
        root.attrib.pop(k, None)
    root.set("role", "img")
    out = ET.tostring(root, encoding="unicode")
    out = out.replace(f'font-family="{FONT}"', f'font-family="{_html.escape(TEXT_FONTS, quote=True)}"')
    return out, vb[3] * PAGE_W / vb[2]


# ------------------------------------------------------------------ the static page
def page_css(paged: bool) -> str:
    if paged:
        return f"""
:root{{color-scheme:light}}
*{{box-sizing:border-box}}
html,body{{margin:0;background:#e6e6e6;color:#111}}
body{{font-family:{FONT_STACK};-webkit-text-size-adjust:100%;-webkit-print-color-adjust:exact;print-color-adjust:exact}}
main{{padding:14px 0}}
.page{{position:relative;width:210mm;max-width:calc(100% - 16px);aspect-ratio:210/297;margin:0 auto 14px;background:#fff;
  box-shadow:0 1px 4px rgba(0,0,0,.28);overflow:hidden}}
.page svg{{display:block;width:100%;height:auto}}
.pf{{position:absolute;left:6.3%;right:6.3%;bottom:2.3%;display:flex;justify-content:space-between;gap:12px;
  font-size:8.5pt;line-height:1.2;color:#555;white-space:nowrap}}
.pf span:first-child{{overflow:hidden;text-overflow:ellipsis}}
@page{{size:A4 portrait;margin:0}}
@media print{{html,body{{background:#fff}}main{{padding:0}}
  .page{{width:210mm;height:297mm;max-width:none;aspect-ratio:auto;margin:0;box-shadow:none}}
  .page+.page{{break-before:page;page-break-before:always}}}}
"""
    return f"""
:root{{color-scheme:light}}
*{{box-sizing:border-box}}
html,body{{margin:0;background:#fff;color:#111}}
body{{font-family:{FONT_STACK};-webkit-text-size-adjust:100%}}
main{{width:{PAGE_W}px;max-width:100%;margin:0 auto}}
main svg{{display:block;width:100%;height:auto}}
.foot{{padding:0 6.3% 20px;font-size:12px;line-height:1.4;color:#555}}
"""


def page_html(r: dict, *, title: str, kind: str, footer: str = "", paged: bool = True) -> str:
    """The self-contained page (no script, no external file) of rendered pages `r` (render())."""
    footer = str(footer or "")
    pages = r["pages"]
    head = ('<!doctype html>\n<html lang="zh-Hant">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
            '<meta name="color-scheme" content="light">\n<meta name="generator" content="AutoStrum">\n'
            f"<title>{esc(title or kind)} — {esc(kind)}</title>\n<style>{page_css(paged)}</style>\n</head>\n<body>\n<main>\n")
    body = []
    if paged:
        n = len(pages)
        for i, svg in enumerate(pages):
            body.append(f'<section class="page" aria-label="第 {i + 1} 頁">{svg}'
                        f'<div class="pf"><span>{esc(footer)}</span><span>{i + 1} / {n}</span></div></section>')
    else:
        body.extend(pages)
        if footer:
            body.append(f'<div class="foot">{esc(footer)}</div>')
    return head + "\n".join(body) + "\n</main>\n</body>\n</html>\n"


def png_height(r: dict, footer: str = "") -> int:
    """CSS px of the endless page (render(paged=False)) at PAGE_W: the notation plus the footer line."""
    return int(math.ceil(sum(r["heights"]))) + (40 if footer else 4)


__all__ = ["RenderError", "render", "page_html", "parse_result", "sanitize_svg", "png_height", "available",
           "OSMD_DIR", "OSMD_JS", "PAGE_W"]
