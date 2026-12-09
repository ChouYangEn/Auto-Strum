#!/usr/bin/env python
"""Answer cleaner: reference chord answer (Chordify grid HTML, "| C | G |" bar text or a .mst chord sheet) -> JSON.

    python tools/answer_clean.py music_answer -o library/<slug>/<slug>.reference.json
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from karastrum.reference import chart_text, clean_reference, summary  # noqa: E402

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("raw", type=Path)
ap.add_argument("-o", "--out", type=Path)
ap.add_argument("--beats-per-bar", type=int)
a = ap.parse_args()
ref = clean_reference(a.raw.read_text(encoding="utf-8-sig"), a.beats_per_bar)
print(json.dumps(summary(ref), ensure_ascii=False))
print(chart_text(ref))
if a.out:
    a.out.write_text(json.dumps(ref, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"-> {a.out}")
