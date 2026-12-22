"""Offline exploration only. Seconds refer to end-of-second snapshots."""
import csv
import math
from collections import Counter, deque
from pathlib import Path
from statistics import median, quantiles

from channel_profile import NS, normalized, read_trace
from walking import Walking

ROOT = Path(__file__).resolve().parents[1]
FILES = ROOT / 'office_20261219'
# (start, end] based on recorded cue times, not waveform inspection.
CASES = [
    ('ktouch_away_3TfXWU', 0, 60, 'calibration'),
    ('ktouch_rest', 0, 60, 'calibration'),
    ('ktouch_return_67I3I4', 0, 120, 'calibration'),
    ('ktouch_away_3TfXWU', 60, 120, 'away'),
    ('seated_v3_162019', 0, 120, 'seated'),
    ('seated_v3_162248', 0, 120, 'seated'),
    ('walk_validation', 22, 84, 'walk'),
    ('walk_holdout', 17, 50, 'walk'),
    ('ktouch_walk_EfpQXc', 0, 60, 'walk_prompt'),
]


def phase_spread(a, b, step=4):
    """Dispersion of cross-frame phase increments at fixed tone separation."""
    cross = [x*y.conjugate() for x,y in zip(a,b)]
    phasors = []
    for j in range(len(cross)-step):
        # Don't bridge unused/zero subcarriers.
        if all(cross[j:j+step+1]):
            z = cross[j+step]*cross[j].conjugate()
            phasors.append(z/abs(z))
    if len(phasors)<24:
        return None
    return max(0.0, 1-abs(sum(phasors))/len(phasors))


def playback(name):
    duration, frames = read_trace(FILES / (name+'.jsonl.gz'))
    if not frames or any((f['tx_mac'], f['tx_path'], f['rx_path'], f['frame_mode'],
                          f['bw'], f['stream'], len(f['i']), len(f['q'])) !=
                         ('ktouch',0,1,'VHT',20,65,64,64) for t,f in frames):
        raise ValueError('Unexpected recording link')
    w = Walking()
    history = deque()
    prev = None
    i = 0
    for tick in range(1,duration+1):
        now = tick*NS
        while i<len(frames) and frames[i][0]<now:
            t, f = frames[i]
            i += 1
            w.push(dict(f,rx_ts_ns=t))
            if not normalized(f) or not -75 <= f['rssi'] < 0:
                continue
            x = list(map(complex, f['i'], f['q']))
            if prev and 0 < t-prev[0] <= 600_000_000:
                value = phase_spread(x, prev[1])
                if value is not None:
                    history.append((prev[0], t, value))
            prev = t,x
        while history and history[0][0]<=now-4*NS:
            history.popleft()
        phase = None
        if len(history)>=5 and len({(now-t)//NS for _,t,_ in history})>=3:
            phase = median(v for _,_,v in history)
        state = w.snapshot(now)['state']
        yield tick, None if state=='unknown' else int(state=='walking'), phase


def metrics(flags):
    hits = [i+1 for i,x in enumerate(flags) if x]
    runs = sum(bool(x) and not bool(p) for p,x in zip([0]+flags,flags))
    return [len(hits),flags.count(None),runs,hits[0] if hits else '']


def main():
    output = ROOT/'office_20261221'
    traces = {name:list(playback(name)) for name in dict.fromkeys(c[0] for c in CASES)}
    baseline = [p for name,start,end,kind in CASES if kind=='calibration'
                for _,a,p in traces[name][start:end] if a is not None and p is not None]
    threshold = quantiles(baseline,n=100,method='inclusive')[94]
    print('Calibration P95',threshold,'ticks',len(baseline))
    with (output/'phase_ab.csv').open('w') as fp, (output/'phase_ticks.csv').open('w') as ticks:
        w = csv.writer(fp,lineterminator='\n')
        detail = csv.writer(ticks,lineterminator='\n')
        detail.writerow(['segment','role','tick','phase','threshold','A','B','C'])
        w.writerow(['segment','role','start','end','rule','alert_s','unknown_s','runs','first_tick'])
        for name,start,end,role in CASES:
            variants = {'A':[], 'B':[], 'C':[]}
            for t,a,p in traces[name][start:end]:
                # Fall back to A if phase is unavailable. Never fill missing A.
                b = c = a
                if a is not None and p is not None:
                    b = int(a and p>=threshold)
                    c = int(a or p>=threshold)
                detail.writerow([name,role,t,p,threshold,a,b,c])
                for k,x in zip(variants,(a,b,c)):
                    variants[k].append(x)
            for k,flags in variants.items():
                result = metrics(flags)
                w.writerow([name,role,start,end,k,*result])
                if role!='calibration':
                    print(name,role,k,result)
    with (output/'live_away2_20261221.csv').open() as fp:
        rows = list(csv.DictReader(fp))
    times = [float(r['t']) for r in rows]
    print('away2 polls',Counter(r['walking_state'] for r in rows),
          'max gap',round(max(b-a for a,b in zip(times,times[1:])),2))


if __name__=='__main__':
    main()
