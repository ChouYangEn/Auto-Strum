"""Melody scores (docs/melody.md): the f0 trackers on the synthetic melody songs (CP-M0) and the notes,
lead sheet and MIDI that autostrum/melody.py + autostrum/score.py make from them (CP-M1).

    python tests/melody_bench.py [--songs melody_l1,...] [--levels f0,notes] [--trackers swiftf0,pyin]
                                 [--work DIR] [--device auto|cuda|cpu] [--analyze-device cpu] [--no-asr]
                                 [--real library/<slug>] [--regen] [--reanalyze] [--json OUT] [-v]

Songs (tests/make_test_song.py --song melody; made in --work when missing or out of date):
  M-L1  melody_l1, melody_l1_low   synthetic singing voice alone: the f0 trackers read the wav, and the
        melody is made from the truth's bars and word times (no separation, no alignment).
  M-L2  melody_l2, melody_l2_rev, melody_l2_harm   TTS + PSOLA over a band: analyze.py runs on the mix
        (htdemucs vocals, beats, lyrics alignment, chords; --strum-analysis off), then the melody is
        made from its timeline and vocals.wav. The trackers are also scored on the vocals exactly as
        mixed (<song>.vocals.wav, "dry") to tell separation from tracking.
Levels
  f0     per tracker (SwiftF0, pYIN, FCPE when torchfcpe is installed): RPA (pitch within 50 cents of the
         truth on truth-voiced frames, an unvoiced decision counts as wrong), RPA on frames both call
         voiced, octave errors (share of both-voiced frames off by a multiple of 1200 cents), voicing
         recall / false alarms (with the loudness gate melody.py uses), seconds.
  notes  per character (the lyric-bearing first note): pitch exactly right, octave errors, onset on the
         right 16th of the truth grid (the quantised onset time mapped onto the true beats) and within
         one 16th; also note-count / melisma / length agreement. Then the lead sheet (every measure's
         length: own check, and music21 when installed) and the MIDI (first / last note against the
         melody and against the true onsets).
--analyze-device cpu runs analyze.py on the CPU (faster-whisper crashed / hung on a GPU another process
filled); a run that takes over 30 minutes is killed. --songs=, (empty) runs only --real.
--real copies <slug>.timeline.json and <slug>_work/vocals.wav into --work (the library is only read)
and reports time, notes and whether the files are made.
Thresholds (CP-M1, docs/plans/2026-12-round3.md 5) are printed next to the numbers; exit code 0 even
below them (a measurement), 1 when a lead sheet has a wrong measure or a step fails.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import make_test_song as M  # noqa: E402
from autostrum import melody as MEL  # noqa: E402
from autostrum import score as SC  # noqa: E402

L1 = ("melody_l1", "melody_l1_low")
L2 = ("melody_l2", "melody_l2_rev", "melody_l2_harm")
CP_M1 = {"L1": [("pitch", 0.97), ("onset", 0.95)],
         "L2": [("pitch", 0.90), ("octave_max", 0.02), ("onset", 0.80), ("onset1", 0.95)]}


# ----------------------------------------------------------------------- songs and timelines
def ensure_song(name: str, work: Path, regen: bool, log) -> Path:
    tp, wav, f0p = work / f"{name}.truth.json", work / f"{name}.wav", work / f"{name}.f0.npz"
    if not regen and tp.exists() and wav.exists() and f0p.exists():
        with tempfile.TemporaryDirectory() as td:
            fresh = M.make_melody_song(name, td, truth_only=True, log=lambda *a: None)
            if fresh.read_bytes() == tp.read_bytes():
                return tp
        log(f"  {name}: truth changed, making the song again")
    return M.make_melody_song(name, work, log=log)


def truth_bars(truth: dict) -> list[dict]:
    beats, dbs = truth["beats"], truth["downbeats"]
    ibi = beats[-1] - beats[-2]
    out = []
    for k, db in enumerate(dbs):
        end = dbs[k + 1] if k + 1 < len(dbs) else beats[-1] + ibi
        bb = [b for b in beats if db - 1e-6 <= b < end - 1e-6]
        out.append({"index": k, "start": db, "end": end, "beats": bb,
                    "bpm": round(60 * len(bb) / (end - db), 1)})
    for c in truth.get("chords", []):
        b = out[c["bar"]]
        b.setdefault("chord_changes", []).append({"at_beat": c["at_beat"], "chord": c["chord"]})
        b["chord"] = b["chord_changes"][0]["chord"]
    return out


def truth_timeline(truth: dict, jitter: float = 0.0, seed: int = 1) -> dict:
    """A timeline from the truth (M-L1: what analyze.py would write with perfect beats and alignment).
    jitter > 0 moves every word start by N(0, jitter) s (alignment error), clipped to 2.5 sd."""
    rng = np.random.default_rng(seed)
    lyrics = []
    for ln in truth["lyrics"]:
        ws = []
        for w in ln["words"]:
            d = float(np.clip(rng.normal(0, jitter), -2.5 * jitter, 2.5 * jitter)) if jitter else 0.0
            ws.append({"text": w["text"], "start": round(w["start"] + d, 3), "end": round(w["end"], 3), "uncertain": False})
        lyrics.append({"line": ln["line"], "section": ln["section"], "uncertain": False, "words": ws})
    return {"version": 1, "title": truth.get("song", ""), "duration": truth["duration"],
            "time_signature": truth["time_signature"], "tempo": truth.get("tempo", 90), "key": truth["key"],
            "sections": [dict(s, label=s["name"]) for s in truth.get("sections", [])],
            "bars": truth_bars(truth), "lyrics": lyrics}


def run_pipeline(name: str, work: Path, device: str, reanalyze: bool, log, verbose: bool, no_asr: bool = False,
                 timeout: float = 1800):
    """analyze.py on the mix -> (timeline dict, vocals.wav path, seconds or None when reused). A run that
    hangs (seen: faster-whisper on a GPU another process fills) is killed after `timeout` s."""
    out = work / "full"
    tlp = out / f"{name}.timeline.json"
    voc = out / f"{name}_work" / "vocals.wav"
    wav = work / f"{name}.wav"
    if not reanalyze and tlp.exists() and voc.exists() and tlp.stat().st_mtime > wav.stat().st_mtime:
        return json.loads(tlp.read_text(encoding="utf-8")), voc, None
    cmd = [sys.executable, str(ROOT / "analyze.py"), str(wav), str(work / f"{name}.lyrics.txt"), "--out-dir", str(out),
           "--strum-analysis", "off", "--device", device] + (["--force"] if reanalyze else []) \
        + (["--no-asr"] if no_asr else [])
    t0 = time.time()
    for attempt in (1, 2):  # a native crash (e.g. 0xC0000005 in the GPU ASR when the GPU is shared) is retried once
        log(f"  analyze.py {name} ..." + (" (retry)" if attempt == 2 else ""))
        try:
            p = subprocess.run(cmd, capture_output=not verbose, text=True, encoding="utf-8", errors="replace",
                               timeout=timeout)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"analyze.py did not finish in {timeout:.0f} s (killed)")
        if not p.returncode:
            break
        if attempt == 2 or p.returncode in (1, 2):
            raise RuntimeError(f"analyze.py failed ({p.returncode}): {(p.stderr or '')[-800:]}")
    return json.loads(tlp.read_text(encoding="utf-8")), voc, time.time() - t0


# ----------------------------------------------------------------------- f0 level (CP-M0)
def trackers_available(names):
    out = []
    for n in names:
        if n == "fcpe":
            try:
                import torchfcpe  # noqa: F401
                out.append(n)
            except Exception:  # noqa: BLE001
                pass
        elif MEL.tracker_version(n):
            out.append(n)
    return out


def run_tracker(path: Path, name: str, device: str = "cpu") -> tuple[MEL.F0, float]:
    from autostrum.audio import load_audio

    y, _ = load_audio(path, sr=MEL.SR_TRACK, mono=True)
    t0 = time.time()
    if name == "fcpe":  # only when torchfcpe is installed (not a dependency; untested here)
        import torch
        from torchfcpe import spawn_bundled_infer_model

        model = spawn_bundled_infer_model(device=device)
        x = torch.from_numpy(y).float()[None, :, None].to(device)
        n = len(y) // 256
        f = model.infer(x, sr=MEL.SR_TRACK, decoder_mode="local_argmax", threshold=0.006, f0_min=MEL.FMIN,
                        f0_max=MEL.FMAX, interp_uv=False, output_interp_target_length=n)
        hz = f.squeeze().cpu().numpy()
        t = np.arange(len(hz)) * MEL.HOP
        rms = np.array([np.sqrt(np.mean(y[max(0, i * 256 - 256):i * 256 + 256] ** 2) + 1e-12) for i in range(len(hz))])
        f0 = MEL.F0(t, hz, (hz > 0).astype(float), 20 * np.log10(rms), "fcpe", "torchfcpe")
    else:
        f0 = MEL.track_array(y, name)
    return f0, time.time() - t0


def f0_scores(f0: MEL.F0, truth_npz: Path) -> dict:
    z = np.load(truth_npz)
    tt, tf = z["times"], z["f0"]
    k = np.clip(np.round(f0.t / (tt[1] - tt[0])).astype(int), 0, len(tt) - 1)
    ref = tf[k]
    # truth voiced where the 5 ms frames around are voiced too (frame edges are not scored as wrong)
    kp, km = np.clip(k + 2, 0, len(tt) - 1), np.clip(k - 2, 0, len(tt) - 1)
    tv = (ref > 0) & (tf[kp] > 0) & (tf[km] > 0)
    tu = (ref == 0) & (tf[kp] == 0) & (tf[km] == 0)
    pv = f0.voiced()
    both = tv & pv
    with np.errstate(divide="ignore", invalid="ignore"):
        cents = 1200 * np.log2(f0.hz / np.where(ref > 0, ref, 1))
    ok = both & (np.abs(cents) < 50)
    octv = both & (np.abs(cents) >= 600) & (np.abs(cents - 1200 * np.round(cents / 1200)) < 50)
    return {"rpa": float(ok.sum() / max(1, tv.sum())), "rpa_voiced": float(ok.sum() / max(1, both.sum())),
            "octave": float(octv.sum() / max(1, both.sum())), "recall": float(both.sum() / max(1, tv.sum())),
            "false_alarm": float((pv & tu).sum() / max(1, tu.sum())), "frames": int(tv.sum())}


# ----------------------------------------------------------------------- notes level (CP-M1)
def tick16(truth: dict, t: float) -> float:
    """Time -> fractional 16th index on the true beats (16 per 4/4 bar)."""
    b = np.array(truth["beats"] + [truth["beats"][-1] + truth["beats"][-1] - truth["beats"][-2]])
    i = int(np.clip(np.searchsorted(b, t, side="right") - 1, 0, len(b) - 2))
    return 4 * (i + (t - b[i]) / (b[i + 1] - b[i]))


def note_scores(mel: dict, truth: dict, tl: dict) -> dict:
    """Per character of the truth: the predicted notes of the same lyric word (line, word index)."""
    pred = {}
    for n in mel["notes"]:
        pred.setdefault((n["li"], n["wi"]), []).append(n)
    # word index in the timeline -> word index in the truth (texts must agree)
    rows, mism = [], 0
    for c in truth["melody"]:
        li = c["line"]
        tw = tl["lyrics"][li]["words"] if li < len(tl["lyrics"]) else []
        wi = c["word"]
        if wi >= len(tw) or str(tw[wi]["text"]).strip() != c["text"]:
            mism += 1
        ps = sorted(pred.get((li, wi), []), key=lambda n: n["tick"])
        tn = c["notes"]
        tg = tn[0]["bar"] * 16 + tn[0]["slot"]
        tdur = sum(n["dur"] for n in tn)
        r = {"text": c["text"], "line": li, "word": wi, "truth": [n["midi"] for n in tn], "truth_g": tg,
             "pred": [n["pitch"] for n in ps]}
        if ps:
            g = tick16(truth, ps[0]["t0"])
            ge = tick16(truth, ps[-1]["t1"])
            r.update(g=round(g, 2), pitch=ps[0]["pitch"] == tn[0]["midi"],
                     octave=abs(ps[0]["pitch"] - tn[0]["midi"]) in (12, 24),
                     onset=int(round(g)) == tg, onset1=abs(int(round(g)) - tg) <= 1,
                     count=len(ps) == len(tn), seq=[n["pitch"] for n in ps] == [n["midi"] for n in tn],
                     length=int(round(ge)) - int(round(g)) == tdur, low=sum(bool(n["low"]) for n in ps))
        else:
            r.update(g=None, pitch=False, octave=False, onset=False, onset1=False, count=False, seq=False,
                     length=False, low=0, missing=True)
        rows.append(r)
    n = len(rows)
    agg = {k: sum(bool(r[k]) for r in rows) / n for k in ("pitch", "octave", "onset", "onset1", "count", "seq", "length")}
    agg.update(chars=n, missing=sum(1 for r in rows if r.get("missing")), text_mismatch=mism,
               notes_pred=len(mel["notes"]), notes_truth=sum(len(c["notes"]) for c in truth["melody"]),
               low=sum(r["low"] for r in rows))
    return {"agg": agg, "rows": rows}


def score_checks(tl: dict, mel: dict, truth: dict | None) -> dict:
    """Lead sheet measures (own check + music21) and MIDI sync."""
    xml = SC.lead_sheet(tl, mel)
    probs = SC.check_measures(xml, tl)
    res = {"measures": len(SC.measures(tl)), "measure_problems": probs, "xml_bytes": len(xml.encode("utf-8"))}
    try:
        import music21  # noqa: F401
        res["music21"] = music21_check(xml, tl)
    except ImportError:
        res["music21"] = "skipped (music21 not installed)"
    mid = SC.midi_file(tl, mel)
    rd = SC.read_midi(mid)
    notes = [n for n in rd["notes"] if n[0] == 1]
    res["midi_bytes"] = len(mid)
    if notes and mel["notes"]:
        res["midi_vs_melody_ms"] = [round(1000 * (notes[0][1] - mel["notes"][0]["t0"]), 2),
                                    round(1000 * (notes[-1][1] - mel["notes"][-1]["t0"]), 2)]
        if truth is not None:
            # the first sung character and the last one: their (first) notes in the MIDI against the
            # true onsets in the recording
            on = {(n["li"], n["wi"]): k for k, n in reversed(list(enumerate(mel["notes"])))}
            c0, c1 = truth["melody"][0], truth["melody"][-1]
            d = []
            for c in (c0, c1):
                k = on.get((c["line"], c["word"]))
                d.append(None if k is None else round(1000 * (notes[k][1] - c["notes"][0]["start"]), 1))
            res["midi_vs_truth_ms"] = d
    return res


def music21_check(xml: str, tl: dict) -> dict:
    """music21 parses the MusicXML: every measure's content (quarter lengths) against its bar."""
    import music21

    s = music21.converter.parse(xml, format="musicxml")
    part = s.parts[0]
    ms = list(part.getElementsByClass("Measure"))
    bars = SC.measures(tl)
    bad = []
    for m, b in zip(ms, bars):
        ql = float(sum(n.duration.quarterLength for n in m.notesAndRests))
        if abs(ql - b["beats"]) > 1e-6:
            bad.append((m.number, ql, b["beats"]))
    n_notes = sum(1 for n in part.recurse().getElementsByClass("Note") if not (n.tie and n.tie.type in ("stop", "continue")))
    lyr = sum(1 for n in part.recurse().getElementsByClass("Note") if n.lyric)
    return {"measures": len(ms), "bad": bad, "notes": n_notes, "lyrics": lyr, "ok": not bad and len(ms) == len(bars)}


