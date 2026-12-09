"""Chord-sheet helpers shared by every exporter (standard library only).

- chord names: parse / transpose, a line-for-line port of the JavaScript in player.html and
  show.html (``transposeChord``, ``transposeKey``), so a file exported here names every chord
  exactly like the pages show it;
- ``Voicing`` / ``transform_timeline``: transpose + capo + "shape" (what the hand plays) or
  "actual" (what sounds) applied to a whole timeline;
- ``place_chords``: where every chord change goes in the lyrics - the ``build_mst`` rules,
  returned as data (same structure as show.html ``buildSheet``), so .mst, ChordPro, the printed
  sheet and OpenLyrics all put a chord on the same syllable; optionally with each chord's
  confidence (``chord_conf``, ``CHORD_LOW``) for the printed sheet's "unsure" marks;
- lyric lines and blocks (sections, numbered labels, repeats) for the lyric formats.

The timeline is never modified in place; ``timeline.json`` always stays in the original key.
"""
from __future__ import annotations

import math
import re

# ------------------------------------------------------------------ chord names (port of player.html / show.html)
SHARP = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
FLAT = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]
BASEPC = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
FLAT_KEYS = frozenset(["F", "Bb", "Eb", "Ab", "Db", "Gb", "Dm", "Gm", "Cm", "Fm", "Bbm", "Ebm"])
MAJ_KEYS = ["C", "Db", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
MIN_KEYS = ["Cm", "C#m", "Dm", "Ebm", "Em", "Fm", "F#m", "Gm", "G#m", "Am", "Bbm", "Bm"]
QMAP = {"": "", "maj": "", "major": "", "5": "", "6": "", "add9": "", "add2": "", "aug": "", "+": "",
        "m": "m", "min": "m", "-": "m", "m6": "m", "madd9": "m", "dim": "m", "°": "m", "o": "m", "mmaj7": "m", "dim7": "m",
        "7": "7", "9": "7", "11": "7", "13": "7", "dom7": "7", "maj7": "maj7", "maj9": "maj7", "M7": "maj7", "Δ": "maj7",
        "Δ7": "maj7", "m7": "m7", "min7": "m7", "m9": "m7", "m11": "m7", "m7b5": "m7", "ø": "m7", "hdim7": "m7",
        "sus4": "sus4", "sus": "sus4", "7sus4": "sus4", "sus2": "sus2", "2": "sus2"}
_NO_CHORD_RE = re.compile(r"(N|N\.C\.?|NC|X|-)", re.I)
_ROOT_RE = re.compile(r"([A-Ga-g])([#b♯♭]?)(.*)")  # fullmatch; "." does not cross a newline, like the JS regex


def note_pc(s) -> int | None:
    """Pitch class of a note name ("C#", "Eb", "F♯" ...), None if it is not one."""
    if not s:
        return None
    b = BASEPC.get(s[0].upper())
    if b is None:
        return None
    pc = b
    for ch in s[1:]:
        if ch in ("#", "♯"):
            pc += 1
        elif ch in ("b", "♭"):
            pc -= 1
        else:
            break
    return pc % 12


def simplify_quality(q) -> str:
    """The chord quality as the pages show it: "", m, 7, maj7, m7, sus4 or sus2."""
    q = (q or "").strip()
    if q in QMAP:
        return QMAP[q]
    k = q.lower()
    if k in QMAP:
        return QMAP[k]
    if "sus" in k:
        return "sus2" if "2" in k else "sus4"
    if k.startswith("maj"):
        return "maj7" if re.search(r"7|9|11|13", k) else ""
    if k.startswith("m"):
        return "m7" if re.search(r"7|9|11|13", k) else "m"
    if re.match(r"(7|9|11|13)", k):
        return "7"
    return ""


def parse_chord(name) -> tuple[int, str, int | None] | None:
    """(root pitch class, simplified quality, bass pitch class or None); None = no chord (N, N.C., X ...)."""
    if not name:
        return None
    s = str(name).strip()
    if _NO_CHORD_RE.fullmatch(s):
        return None
    parts = s.split("/")
    rp, bp = parts[0], (parts[1] if len(parts) > 1 else None)
    m = _ROOT_RE.fullmatch(rp)
    if not m:
        return None
    root = note_pc(m.group(1).upper() + m.group(2))
    bass = note_pc(bp.strip()) if bp else None
    if bass == root:
        bass = None
    return root, simplify_quality(m.group(3)), bass


def is_chord(name) -> bool:
    return parse_chord(name) is not None


def chord_name(root: int, q: str, bass: int | None, flats: bool) -> str:
    n = FLAT if flats else SHARP
    return n[root] + q + ("/" + n[bass] if bass is not None else "")


def transpose_key(key, n: int) -> str:
    """Key name n semitones up (normalised spelling: Db, F#, Ebm ...); unknown keys are returned as given."""
    c = parse_chord(key)
    if not c:
        return key or ""
    r = (c[0] + n) % 12
    return MIN_KEYS[r] if c[1] in ("m", "m7") else MAJ_KEYS[r]


def transpose_chord(name, n: int, key) -> str:
    """Chord n semitones up, spelled with flats when the target key is a flat key; "N.C." for no chord."""
    c = parse_chord(name)
    if not c:
        return "N.C."
    root, q, bass = c
    return chord_name((root + n) % 12, q, None if bass is None else (bass + n) % 12, key in FLAT_KEYS)


class Voicing:
    """How the chords of an export are written.

    transpose: semitones relative to the original key (the real pitch, -11..11)
    capo:      fret of the capo (0..11; the pages mark 8 and up as too high)
    mode:      "shape"  - chords as the hand plays them with the capo (default)
               "actual" - chords as they sound
    Same formulas as the pages: actual = transpose(c, t); shape = transpose(c, t - capo).
    With no transpose and no shape change the chord names are kept exactly as analysed.
    """

    def __init__(self, key, transpose: int = 0, capo: int = 0, mode: str = "shape"):
        self.orig_key = key or ""
        self.transpose, self.capo = int(transpose), int(capo)
        self.mode = "actual" if mode == "actual" else "shape"
        self.actual_key = transpose_key(self.orig_key or "C", self.transpose)
        self.shape_key = transpose_key(self.actual_key, -self.capo)

    @property
    def shapes(self) -> bool:
        """Chords are written as capo shapes."""
        return self.capo > 0 and self.mode == "shape"

    @property
    def chords_unchanged(self) -> bool:
        return self.transpose == 0 and not self.shapes

    @property
    def unchanged(self) -> bool:
        """Nothing to do: the timeline is exported exactly as it is."""
        return self.chords_unchanged and self.capo == 0

    @property
    def written_key(self) -> str:
        """The key the written chords are in (the shape key when chords are written as shapes)."""
        return self.shape_key if self.shapes else self.actual_key

    def chord(self, c):
        if self.chords_unchanged or not is_chord(c):
            return c
        if self.shapes:
            return transpose_chord(c, self.transpose - self.capo, self.shape_key)
        return transpose_chord(c, self.transpose, self.actual_key)

    def describe(self) -> str:
        """One line for headers / previews, e.g. "Key G · Capo 2（指型 F）"."""
        if not self.orig_key:
            return f"Capo {self.capo}" if self.capo else ""
        s = f"Key {self.actual_key}"
        if self.transpose:
            s += f"（原調 {self.orig_key}，{'+' if self.transpose > 0 else '−'}{abs(self.transpose)}）"
        if self.capo:
            s += f" · Capo {self.capo}（{'指型' if self.shapes else '實際音；指型'} {self.shape_key}）"
        return s


def transform_timeline(tl: dict, v: Voicing) -> dict:
    """A copy of the timeline with every chord written per ``v``; ``key`` becomes the written key and
    ``capo`` the capo; ``capo_mode`` is "raise" when the chords are capo shapes (build_mst writes
    ``capo-mode: raise``). Unchanged voicing -> the same dict (so exports equal the analysis output)."""
    if v.unchanged:
        return tl

    def m(c):
        if c in (None, "", "N"):
            return c
        if not v.chords_unchanged and not is_chord(c):
            return "N"  # the pages drop chords they cannot read
        return v.chord(c)

    bars = []
    for b in tl.get("bars") or []:
        nb = dict(b)
        if "chord" in nb:
            nb["chord"] = m(nb["chord"])
        if nb.get("chord_changes"):
            nb["chord_changes"] = [dict(ch, chord=m(ch.get("chord"))) for ch in nb["chord_changes"]]
        bars.append(nb)
    out = dict(tl, bars=bars, capo=v.capo)
    out.pop("capo_mode", None)
    if v.shapes:
        out["capo_mode"] = "raise"  # .mst: the chords are capo shapes, MuSheefect raises them by the capo
    if v.orig_key or not v.chords_unchanged:
        out["key"] = v.written_key
    return out


# ------------------------------------------------------------------ chord confidence (docs/architecture.md, A3)
# bars[i].chord_changes[j].conf (0..1) from the builtin chord backend; no conf = certain (old timelines, other
# backends, a bar edited / confirmed in the player). One display level: conf < CHORD_LOW is shown as unsure.
CHORD_LOW = 0.45  # = autostrum.chords.CHORD_LOW (repeated here: this module is standard library only)


def chord_conf(ch) -> float | None:
    """Confidence of one chord change (0..1); None when it has none or an unusable value (= certain)."""
    v = ch.get("conf") if isinstance(ch, dict) else None
    if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1:
        return float(v)
    return None


def is_unsure(conf) -> bool:
    """A chord shown as unsure (grey + dotted underline on the printed sheet)."""
    return conf is not None and conf < CHORD_LOW


def has_chord_confidence(tl) -> bool:
    """The timeline has chord confidence at all (some chord change with a usable conf)."""
    bars = tl.get("bars") if isinstance(tl, dict) else None
    for b in bars if isinstance(bars, list) else []:
        chs = b.get("chord_changes") if isinstance(b, dict) else None
        if isinstance(chs, list) and any(chord_conf(ch) is not None for ch in chs):
            return True
    return False


# ------------------------------------------------------------------ chord placement (the build_mst rules)
def chord_events(bars, with_conf: bool = False):
    """(time, chord) at every chord change (consecutive duplicates removed, N dropped).

    with_conf: (time, chord, conf) - conf = the lowest confidence of the chord changes the event
    stands for (a chord held over several bars is one event), None when none of them has one.
    Same rule as show.html ``chordEvents``."""
    ev, last = [], None
    for bar in bars:
        for ch in bar.get("chord_changes") or [{"at_beat": 0, "chord": bar.get("chord", "N")}]:
            ab = min(int(ch.get("at_beat", 0)), len(bar["beats"]) - 1)
            t = bar["beats"][ab]
            c = ch["chord"]
            if c in ("N", "", None):
                last = None
                continue
            f = chord_conf(ch) if with_conf else None
            if c != last:
                ev.append([t, c, f])
                last = c
            elif f is not None:
                ev[-1][2] = f if ev[-1][2] is None else min(ev[-1][2], f)
    return [(t, c, f) for t, c, f in ev] if with_conf else [(t, c) for t, c, _ in ev]


def place_chords(tl: dict, with_conf: bool = False) -> dict:
    """Where every chord change goes, as data (Python twin of show.html ``buildSheet``).

    Returns {"lines": [lyric lines with words], "groups": [...]}; groups follow the song and
    mirror exactly where build_mst writes a heading:

      {"kind": "inst", "label": "Intro" | "Interlude 2" | "Outro", "mst": "Intro"|"Interlude"|"Outro",
       "chords": [(chord, time), ...]}                      chord-only line(s)
      {"kind": "lyr", "name": section or None, "header": bool (a [Section] heading starts here),
       "label": numbered run label ("Verse", "Verse 2") or "",
       "rows": [{"li", "text", "uncertain", "start", "end",
                 "tokens": [{"text", "start", "end", "uncertain", "chords": [(chord, time)]}],
                 "tail": [(chord, time)]}]}                 one row per sung line

    A chord in ``tokens[j]["chords"]`` is played on token j; ``tail`` chords come after the
    last word. Every chord event of ``chord_events`` appears exactly once.
    with_conf: every chord is (chord, time, conf) instead (conf as in ``chord_events(with_conf=True)``).
    """
    ts = tl.get("time_signature", 4)
    beat = 60.0 / max(30.0, float(tl.get("tempo", 90)))
    tol = 0.6 * beat
    bar_len = beat * ts
    lines = [l for l in tl["lyrics"] if l["words"]]
    events = chord_events(tl["bars"], with_conf=True)
    inline = [[] for _ in lines]  # per line: (token index | len(words) = after the line, chord, time, conf)
    pre = [[] for _ in lines]     # chord-only line printed before line i (Intro / Interlude)
    post = []                     # chord-only line after the last line (Outro)
    gaps = {}                     # gap index g (= index of the following line) -> events

    def item(c, t, f):
        return (c, t, f) if with_conf else (c, t)

    for t, c, f in events:
        i = next((k for k, l in enumerate(lines)
                  if l["words"][0]["start"] - tol <= t <= l["words"][-1]["end"] + tol), None)
        if i is not None:  # inside a sung line: before the first word starting at/after it
            w = lines[i]["words"]
            k = next((j for j, x in enumerate(w) if x["start"] >= t - tol), len(w))
            inline[i].append((k, c, t, f))
            continue
        g = next((k for k, l in enumerate(lines) if l["words"][0]["start"] > t), len(lines))
        gaps.setdefault(g, []).append((t, c, f))
    for g, evs in gaps.items():
        ns = lines[g]["words"][0]["start"] if g < len(lines) else None
        pe = lines[g - 1]["words"][-1]["end"] if g > 0 else None
        has_start = any(x[0] == 0 for x in inline[g]) if g < len(lines) else True
        if ns is not None and not has_start and ns - evs[-1][0] <= bar_len + tol:
            t, c, f = evs[-1]
            inline[g].insert(0, (0, c, t, f))  # the chord still sounding when the line starts
            evs = evs[:-1]
        for t, c, f in evs:
            if pe is not None and t - pe <= bar_len:
                inline[g - 1].append((len(lines[g - 1]["words"]), c, t, f))
            elif g < len(lines):
                pre[g].append(item(c, t, f))
            else:
                post.append(item(c, t, f))

    # display labels: numbered runs of the same section name (like export.compute_sections)
    run_label, seen, prev = [], {}, object()
    for ln in lines:
        n = ln.get("section") or "Song"
        if n != prev:
            seen[n] = seen.get(n, 0) + 1
            prev = n
        run_label.append(n if seen[n] == 1 else f"{n} {seen[n]}")

    groups, section, cur, n_inter = [], None, None, 0
    for i, ln in enumerate(lines):
        if pre[i]:
            if i == 0:
                label = "Intro"
            else:
                n_inter += 1
                label = "Interlude" if n_inter == 1 else f"Interlude {n_inter}"
            groups.append({"kind": "inst", "label": label, "mst": "Intro" if i == 0 else "Interlude", "chords": pre[i]})
            section, cur = None, None
        sec = ln.get("section") or None
        header = bool(sec) and sec != section
        if header or cur is None:
            cur = {"kind": "lyr", "name": sec, "header": header, "label": run_label[i] if sec else "", "rows": []}
            groups.append(cur)
            if header:
                section = sec
        ins = {}
        for k, c, t, f in inline[i]:
            ins.setdefault(k, []).append(item(c, t, f))
        w = ln["words"]
        cur["rows"].append({
            "li": i, "uncertain": bool(ln.get("uncertain")), "text": "".join(x["text"] for x in w),
            "tokens": [{"text": x["text"], "start": x["start"], "end": x["end"], "uncertain": bool(x.get("uncertain")),
                        "chords": ins.get(j, [])} for j, x in enumerate(w)],
            "tail": ins.get(len(w), []), "start": w[0]["start"], "end": w[-1]["end"]})
    if post:
        groups.append({"kind": "inst", "label": "Outro" if lines else "Chords", "mst": "Outro", "chords": post})
    return {"lines": lines, "groups": groups}


def chord_rows(chords, per_row: int = 8) -> list[list]:
    """A chord-only group split into rows of ``per_row`` chords (the chord-only line layout of the
    printed sheet and ChordPro; the .mst writes chord-only groups as bar lines, see ``mst_body``)."""
    return [chords[k:k + per_row] for k in range(0, len(chords), per_row)]


# ------------------------------------------------------------------ .mst v2 (MuSheefect) text
# build_mst writes these lines; player.html / show.html ``mstText`` are line-for-line ports (the e2e tests compare).
# What MuSheefect's parser would otherwise misread (docs/export.md, ".mst 格式"):
#   ` #` starts a comment, `|` makes a melody line, `[x]` alone on a line is a section heading,
#   a lyric line without any [chord] is a text line, `w:` / `tab:` ... at the start is another line type.
MST_BARS_PER_LINE = 4
_MST_STRUM_RE = re.compile(r"[DUBX-]+")
_MST_KEYWORD_RE = re.compile(r"^(\s*[A-Za-z_][\w-]*\s*):")
_MST_ALONE_RE = re.compile(r"\s*\[[^\[\]]*\]\s*")


def js_round(x) -> int:
    """Math.round of the pages (halves go up; Python's round() goes to even)."""
    return int(math.floor(float(x) + 0.5))


def mst_safe(text) -> str:
    """Lyric text MuSheefect reads back as lyric text: no [ ], `|` -> full width, ` #` -> full width."""
    s = str(text if text is not None else "").replace("[", "").replace("]", "").replace("|", "｜")
    return re.sub(r"(^|\s)#", "\\1＃", s)


def mst_line(text) -> str:
    """A header value / section name on one line (CR / LF -> space, ` #` would cut it as a comment)."""
    return re.sub(r"(^|\s)#", "\\1＃", re.sub(r"[\r\n]+", " ", str(text if text is not None else "")))


def mst_name(name) -> str:
    """A section name MuSheefect reads back as the same name: no [ ] |, no ` @key=` attributes, no ` x2` repeat."""
    s = mst_line(mst_safe(name)).replace("@", "＠").strip()
    s = re.sub(r"(\s)[xX×](\s*[0-9]+)$", "\\1ｘ\\2", s)
    return s or "Song"


def _mst_row(s: str) -> str:
    """A lyric row that MuSheefect reads as a chord-lyric line."""
    if _MST_ALONE_RE.fullmatch(s):  # one [chord] and no text would be a section heading
        return "| " + s.strip() + " |"
    s = _MST_KEYWORD_RE.sub("\\1：", s, count=1)  # `w:`, `tab:`, `strum:` ... (or a header key before the first section)
    return re.sub(r"^(\s*)>>", "\\1＞＞", s)


def _mst_chord(c) -> str:
    return "N.C." if c in (None, "", "N") else str(c)


def beat_chords(bars) -> list[list]:
    """The chord sounding on every beat of every bar ("N" = none), carried over bar lines; the same
    changes and clamping as ``chord_events``."""
    out, cur = [], "N"
    for bar in bars:
        n = len(bar["beats"])
        at = {}
        for ch in bar.get("chord_changes") or [{"at_beat": 0, "chord": bar.get("chord", "N")}]:
            at.setdefault(min(int(ch.get("at_beat", 0)), n - 1), []).append(ch["chord"])
        row = []
        for k in range(n):
            for c in at.get(k, []):
                cur = "N" if c in (None, "", "N") else c
            row.append(cur)
        out.append(row)
    return out


def _bar_cell(seq) -> str:
    """One bar as chord slots of equal length (MuSheefect splits a chord-only bar evenly): the fewest slots
    that still put every change on its beat, e.g. "[C]", "[C] [G]", "[C] [C] [C] [G]"."""
    n = len(seq)
    for d in range(1, n + 1):
        if n % d:
            continue
        part = n // d
        if all(seq[i] == seq[i - i % part] for i in range(n)):
            return " ".join(f"[{_mst_chord(seq[j * part])}]" for j in range(d))
    return " ".join(f"[{_mst_chord(c)}]" for c in seq)  # (not reached: d = n always fits)


def mst_bar_rows(chords, bars, grid=None, lead_nc=False) -> list[str]:
    """A chord-only group as bar lines ``| [C] | [G] [D] |`` from the bars it spans (``MST_BARS_PER_LINE``
    bars per line). The first bar starts with what was sounding before the group, the last one holds the
    group's last chord to its end (later changes belong to the next lyric line), so every chord event is
    written once. ``lead_nc``: a "no chord" came after the last chord written, which is also the group's first
    chord; it is written before it (in the first bar, or as a bar of its own)."""
    grid = grid if grid is not None else beat_chords(bars)
    t0, t1 = chords[0][1], chords[-1][1]
    pos0 = pos1 = None
    for bi, bar in enumerate(bars):
        for k, t in enumerate(bar["beats"]):
            if pos0 is None and t == t0:
                pos0 = (bi, k)
            if pos1 is None and t == t1:
                pos1 = (bi, k)
    if pos0 is None or pos1 is None or pos1 < pos0:  # not from these bars: one bar per chord
        cells = [f"[{_mst_chord(c)}]" for c, _ in chords]
        if lead_nc:
            cells.insert(0, "[N.C.]")
    else:
        cells = []
        for bi in range(pos0[0], pos1[0] + 1):
            raw = grid[bi]
            seq = list(raw)
            if bi == pos0[0]:
                for k in range(pos0[1]):
                    seq[k] = "N" if lead_nc else raw[pos0[1] - 1]
            if bi == pos1[0]:
                for k in range(pos1[1] + 1, len(seq)):
                    seq[k] = seq[k - 1]
            cells.append(_bar_cell(seq))
        if lead_nc and pos0[1] == 0:
            cells.insert(0, "[N.C.]")
    return ["| " + " | ".join(cells[k:k + MST_BARS_PER_LINE]) + " |" for k in range(0, len(cells), MST_BARS_PER_LINE)]


def _section_strum(sec) -> str | None:
    """The pattern a timeline section plays when it is not the song default (strum_user > strum auto)."""
    u = sec.get("strum_user")
    if isinstance(u, str):
        u = {"pattern": u}
    if isinstance(u, dict) and u.get("pattern"):
        return str(u["pattern"])
    st = sec.get("strum")
    if isinstance(st, dict) and st.get("source") == "auto":
        return str(st.get("pattern") or "")
    return None


def _num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _sec_ok(s) -> bool:
    return isinstance(s, dict) and _num(s.get("start")) and _num(s.get("end"))


def group_section(tl: dict, g: dict):
    """The timeline section (``tl["sections"]``) a sheet group belongs to, or None (same rule as the
    pattern shown next to a heading on show.html: a group starting just before its section belongs to it)."""
    secs = tl.get("sections") if isinstance(tl.get("sections"), list) else []
    t = g["chords"][0][1] if g["kind"] == "inst" else g["rows"][0]["start"]
    i = next((k for k, s in enumerate(secs) if _sec_ok(s) and s["start"] <= t < s["end"]), -1)
    if i < 0:
        return None
    name = g["mst"] if g["kind"] == "inst" else g["name"]
    ts = max(1, js_round(float(tl.get("time_signature") or 4)))
    bar = 60.0 / max(30.0, float(tl.get("tempo") if tl.get("tempo") is not None else 90)) * ts
    if name is not None and secs[i].get("name") != name:
        if i + 1 < len(secs) and _sec_ok(secs[i + 1]) and secs[i + 1].get("name") == name and secs[i + 1]["start"] - t <= bar:
            i += 1
        elif i > 0 and _sec_ok(secs[i - 1]) and secs[i - 1].get("name") == name and t - secs[i]["start"] <= bar:
            i -= 1
    return secs[i]


def section_tempo(bars, sec) -> int | None:
    """Median bar tempo of a timeline section (pickup bars left out), rounded like the pages."""
    bpms = sorted(b["bpm"] for b in bars if _num(b.get("bpm")) and not b.get("pickup") and _num(b.get("start"))
                  and sec["start"] <= b["start"] < sec["end"])
    return js_round(bpms[len(bpms) // 2]) if bpms else None


def mst_time(tl: dict) -> str:
    """``time:`` value: ``time_signature`` counts quarter-note beats (analyze.py), so N/4; missing or not a
    number -> 4/4 (the old exporter wrote "None/4")."""
    ts = tl.get("time_signature")
    return f"{js_round(ts)}/4" if _num(ts) and ts >= 1 else "4/4"


def mst_header(tl: dict, strum: str) -> list[str]:
    """Header lines (+ the blank line): mst: 2, title, key, time, tempo, capo [, capo-mode: raise], strum
    [, swing] [, id] [, source]. ``capo-mode: raise`` only when the chords are capo shapes
    (``transform_timeline`` sets ``capo_mode``); otherwise the chords are the sounding pitch."""
    capo = tl.get("capo")
    capo = 0 if capo is None else capo
    head = ["mst: 2", f"title: {mst_line(tl.get('title') or '')}", f"key: {mst_line(tl.get('key') or '')}",
            f"time: {mst_time(tl)}", f"tempo: {js_round(tl.get('tempo') or 90)}", f"capo: {capo}"]
    if tl.get("capo_mode") == "raise" and _num(capo) and capo > 0:
        head.append("capo-mode: raise")
    head.append(f"strum: {mst_line(strum)}")
    sa = tl.get("strum_analysis")
    sw = sa.get("swing") if isinstance(sa, dict) else None
    if _num(sw):
        sw = min(max(float(sw), 0.5), 0.75)  # the range the pages keep (player.html normalises strum_analysis)
        if sw != 0.5:
            head.append(f"swing: {sw!r}")
    for k in ("id", "source"):
        v = tl.get(k)
        if isinstance(v, str) and v.strip():
            head.append(f"{k}: {mst_line(v.strip())}")
    return head + [""]


def mst_body(groups, tl: dict | None = None, strum: str | None = None) -> list[str]:
    """The .mst body lines of ``place_chords(tl)["groups"]`` (build_mst format, MuSheefect v2):

    - every group is a section with a unique name: the section name as it is, numbered when it comes
      again ("Chorus", "Chorus 2"; "Verse 1", "Verse 1 (2)"); Intro / Interlude 2 / Outro for chord-only
      groups; "Song" for lines without a section; ``@strum=`` / ``@tempo=`` when the section differs
      from the header (tl given);
    - chord-only groups (Intro / Interlude / Outro) are bar lines from ``tl["bars"]``;
    - a lyric row without a chord starts with the sounding chord as an optional chord ``[(G)]``
      (``[(N.C.)]`` when nothing sounds), so MuSheefect keeps it a chord-lyric line;
    - lyric text goes through ``mst_safe``. The song is written out in full (no ``>>`` / ``xN``).
    """
    tl = tl or {}
    bars = tl.get("bars") or []
    grid = beat_chords(bars)
    flat = [(t, c) for bar, row in zip(bars, grid) for t, c in zip(bar["beats"], row)]
    head_strum = strum if strum is not None else tl.get("strum", "D-DU-UDU")
    head_tempo = js_round(tl.get("tempo") or 90)
    ts = tl.get("time_signature") or 4
    used, body = set(), []
    last_c, last_t = None, None  # the last chord written so far (an optional [(X)] too) and the time of the last real one

    def unique(name):
        """"Verse", then "Verse 2", "Verse 3" ("Verse 1", "Verse 1 (2)": a number after a number would read as one)."""
        k, out = 2, name
        while out in used:
            out = f"{name} ({k})" if re.search(r"[0-9]$", name) else f"{name} {k}"
            k += 1
        return out

    def sounding(t):
        cur = "N"
        for bt, c in flat:
            if bt > t:
                break
            cur = c
        return cur

    def nc_gap(c, t) -> bool:
        """The same chord again after a "no chord" since the last one written (chord_events counts it twice)."""
        return c == last_c and any(bc == "N" and bt < t and (last_t is None or bt > last_t) for bt, bc in flat)

    def put(c, t) -> str:
        nonlocal last_c, last_t
        out = ("[N.C.]" if nc_gap(c, t) else "") + f"[{c}]"
        last_c, last_t = c, t
        return out

    for g in groups:
        name = unique(mst_name(g["label"] if g["kind"] == "inst" else g["name"]))
        used.add(name)
        attrs = ""
        sec = group_section(tl, g) if tl else None
        if sec is not None:
            p = _section_strum(sec)
            if p and p != head_strum and _MST_STRUM_RE.fullmatch(p) and len(p) in (2 * ts, 4 * ts):
                attrs += f" @strum={p}"
            st = section_tempo(bars, sec)
            if st is not None and abs(st - head_tempo) * 20 >= head_tempo:
                attrs += f" @tempo={st}"
        if body:
            body.append("")
        body.append(f"[{name}{attrs}]")
        if g["kind"] == "inst":
            body += mst_bar_rows(g["chords"], bars, grid, nc_gap(*g["chords"][0]))
            last_c, last_t = g["chords"][-1]
            continue
        for r in g["rows"]:
            s, has = "", False
            for tk in r["tokens"]:
                for c, t in tk["chords"]:
                    s += put(c, t)
                    has = True
                s += mst_safe(tk["text"])
            if r["tail"]:
                s += " " + "".join(put(c, t) for c, t in r["tail"])
                has = True
            if not has:  # what sounds here: the last chord written (or a later "no chord")
                last_c = sounding(r["start"] if last_t is None else max(r["start"], last_t))
                s = f"[({_mst_chord(last_c)})]" + s
            body.append(_mst_row(s))
    return body


# ------------------------------------------------------------------ lyric lines and blocks
SECTION_RE = re.compile(r"^\s*[\[【]\s*([^\]】]+?)\s*[\]】]\s*$")  # same as autostrum.align


def lyric_lines_from_timeline(tl: dict) -> list[dict]:
    """Sung lines in order: [{"text", "section", "start", "end"}] (start/end None if the line has no words)."""
    out = []
    for ln in tl.get("lyrics") or []:
        w = ln.get("words") or []
        text = ln.get("line") if isinstance(ln.get("line"), str) else "".join(str(x.get("text", "")) for x in w)
        if not text.strip():
            continue
        out.append({"text": text.strip(), "section": ln.get("section") or None,
                    "start": w[0]["start"] if w else None, "end": w[-1]["end"] if w else None})
    return out


def lyric_lines_from_text(text: str) -> list[dict]:
    """Lines of a lyrics.txt (``[Verse]`` / ``【副歌】`` lines name the section of the lines below)."""
    out, section = [], None
    for raw in (text or "").splitlines():
        s = raw.strip()
        if not s:
            continue
        m = SECTION_RE.match(s)
        if m:
            section = m.group(1).strip() or None
            continue
        out.append({"text": s, "section": section, "start": None, "end": None})
    return out


_KINDS = [("p", re.compile(r"\bpre[\s_-]*chorus|前副歌|導歌|导歌|预副歌", re.I)),
          ("c", re.compile(r"chorus|refrain|副歌", re.I)),
          ("b", re.compile(r"bridge|橋段|桥段", re.I)),
          ("i", re.compile(r"\bintro\b|前奏|引子", re.I)),
          ("e", re.compile(r"\b(outro|ending|end|coda|tag)\b|尾奏|結尾|结尾|尾聲|尾声", re.I)),
          ("v", re.compile(r"verse|主歌|^v\d*$", re.I))]


def section_kind(name) -> str:
    """OpenLyrics-style letter of a section name: v(erse) c(horus) p(re-chorus) b(ridge) i(ntro) e(nding) o(ther)."""
    s = str(name or "").strip()
    if not s:
        return "v"
    for k, rx in _KINDS:
        if rx.search(s):
            return k
    return "o"


def lyric_blocks(lines: list[dict]) -> list[dict]:
    """Group consecutive lines of the same section into blocks (the sung order, repeats included).

    Each block: {"name": section or None, "label": "Chorus" | "Verse 2" | "", "id": "v1" | "c1" ...,
    "kind": "v"/"c"/..., "lines": [text, ...], "start", "end", "repeat": bool}.
    Blocks with the same name and the same lines share label and id (a repeated chorus is
    "Chorus" both times, ``repeat`` True the second time); a name with several different
    contents is numbered ("Verse 1", "Verse 2"). Lines without any section form unnamed blocks.
    """
    blocks = []
    for ln in lines:
        if not blocks or blocks[-1]["name"] != ln["section"]:
            blocks.append({"name": ln["section"], "lines": [], "start": ln.get("start"), "end": ln.get("end")})
        b = blocks[-1]
        b["lines"].append(ln["text"])
        if ln.get("end") is not None:
            b["end"] = ln["end"]
        if b["start"] is None:
            b["start"] = ln.get("start")
    by_name, ids, seen = {}, {}, set()
    for b in blocks:
        content = (b["name"], tuple(b["lines"]))
        lst = by_name.setdefault(b["name"], [])
        if content[1] not in lst:
            lst.append(content[1])
        b["n"] = lst.index(content[1]) + 1
        b["kind"] = section_kind(b["name"])
        if content not in ids:
            ids[content] = f"{b['kind']}{sum(1 for k in ids if section_kind(k[0]) == b['kind']) + 1}"
        b["id"] = ids[content]
        b["repeat"] = content in seen
        seen.add(content)
    for b in blocks:
        name = b.pop("name")
        n = b.pop("n")
        b["name"] = name
        b["label"] = "" if not name else name if len(by_name[name]) == 1 else f"{name} {n}"
    return blocks
