"""Consume csi_record.py JSON lines on stdin. Never configure or open the radio."""
import argparse
import json
import math
import sys
from pathlib import Path
from walking_v6 import MultiRx, NS


def classify(records,peer,thresholds):
    """Emit completed seconds on arrival of the next sample, relative to capture start."""
    model = MultiRx(peer,thresholds)
    session = last = None
    for frame in records:
        token = frame.get('capture_session')
        t = frame.get('rx_ts_ns')
        if not token or not isinstance(t,int):
            raise ValueError('Missing monotonic capture time or session')
        if token!=session:
            elapsed = frame.get('t_rel')
            if not isinstance(elapsed,(int,float)) or not math.isfinite(elapsed) or elapsed<0:
                raise ValueError('Missing capture-relative time')
            model.reset()
            session = token
            origin = t-round(elapsed*NS)
            tick = max(1,(t-origin)//NS+1)
            last = None
        if last is not None and t<last:
            raise ValueError('Out-of-order capture')
        last = t
        if t-origin-tick*NS > 600*NS:
            raise ValueError('Split long outages into separate sessions')
        while t-origin>=tick*NS:
            yield dict(tick=tick,end_ns=origin+tick*NS,**model.step(origin+tick*NS))
            tick += 1
        model.push(frame)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--peer',required=True,help='Fixed source MAC of the calibrated link')
    parser.add_argument('--thresholds',type=Path,help='Override bundled limits')
    args = parser.parse_args()
    if args.thresholds:
        source = args.thresholds.read_text()
    else:
        import zipfile
        if not zipfile.is_zipfile(sys.argv[0]):
            parser.error('Supply --thresholds when running from source')
        with zipfile.ZipFile(sys.argv[0]) as archive:
            source = archive.read('v6_thresholds.json')
    limits = {int(k):v for k,v in json.loads(source).items()}
    for result in classify(map(json.loads,sys.stdin),args.peer.lower(),limits):
        print(json.dumps(result,separators=(',',':')),flush=True)


if __name__=='__main__':
    main()
