"""Strum scores of the synthetic songs in one command: L1 (the guitar alone) and L2 (the full
mix through A5), as a table, with the CP2 thresholds of docs/plans/2026-12-strum-analysis.md.

    python tests/strum_bench.py [--songs strum_pop,strum_shuffle,strum_folk] [--levels L1,L2]
                                [--work DIR] [--device auto|cuda|cpu] [--code DIR] [--lang zh|en]
                                [--json OUT] [--regen] [--no-vocals] [--holdout] [-v]

Levels (both on the truth's bars and sections, so beat tracking and lyric sections stay out)
  L1    <song>.guitar.wav (the guitar exactly as it is in the mix) -> strum.detect_strums ->
        strum_pattern.summarize_sections. The ceiling of the algorithm.
  L2    <song>.wav (the full mix) -> analyze.strum_analysis(), the A5 step itself: htdemucs_6s,
        the guitar presence gate, detection, sections. Also reports how much of the true guitar
        the guitar stem got (projection of the stem on the true guitar: 1.0 = all of it).
  full  analyze.py end to end (beats, lyric sections, A5; --no-asr --no-chords) -> timeline ->
        strum_eval. Slow (alignment model); only when asked for.
Songs are made in --work by tests/make_test_song.py when missing or out of date (--regen: always).
--holdout scores the hold-out songs instead (make_test_song.HOLDOUT_SONGS: new patterns / tempos /
grid changes, and the three songs played with other seeds). They are never used for tuning: a
change that only helps the three songs above shows up here as a gap.
L2 separations are cached in <work>/<song>_work/ like analyze.py does.

--code DIR scores another worktree's autostrum/ and analyze.py with this bench, e.g.
    python tests/strum_bench.py --code ../chord_catcher-strum-detect
Exit code 0 even when below the thresholds (it is a measurement); 1 when a timeline breaks
the schema (docs/strum.md).
"""
from __future__ import annotations

import argparse
import contextlib
import inspect
import json
import random
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SONGS = ("strum_pop", "strum_shuffle", "strum_folk")
FULL_PRESENCE = {"share": 1.0, "activity": 1.0, "presence": 1.0, "present": True, "shares": {"guitar": 1.0}}
# CP2 (docs/plans/2026-12-strum-analysis.md): pooled over the synthetic songs
CP2 = {"L1": [("strokes F1", lambda r: r["strokes"]["f1"], 0.95),
              ("direction", lambda r: r["strokes"]["direction"]["accuracy"], 0.90),
              ("section slots (detected)", lambda r: r["sections"]["detected_acc"], 0.98),
              ("section style", lambda r: r["sections"].get("style_acc"), 1.0)],
       "L2": [("strokes F1", lambda r: r["strokes"]["f1"], 0.85),
              ("direction", lambda r: r["strokes"]["direction"]["accuracy"], 0.80),
              ("section slots (detected)", lambda r: r["sections"]["detected_acc"], 0.90),
              ("no-guitar sections -> none", lambda r: r["sections"].get("by_style", {}).get("none"), 1.0)]}
CP2["full"] = CP2["L2"]


def load_code(code: Path | None):
    """Import the analysed code (autostrum + analyze.py) first, from --code or this repo, then
    the bench's own helpers (strum_eval puts this repo on sys.path, so the order matters)."""
    sys.path.insert(0, str((code or ROOT).resolve()))
    import analyze
    from autostrum import strum as S
    from autostrum import strum_pattern as P
    from autostrum.audio import pick_device

    sys.path.insert(1, str(ROOT / "tests"))
    import make_test_song as M
    import strum_eval as E

    return SimpleNamespace(A=analyze, S=S, P=P, M=M, E=E, pick_device=pick_device)


def truth_bars(truth: dict) -> list[dict]:
    """Timeline-like bars from a truth file's beats and downbeats (exact times)."""
    beats, downs = truth["beats"], truth["downbeats"]
    bars = []
    for k, d in enumerate(downs):
        nxt = downs[k + 1] if k + 1 < len(downs) else None
        bb = [b for b in beats if d - 1e-6 <= b and (nxt is None or b < nxt - 1e-6)]
        end = nxt if nxt is not None else bb[-1] + (bb[-1] - bb[-2])
        ch = [c["chord"] for c in truth.get("chords", []) if c.get("bar") == k] or ["N"]
        bars.append({"index": k, "start": d, "end": end, "beats": bb, "bpm": round(60 * len(bb) / (end - d), 1),
                     "chord": ch[0], "chord_changes": [{"at_beat": 0, "chord": ch[0]}]})
    return bars


