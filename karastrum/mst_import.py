"""Read a .mst file (MuSheefect v1 / v2, or what ``build_mst`` writes) as a reference chord answer.

``parse_mst(text)`` returns the same dict as ``reference.clean_reference`` (so /api/reference and
``compare.compare_timeline`` take it unchanged) plus what a chord sheet knows besides the chords:

  {"source": "mst", "beats_per_bar", "key", "beats": [chord per beat], "bars": [[chord per beat], ...],
   "changes": [{"beat", "chord"}],
   "lyrics": [{"section", "text", "chords": [(char_index, chord), ...]}],   sung order, repeats expanded
   "section_order": [name, ...], "title", "tempo", "capo", "time": "N/D", "meta": {header key: value}}

Timing (a chord sheet has no timestamps; see docs/export.md ".mst 匯入"):
  * a chord-lyric line ``[G]字`` gives every chord one bar, unless the line marks bars with ``|``
    (``[D]在乾旱 | [A/C#]無水之地``: one bar per cell, several chords in a cell split it evenly);
  * a bar line ``| [Bm7] | [G] [D] |`` gives every bar ``beats_per_bar`` beats, its chords split the bar evenly;
  * a melody line (``| [G] 5_ 3_ 2__ ... |``) puts each chord on the beat of the note it stands before.
Repeats are expanded like MuSheefect's player (mst/timeline.py): ``|: :|`` within a section, also across
lines (``<1.>`` / ``<2.>`` endings), section ``xN`` only when the section has no repeat bar lines of its own,
``>> Name xN`` references to an earlier section (D.C. / D.S. jumps are not followed). ``capo-mode: raise`` (chords written as capo shapes) adds the capo to every chord and to the key,
so the result is always the sounding pitch, like an KaraStrum timeline. ``[(G)]`` optional chords are played.
Chords are normalised to KaraStrum's vocabulary and spelled for the key (header ``key:`` or estimated).
"""
from __future__ import annotations

import re

from .chordutil import estimate_key, normalize_label, respell
from .sheet import transpose_chord, transpose_key

Q = 48  # ticks per quarter note (MuSheefect's unit)

_COMMENT_RE = re.compile(r"(^|\s)#(?=\s|\?|$)")
_HEADER_RE = re.compile(r"^([A-Za-z_][\w-]*)\s*:\s*(.*)$")
_SECTION_RE = re.compile(r"^\[([^\[\]]+)\]$")
_ATTR_RE = re.compile(r"(?:^|\s)@([A-Za-z][\w-]*)=(\S+)")
_REPEAT_RE = re.compile(r"^(.*?)\s+[xX×]\s*(\d+)$")
_REF_RE = re.compile(r"^>>\s*(.+?)(?:\s+[xX×]\s*(\d+))?$")
_LYRIC_RE = re.compile(r"^(w\d*)\s*:\s?(.*)$")
# other named lines inside a section: translation, voices, piano / bass parts, tab, drum, per-line strum
_OTHER_RE = re.compile(r"^(wt|v[2-9]w?|rh|lh|bass|tab|drum|uke|strum|arp)\s*:")
_CHORD_RE = re.compile(r"\[([^\]]*)\]")
_TIME_RE = re.compile(r"^(\d+)\s*/\s*(\d+)$")
_BAR_RE = re.compile(r"^(:\|:|:\||\|:|\|\||\|\]|\|)")
_TUPLET_RE = re.compile(r"^\{\s*(\d+)(?::(\d+))?")
_GRACE_RE = re.compile(r"^\{\s*g(?=[\s}]|$)")
_RAW_BREAK = re.compile(r"[\s\[\]<>(){}|]")
_PITCH = r"[#b]?[0-7](?:'+|,+)?"
_NOTE_RE = re.compile(r"^([#b]?)([0-7])('+|,+)?(_*)(\.*)([!*^]*)(~?)$")
_STACK_RE = re.compile(r"^(" + _PITCH + r"(?:\+" + _PITCH + r")+)(_*)(\.*)([!*^]*)(~?)$")
_EXT_RE = re.compile(r"^-(~?)$")
_SLASH_RE = re.compile(r"^/(_*)(\.*)(~?)$")
_X_RE = re.compile(r"^[xX](_*)(\.*)$")
_VOLTA_RE = re.compile(r"^(?:\d\.)+$")
_CJK_RE = re.compile("[⺀-⿟　-〿㐀-䶿一-鿿豈-﫿＀-￯]")
_PUNCT_RE = re.compile(r"^[，。、！？；：,.!?;:…「」『』()（）～~\-—–\"'’”]+$")
_OPEN_RE = re.compile(r"[(（「『“‘]")

