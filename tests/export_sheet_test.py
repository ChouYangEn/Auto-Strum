"""Tests of the chord-sheet exports: HTML, PDF, PNG, ChordPro (autostrum/exporters/sheet.py,
autostrum/headless.py).

    python tests/export_sheet_test.py [DIR ...] [--no-browser] [--no-server] [-v]

DIR: extra folders with *.timeline.json (default: tests/out*, library/*) - only read; every file
is written to a temporary library. Timelines always used: tests/data/strum_fixture.timeline.json
and synthetic songs (Chinese + English lines, Intro / Interlude / Outro, slash chords, two chords
on one syllable, chords after the last word, a long song).

Checks:
  - registry: the four formats, option schema, order (PDF is the sheet tab's default, .mst last)
  - HTML: every lyric line == the timeline's words; every chord on the syllable place_chords gives;
    group labels / chord-only rows; no <script>, no external file (a URL in the lyric text is only
    text: real lyrics taken from a video description have them); transpose / capo / shape / actual;
    chords / diagrams / labels / columns / font / paper / footer options; hostile text escaped
  - ChordPro: {title} {key} {capo}; lines == the .mst lines (lyric [ ] { } -> ( ), a leading # ->
    full-width); without directives and [chords] the text == the lyrics; one start / end pair per
    labelled section (a song without labels has none); lyrics with [x] / {x} / #x stay lyrics
  - PDF (system Edge / Chrome): %PDF, A4 portrait / landscape, page count, 1 and 2 columns,
    selectable text; PNG: width = A4 width x scale, nothing cut off at the bottom, long song
  - no browser (AUTOSTRUM_BROWSER = a missing file): clear error, fallback link to a printable page
    that the server accepts; cancel kills the browser and leaves no temp files
  - with a temporary server.py (random free ports): describe, downloads, preview, fallback page,
    PDF / PNG jobs, a server without a browser; Chrome (selenium, if installed) opens the HTML:
    sections do not break across pages / columns, no horizontal overflow at 390 px
"""
from __future__ import annotations

import html.parser
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from autostrum import exporters as X  # noqa: E402
from autostrum import headless, sheet  # noqa: E402
from autostrum.export import build_mst  # noqa: E402
from autostrum.exporters import sheet as XS  # noqa: E402
from autostrum.exporters import _sheet_html as XH  # noqa: E402

ARGS = sys.argv[1:]
VERBOSE = "-v" in ARGS
NO_BROWSER = "--no-browser" in ARGS
NO_SERVER = "--no-server" in ARGS
fails: list[str] = []
FIXTURE = ROOT / "tests" / "data" / "strum_fixture.timeline.json"


def check(name, cond, detail=""):
    if VERBOSE or not cond:
        print(("PASS " if cond else "FAIL ") + name + (f"  [{str(detail)[:300]}]" if detail != "" else ""), flush=True)
    if not cond:
        fails.append(name)
    return cond


def raises(fn, exc=Exception, match=None):
    try:
        fn()
    except exc as e:  # noqa: BLE001
        return match is None or match in str(e)
    return False


# ------------------------------------------------------------------ synthetic songs
CN = [("Verse", "清晨的風吹過山岡"), ("Verse", "陽光灑在小路上"), ("Chorus", "一起唱這首歌讓旋律飛向遠方"), ("Chorus", "有你就不害怕")]
EN = [("Bridge", "Morning light is on the hill"), ("Bridge", "Walking down the river road")]
PROG = ["G", "D/F#", "Em7", "Cadd9", "Am7", "Dsus4", "D", "Bm", "C/E", "G/B"]