def truth_sections(truth: dict, bars: list[dict]) -> list[dict]:
    """The truth's sections as timeline sections, snapped to the exact bar starts."""
    starts = np.array([b["start"] for b in bars] + [bars[-1]["end"]])

    def snap(t):
        return float(starts[int(np.argmin(np.abs(starts - t)))])

    return [{"name": s["name"], "label": s["name"], "start": snap(s["start"]), "end": snap(s["end"])}
            for s in truth["sections"]]


def build_timeline(C, ts, default, sections, bars, meta, patterns, result) -> dict:
    tl = {"version": 1, "time_signature": ts, "strum": default, "analysis": {},
          "sections": [dict(s) for s in sections], "bars": [dict(b) for b in bars]}
    C.A.attach_strum(tl, meta, patterns, result)
    return tl


def ensure_song(C, name, work: Path, lang, vocals, regen, log):
    """Make the song in `work` unless it is there and matches the generator's current truth."""
    stem = name if lang == "zh" else f"{name}_en"
    wav, gtr, tp = work / f"{stem}.wav", work / f"{stem}.guitar.wav", work / f"{stem}.truth.json"
    if name == "test_song":
        if regen or not (wav.exists() and gtr.exists() and tp.exists()):
            C.M.main(work, lang, stems=True)
        return stem
    if not regen and wav.exists() and gtr.exists() and tp.exists():
        with tempfile.TemporaryDirectory() as td:
            fresh = C.M.make_strum_song(name, td, lang, truth_only=True, log=lambda *a: None)
            if fresh.read_bytes() == tp.read_bytes():
                return stem
        log(f"  {stem}: truth changed, making the song again")
    C.M.make_strum_song(name, work, lang, vocals=vocals, log=log)
    return stem


def check_committed(stem, work: Path, log):
    """The generator must still produce the truth committed in tests/data (else update it there)."""
    ref = ROOT / "tests" / "data" / f"{stem}.truth.json"
    if ref.exists():
        a = json.loads(ref.read_text(encoding="utf-8"))
        b = json.loads((work / f"{stem}.truth.json").read_text(encoding="utf-8"))
        if any(a.get(k) != b.get(k) for k in ("beats", "strums", "sections")):
            log(f"  WARNING {stem}: tests/data/{stem}.truth.json differs from what make_test_song.py makes now")


def run_l1(C, stem, work, truth, bars, sections, ts, default, log):
    quiet = (lambda *a, **k: None)
    t0 = time.time()
    # the sections as analyze.py's A5 passes them (code without the parameter: --code of an older worktree)
    kw = {"sections": sections} if "sections" in inspect.signature(C.S.detect_strums).parameters else {}
    res = C.S.detect_strums(work / f"{stem}.guitar.wav", bars, ts, presence=FULL_PRESENCE, log=quiet, **kw)
    t1 = time.time()
    pats = C.P.summarize_sections(sections, bars, res, ts, default, presence=FULL_PRESENCE)
    meta = {"version": 1, "source": "guitar_stem", "backend": C.S.BACKEND, "pattern_backend": C.P.BACKEND,
            "separation": "none (L1: the guitar alone)", "guitar_presence": 1.0, "grid": res.grid,
            "swing": res.swing, "seconds": {"detection": round(t1 - t0, 1), "patterns": round(time.time() - t1, 1)}}
    return build_timeline(C, ts, default, sections, bars, meta, pats, res), {"presence": 1.0}


