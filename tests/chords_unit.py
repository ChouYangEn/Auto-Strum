"""Unit tests for the chord source of A3 (--chord-source stems | mix): no model, ~5 s.

    python tests/chords_unit.py [-v]

Synthetic harmonic tones written as stem files: the builtin backend must read the chord tones
from guitar + piano + other and the bass note from the bass stem when given stems, and only the
mix otherwise; other backends always get the mix. analyze.py: the chords.json cache key holds
the source (mix keeps the key it always had), and --chord-source stems falls back to the mix
without usable htdemucs_6s stems.
"""
from __future__ import annotations

import argparse
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import analyze  # noqa: E402
from autostrum import chords as C  # noqa: E402
from autostrum import separate as SEP  # noqa: E402
from autostrum.audio import save_wav  # noqa: E402

VERBOSE = "-v" in sys.argv
SR = 22050
fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and (VERBOSE or not cond) else ""))
    if not cond:
        fails.append(name)


def tone(midi, dur, amp=0.2):
    """A plucked harmonic tone (6 partials, decay 0.7 per partial) of dur seconds."""
    t = np.arange(int(dur * SR)) / SR
    f0 = 440.0 * 2 ** ((midi - 69) / 12)
    y = sum(0.7 ** (h - 1) * np.sin(2 * np.pi * h * f0 * t) for h in range(1, 7) if h * f0 < SR / 2)
    return (amp * y * np.exp(-t / 1.5)).astype(np.float32)


def track(*parts, dur=3.0):
    """parts: one list of midi notes per dur-second slot (empty = silence)."""
    return np.concatenate([sum((tone(m, dur) for m in notes), np.zeros(int(dur * SR), np.float32))
                           for notes in parts])


def write(d: Path, name, y):
    p = d / f"{name}.wav"
    save_wav(p, y, SR)
    return p


def majority(segs, a, b):
    acc = defaultdict(float)
    for s, e, lab in segs:
        acc[lab] += max(0.0, min(e, b) - max(s, a))
    return max(acc.items(), key=lambda kv: kv[1])[0] if acc else None


def labels(segs, n_slots, dur=3.0):
    return [majority(segs, i * dur + 0.5, (i + 1) * dur - 0.5) for i in range(n_slots)]


C4, E4, G4, A3, B3, D4, C2, E2, A1, G2 = 60, 64, 67, 57, 59, 62, 36, 40, 33, 43
with tempfile.TemporaryDirectory() as td:
    d = Path(td)
    silent = np.zeros(int(6 * SR), np.float32)
    mix = write(d, "no_vocals", track([G2, 55, B3, D4], [G2, 55, B3, D4]))  # G major all along
    stems = {"guitar": write(d, "guitar", track([C4, E4, G4], [A3, C4, E4])),
             "piano": write(d, "piano", silent), "other": write(d, "other", silent),
             "bass": write(d, "bass", track([C2], [A1]))}

    # ---- builtin: stems vs mix
    segs, name = C.detect_chords(mix, 6.0, "builtin", log=lambda *_: None)
    check("mix: builtin reads no_vocals", labels(segs, 2) == ["G", "G"], str(labels(segs, 2)))
    segs, name = C.detect_chords(mix, 6.0, "builtin", log=lambda *_: None, stems=stems)
    check("stems: chords from the stems, not the mix", name == "builtin" and labels(segs, 2) == ["C", "Am"],
          str(labels(segs, 2)))

    # chord tones split over guitar / piano / other are summed
    split = {"guitar": write(d, "g2", track([C4], [A3])), "piano": write(d, "p2", track([E4], [C4])),
             "other": write(d, "o2", track([G4], [E4])), "bass": stems["bass"]}
    segs, _ = C.detect_chords(mix, 6.0, "builtin", log=lambda *_: None, stems=split)
    check("stems: guitar + piano + other summed", labels(segs, 2) == ["C", "Am"], str(labels(segs, 2)))

    # the bass note comes from the bass stem: C triad over an E bass -> C/E, over C -> C
    slash = dict(stems, guitar=write(d, "g3", track([C4, E4, G4], [C4, E4, G4])),
                 bass=write(d, "b3", track([E2], [C2])))
    segs, _ = C.detect_chords(mix, 6.0, "builtin", log=lambda *_: None, stems=slash)
    check("stems: bass stem decides the slash bass", labels(segs, 2) == ["C/E", "C"], str(labels(segs, 2)))

    # other backends take one file: they get the mix even when stems are given
    got = []
    orig = C.BACKENDS["chordino"]
    C.BACKENDS["chordino"] = lambda path, duration, log: got.append(Path(path)) or [(0.0, 6.0, "D")]
    try:
        segs, name = C.detect_chords(mix, 6.0, "chordino", log=lambda *_: None, stems=stems)
    finally:
        C.BACKENDS["chordino"] = orig
    check("non-builtin backend reads the mix", name == "chordino" and got == [mix], str(got))

    # ---- analyze.py: cache key and fallbacks
    args = argparse.Namespace(chord_backend="auto", strum_analysis="on", shifts=1, force=False)
    k_mix, k_st = analyze.chord_key(args, None), analyze.chord_key(args, stems)
    check("cache key: mix key unchanged", k_mix == "auto" + analyze._code("chords"), k_mix)
    check("cache key: stems key differs", k_st != k_mix, k_st)
    cj = d / "chords.json"
    analyze._save(cj, {"segments": [[0, 6, "C"]], "backend": "builtin"}, key=k_mix)
    check("cache: mix chords not reused for stems", analyze._cache(cj, [mix], key=k_st) is None)
    check("cache: mix chords reused for mix", analyze._cache(cj, [mix], key=k_mix) is not None)

    def fake_sep(present=True, fail=False):
        def f(audio, out_dir, **kw):
            if fail:
                raise RuntimeError("CUDA out of memory")
            paths = {s: d / f"{s}.wav" for s in SEP.STEMS_6S}
            return paths, {"guitar": {"present": present, "presence": 0.9 if present else 0.0}}
        return f

    orig = SEP.separate_stems
    try:
        off = argparse.Namespace(**dict(vars(args), strum_analysis="off"))
        SEP.separate_stems = fake_sep(fail=True)  # must not even be called
        check("fallback: --strum-analysis off", analyze.chord_stems(d, d, "cpu", off) == (None, "strum_analysis_off"))
        check("fallback: separation error", analyze.chord_stems(d, d, "cpu", args) == (None, "error"))
        SEP.separate_stems = fake_sep(present=False)
        check("fallback: no usable guitar", analyze.chord_stems(d, d, "cpu", args) == (None, "no_guitar"))
        SEP.separate_stems = fake_sep(present=True)
        a2 = argparse.Namespace(**vars(args))
        st, why = analyze.chord_stems(d, d, "cpu", a2)
        check("stems: the four chord stems", why is None and sorted(st) == sorted(C.CHORD_STEMS), str(st))
        check("stems: A5 will not separate again", getattr(a2, "stems6_fresh", False))
    finally:
        SEP.separate_stems = orig

print(f"\n{len(fails)} failure(s)" if fails else "\nALL PASS")
sys.exit(1 if fails else 0)
