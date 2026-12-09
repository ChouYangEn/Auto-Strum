"""Scores from a melody (karastrum/melody.py): MusicXML 4.0 (partwise) and Standard MIDI File format 1.
Own writers, no dependency (docs/melody.md; docs/plans/2026-12-round3.md 3.3-3.4).

    lead_sheet(tl, melody)  -> str     lead sheet: one treble staff (8vb clef for low voices), lyrics,
                                       chord symbols (<harmony>), section marks, tempo; one measure per
                                       timeline bar (pickup = implicit measure 0, irregular bars get
                                       their own time signature), ties over bar lines, melismas slurred
                                       with a lyric extender, low-confidence notes grey.
    midi_file(tl, melody)   -> bytes   conductor track with a tempo change on every real beat (and a
                                       pre-roll up to the first beat), so the file plays in sync with
                                       the recording from 0 s; melody track with lyric events.
    check_measures(xml, tl) -> list    every measure's content against its bar (empty = all correct).
    left_hand(tl, difficulty)          piano left hand from the timeline's chords (M2): easy = the root
                                       (slash bass) per bar / chord, standard = root + fifth then a block
                                       chord in the nearest inversion (C3-C4), broken = 1-5-8-5 eighths.
    piano_score(tl, melody, ...)       two staves: right hand = the melody (an octave up when it sits
                                       below C4), left hand = left_hand(); same chords, lyrics, marks.
    piano_midi(tl, melody, ...)        the MIDI of the piano score (melody track + a left-hand track).

`tl` gives bars, key, time signature, tempo, chords, title: pass the timeline the export uses (with
the export's transposition already applied to the chords and the key, exporters.chord_timeline) and
the same number of semitones as `transpose`, which moves the melody.
"""
from __future__ import annotations

import re
import struct
from xml.sax.saxutils import escape

from .chordutil import QUALITIES, parse_chord
from .melody import TICKS, Beats

DIVISIONS = TICKS                      # MusicXML divisions per quarter note = melody ticks per beat
LOW_COLOR = "#6B6B6B"                  # low-confidence notes (print colour of uncertain chords, 2.2)
PPQ = 480                              # MIDI ticks per quarter note
DIFFICULTIES = ("easy", "standard", "broken")   # piano left hand (M2)
DIFFICULTY_LABEL = {"easy": "簡易", "standard": "標準", "broken": "分解"}
BASS_LO = 33                           # left-hand roots / slash basses sit in A1..G#2 (C -> C2, B -> B1)
BLOCK_LO, BLOCK_HI = 48, 60            # standard: block chords between C3 and C4
RH_LO, RH_HI = 60, 76                  # piano right hand: the melody's median is put in C4..E5 by octaves
LH_VELOCITY = 64

_SHARP = [("C", 0), ("C", 1), ("D", 0), ("D", 1), ("E", 0), ("F", 0), ("F", 1), ("G", 0), ("G", 1), ("A", 0), ("A", 1), ("B", 0)]
_FLAT = [("C", 0), ("D", -1), ("D", 0), ("E", -1), ("E", 0), ("F", 0), ("G", -1), ("G", 0), ("A", -1), ("A", 0), ("B", -1), ("B", 0)]
_FIFTHS = {0: 0, 7: 1, 2: 2, 9: 3, 4: 4, 11: 5, 6: 6, 1: -5, 8: -4, 3: -3, 10: -2, 5: -1}
# duration in divisions -> (type, dots, triplet)
_TYPES = {48: ("whole", 0, False), 36: ("half", 1, False), 24: ("half", 0, False), 18: ("quarter", 1, False),
          12: ("quarter", 0, False), 9: ("eighth", 1, False), 6: ("eighth", 0, False), 3: ("16th", 0, False),
          8: ("quarter", 0, True), 4: ("eighth", 0, True), 2: ("16th", 0, True), 1: ("32nd", 0, True)}
_KINDS = {"": ("major", ""), "m": ("minor", "m"), "7": ("dominant", "7"), "maj7": ("major-seventh", "maj7"),
          "m7": ("minor-seventh", "m7"), "sus4": ("suspended-fourth", "sus4"), "sus2": ("suspended-second", "sus2")}


# ======================================================================= shared: measures, key
def measures(tl: dict) -> list[dict]:
    """One measure per timeline bar: {"bar", "number", "beats" (real beats = content length / 12),
    "time" (declared numerator), "implicit", "tick0" (global melody tick of its first beat)}."""
    ts = int(tl.get("time_signature", 4) or 4)
    out, tick, num = [], 0, 1
    for bi, b in enumerate(tl.get("bars") or []):
        nb = len(b["beats"])
        pickup = bool(b.get("pickup")) and bi == 0
        out.append({"bar": bi, "number": 0 if pickup else num, "beats": nb, "time": ts if pickup else nb,
                    "implicit": pickup, "tick0": tick})
        tick += nb * TICKS
        num += 0 if pickup else 1
    return out


def key_fifths(key: str | None) -> tuple[int, str]:
    """(fifths, "major" | "minor") of a key name like "D", "F#m", "Bb", "Ebm"; (0, "major") without one."""
    p = parse_chord(key) if key else None
    if p is None:
        return 0, "major"
    root, q, _ = p
    minor = q.startswith("m") and not q.startswith("maj")
    f = _FIFTHS[(root + 3) % 12 if minor else root]
    acc = key[1:2] if len(key) > 1 else ""
    if acc in ("b", "♭") and f == 6:
        f = -6
    elif acc in ("#", "♯") and f == -5:
        f = 7
    return f, "minor" if minor else "major"