_MST_START_RE = re.compile(r"^\s*(title|key|mst)\s*:", re.I | re.M)
_CHORD_LYRIC_RE = re.compile(r"^[^|\n]*\[[^\[\]\n|]+\][^\s\[\]|]", re.M)
_BAR_CHORD_RE = re.compile(r"^\s*\|[^\n]*\[[^\[\]\n|]+\]", re.M)  # | [Bm7] | [G] [D] |  (plain bar text has no [ ])


def looks_like_mst(raw: str) -> bool:
    """A .mst file: a ``title:`` / ``key:`` / ``mst:`` header line, ChordPro-style ``[G]字`` lines or bar lines
    with bracketed chords (Chordify HTML is recognised before this, plain ``| C | G |`` text has no brackets)."""
    raw = raw or ""
    return bool(_MST_START_RE.search(raw) or _CHORD_LYRIC_RE.search(raw) or _BAR_CHORD_RE.search(raw))


def _strip_comment(raw: str) -> str:
    m = _COMMENT_RE.search(raw)
    return raw if not m else raw[:m.start() + len(m.group(1))]


def _chord_ref(inner: str) -> str:
    """``(G)`` (optional chord) -> G; ``Em7(C)`` (alternative written in brackets) -> Em7."""
    s = inner.strip()
    m = re.fullmatch(r"\((.+)\)", s)
    if m:
        return m.group(1).strip()
    return re.sub(r"\(.*\)$", "", s).strip() or s


# ------------------------------------------------------------------ melody lines
def _head_ticks(underscores: str, dots: str) -> float:
    t = Q / (2 ** len(underscores))
    return t * (1.5 if len(dots) == 1 else 1.75 if len(dots) >= 2 else 1.0)


def _tokens(s: str) -> list[tuple[str, str]]:
    """Melody-line tokens (kind, value): chord, dir, bar, ( ) { {g }, raw."""
    out, i, n = [], 0, len(s)
    while i < n:
        ch = s[i]
        if ch.isspace():
            i += 1
        elif ch in "[<":
            j = s.find("]" if ch == "[" else ">", i)
            if j < 0:
                break
            out.append(("chord" if ch == "[" else "dir", s[i + 1:j].strip()))
            i = j + 1
        elif ch in "()}":
            out.append((ch, ch))
            i += 1
        elif ch == "{":
            m, g = _TUPLET_RE.match(s[i:]), _GRACE_RE.match(s[i:])
            if m:
                num = int(m.group(1))
                den = int(m.group(2)) if m.group(2) else (2 if num == 3 else 4 if num in (5, 6, 7) else 2)
                out.append(("{", (num, den)))
                i += len(m.group(0))
            elif g:
                out.append(("{g", ""))
                i += len(g.group(0))
            else:
                i += 1
        else:
            m = _BAR_RE.match(s[i:]) if ch in "|:" else None
            if m:
                out.append(("bar", m.group(1)))
                i += len(m.group(1))
                continue
            j = i
            while j < n and not _RAW_BREAK.match(s[j]):
                j += 1
            j = max(j, i + 1)
            out.append(("raw", s[i:j]))
            i = j
    return out


def _is_chordlyric_with_bars(line: str) -> bool:
    """MuSheefect's rule: ``|`` and [chords] but no note token -> a chord-lyric line with bar marks."""
    if not _CHORD_RE.search(line):
        return False
    raws = [v for k, v in _tokens(line) if k == "raw"]
    return bool(raws) and not any(_NOTE_RE.match(v) or _STACK_RE.match(v) or _EXT_RE.match(v)
                                  or _SLASH_RE.match(v) or _X_RE.match(v) for v in raws)


