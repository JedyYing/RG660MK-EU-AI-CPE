"""Replay one selected 64-tone link. Report time coverage separately from motion."""
import argparse
import csv
import gzip
import json
import math
import sys
from collections import Counter
from pathlib import Path

from bk_state import BKDetector
from shadow import Shadow, flagged


def measure(path):
    opener = gzip.open if str(path).endswith('.gz') else open
    with opener(path, 'rt') as data:
        header, *frames, footer = map(json.loads, data)
    if (header['kind'] != 'start' or footer['kind'] != 'end' or footer['reason'] != 'complete'
            or footer['frames'] != len(frames) or footer['dropped']):
        raise ValueError('need a complete lossless trace')
    rows = [f for f in frames if f['accepted'] and
            0 <= f['rx_ts_ns'] - header['start_ns'] < header['seconds'] * 10**9]
    keys = {tuple(f[k] for k in ('capture_session','tx_mac','tx_path','rx_path','bw',
                                  'frame_mode','stream','prim_ch_idx')) for f in rows}
    if len(keys) != 1 or not all(len(f['amp']) == 64 and isinstance(f.get('extra'), int)
                                for f in rows):
        raise ValueError('need a single accepted link with Extra Information')
    counts = Counter()
    gaps = []
    previous = clean = None
    bk, candidate = BKDetector(), Shadow()
    pos = 0
    for second in range(1, header['seconds'] + 1):
        now = header['start_ns'] + second * 10**9
        while pos < len(rows) and rows[pos]['rx_ts_ns'] < now:
            f = rows[pos]
            pos += 1
            bk.push(f)
            candidate.push(f)
            if previous is not None:
                dt = f['rx_ts_ns']-previous['rx_ts_ns']
                if dt < 0:
                    raise ValueError('non-monotone time')
                gaps.append(dt)
                counts['extra_changes'] += f['extra'] != previous['extra']
            for name, ref in [('raw',previous), ('filtered',clean)]:
                if not ref or (name == 'filtered' and flagged(f)):
                    continue
                if f['rx_ts_ns'] - ref['rx_ts_ns'] > 600_000_000:
                    continue
                a, b = f['amp'], ref['amp']
                ma, mb = sum(a)/64, sum(b)/64
                if min(ma, mb) <= 0:
                    continue
                rms = math.sqrt(sum((x/ma-y/mb)**2 for x,y in zip(a,b))/64)
                counts[name+'_pairs'] += 1
                counts[name+'_spikes'] += rms > .15
                if name == 'raw' and rms > .15:
                    counts['coincident'] += f['extra'] != ref['extra']
            previous = f
            if not flagged(f):
                counts['usable'] += 1
                clean = f
        state = candidate.snapshot(now)['state']
        counts[state] += 1
        if previous and now-previous['rx_ts_ns'] <= 3_000_000_000 and bk.machine.frames_used >= 2:
            counts['bk_known'] += 1
            counts['bk_motion'] += bk.state == 'motion'
            counts['bk_on_known'] += bk.state == 'motion' and state != 'unknown'
    return dict(trace=Path(path).name.split('.')[0], seconds=header['seconds'],
                frames=len(rows), fps=round(len(rows)/header['seconds'], 2),
                max_gap_ms=round(max(gaps,default=0)/1e6, 1),
                rearms=rows[-1]['rearm_count']-rows[0]['rearm_count'],
                **{k:counts[k] for k in ('usable','extra_changes','raw_pairs','raw_spikes',
                     'coincident','filtered_pairs','filtered_spikes','bk_known','bk_motion',
                     'bk_on_known','motion','no_motion','unknown')})


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('files', nargs='+')
    writer = None
    for path in parser.parse_args().files:
        row = measure(path)
        if writer is None:
            writer = csv.DictWriter(sys.stdout, row.keys(), lineterminator='\n')
            writer.writeheader()
        writer.writerow(row)
