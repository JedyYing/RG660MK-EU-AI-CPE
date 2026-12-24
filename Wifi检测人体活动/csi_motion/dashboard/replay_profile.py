"""Replay on one-second ticks. Hold out the calibration interval."""
import argparse
import csv
from collections import Counter
from statistics import median
from pathlib import Path
from channel_profile import NS, Profile, calibrate, read_trace


def replay(path, ref, channel, skip=0):
    duration, frames = read_trace(path)
    detector = Profile(ref)
    pos = 0
    for second in range(skip+1, duration+1):
        now = second*NS
        while pos < len(frames) and frames[pos][0] < now:
            t, f = frames[pos]
            if t >= skip*NS:
                detector.push(dict(f, rx_ts_ns=t), channel)
            pos += 1
        yield second, detector.snapshot(now)


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('away', type=Path)
    ap.add_argument('other', nargs='+', type=Path)
    ap.add_argument('--channel', required=True, type=int)
    ap.add_argument('--csv', required=True, type=Path)
    args = ap.parse_args()
    ref = calibrate(args.away, args.channel)
    with args.csv.open('w', newline='') as out:
        w = csv.writer(out)
        w.writerow(['segment','tick','state','distance','valid','reason'])
        for path in [args.away]+args.other:
            counts = Counter()
            values = []
            for tick, result in replay(path, ref, args.channel, 30 if path == args.away else 0):
                counts[result['state']] += 1
                if result['distance'] is not None:
                    values.append(result['distance'])
                w.writerow([path.name.split('.')[0],tick]+[result.get(k) for k in
                           ('state','distance','valid','reason')])
            print(path.name,dict(counts), 'min/median/max',
                  (min(values),median(values),max(values)) if values else None)
