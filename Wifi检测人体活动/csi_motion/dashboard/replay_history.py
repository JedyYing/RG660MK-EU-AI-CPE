"""Historical phone samples. Dec 15 lacks flags, so only test shape response there."""
import csv
import gzip
import json
from pathlib import Path
from statistics import median
import sys

from shadow import Shadow


def replay(path, windows, assume_clean=False):
    detectors = {i: Shadow() for i in (1, 2, 3)}
    ticks = []
    with gzip.open(path, 'rt') as data:
        for frame in map(json.loads, data):
            t = int(frame['t_rel'] * 1e9)
            while (len(ticks)+1) * 10**9 <= t:
                now = (len(ticks)+1) * 10**9
                ticks.append([d.snapshot(now)['score'] for d in detectors.values()])
            if frame.get('tx_path') != 0 or frame.get('rx_path') not in detectors:
                continue
            if assume_clean:
                frame['extra'] = 0
            frame['rx_ts_ns'] = t
            detectors[frame['rx_path']].push(frame)
    for start, end in windows:
        for rx, scores in enumerate(zip(*ticks[start:end]), 1):
            valid = [s for s in scores if s is not None]
            yield (path.name, assume_clean, start+1, end, rx, len(valid), len(scores)-len(valid),
                   sum(s > 5 for s in valid), median(valid) if valid else None)


if __name__ == '__main__':
    base = Path(__file__).resolve().parents[1]
    out = csv.writer(sys.stdout, lineterminator='\n')
    out.writerow('file assumed_clean first_tick last_tick rx known unknown motion median'.split())
    out.writerows(replay(base/'validation_frames.jsonl.gz', [(0,25),(30,50),(60,79)], True))
    for path in sorted(base.glob('*_20261216/*.jsonl.gz')):
        out.writerows(replay(path, [(15,74)]))
