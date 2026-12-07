"""Scores from a melody (autostrum/melody.py): MusicXML 4.0 (partwise) and Standard MIDI File format 1.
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
    piano_score / left_hand            the piano score of M2 (left hand from the chords, three
                                       difficulties): interface only for now.

`tl` gives bars, key, time signature, tempo, chords, title: pass the timeline the export uses (with
the export's transposition already applied to the chords and the key, exporters.chord_timeline) and
the same number of semitones as `transpose`, which moves the melody.
"""
from __future__ import annotations

import re
import struct
from xml.sax.saxutils import escape

from .chordutil import parse_chord
from .melody import TICKS, Beats

DIVISIONS = TICKS                      # MusicXML divisions per quarter note = melody ticks per beat
LOW_COLOR = "#6B6B6B"                  # low-confidence notes (print colour of uncertain chords, 2.2)
PPQ = 480                              # MIDI ticks per quarter note
DIFFICULTIES = ("easy", "standard", "broken")   # piano left hand (M2)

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
               transpose: int = 0, low_color: str | None = LOW_COLOR, part_name: str = "Melody") -> str:
    """MusicXML 4.0 (partwise) lead sheet of the melody over the timeline's bars (module doc)."""
    ms = measures(tl)
    if not ms:
        raise ValueError("timeline has no bars")
    fifths, mode = key_fifths(tl.get("key"))
    flats = fifths < 0
    notes = sorted(melody.get("notes") or [], key=lambda n: n["tick"])
    pitches = sorted(n["pitch"] + transpose for n in notes)
    low_voice = bool(pitches) and pitches[len(pitches) // 2] < 60
    harm = _chord_changes(tl) if chords else {}
    sections = _section_starts(tl)

    # every note cut into notated pieces, measure by measure
    words: dict[tuple, list[int]] = {}
    for i, n in enumerate(notes):
        words.setdefault((n["li"], n["wi"]), []).append(i)
    pieces = {m["bar"]: [] for m in ms}  # bar -> [(start, len, note index | None, first piece, last piece)]
    bar_ix = {m["bar"]: m for m in ms}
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

    out = ['<?xml version="1.0" encoding="UTF-8" standalone="no"?>',
           '<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" '
           '"http://www.musicxml.org/dtds/partwise.dtd">',
           '<score-partwise version="4.0">',
           f'  <work><work-title>{escape(str(title or tl.get("title") or ""))}</work-title></work>',
           '  <identification><encoding><software>AutoStrum</software></encoding></identification>',
           '  <part-list><score-part id="P1">'
           f'<part-name>{escape(part_name)}</part-name></score-part></part-list>',
           '  <part id="P1">']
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
        if mi == 0:
            attrs.append("<clef><sign>G</sign><line>2</line>"
                         + ("<clef-octave-change>-1</clef-octave-change>" if low_voice else "") + "</clef>")
        imp = ' implicit="yes"' if m["implicit"] else ""
        out.append(f'    <measure number="{m["number"]}"{imp}>')
        if attrs:
            out.append("      <attributes>" + "".join(attrs) + "</attributes>")
        if m["bar"] in sections:
            out.append('      <direction placement="above"><direction-type><rehearsal>'
                       f'{escape(sections[m["bar"]])}</rehearsal></direction-type></direction>')
        if mi == 0 and tempo:
            bpm = int(round(float(tempo)))
            out.append('      <direction placement="above"><direction-type><metronome><beat-unit>quarter</beat-unit>'
                       f'<per-minute>{bpm}</per-minute></metronome></direction-type><sound tempo="{bpm}"/></direction>')
        ch = list(harm.get(m["bar"], []))
        cuts = sorted({p for p, _ in ch})
        # the measure's elements in time order: note pieces, rests in the gaps (cut at chord changes)
        items = sorted(pieces[m["bar"]])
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
        trip_open = None
        for k, el in enumerate(elems):
            start, length = el[1], el[2]
            for p, lab in [c for c in ch if start <= c[0] < start + length]:
                out.append("      " + _harmony_xml(lab, p - start))
                ch.remove((p, lab))
            if whole_rest:
                out.append(f'      <note><rest measure="yes"/><duration>{L}</duration><voice>1</voice></note>')
                break
            typ, dots, trip = _TYPES[length]
            tup = ""
            if trip:
                beat = start // DIVISIONS
                nxt = elems[k + 1] if k + 1 < len(elems) else None
                if trip_open != beat:
                    tup += '<tuplet type="start" bracket="yes"/>'
                    trip_open = beat
                if nxt is None or not _TYPES[nxt[2]][2] or nxt[1] // DIVISIONS != beat:
                    tup += '<tuplet type="stop"/>'
                    trip_open = None
            tm = "<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification>" \
                if trip else ""
            dot = "<dot/>" * dots
            if el[0] == "r":
                nots = f"<notations>{tup}</notations>" if tup else ""
                out.append(f"      <note><rest/><duration>{length}</duration><voice>1</voice><type>{typ}</type>"
                           f"{dot}{tm}{nots}</note>")
                continue
            _, _, _, ni, first, last = el
            n = notes[ni]
            step, alter, octave = _spell(n["pitch"] + transpose, flats)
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
                       + (f'<notehead color="{color}">normal</notehead>' if color else "")
                       + (f"<notations>{nots}</notations>" if nots else "") + lyr + "</note>")
        if mi == len(ms) - 1:
            out.append('      <barline location="right"><bar-style>light-heavy</bar-style></barline>')
        out.append("    </measure>")
    out += ["  </part>", "</score-partwise>", ""]
    return "\n".join(out)


def _rests(a: int, b: int, cuts) -> list[tuple]:
    out, pts = [], [a] + [c for c in cuts if a < c < b] + [b]
    for x, y in zip(pts, pts[1:]):
        out += [("r", ps, pl) for ps, pl in split_durations(x, y)]
    return out


def _harmony_xml(label: str, offset: int) -> str:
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
def left_hand(tl: dict, difficulty: str = "easy") -> list[dict]:
    """Left-hand notes from the timeline's chords (M2: easy = roots, standard = root + triad, broken =
    1-5-8-5 eighths). Interface only: not written yet."""
    if difficulty not in DIFFICULTIES:
        raise ValueError(f"difficulty must be one of {DIFFICULTIES}")
    raise NotImplementedError("piano left hand: round 3 M2 (feat/melody-export)")


def piano_score(tl: dict, melody: dict, *, difficulty: str = "easy", **kw) -> str:
    """Two-staff piano score (right hand = melody, left hand = left_hand()). M2; interface only."""
    left_hand(tl, difficulty)
    raise NotImplementedError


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
    conductor = [(0, 0, _meta(0x03, str(tl.get("title") or "AutoStrum")[:60].encode("utf-8"))),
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