def guitar_capture(true_wav: Path, stem_wav: Path) -> dict:
    """How much of the true guitar the separated guitar stem holds: projection coefficient
    <stem, true> / <true, true> (1.0 = all of it; summed over all six stems it is ~1) and SDR."""
    import soundfile as sf

    from autostrum.audio import load_audio

    g, sr = sf.read(str(true_wav), dtype="float64")
    s, _ = load_audio(stem_wav, sr=sr, mono=True)
    n = min(len(g), len(s))
    g, s = g[:n], np.asarray(s[:n], np.float64)
    e = float(np.dot(g, g)) or 1e-12
    return {"capture": round(float(np.dot(s, g) / e), 3),
            "sdr_db": round(float(10 * np.log10(e / max(float(np.sum((s - g) ** 2)), 1e-12))), 2)}


def run_l2(C, stem, work, truth, bars, sections, ts, default, device, log, verbose):
    wd = work / f"{stem}_work"
    args = SimpleNamespace(shifts=1, force=False, strum=default)
    random.seed(0)  # demucs picks a random shift: the same stems every time a song is separated
    with contextlib.suppress(ImportError):
        import torch

        torch.manual_seed(0)
    orig = C.A.log
    C.A.log = (lambda m: log("    " + m)) if verbose else (lambda m: None)
    try:
        meta, pats, res = C.A.strum_analysis(work / f"{stem}.wav", wd, device, args, bars, ts, sections)
        if meta.get("reason") == "error" and device != "cpu":  # most likely CUDA out of memory (shared GPU)
            log(f"  {stem}: A5 failed on {device} ({meta.get('error')}), again on the CPU")
            meta, pats, res = C.A.strum_analysis(work / f"{stem}.wav", wd, "cpu", args, bars, ts, sections)
    finally:
        C.A.log = orig
    extra = {"presence": meta.get("guitar_presence"), "share": meta.get("guitar_share"),
             "stem_shares": meta.get("stem_shares")}
    if (wd / "guitar.wav").exists():
        extra.update(guitar_capture(work / f"{stem}.guitar.wav", wd / "guitar.wav"))
    return build_timeline(C, ts, default, sections, bars, meta, pats, res), extra


