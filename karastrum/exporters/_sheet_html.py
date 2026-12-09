"""The printable chord sheet as one self-contained static HTML page (no script, no external file).

The same document is the HTML export, the preview (sandboxed iframe), the page Edge / Chrome
prints to PDF and the page they capture as PNG. Chords sit above the syllable they are played on,
at exactly the places ``place_chords`` gives (the .mst rules). The look follows the print version
of show.html's sheet: white paper, black bold chords, small grey section headings, a section is
never split across pages or columns.

Layout without JavaScript: a chord and the lyrics up to the next chord form one inline-block
("segment") whose width is max(chord + gap, lyrics), so chord names can never overlap even when
two chords are one syllable apart; plain text between segments keeps normal line breaking.
"""
from __future__ import annotations

import html as _html
import re

from ..sheet import FLAT, FLAT_KEYS, SHARP, chord_events, chord_name, chord_rows, is_unsure, parse_chord, place_chords

FONT_PX = {"s": 16, "m": 19, "l": 23}
FONT_LABEL = {"s": "小", "m": "中", "l": "大"}
# A4 at 96 CSS px per inch: 210 mm = 794 px, 297 mm = 1123 px (screen width of the page / PNG width)
PAPER = {"portrait": ("A4 portrait", 794, "A4 直式"), "landscape": ("A4 landscape", 1123, "A4 橫式")}
FONT_STACK = '"Noto Sans TC","PingFang TC","Microsoft JhengHei","Heiti TC",system-ui,sans-serif'
# an unsure chord on white paper (docs/export.md): grey (5.3:1 on white) + the dotted underline the pages use for
# unsure lyrics, so it still shows on a black-and-white print. Only written when the sheet has one.
UNSURE_CSS = ".unsure{color:#6b6b6b;text-decoration:underline dotted;text-decoration-thickness:max(1px,.09em);text-underline-offset:.16em}"


def esc(s) -> str:
    return _html.escape(str(s), quote=True)


def css_string(s) -> str:
    """A CSS string literal for user text (page footer / title in @page boxes): nothing can end the
    string, the rule or the <style> element."""
    out = []
    for ch in str(s):
        if ch in '"\\':
            out.append("\\" + ch)
        elif ch in "<>&'" or ord(ch) < 0x20 or 0x7f <= ord(ch) < 0xa0:
            out.append(f"\\{ord(ch):x} ")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x == x


# ------------------------------------------------------------------ chord diagrams (port of show.html shapeFor / diagramSVG)
OPEN_SRC = {
    "C": "x32010", "C7": "x32310", "Cmaj7": "x32000", "Csus2": "x30033", "Csus4": "x33011",
    "D": "xx0232", "Dm": "xx0231", "D7": "xx0212", "Dmaj7": "xx0222", "Dm7": "xx0211", "Dsus2": "xx0230", "Dsus4": "xx0233",
    "E": "022100", "Em": "022000", "E7": "020100", "Emaj7": "021100", "Em7": "022030", "Esus4": "022200",
    "F": "133211", "Fmaj7": "xx3210", "Fsus2": "xx3011",
    "G": "320003", "G7": "320001", "Gmaj7": "320002", "Gsus4": "330013", "Gsus2": "3x0233",
    "A": "x02220", "Am": "x02210", "A7": "x02020", "Amaj7": "x02120", "Am7": "x02010", "Asus2": "x02200", "Asus4": "x02230",
    "B7": "x21202", "Bm": "x24432", "Bm7": "x20202",
    "D/F#": "200232", "G/B": "x20003", "C/G": "332010", "A/C#": "x42220", "C/E": "032010", "D/A": "x00232", "Am/G": "3x2210",
    "F/C": "x33211", "G/F#": "2x0003", "C/B": "x20010", "A/E": "002220", "Em/G": "322000", "D/C": "x3x232", "F/A": "x03211",
    "E/G#": "4x2100", "Bm/A": "x04432", "Am/C": "x32210", "Em/B": "x22000", "G/D": "xx0003", "Dsus4/A": "x00233", "Asus4/E": "002230",
}
OPEN: dict[str, list[int]] = {}
for _k, _v in OPEN_SRC.items():
    _c = parse_chord(_k)
    OPEN[chord_name(_c[0], _c[1], _c[2], False)] = [-1 if ch == "x" else int(ch) for ch in _v]
