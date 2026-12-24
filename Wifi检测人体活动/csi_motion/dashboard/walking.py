"""Experimental crossing detector for a fixed link. No presence inference."""
import math
from collections import deque
from statistics import median
from channel_profile import NS, link, normalized

SPAN_DB = 6
SHAPE_DELTA = .10


class Walking:
    def __init__(self):
        self.reset()

    def reset(self):
        self.samples = deque(maxlen=128)
        self.key = self.last = self.evaluated = None
        self.result = dict(state='unknown')
        self.active = False
        self.hits = self.misses = 0

    def push(self, f):
        t, rssi = f.get('rx_ts_ns'), f.get('rssi')
        if not isinstance(t, int):
            self.reset()
            return
        key = (link(f), f.get('capture_session'))
        if self.key != key or self.last is None or not 0 <= t-self.last <= 1.5*NS:
            self.reset()
            self.key = key
        self.last = t
        v = normalized(f)
        if v and isinstance(rssi, (int, float)) and -75 <= rssi < 0:
            if not self.samples or self.samples[-1][0] != t:
                norm = math.sqrt(sum(x*x for x in v))
                self.samples.append((t, rssi, tuple(x/norm for x in v)))
        while self.samples and self.samples[0][0] <= t-4*NS:
            self.samples.popleft()
        if self.evaluated is not None and t-self.evaluated < NS//2:
            return
        self.evaluated = t
        bins = {(t-s)//NS for s,_,_ in self.samples}
        if len(self.samples)<8 or len(bins)<3 or 0 not in bins or t-self.samples[0][0]<2.5*NS:
            self.active = False
            self.hits = self.misses = 0
            self.result = dict(state='unknown', valid=len(self.samples))
            return
        # Trim one extreme at each end. A single fading spike cannot trigger.
        power = sorted(r for _,r,_ in self.samples)
        span = power[-2]-power[1]
        pairs = []
        prev = None
        for at, _, x in self.samples:
            if prev and at-prev[0] <= 600_000_000:
                pairs.append(math.dist(x,prev[1]))
            prev = (at,x)
        if len(pairs)<5:
            self.active = False
            self.hits = self.misses = 0
            self.result = dict(state='unknown', valid=len(self.samples))
            return
        change = median(pairs)
        # Recent pairs can decay faster than the full window after a stop.
        recent = median(pairs[-5:])
        if self.active:
            hit = span >= 4 and recent >= .08
        else:
            hit = span >= SPAN_DB and change >= SHAPE_DELTA and recent >= .14
        self.hits = self.hits+1 if hit else 0
        self.misses = 0 if hit else self.misses+1
        if self.hits >= 2:
            self.active = True
        if self.misses >= 2:
            self.active = False
        self.result = dict(state='walking' if self.active else 'not_walking',
                           span_db=span, change=round(change, 4),
                           recent=round(recent, 4), valid=len(self.samples))

    def snapshot(self, now):
        if not self.samples or not 0 <= now-self.samples[-1][0] <= 1.5*NS:
            return dict(state='unknown')
        return dict(self.result)
