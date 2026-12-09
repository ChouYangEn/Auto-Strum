"""Lyrics for projection and video software: OpenLyrics XML (OpenLP, FreeShow) and SRT subtitles.

TXT / LRC / ASS are core formats (basic.py); PowerPoint is pptx.py. Standard library only.

OpenLyrics (https://docs.openlyrics.org, schema openlyrics-0.9.rng):
  - one <verse name="v1|c1|p1|b1|i1|e1|o1"> per distinct section content (lyric_blocks ids), lines
    separated by <br/>; <verseOrder> lists the sung order, so a repeated chorus is defined once
  - chords are optional and need the analysis. Two spellings, because the reference importer
    (OpenLP, openlp/plugins/songs/lib/openlyricsxml.py) still reads the 0.8 form only:
      "openlp"   <chord name="G"/>                        file marked version="0.8" (valid 0.8)
      "standard" <chord root="G" structure="min" .../>    version="0.9" (valid 0.9; OpenLP shows [None])
    Chords are always empty elements placed before the syllable (OpenLP drops text inside <chord>).
    Chords of intro / interlude / outro (no lyrics) are not written.
  - without chords the file is version="0.9" with xml:lang on <song>.
SRT: one subtitle per sung line (or per phrase: split at punctuation and at spaces between CJK
characters); start = first word, end = last word + hold, never overlapping the next subtitle.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime

from .. import __version__
from ..sheet import is_chord, lyric_blocks, parse_chord, place_chords, transpose_key
from . import Exporter, Option, chord_timeline, clean_text, key_options, voicing_for

NS = "http://openlyrics.info/namespace/2009/song"
APP = f"KaraStrum {__version__}"

# ------------------------------------------------------------------ helpers
_BAD_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff￾￿]")


def _x(s) -> str:
    """Text for XML element content / attribute values (one line; characters XML 1.0 forbids removed)."""
    s = _BAD_XML.sub("", re.sub(r"[\r\n\t]+", " ", str(s)))
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def is_cjk(ch: str) -> bool:
    return bool(ch) and unicodedata.east_asian_width(ch[0]) in ("W", "F")


def guess_lang(song, lines) -> str:
    """BCP 47 language of the lyrics: the analysis language when valid, else from the characters."""
    tl = song.timeline()
    lang = (tl or {}).get("language")
    if isinstance(lang, str) and re.fullmatch(r"[A-Za-z]{2,8}(-[A-Za-z0-9]{1,8})*", lang):
        return lang
    text = "".join(lines)
    if re.search(r"[぀-ヿ]", text):
        return "ja"
    if re.search(r"[가-힯]", text):
        return "ko"
    if any(is_cjk(c) for c in text):
        return "zh"
    return "en"


def lyric_entries(song, tl: dict | None = None) -> list[dict]:
    """The sung lines like ``song.lyric_lines()`` ({"text", "section", "start", "end"}) plus "row":
    the place_chords row of the line (tokens + chords) when ``tl`` (a chord timeline) is given."""
    if tl is None:
        return [dict(ln, row=None) for ln in song.lyric_lines()]
    rows: dict[int, dict] = {}
    try:
        sheet = place_chords(tl)
    except (KeyError, TypeError, ValueError, IndexError):
        sheet = {"groups": []}
    worded = [i for i, ln in enumerate(tl.get("lyrics") or []) if ln.get("words")]
    for g in sheet["groups"]:
        if g["kind"] == "lyr":
            for r in g["rows"]:
                rows[worded[r["li"]]] = r
    out = []
    for i, ln in enumerate(tl.get("lyrics") or []):  # same filter as sheet.lyric_lines_from_timeline
        w = ln.get("words") or []
        text = ln.get("line") if isinstance(ln.get("line"), str) else "".join(str(x.get("text", "")) for x in w)
        if not text.strip():
            continue
        out.append({"text": text.strip(), "section": ln.get("section") or None,
                    "start": w[0]["start"] if w else None, "end": w[-1]["end"] if w else None, "row": rows.get(i)})
    return out


def blocks_with_rows(entries: list[dict]) -> list[dict]:
    """lyric_blocks of the entries, each block also carrying "rows" (the entries' place_chords rows)."""
    blocks = lyric_blocks(entries)
    k = 0
    for b in blocks:
        n = len(b["lines"])
        b["rows"] = [e.get("row") for e in entries[k:k + n]]
        k += n
    return blocks


# ------------------------------------------------------------------ OpenLyrics chords
# OpenLyrics 0.9 chord structures (openlyrics-0.9.rng "chords"); "" = major (no attribute)
_STRUCT = {
    "": "", "maj": "", "major": "", "M": "",
    "m": "min", "min": "min", "-": "min", "mi": "min",
    "5": "power", "aug": "aug", "+": "aug", "dim": "dim", "°": "dim", "o": "dim",
    "7": "dom7", "dom7": "dom7", "maj7": "maj7", "M7": "maj7", "Δ": "maj7", "Δ7": "maj7", "ma7": "maj7",
    "m7": "min7", "min7": "min7", "-7": "min7", "dim7": "dim7", "°7": "dim7", "o7": "dim7",
    "m7b5": "halfdim7", "m7-5": "halfdim7", "ø": "halfdim7", "ø7": "halfdim7", "hdim7": "halfdim7",
    "mmaj7": "minmaj7", "mM7": "minmaj7", "m(maj7)": "minmaj7", "minmaj7": "minmaj7",
    "aug7": "aug7", "+7": "aug7", "7#5": "aug7", "7+5": "aug7", "maj7#5": "augmaj7",
    "6": "maj6", "m6": "min6", "9": "dom9", "7b9": "dom9b", "maj9": "maj9", "M9": "maj9", "m9": "min9",
    "add9": "add9", "add2": "add9", "sus4": "sus4", "sus": "sus4", "sus2": "sus2", "2": "sus2",
    "7sus4": "4-5-m7", "7sus": "4-5-m7", "7sus2": "2-5-m7", "6/9": "3-5-6-9", "69": "3-5-6-9",
    "11": "3-5-m7-9-11", "m11": "m3-5-m7-9-11", "13": "3-5-m7-9-11-13",
}
_SIMPLE = {"": "", "m": "min", "7": "dom7", "maj7": "maj7", "m7": "min7", "sus4": "sus4", "sus2": "sus2"}
_ROOT_RE = re.compile(r"([A-Ga-g])([#b♯♭]?)(.*)")
_BASS_RE = re.compile(r"(.*)/([A-Ga-g])([#b♯♭]?)")   # "D/F#"; "C6/9" has no bass note


def _note(letter: str, acc: str) -> str:
    return letter.upper() + {"♯": "#", "♭": "b"}.get(acc, acc)


def chord_attrs(name: str) -> dict | None:
    """{"root", "structure"?, "bass"?} of a chord name for OpenLyrics 0.9; None if it is no chord."""
    if not is_chord(name):
        return None
    m = _ROOT_RE.fullmatch(str(name).strip())
    if not m:
        return None
    b = _BASS_RE.fullmatch(m.group(3))
    q = (b.group(1) if b else m.group(3)).strip()
    st = _STRUCT.get(q)
    if st is None:
        st = _STRUCT.get(q.lower())
    if st is None:
        c = parse_chord(name)
        st = _SIMPLE.get(c[1], "") if c else ""
    out = {"root": _note(m.group(1), m.group(2))}
    if st:
        out["structure"] = st
    if b:
        bass = _note(b.group(2), b.group(3))
        if bass != out["root"]:
            out["bass"] = bass
    return out


def chord_tag(name: str, style: str) -> str:
    """One empty <chord/> element, or "" for names that are not chords (N, N.C., X ...)."""
    if style == "openlp":
        n = clean_text(name, 24)
        return f'<chord name="{_x(n)}"/>' if n and is_chord(n) else ""
    a = chord_attrs(name)
    if not a:
        return ""
    return "<chord " + " ".join(f'{k}="{_x(a[k])}"' for k in ("root", "structure", "bass") if k in a) + "/>"


def line_markup(text: str, row: dict | None, style: str | None) -> str:
    """One lyric line as OpenLyrics mixed content (chords before the syllable they are played on)."""
    if not style or not row:
        return _x(text)
    toks = [t["text"] for t in row["tokens"]]
    if "".join(toks).strip() != text:  # timeline line text edited apart from its words: chords up front
        chords = [c for t in row["tokens"] for c, _ in t["chords"]] + [c for c, _ in row["tail"]]
        return "".join(chord_tag(c, style) for c in chords) + _x(text)
    if toks:
        toks[0] = toks[0].lstrip()
        toks[-1] = toks[-1].rstrip()
    out = []
    for tk, s in zip(row["tokens"], toks):
        out += [chord_tag(c, style) for c, _ in tk["chords"]]
        out.append(_x(s))
    out += [chord_tag(c, style) for c, _ in row["tail"]]
    return "".join(out)


# ------------------------------------------------------------------ OpenLyrics document
KEYS_09 = frozenset("A# Fxm D# B#m G# E#m C# A#m F# D#m B G#m E C#m A F#m D Bm G Em C Am F Dm Bb Gm Eb Cm Ab Fm "
                    "Db Bbm Gb Ebm Cb Abm".split())
VERSE_09 = re.compile(r"(v[1-9]\d*[a-z]?)|([cpboie][1-9]\d?[a-z]?)|([cpboie][a-z]?)")


def _key(k) -> str:
    if not isinstance(k, str) or not k.strip():
        return ""
    k = k.strip()
    if k in KEYS_09:
        return k
    n = transpose_key(k, 0) if parse_chord(k) else ""
    return n if n in KEYS_09 else ""


def verse_names(blocks) -> dict:
    """Block id -> verse name valid in OpenLyrics 0.9 (the id itself; v<n> in the absurd case of more
    than 99 different choruses / bridges ...)."""
    names, used = {}, set()
    for b in blocks:
        i = b["id"]
        if i not in names and VERSE_09.fullmatch(i):
            names[i] = i
            used.add(i)
    n = 0
    for b in blocks:
        if b["id"] not in names:
            n += 1
            while f"v{n}" in used:
                n += 1
            names[b["id"]] = f"v{n}"
            used.add(f"v{n}")
    return names


def _modified(song) -> str:
    """ISO 8601 time the lyrics last changed (timeline / lyrics file), so the same input gives the same file."""
    for p in (song.timeline_path, song.lyrics_path, song.audio_path):
        try:
            return datetime.fromtimestamp(p.stat().st_mtime).astimezone().replace(microsecond=0).isoformat()
        except (OSError, ValueError, OverflowError):
            continue
    return datetime.now().astimezone().replace(microsecond=0).isoformat()


def build_openlyrics(song, opts) -> str:
    style = opts.get("with_chords", "none")
    style = style if style in ("openlp", "standard") and song.has_timeline else None
    tl = chord_timeline(song, opts) if style else song.timeline()
    entries = lyric_entries(song, tl if style else None)
    blocks = blocks_with_rows(entries)
    lang = guess_lang(song, [e["text"] for e in entries])
    version = "0.8" if style == "openlp" else "0.9"

    attrs = [f'xmlns="{NS}"', f'version="{version}"']
    if version == "0.9":
        attrs.append(f'xml:lang="{_x(lang)}"')
    attrs += [f'createdIn="{_x(APP)}"', f'modifiedIn="{_x(APP)}"', f'modifiedDate="{_modified(song)}"']
    out = ['<?xml version="1.0" encoding="UTF-8"?>', f"<song {' '.join(attrs)}>", "  <properties>",
           "    <titles>", f"      <title>{_x(clean_text(song.title, 200) or song.slug)}</title>", "    </titles>"]
    copyright_ = clean_text(opts.get("copyright", ""), 200)
    if copyright_:
        out.append(f"    <copyright>{_x(copyright_)}</copyright>")
    if tl is not None:
        tempo = tl.get("tempo")
        if isinstance(tempo, (int, float)) and not isinstance(tempo, bool) and 30 <= round(tempo) <= 250:
            out.append(f'    <tempo type="bpm">{int(round(tempo))}</tempo>')
        key = _key(tl.get("key"))
        if key:
            out.append(f"    <key>{key}</key>")
        ts = tl.get("time_signature", 4)
        if version == "0.9" and isinstance(ts, (int, float)) and not isinstance(ts, bool) and ts == int(ts) and 1 <= ts <= 63:
            out.append(f"    <timeSignature>{int(ts)}/4</timeSignature>")
    names = verse_names(blocks)
    if blocks:
        out.append(f"    <verseOrder>{' '.join(names[b['id']] for b in blocks)}</verseOrder>")
    v = voicing_for(song, opts) if style else None
    if v is not None and not v.unchanged:
        out += ["    <comments>", f"      <comment>{_x(v.describe())}</comment>", "    </comments>"]
    out += ["  </properties>", "  <lyrics>"]
    done = set()
    for b in blocks:
        if b["id"] in done:
            continue
        done.add(b["id"])
        name = names[b["id"]]
        la = f' lang="{_x(lang)}"' if version == "0.8" else ""
        body = "<br/>".join(line_markup(t, r, style) for t, r in zip(b["lines"], b["rows"]))
        out += [f'    <verse name="{name}"{la}>', f"      <lines>{body}</lines>", "    </verse>"]
    out += ["  </lyrics>", "</song>"]
    return "\n".join(out) + "\n"


def _ol_options(song):
    no = None if song.has_timeline else "分析完成後才有和弦"
    opts = [Option("with_chords", "和弦", "choice", "none", section="內容",
                   choices=[("none", "不含"), {"value": "openlp", "label": "OpenLP 用", "disabled": no},
                            {"value": "standard", "label": "0.9 標準", "disabled": no}],
                   help="放映用選「不含」。OpenLP 用＝OpenLP 讀得懂的和弦（檔案標為 OpenLyrics 0.8）；"
                        "0.9 標準＝OpenLyrics 0.9 寫法，OpenLP 目前讀不到。FreeShow 不讀和弦"),
            Option("copyright", "版權資訊", "text", "", maxlen=120, section="內容",
                   help="寫進 OpenLyrics 的 copyright 欄位（例如作者、出版社、CCLI 授權號）；預設空白")]
    ko = key_options()
    for o in ko[:2]:
        o.when = {"id": "with_chords", "ne": "none"}
    return opts + ko


def _ol_build(song, opts, ctx):
    return build_openlyrics(song, opts)


def _ol_info(song, opts):
    blocks = lyric_blocks(song.lyric_lines())
    n = len({b["id"] for b in blocks})
    style = opts.get("with_chords", "none")
    s = f"{n} 段・演唱順序 {len(blocks)} 段"
    if style != "none" and song.has_timeline:
        v = voicing_for(song, opts)
        s += "・和弦 " + ("OpenLP 相容（0.8）" if style == "openlp" else "0.9 標準")
        if v is not None and v.describe():
            s += "・" + v.describe()
    else:
        s += "・OpenLyrics 0.9"
    return s


def _ol_filename(song, opts):
    base = f"{song.title[:90]} - OpenLyrics"
    if opts.get("with_chords", "none") != "none" and song.key:
        v = voicing_for(song, opts)
        if v is not None:
            base += f" ({v.actual_key}" + (f", Capo {v.capo}" if v.capo else "") + ")"
    return base


# ------------------------------------------------------------------ SRT
PUNCT = "，。！？；：、,.!?;:…"
MIN_SHOW = 1.0    # shortest time a subtitle stays on screen (s), unless the next one starts earlier
GAP = 0.04        # gap kept before the next subtitle when the hold would reach it (s)
LAST_HOLD = 2.0   # "until the next line" for the last line


def phrases(words: list[dict]) -> list[list[dict]]:
    """Split a line's words at punctuation, and at spaces between CJK characters (not between Latin words)."""
    out, cur = [], []
    for j, w in enumerate(words):
        cur.append(w)
        if j + 1 >= len(words):
            break
        t = str(w.get("text", ""))
        core = t.rstrip()
        nxt = str(words[j + 1].get("text", "")).lstrip()
        if (core and core[-1] in PUNCT) or (t != core and core and is_cjk(core[-1]) and is_cjk(nxt[:1])):
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


def srt_items(tl: dict, split: str = "line") -> list[tuple[float, float, str]]:
    """(first word start, last word end, text) of every subtitle, in order."""
    items = []
    for ln in tl.get("lyrics") or []:
        w = [x for x in (ln.get("words") or []) if isinstance(x, dict)]
        if not w:
            continue
        if split == "phrase":
            for ph in phrases(w):
                text = clean_text("".join(str(x.get("text", "")) for x in ph), 500)
                if text:
                    items.append((float(ph[0]["start"]), float(ph[-1]["end"]), text))
            continue
        text = ln.get("line") if isinstance(ln.get("line"), str) else "".join(str(x.get("text", "")) for x in w)
        text = clean_text(text, 500)
        if text:
            items.append((float(w[0]["start"]), float(w[-1]["end"]), text))
    return items


def srt_time(t: float) -> str:
    ms = max(0, int(round(t * 1000)))
    h, ms = divmod(ms, 3600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def srt_cues(tl: dict, hold: str = "1", split: str = "line") -> list[tuple[float, float, str]]:
    """Timed subtitles: end = last word + hold ("next" = until the next subtitle), at least MIN_SHOW,
    never past the start of the next one (minus GAP when there is room)."""
    items = srt_items(tl, split)
    cues = []
    for i, (s, e, text) in enumerate(items):
        nxt = items[i + 1][0] if i + 1 < len(items) else None
        if hold == "next":
            end = nxt if nxt is not None else e + LAST_HOLD
        else:
            end = e + float(hold)
        end = max(end, e, s + MIN_SHOW)
        if nxt is not None and end > nxt - GAP:
            end = nxt - GAP if nxt - GAP > s else nxt
        cues.append((s, max(end, s + 0.001), text))
    return cues


def build_srt(tl: dict, hold: str = "1", split: str = "line") -> str:
    """SubRip text with CRLF line ends; every cue (the last one too) ends with a blank line."""
    return "".join(f"{n}\r\n{srt_time(s)} --> {srt_time(e)}\r\n{text}\r\n\r\n"
                   for n, (s, e, text) in enumerate(srt_cues(tl, hold, split), 1))


def _srt(song, opts, ctx):
    # UTF-8 with BOM and CRLF: what older Windows players and video editors read without asking
    return build_srt(song.export_timeline(), opts["hold"], opts["split"]).encode("utf-8-sig")


def _srt_info(song, opts):
    n = len(srt_items(song.timeline(), opts["split"]))
    hold = "到下一句" if opts["hold"] == "next" else f"延長 {opts['hold']} 秒"
    return f"{n} 則字幕・{'每行一則' if opts['split'] == 'line' else '依標點與空格斷句'}・{hold}"


EXPORTERS = [
    Exporter(id="openlyrics", group="lyrics", label="OpenLyrics XML", kind="OpenLyrics", ext="xml", order=25,
             desc="給 OpenLP（FreeShow 也能匯入），保留段落與演唱順序", needs=("lyrics",),
             options=_ol_options, build=_ol_build, info=_ol_info, filename=_ol_filename),
    Exporter(id="srt", group="lyrics", label="SRT", kind="字幕", ext="srt", order=45,
             desc="影片字幕（每句一個時間），給剪輯軟體、VLC、YouTube", needs=("timeline",),
             build=_srt, info=_srt_info,
             options=[Option("split", "分段", "choice", "line", section="內容",
                             choices=[("line", "每行一則"), ("phrase", "依標點與空格斷句")],
                             help="斷句＝在標點、以及中文詞組之間的空格處切開，每則字幕較短"),
                      Option("hold", "每句延長", "choice", "1", section="內容",
                             choices=[("0.5", "0.5 秒"), ("1", "1 秒"), ("2", "2 秒"), ("next", "到下一句")],
                             help="唱完最後一個字後字幕再留多久；不會蓋到下一句")]),
]