ESHAPE = {"": [0, 2, 2, 1, 0, 0], "m": [0, 2, 2, 0, 0, 0], "7": [0, 2, 0, 1, 0, 0], "maj7": [0, -1, 1, 1, 0, -1],
          "m7": [0, 2, 0, 0, 0, 0], "sus4": [0, 2, 2, 2, 0, 0]}
ASHAPE = {"": [-1, 0, 2, 2, 2, 0], "m": [-1, 0, 2, 2, 1, 0], "7": [-1, 0, 2, 0, 2, 0], "maj7": [-1, 0, 2, 1, 2, 0],
          "m7": [-1, 0, 2, 0, 1, 0], "sus4": [-1, 0, 2, 2, 3, 0], "sus2": [-1, 0, 2, 2, 0, 0]}
OPEN_MIDI = [40, 45, 50, 55, 59, 64]


def shape_for(name: str, key: str = "") -> dict | None:
    """Fingering of a chord: {"frets": [6 strings, -1 = muted], "barre", "bass_text", "name"} (show.html shapeFor)."""
    c = parse_chord(name)
    if not c:
        return None
    root, q, bass = c
    full = chord_name(root, q, bass, False)
    if full in OPEN:
        return {"frets": list(OPEN[full]), "barre": 0, "bass_text": None, "name": name}
    base = chord_name(root, q, None, False)
    barre = 0
    if base in OPEN:
        frets = list(OPEN[base])
    else:
        opts = []
        if q in ESHAPE:
            opts.append(((root - 4) % 12, ESHAPE[q]))
        if q in ASHAPE:
            opts.append(((root - 9) % 12, ASHAPE[q]))
        opts.sort(key=lambda o: o[0] or 12)
        r, s = next((o for o in opts if o[0] > 0), opts[0])
        frets = [-1 if f < 0 else f + r for f in s]
        barre = r
    bass_text = None
    if bass is not None:
        pos = [f for f in frets if f > 0]
        lo, hi = (min(pos), max(pos)) if pos else (0, 3)
        placed = False
        for s_ in (0, 1):
            f = (bass - OPEN_MIDI[s_]) % 12
            fits = f == 0 or (max(1, lo - 1) <= f <= max(hi, lo + 3)) or (hi <= 3 and f <= 4)
            if fits and (s_ == 0 or frets[0] == -1):
                if s_ == 1:
                    frets[0] = -1
                frets[s_] = f
                placed = True
                break
        if not placed:
            bass_text = (FLAT if key in FLAT_KEYS else SHARP)[bass]
    return {"frets": frets, "barre": barre, "bass_text": bass_text, "name": name}