def synth_timeline(title="合成歌", key="G", reps=1, seed=0) -> dict:
    """Bars of 4/4 at 90 bpm with one chord per bar (a change on beat 3 every third bar, a few fast
    changes), lines starting on bar lines, a 4-bar intro, 3-bar interludes before Chorus / Bridge,
    a 3-bar outro, one bar without chord."""
    beat = 60 / 90
    bar = 4 * beat
    spec = (CN + EN) * reps
    lyrics, t, prev = [], 4 * bar, None
    for i, (sec, text) in enumerate(spec):
        if prev is not None and sec != prev and sec in ("Chorus", "Bridge"):
            t += 3 * bar  # interlude
        prev = sec
        toks = [w + " " for w in text.split(" ")] if " " in text else list(text)
        toks[-1] = toks[-1].rstrip()
        step = 7 * beat / len(toks)
        words = []
        for k, w in enumerate(toks):
            s = t + k * step
            words.append({"text": w, "start": round(s, 3), "end": round(s + step * 0.9, 3)})
        lyrics.append({"line": text, "section": sec, "words": words})
        t += 2 * bar
    end = t + 3 * bar
    bars, n = [], int(end // bar) + 1
    for i in range(n):
        s = i * bar
        beats = [round(s + k * beat, 3) for k in range(4)]
        c = PROG[(i + seed) % len(PROG)]
        ch = [{"at_beat": 0, "chord": c}]
        if i % 3 == 1:
            ch.append({"at_beat": 2, "chord": PROG[(i + seed + 3) % len(PROG)]})
        if i % 7 == 5:  # fast changes: one per beat
            ch = [{"at_beat": k, "chord": PROG[(i + k) % len(PROG)]} for k in range(4)]
        if i == 2:
            ch = [{"at_beat": 0, "chord": "N"}]
            c = "N"
        bars.append({"index": i, "start": beats[0], "end": round(s + bar, 3), "beats": beats, "chord": c, "chord_changes": ch})
    return {"title": title, "key": key, "duration": round(end, 3), "time_signature": 4, "tempo": 90.0, "capo": 0,
            "strum": "D-DU-UDU", "bars": bars, "lyrics": lyrics}


def found_timelines(dirs) -> list[Path]:
    out = []
    for d in dirs:
        d = Path(d)
        if d.is_dir():
            out += sorted(d.glob("*.timeline.json")) + sorted(d.glob("*/*.timeline.json"))
    return [p for p in out if not p.name.endswith(".orig.json")]


def make_lib(tmp: Path, extra: list[Path]) -> tuple[Path, list[str]]:
    lib = tmp / "library"
    lib.mkdir()

    def song(slug, tl, title=None):
        d = lib / slug
        d.mkdir()
        (d / f"{slug}.mp3").write_bytes(b"ID3" + bytes(2000))
        (d / f"{slug}.timeline.json").write_text(json.dumps(tl, ensure_ascii=False), encoding="utf-8")
        (d / "meta.json").write_text(json.dumps({"slug": slug, "title": title or tl.get("title") or slug, "duration": tl.get("duration")},
                                                ensure_ascii=False), encoding="utf-8")

    song("fx", json.loads(FIXTURE.read_text(encoding="utf-8")), "清晨的歌")
    song("syn", synth_timeline())
    song("long", synth_timeline("很長的歌 Long Song", "D", reps=5, seed=3))
    xss = synth_timeline('<img src=x onerror="alert(1)">', '"><script>alert(1)</script>')
    xss["bars"][5]["chord_changes"] = [{"at_beat": 0, "chord": "<b>X</b>"}]
    xss["strum"] = {"pattern": "D-DU", "conf": 0.5}  # a future timeline with a structured strum field
    song("xss", xss, "<script>alert(2)</script>")
    slugs = ["fx", "syn", "long"]
    for i, p in enumerate(extra[:6]):
        try:
            tl = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(tl.get("bars"), list) and isinstance(tl.get("lyrics"), list):
                song(f"real{i}", tl)
                slugs.append(f"real{i}")
        except (OSError, ValueError):
            pass
    return lib, slugs


def opts_for(fid, song, **o):
    e = X.get(fid)
    return X.parse_options(e, song, {k: (str(int(v)) if isinstance(v, bool) else str(v)) for k, v in o.items()})


# ------------------------------------------------------------------ reading the HTML back
class SheetParser(html.parser.HTMLParser):
    """Rows of the sheet: lyric rows as {"text", "chords": [(chord, non-space chars before it)]},
    chord rows as [chord...], group labels; plus every tag / attribute seen. ``unsure``: the chords
    marked unsure (<span class="unsure">), in document order."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.rows, self.labels, self.tags, self.attrs = [], [], [], set(), []
        self.values = []  # every attribute value
        self.unsure = []
        self.cur = None
        self.style = ""
        self.in_style = False
        self.svgs = 0

    def cls(self, a):
        return (dict(a).get("class") or "").split()

    def handle_starttag(self, tag, a):
        self.tags.add(tag)
        self.attrs += [k for k, _ in a]
        self.values += [v or "" for _, v in a]
        c = self.cls(a)
        if tag == "svg":
            self.svgs += 1
        if tag == "style":
            self.in_style = True
        if tag == "div" and "row" in c:
            self.cur = {"kind": "chordrow" if "chordrow" in c else "lyl", "text": "", "chords": [], "noc": "noc" in c}
            self.rows.append(self.cur)
        if tag not in self.VOID:
            self.stack.append((tag, c))

    VOID = {"wbr", "br", "meta", "img", "link", "hr", "input"}

    def handle_endtag(self, tag):
        while self.stack:
            t, _ = self.stack.pop()
            if t == tag:
                break
        if tag == "div" and not any(t == "div" and "row" in c for t, c in self.stack):
            self.cur = None
        if tag == "style":
            self.in_style = False

    def handle_data(self, data):
        if self.in_style:
            self.style += data
            return
        if self.stack and self.stack[-1][0] == "h3":
            self.labels.append(data)
            return
        if self.cur is None:
            return
        classes = [c for _, cs in self.stack for c in cs]
        if "unsure" in self.stack[-1][1] and data.strip():
            self.unsure.append(data.strip())
        if self.cur["kind"] == "chordrow":
            if data.strip():
                self.cur["chords"].append(data.strip())
            return
        if self.stack[-1][1] == ["c"] or (self.stack[-1][1] == ["unsure"] and len(self.stack) > 1 and self.stack[-2][1] == ["c"]):
            n = len(re.sub(r"\s", "", self.cur["text"]))
            for ch in data.split():
                self.cur["chords"].append((ch, n))
            return
        if "t" in self.stack[-1][1] and data == "\xa0":
            return  # placeholder under a chord after the last word
        if "c" not in classes:
            self.cur["text"] += data


def parse_sheet(h: str) -> SheetParser:
    p = SheetParser()
    p.feed(h)
    p.close()
    return p


def expected_rows(tl: dict, show_chords=True) -> tuple[list, list]:
    """From place_chords: rows like SheetParser's, and the group labels."""
    rows, labels = [], []
    for g in sheet.place_chords(tl)["groups"]:
        if g["kind"] == "inst":
            if not show_chords:
                continue
            labels.append(g["label"])
            for r in sheet.chord_rows(g["chords"]):
                rows.append({"kind": "chordrow", "chords": [c for c, _ in r]})
            continue
        if g["label"]:
            labels.append(g["label"])
        for r in g["rows"]:
            ch, n = [], 0
            for tk in r["tokens"]:
                ch += [(c, n) for c, _ in tk["chords"]] if show_chords else []
                n += len(re.sub(r"\s", "", tk["text"]))
            ch += [(c, n) for c, _ in r["tail"]] if show_chords else []
            rows.append({"kind": "lyl", "text": r["text"], "chords": ch})
    return rows, labels


def mst_rows(tl: dict) -> list[str]:
    """The sung / chord-only lines of build_mst(tl) in order (section headings and blanks skipped,
    positions taken from place_chords' groups)."""
    lines = build_mst(tl).split("\n")
    body = lines[lines.index("") + 1:]
    out, i = [], 0
    for g in sheet.place_chords(tl)["groups"]:
        while i < len(body) and body[i] == "":
            i += 1
        if g["kind"] == "inst":
            assert body[i] == f"[{g['mst']}]", (body[i], g["mst"])
            i += 1
            for _ in sheet.chord_rows(g["chords"]):
                out.append(body[i])
                i += 1
        else:
            if g["header"]:
                assert body[i] == f"[{g['name']}]", (body[i], g["name"])
                i += 1
            for _ in g["rows"]:
                out.append(body[i])
                i += 1
    return out


VOICINGS = [dict(), dict(transpose=2), dict(capo=3), dict(capo=3, chords="actual"), dict(transpose=2, capo=3), dict(transpose=-3, capo=10),
            dict(transpose=2, capo=3, chords="actual"), dict(transpose=-5, capo=1)]


# ------------------------------------------------------------------ sections
def sec_registry(lib):
    ids = [e.id for e in X.all_exporters()]
    check("formats registered: html pdf png chordpro", all(f in ids for f in ("html", "pdf", "png", "chordpro")), ids)
    check("no exporter module failed to load", not X.broken_modules(), list(X.broken_modules()))
    song = X.load_song(lib, "fx")
    d = X.describe(song)
    fm = {f["id"]: f for f in d["formats"]}
    check("describe: the four are sheet formats, available on an analysed song",
          all(fm[f]["group"] == "sheet" and fm[f]["available"] for f in ("html", "pdf", "png", "chordpro")))
    check("modes: pdf / png job, html / chordpro direct; previews iframe / text",
          [(fm[f]["mode"], fm[f]["preview"]) for f in ("pdf", "png", "html", "chordpro")]
          == [("job", "iframe"), ("job", "iframe"), ("direct", "iframe"), ("direct", "text")])
    sheet_fmts = [f["id"] for f in d["formats"] if f["group"] == "sheet" and f["available"] and not f["advanced"]]
    check("PDF is the sheet tab's default (first), then png html chordpro, .mst last", sheet_fmts[:5] == ["pdf", "png", "html", "chordpro", "mst"],
          sheet_fmts)
    o = [x["id"] for x in fm["pdf"]["options"]]
    check("pdf options", o == ["transpose", "capo", "chords", "font", "cols", "paper", "show_chords", "diagrams", "labels", "footer"], o)
    check("png options = pdf + scale", [x["id"] for x in fm["png"]["options"]] == o + ["scale"])
    check("html options = pdf options", [x["id"] for x in fm["html"]["options"]] == o)
    check("chordpro options = transpose capo chords", [x["id"] for x in fm["chordpro"]["options"]] == ["transpose", "capo", "chords"])
    po = {x["id"]: x for x in fm["pdf"]["options"]}
    check("defaults: shape chords, font m, 1 column, A4 portrait, chords on, diagrams off, labels on, footer empty",
          [po[k]["default"] for k in ("chords", "font", "cols", "paper", "show_chords", "diagrams", "labels", "footer")]
          == ["shape", "m", 1, "portrait", True, False, True, ""])
    check("png default scale 2 (high)", {x["id"]: x for x in fm["png"]["options"]}["scale"]["default"] == 2)
    check("file names", fm["pdf"]["filename"].endswith(".pdf") and " - 歌譜" in fm["pdf"]["filename"]
          and fm["chordpro"]["filename"].endswith(".cho") and fm["html"]["filename"].endswith(".html"), fm["pdf"]["filename"])
    for bad in ({"paper": "a3"}, {"font": "xl"}, {"cols": "3"}, {"scale": "2"}, {"footer": 5}):
        check(f"pdf option refused: {bad}", raises(lambda: X.parse_options(X.get("pdf"), song, bad), ValueError))
    un = lib / "un"
    un.mkdir()
    (un / "un.mp3").write_bytes(b"ID3" + bytes(100))
    ud = {f["id"]: f for f in X.describe(X.load_song(lib, "un"))["formats"]}
    check("unanalysed: sheet formats need the analysis", all(ud[f]["reason_kind"] == "analysis" for f in ("html", "pdf", "png", "chordpro")))
    shutil.rmtree(un)


def sec_html(lib, slugs):
    for slug in slugs:
        song = X.load_song(lib, slug)
        for vo in VOICINGS:
            opts = opts_for("html", song, **vo)
            h = X.produce(X.get("html"), song, opts).data.decode("utf-8")
            tl = X.chord_timeline(song, opts)
            p = parse_sheet(h)
            want, labels = expected_rows(tl)
            got = [({"kind": "chordrow", "chords": r["chords"]} if r["kind"] == "chordrow" else
                    {"kind": "lyl", "text": r["text"], "chords": r["chords"]}) for r in p.rows]
            tag = f"{slug} {vo or 'default'}"
            check(f"html rows == place_chords (text + chord syllables): {tag}", got == want,
                  next(((a, b) for a, b in zip(got, want) if a != b), (len(got), len(want))))
            check(f"html group labels: {tag}", p.labels == labels, (p.labels[:4], labels[:4]))
            words = [("".join(w["text"] for w in ln["words"])) for ln in tl["lyrics"] if ln["words"]]
            check(f"html lyric lines == the timeline's words: {tag}", [r["text"] for r in p.rows if r["kind"] == "lyl"] == words)
            low = h.lower()
            # what could load something: the style sheet and the attribute values (the svg xmlns is
            # a name, not a fetch); a URL in the lyrics is escaped text, as the other checks show
            code = (p.style + "\n" + "\n".join(v for v in p.values if v != "http://www.w3.org/2000/svg")).lower()
            check(f"html static, self-contained: {tag}", "<script" not in low and not ({"img", "link", "iframe", "object", "embed", "script"} & p.tags)
                  and not {"src", "href", "srcset", "poster", "data", "action"} & set(p.attrs) and not any(a.startswith("on") for a in p.attrs)
                  and "url(" not in code and "@import" not in code and "http:" not in code and "https:" not in code and "//" not in code,
                  sorted({"img", "link", "iframe", "object", "embed", "script"} & p.tags) or [v for v in p.values if "//" in v][:3])
            if slug == "fx" and vo:
                v = X.voicing_for(song, opts)
                check(f"html header names the key / capo: {tag}", f"調 <b>{v.actual_key}</b>" in h
                      and (not v.capo or f"Capo <b>{v.capo}</b>" in h and v.shape_key in h))
    # chord names follow the options (the fixture starts on D in D)
    song = X.load_song(lib, "fx")
    first = lambda **o: parse_sheet(X.produce(X.get("html"), song, opts_for("html", song, **o)).data.decode()).rows[0]["chords"][0]  # noqa: E731
    check("fixture: first chord D", first() == "D")
    check("transpose +2 -> E", first(transpose=2) == "E")
    check("capo 3, shape -> B (= transpose(D, -3) in B)", first(capo=3) == sheet.transpose_chord("D", -3, sheet.transpose_key("D", -3)) == "B")
    check("capo 3, actual -> D", first(capo=3, chords="actual") == "D")
    check("+2 capo 3 shape -> Db, actual -> E", first(transpose=2, capo=3) == "Db" and first(transpose=2, capo=3, chords="actual") == "E")
    check("capo up to 11 (the pages' shape E over a high key): −3 capo 10 shape -> Db, actual -> B",
          first(transpose=-3, capo=10) == sheet.transpose_chord("D", -13, sheet.transpose_key("D", -13)) == "Db"
          and first(transpose=-3, capo=10, chords="actual") == "B" and first(capo=11) == "Eb")
    # options
    H = lambda slug="syn", **o: X.produce(X.get("html"), X.load_song(lib, slug), opts_for("html", X.load_song(lib, slug), **o)).data.decode()  # noqa: E731
    base = parse_sheet(H())
    check("synthetic song covers: interlude, outro, two chords on a syllable, chords after the last word",
          {"Intro", "Interlude", "Outro"} <= set(base.labels)
          and any(len([c for c, n in r["chords"]]) > len({n for c, n in r["chords"]}) for r in base.rows if r["kind"] == "lyl")
          and any(r["chords"] and r["chords"][-1][1] == len(re.sub(r"\s", "", r["text"])) for r in base.rows if r["kind"] == "lyl"),
          base.labels)
    off = parse_sheet(H(show_chords=False))
    want_off, lab_off = expected_rows(X.chord_timeline(X.load_song(lib, "syn"), opts_for("html", X.load_song(lib, "syn"))), False)
    check("chords off: lyrics only, no chord-only rows, same text",
          [r for r in off.rows if r["kind"] == "chordrow"] == [] and all(not r["chords"] for r in off.rows)
          and [r["text"] for r in off.rows] == [r["text"] for r in want_off] and off.labels == lab_off)
    check("labels off: no section headings", parse_sheet(H(labels=False)).labels == [] and "<h3>" not in H(labels=False))
    used = XH.used_chords(X.chord_timeline(X.load_song(lib, "syn"), opts_for("html", X.load_song(lib, "syn"))))
    dg = parse_sheet(H(diagrams=True))
    check("diagrams: one svg per chord used", dg.svgs == len(used) and used and parse_sheet(H()).svgs == 0, (dg.svgs, len(used)))
    check("diagrams ignored when chords are off", parse_sheet(H(diagrams=True, show_chords=False)).svgs == 0)
    check("columns: 2 -> cols2 multicol; 1 -> none", 'class="sheet cols2"' in H(cols=2) and "cols2\"" not in H(cols=1))
    check("font: s/m/l -> 16/19/23 px", all(f".sheet{{font-size:{px}px" in H(font=f) for f, px in (("s", 16), ("m", 19), ("l", 23))))
    check("paper: @page A4 portrait / landscape", "size:A4 portrait" in H() and "size:A4 landscape" in H(paper="landscape"))
    check("sections never split: break-inside:avoid on .grp", ".grp{break-inside:avoid;page-break-inside:avoid" in H())
    foot = 'CCLI 1234567 "授權" \\ </style><script>alert(1)</script>'
    hf = H(footer=foot)
    pf = parse_sheet(hf)
    check("footer: on the page and in the print margin, escaped", hf.count("</style>") == 1 and "<script" not in hf.lower()
          and "@bottom-left{content:\"CCLI 1234567 \\\"授權\\\" \\\\ \\3c /style\\3e \\3c script\\3e alert(1)\\3c /script\\3e \"" in hf
          and '<footer class="foot">CCLI 1234567 &quot;授權&quot; \\ &lt;/style&gt;' in hf and "@bottom-left" in pf.style)
    check("footer empty by default: no footer element, no footer margin box", "<footer" not in H() and "@bottom-left" not in H())
    hx = H("xss")
    check("hostile title / key / chord / strum escaped", "<script" not in hx.lower() and "<img" not in hx and "<b>X" not in hx
          and "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;" in hx and "&lt;b&gt;X&lt;/b&gt;" in hx and "刷法" not in hx)
    # diagrams port: a few shapes like show.html
    sf = XH.shape_for
    check("shape_for: open chords, barre shapes, slash bass", sf("G")["frets"] == [3, 2, 0, 0, 0, 3] and sf("D/F#")["frets"] == [2, 0, 0, 2, 3, 2]
          and sf("Bb")["frets"] == [-1, 1, 3, 3, 3, 1] and sf("F#m")["frets"] == [2, 4, 4, 2, 2, 2] and sf("N") is None, sf("Bb"))
    check("preview: iframe == the HTML download", X.make_preview(X.get("html"), X.load_song(lib, "syn"), opts_for("html", X.load_song(lib, "syn")))["html"] == H())
    pp = X.make_preview(X.get("pdf"), X.load_song(lib, "syn"), opts_for("pdf", X.load_song(lib, "syn"), transpose=2))
    check("pdf / png preview: the same HTML", pp["type"] == "iframe" and pp["html"] == H(transpose=2)
          and X.make_preview(X.get("png"), X.load_song(lib, "syn"), opts_for("png", X.load_song(lib, "syn"), transpose=2))["html"] == H(transpose=2))


def sec_chordpro(lib, slugs):
    for slug in slugs:
        song = X.load_song(lib, slug)
        for vo in VOICINGS:
            opts = opts_for("chordpro", song, **vo)
            cho = X.produce(X.get("chordpro"), song, opts).data.decode("utf-8")
            tl = X.chord_timeline(song, opts)
            tag = f"{slug} {vo or 'default'}"
            lines = cho.split("\n")
            body = [ln for ln in lines if ln and not ln.startswith("{")]
            want = mst_rows(cho_safe(tl))
            check(f"chordpro lines == .mst lines (same chords on the same syllables): {tag}", body == want,
                  next(((a, b) for a, b in zip(body, want) if a != b), (len(body), len(want))))
            words = [("".join(w["text"] for w in ln["words"])) for ln in cho_safe(tl)["lyrics"] if ln["words"]]
            stripped = [re.sub(r"\[[^\]]*\]", "", ln).rstrip() for ln in body]
            check(f"chordpro without directives / chords == lyrics: {tag}", [s for s in stripped if s.strip()] == [w.rstrip() for w in words],
                  next(((a, b) for a, b in zip([s for s in stripped if s.strip()], words) if a != b.rstrip()), None))
            check(f"chordpro: no lyric line is a comment: {tag}", not any(ln.startswith("#") for ln in lines))
            head = lines[:6]
            v = X.voicing_for(song, opts)
            check(f"chordpro {{title}} {{key}} {{capo}}: {tag}", head[0] == f"{{title: {tl['title']}}}"
                  and (f"{{key: {v.written_key}}}" in head if tl.get("key") else not any(x.startswith("{key") for x in head))
                  and ((f"{{capo: {v.capo}}}" in head) if v.capo else not any(x.startswith("{capo") for x in head)), head)
            opens = re.findall(r"^\{start_of_(\w+)", cho, re.M)
            closes = re.findall(r"^\{end_of_(\w+)\}", cho, re.M)
            # one environment per labelled lyric group; a song whose lyrics have no section labels
            # (most real songs) has none - the synthetic songs below must have them
            envs = [{"c": "chorus", "b": "bridge"}.get(sheet.section_kind(g["name"]), "verse")
                    for g in sheet.place_chords(tl)["groups"] if g["kind"] != "inst" and g["header"] and g["name"]]
            check(f"chordpro sections balanced: {tag}", opens == closes == envs and (opens or slug.startswith("real")), (opens, closes, envs))
    cho = X.produce(X.get("chordpro"), X.load_song(lib, "syn"), opts_for("chordpro", X.load_song(lib, "syn"))).data.decode()
    check("chordpro: chorus / bridge / verse environments, Intro as a comment",
          "{start_of_chorus: Chorus}" in cho and "{start_of_bridge: Bridge}" in cho and "{start_of_verse: Verse}" in cho
          and "{comment: Intro}" in cho and "{tempo: 90}" in cho and "{time: 4/4}" in cho, cho[:300])
    check("chordpro: UTF-8 without BOM, no blank line at the end", not cho.startswith("﻿") and cho.endswith("\n") and not cho.endswith("\n\n"))
    cx = X.produce(X.get("chordpro"), X.load_song(lib, "xss"), opts_for("chordpro", X.load_song(lib, "xss"))).data.decode()
    check("chordpro: braces in the title cannot open a directive", cx.split("\n")[0].count("{") == 1 and cx.split("\n")[0].count("}") == 1)
    # lyrics a reader would take for a chord / directive / comment (real songs whose lyrics came from
    # a video description): read back like a ChordPro reader, every line's text is still there
    bt = synth_timeline("Brackets")
    odd = ["[錄音 Recording] Studio (CA)", "#讚美之泉 #我們愛", "{tempo: 200} 不是指令", "a]b[c"]
    for ln, t in zip([l for l in bt["lyrics"] if l["words"]], odd):
        ln["words"] = [{"text": t, "start": ln["words"][0]["start"], "end": ln["words"][-1]["end"]}]
        ln["line"] = t
    cb = XS.build_chordpro(bt)
    read = [re.sub(r"\[[^\]]*\]", "", ln).strip() for ln in cb.split("\n") if ln and not ln.startswith(("{", "#"))]
    read = [x for x in read if x]
    check("chordpro: lyric [x] {x} #x read back as lyrics (( ) and the full-width \uff03)",
          read[:4] == ["(錄音 Recording) Studio (CA)", "\uff03讚美之泉 #我們愛", "(tempo: 200) 不是指令", "a)b(c"]
          and "{tempo: 200}" not in cb, read[:4])
    check("chordpro: tempo directive not doubled by the lyrics", cb.count("{tempo:") == 1)


def cho_escaped_only(old: str, new: str) -> bool:
    """ChordPro ``new`` differs from ``old`` (an older exporter) only by the lyric escapes: same lines,
    directives unchanged, and every changed character is [ ] { } -> ( ) or # -> the full-width one."""
    ok = {("[", "("), ("]", ")"), ("{", "("), ("}", ")"), ("#", "＃")}
    a, b = old.split("\n"), new.split("\n")
    return len(a) == len(b) and all(
        x == y or (not x.startswith("{") and len(x) == len(y) and all(p == q or (p, q) in ok for p, q in zip(x, y)))
        for x, y in zip(a, b))


def cho_safe(tl: dict) -> dict:
    """The timeline with its words as ChordPro writes them: [ ] { } -> ( ), a line's leading # -> \uff03."""
    t = json.loads(json.dumps(tl))
    for ln in t["lyrics"]:
        for i, w in enumerate(ln["words"]):
            w["text"] = w["text"].translate(str.maketrans("[]{}", "()()"))
            if i == 0 and w["text"].startswith("#"):
                w["text"] = "\uff03" + w["text"][1:]
    return t


def _pdf_mediabox(data: bytes):
    m = re.search(rb"/MediaBox\s*\[\s*0\s+0\s+([\d.]+)\s+([\d.]+)\s*\]", data)
    return (float(m.group(1)), float(m.group(2))) if m else None


def sec_pdf(lib):
    exe = headless.find_browser()
    if not check("a system browser (Edge / Chrome) is found", exe is not None):
        return
    print(f"  browser: {headless.browser_label(exe)}")
    e = X.get("pdf")
    res = {}
    for slug, o in (("fx", {}), ("syn", dict(transpose=2, capo=3, diagrams=True, footer="CCLI 12345")), ("long", {}),
                    ("long", dict(cols=2, paper="landscape")), ("long", dict(cols=2)), ("long", dict(show_chords=False, font="s"))):
        song = X.load_song(lib, slug)
        opts = opts_for("pdf", song, **o)
        logs = []
        t0 = time.time()
        out = X.export_to_file(e, song, opts, X.ExportContext(on_log=logs.append))
        data = out.path.read_bytes()
        n = XS.pdf_page_count(data)
        mb = _pdf_mediabox(data)
        tag = f"{slug} {o or 'default'}"
        res[(slug, json.dumps(o, sort_keys=True))] = n
        land = o.get("paper") == "landscape"
        check(f"pdf: valid file, A4 {'landscape' if land else 'portrait'}, {n} page(s), {time.time() - t0:.1f}s: {tag}",
              data.startswith(b"%PDF-") and b"%%EOF" in data[-64:] and 1 <= n <= 12 and mb is not None
              and abs(mb[0] - (842 if land else 595)) < 3 and abs(mb[1] - (595 if land else 842)) < 3, (n, mb))
        check(f"pdf: selectable text (fonts with ToUnicode): {tag}", b"/ToUnicode" in data and b"/FontFile" in data)
        check(f"pdf: log names the browser and the page count: {tag}", any("PDF" in x and headless.browser_label(exe) in x for x in logs)
              and any(f"共 {n} 頁" in x for x in logs), logs)
        check(f"pdf: file name: {tag}", out.filename.endswith(".pdf") and " - 歌譜" in out.filename)
    n1 = res[("fx", "{}")]
    nl = res[("long", "{}")]
    n2 = res[("long", json.dumps({"cols": 2}, sort_keys=True))]
    nland = res[("long", json.dumps({"cols": 2, "paper": "landscape"}, sort_keys=True))]
    check("pdf page counts are reasonable: short song 1 page, long song more, 2 columns fewer", n1 == 1 and nl >= 2 and n2 < nl
          and nland <= nl, (n1, nl, n2, nland))
    song = X.load_song(lib, "fx")
    before = len(list(song.cache_dir.glob("pdf-*.pdf")))
    X.export_to_file(e, song, opts_for("pdf", song), X.ExportContext())
    check("pdf: same options -> cached file reused", len(list(song.cache_dir.glob("pdf-*.pdf"))) == before)


def sec_png(lib):
    from PIL import Image

    if headless.find_browser() is None:
        return
    e = X.get("png")
    for slug, o, w in (("fx", {}, 1588), ("syn", dict(scale=1, cols=2, paper="landscape"), 1123), ("long", dict(font="l", diagrams=True), 1588)):
        song = X.load_song(lib, slug)
        opts = opts_for("png", song, **o)
        t0 = time.time()
        out = X.export_to_file(e, song, opts, X.ExportContext())
        with Image.open(out.path) as im:
            im.load()
            size = im.size
            bottom = XS.content_bottom(im)
            last = im.convert("L").crop((0, size[1] - 20, size[0], size[1]))
            blank_tail = last.getextrema()[0] > 245
        tag = f"{slug} {o or 'default'}"
        rows = sum(len(g["rows"]) for g in sheet.place_chords(song.timeline())["groups"] if g["kind"] == "lyr")
        scale = opts["scale"]
        check(f"png: width {w}, height {size[1]}, {time.time() - t0:.1f}s: {tag}", size[0] == w and size[1] > 300, size)
        check(f"png: nothing cut off (white margin under the last line): {tag}", blank_tail and size[1] - bottom >= 20 * scale,
              (size, bottom))
        check(f"png: tall enough for every line: {tag}", size[1] / scale >= rows * 19 * (0.5 if opts["cols"] == 2 else 1), (size, rows))
    # a capture that has to grow: the first guess is forced far too small
    song = X.load_song(lib, "long")
    real = XS._estimate_height
    XS._estimate_height = lambda s, o: 500
    try:
        out = X.export_to_file(e, song, opts_for("png", song, scale=1, footer="tail-check"), X.ExportContext())
        with Image.open(out.path) as im:
            im.load()
            ok = im.size[1] > 2000 and im.convert("L").crop((0, im.size[1] - 16, im.size[0], im.size[1])).getextrema()[0] > 245
            sz = im.size
    finally:
        XS._estimate_height = real
    check("png: a too-small first capture is retried taller (long song complete)", ok, sz)
    real_max = XS.PNG_MAX_CSS_HEIGHT
    XS.PNG_MAX_CSS_HEIGHT = 900
    try:
        check("png: a sheet longer than one image allows -> clear error, nothing cached",
              raises(lambda: X.export_to_file(e, song, opts_for("png", song, scale=1, font="s"), X.ExportContext()), X.ExportError, "歌譜太長")
              and not list(song.cache_dir.glob(".tmp-*")))
    finally:
        XS.PNG_MAX_CSS_HEIGHT = real_max


def sec_fallback(lib, tmp):
    keep = os.environ.get(headless.ENV_BROWSER)
    os.environ[headless.ENV_BROWSER] = str(tmp / "no-such-browser" / "msedge.exe")
    try:
        check("AUTOSTRUM_BROWSER = a missing file -> no browser", headless.find_browser() is None)
        song = X.load_song(lib, "syn")
        opts = opts_for("pdf", song, transpose=2, capo=1, cols=2, paper="landscape", footer="CCLI 1")
        p = X.make_preview(X.get("pdf"), song, opts)
        fb = p.get("fallback") or {}
        check("no browser: pdf preview still shown, info says so, fallback 改用瀏覽器列印",
              p["type"] == "iframe" and "無法自動產生 PDF" in p["info"] and fb.get("label") == "改用瀏覽器列印"
              and fb["url"].startswith("/api/export/syn/html/preview/file?") and "Ctrl+P" in fb.get("note", ""), p.get("info"))
        q = dict(parse_qsl(urlsplit(fb["url"]).query, keep_blank_values=True))
        ho = X.parse_options(X.get("html"), song, q)
        check("fallback URL: options the server accepts, same sheet", {k: ho[k] for k in ho} == {k: opts[k] for k in ho})
        path, mime = X.preview_file(X.get("html"), song, ho)
        check("fallback page: the HTML of these options, served as text/html", mime.startswith("text/html")
              and path.read_text(encoding="utf-8") == X.produce(X.get("html"), song, ho).data.decode() and path.parent == song.cache_dir)
        for _ in range(8):
            X.preview_file(X.get("html"), song, dict(ho, font=["s", "m", "l"][_ % 3], cols=1 + _ % 2))
        check("fallback pages: only the newest few kept", len(list(song.cache_dir.glob("print-*.html"))) <= XS.PRINT_KEEP)
        check("no browser: PDF job -> clear error naming the fallback", raises(lambda: X.export_to_file(X.get("pdf"), song, opts, X.ExportContext()),
                                                                            X.ExportError, "改用瀏覽器列印"))
        check("no browser: PNG job -> clear error", raises(lambda: X.export_to_file(X.get("png"), song, opts_for("png", song), X.ExportContext()),
                                                           X.ExportError, "改用瀏覽器開啟"))
        check("no browser: nothing cached, no temp files", not list(song.cache_dir.glob("pdf-*")) and not list(song.cache_dir.glob(".tmp-*")))
        pn = X.make_preview(X.get("png"), song, opts_for("png", song))
        check("no browser: png fallback 改用瀏覽器開啟", pn["fallback"]["label"] == "改用瀏覽器開啟" and "無法自動產生 PNG" in pn["info"])
        os.environ[headless.ENV_BROWSER] = "none"
        check("AUTOSTRUM_BROWSER=none -> no browser", headless.find_browser() is None)
    finally:
        if keep is None:
            os.environ.pop(headless.ENV_BROWSER, None)
        else:
            os.environ[headless.ENV_BROWSER] = keep
    if headless.find_browser() is None:
        return
    p = X.make_preview(X.get("pdf"), X.load_song(lib, "syn"), opts_for("pdf", X.load_song(lib, "syn")))
    check("with a browser: fallback still offered for failures", p["fallback"]["note"].startswith("自動產生失敗時"))
    # cancel while the browser runs: killed, no temp file, no profile left behind
    song = X.load_song(lib, "long")
    prof_before = set(Path(tempfile.gettempdir()).glob("autostrum-headless-*"))
    flag = {"c": False}
    started = threading.Event()

    def on_log(s):
        if "產生 PDF" in s:
            started.set()
            threading.Timer(0.15, lambda: flag.update(c=True)).start()

    t0 = time.time()
    ok = raises(lambda: X.export_to_file(X.get("pdf"), song, opts_for("pdf", song, font="l", cols=2),
                                         X.ExportContext(on_log=on_log, is_cancelled=lambda: flag["c"])), X.ExportCancelled)
    check("cancel during the browser run -> ExportCancelled quickly", ok and started.is_set() and time.time() - t0 < 15)
    check("cancel: no temp files, nothing cached", not list(song.cache_dir.glob(".tmp-*")) and not list(song.cache_dir.glob("pdf-*")))
    left = set(Path(tempfile.gettempdir()).glob("autostrum-headless-*")) - prof_before
    check("browser profiles removed after every run", not left, [p.name for p in left])
    # the browser failing to write the file -> ExportError, not a crash (python.exe stands in for a
    # browser that refuses the headless flags, like one disabled by group policy)
    os.environ[headless.ENV_BROWSER] = sys.executable
    try:
        check("browser runs but writes nothing -> ExportError (group policy hint)",
              raises(lambda: X.export_to_file(X.get("pdf"), X.load_song(lib, "fx"), opts_for("pdf", X.load_song(lib, "fx"), font="s"),
                                              X.ExportContext()), X.ExportError, "沒有產生 PDF"))
    finally:
        if keep is None:
            os.environ.pop(headless.ENV_BROWSER, None)
        else:
            os.environ[headless.ENV_BROWSER] = keep


# ------------------------------------------------------------------ end to end (temporary server)
def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server(lib: Path, log, env_extra=None):
    port = free_port()
    env = dict(os.environ, PYTHONIOENCODING="utf-8", **(env_extra or {}))
    p = subprocess.Popen([sys.executable, str(ROOT / "server.py"), "--port", str(port), "--quiet", "--library", str(lib)],
                         cwd=str(ROOT), env=env, stdout=log, stderr=log)
    for _ in range(150):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/library", timeout=1).read()
            return p, port
        except OSError:
            if p.poll() is not None:
                break
            time.sleep(0.1)
    return p, port


def req(port, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    try:
        h = dict(headers or {})
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            h["Content-Type"] = "application/json"
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    finally:
        c.close()


def wait_job(port, jid, timeout=90):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st, _, b = req(port, "GET", f"/api/jobs/{jid}")
        v = json.loads(b) if st == 200 else {}
        if v.get("status") in ("done", "error", "cancelled"):
            return v
        time.sleep(0.2)
    return {"status": "timeout"}


def cd_name(h):
    v = h.get("content-disposition", "")
    return unquote(v.split("filename*=UTF-8''", 1)[1]) if "filename*=UTF-8''" in v else ""


def sec_server(lib, tmp):
    log = open(tmp / "server.log", "w", encoding="utf-8")
    srv, P = start_server(lib, log)
    srv2, P2 = start_server(lib, log, {headless.ENV_BROWSER: str(tmp / "missing" / "msedge.exe")})
    print(f"  servers on ports {P} / {P2} (PIDs {srv.pid} / {srv2.pid})")
    try:
        st, _, b = req(P, "GET", "/api/export/syn")
        info = json.loads(b) if st == 200 else {}
        fm = {f["id"]: f for f in info.get("formats", [])}
        check("server: describe lists html pdf png chordpro, available", st == 200 and all(fm.get(f, {}).get("available") for f in ("html", "pdf", "png", "chordpro")))
        song = X.load_song(lib, "syn")
        st, h, b = req(P, "GET", "/api/export/syn/html?transpose=2&capo=3&cols=2&footer=CCLI%201")
        want = X.produce(X.get("html"), song, opts_for("html", song, transpose=2, capo=3, cols=2, footer="CCLI 1")).data
        check("server: HTML download == produce(), attachment, text/html, locked CSP", st == 200 and b == want
              and h.get("content-type", "").startswith("text/html") and h.get("content-disposition", "").startswith("attachment")
              and cd_name(h).endswith(".html") and h.get("content-security-policy", "").startswith("default-src 'none'"), (st, cd_name(h)))
        st, h, b = req(P, "GET", "/api/export/syn/chordpro?capo=2")
        check("server: ChordPro download", st == 200 and b.decode() == XS.build_chordpro(X.chord_timeline(song, opts_for("chordpro", song, capo=2)))
              and cd_name(h).endswith("(G, Capo 2).cho"), cd_name(h))
        for path, code in (("/api/export/syn/pdf/preview?paper=a3", 400), ("/api/export/syn/pdf", 400), ("/api/export/syn/html?scale=2", 400),
                           ("/api/export/syn/png/preview?scale=3", 400), ("/api/export/syn/html?show_chords=maybe", 400)):
            st, _, _ = req(P, "GET", path)
            check(f"server: GET {path} -> {code}", st == code, st)
        st, _, b = req(P, "GET", "/api/export/syn/pdf/preview?transpose=2&cols=2")
        pv = json.loads(b) if st == 200 else {}
        check("server: pdf preview = iframe HTML + fallback link", st == 200 and pv.get("type") == "iframe" and pv["html"].startswith("<!doctype html>")
              and pv.get("fallback", {}).get("label") == "改用瀏覽器列印", pv.get("info"))
        st, h, b = req(P, "GET", pv["fallback"]["url"]) if pv.get("fallback") else (0, {}, b"")
        check("server: fallback URL shows the printable sheet inline", st == 200 and h.get("content-type", "").startswith("text/html")
              and h.get("content-disposition", "").startswith("inline") and b.decode() == pv["html"]
              and h.get("content-security-policy", "").startswith("default-src 'none'"), (st, h.get("content-disposition")))
        st, _, _ = req(P, "GET", pv["fallback"]["url"], headers={"Origin": "http://evil.example"}) if pv.get("fallback") else (0, 0, 0)
        check("server: fallback page from another site -> 403", st == 403)
        if headless.find_browser() is not None and not NO_BROWSER:
            st, _, b = req(P, "POST", "/api/export/syn/pdf", {"options": {"paper": "landscape", "cols": 2, "transpose": 2}})
            jid = json.loads(b).get("job") if st == 200 else None
            v = wait_job(P, jid) if jid else {}
            ok = v.get("status") == "done"
            st, h, pdf = req(P, "GET", v["result"]["url"]) if ok else (0, {}, b"")
            check("server: PDF job -> landscape PDF with the song name", ok and pdf.startswith(b"%PDF-") and (_pdf_mediabox(pdf) or (0,))[0] > 800
                  and cd_name(h).endswith(".pdf") and h.get("content-type") == "application/pdf", v.get("error"))
            st, _, b = req(P, "POST", "/api/export/syn/png", {"options": {"scale": 1}})
            jid = json.loads(b).get("job") if st == 200 else None
            v = wait_job(P, jid) if jid else {}
            ok = v.get("status") == "done"
            st, h, png = req(P, "GET", v["result"]["url"]) if ok else (0, {}, b"")
            from PIL import Image
            import io

            check("server: PNG job -> 794 px wide image", ok and png.startswith(b"\x89PNG") and Image.open(io.BytesIO(png)).size[0] == 794
                  and h.get("content-type") == "image/png", v.get("error"))
            st, _, b = req(P, "POST", "/api/export/syn/zip", {"items": [{"format": "pdf"}, {"format": "chordpro"}, {"format": "html"}, {"format": "mst"}]})
            jid = json.loads(b).get("job") if st == 200 else None
            v = wait_job(P, jid) if jid else {}
            if check("server: ZIP with pdf + chordpro + html + mst", v.get("status") == "done", v.get("error")):
                import io
                import zipfile

                names = zipfile.ZipFile(io.BytesIO(req(P, "GET", v["result"]["url"])[2])).namelist()
                check("server: ZIP entries", sorted(n.rsplit(".", 1)[1] for n in names) == ["cho", "html", "mst", "pdf"], names)
        # a server on a computer without Edge / Chrome
        st, _, b = req(P2, "GET", "/api/export/syn/pdf/preview")
        pv2 = json.loads(b) if st == 200 else {}
        check("no browser (server): preview works, info + fallback", st == 200 and "無法自動產生" in pv2.get("info", "")
              and pv2.get("fallback", {}).get("label") == "改用瀏覽器列印")
        st, _, b = req(P2, "POST", "/api/export/syn/pdf", {"options": {"font": "s", "labels": False}})  # not cached by the first server
        jid = json.loads(b).get("job") if st == 200 else None
        v = wait_job(P2, jid) if jid else {}
        check("no browser (server): PDF job fails with the reason and the way out", v.get("status") == "error"
              and "改用瀏覽器列印" in (v.get("error") or "") and "Edge" in (v.get("error") or ""), v)
        st, h, b = req(P2, "GET", pv2["fallback"]["url"]) if pv2.get("fallback") else (0, {}, b"")
        check("no browser (server): the fallback page opens", st == 200 and b"<h1>" in b)
        sec_chrome(lib, tmp, P, P2)
    finally:
        for s in (srv, srv2):
            s.terminate()  # by PID
            try:
                s.wait(5)
            except subprocess.TimeoutExpired:
                s.kill()
        log.close()


def sec_chrome(lib, tmp, P, P2):
    """Chrome opens the exported HTML (sections avoid breaks, no overflow on a phone, 2 columns) and
    export.html: PDF preview + download; without a browser: 改用瀏覽器列印 link and the job error."""
    try:
        from selenium import webdriver
    except ImportError:
        print("  (selenium not installed: browser layout checks skipped)")
        return
    song = X.load_song(lib, "syn")
    f1 = tmp / "sheet_cols2.html"
    f1.write_bytes(X.produce(X.get("html"), song, opts_for("html", song, cols=2, diagrams=True)).data)
    f2 = tmp / "sheet_large.html"  # large font: Chinese rows and chords after the last word must wrap on a phone
    f2.write_bytes(X.produce(X.get("html"), song, opts_for("html", song, font="l")).data)
    dl = tmp / "downloads"
    dl.mkdir(exist_ok=True)
    opt = webdriver.ChromeOptions()
    for a in ("--headless=new", "--window-size=1280,1000", "--no-first-run"):
        opt.add_argument(a)
    opt.add_experimental_option("prefs", {"download.default_directory": str(dl), "download.prompt_for_download": False})
    try:
        drv = webdriver.Chrome(options=opt)
    except Exception as e:  # noqa: BLE001
        print(f"  (Chrome / chromedriver not usable: {e!r:.120}; browser layout checks skipped)")
        return
    try:
        js = drv.execute_script
        drv.get(f1.as_uri())
        check("chrome: every section avoids page / column breaks", js("return [...document.querySelectorAll('.grp')].every(g => getComputedStyle(g).breakInside === 'avoid')")
              and js("return document.querySelectorAll('.grp').length") > 3)
        check("chrome: 2 columns at desktop width", js("return getComputedStyle(document.querySelector('.sheet')).columnCount") == "2")
        check("chrome: no script ran / no external request", js("return performance.getEntriesByType('resource').length") == 0)
        cws = js("""const out = []; for(const row of document.querySelectorAll('.lyl')){ const c = [...row.querySelectorAll('.c')].map(e => e.getBoundingClientRect());
                     for(let i = 1; i < c.length; i++) if(Math.abs(c[i].top - c[i-1].top) < 2 && c[i].left < c[i-1].right - 0.5) out.push(row.textContent); } return out;""")
        check("chrome: chord names never overlap", not cws, cws[:2])
        drv.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 1, "mobile": True})
        time.sleep(0.3)
        drv.get(f1.as_uri())
        check("chrome 390 px: one column, no horizontal overflow", js("return getComputedStyle(document.querySelector('.sheet')).columnCount") in ("1", "auto")
              and js("return document.documentElement.scrollWidth <= window.innerWidth + 1"), js("return document.documentElement.scrollWidth"))
        drv.get(f2.as_uri())
        check("chrome 390 px, large font: lines wrap, nothing sticks out of the page", js("return document.documentElement.scrollWidth <= window.innerWidth + 1")
              and js("return [...document.querySelectorAll('.cw')].every(e => e.getBoundingClientRect().right <= innerWidth + 1)"),
              js("return Math.max(...[...document.querySelectorAll('.cw')].map(e => e.getBoundingClientRect().right))"))
        cws = js("""const out = []; for(const row of document.querySelectorAll('.lyl')){ const c = [...row.querySelectorAll('.c')].map(e => e.getBoundingClientRect());
                     for(let i = 1; i < c.length; i++) if(Math.abs(c[i].top - c[i-1].top) < 2 && c[i].left < c[i-1].right - 0.5) out.push(row.textContent); } return out;""")
        check("chrome 390 px: chord names never overlap", not cws, cws[:2])
        drv.execute_cdp_cmd("Emulation.clearDeviceMetricsOverride", {})
        sec_export_page(drv, js, dl, P, P2)
    finally:
        drv.quit()


