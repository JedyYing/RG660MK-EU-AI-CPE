"""Paired, causal development replay. Boundaries are elapsed seconds (start,end]."""
import csv
from pathlib import Path

from channel_profile import NS, read_trace
from walking import Walking
from walking_v4 import SustainedWalking

ROOT = Path(__file__).resolve().parents[1]
CASES = [
    (19,'walk_validation',22,84,'walk'),
    (19,'walk_holdout',17,50,'walk'),
    (21,'ktouch_quiet_walk_1636',225,345,'walk'),
    (21,'ktouch_quiet_walk_1636',0,225,'quiet'),
    (19,'ktouch_rest',0,60,'seated'),
    (19,'ktouch_return_67I3I4',0,120,'seated'),
    (19,'seated_v3_162019',0,120,'seated'),
    (19,'seated_v3_162248',0,120,'seated'),
    (19,'ktouch_away_3TfXWU',0,120,'away'),
    (19,'walk_validation',84,105,'return'),
    (19,'walk_holdout',50,72,'return'),
    (19,'ktouch_walk_EfpQXc',0,60,'prompt'),
    (21,'ktouch_normal_retest',60,240,'prompt'),
    (21,'ktouch_normal_retest',250,360,'unconfirmed'),
    (21,'ktouch_seated_1615',0,120,'shared'),
]


def replay(path):
    duration, frames = read_trace(path)
    if not frames or any((f['tx_mac'],f['tx_path'],f['rx_path'],f['frame_mode'],
                          f['bw'],f['stream'],len(f['amp'])) !=
                         ('ktouch',0,1,'VHT',20,65,64) for _,f in frames):
        raise ValueError('Check the recording link')
    old,new = Walking(),SustainedWalking()
    i = 0
    for tick in range(1,duration+1):
        while i < len(frames) and frames[i][0] < tick*NS:
            t,f = frames[i]
            f = dict(f,rx_ts_ns=t)
            old.push(f)
            new.push(f)
            i += 1
        a,b = old.snapshot(tick*NS),new.snapshot(tick*NS)
        if (a['state']=='unknown') != (b['state']=='unknown'):
            raise ValueError('Quality gate mismatch')
        yield tick,a['state'],b['state'],b.get('support'),b.get('sustained')


def metrics(states):
    hits = [i+1 for i,s in enumerate(states) if s=='walking']
    runs = sum(i==1 or states[i-2]!='walking' for i in hits)
    return len(hits),runs,hits[0] if hits else ''


def main():
    paths = {n:ROOT/f'office_202612{day}'/(n+'.jsonl.gz') for day,n,*_ in CASES}
    traces = {n:list(replay(p)) for n,p in paths.items()}
    output = ROOT/'office_20261221'
    with (output/'v4_summary.csv').open('w') as summary, (output/'v4_ticks.csv').open('w') as detail:
        w = csv.writer(summary,lineterminator='\n')
        ticks = csv.writer(detail,lineterminator='\n')
        w.writerow('segment role start end unknown v3_s v3_runs v3_first v4_s v4_runs v4_first'.split())
        ticks.writerow('segment tick v3 v4 support sustained'.split())
        for n,rows in traces.items():
            ticks.writerows((n,*row) for row in rows)
        for day,n,a,b,label in CASES:
            rows = traces[n][a:b]
            if len(rows)!=b-a:
                raise ValueError(n)
            old,new = ([r[k] for r in rows] for k in (1,2))
            row = [n,label,a,b,old.count('unknown'),*metrics(old),*metrics(new)]
            w.writerow(row)
            print(*row)


if __name__=='__main__':
    main()
