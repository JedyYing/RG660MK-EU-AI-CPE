"""Persistent change relative to a fixed, explicitly recorded CSI reference."""
import argparse
import gzip
import json
import math
import time
from collections import deque
from statistics import median
from pathlib import Path

from shadow import flagged

NS = 1_000_000_000
KEYS = ('iface', 'tx_mac', 'tx_path', 'rx_path', 'frame_mode', 'bw',
        'prim_ch_idx', 'stream', 'n_sub')
ENTER, EXIT = .15, .08


def link(frame):
    fields = {k: frame.get(k) for k in KEYS}
    extra = frame.get('extra')
    fields['beamformed'] = extra & 32 if isinstance(extra, int) else None
    return fields


def normalized(f):
    a = f.get('amp') or ()
    if (len(a) != 64 or not isinstance(f.get('extra'), int) or flagged(f)
            or not all(isinstance(x, (float, int)) and math.isfinite(x) and x >= 0 for x in a)):
        return None
    total = sum(a)
    return tuple(x*64/total for x in a) if total else None


def center(rows):
    return list(map(median, zip(*rows)))


def distance(a, b):
    return math.sqrt(sum((x-y)**2 for x, y in zip(a, b))/64)


def read_trace(path):
    opener = gzip.open if str(path).endswith('.gz') else open
    with opener(path, 'rt') as stream:
        header, *frames, end = map(json.loads, stream)
    if (header.get('kind') != 'start' or end.get('kind') != 'end' or
            end.get('reason') != 'complete' or end.get('dropped') != 0
            or end.get('frames') != len(frames)):
        raise ValueError('Incomplete trace')
    rows = [(f['rx_ts_ns']-header['start_ns'], f) for f in frames if f.get('accepted')]
    return header['seconds'], [(t,f) for t,f in rows if 0 <= t < header['seconds']*NS]


def calibrate(path, channel):
    seconds, rows = read_trace(path)
    if seconds < 30:
        raise ValueError('Need 30 reference seconds')
    groups = [[] for _ in range(6)]
    key = None
    for t, f in rows:
        if t >= 30*NS:
            continue
        if key is None:
            key = link(f)
        if key != link(f) or None in key.values():
            raise ValueError('Mixed or incomplete link metadata')
        v = normalized(f)
        if v:
            groups[t//(5*NS)].append(v)
    if min(map(len, groups)) < 8:
        raise ValueError('Reference has insufficient coverage')
    shape = center([v for group in groups for v in group])
    spread = max(distance(center(g), shape) for g in groups)
    if spread >= EXIT:
        raise ValueError('Unstable reference')
    return dict(version=1, channel=channel, link=key, shape=shape, spread=spread)


class Profile:
    def __init__(self, reference):
        self.ref = reference
        shape = reference['shape']
        if (reference['version'] != 1 or len(shape) != 64 or
                not all(math.isfinite(x) and x >= 0 for x in shape) or not sum(shape)
                or not 1 <= reference['channel'] <= 14 or reference['spread'] >= EXIT):
            raise ValueError('Invalid CSI reference')
        self.reset()

    def reset(self, reason='warming'):
        self.samples = deque(maxlen=256)
        self.last = self.evaluated = self.session = None
        self.state = self.target = 'unknown'
        self.votes = 0
        self.result = dict(state='unknown', distance=None, reason=reason)

    def push(self, f, channel):
        t = f.get('rx_ts_ns')
        if channel != self.ref['channel']:
            return self.reset('channel')
        if not isinstance(t, int) or link(f) != self.ref['link']:
            return self.reset('link')
        if self.session != f.get('capture_session') or (
                self.last is not None and not 0 <= t-self.last <= 2*NS):
            self.reset()
        self.session = f.get('capture_session')
        self.last = t
        v = normalized(f)
        if v and (not self.samples or self.samples[-1][0] != t):
            self.samples.append((t, v))
        while self.samples and self.samples[0][0] <= t-5*NS:
            self.samples.popleft()
        if self.evaluated is not None and t-self.evaluated < NS:
            return
        self.evaluated = t
        bins = [[] for _ in range(5)]
        for ts, vec in self.samples:
            bins[(t-ts)//NS].append(vec)
        centers = [center(g) for g in bins if g]
        if len(self.samples) < 8 or len(centers) < 4 or not (bins[0] or bins[1]):
            self.state = self.target = 'unknown'
            self.votes = 0
            self.result = dict(state='unknown', distance=None, reason='coverage',
                               valid=len(self.samples))
            return
        d = distance(center(centers), self.ref['shape'])
        target = 'changed' if d >= ENTER else 'reference' if d <= EXIT else 'unknown'
        self.votes = min(3, self.votes+1) if target == self.target else 1
        self.target = target
        if self.votes >= 3:
            self.state = target
        self.result = dict(state=self.state, distance=round(d, 4), valid=len(self.samples),
                           reason='pending' if self.state != target or target == 'unknown' else None)

    def snapshot(self, now):
        if self.last is not None and not 0 <= now-self.last <= 2*NS:
            return dict(state='unknown', distance=None, reason='stale')
        if self.samples and now-self.samples[-1][0] > 2*NS:
            return dict(state='unknown', distance=None, reason='coverage')
        return dict(self.result, enter=ENTER, exit=EXIT)


def watch_channel(app):
    # Keep procfs I/O out of the CSI frame callback.
    while not app.cap._stop.is_set():
        try:
            fields = dict(s.split(': ', 1) for s in
                          Path('/proc/net/wlan/csi_debug_0').read_text().splitlines() if ': ' in s)
            ch = int(fields['band0_channel']) if fields['band0_status'] == 'ON' else None
        except (OSError, KeyError, ValueError):
            ch = None
        with app.lock:
            if ch != app.profile_channel:
                app.profile.reset('channel')
            app.profile_channel = ch
            app.channel_checked = time.monotonic()
        app.cap._stop.wait(2)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('trace')
    parser.add_argument('--channel', type=int, required=True, choices=range(1, 15))
    args = parser.parse_args()
    print(json.dumps(calibrate(args.trace, args.channel), allow_nan=False))