def sec_export_page(drv, js, dl, P, P2):
    def wait(cond, timeout=10.0):
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                if js("return !!(" + cond + ")"):
                    return True
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.15)
        return False

    drv.execute_cdp_cmd("Browser.setDownloadBehavior", {"behavior": "allow", "downloadPath": str(dl)})
    # a computer without Edge / Chrome (second server)
    drv.get(f"http://127.0.0.1:{P2}/export.html?slug=syn&fmt=pdf")
    check("export page (no browser): PDF selected, sheet preview in the iframe",
          wait("ST.info && document.querySelector('#pvBody iframe') && document.querySelector('#pvBody iframe').srcdoc.includes('<h1>合成歌</h1>')"))
    check("export page (no browser): 改用瀏覽器列印 link + reason in the preview title",
          wait("!document.querySelector('#fbLink').hidden && document.querySelector('#fbLink').textContent.includes('改用瀏覽器列印')")
          and js("return document.querySelector('#fbLink a').getAttribute('href')").startswith("/api/export/syn/html/preview/file?")
          and "無法自動產生" in js("return document.querySelector('#pvTitle').textContent"))
    js("document.querySelector('input[name=o_font][data-ci=\"2\"]').click()")  # options no earlier test produced (no cached PDF)
    wait("ST.pv && ST.pv.html && ST.pv.html.includes('font-size:23px')")
    js("document.querySelector('#dlBtn').click()")
    check("export page (no browser): 下載 PDF -> error naming the way out", wait("document.querySelector('#dlErr').textContent.includes('改用瀏覽器列印')", 20),
          js("return document.querySelector('#dlErr').textContent"))
    href = js("return document.querySelector('#fbLink a').href")
    drv.get(href)
    check("fallback link opens the sheet as a page (styles allowed by the CSP)", wait("document.querySelector('h1') && document.querySelector('.sheet')")
          and js("return getComputedStyle(document.querySelector('h1')).fontSize") == "28px")
    # with a browser: download a PDF through the page
    drv.get(f"http://127.0.0.1:{P}/export.html?slug=syn&fmt=png")
    check("export page: PNG selected, iframe preview, info names the image width",
          wait("ST.info && document.querySelector('#pvBody iframe') && document.querySelector('#pvTitle').textContent.includes('長圖')"))
    drv.get(f"http://127.0.0.1:{P}/export.html?slug=syn&fmt=pdf")
    wait("ST.info && document.querySelector('#pvBody iframe')")
    if headless.find_browser() is None or NO_BROWSER:
        return
    for f in list(dl.iterdir()):
        f.unlink()
    js("document.querySelector('#dlBtn').click()")
    check("export page: 下載 PDF -> job done", wait("document.querySelector('#dlJob .jobst').textContent === '完成'", 60),
          js("return document.querySelector('#dlErr').textContent"))
    got = None
    t0 = time.time()
    while time.time() - t0 < 20 and got is None:
        got = next((p for p in dl.iterdir() if p.suffix == ".pdf"), None)
        time.sleep(0.2)
    time.sleep(0.3)
    check("export page: the PDF is downloaded with the song name", got is not None and got.name.startswith("合成歌 - 歌譜")
          and got.read_bytes().startswith(b"%PDF-"), got and got.name)