# ----------------------------------------------------------------------- report
def pct(x):
    return "—" if x is None else f"{100 * x:.1f}%"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--songs", default=",".join(L1 + L2))
    ap.add_argument("--levels", default="f0,notes")
    ap.add_argument("--trackers", default="swiftf0,pyin,fcpe")
    ap.add_argument("--work", type=Path, default=ROOT / "tests" / "out_melody")
    ap.add_argument("--device", default="auto", help="trackers (FCPE) and analyze.py")
    ap.add_argument("--analyze-device", default=None, help="analyze.py only (default: --device); cpu when the GPU is busy")
    ap.add_argument("--no-asr", action="store_true", help="analyze.py --no-asr (pure forced alignment)")
    ap.add_argument("--real", type=Path, action="append", default=[], help="library/<slug> (read only; copied to --work)")
    ap.add_argument("--regen", action="store_true", help="make the songs again")
    ap.add_argument("--reanalyze", action="store_true", help="run analyze.py again (--force) on the M-L2 songs")
    ap.add_argument("--json", type=Path)
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    log = lambda m: print(m, flush=True)  # noqa: E731
    from autostrum.audio import pick_device

    device = pick_device(a.device)
    work = a.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    levels = [x for x in a.levels.split(",") if x]
    trk = trackers_available([x for x in a.trackers.split(",") if x])
    missing = [x for x in a.trackers.split(",") if x and x not in trk]
    log(f"melody bench: trackers {trk}" + (f" (not installed: {missing})" if missing else "") + f", device {device}")
    results, fails = {"f0": [], "notes": [], "scores": [], "real": []}, 0
    songs = [s for s in a.songs.split(",") if s]
    for name in songs:
        tp = ensure_song(name, work, a.regen, log)
        truth = json.loads(tp.read_text(encoding="utf-8"))
        level = "L1" if name in L1 else "L2"
        tl, voc, secs = (truth_timeline(truth), work / f"{name}.wav", None) if level == "L1" else \
            run_pipeline(name, work, a.analyze_device or device, a.reanalyze, log, a.verbose, a.no_asr)
        if secs:
            log(f"  analyze.py {name}: {secs:.0f} s")
        if "f0" in levels:
            conds = [("wav", work / f"{name}.wav")] if level == "L1" else [("demucs", voc), ("dry", work / f"{name}.vocals.wav")]
            for cond, path in conds:
                for tn in trk:
                    f0, sec = run_tracker(path, tn, device)
                    r = f0_scores(f0, work / f"{name}.f0.npz")
                    r.update(song=name, level=level, input=cond, tracker=tn, seconds=round(sec, 2),
                             audio_s=round(float(f0.t[-1]), 1))
                    results["f0"].append(r)
                    log(f"  f0 {name:<15} {cond:<6} {tn:<8} RPA {pct(r['rpa'])}  RPA(voiced) {pct(r['rpa_voiced'])}"
                        f"  octave {pct(r['octave'])}  recall {pct(r['recall'])}  FA {pct(r['false_alarm'])}  {sec:.1f} s")
        if "notes" in levels:
            variants = [("", tl)] + ([("jitter50", truth_timeline(truth, jitter=0.05))] if level == "L1" else [])
            for tn in [t for t in trk if t != "fcpe"]:
                for var, tlx in variants:
                    if var and tn != "swiftf0":
                        continue
                    wdir = work / "melody" / f"{name}_{tn}"
                    wdir.mkdir(parents=True, exist_ok=True)
                    t0 = time.time()
                    try:
                        mel = MEL.melody_for(tlx, voc, wdir, wdir / f"{name}{'_' + var if var else ''}.melody.json",
                                             tracker=tn, log=(log if a.verbose else (lambda *_: None)))
                    except Exception as e:  # noqa: BLE001
                        fails += 1
                        log(f"  notes {name} {tn}: FAILED {type(e).__name__}: {e}")
                        continue
                    sc = note_scores(mel, truth, tlx)
                    ag = sc["agg"]
                    ag.update(song=name, level=level, tracker=tn, variant=var or "-", seconds=round(time.time() - t0, 2))
                    results["notes"].append(ag)
                    log(f"  notes {name:<15} {tn:<8} {var or '-':<9} pitch {pct(ag['pitch'])}  octave {pct(ag['octave'])}"
                        f"  onset {pct(ag['onset'])}  ±1 {pct(ag['onset1'])}  count {pct(ag['count'])}"
                        f"  seq {pct(ag['seq'])}  length {pct(ag['length'])}  missing {ag['missing']}  "
                        f"notes {ag['notes_pred']}/{ag['notes_truth']}  low {ag['low']}")
                    if a.verbose:
                        for r in sc["rows"]:
                            if not (r["pitch"] and r["onset"]):
                                log(f"      {r['text']} L{r['line']}.{r['word']} truth {r['truth']}@{r['truth_g']}"
                                    f" pred {r['pred']}@{r['g']}")
                    if not var:
                        chk = score_checks(tlx, mel, truth)
                        chk.update(song=name, tracker=tn)
                        results["scores"].append(chk)
                        m21 = chk["music21"]
                        bad = chk["measure_problems"] or (isinstance(m21, dict) and not m21["ok"])
                        fails += bool(bad)
                        log(f"  score {name:<15} {tn:<8} measures {chk['measures']} problems {len(chk['measure_problems'])}"
                            f"  music21 {m21 if isinstance(m21, str) else ('ok' if m21['ok'] else m21['bad'][:3])}"
                            f"  MIDI-melody {chk.get('midi_vs_melody_ms')} ms  MIDI-truth {chk.get('midi_vs_truth_ms')} ms")
    for src in a.real:
        src = src.resolve()
        slug = src.name
        dst = work / "real" / slug
        (dst / f"{slug}_work").mkdir(parents=True, exist_ok=True)
        for rel in (f"{slug}.timeline.json", f"{slug}_work/vocals.wav"):
            s, d = src / rel, dst / rel
            if not d.exists() or d.stat().st_size != s.stat().st_size:
                shutil.copy2(s, d)
        t0 = time.time()
        r = {"slug": slug}
        try:
            mel = MEL.ensure_melody(dst, force=True, log=log)
            tl = json.loads((dst / f"{slug}.timeline.json").read_text(encoding="utf-8"))
            r.update(seconds_melody=round(time.time() - t0, 2), notes=mel["stats"]["notes"], words=mel["stats"]["words"],
                     words_with_notes=mel["stats"]["words_with_notes"], low=mel["stats"]["low"],
                     guessed=mel["stats"]["guessed"], tuning_cents=mel["tuning_cents"], range=mel["range"],
                     grids=sorted({ln["grid"] for ln in mel["lines"]}), duration=tl.get("duration"),
                     onsets=mel["stats"]["onsets"])
            t1 = time.time()
            chk = score_checks(tl, mel, None)
            r.update(seconds_score=round(time.time() - t1, 2), measures=chk["measures"],
                     measure_problems=len(chk["measure_problems"]),
                     music21=chk["music21"] if isinstance(chk["music21"], str) else chk["music21"]["ok"],
                     midi_vs_melody_ms=chk.get("midi_vs_melody_ms"), xml_bytes=chk["xml_bytes"], midi_bytes=chk["midi_bytes"])
            fails += bool(chk["measure_problems"])
        except Exception as e:  # noqa: BLE001
            fails += 1
            r["error"] = f"{type(e).__name__}: {e}"
        results["real"].append(r)
        log(f"  real {slug}: {r}")

    # thresholds
    for lv, rules in CP_M1.items():
        rows = [r for r in results["notes"] if r["level"] == lv and r["tracker"] == "swiftf0" and r["variant"] == "-"
                and r["song"] != "melody_l2_harm"]
        if not rows:
            continue
        tot = sum(r["chars"] for r in rows)
        pooled = {k: sum(r[k] * r["chars"] for r in rows) / tot for k in ("pitch", "octave", "onset", "onset1")}
        parts = []
        for k, thr in rules:
            if k == "octave_max":
                parts.append(f"octave {pct(pooled['octave'])} (≤ {pct(thr)}) {'OK' if pooled['octave'] <= thr else 'BELOW'}")
            else:
                parts.append(f"{k} {pct(pooled[k])} (≥ {pct(thr)}) {'OK' if pooled[k] >= thr else 'BELOW'}")
        log(f"CP-M1 {lv} (swiftf0, {', '.join(r['song'] for r in rows)}; {tot} chars): " + " | ".join(parts))
    out = a.json or work / "bench.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    log(f"wrote {out}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
