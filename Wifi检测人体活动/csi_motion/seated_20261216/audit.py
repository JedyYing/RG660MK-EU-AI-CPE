import collections
import datetime
import gzip
import json
import math
from pathlib import Path
import statistics
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from detect import Detector


def audit(name):
    detector = Detector("peer", calibration=15)
    seconds = collections.Counter()
    paths = collections.defaultdict(list)
    unique = set()
    epochs = set()
    rows = []
    zero = short = 0
    last = gap = 0
    with gzip.open(name+".jsonl.gz","rt") as src:
        for line in src:
            f = json.loads(line)
            assert f["capture_uid"] not in unique
            unique.add(f["capture_uid"])
            assert f["tx_mac"] == "peer" and f["label"] == "seated"
            assert len(f["i"]) == len(f["q"]) == len(f["amp"]) == f["n_sub"]
            assert all(abs(math.hypot(i,q)-a)<0.00051 for i,q,a in zip(f["i"],f["q"],f["amp"]))
            t = f["t_rel"]
            if len(unique)==1:
                start = datetime.datetime.fromtimestamp(f["host_ts"]-t,datetime.timezone(datetime.timedelta(hours=8)))
            gap=max(gap,t-last)
            last=t
            seconds[int(t)]+=1
            epochs.add(f["epoch"])
            zero+=int(not f["fw_ts_us"])
            short+=int(f["n_sub"]!=64)
            paths[f'{f["tx_path"]}/{f["rx_path"]}'].append(f["rssi"])
            rows.extend(detector.feed(t,f))
    if last<75:
        rows.extend(detector.feed(75))
    with open(name+".scores.jsonl","w") as out:
        for r in rows:
            print(json.dumps(r),file=out)
    result=dict(start=start.isoformat(),records=len(unique),duration_s=75,last_s=last,
        missing_seconds=[i for i in range(75) if not seconds[i]],epochs=len(epochs),
        max_read_gap_ms=round(1000*max(gap,75-last),2),zero_fw=zero,non64=short,
        by_tx_rx={k:dict(n=len(v),median_rssi=statistics.median(v)) for k,v in sorted(paths.items())},
        threshold=rows[-1]["threshold"],states=collections.Counter(r["state"] for r in rows),
        motion_seconds=[r["second"] for r in rows if r["state"]=="motion"])
    print(json.dumps(result,ensure_ascii=False))
    Path(name+".audit.json").write_text(json.dumps(result,indent=2)+"\n")

for arg in sys.argv[1:]:
    audit(arg)
