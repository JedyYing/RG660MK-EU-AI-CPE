"""Compare normalized CSI shapes to the first 30 s of the away recording."""
import csv
import gzip
import json
from pathlib import Path
import numpy as np

root = Path(__file__).resolve().parent
reference = None
with (root/'return_profile.csv').open('w',newline='') as out:
    w=csv.writer(out)
    w.writerow(['segment','start_sec','end_sec','accepted','usable','median_rssi_dbm','rms_to_away'])
    for name in ['ktouch_away_3TfXWU','ktouch_return_67I3I4','ktouch_rest']:
        with gzip.open(root/(name+'.jsonl.gz'),'rt') as src:
            h,*frames,end=map(json.loads,src)
        assert end['reason']=='complete' and not end['dropped']
        rows=[r for r in frames if r['accepted']]
        assert all((r['tx_mac'],r['tx_path'],r['rx_path'],r['frame_mode'],r['bw'],r['n_sub']) ==
                   ('ktouch',0,1,'VHT',20,64) for r in rows)
        for start in range(0,h['seconds'],30):
            block=[r for r in rows if start <= (r['rx_ts_ns']-h['start_ns'])/1e9 < start+30]
            clean=[r for r in block if not (r['extra'] & 0x1e) and sum(r['amp'])>0]
            if len(clean)<15:
                raise ValueError('insufficient clean data')
            a=np.array([f['amp'] for f in clean],dtype=float)
            shape=np.median(a/a.mean(axis=1,keepdims=True),axis=0)
            if reference is None:
                reference=shape
            diff=np.sqrt(np.mean((shape-reference)**2))
            w.writerow([name,start,start+30,len(block),len(clean),
                        np.median([f['rssi'] for f in block]),round(diff,4)])