def diagram_svg(shape: dict | None) -> str:
    """show.html diagramSVG with print colours (black dots, grey grid)."""
    if not shape:
        return ""
    W, H, x0, dx, y0, dy, nF = 120, 150, 22, 16, 30, 22, 5
    fr = shape["frets"]
    pos = [f for f in fr if f > 0]
    max_f, min_f = (max(pos), min(pos)) if pos else (0, 0)
    base = 1 if max_f <= nF else min_f
    grid, ink = "#777", "#111"
    s = [f'<svg viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="{esc(shape["name"])}">']
    for i in range(nF + 1):
        sw = 4 if i == 0 and base == 1 else 1
        s.append(f'<line x1="{x0}" y1="{y0 + i * dy}" x2="{x0 + 5 * dx}" y2="{y0 + i * dy}" stroke="{grid}" stroke-width="{sw}"/>')
    for j in range(6):
        s.append(f'<line x1="{x0 + j * dx}" y1="{y0}" x2="{x0 + j * dx}" y2="{y0 + nF * dy}" stroke="{grid}" stroke-width="1"/>')
    if base > 1:
        s.append(f'<text x="{x0 - 6}" y="{y0 + dy * 0.68:g}" font-size="11" text-anchor="end" fill="{ink}">{base}fr</text>')
    bf = shape.get("barre") or 0
    at_min = [j for j, f in enumerate(fr) if f == min_f and min_f > 0]
    no_open = all(f >= min_f for f in fr if f >= 0)
    if min_f > 0 and no_open and (len(at_min) >= 3 or (bf == min_f and len(at_min) >= 2)):
        a, b = at_min[0], at_min[-1]
        y = y0 + (min_f - base + 0.5) * dy
        s.append(f'<rect x="{x0 + a * dx - 6}" y="{y - 6:g}" width="{(b - a) * dx + 12}" height="12" rx="6" fill="{ink}"/>')
    for j, f in enumerate(fr):
        x = x0 + j * dx
        if f < 0:
            s.append(f'<text x="{x}" y="{y0 - 9}" font-size="12" text-anchor="middle" fill="{grid}">×</text>')
        elif f == 0:
            s.append(f'<circle cx="{x}" cy="{y0 - 13}" r="4" fill="none" stroke="{ink}" stroke-width="1.4"/>')
        else:
            s.append(f'<circle cx="{x}" cy="{y0 + (f - base + 0.5) * dy:g}" r="6.2" fill="{ink}"/>')
    if shape.get("bass_text"):
        s.append(f'<text x="{W / 2:g}" y="{H - 4}" font-size="12" text-anchor="middle" fill="{ink}">bass: {esc(shape["bass_text"])}</text>')
    return "".join(s) + "</svg>"


def used_chords(tl: dict) -> list[str]:
    """Chord names in order of first appearance (readable ones only)."""
    seen, out = set(), []
    for _, c in chord_events(tl.get("bars") or []):
        if c not in seen and parse_chord(c):
            seen.add(c)
            out.append(c)
    return out


# ------------------------------------------------------------------ sheet rows
_WS_RE = re.compile(r"^(\s*)(.*?)(\s*)$", re.S)


def _chord_html(x) -> str:
    """One chord name of (chord, time[, conf]); an unsure one (conf < CHORD_LOW, only when place_chords
    was asked for the confidence) is wrapped in <span class="unsure"> (grey + dotted underline)."""
    s = esc(x[0])
    return f'<span class="unsure">{s}</span>' if len(x) > 2 and is_unsure(x[2]) else s


def _chord_label(chords, cls="c") -> str:
    return f'<span class="{cls}">{"  ".join(_chord_html(x) for x in chords)}</span>'


def _any_unsure(groups) -> bool:
    def bad(chords):
        return any(len(x) > 2 and is_unsure(x[2]) for x in chords)
    return any(bad(g["chords"]) if g["kind"] == "inst" else
               any(bad(r["tail"]) or any(bad(tk["chords"]) for tk in r["tokens"]) for r in g["rows"]) for g in groups)


def row_html(r: dict, with_chords: bool = True) -> str:
    """One sung line. Segment = chord(s) + the lyrics up to the next chord (see the module doc)."""
    if not with_chords:
        return esc("".join(tk["text"] for tk in r["tokens"]))
    segs = []  # [chords or None, text]
    for tk in r["tokens"]:
        if tk["chords"] or not segs:
            segs.append([tk["chords"] or None, tk["text"]])
        else:
            segs[-1][1] += tk["text"]
    out = []
    # <wbr>: a line may break before a segment even without a space (Chinese lyrics, the chords
    # after the last word) - two inline-blocks side by side are otherwise one unbreakable run
    for chords, text in segs:
        if not chords:
            out.append(esc(text))
            continue
        lead, core, trail = _WS_RE.match(text).groups()
        out.append(("<wbr>" if out else "") + esc(lead)
                   + f'<span class="cw">{_chord_label(chords)}<span class="t">{esc(core) if core else "&nbsp;"}</span></span>'
                   + esc(trail))
    if r["tail"]:
        out.append(f'<wbr><span class="cw tail">{_chord_label(r["tail"])}<span class="t">&nbsp;</span></span>')
    return "".join(out)


