"""Verify streaming equivalence and report separate slices for recording conflicts."""
import csv
import gzip
import json
from collections import Counter
from replay_v6 import NAMES, ROOT, CHAINS, NS
from run_v6 import classify


def frames(name):
    with gzip.open(ROOT/'v6_inputs'/(name+'.jsonl.gz'),'rt') as f:
        next(f)
        for line in f:
            t,rx,rssi,amp = json.loads(line)
            yield dict(tx_mac='soundbox',rx_path=rx,iface='ra0',frame_mode='HE-SU',
                       bw=20,capture_session=name,rx_ts_ns=t,t_rel=t/NS,rssi=rssi,amp=amp)


def main():
    limits = {int(k):v for k,v in json.loads((ROOT/'v6_thresholds.json').read_text()).items()}
    with (ROOT/'v6_ticks.csv').open() as f:
        rows = list(csv.DictReader(f))
    with (ROOT/'v6_check.csv').open('w') as dest:
        w = csv.writer(dest,lineterminator='\n')
        w.writerow('record first_tick last_tick stream_compared motion unknown single_vote multi_vote'.split())
        for name in NAMES:
            expected = [x for x in rows if x['record']==name]
            compared = set()
            for x in classify(frames(name),'soundbox',limits):
                tick = x['tick']
                ref = expected[tick-1]
                if (x['state']!=ref['state'] or x['valid']!=int(ref['valid']) or
                        ''.join(map(str,x['votes']))!=ref['votes']):
                    raise ValueError((name,tick,'output differs'))
                compared.add(tick)
            if len(compared)<len(expected)-5:
                raise ValueError('Insufficient streaming coverage')
            bounds = {'empty':[0,600],'empty_stim':[0,120,123,300],
                      'person_moving':[0,87,180],'person_walking':[0,28,90,180]}[name]
            for a,b in zip(bounds,bounds[1:]):
                part = expected[a:b]
                counts = Counter(r['state'] for r in part)
                summary = [name,a+1,b,len(compared.intersection(range(a+1,b+1))),
                           counts['motion'],counts['unknown'],
                           sum(len(r['votes'])==1 for r in part),
                           sum(len(r['votes'])>=2 for r in part)]
                print(*summary)
                w.writerow(summary)


if __name__=='__main__':
    main()
