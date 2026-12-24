"""Causal multi-RX movement candidate for one fixed HE-SU 20 MHz link."""
from collections import deque
from math import dist, hypot, isfinite

NS = 1_000_000_000
CHAINS = (1, 2, 3)


def quantile(values, fraction):
    ordered = sorted(values)
    return ordered[int((len(ordered)-1)*fraction)]


class Receiver:
    def __init__(self):
        self.samples = deque(maxlen=512)

    def add(self, t, rssi, amp):
        if (not isinstance(rssi,(float,int)) or not -75 <= rssi < 0
                or not isinstance(amp,(list,tuple)) or len(amp)!=64
                or not all(isinstance(x,(float,int)) and x>=0 and isfinite(x) for x in amp)):
            return
        norm = hypot(*amp)
        if not norm or not isfinite(norm):
            return
        if self.samples and t == self.samples[-1][0]:
            return
        self.samples.append((t,rssi,tuple(x/norm for x in amp)))

    def measure(self, now, tones=False):
        # One representative per 100 ms avoids giving bursts extra weight.
        bins = {}
        for t,r,x in reversed(self.samples):
            if t <= now-3*NS:
                break
            bins.setdefault((now-t)//100_000_000,(t,r,x))
        points = list(bins.values())
        if (len(points)<9 or now-points[0][0]>600_000_000
                or points[0][0]-points[-1][0]<2*NS):
            return None
        pairs = [(a[2],b[2]) for a,b in zip(points,points[1:])
                 if 60_000_000<=a[0]-b[0]<=350_000_000]
        if len(pairs)<7:
            return None
        power = [r for t,r,x in points]
        values = dict(change=quantile([dist(x,y) for x,y in pairs],.35),
                      span=quantile(power,.9)-quantile(power,.1), pairs=len(pairs))
        if tones:
            values['tones'] = [quantile([abs(x[j]-y[j]) for x,y in pairs],.35)
                               for j in range(64)]
        return values


class MultiRx:
    """One instance per transmitter. Call step once each second in time order."""
    def __init__(self, peer, thresholds):
        if not peer or set(thresholds)!=set(CHAINS) or not all(
                isfinite(v) and v>0 for v in thresholds.values()):
            raise ValueError('A fixed peer and three positive thresholds are required')
        self.peer = peer
        self.thresholds = dict(thresholds)
        self.reset()

    def reset(self):
        self.rx = {k:Receiver() for k in CHAINS}
        self.session = self.last = self.tick = None
        self.hits = 0

    def push(self, f):
        if (f.get('tx_mac')!=self.peer or f.get('rx_path') not in CHAINS
                or f.get('iface')!='ra0' or f.get('frame_mode')!='HE-SU' or f.get('bw')!=20):
            return
        t = f.get('rx_ts_ns')
        if not isinstance(t,int) or not f.get('capture_session'):
            return
        if (self.session != f['capture_session'] or
                (self.last is not None and not 0 <= t-self.last <= NS)):
            self.reset()
        self.last = t
        self.session = f['capture_session']
        self.rx[f['rx_path']].add(t,f.get('rssi'),f.get('amp'))

    def step(self, now, tones=False):
        if self.last is not None and now<self.last:
            raise ValueError('Cannot score before the latest frame')
        if self.tick is not None:
            if now-self.tick < NS//2:
                raise ValueError('Call step once per second')
            if now-self.tick>1.5*NS:
                self.hits = 0
        self.tick = now
        values = {k:r.measure(now,tones) for k,r in self.rx.items()}
        votes = [k for k,x in values.items() if x and x['change']>=self.thresholds[k]
                 and x['span']>=2]
        valid = sum(x is not None for x in values.values())
        self.hits = self.hits+1 if len(votes)>=2 else 0
        state = ('unknown' if valid<2 else
                 'motion' if self.hits>=2 else 'quiet')
        return dict(state=state,valid=valid,votes=votes,rx=values)
