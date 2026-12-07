"""Chord plausibility / accuracy bench for the builtin backend (no alignment, CPU, seconds per song
once the note activations are cached).

    python tests/chord_bench.py [--real LIBRARY] [--synth OUT_DIR TRUTH.json ...]
                                [--complexity simple|full|both] [--cache DIR] [-v]

--real LIBRARY  every <id>/<id>_work/ with no_vocals.wav + beats.json (analyze.py output; real songs
                have no chord truth): plausibility only - distinct chords, chord changes per bar,
                share of slash / 7th / sus bar-chords, shortest change in beats, number of segments
                shorter than one beat before snapping. The work dirs are only read.
--synth OUT TRUTH  an analyze.py --out-dir holding <stem>_work/ (no_vocals.wav, beats.json and, when
                A5 ran with a guitar, the htdemucs_6s stems that --chord-source stems reads) and the
                song's truth.json (tests/make_test_song.py): plausibility plus the chord accuracy of
                tests/evaluate.py (exact incl. quality + bass / root + maj-min), on the bars analyze.py
                built from the same beats.json.
Note activations (the slow part: CQT + NMF) are cached as .npz in --cache (default tests/out_real/).
--source auto|mix|stems|both  which A3 input: auto = the stems when the work dir has usable htdemucs_6s
                stems (as analyze.py --strum-analysis on), else no_vocals; both = every song once per source
                it has (mix = analyze.py --strum-analysis off).
--conf          chord confidence (docs/architecture.md): per song the share of chord symbols below
                chords.CHORD_LOW; pooled per mode and source over the songs with an answer (synthetic truth,
                or <id>.reference.json next to a --real song's work dir, e.g. dh_JyCY6-60): error rate below
                the threshold / error rate of the rest (root + maj/min, per beat), AUC, share below.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(ROOT / "tests"))
from autostrum import chords as C  # noqa: E402
from autostrum.audio import load_audio  # noqa: E402
from autostrum.beats import build_bars, onset_envelope  # noqa: E402
from autostrum.chordutil import estimate_key, parse_chord, respell  # noqa: E402

SR, HOP = 22050, 2048


def has_stems(work: Path) -> bool:
    """Usable htdemucs_6s stems in work (what analyze.py's A3 reads with --strum-analysis on)."""
    meta = work / "stems6.json"
    return all((work / f"{s}.wav").exists() for s in C.CHORD_STEMS) and meta.exists() and \
        json.loads(meta.read_text(encoding="utf-8")).get("guitar", {}).get("present", False)


def activations(work: Path, cache: Path, tag: str, source: str = "auto"):
    """(notes, Ht, Hb, source) as _builtin computes them; source auto: stems when work holds usable 6s stems."""
    stems = {s: work / f"{s}.wav" for s in C.CHORD_STEMS}
    use_stems = has_stems(work) if source == "auto" else source == "stems"
    src = stems["guitar"] if use_stems else work / "no_vocals.wav"
    f = cache / f"{tag}.{'stems' if use_stems else 'mix'}.npz"
    if f.exists() and f.stat().st_mtime > src.stat().st_mtime:
        z = np.load(f)
        return z["notes"], z["Ht"], z["Hb"], ("stems" if use_stems else "mix")
    if use_stems:
        notes, Ht, Hb = C._stem_activations(stems, SR, HOP)
    else:
        import librosa

        y, _ = load_audio(work / "no_vocals.wav", sr=SR)
        notes, Ht = C._note_activations(librosa.effects.harmonic(y, margin=3.0), SR, HOP)
        Hb = Ht
    np.savez_compressed(f, notes=notes, Ht=Ht, Hb=Hb)
    return notes, Ht, Hb, ("stems" if use_stems else "mix")


_BARS = {}


def song_bars(work: Path, duration: float):
    """analyze.py's bars from the work dir's beats.json (built once per work dir and duration)."""
    k = (work, duration)
    if k not in _BARS:
        bj = json.loads((work / "beats.json").read_text(encoding="utf-8"))
        nv = work / "no_vocals.wav"  # as analyze.py: the tempo-level check listens to the accompaniment
        _BARS[k] = build_bars(bj["beats"], bj["downbeats"], duration,
                              onset=onset_envelope(nv) if nv.exists() else None), bj
    (bars, ts), bj = _BARS[k]
    return json.loads(json.dumps(bars)), bj


def run(work: Path, cache: Path, tag: str, complexity: str, source: str = "auto"):
    """The A3 step of analyze.py on cached activations: recognise -> snap -> key -> respell."""
    notes, Ht, Hb, src = activations(work, cache, tag, source)
    y_len = (Ht.shape[1]) * HOP / SR
    bj = json.loads((work / "beats.json").read_text(encoding="utf-8"))
    duration = max(y_len, bj["beats"][-1] + 0.5)
    segs = C.normalize_segments(C._recognise(notes, Ht, Hb, SR, HOP, duration, complexity=complexity))
    bars, bj = song_bars(work, duration)
    C.snap_to_bars(segs, bars, complexity=complexity)
    weighted = []
    for b in bars:
        ch = b["chord_changes"]
        for i, c in enumerate(ch):
            a = b["beats"][min(c["at_beat"], len(b["beats"]) - 1)]
            e = b["beats"][ch[i + 1]["at_beat"]] if i + 1 < len(ch) else b["end"]
            weighted.append((c["chord"], e - a))
    key = estimate_key(weighted)
    for b in bars:
        for c in b["chord_changes"]:
            c["chord"] = respell(c["chord"], key)
            if "alt" in c:
                c["alt"] = respell(c["alt"], key)
        b["chord"] = b["chord_changes"][0]["chord"]
    beat = float(np.median(np.diff(bj["beats"])))
    return segs, bars, key, src, beat


def plausibility(segs, bars, beat):
    """Lead-sheet metrics: what a player reads."""
    seq = []  # (chord, length in beats) runs over the snapped bars
    for b in bars:
        n = len(b["beats"])
        ch = b["chord_changes"]
        for i, c in enumerate(ch):
            e = ch[i + 1]["at_beat"] if i + 1 < len(ch) else n
            ln = e - c["at_beat"]
            if seq and seq[-1][0] == c["chord"]:
                seq[-1][1] += ln
            else:
                seq.append([c["chord"], ln])
    chords = [c for c, _ in seq if c != "N"]
    n_bars = max(1, len(bars))
    dur = Counter()
    for c, ln in seq:
        dur[c] += ln
    tot = sum(v for c, v in dur.items() if c != "N") or 1

    def share(pred):
        return sum(v for c, v in dur.items() if c != "N" and pred(parse_chord(c))) / tot

    inner = [ln for _, ln in seq[1:-1]]
    return {
        "distinct": len(set(chords)),
        "chg_per_bar": (len(seq) - 1) / n_bars,
        "slash": share(lambda p: p[2] is not None),
        "sev": share(lambda p: p[1] in ("7", "maj7", "m7")),
        "sus": share(lambda p: p[1] in ("sus4", "sus2")),
        "mean_beats": float(np.mean([ln for _, ln in seq])) if seq else 0.0,
        "min_beats": min(inner) if inner else 0,
        "raw_short": sum(1 for s, e, *_ in segs if e - s < 0.9 * beat),
        "raw_segs": len(segs),
    }


def accuracy(bars, truth):
    """tests/evaluate.py's chord check on the snapped bars."""
    hits = tri_hits = 0
    for c in truth["chords"]:
        bb = [b for b in bars if b["start"] <= c["time"] + 0.08]
        if not bb:
            continue
        bar = bb[-1]
        ab = min(range(len(bar["beats"])), key=lambda i: abs(bar["beats"][i] - c["time"]))
        got = None
        for ch in bar["chord_changes"]:
            if ch["at_beat"] <= ab:
                got = ch["chord"]
        pt, pg = parse_chord(c["chord"]), parse_chord(got or "N")
        hits += pt == pg
        if pt and pg:
            tri = lambda q: "m" if q in ("m", "m7") else "M"  # noqa: E731
            tri_hits += pt[0] == pg[0] and tri(pt[1]) == tri(pg[1])
    n = len(truth["chords"])
    return hits, tri_hits, n


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--real", type=Path, action="append", default=[])
    ap.add_argument("--synth", nargs=2, action="append", default=[], metavar=("OUT_DIR", "TRUTH"))
    ap.add_argument("--complexity", default="both", choices=["simple", "full", "both"])
    ap.add_argument("--source", default="auto", choices=["auto", "mix", "stems", "both"])
    ap.add_argument("--conf", action="store_true", help="chord confidence metrics (see above)")
    ap.add_argument("--cache", type=Path, default=ROOT / "tests" / "out_real")
    ap.add_argument("--json", type=Path, default=None)
    ap.add_argument("-v", action="store_true")
    a = ap.parse_args()
    a.cache.mkdir(parents=True, exist_ok=True)
    modes = ["full", "simple"] if a.complexity == "both" else [a.complexity]
    jobs = []
    for lib in a.real:
        for d in sorted(p for p in lib.iterdir() if (p / f"{p.name}_work" / "beats.json").exists()):
            ref = d / f"{d.name}.reference.json"
            jobs.append((d.name, d.name, d / f"{d.name}_work", None,
                         json.loads(ref.read_text(encoding="utf-8")) if ref.exists() else None))
    for out, tr in a.synth:
        out, tr = Path(out), Path(tr)
        stem = tr.name.replace(".truth.json", "")
        # cache tag "synth_<stem>": a synthetic song can share its name with a library song (test_song)
        jobs.append((stem, f"synth_{stem}", out / f"{stem}_work", json.loads(tr.read_text(encoding="utf-8")), None))
    res = {}
    hdr = f"{'song':16} {'mode':6} {'src':5} {'key':4} {'dist':>4} {'chg/bar':>7} {'slash':>5} {'7th':>5} " \
          f"{'sus':>5} {'meanB':>5} {'minB':>4} {'<1beat':>6} {'exact':>9} {'majmin':>9}" + \
          (f" {'unsure':>9}" if a.conf else "")
    print(hdr)
    tot = {m: [0, 0, 0] for m in modes}
    pairs = {}  # (mode, source) -> [(correct, conf)] pooled over the songs with an answer
    if a.conf:
        import evaluate as EV  # tests/evaluate.py: the per-beat pairs and the gates
    for name, tag, work, truth, ref in jobs:
        sources = [a.source] if a.source != "both" else (["mix", "stems"] if has_stems(work) else ["mix"])
        for m in modes:
            for source in sources:
                segs, bars, key, src, beat = run(work, a.cache, tag, m, source)
                p = plausibility(segs, bars, beat)
                row = f"{name[:16]:16} {m:6} {src:5} {key:4} {p['distinct']:4d} {p['chg_per_bar']:7.2f} " \
                      f"{p['slash']:5.2f} {p['sev']:5.2f} {p['sus']:5.2f} {p['mean_beats']:5.1f} {p['min_beats']:4d} " \
                      f"{p['raw_short']:3d}/{p['raw_segs']:<3d}"
                if truth:
                    h, t, n = accuracy(bars, truth)
                    p.update(exact=h, majmin=t, n=n)
                    for i, v in enumerate((h, t, n)):
                        tot[m][i] += v
                    row += f" {h:3d}/{n:<3d}{h/n*100:3.0f}% {t:3d}/{n:<3d}{t/n*100:3.0f}%"
                elif a.conf:
                    row += " " * 20
                if a.conf:
                    tl = {"bars": bars}
                    k, nc = EV.flagged_chords(tl, C.CHORD_LOW)
                    row += f" {k:3d}/{nc:<3d}{100 * k / max(1, nc):3.0f}%"
                    p.update(unsure=k, chords=nc)
                    pp = EV.chord_conf_pairs(tl, truth) if truth else EV.reference_conf_pairs(tl, ref) if ref else []
                    if pp:
                        pairs.setdefault((m, src), []).extend(pp)
                        mm = EV.conf_metrics(pp, C.CHORD_LOW)
                        p.update(conf=mm)
                        if a.v or ref:
                            row += f"\n    {EV.fmt_conf(mm)}"
                print(row, flush=True)
                if a.v:
                    print("   ", " | ".join(" ".join(c["chord"] + (f"({c['conf']:.2f})" if "conf" in c else "")
                                                   for c in b["chord_changes"]) for b in bars))
                res.setdefault(name, {})[m if a.source != "both" else f"{m}/{src}"] = dict(p, key=key, src=src)
    for m in modes:
        h, t, n = tot[m]
        if n:
            print(f"pooled {m:6}: exact {h}/{n} = {h/n*100:.1f}%  majmin {t}/{n} = {t/n*100:.1f}%")
    if a.conf:
        print(f"chord confidence, pooled (conf < CHORD_LOW = {C.CHORD_LOW}; gates: ratio >= 2.0, AUC >= 0.70):")
        for (m, src), pp in sorted(pairs.items()):
            mm = EV.conf_metrics(pp, C.CHORD_LOW)
            res.setdefault("_pooled", {})[f"{m}/{src}"] = mm
            print(f"  {m:6} {src:5}: {EV.fmt_conf(mm)}")
        allp = [x for pp in pairs.values() for x in pp]
        if allp:
            print(f"  all          : {EV.fmt_conf(EV.conf_metrics(allp, C.CHORD_LOW))}")
    if a.json:
        a.json.write_text(json.dumps(res, indent=1, default=float), encoding="utf-8")


if __name__ == "__main__":
    main()