def _parse_melody(line: str) -> tuple[list[dict], list[list[str]]]:
    """Measures [{"ticks", "chords": [(tick, name)], "start", "end", "volta"}] and, per chord in order,
    the index of the lyric-bearing note it stands before (for the w: syllables)."""
    measures, cur = [], {"ticks": 0.0, "chords": [], "start": None, "end": None, "volta": None, "notes": 0}
    pending, chord_slots = [], []
    tick, slot = 0.0, 0
    tuplet, grace, in_slur, slur_first, tie_pending, has_note = None, False, False, False, False, False

    def close(bar):
        nonlocal cur, tick, has_note
        for c in pending:
            cur["chords"].append((tick, c))
        pending.clear()
        cur["ticks"], cur["end"] = tick, bar
        measures.append(cur)
        cur = {"ticks": 0.0, "chords": [], "start": None, "end": None, "volta": None, "notes": 0}
        tick, has_note = 0.0, False

    def note(dur, lyric):
        nonlocal tick, slot
        n = len(pending)
        for i, c in enumerate(pending):
            cur["chords"].append((tick + (i * dur / n if n > 1 else 0), c))
        pending.clear()
        cur["notes"] += 1
        tick += dur
        if lyric:
            slot += 1

    for kind, v in _tokens(line):
        if kind == "bar":
            if not cur["notes"] and not cur["chords"] and not pending and tick == 0 and cur["start"] is None:
                cur["start"] = v
                continue
            close(v)
            if v in ("|:", ":|:"):
                cur["start"] = "|:"
        elif kind == "chord":
            pending.append(v)
            chord_slots.append(slot)
        elif kind == "dir":
            if _VOLTA_RE.match(v):
                cur["volta"] = v
        elif kind == "(":
            in_slur, slur_first = True, True
        elif kind == ")":
            in_slur = slur_first = False
        elif kind == "{":
            tuplet = v
        elif kind == "{g":
            grace = True
        elif kind == "}":
            grace, tuplet = False, None if not grace else tuplet
        elif kind == "raw" and not grace:
            v = v[:-1] if len(v) > 1 and v[-1] in "=;" else v
            scale = tuplet[1] / tuplet[0] if tuplet else 1.0
            m = _EXT_RE.match(v)
            if m:  # `-` holds the note one more beat (also across a bar line): no new syllable
                note(Q, False)
                has_note = True
                if m.group(1):
                    tie_pending = True
                continue
            m = _NOTE_RE.match(v) or _STACK_RE.match(v)
            if m:
                g = m.groups()
                stack = m.re is _STACK_RE
                us, dots, tie = (g[1], g[2], g[4]) if stack else (g[3], g[4], g[6])
                rest = not stack and g[1] == "0"
                lyric = not rest and not tie_pending and not (in_slur and not slur_first)
                if not rest and in_slur and slur_first:
                    slur_first = False
                tie_pending = bool(tie) and not rest
                note(_head_ticks(us, dots) * scale, lyric)
                has_note = True
                continue
            m = _SLASH_RE.match(v) or _X_RE.match(v)
            if m:
                note(_head_ticks(m.group(1), m.group(2)) * scale, False)
                tie_pending = False
                has_note = True
    if cur["notes"] or cur["chords"] or pending:
        close(None)
    return measures, chord_slots


# ------------------------------------------------------------------ lyrics
def _is_punct(c: str) -> bool:
    return bool(_PUNCT_RE.match(c)) or ("　" <= c <= "〿") or ("＀" <= c <= "￯" and not c.isalnum())


def _syllables(text: str) -> list[dict]:
    """w: syllables (one per lyric-bearing note): {"text", "space"} (``space``: a word boundary before it)."""
    out = []
    for word in text.split():
        if word in ("-", "_"):
            out.append({"text": "", "space": True})
            continue
        if out and out[-1]["text"] and all(_is_punct(c) for c in word) and not _OPEN_RE.search(word):
            out[-1]["text"] += word
            continue
        word = word.lstrip("=").replace("+", "") or word
        if not _CJK_RE.search(word):
            parts = word.split("-") if re.search(r"[A-Za-z]-[A-Za-z]", word) else [word]
            for i, p in enumerate(parts):
                out.append({"text": p + ("-" if i < len(parts) - 1 else ""), "space": i == 0})
            continue
        first, buf, prefix = True, "", ""
        for c in word:
            if _CJK_RE.match(c) and not _is_punct(c):
                if buf:
                    out.append({"text": prefix + buf, "space": first})
                    first, buf, prefix = False, "", ""
                out.append({"text": prefix + c, "space": first})
                first, prefix = False, ""
            elif _is_punct(c) or _OPEN_RE.match(c):
                if buf:
                    buf += c
                elif out and not first and not _OPEN_RE.match(c):
                    out[-1]["text"] += c
                else:
                    prefix += c
            else:
                buf += c
        if buf or prefix:
            out.append({"text": prefix + buf, "space": first})
    return out


