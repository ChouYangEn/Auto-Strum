"""Score strum analysis against a strum truth file, and check the timeline's strum fields.

    python tests/strum_eval.py PRED TRUTH [--tol 0.05] [--json OUT] [-v]
    python tests/strum_eval.py PRED --schema-only

PRED   a timeline.json (bars[i].strum.events, sections[i].strum; docs/strum.md), or another
       truth file (its strums / sections are used as the prediction: truth vs itself = 100 %)
TRUTH  strum truth (docs/strum.md "標準答案格式"):
       {"time_signature": 4,
        "strums":   [{"time": 1.0, "dir": "D", "kind": "strum"}, ...],     kind: strum | mute | pluck
        "sections": [{"name": "Verse", "start": 6.1, "end": 26.9, "pattern": "D-DU-UDU", "grid": 8}],
        "regions":  [[start, end], ...]}   optional: only these spans were labelled
       ("mute": true on a stroke is read as kind "mute".)

Metrics
  strokes    one-to-one matching within --tol (default 50 ms, as in the literature):
             precision / recall / F1, mean |dt|
  direction  matched strokes whose truth has a direction: share with the same D / U (and per
             direction: how many truth D / U strokes kept their direction)
  mute       matched strokes: mute precision / recall (reported only)
  sections   every truth section against the predicted sections that overlap it (weighted by
             the overlap): slot accuracy of the analyser's guess (`detected`, or the pattern of an
             auto section; sections without a guess are left out and counted in "guessed"), slot
             accuracy of what the player shows (strum_user > auto > the song's default), grid hit
             rate, and the shown accuracy split by what was shown: auto high / auto medium /
             preset (the default) / user (calibration: high should beat medium)
  schema     the timeline's strum fields follow docs/strum.md (exit code 1 if not)
Slot accuracy compares symbols (D U X B -) slot by slot; when the grids differ, both patterns
are laid on the common finer grid and every position where either has a slot counts.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from autostrum import grid as G  # noqa: E402
from autostrum.strum import KINDS, STYLES  # noqa: E402
from autostrum.strum_pattern import LEVELS, REASONS, resolve_section_strum  # noqa: E402

PAT_RE = re.compile(r"^[DUXB-]+$")
PLAYER_PAT_RE = re.compile(r"^[DUBX-]{2,16}$", re.I)  # player.html checkTL() for the song default


# ------------------------------------------------------------------ loading
def load_truth(d: dict) -> dict:
    strums = []
    for s in d.get("strums", []):
        kind = s.get("kind") or ("mute" if s.get("mute") else "strum")
        strums.append({"time": float(s["time"]), "dir": s.get("dir"), "kind": kind})
    strums.sort(key=lambda s: s["time"])
    return {"ts": int(d.get("time_signature", 4)), "strums": strums,
            "sections": d.get("sections", []), "regions": d.get("regions")}


def load_pred(d: dict) -> dict:
    """Prediction from a timeline (or from a truth file)."""
    if "bars" not in d:  # a truth file used as the prediction
        t = load_truth(d)
        secs = [{"name": s.get("name"), "start": s["start"], "end": s["end"],
                 "strum": {"pattern": s["pattern"], "grid": s.get("grid", G.DEFAULT_GRID), "source": "auto",
                           "confidence": 1.0, "level": "high", "detected": s["pattern"]}}
                for s in t["sections"]]
        return {"ts": t["ts"], "strums": t["strums"], "sections": secs, "default": "D-DU-UDU"}
    strums = []
    for b in d.get("bars", []):
        for e in (b.get("strum") or {}).get("events", []):
            strums.append({"time": float(e["t"]), "dir": e.get("dir"), "kind": e.get("kind", "strum"),
                           "conf": e.get("conf")})
    strums.sort(key=lambda s: s["time"])
    return {"ts": int(d.get("time_signature", 4)), "strums": strums, "sections": d.get("sections", []),
            "default": d.get("strum") or "D-DU-UDU"}


def in_regions(t, regions):
    return regions is None or any(a <= t <= b for a, b in regions)


# ------------------------------------------------------------------ strokes
def match(truth, pred, tol):
    """One-to-one matching, closest pairs first. Returns [(i_truth, j_pred, dt)]."""
    tt = np.array([s["time"] for s in truth])
    pairs = []
    for j, p in enumerate(pred):
        lo, hi = np.searchsorted(tt, p["time"] - tol), np.searchsorted(tt, p["time"] + tol, side="right")
        pairs += [(abs(tt[i] - p["time"]), i, j) for i in range(lo, hi)]
    pairs.sort()
    ut, up, out = set(), set(), []
    for d, i, j in pairs:
        if i not in ut and j not in up:
            ut.add(i)
            up.add(j)
            out.append((i, j, pred[j]["time"] - truth[i]["time"]))
    return out


def stroke_metrics(truth, pred, tol):
    m = match(truth, pred, tol)
    nt, np_, nm = len(truth), len(pred), len(m)
    p = nm / np_ if np_ else 0.0
    r = nm / nt if nt else 0.0
    f1 = 2 * p * r / (p + r) if p + r else 0.0
    out = {"truth": nt, "pred": np_, "matched": nm, "precision": p, "recall": r, "f1": f1,
           "mean_abs_dt_ms": float(np.mean([abs(d) for *_, d in m]) * 1000) if m else None}
    # direction
    dm = [(truth[i]["dir"], pred[j]["dir"]) for i, j, _ in m if truth[i]["dir"] in ("D", "U")]
    out["direction"] = {
        "n": len(dm),
        "accuracy": float(np.mean([a == b for a, b in dm])) if dm else None,
        "down": float(np.mean([b == "D" for a, b in dm if a == "D"])) if any(a == "D" for a, _ in dm) else None,
        "up": float(np.mean([b == "U" for a, b in dm if a == "U"])) if any(a == "U" for a, _ in dm) else None,
    }
    tm = sum(1 for s in truth if s["kind"] == "mute")
    pm = [(truth[i]["kind"] == "mute", pred[j]["kind"] == "mute") for i, j, _ in m]
    tp = sum(1 for a, b in pm if a and b)
    npm = sum(1 for _, b in pm if b)
    out["mute"] = {"truth": tm, "pred_matched": npm,
                   "precision": tp / npm if npm else None, "recall": tp / tm if tm else None}
    return out


# ------------------------------------------------------------------ sections
def slot_accuracy(tp, tg, pp, pg, ts):
    """(exact symbol accuracy, stroke-vs-rest accuracy) of pattern pp on grid pg against tp on tg."""
    a, b = G.per_beat(tg), G.per_beat(pg)
    L = a * b // math.gcd(a, b)
    T, P, on = {}, {}, set()
    for k in range(ts * a):
        T[k * (L // a)] = G.pattern_at(tp, k)
        on.add(k * (L // a))
    for k in range(ts * b):
        P[k * (L // b)] = G.pattern_at(pp, k)
        on.add(k * (L // b))
    exact = [T.get(i, "-") == P.get(i, "-") for i in on]
    hit = [(T.get(i, "-") != "-") == (P.get(i, "-") != "-") for i in on]
    return float(np.mean(exact)), float(np.mean(hit))


def section_metrics(truth, pred, ts):
    """Every truth section against the predicted sections that overlap it, weighted by the
    overlap (so the scores are per unit of time, whatever the two section splits are)."""
    rows, pairs = [], []  # pairs: (weight, detected_acc | None, shown_acc, grid_ok | None, level)
    for s in truth["sections"]:
        if not s.get("pattern"):
            continue
        tg = int(s.get("grid") or G.grid_of_pattern(s["pattern"], ts) or G.DEFAULT_GRID)
        mine = []
        for p in pred["sections"]:
            w = min(s["end"], p["end"]) - max(s["start"], p["start"])
            if w <= 0:
                continue
            st = p.get("strum") if isinstance(p.get("strum"), dict) else None
            det = dg = da = None
            if st and (st.get("detected") is not None or st.get("source") == "auto"):  # the analyser guessed
                det = st.get("detected") or st.get("pattern")
                dg = int((st.get("detected_grid") if st.get("detected") else None) or st.get("grid") or G.DEFAULT_GRID)
                da = slot_accuracy(s["pattern"], tg, det, dg, ts)[0]
            shown = resolve_section_strum(p, pred["default"], ts)
            sa = slot_accuracy(s["pattern"], tg, shown["pattern"], shown["grid"], ts)[0]
            level = {"user": "user", "preset": "preset"}.get(shown["source"]) or (st or {}).get("level", "low")
            mine.append((w, da, sa, None if dg is None else dg == tg, level, p, det, dg, shown))
        pairs += [m[:5] for m in mine]
        if not mine:
            rows.append({"name": s.get("name"), "truth": s["pattern"], "grid": tg})
            continue
        main = max(mine, key=lambda m: m[0])
        tw = sum(m[0] for m in mine)
        wavg = (lambda i: sum(m[0] * m[i] for m in mine if m[i] is not None) /
                (sum(m[0] for m in mine if m[i] is not None) or 1) if any(m[i] is not None for m in mine) else None)
        rows.append({"name": s.get("name"), "truth": s["pattern"], "grid": tg, "pred_sections": len(mine),
                     "main": main[5].get("label") or main[5].get("name"), "detected": main[6],
                     "detected_grid": main[7], "shown": main[8]["pattern"], "source": main[8]["source"],
                     "level": main[4], "detected_acc": wavg(1), "shown_acc": wavg(2), "covered": tw})

    def wmean(items):
        items = [(w, v) for w, v in items if v is not None]
        return float(sum(w * v for w, v in items) / sum(w for w, _ in items)) if items else None

    total = sum(p[0] for p in pairs)
    return {"n": len(rows),
            "guessed": sum(p[0] for p in pairs if p[1] is not None) / total if total else None,
            "detected_acc": wmean([(p[0], p[1]) for p in pairs]),
            "shown_acc": wmean([(p[0], p[2]) for p in pairs]),
            "grid_acc": wmean([(p[0], None if p[3] is None else float(p[3])) for p in pairs]),
            "by_level": {lv: wmean([(p[0], p[2]) for p in pairs if p[4] == lv])
                         for lv in ("high", "medium", "low", "preset", "user") if any(p[4] == lv for p in pairs)},
            "rows": rows}


# ------------------------------------------------------------------ schema (docs/strum.md)
def validate_timeline(tl: dict) -> list[str]:
    """Problems with the strum fields of a timeline ([] = follows docs/strum.md)."""
    errs = []
    ts = int(tl.get("time_signature", 4) or 4)
    bars = tl.get("bars", [])

    def num(v, lo=0.0, hi=1.0):
        return isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi

    if "strum" in tl and not (isinstance(tl["strum"], str) and PLAYER_PAT_RE.match(tl["strum"])):
        errs.append(f"strum: {tl['strum']!r} is not a 2-16 slot D/U/B/X/- pattern (player.html drops it)")
    sa = tl.get("strum_analysis")
    if sa is not None:
        if not isinstance(sa, dict):
            return errs + ["strum_analysis: not an object"]
        if sa.get("version") != 1:
            errs.append("strum_analysis.version != 1")
        if sa.get("source") not in ("guitar_stem", "none"):
            errs.append(f"strum_analysis.source {sa.get('source')!r}")
        for k in ("guitar_presence", "guitar_share", "guitar_activity"):
            if k in sa and not num(sa[k]):
                errs.append(f"strum_analysis.{k} not in 0..1")
        if sa.get("source") == "none" and sa.get("reason") not in ("no_guitar", "error"):
            errs.append(f"strum_analysis.reason {sa.get('reason')!r} for source none")
        if sa.get("source") == "guitar_stem":
            if sa.get("grid") not in G.GRIDS:
                errs.append(f"strum_analysis.grid {sa.get('grid')!r}")
            if any("strum" not in b for b in bars):
                errs.append("strum_analysis.source is guitar_stem but some bars have no strum")
        elif any("strum" in b for b in bars):
            errs.append("bars[].strum present but strum_analysis.source is not guitar_stem")
        if any("strum" not in s for s in tl.get("sections", [])):
            errs.append("strum_analysis present but some sections have no strum")
    elif any("strum" in b for b in bars) or any("strum" in s for s in tl.get("sections", [])):
        errs.append("strum fields without strum_analysis")

    for i, s in enumerate(tl.get("sections", [])):
        st = s.get("strum")
        where = f"sections[{i}]"
        if st is not None:
            if not isinstance(st, dict):
                errs.append(f"{where}.strum not an object")
                continue
            p, g = st.get("pattern"), st.get("grid")
            if g not in G.GRIDS:
                errs.append(f"{where}.strum.grid {g!r}")
            if not (isinstance(p, str) and PAT_RE.match(p)):
                errs.append(f"{where}.strum.pattern {p!r}")
            elif st.get("source") == "auto" and g in G.GRIDS and len(p) != G.slots_per_bar(g, ts):
                errs.append(f"{where}.strum.pattern has {len(p)} slots, grid {g} in {ts}/4 has "
                            f"{G.slots_per_bar(g, ts)}")
            if st.get("source") not in ("auto", "preset"):
                errs.append(f"{where}.strum.source {st.get('source')!r}")
            if not num(st.get("confidence")):
                errs.append(f"{where}.strum.confidence not in 0..1")
            if st.get("level") not in LEVELS:
                errs.append(f"{where}.strum.level {st.get('level')!r}")
            if st.get("style") not in STYLES:
                errs.append(f"{where}.strum.style {st.get('style')!r}")
            if st.get("source") == "preset" and st.get("reason") not in REASONS:
                errs.append(f"{where}.strum.reason {st.get('reason')!r}")
            d = st.get("detected")
            if d is not None and not (isinstance(d, str) and PAT_RE.match(d)):
                errs.append(f"{where}.strum.detected {d!r}")
            if "detected_grid" in st and st["detected_grid"] not in G.GRIDS:
                errs.append(f"{where}.strum.detected_grid {st['detected_grid']!r}")
        u = s.get("strum_user")
        if u is not None:
            up = u if isinstance(u, str) else (u.get("pattern") if isinstance(u, dict) else None)
            if not (isinstance(up, str) and PAT_RE.match(up)):
                errs.append(f"{where}.strum_user {u!r}")
            elif isinstance(u, dict) and u.get("grid") is not None and u["grid"] not in G.GRIDS:
                errs.append(f"{where}.strum_user.grid {u['grid']!r}")

    for i, b in enumerate(bars):
        st = b.get("strum")
        if st is None:
            continue
        where = f"bars[{i}].strum"
        g = st.get("grid")
        if g not in G.GRIDS:
            errs.append(f"{where}.grid {g!r}")
            continue
        n = G.bar_slot_count(b, g, ts)
        if not num(st.get("conf")):
            errs.append(f"{where}.conf not in 0..1")
        if st.get("style") not in STYLES:
            errs.append(f"{where}.style {st.get('style')!r}")
        p = st.get("pattern")
        if not (isinstance(p, str) and PAT_RE.match(p) and len(p) == n):
            errs.append(f"{where}.pattern {p!r} (expected {n} slots)")
        last = -1e9
        for j, e in enumerate(st.get("events", [])):
            w = f"{where}.events[{j}]"
            t = e.get("t")
            if not isinstance(t, (int, float)) or not (b["start"] - 0.1 <= t <= b["end"] + 0.1):
                errs.append(f"{w}.t {t!r} outside the bar")
            elif t < last:
                errs.append(f"{w} not in time order")
            else:
                last = t
            if not (isinstance(e.get("slot"), int) and 0 <= e["slot"] < n):
                errs.append(f"{w}.slot {e.get('slot')!r} (bar has {n})")
            if e.get("kind") not in KINDS:
                errs.append(f"{w}.kind {e.get('kind')!r}")
            if e.get("dir") not in ("D", "U") and not (e.get("dir") is None and e.get("kind") == "pluck"):
                errs.append(f"{w}.dir {e.get('dir')!r}")
            if not num(e.get("conf")):
                errs.append(f"{w}.conf not in 0..1")
            if "vel" in e and not num(e["vel"]):
                errs.append(f"{w}.vel not in 0..1")
    return errs


# ------------------------------------------------------------------ main
def fmt(v, pct=True):
    if v is None:
        return "-"
    return f"{100 * v:.1f}%" if pct else f"{v:.1f}"


def evaluate(pred_doc: dict, truth_doc: dict, tol: float = 0.05) -> dict:
    truth, pred = load_truth(truth_doc), load_pred(pred_doc)
    ts = truth["ts"]
    regions = truth["regions"]
    ps = [s for s in pred["strums"] if in_regions(s["time"], regions)]
    ts_ = [s for s in truth["strums"] if in_regions(s["time"], regions)]
    return {"tol": tol, "strokes": stroke_metrics(ts_, ps, tol), "sections": section_metrics(truth, pred, ts)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pred", type=Path)
    ap.add_argument("truth", type=Path, nargs="?")
    ap.add_argument("--tol", type=float, default=0.05, help="stroke matching tolerance in seconds")
    ap.add_argument("--json", type=Path, help="write the metrics here")
    ap.add_argument("--schema-only", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)

    pred_doc = json.loads(a.pred.read_text(encoding="utf-8"))
    errs = validate_timeline(pred_doc) if "bars" in pred_doc else []
    print(f"schema     {'OK' if not errs else f'{len(errs)} problem(s)'}")
    for e in errs[:20]:
        print(f"  - {e}")
    if a.schema_only or a.truth is None:
        return 1 if errs else 0

    res = evaluate(pred_doc, json.loads(a.truth.read_text(encoding="utf-8")), a.tol)
    sa = pred_doc.get("strum_analysis") or {}
    if sa:
        print(f"analysis   source {sa.get('source')}  backend {sa.get('backend')}  "
              f"guitar presence {sa.get('guitar_presence')}  share {sa.get('guitar_share')}"
              + (f"  reason {sa['reason']}" if sa.get("reason") else ""))
    k = res["strokes"]
    print(f"strokes    F1 {fmt(k['f1'])}  P {fmt(k['precision'])}  R {fmt(k['recall'])}  "
          f"(truth {k['truth']}, pred {k['pred']}, matched {k['matched']}, tol {1000 * a.tol:.0f} ms, "
          f"mean |dt| {fmt(k['mean_abs_dt_ms'], False)} ms)")
    d = k["direction"]
    print(f"direction  {fmt(d['accuracy'])}  (D {fmt(d['down'])} / U {fmt(d['up'])}, {d['n']} matched)")
    m = k["mute"]
    print(f"mute       P {fmt(m['precision'])}  R {fmt(m['recall'])}  (truth {m['truth']}, pred {m['pred_matched']})")
    s = res["sections"]
    print(f"sections   slot accuracy: detected {fmt(s['detected_acc'])} (guessed {fmt(s['guessed'])} of the time)"
          f" / shown {fmt(s['shown_acc'])}  "
          f"grid {fmt(s['grid_acc'])}  ({s['n']} truth sections; shown by level: "
          + ", ".join(f"{lv} {fmt(v)}" for lv, v in s["by_level"].items()) + ")")
    if a.verbose:
        for r in s["rows"]:
            if "main" not in r:
                print(f"  {str(r['name']):<12} truth {r['truth']} ({r['grid']})  no predicted section")
                continue
            print(f"  {str(r['name']):<12} truth {r['truth']} ({r['grid']})  vs {r['pred_sections']} section(s), "
                  f"mostly {r['main']}: detected {r['detected']} ({r['detected_grid']})  shown {r['shown']} "
                  f"{r['source']}/{r['level']}  -> detected {fmt(r['detected_acc'])}, shown {fmt(r['shown_acc'])}")
    if a.json:
        a.json.write_text(json.dumps(dict(res, schema_errors=errs), ensure_ascii=False, indent=1), encoding="utf-8")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