def _spell(midi: int, flats: bool) -> tuple[str, int, int]:
    step, alter = (_FLAT if flats else _SHARP)[midi % 12]
    return step, alter, midi // 12 - 1


def _chord_parts(label: str):
    """(root step, root alter, kind, kind text, bass step, bass alter) of a chord label as spelled in
    the timeline; None for N / unknown."""
    p = parse_chord(label)
    if p is None:
        return None
    m = re.match(r"^\s*([A-Ga-g])([#b♯♭]?)", str(label))
    if not m:
        return None
    alt = {"#": 1, "♯": 1, "b": -1, "♭": -1}.get(m.group(2), 0)
    kind, text = _KINDS.get(p[1], ("major", ""))
    bass = None
    if "/" in str(label):
        mb = re.match(r"^\s*([A-Ga-g])([#b♯♭]?)", str(label).split("/", 1)[1])
        if mb:
            bass = (mb.group(1).upper(), {"#": 1, "♯": 1, "b": -1, "♭": -1}.get(mb.group(2), 0))
    return m.group(1).upper(), alt, kind, text, bass


def _chord_changes(tl: dict) -> dict[int, list[tuple[int, str]]]:
    """Chord symbols per bar: {bar: [(division in the measure, label)]}, consecutive repeats and N
    left out (like sheet.chord_events)."""
    out, last = {}, None
    for bi, b in enumerate(tl.get("bars") or []):
        for c in b.get("chord_changes") or [{"at_beat": 0, "chord": b.get("chord", "N")}]:
            lab = c.get("chord")
            ab = min(int(c.get("at_beat", 0)), len(b["beats"]) - 1)
            if lab in (None, "", "N"):
                last = None
                continue
            if lab != last:
                out.setdefault(bi, []).append((ab * DIVISIONS, lab))
                last = lab
    return out


