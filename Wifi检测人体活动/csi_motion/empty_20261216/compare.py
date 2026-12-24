"""Compare motion scores and relative frequency response by fixed TX/RX path."""
from pathlib import Path
import gzip
import json
import math
from statistics import median, quantiles
from itertools import combinations
from collections import defaultdict, Counter

base = Path(__file__).resolve().parent
data = {}
profiles = {}
for label in ['seated','empty']:
    for block in ['a','b']:
        key = label+'_'+block
        src = base.parent/(label+'_20261216')/key
        stats = json.loads(src.with_suffix('.audit.json').read_text())
        scores = [json.loads(line) for line in src.with_suffix('.scores.jsonl').read_text().splitlines()]
        vals = [r['score'] for r in scores if 15 <= r['second'] < 75 and r['score'] is not None]
        q = quantiles(vals,n=4,method='inclusive')
        data[key] = dict(records=stats['records'],valid_s=len(vals),
                         activity_s=stats['states'].get('motion',0),
                         q25=q[0],median=median(vals),q75=q[2],threshold=stats['threshold'])
        groups = defaultdict(list)
        rates = Counter()
        streams = Counter()
        with gzip.open(src.with_suffix('.jsonl.gz'),'rt') as f:
            for row in map(json.loads,f):
                rates[str(row.get("rx_mcs"))] += 1
                streams[str(row.get("stream"))] += 1
                rx = row['rx_path']
                t = int(row['t_rel'])
                if (15 <= t < 75 and row['tx_path']==0 and rx in (1,2,3)
                        and row['frame_mode']=='HE-SU' and row['bw']==20
                        and len(row['amp'])==64 and -75 <= row['rssi'] < 0):
                    m=sum(row['amp'])/64
                    if m>0:
                        groups[rx,t].append([a/m for a in row['amp']])
        data[key]["mcs_records"] = rates
        data[key]["stream_records"] = streams
        vector = []
        for rx in (1,2,3):
            seconds = [[median(c) for c in zip(*g)] for (r,t),g in groups.items() if r==rx and len(g)>=5]
            data[key]['rx'+str(rx)+'_s'] = len(seconds)
            if not seconds:
                raise ValueError("No comparable profile for "+key)
            vector.extend(median(c) for c in zip(*seconds))
        profiles[key] = vector

distances = {a+' / '+b: math.dist(profiles[a],profiles[b])/math.sqrt(192)
             for a,b in combinations(profiles,2)}
out = json.dumps(dict(motion=data,profile_rms=distances),indent=2)
(base/'comparison.json').write_text(out+'\n')
print(out)
