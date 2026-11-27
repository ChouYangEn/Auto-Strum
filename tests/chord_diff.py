"""Print per-bar chords: truth vs timeline (debug helper)."""
import json, sys
from collections import defaultdict
t = json.load(open(sys.argv[1], encoding="utf-8"))
tr = json.load(open(sys.argv[2], encoding="utf-8"))
bars = [b for b in t["bars"] if not b.get("pickup")]
truth = defaultdict(list)
for c in tr["chords"]:
    truth[c["bar"]].append(c["chord"])
for i, b in enumerate(bars):
    got = [c["chord"] for c in b["chord_changes"]]
    mark = "" if truth.get(i) == got else "   <--"
    print(i, truth.get(i), got, mark)