# ======================================================================= durations -> notated values
def split_durations(s: int, e: int) -> list[tuple[int, int]]:
    """[(start, length)] in divisions covering [s, e) inside one measure with notatable values:
    whole beats from a beat (whole / dotted half / half / quarter, or a dotted quarter when exactly
    1.5 beats are left), otherwise filled up to the next beat (dotted 8th / 8th / 16th, or triplet
    quarter / 8th, or triplet 16th / 32nd for odd leftovers)."""
    out = []
    while s < e:
        if s % DIVISIONS == 0 and e - s >= DIVISIONS:
            n = e - s
            v = 18 if n == 18 else next(v for v in (48, 36, 24, 12) if v <= n)
            out.append((s, v))
            s += v
            continue
        b = min(e, (s // DIVISIONS + 1) * DIVISIONS)
        out += _fill_beat(s, b)
        s = b
    return out


def _fill_beat(s: int, b: int) -> list[tuple[int, int]]:
    n = b - s
    if s % 3 == 0 and n % 3 == 0:
        vals = (9, 6, 3)
    elif s % 4 == 0 and n % 4 == 0:
        vals = (8, 4)
    else:
        vals = (2, 1)
    out = []
    while s < b:
        v = next(v for v in vals if v <= b - s and (v != 9 or s % DIVISIONS in (0, 3)))
        out.append((s, v))
        s += v
    return out


# ======================================================================= MusicXML
def lead_sheet(tl: dict, melody: dict, *, title: str | None = None, lyrics: bool = True, chords: bool = True,
               transpose: int = 0, low_color: str | None = LOW_COLOR, part_name: str = "Melody",
               subtitle: str | None = None, rights: str | None = None) -> str:
    """MusicXML 4.0 (partwise) lead sheet of the melody over the timeline's bars (module doc).
    `subtitle` adds a page-1 credit (the rendered sheets put the key / draft note there), `rights` the
    copyright line; both are left out by default."""
    return _score_xml(tl, melody, title=title, lyrics=lyrics, chords=chords, transpose=transpose, low_color=low_color,
                      part_name=part_name, subtitle=subtitle, rights=rights)


def piano_score(tl: dict, melody: dict, *, difficulty: str = "easy", title: str | None = None, lyrics: bool = True,
                chords: bool = True, transpose: int = 0, low_color: str | None = LOW_COLOR, part_name: str = "Piano",
                subtitle: str | None = None, rights: str | None = None) -> str:
    """Two-staff piano score: right hand = the melody (moved by octaves so its median sits in C4..E5),
    left hand = left_hand(tl, difficulty); lyrics under the right hand, chord symbols above it."""
    lh = left_hand(tl, difficulty)
    return _score_xml(tl, melody, title=title, lyrics=lyrics, chords=chords, transpose=transpose, low_color=low_color,
                      part_name=part_name, subtitle=subtitle, rights=rights, lh=lh,
                      rh_shift=rh_octave_shift(melody, transpose))


def rh_octave_shift(melody: dict, transpose: int = 0) -> int:
    """Octaves (in semitones) that put the melody's median pitch in C4..E5 for the right hand
    (plan 3.3: a melody below C4 goes up an octave)."""
    ps = sorted(n["pitch"] + transpose for n in melody.get("notes") or [])
    if not ps:
        return 0
    med, shift = ps[len(ps) // 2], 0
    while med + shift < RH_LO:
        shift += 12
    while med + shift > RH_HI:
        shift -= 12
    return shift


def _score_header(title: str, part_name: str, subtitle: str | None, rights: str | None) -> list[str]:
    ident = "  <identification>"
    if rights:
        ident += f"<rights>{escape(str(rights))}</rights>"
    ident += "<encoding><software>KaraStrum</software></encoding></identification>"
    out = ['<?xml version="1.0" encoding="UTF-8" standalone="no"?>',
           '<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" '
           '"http://www.musicxml.org/dtds/partwise.dtd">',
           '<score-partwise version="4.0">',
           f'  <work><work-title>{escape(str(title))}</work-title></work>',
           ident]
    if subtitle:
        out.append('  <credit page="1"><credit-type>subtitle</credit-type>'
                   f'<credit-words justify="center" halign="center" valign="top">{escape(str(subtitle))}</credit-words></credit>')
    out += ['  <part-list><score-part id="P1">'
            f'<part-name>{escape(part_name)}</part-name></score-part></part-list>',
            '  <part id="P1">']
    return out


def _note_pieces(notes: list[dict], ms: list[dict]) -> dict[int, list[tuple]]:
    """Every melody note cut into notated pieces, measure by measure:
    {bar: [(start, len, note index, first piece, last piece)]}."""
    pieces = {m["bar"]: [] for m in ms}
    for i, n in enumerate(notes):
        s, e = n["tick"], n["tick"] + n["len"]
        segs = []
        for m in ms:
            a, b = m["tick0"], m["tick0"] + m["beats"] * DIVISIONS
            if b <= s or a >= e:
                continue
            for ps, pl in split_durations(max(s, a) - a, min(e, b) - a):
                segs.append((m["bar"], ps, pl))
        for k, (bar, ps, pl) in enumerate(segs):
            pieces[bar].append((ps, pl, i, k == 0, k == len(segs) - 1))
    return pieces


def _score_xml(tl: dict, melody: dict, *, title, lyrics, chords, transpose, low_color, part_name, subtitle, rights,
               lh: list[dict] | None = None, rh_shift: int = 0) -> str:
    """The lead sheet (lh None: one staff) or the piano score (two staves, the left hand in voice 5 on
    staff 2 after a <backup>)."""
    ms = measures(tl)
    if not ms:
        raise ValueError("timeline has no bars")
    piano = lh is not None
    fifths, mode = key_fifths(tl.get("key"))
    flats = fifths < 0
    notes = sorted(melody.get("notes") or [], key=lambda n: n["tick"])
    shift = transpose + rh_shift
    pitches = sorted(n["pitch"] + transpose for n in notes)
    low_voice = not piano and bool(pitches) and pitches[len(pitches) // 2] < 60
    harm = _chord_changes(tl) if chords else {}
    sections = _section_starts(tl)
    words: dict[tuple, list[int]] = {}
    for i, n in enumerate(notes):
        words.setdefault((n["li"], n["wi"]), []).append(i)
    pieces = _note_pieces(notes, ms)
    lh_bars = _lh_by_bar(lh, ms) if piano else {}
    staff = 1 if piano else None
    st = "<staff>1</staff>" if piano else ""

    out = _score_header(title or tl.get("title") or "", part_name, subtitle, rights)
    declared = None
    tempo = tl.get("tempo")
    for mi, m in enumerate(ms):
        L = m["beats"] * DIVISIONS
        attrs = []
        if mi == 0:
            attrs.append(f"<divisions>{DIVISIONS}</divisions>")
            attrs.append(f"<key><fifths>{fifths}</fifths><mode>{mode}</mode></key>")
        if m["time"] != declared:
            attrs.append(f'<time><beats>{m["time"]}</beats><beat-type>4</beat-type></time>')
            declared = m["time"]
        if mi == 0 and piano:
            attrs.append("<staves>2</staves>")
            attrs.append('<clef number="1"><sign>G</sign><line>2</line></clef>'
                         '<clef number="2"><sign>F</sign><line>4</line></clef>')
        elif mi == 0:
            attrs.append("<clef><sign>G</sign><line>2</line>"
                         + ("<clef-octave-change>-1</clef-octave-change>" if low_voice else "") + "</clef>")
        imp = ' implicit="yes"' if m["implicit"] else ""
        out.append(f'    <measure number="{m["number"]}"{imp}>')
        if attrs:
            out.append("      <attributes>" + "".join(attrs) + "</attributes>")
        if m["bar"] in sections:
            out.append('      <direction placement="above"><direction-type><rehearsal>'
                       f'{escape(sections[m["bar"]])}</rehearsal></direction-type>{st}</direction>')
        if mi == 0 and tempo:
            bpm = int(round(float(tempo)))
            out.append('      <direction placement="above"><direction-type><metronome><beat-unit>quarter</beat-unit>'
                       f'<per-minute>{bpm}</per-minute></metronome></direction-type>{st}<sound tempo="{bpm}"/></direction>')
        out += _melody_voice(m, pieces[m["bar"]], list(harm.get(m["bar"], [])), notes, words, shift=shift, flats=flats,
                             lyrics=lyrics, low_color=low_color, staff=staff)
        if piano:
            out.append(f"      <backup><duration>{L}</duration></backup>")
            out += _lh_voice(m, lh_bars.get(m["bar"], []), flats)
        if mi == len(ms) - 1:
            out.append('      <barline location="right"><bar-style>light-heavy</bar-style></barline>')
        out.append("    </measure>")
    out += ["  </part>", "</score-partwise>", ""]
    return "\n".join(out)


def _tuplet_marks(elems: list, k: int, start: int, trip: bool, state: list) -> str:
    """<tuplet> start / stop for triplet pieces: one bracket per beat. `state[0]` = the open beat."""
    if not trip:
        return ""
    tup = ""
    beat = start // DIVISIONS
    nxt = elems[k + 1] if k + 1 < len(elems) else None
    if state[0] != beat:
        tup += '<tuplet type="start" bracket="yes"/>'
        state[0] = beat
    if nxt is None or not _TYPES[nxt[2]][2] or nxt[1] // DIVISIONS != beat:
        tup += '<tuplet type="stop"/>'
        state[0] = None
    return tup


_TM = "<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification>"


def _melody_voice(m: dict, items: list, ch: list, notes: list, words: dict, *, shift: int, flats: bool, lyrics: bool,
                  low_color: str | None, staff: int | None) -> list[str]:
    """One measure of the melody (voice 1): notes, rests in the gaps (cut at chord changes, so every
    <harmony> sits on the element where it changes), ties, slurred melismas with lyric extenders."""
    out = []
    L = m["beats"] * DIVISIONS
    st = f"<staff>{staff}</staff>" if staff else ""
    cuts = sorted({p for p, _ in ch})
    items = sorted(items)
    elems, pos = [], 0
    for it in items:
        if it[0] > pos:
            elems += _rests(pos, it[0], cuts)
        elems.append(("n",) + it)
        pos = it[0] + it[1]
    if pos < L:
        elems += _rests(pos, L, cuts)
    # a whole-measure rest only in a full measure (readers fill measure="yes" to the time signature)
    whole_rest = len(elems) == 1 and elems[0][0] == "r" and not ch and not m["implicit"] and m["time"] == m["beats"]
    trip_open = [None]
    for k, el in enumerate(elems):
        start, length = el[1], el[2]
        for p, lab in [c for c in ch if start <= c[0] < start + length]:
            out.append("      " + _harmony_xml(lab, p - start, staff))
            ch.remove((p, lab))
        if whole_rest:
            out.append(f'      <note><rest measure="yes"/><duration>{L}</duration><voice>1</voice>{st}</note>')
            break
        typ, dots, trip = _TYPES[length]
        tup = _tuplet_marks(elems, k, start, trip, trip_open)
        tm = _TM if trip else ""
        dot = "<dot/>" * dots
        if el[0] == "r":
            nots = f"<notations>{tup}</notations>" if tup else ""
            out.append(f"      <note><rest/><duration>{length}</duration><voice>1</voice><type>{typ}</type>"
                       f"{dot}{tm}{st}{nots}</note>")
            continue
        _, _, _, ni, first, last = el
        n = notes[ni]
        step, alter, octave = _spell(n["pitch"] + shift, flats)
        word = words[(n["li"], n["wi"])]
        wpos = word.index(ni)
        color = low_color if (n.get("low") and low_color) else None
        ties = ("" if first else '<tie type="stop"/>') + ("" if last else '<tie type="start"/>')
        tied = ("" if first else '<tied type="stop"/>') + ("" if last else '<tied type="start"/>')
        slur = ""
        if len(word) > 1 and wpos == 0 and first:
            slur += '<slur type="start" number="1"/>'
        if len(word) > 1 and wpos == len(word) - 1 and last:
            slur += '<slur type="stop" number="1"/>'
        lyr = ""
        if lyrics and first:
            ext = "" if len(word) == 1 else ('<extend type="start"/>' if wpos == 0 else
                                             '<extend type="stop"/>' if wpos == len(word) - 1 else
                                             '<extend type="continue"/>')
            if wpos == 0 and n.get("text"):
                lyr = (f'<lyric number="1"><syllabic>single</syllabic><text>{escape(n["text"])}</text>{ext}</lyric>')
            elif ext:
                lyr = f'<lyric number="1">{ext}</lyric>'
        nots = tied + slur + tup
        out.append("      <note" + (f' color="{color}"' if color else "") + ">"
                   + f"<pitch><step>{step}</step>" + (f"<alter>{alter}</alter>" if alter else "")
                   + f"<octave>{octave}</octave></pitch><duration>{length}</duration>{ties}<voice>1</voice>"
                   + f"<type>{typ}</type>{dot}{tm}"
                   + (f'<notehead color="{color}">normal</notehead>' if color else "") + st
                   + (f"<notations>{nots}</notations>" if nots else "") + lyr + "</note>")
    return out


def _rests(a: int, b: int, cuts) -> list[tuple]:
    out, pts = [], [a] + [c for c in cuts if a < c < b] + [b]
    for x, y in zip(pts, pts[1:]):
        out += [("r", ps, pl) for ps, pl in split_durations(x, y)]
    return out


def _harmony_xml(label: str, offset: int, staff: int | None = None) -> str:
    p = _chord_parts(label)
    if p is None:
        return ""
    step, alt, kind, text, bass = p
    x = '<harmony print-frame="no"><root><root-step>' + step + "</root-step>"
    x += (f"<root-alter>{alt}</root-alter>" if alt else "") + "</root>"
    x += f'<kind text="{escape(text)}">{kind}</kind>'
    if bass:
        x += f"<bass><bass-step>{bass[0]}</bass-step>" + (f"<bass-alter>{bass[1]}</bass-alter>" if bass[1] else "") + "</bass>"
    if offset:
        x += f"<offset>{offset}</offset>"
    if staff:
        x += f"<staff>{staff}</staff>"
    return x + "</harmony>"


def _section_starts(tl: dict) -> dict[int, str]:
    """{bar index: label} of the sections that start on a bar (the first bar starting at / after it)."""
    bars = tl.get("bars") or []
    out = {}
    for s in tl.get("sections") or []:
        st = float(s.get("start", 0))
        bi = next((i for i, b in enumerate(bars) if b["start"] >= st - 0.05), None)
        if bi is not None and bi not in out:
            out[bi] = str(s.get("label") or s.get("name") or "")
    return {k: v for k, v in out.items() if v}


def check_measures(xml: str, tl: dict) -> list[str]:
    """Every measure's notated length (sum of note / rest durations, divisions) against the beats of
    its bar and, for regular measures, its time signature. [] = all correct."""
    import xml.etree.ElementTree as ET

    root = ET.fromstring(xml.encode("utf-8"))
    ms = measures(tl)
    got = root.findall("./part/measure")
    probs = []
    if len(got) != len(ms):
        probs.append(f"{len(got)} measures for {len(ms)} bars")
    div, beats_decl = DIVISIONS, None
    for m, x in zip(ms, got):
        d = x.find("attributes/divisions")
        if d is not None:
            div = int(d.text)
        tsig = x.find("attributes/time/beats")
        if tsig is not None:
            beats_decl = int(tsig.text)
        total = 0
        for el in x:
            if el.tag == "note" and el.find("chord") is None:
                total += int(el.find("duration").text)
            elif el.tag == "backup":
                total -= int(el.find("duration").text)
            elif el.tag == "forward":
                total += int(el.find("duration").text)
        want = m["beats"] * div
        if total != want:
            probs.append(f"measure {x.get('number')}: {total} divisions, bar has {want}")
        if x.get("implicit") != "yes" and beats_decl is not None and beats_decl * div != total:
            probs.append(f"measure {x.get('number')}: {total} divisions under {beats_decl}/4")
    return probs


# ======================================================================= piano (M2)
_LETTERS = "CDEFGAB"
_NATURAL = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_DEGREE_STEPS = {0: 0, 2: 1, 3: 2, 4: 2, 5: 3, 7: 4, 10: 6, 11: 6}   # interval above the root -> letter steps


def chord_segments(tl: dict) -> list[tuple[int, int, int, str | None]]:
    """The chord sounding in every part of every bar: [(bar, start, end (divisions in the bar), label or
    None for N)]. A bar without a change on its first beat continues the chord before it; repeated
    labels inside a bar are one segment."""
    out, cur = [], None
    for bi, b in enumerate(tl.get("bars") or []):
        nb = len(b["beats"])
        L = nb * DIVISIONS
        ch = b.get("chord_changes") or [{"at_beat": 0, "chord": b.get("chord", "N")}]
        pts: list[list] = []
        for p, lab in sorted(((min(int(c.get("at_beat", 0)), nb - 1) * DIVISIONS, c.get("chord")) for c in ch),
                             key=lambda x: x[0]):
            if pts and pts[-1][0] == p:
                pts[-1][1] = lab
            else:
                pts.append([p, lab])
        if not pts or pts[0][0] > 0:
            pts.insert(0, [0, cur])
        merged: list[list] = []
        for p, lab in pts:
            if merged and merged[-1][1] == lab:
                continue
            merged.append([p, lab])
        for k, (p, lab) in enumerate(merged):
            e = merged[k + 1][0] if k + 1 < len(merged) else L
            if e > p:
                out.append((bi, p, e, lab if parse_chord(lab) is not None else None))
        cur = merged[-1][1] if merged else cur
    return out


def _label_spelling(label: str):
    """(root step, root alter, bass step, bass alter) as the chord label spells them; None when the
    label is not a plain chord name (Harte syntax ...): the notes then follow the key signature."""
    m = re.match(r"^\s*([A-Ga-g])([#b♯♭]?)", str(label))
    if not m:
        return None
    acc = {"#": 1, "♯": 1, "b": -1, "♭": -1}
    root = (m.group(1).upper(), acc.get(m.group(2), 0))
    bass = None
    if "/" in str(label):
        mb = re.match(r"^\s*([A-Ga-g])([#b♯♭]?)", str(label).split("/", 1)[1])
        if mb:
            bass = (mb.group(1).upper(), acc.get(mb.group(2), 0))
    return root, bass


def _spelled(midi: int, step: str, alter: int) -> tuple[str, int, int]:
    return step, alter, (midi - alter - _NATURAL[step]) // 12 - 1


def _tone_spelling(midi: int, root_spell, interval: int | None, flats: bool) -> tuple[str, int, int]:
    """A chord tone spelled from its chord's root letter (Bb chord: D, F, not C##...); `interval` None
    or an unknown root spelling: by the key signature (melody rule)."""
    if root_spell is None or interval is None or interval % 12 not in _DEGREE_STEPS:
        return _spell(midi, flats)
    rs, ra = root_spell
    step = _LETTERS[(_LETTERS.index(rs) + _DEGREE_STEPS[interval % 12]) % 7]
    alter = (midi - _NATURAL[step] + 6) % 12 - 6
    if abs(alter) > 2:
        return _spell(midi, flats)
    return _spelled(midi, step, alter)


def _block_voicings(pcs: list[int]) -> list[list[int]]:
    """Close-position voicings (every inversion, every octave around C3-C4) of chord tones given in
    chord order (root, third / sus tone, fifth, seventh)."""
    out = []
    for k in range(len(pcs)):
        order = pcs[k:] + pcs[:k]
        for lo in range(BLOCK_LO - 8, BLOCK_HI + 1):
            if lo % 12 != order[0]:
                continue
            v = [lo]
            for pc in order[1:]:
                v.append(v[-1] + ((pc - v[-1]) % 12 or 12))
            out.append(v)
    return out


def _pick_voicing(cands: list[list[int]], prev: list[int] | None) -> list[int]:
    """The nearest inversion: every note inside C3..C4 (3 per semitone outside), then the least
    movement from the previous block chord (each note to the nearest previous one)."""
    def cost(v):
        out = sum(max(0, BLOCK_LO - p) + max(0, p - BLOCK_HI) for p in v)
        if prev:
            move = sum(min(abs(p - q) for q in prev) for p in v) + sum(min(abs(q - p) for p in v) for q in prev)
        else:
            move = abs(sum(v) / len(v) - (BLOCK_LO + BLOCK_HI) / 2) * 2
        return (3 * out + move, v[0])
    return min(cands, key=cost)


def _above(p: int, pc: int) -> int:
    """The lowest pitch above p with pitch class pc."""
    return p + ((pc - p) % 12 or 12)


def _below(p: int, pc: int) -> int:
    return p - ((p - pc) % 12 or 12)


def left_hand(tl: dict, difficulty: str = "easy") -> list[dict]:
    """Left-hand notes from the timeline's chords (the chords as the export writes them, i.e. already
    transposed): [{"tick" (global melody tick), "len", "pitches" [MIDI, low to high], "spell"
    [(step, alter, octave)], "bar", "chord"}]. N parts are rests (no entry).

    easy      the root (the bass of a slash chord) for every bar / chord: whole, half ... notes
    standard  first beat: root + fifth (a slash chord: its bass in octaves), then a block chord in the
              nearest inversion between C3 and C4 (sevenths kept, sus chords as written); a one-beat
              chord gets only the bass
    broken    eighths 1-5-8-5 from every bar / chord (a half-bar chord plays one group); a seventh chord
              ends the group on its seventh (1-5-8-b7), a sus chord on its sus tone above the octave
    """
    if difficulty not in DIFFICULTIES:
        raise ValueError(f"difficulty must be one of {DIFFICULTIES}")
    fifths, _ = key_fifths(tl.get("key"))
    flats = fifths < 0
    ms = measures(tl)
    out, prev_block = [], None
    for bi, s, e, label in chord_segments(tl):
        if label is None:
            continue
        root, q, bass_pc = parse_chord(label)
        ivs = list(QUALITIES.get(q, (0, 4, 7)))
        sp = _label_spelling(label)
        root_spell = sp[0] if sp else None
        bass_spell = sp[1] if sp else None
        bpc = root if bass_pc is None else bass_pc
        bass = BASS_LO + (bpc - BASS_LO) % 12
        tick0 = ms[bi]["tick0"]

        def spell(p, iv, is_bass=False):
            if is_bass and bass_pc is not None:
                return _spelled(p, *bass_spell) if bass_spell else _spell(p, flats)
            return _tone_spelling(p, root_spell, iv, flats)

        def add(at, ln, ps):
            ps = sorted(ps)
            sps = []
            for p in ps:
                if p % 12 == bpc and bass_pc is not None:
                    sps.append(spell(p, None, True))
                else:
                    sps.append(spell(p, (p - root) % 12))
            out.append({"tick": tick0 + at, "len": ln, "pitches": ps, "spell": sps, "bar": bi, "chord": label})

        L = e - s
        if difficulty == "easy":
            add(s, L, [bass])
        elif difficulty == "standard":
            dyad = [bass, bass + 12] if bass_pc is not None else [bass, bass + 7]
            beats = L // DIVISIONS
            first = 2 if beats >= 4 else 1
            if beats <= 1:
                add(s, L, dyad)
                continue
            add(s, first * DIVISIONS, dyad)
            block = _pick_voicing(_block_voicings([(root + i) % 12 for i in ivs]), prev_block)
            prev_block = block
            add(s + first * DIVISIONS, L - first * DIVISIONS, block)
        else:
            fifth = _above(bass, (root + 7) % 12)
            octave = _above(fifth, root)
            if q in ("sus4", "sus2"):
                last = _above(octave, (root + ivs[1]) % 12)
            elif len(ivs) > 3:
                last = _below(octave, (root + ivs[3]) % 12)
            else:
                last = fifth
            pattern = [bass, fifth, octave, last]
            half = DIVISIONS // 2
            k, at = 0, s
            while at < e:
                ln = min(half, e - at)
                add(at, ln, [pattern[k % 4]])
                k += 1
                at += ln
                if (at - s) % (2 * DIVISIONS) == 0:
                    k = 0      # every half note starts the group again (1-5-8-5 | 1-5-8-5)
    return out


def _lh_by_bar(lh: list[dict], ms: list[dict]) -> dict[int, list[dict]]:
    by: dict[int, list[dict]] = {}
    for ev in lh:
        m = ms[ev["bar"]]
        by.setdefault(ev["bar"], []).append(dict(ev, at=ev["tick"] - m["tick0"]))
    return by


def _lh_voice(m: dict, events: list[dict], flats: bool, voice: int = 5, staff: int = 2) -> list[str]:
    """One measure of the left hand: chords (<chord/>), ties inside the measure, rests in the gaps,
    eighths beamed per beat pair (per beat in a measure with an odd number of beats)."""
    L = m["beats"] * DIVISIONS
    elems, pos = [], 0
    for ev in sorted(events, key=lambda x: x["at"]):
        if ev["at"] > pos:
            elems += [("r", ps, pl) for ps, pl in split_durations(pos, ev["at"])]
        parts = split_durations(ev["at"], ev["at"] + ev["len"])
        for k, (ps, pl) in enumerate(parts):
            elems.append(("n", ps, pl, ev, k == 0, k == len(parts) - 1))
        pos = ev["at"] + ev["len"]
    if pos < L:
        elems += [("r", ps, pl) for ps, pl in split_durations(pos, L)]
    tail = f"<voice>{voice}</voice>"
    st = f"<staff>{staff}</staff>"
    if not events and not m["implicit"] and m["time"] == m["beats"]:
        return [f'      <note><rest measure="yes"/><duration>{L}</duration>{tail}{st}</note>']
    span = 2 * DIVISIONS if m["beats"] % 2 == 0 else DIVISIONS
    beam_of = {}
    run: list[int] = []

    def flush():
        if len(run) > 1:
            for j, idx in enumerate(run):
                beam_of[idx] = "begin" if j == 0 else "end" if j == len(run) - 1 else "continue"
        run.clear()
    for k, el in enumerate(elems):
        if el[0] == "n" and el[2] == DIVISIONS // 2 and (not run or (elems[run[-1]][1] // span == el[1] // span
                                                                     and elems[run[-1]][1] + elems[run[-1]][2] == el[1])):
            run.append(k)
        else:
            flush()
            if el[0] == "n" and el[2] == DIVISIONS // 2:
                run.append(k)
    flush()
    out, trip_open = [], [None]
    for k, el in enumerate(elems):
        start, length = el[1], el[2]
        typ, dots, trip = _TYPES[length]
        tup = _tuplet_marks(elems, k, start, trip, trip_open)
        tm = _TM if trip else ""
        dot = "<dot/>" * dots
        if el[0] == "r":
            nots = f"<notations>{tup}</notations>" if tup else ""
            out.append(f"      <note><rest/><duration>{length}</duration>{tail}<type>{typ}</type>{dot}{tm}{st}{nots}</note>")
            continue
        _, _, _, ev, first, last = el
        ties = ("" if first else '<tie type="stop"/>') + ("" if last else '<tie type="start"/>')
        tied = ("" if first else '<tied type="stop"/>') + ("" if last else '<tied type="start"/>')
        beam = f'<beam number="1">{beam_of[k]}</beam>' if k in beam_of else ""
        for j, (step, alter, octave) in enumerate(ev["spell"]):
            nots = tied + (tup if j == 0 else "")
            out.append("      <note>" + ("<chord/>" if j else "")
                       + f"<pitch><step>{step}</step>" + (f"<alter>{alter}</alter>" if alter else "")
                       + f"<octave>{octave}</octave></pitch><duration>{length}</duration>{ties}{tail}"
                       + f"<type>{typ}</type>{dot}{tm}{st}" + (beam if j == 0 else "")
                       + (f"<notations>{nots}</notations>" if nots else "") + "</note>")
    return out


def piano_midi(tl: dict, melody: dict, *, difficulty: str = "easy", transpose: int = 0, lyrics: bool = True) -> bytes:
    """MIDI of the piano score: the melody track an octave up like the right hand, plus a "Piano LH"
    track (channel 2) with the left hand of `difficulty`."""
    lh = [(ev["tick"], ev["len"], p, LH_VELOCITY) for ev in left_hand(tl, difficulty) for p in ev["pitches"]]
    return midi_file(tl, melody, transpose=transpose + rh_octave_shift(melody, transpose), lyrics=lyrics,
                     extra_tracks=[("Piano LH", 0, lh)])


# ======================================================================= MIDI
def _vlq(n: int) -> bytes:
    out = [n & 0x7F]
    n >>= 7
    while n:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    return bytes(reversed(out))


def _meta(kind: int, data: bytes) -> bytes:
    return bytes([0xFF, kind]) + _vlq(len(data)) + data


def _track(events: list[tuple[int, int, bytes]]) -> bytes:
    """events [(tick, order, message)] -> MTrk chunk (stable sort: tick, then order, then given order)."""
    body, last = b"", 0
    for tick, _, msg in sorted(events, key=lambda e: (e[0], e[1])):
        body += _vlq(tick - last) + msg
        last = tick
    body += _vlq(0) + _meta(0x2F, b"")
    return b"MTrk" + struct.pack(">I", len(body)) + body


def preroll(tl: dict) -> tuple[int, float]:
    """(beats, seconds per beat) before the first real beat: whole bars (+ the missing beats of a
    pickup) at about the song's beat length, so MIDI bar lines fall on the song's bars and the first
    beat sounds at its time in the recording."""
    bars = tl["bars"]
    ts = int(tl.get("time_signature", 4) or 4)
    t0 = float(bars[0]["beats"][0])
    off = int(bars[0].get("beat_offset", 0) or 0) if bars[0].get("pickup") else 0
    b = Beats(bars)
    ibi = float(sorted(b.t[1:] - b.t[:-1])[b.n // 2])
    k = max(0, int(round((t0 / ibi - off) / ts)))
    n = k * ts + off
    if n == 0 and t0 > 0.001:
        n = ts
    return n, (t0 / n if n else 0.0)


def midi_file(tl: dict, melody: dict, *, transpose: int = 0, program: int = 0, lyrics: bool = True,
              extra_tracks=(), velocity: int = 90, low_velocity: int = 60) -> bytes:
    """Standard MIDI File, format 1, PPQ 480: track 0 = tempo map (one tempo per real beat after a
    pre-roll) and time signatures; track 1 = the melody (channel 1, `program`, lyric meta events);
    then `extra_tracks` = [(name, program, [(tick, length, pitch, velocity)] in melody ticks)], e.g.
    the piano left hand of M2 (channel 2, 3, ...)."""
    bars = tl["bars"]
    ts = int(tl.get("time_signature", 4) or 4)
    b = Beats(bars)
    n_pre, pre_s = preroll(tl)
    scale = PPQ // TICKS
    conductor = [(0, 0, _meta(0x03, str(tl.get("title") or "KaraStrum")[:60].encode("utf-8"))),
                 (0, 1, _meta(0x58, bytes([ts, 2, 24, 8])))]
    for i in range(n_pre):
        conductor.append((i * PPQ, 2, _meta(0x51, _tempo(pre_s))))
    for j in range(b.n):
        conductor.append(((n_pre + j) * PPQ, 2, _meta(0x51, _tempo(b.t[j + 1] - b.t[j]))))
    cur = ts
    for m in measures(tl):
        if m["implicit"]:
            continue
        if m["time"] != cur:
            conductor.append(((n_pre * TICKS + m["tick0"]) * scale, 1, _meta(0x58, bytes([m["time"], 2, 24, 8]))))
            cur = m["time"]
    tracks = [_track(conductor)]
    mel = [(0, 0, _meta(0x03, b"Melody")), (0, 1, bytes([0xC0, program & 0x7F]))]
    for n in melody.get("notes") or []:
        on = (n_pre * TICKS + n["tick"]) * scale
        off = on + n["len"] * scale
        p = max(0, min(127, n["pitch"] + transpose))
        if lyrics and n.get("text"):
            mel.append((on, 2, _meta(0x05, n["text"].encode("utf-8"))))
        mel.append((on, 3, bytes([0x90, p, low_velocity if n.get("low") else velocity])))
        mel.append((off, 0, bytes([0x80, p, 64])))
    tracks.append(_track(mel))
    for ch, (name, prog, notes) in enumerate(extra_tracks, start=1):
        ev = [(0, 0, _meta(0x03, str(name).encode("utf-8"))), (0, 1, bytes([0xC0 | ch, prog & 0x7F]))]
        for tick, length, pitch, vel in notes:
            on = (n_pre * TICKS + tick) * scale
            ev.append((on, 3, bytes([0x90 | ch, pitch, vel])))
            ev.append((on + length * scale, 0, bytes([0x80 | ch, pitch, 64])))
        tracks.append(_track(ev))
    return b"MThd" + struct.pack(">IHHH", 6, 1, len(tracks), PPQ) + b"".join(tracks)


def _tempo(seconds_per_beat: float) -> bytes:
    us = max(1, min(0xFFFFFF, int(round(seconds_per_beat * 1e6))))
    return us.to_bytes(3, "big")


def read_midi(data: bytes) -> dict:
    """Small SMF reader (tests, R5 checks): {"format", "ppq", "tempos": [(tick, us)], "notes":
    [(track, start s, end s, pitch, velocity)], "lyrics": [(s, text)]}; times from the tempo map."""
    fmt, ntr, ppq = struct.unpack(">HHH", data[8:14])
    pos, tracks = 14, []
    for _ in range(ntr):
        assert data[pos:pos + 4] == b"MTrk"
        ln = struct.unpack(">I", data[pos + 4:pos + 8])[0]
        tracks.append(data[pos + 8:pos + 8 + ln])
        pos += 8 + ln
    tempos, events = [], []
    for ti, tr in enumerate(tracks):
        i, tick, status = 0, 0, None
        while i < len(tr):
            d = 0
            while True:
                c = tr[i]
                i += 1
                d = (d << 7) | (c & 0x7F)
                if not c & 0x80:
                    break
            tick += d
            st = tr[i]
            if st == 0xFF:
                kind = tr[i + 1]
                i += 2
                ln = 0
                while True:
                    c = tr[i]
                    i += 1
                    ln = (ln << 7) | (c & 0x7F)
                    if not c & 0x80:
                        break
                payload = tr[i:i + ln]
                i += ln
                if kind == 0x51:
                    tempos.append((tick, int.from_bytes(payload, "big")))
                elif kind == 0x05:
                    events.append((tick, ti, "lyric", payload.decode("utf-8", "replace")))
                continue
            if st & 0x80:
                status = st
                i += 1
            hi = status & 0xF0
            if hi in (0xC0, 0xD0):
                i += 1
                continue
            a, v = tr[i], tr[i + 1]
            i += 2
            if hi == 0x90 and v > 0:
                events.append((tick, ti, "on", (a, v)))
            elif hi in (0x80, 0x90):
                events.append((tick, ti, "off", (a, 0)))
    tempos.sort()

    def sec(tick):
        s, last_t, us = 0.0, 0, 500000
        for tt, u in tempos:
            if tt >= tick:
                break
            s += (tt - last_t) * us / 1e6 / ppq
            last_t, us = tt, u
        return s + (tick - last_t) * us / 1e6 / ppq

    notes, open_ = [], {}
    lyr = []
    for tick, ti, kind, val in sorted(events, key=lambda e: (e[0], e[2] != "off")):
        if kind == "on":
            open_[(ti, val[0])] = (tick, val[1])
        elif kind == "off" and (ti, val[0]) in open_:
            t0, v = open_.pop((ti, val[0]))
            notes.append((ti, sec(t0), sec(tick), val[0], v))
        elif kind == "lyric":
            lyr.append((sec(tick), val))
    notes.sort(key=lambda n: (n[1], n[0]))
    return {"format": fmt, "ppq": ppq, "tempos": tempos, "notes": notes, "lyrics": lyr}