def run_full(C, stem, work, code, device, log, verbose):
    out = work / "full"
    cmd = [sys.executable, str((code or ROOT) / "analyze.py"), str(work / f"{stem}.wav"),
           str(work / f"{stem}.lyrics.txt"), "--out-dir", str(out), "--no-asr", "--no-chords", "--device", device,
           "--strum-analysis", "on"]  # explicit: analyze.py's default is off
    p = subprocess.run(cmd, capture_output=not verbose, text=True, encoding="utf-8", errors="replace")
    if p.returncode:
        raise RuntimeError(f"analyze.py failed ({p.returncode}): {(p.stderr or '')[-500:]}")
    tl = json.loads((out / f"{stem}.timeline.json").read_text(encoding="utf-8"))
    sa = tl.get("strum_analysis") or {}
    return tl, {"presence": sa.get("guitar_presence"), "share": sa.get("guitar_share")}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--songs", default=",".join(SONGS),
                    help="comma list: " + ", ".join(SONGS) + ", test_song (the lyrics song, KS guitar)")
    ap.add_argument("--levels", default="L1,L2", help="comma list of L1, L2, full")
    ap.add_argument("--work", type=Path, default=ROOT / "tests" / "out_strum", help="songs, stems, results")
    ap.add_argument("--device", default="auto", help="auto | cuda | cpu (separation)")
    ap.add_argument("--code", type=Path, help="score the autostrum/ + analyze.py of this folder (another worktree)")
    ap.add_argument("--lang", default="zh", choices=["zh", "en"], help="vocals of the songs")
    ap.add_argument("--no-vocals", action="store_true", help="make the songs without TTS vocals")
    ap.add_argument("--regen", action="store_true", help="make the songs again")
    ap.add_argument("--holdout", action="store_true",
                    help="score the hold-out songs (make_test_song.HOLDOUT_SONGS, never used for tuning) instead of --songs")
    ap.add_argument("--tol", type=float, default=0.05)
    ap.add_argument("--json", type=Path, help="write every result here (default <work>/bench.json)")
    ap.add_argument("-v", "--verbose", action="store_true", help="per-section rows, A5 log")
    a = ap.parse_args(argv)

    C = load_code(a.code)
    log = print
    work = a.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    levels = [x.strip() for x in a.levels.split(",") if x.strip()]
    bad = [x for x in levels if x not in ("L1", "L2", "full")]
    if bad:
        ap.error(f"unknown level(s) {bad}")
    device = C.pick_device(a.device)
    default = "D-DU-UDU"
    log(f"strum bench: code {a.code or ROOT} (strum {C.S.BACKEND}, pattern {C.P.BACKEND}), device {device}, "
        f"work {work}")
    results, rows, errors = {}, [], 0
    names = list(C.M.HOLDOUT_SONGS) if a.holdout else [s.strip() for s in a.songs.split(",") if s.strip()]
    for name in names:
        stem = ensure_song(C, name, work, a.lang, not a.no_vocals, a.regen, log)
        check_committed(stem, work, log)
        truth = json.loads((work / f"{stem}.truth.json").read_text(encoding="utf-8"))
        ts = int(truth["time_signature"])
        bars = truth_bars(truth)
        sections = truth_sections(truth, bars)
        for lv in levels:
            t0 = time.time()
            if lv == "L1":
                tl, extra = run_l1(C, stem, work, truth, bars, sections, ts, default, log)
            elif lv == "L2":
                tl, extra = run_l2(C, stem, work, truth, bars, sections, ts, default, device, log, a.verbose)
            else:
                tl, extra = run_full(C, stem, work, a.code, device, log, a.verbose)
            errs = C.E.validate_timeline(tl)
            errors += bool(errs)
            res = C.E.evaluate(tl, truth, a.tol)
            sa = tl.get("strum_analysis") or {}
            extra.update(seconds=round(time.time() - t0, 1), source=sa.get("source"), reason=sa.get("reason"),
                         grid=sa.get("grid"), schema_errors=errs)
            results.setdefault(stem, {})[lv] = dict(res, info=extra)
            rows.append((stem, lv, res, extra))
            cap = f"  guitar stem holds {100 * extra['capture']:.0f}% of the guitar (SDR {extra['sdr_db']} dB)" \
                if "capture" in extra else ""
            log(f"  {stem:<16} {lv:<4} F1 {C.E.fmt(res['strokes']['f1'])}  dir "
                f"{C.E.fmt(res['strokes']['direction']['accuracy'])}  sections {C.E.fmt(res['sections']['detected_acc'])}"
                f"  presence {extra.get('presence')}{cap}  ({extra['seconds']} s)"
                + (f"  SCHEMA: {errs[:3]}" if errs else ""))
            if a.verbose:
                C.E.report(res, a.tol, verbose=True, out=lambda m: log("      " + m))

    def pres(x):
        return "-" if x.get("presence") is None else f"{x['presence']:.2f}"

    table_rows = [([st, lv, pres(x)], r) for st, lv, r, x in rows]
    pooled = {}
    for lv in levels:
        mine = [r for _, l2, r, _ in rows if l2 == lv]
        if len(mine) > 1:
            pooled[lv] = C.E.pool(mine)
            table_rows.append((["**pooled**", lv, ""], pooled[lv]))
    print()
    print(C.E.table(table_rows, ["song", "level", "presence"]))
    print()
    for lv in levels:
        r = pooled.get(lv) or next((r for _, l2, r, _ in rows if l2 == lv), None)
        if r is None:
            continue
        checks = []
        for label, f, thr in CP2.get(lv, []):
            v = f(r)
            checks.append(f"{label} {C.E.fmt(v)} {'ok' if v is not None and v >= thr - 1e-9 else 'BELOW'} "
                          f"(>= {100 * thr:.0f}%)")
        log(f"CP2 {lv}: " + "; ".join(checks))
    caps = [(st, x) for st, lv, _, x in rows if "capture" in x]
    if caps:
        log("guitar stem (L2): " + ", ".join(f"{st} {100 * x['capture']:.0f}% of the guitar, share "
                                             f"{100 * (x['share'] or 0):.1f}%, presence {x['presence']}"
                                             for st, x in caps))
    out = a.json or work / "bench.json"
    out.write_text(json.dumps({"code": str(a.code or ROOT), "backend": C.S.BACKEND, "pattern_backend": C.P.BACKEND,
                               "device": device, "songs": results, "pooled": pooled},
                              ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    log(f"results: {out}")
    return 1 if errors else 0


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        sys.exit(main())
