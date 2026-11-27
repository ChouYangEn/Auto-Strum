"""Chord-name parsing, vocabulary simplification, spelling and key estimation."""
from __future__ import annotations

import re
from typing import Optional, Tuple

import numpy as np

NOTE_SHARP = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
NOTE_FLAT = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]
_BASE_PC = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}

# Allowed vocabulary (spec): maj / min / 7 / maj7 / m7 / sus4 / sus2 (+ slash bass)
QUALITIES = {
    "": (0, 4, 7),
    "m": (0, 3, 7),
    "7": (0, 4, 7, 10),
    "maj7": (0, 4, 7, 11),
    "m7": (0, 3, 7, 10),
    "sus4": (0, 5, 7),
    "sus2": (0, 2, 7),
}

_QUALITY_MAP = {
    "": "", "maj": "", "major": "", "5": "", "6": "", "maj6": "", "69": "", "6/9": "",
    "add9": "", "add2": "", "add4": "", "aug": "", "+": "", "1": "",
    "m": "m", "min": "m", "minor": "m", "-": "m", "m6": "m", "min6": "m", "madd9": "m",
    "minadd9": "m", "dim": "m", "°": "m", "o": "m", "mmaj7": "m", "minmaj7": "m",
    "m(maj7)": "m", "mm7": "m", "dim7": "m", "°7": "m", "o7": "m", "min(9)": "m",
    "7": "7", "dom7": "7", "9": "7", "11": "7", "13": "7", "7b9": "7", "7#9": "7",
    "7#5": "7", "7b5": "7", "aug7": "7", "+7": "7", "7#11": "7", "7b13": "7", "7(b9)": "7",
    "maj7": "maj7", "maj9": "maj7", "maj11": "maj7", "maj13": "maj7", "ma7": "maj7",
    "j7": "maj7", "maj7#11": "maj7", "Δ": "maj7", "Δ7": "maj7",
    "m7": "m7", "min7": "m7", "m9": "m7", "min9": "m7", "m11": "m7", "min11": "m7",
    "m13": "m7", "min13": "m7", "hdim7": "m7", "hdim": "m7", "m7b5": "m7", "ø": "m7", "ø7": "m7",
    "sus4": "sus4", "sus": "sus4", "7sus4": "sus4", "7sus": "sus4", "9sus4": "sus4",
    "sus4(b7)": "sus4", "sus4(b7,9)": "sus4",
    "sus2": "sus2", "2": "sus2", "sus9": "sus2", "7sus2": "sus2",
}

# scale degree -> semitone (for Harte-style "/3", "/b7" bass intervals)
_DEGREE = {1: 0, 2: 2, 3: 4, 4: 5, 5: 7, 6: 9, 7: 11, 9: 2, 11: 5, 13: 9}

FLAT_KEYS = {"F", "Bb", "Eb", "Ab", "Db", "Gb", "Dm", "Gm", "Cm", "Fm", "Bbm", "Ebm"}


def note_pc(name: str) -> Optional[int]:
    name = name.strip()
    if not name or name[0].upper() not in _BASE_PC:
        return None
    pc = _BASE_PC[name[0].upper()]
    for ch in name[1:]:
        if ch in "#♯":
            pc += 1
        elif ch in "b♭":
            pc -= 1
        else:
            break
    return pc % 12


def simplify_quality(q: str) -> str:
    q = q.strip().replace(" ", "")
    if q in ("M", "M7", "M9", "M13", "Maj7", "Maj9"):
        return "maj7" if q != "M" else ""
    key = q.lower()
    if key in _QUALITY_MAP:
        return _QUALITY_MAP[key]
    key2 = key.replace("(", "").replace(")", "")
    if key2 in _QUALITY_MAP:
        return _QUALITY_MAP[key2]
    if key.startswith("sus"):
        return "sus2" if "2" in key[:4] else "sus4"
    if "sus" in key:
        return "sus4"
    if key.startswith("maj") or key.startswith("ma"):
        return "maj7" if re.search(r"7|9|11|13", key) else ""
    if key.startswith("min") or key.startswith("m") or key.startswith("-"):
        return "m7" if re.search(r"7|9|11|13", key) and "maj" not in key else "m"
    if key.startswith("dim") or key.startswith("o"):
        return "m"
    if re.match(r"^(7|9|11|13)", key):
        return "7"
    return ""


