"""Tests of the lyrics export formats: OpenLyrics XML, PowerPoint PPTX, SRT (+ the TXT checks of the plan).

    python tests/export_lyrics_test.py [DIR ...] [--openlyrics-schema DIR] [-v]

No server, no browser, a few seconds. Songs used:
  - the Chinese and English synthetic songs, rebuilt from tests/data/test_song*.truth.json (beats,
    chords, words), a copy with repeated / changed sections, tests/data/strum_fixture.timeline.json
  - every <stem>.timeline.json found in DIR (default: tests/out*, library/*) - e.g. the analysed
    synthetic songs and the real songs of the library
  - an unanalysed song (lyrics.txt only) and one with characters that need escaping
Checks:
  OpenLyrics  parses; namespace, version 0.9 (0.8 for the OpenLP chord spelling), xml:lang; verse
              names valid; verseOrder = sung order; repeated sections defined once; text without tags
              = lyrics; chords before the same syllable as place_chords (both spellings, transposed,
              capo shapes); 0.9 chord attributes valid; no text inside <chord> (OpenLP drops it);
              structure rules of openlyrics-0.9.rng / -0.8.rng re-checked here; with
              --openlyrics-schema DIR (folder with openlyrics-0.9.rng and openlyrics-0.8.rng from
              github.com/openlyrics/openlyrics, not shipped: no licence) a full RelaxNG validation (lxml)
  PPTX        python-pptx reopens it; 16:9; slides = title + ceil(lines / per page) per section (+ blank /
              section slides); every slide's lines = the expected lines, never across sections; one size;
              bold; Microsoft JhengHei latin + ea with Big5 charset; master colours black/white
              (theme); longest line fits the box at the default size; footer only when set, last slide;
              section name in the notes; no transitions / animations / media; preview = file
  SRT         numbering, time format, increasing and not overlapping, start = first word (< 10 ms),
              text = lyrics (per line; per phrase joined = line), hold options, BOM + CRLF
  TXT         per page (blank-line pages), labels on/off, text = lyrics
  registry    formats registered and ordered (TXT stays the first lyrics format), options, availability
              (unanalysed, component missing), describe() JSON, "交給放映同工" preset + ZIP
"""
from __future__ import annotations

import io
import json
import math
import re
import shutil
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from karastrum import exporters as X  # noqa: E402
from karastrum import sheet  # noqa: E402

VERBOSE = "-v" in sys.argv
fails: list[str] = []
NS = "http://openlyrics.info/namespace/2009/song"
Q = "{%s}" % NS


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