def _meta_html(tl: dict, v) -> str:
    parts = []
    if v is not None and v.orig_key:
        s = f"調 <b>{esc(v.actual_key)}</b>"
        if v.transpose:
            s += f"（原調 {esc(v.orig_key)}，{'+' if v.transpose > 0 else '−'}{abs(v.transpose)}）"
        parts.append(s)
        if v.capo:
            parts.append(f"Capo <b>{v.capo}</b>（{'指型' if v.shapes else '和弦寫實際音；指型'} {esc(v.shape_key)}）")
    else:
        k = tl.get("key")
        if isinstance(k, str) and k:
            parts.append(f"調 <b>{esc(k)}</b>")
        cp = v.capo if v is not None else tl.get("capo")
        if isinstance(cp, int) and not isinstance(cp, bool) and cp > 0:
            parts.append(f"Capo <b>{cp}</b>")
    ts = tl.get("time_signature", 4)
    if _num(ts) and 1 <= ts <= 32:
        parts.append(f"拍號 <b>{int(ts)}/4</b>")
    tempo = tl.get("tempo")
    if _num(tempo) and 1 <= tempo <= 1000:
        parts.append(f"速度 <b>♩={int(round(tempo))}</b>")
    strum = tl.get("strum")
    if isinstance(strum, str) and strum.strip():
        parts.append(f'刷法 <b class="mono">{esc(strum.strip()[:64])}</b>')
    return "".join(f"<span>{p}</span>" for p in parts)


# ------------------------------------------------------------------ the page
def page_css(font: str, cols: int, paper: str, footer: str, title: str, unsure: bool = False) -> str:
    fs = FONT_PX.get(font, FONT_PX["m"])
    size, width, _ = PAPER.get(paper, PAPER["portrait"])
    foot = f"@bottom-left{{content:{css_string(footer)};font-size:8.5pt;color:#555;font-family:{FONT_STACK}}}" if footer else ""
    return f"""
:root{{color-scheme:light}}
*{{box-sizing:border-box}}
html,body{{margin:0;background:#fff;color:#111}}
body{{font-family:{FONT_STACK};-webkit-text-size-adjust:100%;-webkit-print-color-adjust:exact;print-color-adjust:exact}}
main{{max-width:{width}px;margin:0 auto;padding:28px 32px 36px}}
h1{{margin:0 0 6px;font-size:28px;line-height:1.25;letter-spacing:.02em;color:#000}}
.meta{{display:flex;flex-wrap:wrap;gap:4px 18px;margin:0 0 16px;color:#444;font-size:14px}}
.meta b{{color:#000;font-weight:700}}
.mono{{font-family:ui-monospace,Consolas,monospace}}
.diag{{display:flex;flex-wrap:wrap;gap:2px 8px;margin:0 0 18px;padding:8px 10px;border:1px solid #bbb;border-radius:8px;break-inside:avoid}}
.diag figure{{margin:0;width:66px;text-align:center}}
.diag figcaption{{font-weight:700;font-size:14px;color:#000}}
.diag svg{{width:66px;height:auto;display:block}}
.sheet{{font-size:{fs}px;line-height:1.4}}
.sheet.cols2{{column-count:2;column-gap:44px;column-rule:1px solid #ccc}}
.grp{{break-inside:avoid;page-break-inside:avoid;margin:0 0 .95em;padding-top:.05em}}
.grp h3{{margin:0 0 .2em;font-size:max(11px,.6em);font-weight:700;letter-spacing:.1em;text-transform:uppercase;color:#555;break-after:avoid}}
.row{{margin:0 0 .12em;overflow-wrap:anywhere}}
.lyl.noc{{padding-top:.83em}}
.nochords .lyl{{padding-top:0}}
.cw{{display:inline-block;vertical-align:baseline;text-indent:0}}
.c{{display:block;font-size:.72em;line-height:1.15;font-weight:700;white-space:pre;padding-right:.45em;color:#000}}
.tail{{margin-left:.35em}}
.chordrow{{font-weight:700;font-size:.8em;line-height:1.6;color:#000}}
.chordrow span{{display:inline-block;padding-right:1.1em;white-space:nowrap}}
{UNSURE_CSS + chr(10) if unsure else ""}.empty{{color:#555}}
.foot{{margin-top:22px;padding-top:6px;border-top:1px solid #ddd;color:#555;font-size:12px}}
@media (max-width:560px){{main{{padding:18px 14px 24px}}h1{{font-size:23px}}.sheet.cols2{{column-count:1}}}}
@page{{size:{size};margin:14mm 14mm 16mm;{foot}
  @bottom-right{{content:counter(page) " / " counter(pages);font-size:8.5pt;color:#777}}
  @top-right{{content:{css_string(title[:80])};font-size:8.5pt;color:#888;font-family:{FONT_STACK}}}}}
@page :first{{@top-right{{content:none}}}}
@media print{{main{{max-width:none;padding:0}}.foot{{display:none}}}}
"""