def parse_chord(label: str) -> Optional[Tuple[int, str, Optional[int]]]:
    """Parse any common chord label (Chordino 'Bm7', Harte 'B:min7/b3', 'D/F#').

    Returns (root_pc, simplified_quality, bass_pc_or_None) or None for no-chord.
    """
    if label is None:
        return None
    s = str(label).strip()
    if not s or s.upper() in ("N", "X", "NC", "N.C.", "N.C"):
        return None
    bass_pc = None
    root_part, _, bass_part = s.partition("/")
    if ":" in root_part:  # Harte syntax
        r, _, q = root_part.partition(":")
    else:
        m = re.match(r"^([A-Ga-g])([#b♯♭]?)(.*)$", root_part)
        if not m:
            return None
        r, q = m.group(1).upper() + m.group(2), m.group(3)
    root = note_pc(r)
    if root is None:
        return None
    quality = simplify_quality(q)
    if bass_part:
        bp = bass_part.strip()
        m = re.match(r"^([b#]*)(\d+)$", bp)
        if m:  # interval form
            deg = int(m.group(2))
            semis = _DEGREE.get(deg, 0) + m.group(1).count("#") - m.group(1).count("b")
            bass_pc = (root + semis) % 12
        else:
            bass_pc = note_pc(bp)
        if bass_pc == root:
            bass_pc = None
    return root, quality, bass_pc


def chord_name(root: int, quality: str, bass: Optional[int] = None, flats: bool = False) -> str:
    names = NOTE_FLAT if flats else NOTE_SHARP
    s = names[root % 12] + quality
    if bass is not None and bass % 12 != root % 12:
        s += "/" + names[bass % 12]
    return s


def normalize_label(label: str, flats: bool = False) -> str:
    p = parse_chord(label)
    if p is None:
        return "N"
    return chord_name(*p, flats=flats)


def respell(label: str, key: str) -> str:
    return normalize_label(label, flats=key in FLAT_KEYS)


def chord_pcs(label: str):
    p = parse_chord(label)
    if p is None:
        return None, []
    root, q, bass = p
    pcs = [(root + i) % 12 for i in QUALITIES[q]]
    return (bass if bass is not None else root), pcs


# ---------------------------------------------------------------- key finding
# Krumhansl-Kessler probe-tone profiles
_KK_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_KK_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
_MAJOR_KEY_NAMES = ["C", "Db", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
_MINOR_KEY_NAMES = ["Cm", "C#m", "Dm", "Ebm", "Em", "Fm", "F#m", "Gm", "G#m", "Am", "Bbm", "Bm"]


def estimate_key(weighted_chords) -> str:
    """Krumhansl key-finding on a pitch-class histogram built from chords.

    weighted_chords: iterable of (label, duration_seconds).
    """
    hist = np.zeros(12)
    for label, dur in weighted_chords:
        p = parse_chord(label)
        if p is None or dur <= 0:
            continue
        root, q, bass = p
        for i, iv in enumerate(QUALITIES[q]):
            hist[(root + iv) % 12] += dur * (1.5 if i == 0 else 1.0)
        if bass is not None:
            hist[bass] += 0.5 * dur
    if hist.sum() == 0:
        return "C"
    best, best_r = "C", -2.0
    for tonic in range(12):
        for prof, names in ((_KK_MAJOR, _MAJOR_KEY_NAMES), (_KK_MINOR, _MINOR_KEY_NAMES)):
            r = np.corrcoef(hist, np.roll(prof, tonic))[0, 1]
            if r > best_r:
                best_r, best = r, names[tonic]
    return best