def _lyric_text(pieces) -> tuple[str, list[tuple[int, str]]]:
    """pieces: ("t", text) / ("c", chord) in order -> (text without | and doubled spaces, [(char index, chord)])."""
    out, chords = "", []
    for kind, v in pieces:
        if kind == "c":
            chords.append((len(out), v))
            continue
        for ch in v:
            if ch == "|":
                ch = " "
            if ch.isspace():
                if out and not out[-1].isspace():
                    out += " "
            else:
                out += ch
    text = out.rstrip()
    return text, [(min(i, len(text)), c) for i, c in chords]


def _melody_lyrics(verse: str, chords: list[str], slots: list[int]) -> tuple[str, list[tuple[int, str]]]:
    syl, pos, text = _syllables(verse), [], ""
    for s in syl:
        if s["space"] and text and s["text"] and (not _CJK_RE.match(text[-1]) or not _CJK_RE.match(s["text"][0])):
            text += " "
        pos.append(len(text))
        text += s["text"]
    return text, [(pos[k] if k < len(pos) else len(text), c) for c, k in zip(chords, slots)]


# ------------------------------------------------------------------ the file
def _section_attrs(s: str) -> tuple[str, dict]:
    attrs = {m.group(1).lower(): m.group(2) for m in _ATTR_RE.finditer(s)}
    return _ATTR_RE.sub("", s).strip(), attrs


def _int(v, default=None):
    m = re.match(r"^\s*([+-]?\d+)", str(v or ""))
    return int(m.group(1)) if m else default


def _read(text: str) -> tuple[dict, list[dict]]:
    """Header dict + sections [{"name", "repeat", "attrs", "items": [...]}] in written order."""
    meta, sections = {}, []
    last_melody = None

    def section():
        if not sections:
            sections.append({"name": "", "repeat": 1, "attrs": {}, "items": []})
        return sections[-1]

    for raw in (text or "").lstrip("﻿").replace("\r", "").split("\n"):
        line = _strip_comment(raw).strip()
        if not line:
            continue
        m = _SECTION_RE.match(line)
        if m and "|" not in line:
            name, attrs = _section_attrs(m.group(1).strip())
            rm = _REPEAT_RE.match(name)
            rep = 1
            if rm:
                name, rep = rm.group(1).strip(), int(rm.group(2))
            sections.append({"name": name, "repeat": max(1, rep), "attrs": attrs, "items": []})
            last_melody = None
            continue
        m = _REF_RE.match(line)
        if m:
            section()["items"].append({"kind": "ref", "name": m.group(1).strip(), "repeat": max(1, int(m.group(2) or 1))})
            last_melody = None
            continue
        m = _LYRIC_RE.match(line)
        if m:
            if last_melody is not None:
                last_melody["verses"].append(m.group(2))
            continue
        if _OTHER_RE.match(line) and (sections or not _HEADER_RE.match(line)):
            continue
        m = _HEADER_RE.match(line)
        if m and not sections and "|" not in line and not line.startswith("["):
            k, v = m.group(1).lower(), m.group(2).strip()
            if k != "chord":
                meta[k] = v
            continue
        if "|" in line and not _is_chordlyric_with_bars(line):
            measures, slots = _parse_melody(line)
            chords = [c for k, c in _tokens(line) if k == "chord"]
            last_melody = {"kind": "melody", "measures": measures, "chords": chords, "slots": slots, "verses": []}
            section()["items"].append(last_melody)
            continue
        last_melody = None
        if _CHORD_RE.search(line):
            section()["items"].append({"kind": "cl", "line": line})
        else:
            section()["items"].append({"kind": "text", "line": line})
    return meta, sections


def _has_repeat_bars(units: list[dict]) -> bool:
    return any(u["start"] == "|:" or u["end"] in (":|", ":|:") for u in units)


def _volta_nums(v) -> list[int]:
    return [int(x) for x in (v or "").split(".") if x.isdigit()]


