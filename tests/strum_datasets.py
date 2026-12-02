"""Score strum detection on external datasets (local only: no audio or annotation is committed).

    python tests/strum_datasets.py guitarset DIR [--download] [--mode comp|solo|all]
                                   [--styles BN,Funk,Jazz,Rock,SS] [--limit N] [--audio mic|mix]
                                   [--convert OUT] [--code DIR] [--json OUT] [-v]

GuitarSet (Q. Xi, R. Bittner, J. Pauwels, X. Ye, J. P. Bello, "GuitarSet: A Dataset for Guitar
Transcription", ISMIR 2018; https://zenodo.org/records/3371780, CC BY 4.0): 360 excerpts of
about 30 s of acoustic guitar, half accompaniment ("comp", the default here), recorded with a
hexaphonic pickup and annotated per string. It has no strum direction labels; the direction
of a stroke is derived from the order in which its strings start (docs/strum.md 標準答案格式與評估):

  stroke     notes of different strings whose onsets follow each other within GAP_S, the whole
             stroke within SPAN_S (a string cannot be hit twice in one stroke); time = first onset
  strum      >= 3 strings. Direction from the onset order: later on higher strings = down "D",
             later on lower strings = up "U" (least-squares slope of onset time on string index),
             only when the strings spread over >= MIN_SPREAD_S and the order is consistent
             (|Spearman rho| >= MIN_RHO); otherwise dir null (e.g. fingers plucking together)
  pluck      1-2 strings (arpeggio, bass notes, melody)
Bossa nova (BN) is played with the fingers: its "directions" are the order in which thumb and
fingers happen to land, not strums; the table also pools the strummed styles (Funk, Rock, SS).

DIR holds either the Zenodo zips (DIR/zip/annotation.zip, DIR/zip/audio_mono-mic.zip; read in
place, nothing is extracted) or extracted folders (any *.jams and *_mic.wav / *_mix.wav below
DIR). --download fetches the two zips (39 MB + 657 MB, MD5-checked) into DIR/zip.

Detection runs on the microphone recording (--audio mix: the pickup mix) with the bars from the
annotated beats (beat_position), i.e. L1 on a real guitar. Reported (pooled over the excerpts and
per style): stroke P / R / F1 against every stroke and pluck, strum F1 (truth = strums only;
predictions that hit a pluck are not counted either way), direction accuracy on the strums that
have a direction, and how often the pendulum rule (grid.pendulum) agrees with the derived
direction (a check of the derivation itself). --convert OUT writes every excerpt's strum truth
(docs/strum.md format) and bars for inspection.

klangio-gst-mm-2025 is not supported here: its data license is unconfirmed (PROGRESS.md).
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
GAP_S = 0.035          # next string of the same stroke starts within this of the previous one
SPAN_S = 0.080         # a whole stroke
MIN_SPREAD_S = 0.006   # strings spread at least this much for a direction
MIN_RHO = 0.8          # |Spearman rho| of onset time vs string index for a direction
ZENODO = "https://zenodo.org/records/3371780/files/{}?download=1"
FILES = {"annotation.zip": ("b39b78e63d3446f2e54ddb7a54df9b10", 39132574),
         "audio_mono-mic.zip": ("275966d6610ac34999b58426beb119c3", 656927981),
         "audio_mono-pickup_mix.zip": ("aecce79f425a44e2055e46f680e10f6a", 683145360)}
NAME_RE = re.compile(r"^(?P<player>\d\d)_(?P<style>[A-Za-z]+)(?P<n>\d)-(?P<tempo>\d+)-(?P<key>[A-G][#b]?)_(?P<mode>comp|solo)$")


# ------------------------------------------------------------------ files
def download(dest: Path, names, log=print):
    dest.mkdir(parents=True, exist_ok=True)
    for name in names:
        md5, size = FILES[name]
        p = dest / name
        if p.exists() and p.stat().st_size == size:
            log(f"  {name}: already there")
            continue
        log(f"  {name}: downloading {size / 1e6:.0f} MB ...")
        tmp = p.with_suffix(".part")
        h = hashlib.md5()
        req = urllib.request.Request(ZENODO.format(name), headers={"User-Agent": "strum-datasets/1"})
        with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
                h.update(chunk)
        if h.hexdigest() != md5:
            tmp.unlink()
            raise RuntimeError(f"{name}: MD5 mismatch")
        tmp.replace(p)


class Source:
    """GuitarSet files, from the Zenodo zips (read in place) or from extracted folders."""

    def __init__(self, root: Path, audio: str):
        self.suffix = "_mic.wav" if audio == "mic" else "_mix.wav"
        zdir = root / "zip"
        self.ann_zip = zipfile.ZipFile(zdir / "annotation.zip") if (zdir / "annotation.zip").exists() else None
        zname = "audio_mono-mic.zip" if audio == "mic" else "audio_mono-pickup_mix.zip"
        self.wav_zip = zipfile.ZipFile(zdir / zname) if (zdir / zname).exists() else None
        self.jams = {} if self.ann_zip else {p.stem: p for p in root.rglob("*.jams")}
        self.wavs = {} if self.wav_zip else {p.name[: -len(self.suffix)]: p for p in root.rglob("*" + self.suffix)}
        if self.ann_zip:
            self.jams = {Path(n).stem: n for n in self.ann_zip.namelist() if n.endswith(".jams")}
        if self.wav_zip:
            self.wavs = {Path(n).name[: -len(self.suffix)]: n for n in self.wav_zip.namelist() if n.endswith(self.suffix)}

    def names(self):
        return sorted(set(self.jams) & set(self.wavs))

    def jam(self, name) -> dict:
        raw = self.ann_zip.read(self.jams[name]) if self.ann_zip else Path(self.jams[name]).read_bytes()
        return json.loads(raw)

    def audio(self, name):
        import soundfile as sf

        src = io.BytesIO(self.wav_zip.read(self.wavs[name])) if self.wav_zip else str(self.wavs[name])
        y, sr = sf.read(src, dtype="float32", always_2d=False)
        return (y.mean(1) if y.ndim == 2 else y), sr


def _obs(ann: dict) -> list[dict]:
    """JAMS observations as a list of {time, duration, value} (both JAMS layouts)."""
    d = ann.get("data", [])
    if isinstance(d, dict):
        return [{"time": t, "duration": u, "value": v} for t, u, v in zip(d["time"], d["duration"], d["value"])]
    return d


# ------------------------------------------------------------------ truth from the annotations
def _spearman(a, b) -> float:
    ra, rb = np.argsort(np.argsort(a)), np.argsort(np.argsort(b))
    if np.std(ra) == 0 or np.std(rb) == 0:
        return 0.0
    return float(np.corrcoef(ra, rb)[0, 1])


def strokes_from_jams(jam: dict) -> list[dict]:
    """Strokes (docs/strum.md truth format) from the per-string notes of a GuitarSet JAMS."""
    notes = []
    for a in jam["annotations"]:
        if a["namespace"] == "note_midi":
            s = int(a["annotation_metadata"]["data_source"])  # 0 = low E ... 5 = high E
            notes += [(float(o["time"]), s) for o in _obs(a)]
    notes.sort()
    clusters = []
    for t, s in notes:
        c = clusters[-1] if clusters else None
        if c and t - c[-1][0] <= GAP_S and t - c[0][0] <= SPAN_S and s not in {x[1] for x in c}:
            c.append((t, s))
        else:
            clusters.append([(t, s)])
    out = []
    for c in clusters:
        t = np.array([x[0] for x in c])
        s = np.array([x[1] for x in c], float)
        st = {"time": round(float(t.min()), 4), "strings": len(c)}
        if len(c) >= 3:
            slope = float(np.polyfit(s, t, 1)[0])
            rho = _spearman(s, t)
            spread = float(t.max() - t.min())
            d = None
            if spread >= MIN_SPREAD_S and abs(rho) >= MIN_RHO:
                d = "D" if slope > 0 else "U"
            st.update(dir=d, kind="strum", spread_ms=round(1000 * spread, 1))
        else:
            st.update(dir=None, kind="pluck")
        out.append(st)
    return out


def bars_from_jams(jam: dict) -> tuple[list[dict], int]:
    """Timeline-like bars from the beat_position annotation (the players followed a click)."""
    beats = []
    for a in jam["annotations"]:
        if a["namespace"] == "beat_position":
            beats = [(float(o["time"]), o["value"]) for o in _obs(a)]
            break
    beats.sort(key=lambda x: x[0])
    if len(beats) < 2:
        return [], 4
    ts = int(np.bincount([int(v["num_beats"]) for _, v in beats]).argmax())
    ibi = float(np.median(np.diff([t for t, _ in beats])))
    groups = []
    for t, v in beats:
        if not groups or v["measure"] != groups[-1]["measure"]:
            groups.append({"measure": v["measure"], "beats": [], "first_pos": int(v["position"])})
        groups[-1]["beats"].append(t)
    bars = []
    for k, g in enumerate(groups):
        end = groups[k + 1]["beats"][0] if k + 1 < len(groups) else g["beats"][-1] + ibi
        b = {"index": k, "start": g["beats"][0], "end": end, "beats": g["beats"],
             "bpm": round(60 / ibi, 1), "chord": "N", "chord_changes": [{"at_beat": 0, "chord": "N"}]}
        if g["first_pos"] > 1:
            b.update(beat_offset=g["first_pos"] - 1, pickup=True)
        bars.append(b)
    return bars, ts


# ------------------------------------------------------------------ scoring
def strum_scores(truth: list[dict], pred: list[dict], tol: float, E) -> dict:
    """Strum-only detection: truth = strums; predictions matched to a pluck are left out."""
    m = E.match(truth, pred, tol)
    tp = sum(1 for i, _, _ in m if truth[i]["kind"] == "strum")
    on_pluck = sum(1 for i, _, _ in m if truth[i]["kind"] != "strum")
    nt = sum(1 for s in truth if s["kind"] == "strum")
    npred = len(pred) - on_pluck
    return {"truth": nt, "pred": npred, "matched": tp}


def _f1(c):
    p = c["matched"] / c["pred"] if c["pred"] else 0.0
    r = c["matched"] / c["truth"] if c["truth"] else 0.0
    return p, r, (2 * p * r / (p + r) if p + r else 0.0)


def guitarset(a, log=print):
    if a.download:
        download(a.dir / "zip", ["annotation.zip", "audio_mono-mic.zip" if a.audio == "mic" else "audio_mono-pickup_mix.zip"], log)
    sys.path.insert(0, str((a.code or ROOT).resolve()))
    from autostrum import grid as G
    from autostrum import strum as S

    sys.path.insert(1, str(ROOT / "tests"))
    import strum_eval as E

    src = Source(a.dir, a.audio)
    names = []
    for n in src.names():
        mm = NAME_RE.match(n)
        if not mm or (a.mode != "all" and mm["mode"] != a.mode):
            continue
        if a.styles and mm["style"] not in a.styles:
            continue
        names.append((n, mm["style"]))
    if a.limit:
        names = names[: a.limit]
    if not names:
        raise SystemExit(f"no GuitarSet excerpts found in {a.dir} (need annotation + {a.audio} audio; --download?)")
    log(f"GuitarSet: {len(names)} excerpts ({a.mode}, {a.audio}), detector {S.BACKEND} from {a.code or ROOT}")
    if a.convert:
        a.convert.mkdir(parents=True, exist_ok=True)
    per, quiet = [], (lambda *x, **k: None)
    t0 = time.time()
    for n, style in names:
        jam = src.jam(n)
        truth_strokes = strokes_from_jams(jam)
        bars, ts = bars_from_jams(jam)
        if not bars:
            log(f"  {n}: no beats, skipped")
            continue
        truth = {"version": 1, "source": f"GuitarSet {n} (CC BY 4.0; direction from the string onset order)",
                 "time_signature": ts, "strums": truth_strokes, "sections": []}
        if a.convert:
            (a.convert / f"{n}.strum_truth.json").write_text(
                json.dumps(dict(truth, bars=bars), ensure_ascii=False, indent=1), encoding="utf-8")
        y, sr = src.audio(n)
        res = S.detect_strums(y, bars, ts, sr=sr, presence=None, log=quiet)
        tl = {"time_signature": ts, "bars": [dict(b, strum=r.to_json()) for b, r in zip(bars, res.bars)]}
        ev = E.evaluate(tl, truth, a.tol)
        pred = E.load_pred(tl)["strums"]
        sc = strum_scores(E.load_truth(truth)["strums"], pred, a.tol, E)
        # pendulum check of the derived directions: strums on a slot of the detected grid
        pend = [0, 0]
        for st in truth_strokes:
            if st.get("dir") not in ("D", "U"):
                continue
            bi = G.bar_at(bars, st["time"])
            (k, _), = G.quantize([st["time"]], bars[bi], res.grid, ts, tol=0.25)
            if k is not None:
                pend[0] += 1
                pend[1] += G.pendulum(res.grid, k) == st["dir"]
        per.append({"name": n, "style": style, "result": ev, "strum": sc, "pendulum": pend, "grid": res.grid})
        if a.verbose:
            k = ev["strokes"]
            log(f"  {n:<24} F1 {E.fmt(k['f1'])}  strum F1 {E.fmt(_f1(sc)[2])}  dir "
                f"{E.fmt(k['direction']['accuracy'])} of {k['direction']['n']}  grid {res.grid}")
    log(f"  ({time.time() - t0:.0f} s)")

    def summary(items):
        r = E.pool([x["result"] for x in items])
        sc = {k: sum(x["strum"][k] for x in items) for k in ("truth", "pred", "matched")}
        pend = [sum(x["pendulum"][0] for x in items), sum(x["pendulum"][1] for x in items)]
        return r, sc, pend

    rows = []
    groups = [(st, {st}) for st in sorted({x["style"] for x in per})]
    if len(groups) > 1:
        strummed = {"Funk", "Rock", "SS"} & {x["style"] for x in per}
        if len(strummed) > 1:
            groups.append(("strummed (" + "+".join(sorted(strummed)) + ")", strummed))
        groups.append(("all", {x["style"] for x in per}))
    for style, members in groups:
        items = [x for x in per if x["style"] in members]
        r, sc, pend = summary(items)
        k, d = r["strokes"], r["strokes"]["direction"]
        rows.append({"style": style, "excerpts": len(items), "strokes_f1": k["f1"], "precision": k["precision"],
                     "recall": k["recall"], "strum_f1": _f1(sc)[2], "direction": d["accuracy"],
                     "down": d["down"], "up": d["up"], "dir_n": d["n"], "truth_strums": sc["truth"],
                     "pendulum_agrees": pend[1] / pend[0] if pend[0] else None,
                     "mean_abs_dt_ms": k["mean_abs_dt_ms"]})
    print()
    print("| style | excerpts | strokes F1 | P | R | strum F1 | direction | D | U | dir n | pendulum = derived | mean abs dt |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        print(f"| {r['style']} | {r['excerpts']} | {E.fmt(r['strokes_f1'])} | {E.fmt(r['precision'])} | "
              f"{E.fmt(r['recall'])} | {E.fmt(r['strum_f1'])} | {E.fmt(r['direction'])} | {E.fmt(r['down'])} | "
              f"{E.fmt(r['up'])} | {r['dir_n']} | {E.fmt(r['pendulum_agrees'])} | "
              f"{E.fmt(r['mean_abs_dt_ms'], False)} ms |")
    allr = rows[-1]
    print(f"\nCP2 GuitarSet {a.mode} (L1): strum F1 {E.fmt(allr['strum_f1'])} "
          f"{'ok' if allr['strum_f1'] >= 0.85 else 'BELOW'} (>= 85%), direction {E.fmt(allr['direction'])} "
          f"{'ok' if (allr['direction'] or 0) >= 0.75 else 'BELOW'} (>= 75%)")
    if a.json:
        a.json.write_text(json.dumps({"rows": rows, "excerpts": [{k: v for k, v in x.items() if k != "result"}
                                                                  for x in per]}, indent=1, default=float),
                          encoding="utf-8")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="dataset", required=True)
    g = sub.add_parser("guitarset", help="GuitarSet (CC BY 4.0)")
    g.add_argument("dir", type=Path, help="GuitarSet folder (zips in DIR/zip, or extracted files)")
    g.add_argument("--download", action="store_true", help="fetch the annotation and audio zips into DIR/zip")
    g.add_argument("--mode", default="comp", choices=["comp", "solo", "all"])
    g.add_argument("--styles", type=lambda s: [x for x in s.split(",") if x], default=None,
                   help="comma list of BN, Funk, Jazz, Rock, SS")
    g.add_argument("--audio", default="mic", choices=["mic", "mix"], help="microphone or pickup mix recording")
    g.add_argument("--limit", type=int, default=0)
    g.add_argument("--tol", type=float, default=0.05)
    g.add_argument("--convert", type=Path, help="write each excerpt's strum truth + bars here")
    g.add_argument("--code", type=Path, help="score the autostrum/ of this folder (another worktree)")
    g.add_argument("--json", type=Path)
    g.add_argument("-v", "--verbose", action="store_true")
    k = sub.add_parser("klangio", help="not supported (license unconfirmed)")
    k.add_argument("dir", nargs="?")
    a = ap.parse_args(argv)
    if a.dataset == "klangio":
        print("klangio-gst-mm-2025: not supported until its data license is confirmed (PROGRESS.md).")
        return 2
    return guitarset(a)


if __name__ == "__main__":
    sys.exit(main())
