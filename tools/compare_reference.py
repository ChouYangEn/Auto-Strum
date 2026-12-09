#!/usr/bin/env python
"""Compare an KaraStrum timeline with a cleaned reference answer.

    python tools/compare_reference.py song.timeline.json song.reference.json [-o report.json] [--rows 40]
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from karastrum.compare import compare_timeline, report_text  # noqa: E402

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("timeline", type=Path)
ap.add_argument("reference", type=Path)
ap.add_argument("-o", "--out", type=Path)
ap.add_argument("--rows", type=int, default=None, help="limit the per-bar table")
a = ap.parse_args()
rep = compare_timeline(json.loads(a.timeline.read_text(encoding="utf-8")),
                       json.loads(a.reference.read_text(encoding="utf-8")))
print(report_text(rep, a.rows))
if a.out:
    a.out.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
