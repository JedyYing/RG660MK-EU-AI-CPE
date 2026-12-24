"""Summarize successive live or replay seconds without inferring ground truth."""
import itertools
import json
import statistics
import sys

for name in sys.argv[1:]:
    with open(name) as src:
        rows = list(map(json.loads, src))
    print(name)
    for state, group in itertools.groupby(rows, key=lambda x: x["state"]):
        chunk = list(group)
        scores = [r["score"] for r in chunk if r["score"] is not None]
        median = round(statistics.median(scores), 5) if scores else None
        print(chunk[0]["second"], chunk[-1]["second"] + 1, state, median)