def render(tl: dict, voicing=None, *, font: str = "m", cols: int = 1, paper: str = "portrait",
           show_chords: bool = True, diagrams: bool = False, labels: bool = True, footer: str = "",
           mark_unsure: bool = False) -> str:
    """The sheet of a timeline whose chords are already written as they should be printed
    (``chord_timeline(song, opts)``); ``voicing`` only words the key / capo line of the header.
    mark_unsure: chords with conf < CHORD_LOW in grey with a dotted underline (a timeline without
    confidence gives exactly the same page either way)."""
    title = str(tl.get("title") or "")
    sh = place_chords(tl, with_conf=bool(mark_unsure and show_chords))
    unsure = bool(mark_unsure and show_chords) and _any_unsure(sh["groups"])
    body = []
    for g in sh["groups"]:
        if g["kind"] == "inst":
            if not show_chords:
                continue
            body.append('<section class="grp inst">' + (f"<h3>{esc(g['label'])}</h3>" if labels else ""))
            for row in chord_rows(g["chords"]):
                body.append('<div class="row chordrow">' + "".join(f'<span class="unsure">{esc(x[0])}</span>' if len(x) > 2 and is_unsure(x[2]) else f"<span>{esc(x[0])}</span>" for x in row) + "</div>")
            body.append("</section>")
            continue
        body.append('<section class="grp lyr">' + (f"<h3>{esc(g['label'])}</h3>" if labels and g["label"] else ""))
        for r in g["rows"]:
            has = bool(r["tail"]) or any(tk["chords"] for tk in r["tokens"])
            body.append(f'<div class="row lyl{"" if has or not show_chords else " noc"}">{row_html(r, show_chords)}</div>')
        body.append("</section>")
    if not body:
        body.append('<p class="empty">（這首歌沒有歌詞也沒有和弦）</p>')
    diag = ""
    if diagrams and show_chords:
        key = tl.get("key") if isinstance(tl.get("key"), str) else ""
        figs = [f"<figure><figcaption>{esc(c)}</figcaption>{diagram_svg(shape_for(c, key))}</figure>" for c in used_chords(tl)]
        if figs:
            diag = f'<div class="diag">{"".join(figs)}</div>'
    footer = str(footer or "")
    cls = "sheet" + (" cols2" if cols == 2 else "") + ("" if show_chords else " nochords")
    return (
        '<!doctype html>\n<html lang="zh-Hant">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
        '<meta name="color-scheme" content="light">\n<meta name="generator" content="KaraStrum">\n'
        f"<title>{esc(title or '歌譜')} — 歌譜</title>\n<style>{page_css(font, cols, paper, footer, title, unsure)}</style>\n</head>\n<body>\n<main>\n"
        f'<header><h1>{esc(title or "（未命名）")}</h1><div class="meta">{_meta_html(tl, voicing)}</div></header>\n'
        + diag + f'\n<div class="{cls}">\n' + "\n".join(body) + "\n</div>\n"
        + (f'<footer class="foot">{esc(footer)}</footer>\n' if footer else "")
        + "</main>\n</body>\n</html>\n")
