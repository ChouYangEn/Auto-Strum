"""Score strum analysis against a strum truth file, and check the timeline's strum fields.

    python tests/strum_eval.py PRED TRUTH [--tol 0.05] [--json OUT] [-v]
    python tests/strum_eval.py PRED --schema-only
    python tests/strum_eval.py --pool A.json B.json ...    pool results saved with --json

PRED   a timeline.json (bars[i].strum.events, sections[i].strum; docs/strum.md), or another
       truth file (its strums / sections are used as the prediction: truth vs itself = 100 %)
TRUTH  strum truth (docs/strum.md "標準答案格式"):
       {"time_signature": 4,
        "strums":   [{"time": 1.0, "dir": "D", "kind": "strum"}, ...],     kind: strum | mute | pluck
        "sections": [{"name": "Verse", "start": 6.1, "end": 26.9, "pattern": "D-DU-UDU", "grid": 8,
                      "style": "strum"}],     style optional: strum | arpeggio | mixed | none
        "regions":  [[start, end], ...]}   optional: only these spans were labelled
       ("mute": true on a stroke is read as kind "mute"; a section without a pattern, e.g. an
       arpeggio or a stretch without guitar, only counts for the style.)

Metrics
  strokes    one-to-one matching within --tol (default 50 ms, as in the literature):
             precision / recall / F1, mean |dt|, recall per truth kind (strum / mute / pluck)
  direction  matched strokes whose truth has a direction: share with the same D / U (and per
             direction: how many truth D / U strokes kept their direction)
  mute       matched strokes: mute precision / recall (reported only)
  sections   every truth section against the predicted sections that overlap it (weighted by
             the overlap): slot accuracy of the analyser's guess (`detected`, or the pattern of an
             auto section; sections without a guess are left out and counted in "guessed"), slot
             accuracy of what the player shows (strum_user > auto > the song's default), grid hit
             rate, and the shown accuracy split by what was shown: auto high / auto medium /
             preset (the default) / user (calibration: high should beat medium);
             style: share of the time (truth sections with a style) where the predicted
             section's strum.style agrees (arpeggio found as arpeggio, no guitar as none ...)
  schema     the timeline's strum fields follow docs/strum.md (exit code 1 if not)
Slot accuracy compares symbols (D U X B -) slot by slot; when the grids differ, both patterns
are laid on the common finer grid and every position where either has a slot counts.

pool() adds several results up (strokes and directions are counted over all songs, section
scores weighted by time) and table() prints them side by side; tests/strum_bench.py uses both.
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
from karastrum import grid as G  # noqa: E402
from karastrum.strum import KINDS, STYLES  # noqa: E402
from karastrum.strum_pattern import LEVELS, REASONS, resolve_section_strum  # noqa: E402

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
                 "strum": ({"pattern": s["pattern"], "grid": s.get("grid", G.DEFAULT_GRID), "source": "auto",
                            "confidence": 1.0, "level": "high", "style": s.get("style", "strum"),
                            "detected": s["pattern"]} if s.get("pattern") else
                           {"pattern": "D-DU-UDU", "grid": 8, "source": "preset", "confidence": 0.0,
                            "level": "low", "style": s.get("style", "none"), "detected": None,
                            "reason": "arpeggio" if s.get("style") == "arpeggio" else "no_strokes"})}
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
        "correct": sum(a == b for a, b in dm),
        "n_down": sum(a == "D" for a, _ in dm), "down_ok": sum(a == b == "D" for a, b in dm),
        "n_up": sum(a == "U" for a, _ in dm), "up_ok": sum(a == b == "U" for a, b in dm),
    }
    tm = sum(1 for s in truth if s["kind"] == "mute")
    pm = [(truth[i]["kind"] == "mute", pred[j]["kind"] == "mute") for i, j, _ in m]
    tp = sum(1 for a, b in pm if a and b)
    npm = sum(1 for _, b in pm if b)
    out["mute"] = {"truth": tm, "pred_matched": npm, "tp": tp,
                   "precision": tp / npm if npm else None, "recall": tp / tm if tm else None}
    hit = {i for i, _, _ in m}
    out["by_kind"] = {}
    for kind in sorted({s["kind"] for s in truth}):
        idx = [i for i, s in enumerate(truth) if s["kind"] == kind]
        out["by_kind"][kind] = {"truth": len(idx), "matched": sum(i in hit for i in idx),
                                "recall": sum(i in hit for i in idx) / len(idx)}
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


LEVEL_ORDER = ("high", "medium", "low", "preset", "user")
MIN_OVERLAP = 0.01  # s


def _new_sums() -> dict:
    """Time-weighted sums behind the section scores (added up by pool())."""
    return {"w": 0.0, "w_det": 0.0, "det": 0.0, "shown": 0.0, "w_grid": 0.0, "grid": 0.0,
            "level": {}, "style": {}}


def _add_sums(a: dict, b: dict) -> dict:
    out = {k: a[k] + b[k] for k in ("w", "w_det", "det", "shown", "w_grid", "grid")}
    for k in ("level", "style"):
        out[k] = {x: [a[k].get(x, [0.0, 0.0])[0] + b[k].get(x, [0.0, 0.0])[0],
                      a[k].get(x, [0.0, 0.0])[1] + b[k].get(x, [0.0, 0.0])[1]] for x in {*a[k], *b[k]}}
    return out


def _section_scores(S: dict) -> dict:
    sw = sum(v[0] for v in S["style"].values())
    return {"guessed": S["w_det"] / S["w"] if S["w"] else None,
            "detected_acc": S["det"] / S["w_det"] if S["w_det"] else None,
            "shown_acc": S["shown"] / S["w"] if S["w"] else None,
            "grid_acc": S["grid"] / S["w_grid"] if S["w_grid"] else None,
            "by_level": {lv: S["level"][lv][1] / S["level"][lv][0] for lv in LEVEL_ORDER
                         if lv in S["level"] and S["level"][lv][0]},
            "style_acc": sum(v[1] for v in S["style"].values()) / sw if sw else None,
            "by_style": {k: v[1] / v[0] for k, v in sorted(S["style"].items()) if v[0]}}


def section_metrics(truth, pred, ts):
    """Every truth section against the predicted sections that overlap it, weighted by the
    overlap (so the scores are per unit of time, whatever the two section splits are). Sections
    with a pattern count for the slot accuracies, sections with a style for the style score."""
    rows, S = [], _new_sums()
    for s in truth["sections"]:
        tp, tstyle = s.get("pattern"), s.get("style")
        if not tp and not tstyle:
            continue
        tg = int(s.get("grid") or (G.grid_of_pattern(tp, ts) if tp else None) or G.DEFAULT_GRID)
        mine = []
        for p in pred["sections"]:
            w = min(s["end"], p["end"]) - max(s["start"], p["start"])
            if w <= MIN_OVERLAP:  # rounding at section edges (truth files keep 3 decimals) is not an overlap
                continue
            st = p.get("strum") if isinstance(p.get("strum"), dict) else None
            m = {"w": w, "p": p, "da": None, "sa": None, "det": None, "dg": None, "shown": None, "level": None,
                 "style": (st or {}).get("style")}
            if tp:
                if st and (st.get("detected") is not None or st.get("source") == "auto"):  # the analyser guessed
                    m["det"] = st.get("detected") or st.get("pattern")
                    m["dg"] = int((st.get("detected_grid") if st.get("detected") else None)
                                  or st.get("grid") or G.DEFAULT_GRID)
                    m["da"] = slot_accuracy(tp, tg, m["det"], m["dg"], ts)[0]
                m["shown"] = resolve_section_strum(p, pred["default"], ts)
                m["sa"] = slot_accuracy(tp, tg, m["shown"]["pattern"], m["shown"]["grid"], ts)[0]
                m["level"] = ({"user": "user", "preset": "preset"}.get(m["shown"]["source"])
                              or (st or {}).get("level", "low"))
                S["w"] += w
                S["shown"] += w * m["sa"]
                if m["da"] is not None:
                    S["w_det"] += w
                    S["det"] += w * m["da"]
                    S["w_grid"] += w
                    S["grid"] += w * float(m["dg"] == tg)
                lv = S["level"].setdefault(m["level"], [0.0, 0.0])
                lv[0] += w
                lv[1] += w * m["sa"]
            if tstyle:
                sv = S["style"].setdefault(tstyle, [0.0, 0.0])
                sv[0] += w
                sv[1] += w * float(m["style"] == tstyle)
            mine.append(m)
        row = {"name": s.get("name"), "truth": tp, "grid": tg, "style": tstyle}
        if mine:
            main = max(mine, key=lambda m: m["w"])

            def wavg(key):
                xs = [(m["w"], m[key]) for m in mine if m[key] is not None]
                return sum(w * v for w, v in xs) / sum(w for w, _ in xs) if xs else None

            row.update(pred_sections=len(mine), main=main["p"].get("label") or main["p"].get("name"),
                       pred_style=main["style"], covered=sum(m["w"] for m in mine))
            if tp:
                row.update(detected=main["det"], detected_grid=main["dg"], shown=main["shown"]["pattern"],
                           source=main["shown"]["source"], level=main["level"],
                           detected_acc=wavg("da"), shown_acc=wavg("sa"))
        rows.append(row)
    return dict(_section_scores(S), n=len(rows), rows=rows, sums=S)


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


def pool(results: list[dict]) -> dict:
    """Several evaluate() results as one: strokes, directions and mutes counted over all of them,
    section scores weighted by time. Same shape as evaluate() (section rows left out)."""
    k = {"truth": 0, "pred": 0, "matched": 0}
    d = dict.fromkeys(("n", "correct", "n_down", "down_ok", "n_up", "up_ok"), 0)
    mu = dict.fromkeys(("truth", "pred_matched", "tp"), 0)
    kinds, dt, S, n = {}, 0.0, _new_sums(), 0
    for r in results:
        st = r["strokes"]
        for x in k:
            k[x] += st[x]
        dt += (st.get("mean_abs_dt_ms") or 0.0) * st["matched"]
        sd = st["direction"]
        if "correct" not in sd:  # older --json output: rebuild what can be rebuilt
            sd = dict(sd, correct=round((sd["accuracy"] or 0) * sd["n"]), n_down=0, down_ok=0, n_up=0, up_ok=0)
        for x in d:
            d[x] += sd[x]
        sm = st["mute"]
        mu["truth"] += sm["truth"]
        mu["pred_matched"] += sm["pred_matched"]
        mu["tp"] += sm.get("tp", round((sm.get("precision") or 0) * sm["pred_matched"]))
        for kind, v in st.get("by_kind", {}).items():
            kk = kinds.setdefault(kind, {"truth": 0, "matched": 0})
            kk["truth"] += v["truth"]
            kk["matched"] += v["matched"]
        if "sums" in r["sections"]:
            S = _add_sums(S, r["sections"]["sums"])
        n += r["sections"]["n"]
    P = k["matched"] / k["pred"] if k["pred"] else 0.0
    R = k["matched"] / k["truth"] if k["truth"] else 0.0
    strokes = dict(k, precision=P, recall=R, f1=2 * P * R / (P + R) if P + R else 0.0,
                   mean_abs_dt_ms=dt / k["matched"] if k["matched"] else None,
                   direction=dict(d, accuracy=d["correct"] / d["n"] if d["n"] else None,
                                  down=d["down_ok"] / d["n_down"] if d["n_down"] else None,
                                  up=d["up_ok"] / d["n_up"] if d["n_up"] else None),
                   mute=dict(mu, precision=mu["tp"] / mu["pred_matched"] if mu["pred_matched"] else None,
                             recall=mu["tp"] / mu["truth"] if mu["truth"] else None),
                   by_kind={x: dict(v, recall=v["matched"] / v["truth"]) for x, v in kinds.items() if v["truth"]})
    return {"tol": results[0]["tol"] if results else 0.05, "songs": len(results), "strokes": strokes,
            "sections": dict(_section_scores(S), n=n, rows=[], sums=S)}


TABLE_COLS = [  # (header, value of an evaluate() / pool() result)
    ("F1", lambda r: r["strokes"]["f1"]),
    ("P", lambda r: r["strokes"]["precision"]),
    ("R", lambda r: r["strokes"]["recall"]),
    ("dir", lambda r: r["strokes"]["direction"]["accuracy"]),
    ("D", lambda r: r["strokes"]["direction"]["down"]),
    ("U", lambda r: r["strokes"]["direction"]["up"]),
    ("mute R", lambda r: r["strokes"]["mute"]["recall"]),
    ("pluck R", lambda r: r["strokes"].get("by_kind", {}).get("pluck", {}).get("recall")),
    ("sec detected", lambda r: r["sections"]["detected_acc"]),
    ("sec shown", lambda r: r["sections"]["shown_acc"]),
    ("grid", lambda r: r["sections"]["grid_acc"]),
    ("style", lambda r: r["sections"].get("style_acc")),
]


def table(rows: list[tuple[list, dict]], heads: list[str]) -> str:
    """A markdown table: each row = (its label cells under `heads`, an evaluate() / pool() result)."""
    out = ["| " + " | ".join(heads + [h for h, _ in TABLE_COLS]) + " |",
           "|" + "---|" * (len(heads) + len(TABLE_COLS))]
    for labels, r in rows:
        out.append("| " + " | ".join([str(x) for x in labels] + [fmt(f(r)) for _, f in TABLE_COLS]) + " |")
    return "\n".join(out)


def report(res: dict, tol: float, verbose: bool = False, out=print):
    """Print an evaluate() / pool() result."""
    k = res["strokes"]
    kinds = k.get("by_kind") or {}
    out(f"strokes    F1 {fmt(k['f1'])}  P {fmt(k['precision'])}  R {fmt(k['recall'])}  "
        f"(truth {k['truth']}, pred {k['pred']}, matched {k['matched']}, tol {1000 * tol:.0f} ms, "
        f"mean |dt| {fmt(k['mean_abs_dt_ms'], False)} ms)")
    if len(kinds) > 1:
        out("           recall by kind: " + ", ".join(f"{x} {fmt(v['recall'])} of {v['truth']}"
                                                     for x, v in kinds.items()))
    d = k["direction"]
    out(f"direction  {fmt(d['accuracy'])}  (D {fmt(d['down'])} / U {fmt(d['up'])}, {d['n']} matched)")
    m = k["mute"]
    out(f"mute       P {fmt(m['precision'])}  R {fmt(m['recall'])}  (truth {m['truth']}, pred {m['pred_matched']})")
    s = res["sections"]
    out(f"sections   slot accuracy: detected {fmt(s['detected_acc'])} (guessed {fmt(s['guessed'])} of the time)"
        f" / shown {fmt(s['shown_acc'])}  "
        f"grid {fmt(s['grid_acc'])}  ({s['n']} truth sections; shown by level: "
        + ", ".join(f"{lv} {fmt(v)}" for lv, v in s["by_level"].items()) + ")")
    if s.get("by_style"):
        out(f"style      {fmt(s['style_acc'])}  (by truth style: "
            + ", ".join(f"{x} {fmt(v)}" for x, v in s["by_style"].items()) + "; share of the time)")
    if verbose:
        for r in s["rows"]:
            name = f"  {str(r['name']):<12} "
            if "main" not in r:
                out(name + f"truth {r['truth'] or r['style']}  no predicted section")
            elif r["truth"]:
                st = ""
                if r["style"]:
                    st = f"  style {r['pred_style']}" + ("" if r["pred_style"] == r["style"] else f" (truth {r['style']})")
                out(name + f"truth {r['truth']} ({r['grid']})  vs {r['pred_sections']} section(s), "
                    f"mostly {r['main']}: detected {r['detected']} ({r['detected_grid']})  shown {r['shown']} "
                    f"{r['source']}/{r['level']}  -> detected {fmt(r['detected_acc'])}, shown {fmt(r['shown_acc'])}"
                    + st)
            else:
                out(name + f"truth style {r['style']}  vs {r['pred_sections']} section(s), mostly {r['main']}: "
                    f"style {r['pred_style']}" + ("  OK" if r["pred_style"] == r["style"] else "  WRONG"))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pred", type=Path, nargs="?")
    ap.add_argument("truth", type=Path, nargs="?")
    ap.add_argument("--tol", type=float, default=0.05, help="stroke matching tolerance in seconds")
    ap.add_argument("--json", type=Path, help="write the metrics here")
    ap.add_argument("--schema-only", action="store_true")
    ap.add_argument("--pool", type=Path, nargs="+", metavar="RESULT_JSON",
                    help="pool results written by --json (several songs as one) and print them")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)

    if a.pool:
        res = [json.loads(p.read_text(encoding="utf-8")) for p in a.pool]
        print(table([([p.stem], r) for p, r in zip(a.pool, res)] + [(["pooled"], pool(res))], ["result"]))
        print()
        report(pool(res), res[0]["tol"])
        return 0
    if a.pred is None:
        ap.error("PRED is required (or --pool)")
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
    report(res, a.tol, a.verbose)
    if a.json:
        a.json.write_text(json.dumps(dict(res, schema_errors=errs), ensure_ascii=False, indent=1), encoding="utf-8")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