def _expand_repeats(units: list[dict], sec_pass: int | None = None) -> list[dict]:
    """The measures of one section play in played order: ``|: :|`` repeats (as many passes as the highest
    ``<N.>`` ending, at least two), endings picked by the pass, ``||`` / ``|]`` start the next repeat; a
    section ``xN`` without repeat bar lines passes ``sec_pass`` (its play number) to pick the endings.
    Same rules as MuSheefect's timeline.expand_repeats within a section (no D.C. / D.S. jumps)."""
    out, done = [], set()
    i, rep_start, rep_end, pss, guard = 0, 0, -1, 1, 0

    def total_passes(end):
        nums = [n for k in range(rep_start, end + 1) for n in _volta_nums(units[k]["volta"])]
        k = end + 1
        while k < len(units) and units[k]["volta"]:
            nums += _volta_nums(units[k]["volta"])
            k += 1
        return max([2] + nums)

    while i < len(units) and guard < 5000:
        guard += 1
        m = units[i]
        if pss > 1 and rep_end >= 0 and i > rep_end and not m["volta"]:
            pss, rep_end = 1, -1  # past the last ending
        if (pss == 1 or i > rep_end) and (i == 0 or m["start"] == "|:"):
            rep_start, pss, rep_end = i, 1, -1
        if m["volta"] and (sec_pass or pss) not in _volta_nums(m["volta"]):
            i += 1
            continue
        out.append(m)
        if m["end"] in (":|", ":|:"):
            if i not in done and pss < total_passes(i):
                pss, rep_end, i = pss + 1, i, rep_start
                continue
            done.add(i)
            if not (i + 1 < len(units) and units[i + 1]["volta"]):
                pss, rep_end = 1, -1
            if m["end"] == ":|:":
                rep_start = i + 1
        elif m["end"] in ("||", "|]") and (pss == 1 or i > rep_end):
            rep_start = i + 1  # a later :| without |: repeats from here
        i += 1
    return out


