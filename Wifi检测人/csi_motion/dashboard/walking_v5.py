"""Adaptive walking candidate for a fixed CSI link, running alongside production."""
import math
from collections import deque
from statistics import median

from walking_v4 import NS, SustainedWalking


def activity(samples):
    """Compare both adjacent and separated frames without treating a gap as motion."""
    s = list(samples)
    if len(s) > 24:
        s = [s[i*(len(s)-1)//23] for i in range(24)]
    jumps = [min(4, abs(a[1]-b[1])) for a,b in zip(s,s[1:])
             if 0 < b[0]-a[0] <= 600_000_000]
    power, shape = [], []
    for i,(t,r,x) in enumerate(s):
        for b,u,y in s[:i]:
            if 700_000_000 <= t-b <= 3*NS:
                power.append(min(5, abs(r-u)))
                shape.append(math.dist(x,y))
    if len(power)<6 or len(jumps)<5:
        return None
    return median(x[1] for x in s), sorted(shape)[int(.65*len(shape))], sum(power)/len(power), sum(jumps)/len(jumps)


class AdaptiveWalking(SustainedWalking):
    """Use a recent stable reference only on the same link and capture session."""
    def reset(self):
        super().reset()
        self.history = deque(maxlen=64)
        self.reference = None
        self._clear_activity()

    def _clear_activity(self):
        self.onset = self.weak = self.valid_at = None
        self.moving = False

    def _learn(self, now, level, shape, power, alert):
        if self.reference and now-self.reference[0] > 600*NS:
            self.reference = None
            self._clear_activity()
        while self.history and self.history[0][0] <= now-30*NS:
            self.history.popleft()
        self.history.append((now,level,shape,power,alert))
        if (len(self.history)<30 or now-self.history[0][0]<28*NS
                or self.moving or any(row[4] for row in self.history)):
            return
        levels = [row[1] for row in self.history]
        p = sorted(row[3] for row in self.history)
        if max(levels)-min(levels)<=3 and p[int(.85*len(p))]<1.5:
            self.reference = now,median(levels),median(row[2] for row in self.history),median(p)

    def push(self, frame):
        key, last, previous = self.key, self.last, self.evaluated
        ref = self.reference
        super().push(frame)
        now = self.last
        if now is None or self.evaluated != now or (key == self.key and previous == now):
            return
        # The short-window detector resets on gaps over 1.5s. Restore only a
        # stationary baseline after a brief interruption, never an alert.
        if key == self.key and last is not None and 1.5*NS < now-last <= 5*NS:
            self.reference = ref
        if self.result['state']=='unknown':
            self.onset = None
            return
        if self.valid_at is not None and now-self.valid_at > 2*NS:
            self._clear_activity()
        values = activity(self.samples)
        if values is None:
            self._clear_activity()
            return
        level,shape,power,jump = values
        old = self.result['state']=='walking'
        self._learn(now,level,shape,power,old)
        self.result.update(calibrated=self.reference is not None, adaptive=False)
        if not self.reference:
            return
        self.valid_at = now
        _,base,noise,floor = self.reference
        span = self.result['span_db']
        hit = (abs(level-base)>=3 and power>=max(1.5,1.6*floor) and jump>=.9
               and shape>=max(.10,min(.15,1.5*noise)) and span>=3)
        hold = (power>=max(1.1,1.2*floor) and jump>=.8 and shape>=.08
                and span>=2 and self.result['recent']>=.05)
        if hit:
            if self.onset is None:
                self.onset = now
            if now-self.onset>=NS:
                self.moving = True
        else:
            self.onset = None
        if abs(level-base) < 1.5:
            self.moving = False
        if hold:
            self.weak = None
        elif self.weak is None:
            self.weak = now
        elif now-self.weak>=NS:
            self.moving = False
        self.result.update(state='walking' if old or self.moving else 'not_walking',
                           adaptive=self.moving, level_delta_db=level-base,
                           lag_change=round(shape,4), lag_power=round(power,3))
