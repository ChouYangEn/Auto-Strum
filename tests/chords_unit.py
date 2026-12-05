"""Unit tests for A3 chords: --chord-source stems | mix and --chord-complexity: no model, ~5 s.

    python tests/chords_unit.py [-v]

Synthetic harmonic tones written as stem files: the builtin backend must read the chord tones
from guitar + piano + other and the bass note from the bass stem when given stems, and only the
mix otherwise; other backends always get the mix. analyze.py: the chords.json cache key holds
the source and --chord-complexity, and --chord-source stems falls back to the mix without usable
htdemucs_6s stems. --chord-complexity simple vs full on synthetic note activations: short blips,
weak 7ths and weak slash basses are smoothed away only in simple, the local key follows a
modulation, and a bar is split only when each half's chord holds its half.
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
    check("cache key: mix key = backend + code + complexity", k_mix == "auto" + analyze._code("chords") + "|simple", k_mix)
    check("cache key: stems key differs", k_st != k_mix, k_st)
    k_full = analyze.chord_key(argparse.Namespace(**dict(vars(args), chord_complexity="full")), None)
    check("cache key: --chord-complexity full differs", k_full not in (k_mix, k_st), k_full)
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

# ---- --chord-complexity simple vs full on synthetic note activations (no audio, no model)
def act(slots, frames=20):
    """(notes 24..95, H) for slots of (treble midi notes, bass midi), `frames` frames each
    (~93 ms per frame at the builtin hop)."""
    notes = np.arange(24, 96)
    H = np.zeros((len(notes), frames * len(slots)))
    for i, (tre, bass) in enumerate(slots):
        for m in list(tre) + [bass]:
            H[m - 24, i * frames:(i + 1) * frames] = 1.0
    return notes, H


def rec(notes, H, cx):
    return [lab for _, _, lab in C._recognise(notes, H, H, 22050, 2048, H.shape[1] * 2048 / 22050, complexity=cx)]


D_, G_, A_, Bm_ = ([62, 66, 69], 38), ([67, 71, 74], 43), ([69, 73, 76], 45), ([71, 74, 78], 47)
for cx in ("full", "simple"):
    got = rec(*act([D_, G_, A_, Bm_] * 4), cx)
    check(f"{cx}: clean I-IV-V-vi progression read exactly", got == ["D", "G", "A", "Bm"] * 4, " ".join(got))
# 3-frame (~0.3 s) blips of another chord inside a held D: full follows them, simple holds D
blips = ([D_] * 8 + [([68, 71, 75], 44)] * 3 + [D_] * 9) * 16
labs = {cx: rec(*act(blips, frames=1), cx) for cx in ("full", "simple")}
check("simple: no sub-beat chord for short blips", labs["simple"] == ["D"] and len(labs["full"]) > 1,
      str({k: v[:5] for k, v in labs.items()}))
# a weak maj7 (C# at 0.6 of the triad, like the 3rd harmonic of F#): full says Dmaj7, simple D;
# a full-strength maj7 stays Dmaj7
labs = {}
for amp in (0.6, 1.0):
    notes, H = act([D_] * 8)
    H[73 - 24] += amp
    labs[amp] = {cx: rec(notes, H, cx) for cx in ("full", "simple")}
check("simple: weak maj7 -> triad, clear maj7 kept", labs == {0.6: {"full": ["Dmaj7"], "simple": ["D"]},
                                                         1.0: {"full": ["Dmaj7"], "simple": ["Dmaj7"]}}, str(labs))
# A in the bass but the root D half as strong: full says D/A, simple needs a clearer bass
notes, H = act([([62, 66, 69], 45)] * 8)
H[38 - 24] += 0.37
labs = {cx: rec(notes, H, cx) for cx in ("full", "simple")}
check("simple: 2nd-inversion slash needs a clear bass", labs == {"full": ["D/A"], "simple": ["D"]}, str(labs))
# the local key follows a modulation: D major for 60 s, then F major (40 s window)
F_, Bb_, C_, Dm_ = ([65, 69, 72], 41), ([70, 74, 77], 46), ([72, 76, 79], 48), ([62, 65, 69], 38)
w = np.zeros((1280, 12))
for i, (tre, _) in enumerate([D_, G_, A_, Bm_] * 8 + [F_, Bb_, C_, Dm_] * 8):
    for m in tre:
        w[i * 20:(i + 1) * 20, m % 12] += 1
tonic, minor = C.local_keys(w, 430)
got = (int(tonic[300]), bool(minor[300]), int(tonic[1000]), bool(minor[1000]))
check("local key: D before, F after the modulation", got == (2, False, 5, False), str(got))
# snapping: a bar is split only when each half's chord clearly holds its half
bar = [{"beats": [0.0, 1.0, 2.0, 3.0], "end": 4.0}]
C.snap_to_bars([(0.0, 2.0, "D"), (2.0, 4.0, "G")], bar, complexity="simple")
check("snap simple: clean half-bar change kept", [c["chord"] for c in bar[0]["chord_changes"]] == ["D", "G"],
      str(bar[0]["chord_changes"]))
segs = [(0.0, 2.0, "D"), (2.0, 3.0, "G"), (3.0, 3.4, "A"), (3.4, 4.0, "Bm")]
C.snap_to_bars(segs, bar, complexity="full")
full_ch = [c["chord"] for c in bar[0]["chord_changes"]]
C.snap_to_bars(segs, bar, complexity="simple")
check("snap simple: a half held by a plurality only -> one chord for the bar",
      full_ch == ["D", "G"] and [c["chord"] for c in bar[0]["chord_changes"]] == ["D"],
      str((full_ch, bar[0]["chord_changes"])))

print(f"\n{len(fails)} failure(s)" if fails else "\nALL PASS")
sys.exit(1 if fails else 0)