# ------------------------------------------------------------------ test songs
def timeline_from_truth(path: Path, title: str, language: str) -> dict:
    """An AutoStrum timeline built from a synthetic song's ground truth (beats, chords, words)."""
    t = json.loads(path.read_text(encoding="utf-8"))
    beats, downs, dur = t["beats"], t["downbeats"], t["duration"]
    bars = []
    for i, d0 in enumerate(downs):
        d1 = downs[i + 1] if i + 1 < len(downs) else dur
        bb = [round(b, 3) for b in beats if d0 - 1e-6 <= b < d1 - 1e-6] or [round(d0, 3)]
        bars.append({"index": i, "start": round(d0, 3), "end": round(d1, 3), "beats": bb, "chord_changes": []})
    for c in t["chords"]:
        bars[c["bar"]]["chord_changes"].append({"at_beat": c["at_beat"], "chord": c["chord"]})
    last = "N"
    for b in bars:
        if not b["chord_changes"] or b["chord_changes"][0]["at_beat"] != 0:
            b["chord_changes"].insert(0, {"at_beat": 0, "chord": last})
        last = b["chord_changes"][-1]["chord"]
        b["chord"] = b["chord_changes"][0]["chord"]
    lyrics = []
    for ln in t["lyrics"]:
        ws = ln["words"]
        words = []
        for j, w in enumerate(ws):
            end = ws[j + 1]["start"] - 0.02 if j + 1 < len(ws) else w["start"] + 0.45
            text = w["text"] + (" " if language == "en" and j + 1 < len(ws) else "")
            words.append({"text": text, "start": round(w["start"], 3), "end": round(end, 3)})
        lyrics.append({"line": ln["line"], "section": ln["section"], "words": words})
    gaps = [b - a for a, b in zip(beats, beats[1:])]
    tempo = 60.0 / sorted(gaps)[len(gaps) // 2]
    return {"version": 1, "title": title, "duration": round(dur, 3), "time_signature": t["time_signature"],
            "tempo": round(tempo, 1), "key": t["key"], "capo": 0, "strum": "D-DU-UDU", "language": language,
            "bars": bars, "lyrics": lyrics}


def repeat_timeline(zh: dict, en: dict) -> dict:
    """Verse, Chorus, Verse 2 (other words), Chorus again, Bridge (English), Chorus again: repeated and
    numbered sections; the second half is past the last bar (lines without chords)."""
    def shifted(lines, dt, section=None, rev=False):
        out = []
        for ln in (list(reversed(lines)) if rev else lines):
            out.append(dict(ln, section=section or ln["section"],
                            words=[dict(w, start=round(w["start"] + dt, 3), end=round(w["end"] + dt, 3)) for w in ln["words"]]))
        return out
    v, c = zh["lyrics"][:4], zh["lyrics"][4:8]
    lyrics = v + c + shifted(v, 60, rev=True) + shifted(c, 60) + shifted(en["lyrics"][:2], 120, "Bridge") + shifted(c, 120)
    # keep the timeline in time order (reversed verse lines get increasing times)
    t = 60.0
    for ln in lyrics[8:12]:
        d = ln["words"][0]["start"]
        ln["words"] = [dict(w, start=round(w["start"] - d + t, 3), end=round(w["end"] - d + t, 3)) for w in ln["words"]]
        t = ln["words"][-1]["end"] + 1.0
    return dict(zh, title="重複段落", lyrics=lyrics, duration=200.0)


def make_lib(tmp: Path, timelines: dict) -> Path:
    lib = tmp / "library"
    lib.mkdir()

    def song(slug, timeline=None, lyrics=None, title=None):
        d = lib / slug
        d.mkdir()
        (d / f"{slug}.mp3").write_bytes(b"ID3" + bytes(2000))
        if timeline is not None:
            (d / f"{slug}.timeline.json").write_text(json.dumps(timeline, ensure_ascii=False), encoding="utf-8")
        if lyrics is not None:
            (d / f"{slug}.lyrics.txt").write_text(lyrics, encoding="utf-8")
        (d / "meta.json").write_text(json.dumps({"slug": slug, "title": title or f"歌 {slug}", "duration": 60},
                                                ensure_ascii=False), encoding="utf-8")

    for slug, (tl, title) in timelines.items():
        song(slug, tl, None, title)
    song("un", None, "[Verse]\n第一句\n第二句\n[Chorus]\n副歌一\n副歌二\n[Verse]\n第三句\n[Chorus]\n副歌一\n副歌二\n", "未分析")
    song("esc", None, "[Verse]\nTom & Jerry <3 \"quoted\"\n第二行 ]]> &amp;\n", 'A & B <C> "D"')
    song("bare")
    return lib


def found_timelines(dirs) -> list[Path]:
    out = []
    for d in dirs:
        d = Path(d)
        if d.is_dir():
            out += sorted(d.glob("*.timeline.json")) + sorted(d.glob("*/*.timeline.json"))
    return [p for p in out if not p.name.endswith(".orig.json")]


def P(fid, song, **o):
    e = X.get(fid)
    return X.produce(e, song, X.parse_options(e, song, {k: str(v) if isinstance(v, (int, float)) and not isinstance(v, bool)
                                                        else v for k, v in o.items()}))


# ------------------------------------------------------------------ OpenLyrics
NOTES = {"C", "C#", "Db", "D", "D#", "Eb", "E", "F", "F#", "Gb", "G", "G#", "Ab", "A", "A#", "Bb", "B",
         "E#", "B#", "Fx", "Cx", "Gx", "Cb", "Fb"}
NAMED = {"5", "power", "min", "aug", "dim", "dom7", "maj7", "min7", "dim7", "halfdim7", "minmaj7", "augmaj7", "aug7",
         "maj6", "maj6b", "min6", "min6b", "dom9", "dom9b", "maj9", "min9", "minmaj9", "aug9", "halfdim9", "sus4", "sus2",
         "add9"}
INTERVALS = re.compile(r"(([2-9]|1[0-5]|m([23679]|10|13|14)|(d|a)(1[0-5]|[1-9]))-){0,11}"
                       r"([2-9]|1[0-5]|m([23679]|10|13|14)|(d|a)(1[0-5]|[1-9]))")
KEYS = set("A# Fxm D# B#m G# E#m C# A#m F# D#m B G#m E C#m A F#m D Bm G Em C Am F Dm Bb Gm Eb Cm Ab Fm Db Bbm Gb Ebm "
           "Cb Abm".split())
V09 = re.compile(r"(v[1-9]\d*[a-z]?)|([cpboie][1-9]\d?[a-z]?)|([cpboie][a-z]?)")
PROPS_09 = {"titles", "authors", "copyright", "ccliNo", "released", "transposition", "tempo", "key", "timeSignature",
            "variant", "publisher", "version", "keywords", "verseOrder", "songbooks", "themes", "comments"}


def structure_problems(root, version: str) -> list[str]:
    """The rules of openlyrics-<version>.rng that matter for what we write (no lxml needed)."""
    p = []
    if root.tag != Q + "song":
        return ["root is not {ns}song"]
    allowed = {"version", "createdIn", "modifiedIn", "modifiedDate"} | ({"{http://www.w3.org/XML/1998/namespace}lang",
                                                                         "chordNotation"} if version == "0.9" else set())
    p += [f"song attribute {a}" for a in root.attrib if a not in allowed]
    if version == "0.8":
        p += [f"0.8 needs {a}" for a in ("createdIn", "modifiedIn", "modifiedDate") if not root.get(a)]
    if root.get("modifiedDate") and not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d([+-]\d\d:\d\d|Z)?", root.get("modifiedDate")):
        p.append("modifiedDate not xsd:dateTime")
    kids = [c.tag for c in root]
    if kids[:1] != [Q + "properties"] or kids[-1:] != [Q + "lyrics"] or len(kids) != 2:
        p.append(f"song children {kids}")
        return p
    props, lyr = root[0], root[1]
    tags = [c.tag[len(Q):] for c in props]
    p += [f"property {t}" for t in tags if t not in PROPS_09 or (version == "0.8" and t == "timeSignature")]
    p += [f"property {t} twice" for t in set(tags) if tags.count(t) > 1]
    if "titles" not in tags or not [t for t in props.find(Q + "titles") if (t.text or "").strip()]:
        p.append("no title")
    k = props.find(Q + "key")
    if k is not None and (k.text not in KEYS if version == "0.9" else not (k.text or "").strip()):
        p.append(f"key {k.text}")
    tp = props.find(Q + "tempo")
    if tp is not None and not (tp.get("type") == "bpm" and (tp.text or "").isdigit() and 30 <= int(tp.text) <= 250):
        p.append("tempo")
    ts = props.find(Q + "timeSignature")
    if ts is not None and not re.fullmatch(r"(6[0-3]|[1-5][0-9]|[1-9])/(64|32|16|8|4|2|1)", ts.text or ""):
        p.append("timeSignature")
    names = [v.get("name") for v in lyr]
    if not names or any(v.tag != Q + "verse" for v in lyr):
        p.append("lyrics must hold verses only")
    if version == "0.9":
        p += [f"verse name {n}" for n in names if not V09.fullmatch(n or "")]
    vo = props.find(Q + "verseOrder")
    if vo is not None:
        p += [f"verseOrder name {n} undefined" for n in (vo.text or "").split() if n not in names]
        if vo.text != " ".join((vo.text or "").split()):
            p.append("verseOrder spacing")
    for v in lyr:
        p += [f"verse attribute {a}" for a in v.attrib if a not in ("name", "lang", "translit")]
        lines = list(v)
        if not lines or any(x.tag != Q + "lines" for x in lines):
            p.append("verse needs <lines>")
        for x in lines:
            for el in x.iter():
                if el is x:
                    continue
                if el.tag == Q + "br":
                    if len(el) or (el.text or "") or el.attrib:
                        p.append("br not empty")
                elif el.tag == Q + "chord":
                    if len(el) or (el.text or ""):
                        p.append("text inside <chord> (OpenLP drops it)")
                    if version == "0.8":
                        if set(el.attrib) != {"name"} or not el.get("name"):
                            p.append(f"0.8 chord attributes {el.attrib}")
                    else:
                        if el.get("root") not in NOTES or (el.get("bass") is not None and el.get("bass") not in NOTES):
                            p.append(f"chord note {el.attrib}")
                        st = el.get("structure")
                        if st is not None and st not in NAMED and not INTERVALS.fullmatch(st):
                            p.append(f"chord structure {st}")
                        if set(el.attrib) - {"root", "structure", "bass", "upbeat"}:
                            p.append(f"chord attributes {el.attrib}")
                else:
                    p.append(f"element {el.tag} inside <lines>")
    return p


def verse_lines(v) -> list[list[tuple[str, str]]]:
    """[[("t", text) | ("c", chord marker), ...] per line] of a <verse>'s <lines>."""
    out, cur = [], []

    def text(s):
        if s:
            cur.append(("t", s))

    for x in v.findall(Q + "lines"):
        text(x.text)
        for el in x:
            if el.tag == Q + "br":
                out.append(cur)
                cur = []
            elif el.tag == Q + "chord":
                cur.append(("c", el.get("name") or "|".join(el.get(a) or "" for a in ("root", "structure", "bass"))))
            text(el.tail)
        out.append(cur)
        cur = []
    return out


def plain(line) -> str:
    return "".join(s for k, s in line if k == "t")


def marked(line) -> str:
    return "".join(f"[{s}]" if k == "c" else s for k, s in line)


def marker(c: str, style: str) -> str:
    if style == "openlp":
        return c
    from karastrum.exporters.lyrics import chord_attrs
    a = chord_attrs(c)
    return "|".join(a.get(k, "") for k in ("root", "structure", "bass"))


def expected_rows(tl: dict, style: str) -> list[str]:
    """Each sung line with [chord] markers where place_chords puts the chords (first/last word trimmed)."""
    out = []
    for g in sheet.place_chords(tl)["groups"]:
        if g["kind"] != "lyr":
            continue
        for r in g["rows"]:
            toks = [t["text"] for t in r["tokens"]]
            toks[0] = toks[0].lstrip()
            toks[-1] = toks[-1].rstrip()
            s = ""
            for tk, txt in zip(r["tokens"], toks):
                s += "".join(f"[{marker(c, style)}]" for c, _ in tk["chords"] if sheet.is_chord(c)) + txt
            s += "".join(f"[{marker(c, style)}]" for c, _ in r["tail"] if sheet.is_chord(c))
            out.append(s)
    return out


def ol_parse(out) -> ET.Element:
    return ET.fromstring(out.data)


def sec_openlyrics(lib: Path, slugs: list[str], schema_dir: Path | None):
    rng = {}
    if schema_dir:
        from lxml import etree
        for v in ("0.9", "0.8"):
            f = schema_dir / f"openlyrics-{v}.rng"
            if f.is_file():
                rng[v] = etree.RelaxNG(etree.parse(str(f)))
        check("OpenLyrics schemas loaded (--openlyrics-schema)", set(rng) == {"0.9", "0.8"}, sorted(rng))

    def validate(name, out, version):
        root = ol_parse(out)
        probs = structure_problems(root, version)
        check(f"{name}: structure of openlyrics-{version}.rng", not probs, probs[:5])
        if version in rng:
            from lxml import etree
            ok = rng[version].validate(etree.fromstring(out.data))
            check(f"{name}: RelaxNG openlyrics-{version}.rng", ok, rng[version].error_log.last_error)
        return root

    for slug in slugs:
        song = X.load_song(lib, slug)
        lines = [ln["text"] for ln in song.lyric_lines()]
        blocks = sheet.lyric_blocks(song.lyric_lines())
        out = P("openlyrics", song)
        check(f"{slug}: openlyrics file name / mime", out.filename == X.safe_filename(f"{song.title[:90]} - OpenLyrics.xml")
              and out.mime.startswith("application/xml"), out.filename)
        check(f"{slug}: UTF-8 declaration, no BOM", out.data.startswith(b'<?xml version="1.0" encoding="UTF-8"?>'))
        root = validate(f"{slug} (no chords)", out, "0.9")
        check(f"{slug}: namespace, version 0.9, xml:lang", root.tag == Q + "song" and root.get("version") == "0.9"
              and root.get("{http://www.w3.org/XML/1998/namespace}lang") == (song.timeline() or {}).get("language", "zh"))
        props, lyr = root.find(Q + "properties"), root.find(Q + "lyrics")
        check(f"{slug}: title", props.find(Q + "titles/" + Q + "title").text == song.title)
        order = props.find(Q + "verseOrder").text.split()
        check(f"{slug}: verseOrder = sung sections", order == [b["id"] for b in blocks], (order, [b["id"] for b in blocks]))
        verses = {v.get("name"): v for v in lyr}
        check(f"{slug}: each section defined once", len(verses) == len(lyr) == len(set(order)), [v.get("name") for v in lyr])
        sung = [plain(x) for name in order for x in verse_lines(verses[name])]
        check(f"{slug}: text without tags (in verseOrder) = lyrics", sung == lines, (sung[:3], lines[:3]))
        check(f"{slug}: no chords by default", not list(root.iter(Q + "chord")))
        if any(b["repeat"] for b in blocks):
            check(f"{slug}: repeated section only in verseOrder", len(order) > len(verses))
        if not song.has_timeline:
            continue
        tl = song.timeline()
        rows = sheet.place_chords(tl)["groups"]
        n_rows = sum(len(g["rows"]) for g in rows if g["kind"] == "lyr")
        if n_rows != len(lines):
            continue  # lines without words: chord check needs a 1:1 line mapping
        for style, version in (("openlp", "0.8"), ("standard", "0.9")):
            for o in ({}, {"transpose": 2}, {"transpose": -3, "capo": 2}, {"capo": 3, "chords": "actual"}):
                out = P("openlyrics", song, with_chords=style, **o)
                tag = f"{slug} chords={style} {o}"
                root = validate(tag, out, version)
                check(f"{tag}: version {version}", root.get("version") == version)
                ctl = X.chord_timeline(song, X.parse_options(X.get("openlyrics"), song, dict(o, with_chords=style)))
                want = expected_rows(ctl, style)
                order = root.find(Q + "properties/" + Q + "verseOrder").text.split()
                verses = {v.get("name"): v for v in root.find(Q + "lyrics")}
                got, k, seen, bad = [], 0, set(), []
                for name in order:
                    vl = verse_lines(verses[name])
                    if name not in seen:  # first occurrence: chords of these sung lines
                        for j, x in enumerate(vl):
                            if marked(x) != want[k + j]:
                                bad.append((marked(x), want[k + j]))
                    seen.add(name)
                    got += [plain(x) for x in vl]
                    k += len(vl)
                check(f"{tag}: chords before the same syllable as place_chords", not bad, bad[:2])
                check(f"{tag}: text without chords = lyrics", got == lines)
                if style == "openlp":
                    check(f"{tag}: every chord has a name (OpenLP reads @name)",
                          all(el.get("name") and el.get("name") != "None" for el in root.iter(Q + "chord")))
                v = X.voicing_for(song, X.parse_options(X.get("openlyrics"), song, dict(o, with_chords=style)))
                if o:
                    cm = root.find(Q + "properties/" + Q + "comments/" + Q + "comment")
                    check(f"{tag}: comment names key / capo", cm is not None and cm.text == v.describe(), cm.text if cm is not None else None)
                    key = root.find(Q + "properties/" + Q + "key")
                    check(f"{tag}: key = written key", key is not None and key.text == sheet.transpose_key(ctl["key"], 0))
        o = X.parse_options(X.get("openlyrics"), song, {"with_chords": "openlp", "transpose": "2", "capo": "1"})
        v = X.voicing_for(song, o)
        check(f"{slug}: file name with key + capo when chords", P("openlyrics", song, with_chords="openlp", transpose=2, capo=1).filename
              == X.safe_filename(f"{song.title[:90]} - OpenLyrics ({v.actual_key}, Capo 1).xml"))
        check(f"{slug}: info", "段" in X.make_preview(X.get("openlyrics"), song, o)["info"])

    # chord spelling (0.9)
    from karastrum.exporters.lyrics import chord_attrs, chord_tag
    for name, want in (("C", {"root": "C"}), ("Am", {"root": "A", "structure": "min"}), ("D/F#", {"root": "D", "bass": "F#"}),
                       ("Bm7", {"root": "B", "structure": "min7"}), ("Csus4", {"root": "C", "structure": "sus4"}),
                       ("G7", {"root": "G", "structure": "dom7"}), ("Fmaj7", {"root": "F", "structure": "maj7"}),
                       ("Ebm7b5", {"root": "Eb", "structure": "halfdim7"}), ("F#m/C#", {"root": "F#", "structure": "min", "bass": "C#"}),
                       ("Bb", {"root": "Bb"}), ("Cadd9", {"root": "C", "structure": "add9"}), ("Dsus2", {"root": "D", "structure": "sus2"}),
                       ("E7sus4", {"root": "E", "structure": "4-5-m7"}), ("Gdim7", {"root": "G", "structure": "dim7"}),
                       ("C/C", {"root": "C"}), ("Ab13", {"root": "Ab", "structure": "3-5-m7-9-11-13"}), ("Bbm9", {"root": "Bb", "structure": "min9"}),
                       ("Gweird", {"root": "G"}), ("C6/9", {"root": "C", "structure": "3-5-6-9"}),
                       ("A♭m/E♭", {"root": "Ab", "structure": "min", "bass": "Eb"}), ("N", None), ("N.C.", None), ("X", None)):
        check(f"chord_attrs({name})", chord_attrs(name) == want, chord_attrs(name))
    check("chord_tag: N / X -> nothing", chord_tag("N", "openlp") == "" and chord_tag("X", "standard") == "")
    check("chord_tag: name escaped", chord_tag('A"<&', "openlp") == '<chord name="A&quot;&lt;&amp;"/>', chord_tag('A"<&', "openlp"))

    # unanalysed: lyrics.txt, chords disabled
    un = X.load_song(lib, "un")
    oe = X.get("openlyrics")
    opts = {o["id"]: o for o in X.format_json(oe, un)["options"]}
    check("unanalysed: openlyrics available, chord choices disabled with a reason", X.format_json(oe, un)["available"]
          and all(c["disabled"] for c in opts["with_chords"]["choices"][1:]) and not opts["with_chords"]["choices"][0]["disabled"])
    check("unanalysed: with_chords=openlp refused", raises(lambda: X.parse_options(oe, un, {"with_chords": "openlp"}), ValueError, "分析"))
    check("transpose / capo hidden unless chords", opts["transpose"]["when"] == {"id": "with_chords", "ne": "none"}
          and opts["capo"]["when"] == {"id": "with_chords", "ne": "none"} and opts["chords"]["when"] == {"id": "capo", "ne": 0})
    root = validate("unanalysed", P("openlyrics", un), "0.9")
    check("unanalysed: verseOrder v1 c1 v2 c1, lang zh", root.find(Q + "properties/" + Q + "verseOrder").text == "v1 c1 v2 c1"
          and root.get("{http://www.w3.org/XML/1998/namespace}lang") == "zh" and root.find(Q + "properties/" + Q + "key") is None)
    esc = X.load_song(lib, "esc")
    out = P("openlyrics", esc, copyright="© 2026 A & B <x>")
    root = validate("escaping", out, "0.9")
    check("escaping: title, copyright and lyrics round-trip", root.find(Q + "properties/" + Q + "titles/" + Q + "title").text == 'A & B <C> "D"'
          and root.find(Q + "properties/" + Q + "copyright").text == "© 2026 A & B <x>"
          and [plain(x) for x in verse_lines(root.find(Q + "lyrics")[0])] == ['Tom & Jerry <3 "quoted"', "第二行 ]]> &amp;"]
          and root.get("{http://www.w3.org/XML/1998/namespace}lang") == "zh")


# ------------------------------------------------------------------ PPTX
def _real_font():
    """Microsoft JhengHei Bold read with Pillow (a python-pptx dependency) when installed, for exact
    glyph advances; otherwise a rough per-class estimate (CJK 1, space 0.25, other 0.7 em)."""
    try:
        from PIL import ImageFont
        for p in (Path("C:/Windows/Fonts/msjhbd.ttc"), Path("/Library/Fonts/Microsoft/Microsoft JhengHei Bold.ttf")):
            if p.is_file():
                return ImageFont.truetype(str(p), 1000)
    except Exception:  # noqa: BLE001
        pass
    return None


_FONT = _real_font()
METRICS = "msjhbd.ttc metrics" if _FONT else "rough estimate"


def real_em(s: str) -> float:
    if _FONT is not None:
        return _FONT.getlength(s) / 1000
    return sum(1.0 if re.match(r"[\u2e80-\uffef]", ch) else 0.25 if ch == " " else 0.7 for ch in s)


def theme_colors(prs):
    """Effective background / text colour of the master: clrMap + theme colour scheme."""
    from lxml import etree
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    from pptx.oxml.ns import qn

    m = prs.slide_master
    theme = etree.fromstring(m.part.part_related_by(RT.THEME).blob)
    scheme = {}
    for el in theme.find(".//" + qn("a:clrScheme")):
        c = el[0]
        scheme[etree.QName(el).localname] = (c.get("lastClr") or c.get("val")).upper()
    cmap = dict(m._element.find(qn("p:clrMap")).attrib)
    bg = m._element.find(qn("p:cSld") + "/" + qn("p:bg") + "/" + qn("p:bgRef") + "/" + qn("a:schemeClr")).get("val")
    tx = m._element.find(".//" + qn("p:bodyStyle") + "/" + qn("a:lvl1pPr") + "/" + qn("a:defRPr") + "/" + qn("a:solidFill")
                         + "/" + qn("a:schemeClr")).get("val")
    fonts = {f"{s}/{t}": theme.find(f".//{qn('a:' + s)}/{qn('a:' + t)}").get("typeface")
             for s in ("majorFont", "minorFont") for t in ("latin", "ea")}
    return scheme[cmap[bg]], scheme[cmap[tx]], fonts


def expected_slides(song, per_page=2, title_slide=True, labels="none", blank=False):
    blocks = sheet.lyric_blocks(song.lyric_lines())
    exp = [("歌名", [song.title])] if title_slide else []
    for i, b in enumerate(blocks):
        if i and blank:
            exp.append(("空白", []))
        if labels == "slide" and b["label"]:
            exp.append(("段落標題", [b["label"]]))
        for k in range(0, len(b["lines"]), per_page):
            exp.append(("歌詞", b["lines"][k:k + per_page]))
    return exp


def slide_text(slide) -> tuple[str, list[str], dict]:
    """(layout name, lines of the main text, {"label", "notes", "footer", "runs"})"""
    lay = slide.slide_layout.name
    info = {"label": None, "footer": None, "runs": [], "notes": None}
    lines = []
    for sh in slide.shapes:
        if sh.name == "Footer":
            info["footer"] = sh.text_frame.text
            continue
        if not sh.is_placeholder:
            continue
        idx = sh.placeholder_format.idx
        paras = [p for p in sh.text_frame.paragraphs]
        if lay == "歌詞" and idx == 0:
            info["label"] = sh.text_frame.text
            continue
        lines += ["".join(r.text for r in p.runs) for p in paras]
        info["runs"] += [r for p in paras for r in p.runs]
    if slide.has_notes_slide:
        info["notes"] = slide.notes_slide.notes_text_frame.text
    return lay, lines, info


def sec_pptx(lib: Path, slugs: list[str]):
    from lxml import etree
    from pptx import Presentation
    from pptx.oxml.ns import qn

    from karastrum.exporters import pptx as PX

    w_pt, _ = PX.box_pt()
    for slug in slugs:
        song = X.load_song(lib, slug)
        for o in ({}, {"per_page": 1}, {"per_page": 4, "theme": "white", "labels": "corner", "footer": "CCLI 授權號 1234567"},
                  {"per_page": 3, "title_slide": False, "labels": "slide", "blank": True}, {"font_size": 40}):
            tag = f"{slug} pptx {o}"
            out = P("pptx", song, **o)
            opts = X.parse_options(X.get("pptx"), song, {k: str(v) if not isinstance(v, bool) else v for k, v in o.items()})
            prs = Presentation(io.BytesIO(out.data))
            check(f"{tag}: 16:9 (13.333 x 7.5 in)", (prs.slide_width, prs.slide_height) == (12192000, 6858000))
            exp = expected_slides(song, opts["per_page"], opts["title_slide"], opts["labels"], opts["blank"])
            got = [slide_text(s) for s in prs.slides]
            check(f"{tag}: slide count", len(got) == len(exp), (len(got), len(exp)))
            check(f"{tag}: every slide's layout + lines as expected (never across sections)",
                  [(g[0], g[1]) for g in got] == exp, next(((g[0], g[1], e) for g, e in zip(got, exp) if (g[0], g[1]) != e), None))
            lyr = [g for g in got if g[0] == "歌詞"]
            check(f"{tag}: at most {opts['per_page']} lines per lyrics slide", all(1 <= len(g[1]) <= opts["per_page"] for g in lyr))
            runs = [r for g in lyr for r in g[2]["runs"]]
            sizes = {r.font.size.pt for r in runs}
            check(f"{tag}: one font size, bold", len(sizes) == 1 and all(r.font.bold for r in runs), sizes)
            bad_font = []
            for r in runs:
                rpr = r._r.find(qn("a:rPr"))
                la, ea = rpr.find(qn("a:latin")), rpr.find(qn("a:ea"))
                if not (la is not None and ea is not None and la.get("typeface") == ea.get("typeface") == "Microsoft JhengHei"
                        and ea.get("charset") == "-120" and rpr.get("cap") == "none" and rpr.find(qn("a:solidFill")) is None):
                    bad_font.append(etree.tostring(rpr)[:200])
            check(f"{tag}: Microsoft JhengHei latin + East Asian (Big5 charset), colour from the theme", not bad_font, bad_font[:1])
            size = sizes.pop() if len(sizes) == 1 else 0
            if not opts["font_size"]:
                widths = [(real_em(ln), ln) for g in lyr for ln in g[1]]
                em, longest = max(widths)
                check(f"{tag}: default size: longest line fits the box on one line ({METRICS})",
                      size * em * 1.03 <= w_pt and PX.MIN_PT <= size <= PX.MAX_PT[opts["per_page"]],
                      (size, longest, round(size * em * 1.03), round(w_pt)))
            else:
                check(f"{tag}: chosen size", size == opts["font_size"])
            body = next(sh for s in prs.slides if s.slide_layout.name == "歌詞" for sh in s.placeholders if sh.placeholder_format.idx == 1)
            check(f"{tag}: lyrics in the body placeholder, centred box", body.left == PX.MARGIN_X and body.width == 12192000 - 2 * PX.MARGIN_X
                  and body.text_frame._txBody.find(qn("a:bodyPr")).get("anchor") == "ctr")
            bg, fg, fonts = theme_colors(prs)
            want = ("000000", "FFFFFF") if opts["theme"] == "black" else ("FFFFFF", "000000")
            check(f"{tag}: master colours {opts['theme']} (background, text)", (bg, fg) == want, (bg, fg))
            check(f"{tag}: theme fonts Microsoft JhengHei", set(fonts.values()) == {"Microsoft JhengHei"}, fonts)
            check(f"{tag}: slides follow the master background", all(s.follow_master_background for s in prs.slides))
            labels = [g[2]["label"] for g in lyr]
            if opts["labels"] == "corner":
                blk = [b["label"] for b in sheet.lyric_blocks(song.lyric_lines()) for _ in range(0, len(b["lines"]), opts["per_page"])]
                check(f"{tag}: corner section names", labels == [x or None for x in blk], labels[:4])
            else:
                check(f"{tag}: no corner names", all(x is None for x in labels))
            notes = [g[2]["notes"] for g in lyr]
            blk = [b["label"] for b in sheet.lyric_blocks(song.lyric_lines()) for _ in range(0, len(b["lines"]), opts["per_page"])]
            check(f"{tag}: section name in the speaker notes", [n or "" for n in notes] == blk, notes[:3])
            footers = [(i, g[2]["footer"]) for i, g in enumerate(got) if g[2]["footer"]]
            if opts["footer"]:
                check(f"{tag}: footer on the last slide only", footers == [(len(got) - 1, opts["footer"])], footers)
            else:
                check(f"{tag}: no footer by default", not footers)
            names = {p.partname for p in prs.part.package.iter_parts()}
            xml = b"".join(s.part.blob for s in prs.slides)
            check(f"{tag}: static (no transitions, animations, media)", b"<p:transition" not in xml and b"<p:timing" not in xml
                  and not any("/media/" in str(n) for n in names))
            check(f"{tag}: four layouts named for the job", [lt.name for lt in prs.slide_layouts] == ["歌名", "歌詞", "段落標題", "空白"])
            pv = X.make_preview(X.get("pptx"), song, opts)
            check(f"{tag}: preview slides = file", pv["type"] == "slides" and pv["total"] == len(got)
                  and [s["lines"] for s in pv["slides"]] == [g[1] if g[0] != "空白" else [] for g in got][:60]
                  and pv["theme"] == opts["theme"] and f"共 {len(got)} 頁" in pv["info"], pv["info"])
        check(f"{slug} pptx: file name, mime", out.filename == X.safe_filename(f"{song.title[:90]} - 歌詞.pptx")
              and out.mime.endswith("presentationml.presentation"))
    check("pptx: core properties", Presentation(io.BytesIO(P("pptx", X.load_song(lib, slugs[0])).data)).core_properties.title
          == X.load_song(lib, slugs[0]).title)
    un = X.load_song(lib, "un")
    prs = Presentation(io.BytesIO(P("pptx", un).data))
    check("pptx from lyrics.txt (unanalysed)", [slide_text(s)[1] for s in prs.slides] == [e[1] for e in expected_slides(un)])
    esc = X.load_song(lib, "esc")
    prs = Presentation(io.BytesIO(P("pptx", esc).data))
    check("pptx: special characters kept", slide_text(prs.slides[0])[1] == ['A & B <C> "D"']
          and slide_text(prs.slides[1])[1] == ['Tom & Jerry <3 "quoted"', "第二行 ]]> &amp;"])
    check("auto_size: long lines get smaller, never below the minimum", PX.auto_size(["長" * 30], 2) < PX.auto_size(["長" * 10], 2)
          and PX.auto_size(["長" * 200], 2) == PX.MIN_PT and PX.auto_size(["短"], 4) == PX.MAX_PT[4])
    check("text_em: CJK 1 em, Latin narrower", PX.text_em("主我") == 2.0 and PX.text_em("ab") < 2)


# ------------------------------------------------------------------ SRT
SRT_TIME = re.compile(r"(\d\d):(\d\d):(\d\d),(\d\d\d) --> (\d\d):(\d\d):(\d\d),(\d\d\d)")


def parse_srt(data: bytes):
    text = data.decode("utf-8-sig")
    cues = []
    for blk in text.split("\r\n\r\n"):
        if not blk.strip():
            continue
        ls = blk.strip("\r\n").split("\r\n")
        m = SRT_TIME.fullmatch(ls[1])
        t = [int(x) for x in m.groups()] if m else [0] * 8
        cues.append((int(ls[0]), t[0] * 3600 + t[1] * 60 + t[2] + t[3] / 1000, t[4] * 3600 + t[5] * 60 + t[6] + t[7] / 1000,
                     "\n".join(ls[2:]), bool(m)))
    return text, cues


def sec_srt(lib: Path, slugs: list[str]):
    from karastrum.exporters.lyrics import GAP, MIN_SHOW, phrases
    for slug in slugs:
        song = X.load_song(lib, slug)
        tl = song.timeline()
        worded = [ln for ln in tl["lyrics"] if ln.get("words")]
        lines = [X.clean_text(ln.get("line") if isinstance(ln.get("line"), str) else "".join(w["text"] for w in ln["words"]), 500)
                 for ln in worded]
        for o in ({}, {"hold": "0.5"}, {"hold": "2"}, {"hold": "next"}, {"split": "phrase"}, {"split": "phrase", "hold": "next"}):
            tag = f"{slug} srt {o}"
            out = P("srt", song, **o)
            check(f"{tag}: UTF-8 BOM + CRLF, every cue ends with a blank line", out.data.startswith(b"\xef\xbb\xbf")
                  and b"\n" not in out.data.replace(b"\r\n", b"") and out.data.endswith(b"\r\n\r\n")
                  and b"\r\n\r\n\r\n" not in out.data)
            _, cues = parse_srt(out.data)
            check(f"{tag}: numbered 1..n, time format", [c[0] for c in cues] == list(range(1, len(cues) + 1)) and all(c[4] for c in cues))
            check(f"{tag}: start < end, increasing, not overlapping", all(c[1] < c[2] for c in cues)
                  and all(a[2] <= b[1] + 1e-9 and a[1] <= b[1] for a, b in zip(cues, cues[1:])),
                  next(((a, b) for a, b in zip(cues, cues[1:]) if a[2] > b[1]), None))
            if o.get("split") == "phrase":
                ph = [p for ln in worded for p in phrases(ln["words"])]
                check(f"{tag}: one cue per phrase, start = its first word (< 10 ms)", len(cues) == len(ph)
                      and all(abs(c[1] - p[0]["start"]) < 0.010 for c, p in zip(cues, ph)))
                k, joined = 0, []
                for ln in worded:
                    n = len(phrases(ln["words"]))
                    joined.append(" ".join(c[3] for c in cues[k:k + n]))
                    k += n
                check(f"{tag}: phrases of a line joined = the line", [re.sub(r"\s+", "", j) for j in joined]
                      == [re.sub(r"\s+", "", x) for x in lines], (joined[:2], lines[:2]))
            else:
                check(f"{tag}: one cue per sung line, text = lyrics", [c[3] for c in cues] == lines, ([c[3] for c in cues][:2], lines[:2]))
                check(f"{tag}: start = first word (< 10 ms)", all(abs(c[1] - ln["words"][0]["start"]) < 0.010 for c, ln in zip(cues, worded)))
                hold = o.get("hold", "1")
                bad = []
                for i, (c, ln) in enumerate(zip(cues, worded)):
                    last, nxt = ln["words"][-1]["end"], (cues[i + 1][1] if i + 1 < len(cues) else None)
                    want = (nxt if hold == "next" and nxt is not None else last + (2.0 if hold == "next" else float(hold)))
                    want = max(want, last, c[1] + MIN_SHOW)
                    if nxt is not None and want > nxt - GAP:
                        want = nxt - GAP if nxt - GAP > c[1] else nxt
                    if abs(c[2] - want) > 0.0015:
                        bad.append((i, c[2], want))
                check(f"{tag}: end = last word + hold (min {MIN_SHOW} s, gap {GAP} s before the next)", not bad, bad[:3])
        check(f"{slug} srt: file name", P("srt", song).filename == X.safe_filename(f"{song.title[:90]} - 字幕.srt"))
        pv = X.make_preview(X.get("srt"), song, X.parse_options(X.get("srt"), song, {}))
        check(f"{slug} srt: text preview = file, info", pv["type"] == "text" and pv["text"] == P("srt", song).data.decode("utf-8-sig")
              and "則字幕" in pv["info"])
    words = [{"text": t, "start": i, "end": i + 0.5} for i, t in enumerate(["在", "我", "眼", "中 ", "祢", "是", "Hi, ", "you ", "too"])]
    check("phrases: split at CJK spaces and punctuation, not between Latin words",
          ["".join(w["text"] for w in p) for p in phrases(words)] == ["在我眼中 ", "祢是Hi, ", "you too"])
    un = X.load_song(lib, "un")
    check("srt needs the analysis", raises(lambda: P("srt", un), X.ExportUnavailable, "分析"))


# ------------------------------------------------------------------ TXT (core format, plan 4.3)
def sec_txt(lib: Path, slugs: list[str]):
    for slug in slugs + ["un"]:
        song = X.load_song(lib, slug)
        lines = [ln["text"] for ln in song.lyric_lines()]
        blocks = sheet.lyric_blocks(song.lyric_lines())
        plain_ = P("txt", song, labels=False, per_page=0).data.decode()
        check(f"{slug} txt: no labels -> text = lyrics, one page per section",
              [x for x in plain_.splitlines() if x] == lines and len(plain_.strip().split("\n\n")) == len(blocks))
        lab = P("txt", song, labels=True, per_page=0).data.decode()
        check(f"{slug} txt: labels before each named section", [x for x in lab.splitlines() if x.startswith("[")]
              == [f"[{b['label']}]" for b in blocks if b["label"]])
        for n in (2, 4):
            t = P("txt", song, labels=True, per_page=n).data.decode()
            pages = [[x for x in pg.splitlines() if not x.startswith("[")] for pg in t.strip().split("\n\n")]
            check(f"{slug} txt per_page {n}: pages of at most {n} lines, text = lyrics",
                  all(1 <= len(p) <= n for p in pages) and [x for p in pages for x in p] == lines
                  and len(pages) == sum(math.ceil(len(b["lines"]) / n) for b in blocks))


# ------------------------------------------------------------------ registry, presets, ZIP
def sec_registry(lib: Path, slug: str):
    ids = [e.id for e in X.all_exporters()]
    check("lyrics formats registered", {"openlyrics", "pptx", "srt"} <= set(ids), ids)
    check("no exporter module failed to load", not X.broken_modules(), list(X.broken_modules()))
    lyr = [e for e in X.all_exporters() if e.group == "lyrics"]
    check("lyrics tab order: TXT, OpenLyrics, PPTX, SRT, LRC, ASS (timeline.json advanced)",
          [e.id for e in lyr if not e.advanced][:6] == ["txt", "openlyrics", "pptx", "srt", "lrc", "ass"], [e.id for e in lyr])
    song = X.load_song(lib, slug)
    d = X.describe(song)
    json.dumps(d)
    f = {x["id"]: x for x in d["formats"]}
    check("describe: the three formats available for an analysed song", all(f[i]["available"] for i in ("openlyrics", "pptx", "srt")))
    po = {o["id"]: o for o in f["pptx"]["options"]}
    check("pptx options: 2 lines, auto size, black, title slide, no labels, no blank, empty footer",
          [po[k]["default"] for k in ("per_page", "font_size", "theme", "title_slide", "labels", "blank", "footer")]
          == [2, 0, "black", True, "none", False, ""], {k: o["default"] for k, o in po.items()})
    check("pptx: direct format with a slides preview", f["pptx"]["mode"] == "direct" and f["pptx"]["preview"] == "slides")
    so = {o["id"]: o for o in f["srt"]["options"]}
    check("srt options", so["split"]["default"] == "line" and so["hold"]["default"] == "1")
    check("parse: bad values refused", raises(lambda: X.parse_options(X.get("pptx"), song, {"per_page": "5"}), ValueError)
          and raises(lambda: X.parse_options(X.get("srt"), song, {"hold": "3"}), ValueError)
          and raises(lambda: X.parse_options(X.get("openlyrics"), song, {"with_chords": "yes"}), ValueError))
    un = {x["id"]: x for x in X.describe(X.load_song(lib, "un"))["formats"]}
    check("unanalysed: OpenLyrics + PPTX from lyrics.txt, SRT needs the analysis",
          un["openlyrics"]["available"] and un["pptx"]["available"] and un["srt"]["reason_kind"] == "analysis")
    bare = {x["id"]: x for x in X.describe(X.load_song(lib, "bare"))["formats"]}
    check("no lyrics: OpenLyrics / PPTX unavailable (lyrics)", bare["openlyrics"]["reason_kind"] == "lyrics"
          and bare["pptx"]["reason_kind"] == "lyrics")
    import karastrum.exporters._service as svc
    orig = svc.missing_modules
    svc.missing_modules = lambda e: ["pptx"] if e.id == "pptx" else orig(e)
    try:
        a = X.availability(X.get("pptx"), song)
        check("python-pptx missing -> 需要安裝元件 + pip hint", a and a["kind"] == "component" and "python-pptx" in a["reason"]
              and "python-pptx" in (a["install"] or ""), a)
    finally:
        svc.missing_modules = orig
    pr = next((p for p in d["presets"] if p["id"] == "projection"), None)
    check("preset 交給放映同工 shown and available", pr is not None and pr["available"]
          and [i["format"] for i in pr["items"]] == ["openlyrics", "txt", "pptx"], pr)
    items = X.parse_zip_items(song, [{"format": i["format"], "options": i["options"]} for i in pr["items"]])
    ctx = X.ExportContext()
    out = X.export_zip(song, items, ctx)
    with zipfile.ZipFile(out.path) as z:
        names = z.namelist()
        xml_ok = ET.fromstring(z.read(next(n for n in names if n.endswith(".xml")))).get("version") == "0.9"
        from pptx import Presentation
        pp = Presentation(io.BytesIO(z.read(next(n for n in names if n.endswith(".pptx")))))
    t = song.title[:90]
    check("ZIP of the preset: OpenLyrics + TXT + PPTX", sorted(names) == sorted(X.safe_filename(n) for n in
          (f"{t} - OpenLyrics.xml", f"{t} - 歌詞.txt", f"{t} - 歌詞.pptx")) and xml_ok and len(pp.slides) > 1, names)


# ------------------------------------------------------------------ main
def main():
    argv = sys.argv[1:]
    schema = None
    if "--openlyrics-schema" in argv:
        i = argv.index("--openlyrics-schema")
        schema = Path(argv[i + 1])
        del argv[i:i + 2]
    dirs = [a for a in argv if not a.startswith("-")]
    if not dirs:
        dirs = [*sorted(ROOT.glob("tests/out*")), ROOT / "library"]
    zh = timeline_from_truth(ROOT / "tests/data/test_song.truth.json", "test_song", "zh")
    en = timeline_from_truth(ROOT / "tests/data/test_song_en.truth.json", "test_song_en", "en")
    timelines = {"zh": (zh, "清晨的歌"), "en": (en, "Morning Song"), "rep": (repeat_timeline(zh, en), "重複段落"),
                 "strum": (json.loads((ROOT / "tests/data/strum_fixture.timeline.json").read_text(encoding="utf-8")), "刷法測試")}
    for i, p in enumerate(found_timelines(dirs)):
        try:
            tl = X.validate_timeline(json.loads(p.read_text(encoding="utf-8")))
        except ValueError:
            continue
        timelines[f"f{i}"] = (tl, f"{p.parent.name}/{p.name[:-len('.timeline.json')]}")
    print(f"  songs: {', '.join(t for _, t in timelines.values())}")
    tmp = Path(tempfile.mkdtemp(prefix="karastrum_lyrics_test_"))
    lib = make_lib(tmp, timelines)
    slugs = list(timelines)
    core = ["zh", "en", "rep", "strum"]
    sections = [
        ("registry + preset", lambda: sec_registry(lib, "zh")),
        ("openlyrics", lambda: sec_openlyrics(lib, slugs, schema)),
        ("pptx", lambda: sec_pptx(lib, core + [s for s in slugs if s not in core][:3])),
        ("srt", lambda: sec_srt(lib, slugs)),
        ("txt", lambda: sec_txt(lib, slugs)),
    ]
    try:
        for name, fn in sections:
            n = len(fails)
            t0 = time.time()
            try:
                fn()
            except Exception:  # noqa: BLE001
                import traceback

                traceback.print_exc()
                check(f"{name}: no exception", False)
            print(f"{'ok  ' if len(fails) == n else 'FAIL'} {name} ({time.time() - t0:.1f}s)", flush=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if not schema:
        print("  (OpenLyrics RelaxNG validation skipped: pass --openlyrics-schema DIR with openlyrics-0.9.rng / -0.8.rng)")
    print(f"\n{'ALL PASS' if not fails else str(len(fails)) + ' FAIL: ' + ', '.join(fails[:20])}")
    return 1 if fails else 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
