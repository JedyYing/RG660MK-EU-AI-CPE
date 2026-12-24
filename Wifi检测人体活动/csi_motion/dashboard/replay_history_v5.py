"""Causal V5 history replay using frame updates and a 250 ms service heartbeat."""
import csv
from replay_v5 import ROOT, SCENES, NS, read_trace, metrics
from walking_v5 import AdaptiveWalking
from walk_history import WalkHistory


def replay(path):
    duration,frames = read_trace(path)
    history = WalkHistory()
    model = AdaptiveWalking()
    i = 0
    last = None

    def sample(t):
        history.observe(t/NS,dict(walking_v5=model.snapshot(t),
                        age_s=None if last is None else (t-last)/NS))

    for step in range(1,duration*4+1):
        now = step*NS//4
        while i<len(frames) and frames[i][0]<now:
            t,f = frames[i]
            model.push(dict(f,rx_ts_ns=t))
            last = t
            sample(t)
            i += 1
        sample(now)
        if step%4==0:
            result = history.sustained(now/NS)
            yield step//4,model.snapshot(now)['state'],result['state'],result['seconds']


def main():
    paths = {n:ROOT/f'office_202612{d}'/(n+'.jsonl.gz') for d,n,*_ in SCENES}
    source = {n:list(replay(path)) for n,path in paths.items()}
    with (ROOT/'office_20261221'/'v5_sustained.csv').open('w') as file:
        writer = csv.writer(file,lineterminator='\n')
        writer.writerow('segment role start end unknown v5_s v5_runs v5_first sustained_s runs first'.split())
        for _,name,a,b,role in SCENES:
            rows = source[name][a:b]
            raw = [r[1] for r in rows]
            sustained = [r[2] for r in rows]
            out = [name,role,a,b,raw.count('unknown'),*metrics(raw),*metrics(sustained)]
            writer.writerow(out)
            print(*out)


if __name__=='__main__':
    main()
