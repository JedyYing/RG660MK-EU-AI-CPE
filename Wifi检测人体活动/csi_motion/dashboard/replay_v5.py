"""Compare frozen V4 and adaptive V5. All data used here are development data."""
import csv
from replay_v4 import CASES, ROOT, NS, metrics, read_trace
from walking_v4 import SustainedWalking
from walking_v5 import AdaptiveWalking

SCENES = CASES + [
    (21,'ktouch_1753_verify',0,60,'quiet'),
    (21,'ktouch_1753_verify',60,240,'walk'),
    (21,'ktouch_1753_verify',240,250,'return'),
    (21,'ktouch_1753_verify',250,300,'after'),
]


def paired(path):
    seconds,rows = read_trace(path)
    if not rows or any((f['tx_mac'],f['rx_path'],f['tx_path'],f['bw'],f['frame_mode'],
                        f['stream'],len(f['amp'])) != ('ktouch',1,0,20,'VHT',65,64)
                       for _,f in rows):
        raise ValueError('Unexpected recording link')
    old,new = SustainedWalking(),AdaptiveWalking()
    i = 0
    for tick in range(1,seconds+1):
        while i<len(rows) and rows[i][0] < tick*NS:
            t,f = rows[i]
            f = dict(f,rx_ts_ns=t)
            old.push(f)
            new.push(f)
            i += 1
        a,b = old.snapshot(tick*NS),new.snapshot(tick*NS)
        if (a['state']=='unknown') != (b['state']=='unknown'):
            raise ValueError('Quality gate mismatch')
        yield (tick,a['state'],b['state'],b.get('calibrated'),b.get('adaptive'),
               b.get('level_delta_db'),b.get('lag_change'),b.get('lag_power'))


def main():
    output = ROOT/'office_20261221'
    paths = {n:ROOT/f'office_202612{day}'/(n+'.jsonl.gz') for day,n,*_ in SCENES}
    traces = {n:list(paired(p)) for n,p in paths.items()}
    with (output/'v5_summary.csv').open('w') as summary, (output/'v5_ticks.csv').open('w') as detail:
        w = csv.writer(summary,lineterminator='\n')
        ticks = csv.writer(detail,lineterminator='\n')
        w.writerow('segment role start end unknown v4_s v4_runs v4_first v5_s v5_runs v5_first'.split())
        ticks.writerow('segment tick v4 v5 calibrated adaptive level_delta_db lag_change lag_power'.split())
        for n,rows in traces.items():
            ticks.writerows((n,*row) for row in rows)
        for day,n,a,b,label in SCENES:
            rows = traces[n][a:b]
            if len(rows)!=b-a:
                raise ValueError(n)
            old,new = ([r[k] for r in rows] for k in (1,2))
            row = [n,label,a,b,old.count('unknown'),*metrics(old),*metrics(new)]
            w.writerow(row)
            print(*row)


if __name__=='__main__':
    main()
