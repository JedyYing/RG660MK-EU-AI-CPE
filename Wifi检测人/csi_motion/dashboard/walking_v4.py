"""Experimental sustained walking on one fixed link. No wall clock or future frames."""
import math
from collections import deque

from walking import NS, Walking


def evidence(samples):
    # Keep representative frames evenly spaced in sample order at higher rates.
    s = list(samples)
    if len(s) > 24:
        s = [s[i*(len(s)-1)//23] for i in range(24)]
    jumps = [min(4, abs(a[1]-b[1])) for a,b in zip(s,s[1:])
             if 0 < b[0]-a[0] <= 600_000_000]
    power = shape = pairs = 0
    for i,(t,r,x) in enumerate(s):
        for b,u,y in s[:i]:
            if 700_000_000 <= t-b <= 3*NS:
                power += abs(r-u) >= 3
                shape += math.dist(x,y) >= .14
                pairs += 1
    if pairs < 6 or len(jumps) < 5:
        return False, False
    joint = power >= .25*pairs and shape >= .20*pairs
    return joint and sum(jumps) >= len(jumps), joint


class SustainedWalking(Walking):
    """V3 quality and rapid detector plus a 30-second causal history."""
    def reset(self):
        super().reset()
        self.votes = deque(maxlen=30)
        self.origin = self.since = None
        self.last_joint = None

    def push(self, frame):
        previous = self.evaluated
        old_key = self.key
        super().push(frame)
        if self.last is None:
            return
        if self.origin is None:
            self.origin = self.last
        if self.last != self.evaluated or (previous == self.evaluated and old_key == self.key):
            return
        now = self.last
        slot = (now-self.origin)//NS
        while self.votes and self.votes[0][0] <= slot-30:
            self.votes.popleft()
        if self.votes and self.votes[-1][0] == slot:
            self.votes.pop()
        valid = self.result['state'] != 'unknown'
        hit, joint = evidence(self.samples) if valid else (False,False)
        self.votes.append((slot,hit and self.result['span_db'] >= 3))
        if self.result['state'] != 'walking':
            self.since = None
        elif self.since is None:
            self.since = now
        count = sum(v for _,v in self.votes)
        # Invalidate accumulated evidence on simultaneous power and shape decay.
        if (count >= 20 and valid and self.result['span_db'] < 4
                and self.result['recent'] < (2/3)*self.result['change']):
            self.votes.clear()
            count = 0
        if not valid or count < 20 or self.result['span_db'] < 3 or self.result['recent'] < .06:
            self.last_joint = None
        elif joint:
            self.last_joint = now
        # Allow one short dip only while RSSI still varies and samples are valid.
        extended = self.last_joint is not None and now-self.last_joint <= 1_200_000_000
        if valid:
            fast = self.since is not None and now-self.since >= NS//2
            self.result.update(state='walking' if fast or extended else 'not_walking',
                               support=count, sustained=extended)
