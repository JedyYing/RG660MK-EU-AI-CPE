import csv
import sys
from collections import Counter
from pathlib import Path
from channel_profile import NS, read_trace
from walking import Walking
from shadow import Shadow


def replay(path):
    seconds, frames = read_trace(path)
    w, old = Walking(), Shadow()
    i = 0
    for tick in range(1,seconds+1):
        while i < len(frames) and frames[i][0] < tick*NS:
            t, frame = frames[i]
            f = dict(frame, rx_ts_ns=t)
            w.push(f)
            old.push(f)
            i += 1
        yield dict(segment=Path(path).name.split('.')[0], tick=tick,
                   shadow=old.snapshot(tick*NS)['state'], **w.snapshot(tick*NS))


if __name__ == '__main__':
    out = csv.DictWriter(sys.stdout, 'segment tick shadow state valid span_db change recent'.split())
    out.writeheader()
    for path in sys.argv[1:]:
        rows = list(replay(path))
        out.writerows(rows)
        print(rows[0]['segment'],Counter(r['state'] for r in rows),
              ''.join({'walking':'W','unknown':'?','not_walking':'.'}[r['state']] for r in rows),file=sys.stderr)
