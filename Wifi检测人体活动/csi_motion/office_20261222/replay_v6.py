"""Cross-recording check. File names are not ground truth."""
import csv
import datetime as dt
import gzip
import json
from collections import Counter
from pathlib import Path

from prepare_v6 import NAMES
from walking_v6 import CHAINS, NS, MultiRx, quantile

ROOT = Path(__file__).resolve().parent
TZ = dt.timezone(dt.timedelta(hours=8))
DURATION = dict(zip(NAMES,(600,300,180,180)))


def play(name, thresholds, tones=False):
    detector = MultiRx('soundbox',thresholds)
    with gzip.open(ROOT/'v6_inputs'/(name+'.jsonl.gz'),'rt') as f:
        start = json.loads(next(f))['start_ts']
        tick = 1
        for line in f:
            t,rx,rssi,amp = json.loads(line)
            while t >= tick*NS and tick<=DURATION[name]:
                yield start+tick,detector.step(tick*NS,tones)
                tick += 1
            detector.push(dict(tx_mac='soundbox',rx_path=rx,iface='ra0',frame_mode='HE-SU',
                               bw=20,capture_session=name,rx_ts_ns=t,rssi=rssi,amp=amp))
        while tick<=DURATION[name]:
            yield start+tick,detector.step(tick*NS,tones)
            tick += 1


def calibrate():
    from itertools import islice
    rows = list(islice(play('empty_stim',{k:1 for k in CHAINS}),120))
    thresholds = {}
    for k in CHAINS:
        changes = [r['rx'][k]['change'] for _,r in rows if r['rx'][k]]
        if len(changes)<90:
            raise ValueError('Insufficient reference data')
        thresholds[k] = max(.025,1.5*quantile(changes,.95))
    return thresholds


def main():
    thresholds = calibrate()
    print('thresholds',thresholds)
    (ROOT/'v6_thresholds.json').write_text(json.dumps(thresholds,indent=2)+'\n')
    with (ROOT/'v6_ticks.csv').open('w') as tf, (ROOT/'v6_summary.csv').open('w') as sf:
        ticks = csv.writer(tf,lineterminator='\n')
        summary = csv.writer(sf,lineterminator='\n')
        ticks.writerow(['record','tick','clock','state','valid','votes','overlap','seated_point']+
                       [f'rx{k}_{v}' for k in CHAINS for v in ('change','span','pairs')])
        summary.writerow('record start end valid unknown motion rx1_votes rx2_votes rx3_votes'.split())
        for name in NAMES:
            rows = list(play(name,thresholds))
            for tick,(ts,r) in enumerate(rows,1):
                stamp = dt.datetime.fromtimestamp(ts,TZ)
                clock = stamp.strftime('%H:%M:%S')
                overlap = '09:12:09'<=clock<='09:14:21'
                seated = ts-1<1797902095<=ts
                ticks.writerow([name,tick,clock,r['state'],r['valid'],''.join(map(str,r['votes'])),
                                int(overlap),int(seated)] +
                               [(r['rx'][k] or {}).get(v) for k in CHAINS for v in ('change','span','pairs')])
            for a,b in ([(0,120),(123,300)] if name=='empty_stim' else [(0,len(rows))]):
                part = [r for ts,r in rows[a:b]]
                counts = Counter(r['state'] for r in part)
                row = [name,a,b,len(part)-counts['unknown'],counts['unknown'],counts['motion'],
                       *(sum(k in r['votes'] for r in part) for k in CHAINS)]
                summary.writerow(row)
                print(*row)
            if name.startswith('person'):
                print(''.join(dict(motion='W',quiet='.',unknown='?')[r['state']] for _,r in rows))


if __name__=='__main__':
    main()