SECTIONS = [
    ("registry", lambda c: sec_registry(c["lib"])),
    ("html", lambda c: sec_html(c["lib"], c["slugs"])),
    ("chordpro", lambda c: sec_chordpro(c["lib"], c["slugs"])),
    ("fallback + cancel", lambda c: sec_fallback(c["lib"], c["tmp"])),
    ("pdf", lambda c: None if NO_BROWSER else sec_pdf(c["lib"])),
    ("png", lambda c: None if NO_BROWSER else sec_png(c["lib"])),
    ("server end to end", lambda c: None if NO_SERVER else sec_server(c["lib"], c["tmp"])),
    ("unsure chords", lambda c: sec_unsure(c["lib"], c["slugs"], c["tmp"])),
]


# ------------------------------------------------------------------ unsure chords (docs/plans/2026-12-round3.md 2.2-2.3, CP-B)
UNSURE_INK = (107, 107, 107)   # #6b6b6b on white


def contrast(a, b):
    """WCAG 2 contrast ratio of two sRGB colours."""
    def lum(c):
        ch = [v / 255 for v in c]
        ch = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in ch]
        return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2]
    hi, lo = sorted([lum(a), lum(b)], reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def strip_conf(tl):
    t = json.loads(json.dumps(tl))
    if isinstance(t.get("analysis"), dict):
        t["analysis"].pop("chord_confidence", None)
    for b in t["bars"]:
        for c in b.get("chord_changes") or []:
            c.pop("conf", None)
            c.pop("alt", None)
    return t


def conf_timeline() -> dict:
    """The synthetic song with chord confidence: every 4th chord change below CHORD_LOW (an Intro chord too), the
    others certain; plus unusable values (dropped, i.e. certain)."""
    tl = synth_timeline("信心測試歌", "G")
    tl.setdefault("analysis", {})["chord_confidence"] = 1
    k = 0
    for b in tl["bars"]:
        for c in b.get("chord_changes") or []:
            c["conf"] = 0.3 if k % 4 == 1 else 0.9
            if k % 4 == 1:
                c["alt"] = "Em"
            k += 1
    tl["bars"][0]["chord_changes"][0]["conf"] = 0.2   # the Intro
    tl["bars"][2]["chord_changes"][0]["conf"] = "0.1"  # unusable: certain
    tl["bars"][3]["chord_changes"][0]["conf"] = 1.5    # unusable: certain
    return tl


def want_unsure(tl) -> list:
    """The chords the sheet marks, in document order (chord rows, then each lyric row's tokens and tail)."""
    out = []
    for g in sheet.place_chords(tl, with_conf=True)["groups"]:
        if g["kind"] == "inst":
            out += [c for r in sheet.chord_rows(g["chords"]) for c, _, f in r if sheet.is_unsure(f)]
            continue
        for r in g["rows"]:
            out += [c for tk in r["tokens"] for c, _, f in tk["chords"] if sheet.is_unsure(f)] + [c for c, _, f in r["tail"] if sheet.is_unsure(f)]
    return out


def base_exports(lib, slugs, tmp):
    """{slug/format: text} made by the exporters of the commit this branch started from (merge-base with main), or
    (None, reason)."""
    import io
    import tarfile
    try:
        ref = subprocess.run(["git", "-C", str(ROOT), "merge-base", "HEAD", "main"], capture_output=True, text=True, check=True).stdout.strip()
        tar = subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", ref, "autostrum"], capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError) as e:
        return None, f"no git: {e}"
    same = subprocess.run(["git", "-C", str(ROOT), "diff", "--quiet", ref, "--", "autostrum"], capture_output=True).returncode == 0
    d = tmp / "base_code"
    d.mkdir(exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(tar)) as tf:
        tf.extractall(d)
    code = ("import sys, json\nsys.path.insert(0, sys.argv[1])\nfrom autostrum import exporters as X\nout = {}\n"
            "for slug in sys.argv[3:]:\n    s = X.load_song(sys.argv[2], slug)\n"
            "    for fid, o in (('html', {}), ('html', {'transpose': '2', 'capo': '3'}), ('chordpro', {}), ('mst', {})):\n"
            "        out[slug + '/' + fid + json.dumps(o)] = X.produce(X.get(fid), s, X.parse_options(X.get(fid), s, o)).data.decode('utf-8')\n"
            "sys.stdout.buffer.write(json.dumps(out).encode('utf-8'))\n")
    r = subprocess.run([sys.executable, "-c", code, str(d), str(lib), *slugs], capture_output=True, cwd=str(d), timeout=300)
    if r.returncode:
        return None, r.stderr.decode("utf-8", "replace")[-500:]
    return (json.loads(r.stdout.decode("utf-8")), ref[:8] + (" = this code: compared with itself" if same else "")), ""


def sec_unsure(lib, slugs, tmp):
    d = lib / "cf"
    d.mkdir()
    (d / "cf.mp3").write_bytes(b"ID3" + bytes(2000))
    tl = conf_timeline()
    (d / "cf.timeline.json").write_text(json.dumps(tl, ensure_ascii=False), encoding="utf-8")
    (d / "meta.json").write_text(json.dumps({"slug": "cf", "title": tl["title"], "duration": tl.get("duration")}, ensure_ascii=False), encoding="utf-8")
    d2 = lib / "cfx"   # the same song without confidence
    d2.mkdir()
    (d2 / "cfx.mp3").write_bytes(b"ID3" + bytes(2000))
    (d2 / "cfx.timeline.json").write_text(json.dumps(strip_conf(tl), ensure_ascii=False), encoding="utf-8")
    (d2 / "meta.json").write_text(json.dumps({"slug": "cfx", "title": tl["title"], "duration": tl.get("duration")}, ensure_ascii=False), encoding="utf-8")
    cf, cfx = X.load_song(lib, "cf"), X.load_song(lib, "cfx")
    # options: only a song with chord confidence has mark_unsure (進階, on, only with chords); ChordPro never
    fm = {f["id"]: f for f in X.describe(cf)["formats"]}
    base = ["transpose", "capo", "chords", "font", "cols", "paper", "show_chords", "diagrams", "labels", "footer"]
    mo = {x["id"]: x for x in fm["pdf"]["options"]}.get("mark_unsure") or {}
    check("U-X1 options: html / pdf / png of a song with chord confidence end with mark_unsure (進階, on, shown with chords); chordpro has none",
          [x["id"] for x in fm["pdf"]["options"]] == base + ["mark_unsure"] and [x["id"] for x in fm["html"]["options"]] == base + ["mark_unsure"]
          and [x["id"] for x in fm["png"]["options"]] == base + ["scale", "mark_unsure"] and [x["id"] for x in fm["chordpro"]["options"]] == ["transpose", "capo", "chords"]
          and (mo.get("label"), mo.get("type"), mo.get("default"), mo.get("section"), mo.get("when")) == ("標示不確定的和弦", "bool", True, "進階", {"id": "show_chords", "eq": True}),
          [x["id"] for x in fm["pdf"]["options"]])
    no = [f["id"] for f in X.describe(cfx)["formats"] for x in f["options"] if x["id"] == "mark_unsure"] \
        + [s_ for s_ in slugs if any(x["id"] == "mark_unsure" for f in X.describe(X.load_song(lib, s_))["formats"] for x in f["options"])]
    check("U-X2 a timeline without confidence: no mark_unsure anywhere (the option list is what it was); asking for it is refused",
          not no and raises(lambda: X.parse_options(X.get("html"), cfx, {"mark_unsure": "1"}), ValueError, "mark_unsure"), no)
    H = lambda song, **o: X.produce(X.get("html"), song, opts_for("html", song, **o)).data.decode("utf-8")  # noqa: E731
    # the marks: exactly the chords place_chords puts below CHORD_LOW, same rows / syllables as without marks
    for vo in (dict(), dict(transpose=2), dict(capo=3), dict(transpose=-3, capo=10, chords="actual")):
        h = H(cf, **vo)
        pr = parse_sheet(h)
        t = X.chord_timeline(cf, opts_for("html", cf, **vo))
        want, labels = expected_rows(t)
        got = [({"kind": "chordrow", "chords": r["chords"]} if r["kind"] == "chordrow" else
                {"kind": "lyl", "text": r["text"], "chords": r["chords"]}) for r in pr.rows]
        wu = want_unsure(t)
        check(f"U-X3 html marks == place_chords below CHORD_LOW (an Intro chord too), rows and syllables unchanged: {vo or 'default'}",
              pr.unsure == wu and len(wu) >= 4 and got == want and pr.labels == labels and XH.UNSURE_CSS in h
              and h.count('class="unsure"') == len(wu), (pr.unsure, wu))
    cr = contrast(UNSURE_INK, (255, 255, 255))
    print(f"  U-X4 contrast #6b6b6b on white: {cr:.2f}:1")
    from autostrum import chords as AC
    check("U-X4 the mark: #6b6b6b (>= 4.5:1 on white) + dotted underline; sheet.CHORD_LOW == chords.CHORD_LOW",
          cr >= 4.5 and XH.UNSURE_CSS.startswith(".unsure{color:#6b6b6b;text-decoration:underline dotted") and sheet.CHORD_LOW == AC.CHORD_LOW)
    # off / no chords / no confidence: exactly the page of the timeline without confidence
    plain = H(cfx)
    check("U-X5 mark_unsure off, or chords off: the same bytes as the timeline without confidence (no unsure, no extra css)",
          H(cf, mark_unsure=False) == plain and "unsure" not in plain and H(cf, show_chords=False) == H(cfx, show_chords=False)
          and H(cf, mark_unsure=False, transpose=2) == H(cfx, transpose=2))
    check("U-X6 ChordPro and .mst never mark: the same bytes as without confidence",
          X.produce(X.get("chordpro"), cf, opts_for("chordpro", cf)).data == X.produce(X.get("chordpro"), cfx, opts_for("chordpro", cfx)).data
          and X.produce(X.get("mst"), cf, X.parse_options(X.get("mst"), cf, {})).data == X.produce(X.get("mst"), cfx, X.parse_options(X.get("mst"), cfx, {})).data)
    url = XS.print_url(cf, opts_for("html", cf, mark_unsure=False))
    q = dict(parse_qsl(urlsplit(url).query))
    check("U-X7 the print fallback link carries mark_unsure (and the server accepts it)", q.get("mark_unsure") == "0"
          and X.parse_options(X.get("html"), cf, q)["mark_unsure"] is False and "mark_unsure" not in XS.print_url(cfx, opts_for("html", cfx)), url)
    pp = X.make_preview(X.get("pdf"), cf, opts_for("pdf", cf))
    check("U-X8 pdf / png preview: the same marked HTML", pp["html"] == H(cf) and 'class="unsure"' in pp["html"]
          and X.make_preview(X.get("png"), cf, opts_for("png", cf, mark_unsure=False))["html"] == H(cf, mark_unsure=False))
    # CP-B (1): an old timeline exports exactly what main exports
    res, err = base_exports(lib, slugs + ["cfx"], tmp)
    if res is None:
        print(f"  U-X9 skipped: {err}")
    else:
        outs, ref = res
        bad = []
        for key, text in outs.items():
            slug, rest = key.split("/", 1)
            fid, o = rest[:rest.index("{")], json.loads(rest[rest.index("{"):])
            song = X.load_song(lib, slug)
            now = X.produce(X.get(fid), song, X.parse_options(X.get(fid), song, o)).data.decode("utf-8")
            if now != text and not (fid == "chordpro" and cho_escaped_only(text, now)):
                bad.append(key)
        check(f"U-X9 old timelines ({len(slugs) + 1} songs): html / html +2 capo 3 / chordpro / .mst byte-identical to main ({ref})",
              not bad and len(outs) == 4 * (len(slugs) + 1), bad[:4])
    if NO_BROWSER or headless.find_browser() is None:
        print("  (no browser: the rendered marks are not checked)")
        return
    # rendered: Chrome shows the grey + dotted underline, also in greyscale; PNG with / without marks differ
    try:
        from selenium import webdriver
    except ImportError:
        webdriver = None
    if webdriver is not None:
        import io
        from PIL import Image, ImageChops
        f = tmp / "unsure.html"
        f.write_text(H(cf), encoding="utf-8")
        o = webdriver.ChromeOptions()
        o.add_argument("--headless=new")
        o.add_argument("--window-size=900,1000")
        drv = webdriver.Chrome(options=o)
        try:
            drv.get(f.as_uri())
            res = {}
            for m in ("screen", "print"):
                drv.execute_cdp_cmd("Emulation.setEmulatedMedia", {"media": "" if m == "screen" else "print"})
                el = drv.find_element("css selector", ".c .unsure")
                st = drv.execute_script("const s = getComputedStyle(arguments[0]); return [s.color, s.textDecorationLine, s.textDecorationStyle]", el)
                drv.execute_script("arguments[0].scrollIntoView({block: 'center'})", el)
                r = drv.execute_script("const r=arguments[0].getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom, devicePixelRatio]", el)
                k = r[4]
                box = (int((r[0] - 2) * k), int(r[1] * k), int((r[2] + 2) * k), int((r[3] + 10) * k))
                a = Image.open(io.BytesIO(drv.get_screenshot_as_png())).convert("L").crop(box)
                drv.execute_script("arguments[0].style.textDecorationLine = 'none'", el)
                b = Image.open(io.BytesIO(drv.get_screenshot_as_png())).convert("L").crop(box)
                drv.execute_script("arguments[0].style.textDecorationLine = ''", el)
                diff = ImageChops.difference(a, b)
                w, hh = diff.size
                px = diff.load()
                y = max(range(hh), key=lambda yy: sum(1 for x in range(w) if px[x, yy] > 40))
                runs, prev = 0, False
                for x in range(w):
                    on = px[x, y] > 40
                    runs += on and not prev
                    prev = on
                res[m] = (st, runs)
            check("U-X10 Chrome: #6b6b6b + dotted underline on screen and in print, the dots show in greyscale",
                  all(v[0] == ["rgb(107, 107, 107)", "underline", "dotted"] and v[1] >= 3 for v in res.values()), res)
        finally:
            drv.quit()
    a = X.produce(X.get("png"), cf, opts_for("png", cf, scale=1))
    b = X.produce(X.get("png"), cf, opts_for("png", cf, scale=1, mark_unsure=False))
    from PIL import Image, ImageChops
    ia, ib = Image.open(a.path if getattr(a, "path", None) else __import__("io").BytesIO(a.data)), None
    ib = Image.open(b.path if getattr(b, "path", None) else __import__("io").BytesIO(b.data))
    same_size = ia.size == ib.size
    bbox = ImageChops.difference(ia.convert("L"), ib.convert("L")).getbbox() if same_size else "size"
    check("U-X11 PNG: the marks change the image (in greyscale), nothing else moves (same size)", same_size and bbox is not None, (ia.size, ib.size, bbox))


def main():
    dirs = [a for a in ARGS if not a.startswith("-")]
    if not dirs:
        dirs = [*sorted(ROOT.glob("tests/out*")), ROOT / "library"]
    tmp = Path(tempfile.mkdtemp(prefix="autostrum_sheet_test_"))
    lib, slugs = make_lib(tmp, found_timelines(dirs))
    print(f"  songs: {', '.join(slugs)}")
    ctx = {"lib": lib, "slugs": slugs, "tmp": tmp}
    try:
        for name, fn in SECTIONS:
            n = len(fails)
            t0 = time.time()
            try:
                fn(ctx)
            except Exception:  # noqa: BLE001
                import traceback

                traceback.print_exc()
                check(f"{name}: no exception", False)
            print(f"{'ok  ' if len(fails) == n else 'FAIL'} {name} ({time.time() - t0:.1f}s)", flush=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{'ALL PASS' if not fails else str(len(fails)) + ' FAIL: ' + ', '.join(fails)}")
    return 1 if fails else 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
