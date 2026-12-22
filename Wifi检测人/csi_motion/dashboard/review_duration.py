"""Compare confirmation/hold rules on 1 Hz walking decisions, without lookahead."""
import csv
import sys
from pathlib import Path
from replay_walk import replay


def decisions(rows, confirm, release):
    hits = misses = 0
    active = False
    for row in rows:
        state = row['state']
        if state == 'unknown':
            active = False
            hits = misses = 0
            yield None
            continue
        hits = hits + 1 if state == 'walking' else 0
        misses = misses + 1 if state == 'not_walking' else 0
        if hits >= confirm:
            active = True
        if misses >= release:
            active = False
        yield active


def evaluate(path):
    rows = list(replay(path))
    name = rows[0]['segment']
    start, stop = {'walk_validation': (22,84), 'walk_holdout': (17,50)}.get(name,(0,len(rows)))
    for confirm, release in [(1,1),(3,1),(5,1),(1,3),(3,3),(5,3)]:
        flags = list(decisions(rows,confirm,release))
        window = flags[start:stop]
        starts = [i for i,x in enumerate(window) if x and (i==0 or not window[i-1])]
        yield [name,confirm,release,start,stop,window.count(True),window.count(None),
               len(starts),starts[0]+1 if starts else '',flags[stop:].count(True)]


if __name__ == '__main__':
    w = csv.writer(sys.stdout,lineterminator='\n')
    w.writerow('segment confirm_ticks release_ticks start end alerts_s unknown_s runs first_tick post_alerts_s'.split())
    for f in sys.argv[1:]:
        w.writerows(evaluate(Path(f)))