def parse_mst(text: str, beats_per_bar: int | None = None) -> dict:
    meta, sections = _read(text)
    tm = _TIME_RE.match(str(meta.get("time") or "4/4").strip())
    num, den = (int(tm.group(1)), int(tm.group(2))) if tm and int(tm.group(1)) > 0 else (4, 4)
    bpb = int(beats_per_bar) if beats_per_bar else num
    capo = _int(meta.get("capo"), 0) or 0
    raise_mode = str(meta.get("capo-mode") or "").strip().lower() == "raise"
    key = (meta.get("key") or "").strip()
    if raise_mode and capo and key:
        key = transpose_key(key, capo)

    labels: list[str] = []          # per beat (raw names, raised)
    lyrics: list[dict] = []
    order: list[str] = []

    def chord_name(c, sec):
        c = _chord_ref(c)
        if normalize_label(c) == "N":
            return "N"
        up = _int(sec["attrs"].get("capo"), capo) if raise_mode else 0
        return transpose_chord(c, up, key) if up else c

    carry = []  # a chord written at the very end of a measure: it sounds from the next beat on

    def previous():
        return carry.pop() if carry else (labels[-1] if labels else "N")

    def add_bar(slots: list):
        """One bar of bpb beats; the chords split it evenly (no chord: the previous one goes on)."""
        prev, n = previous(), len(slots)
        for k in range(bpb):
            prev = slots[min(n - 1, k * n // bpb)] if n else prev
            labels.append(prev)

    def add_measure(m, sec):
        tsig = _TIME_RE.match(str(sec["attrs"].get("time") or "").strip())
        snum, sden = (int(tsig.group(1)), int(tsig.group(2))) if tsig and int(tsig.group(1)) > 0 else (num, den)
        full = snum * 4 * Q / sden
        nb_full = bpb if beats_per_bar else snum
        nb = nb_full if not m["notes"] else max(1, round(nb_full * m["ticks"] / full))
        chords = m["chords"]
        if not m["notes"]:  # a chord-only bar: the chords split it evenly
            chords = [(k * full / len(chords), c) for k, (_, c) in enumerate(chords)]
        prev = previous()
        evs = sorted(((nb_full * t / full, chord_name(c, sec)) for t, c in chords), key=lambda x: x[0])
        j = 0
        for k in range(nb):
            while j < len(evs) and evs[j][0] <= k + 1e-6:
                prev = evs[j][1]
                j += 1
            labels.append(prev)
        if j < len(evs):
            carry.append(evs[-1][1])

    def play(sec, rep, sec_pass=None):
        """One pass of a section: its measures in played order (repeats expanded across all its lines)."""
        order.append(sec["name"])
        units = []  # melody measures and chord-lyric bars ({"bars": [[chord, ...] per bar]}) in written order
        for it in sec["items"]:
            if it["kind"] == "melody":
                units += it["measures"]
                v = it["verses"][min(rep, len(it["verses"]) - 1)] if it["verses"] else None
                if v is not None:
                    t, ch = _melody_lyrics(v, [chord_name(c, sec) for c in it["chords"]], it["slots"])
                    if t:
                        lyrics.append({"section": sec["name"], "text": t, "chords": ch})
            elif it["kind"] == "cl":
                pieces, cells = [], [[False, []]]  # cells: [has content, chords] between | marks
                for part in re.split(r"(\[[^\]]*\]|\|)", it["line"]):
                    if part == "|":
                        cells.append([False, []])
                        pieces.append(("t", " "))
                    elif part.startswith("[") and part.endswith("]"):
                        c = chord_name(part[1:-1], sec)
                        cells[-1][0] = True
                        cells[-1][1].append(c)
                        pieces.append(("c", c))
                    elif part:
                        cells[-1][0] = cells[-1][0] or bool(part.strip())
                        pieces.append(("t", part))
                if len(cells) > 1:  # bar marks: one bar per cell
                    bars_ = [chs for used, chs in cells if used]
                else:               # no timing: every chord one bar
                    bars_ = [[c] for c in cells[0][1]]
                units.append({"bars": bars_, "start": None, "end": None, "volta": None})
                t, ch = _lyric_text(pieces)
                if t or ch:
                    lyrics.append({"section": sec["name"], "text": t, "chords": ch})
            elif it["kind"] == "text":
                lyrics.append({"section": sec["name"], "text": it["line"], "chords": []})
        for u in _expand_repeats(units, sec_pass):
            if "bars" in u:
                for chs in u["bars"]:
                    add_bar(chs)
            else:
                add_measure(u, sec)

    def has_bars(sec):
        return _has_repeat_bars([m for it in sec["items"] if it["kind"] == "melody" for m in it["measures"]])

    by_name = {}
    for sec in sections:
        content = dict(sec, items=[it for it in sec["items"] if it["kind"] != "ref"])
        if sec["name"] and content["items"]:
            by_name.setdefault(sec["name"], content)
        if content["items"] or not any(it["kind"] == "ref" for it in sec["items"]):
            reps = 1 if has_bars(sec) else sec["repeat"]  # xN only when the section has no repeat bar lines
            for r in range(reps):
                play(content, r, r + 1 if reps > 1 else None)
        for it in sec["items"]:
            if it["kind"] == "ref" and it["name"] in by_name:
                src = by_name[it["name"]]
                reps = it["repeat"]
                for r in range(reps):
                    play(src, r, r + 1 if reps > 1 and not has_bars(src) else None)

    if not any(c != "N" for c in labels):
        raise ValueError("這份 .mst 看不出任何和弦")
    if not key:
        key = estimate_key([(c, 1.0) for c in labels if c != "N"])
    norm = [respell(c, key) if c != "N" else "N" for c in labels]
    bars = [norm[i:i + bpb] for i in range(0, len(norm), bpb)]
    changes, prev = [], None
    for i, c in enumerate(norm):
        if c != prev:
            changes.append({"beat": i, "chord": c})
            prev = c
    for ln in lyrics:
        ln["chords"] = [(i, respell(c, key) if c != "N" else "N") for i, c in ln["chords"]]
    return {"source": "mst", "beats_per_bar": bpb, "key": key, "beats": norm, "bars": bars, "changes": changes,
            "lyrics": lyrics, "section_order": order, "title": meta.get("title", ""),
            "tempo": _int(meta.get("tempo")), "capo": capo, "time": f"{num}/{den}", "meta": meta}


def mst_chords(ref: dict) -> list[str]:
    """The chord changes of a parsed .mst as a list ("N" left out; the same chord after an "N" counts
    again), comparable with ``sheet.chord_events``."""
    out, last = [], None
    for ch in ref["changes"]:
        c = ch["chord"]
        if c == "N":
            last = None
            continue
        if c != last:
            out.append(c)
            last = c
    return out
