"""Experimental CSI motion indicator. No feedback into the BK state machine."""
import math
from collections import deque
from statistics import median

# Connac3 CSI v1.2, Extra Information: NBI[2:1], ACI[3], BFAGC[4].
QUALITY_MASK = 0x1e


def flagged(frame):
    extra = frame.get('extra')
    return isinstance(extra, int) and bool(extra & QUALITY_MASK)


class Shadow:
    """Score recent channel shape changes in wall-time bins, not packet counts."""
    def __init__(self, threshold=5.0):
        self.threshold = threshold
        self.key = None
        self.samples = deque(maxlen=256)
        self.last = self.last_eval = None
        self.result = dict(state='unknown', score=None)

    def push(self, f):
        t = f.get('rx_ts_ns')
        if t is None:
            self.samples.clear()
            self.result = dict(state='unknown', score=None)
            return
        key = tuple(f.get(k) for k in ('capture_session', 'tx_mac', 'tx_path', 'rx_path',
                                       'bw', 'frame_mode', 'prim_ch_idx', 'stream'))
        key += (f.get('extra', 0) & 32 if isinstance(f.get('extra'), int) else None,)
        if self.key != key or self.last is None or t < self.last or t-self.last > 1_000_000_000:
            self.samples.clear()
            self.last_eval = None
            self.key = key
        self.last = t
        a = f.get('amp') or ()
        v = None
        if (isinstance(f.get('extra'), int) and not flagged(f) and len(a) == 64
                and all(math.isfinite(x) and x >= 0 for x in a) and sum(a)):
            scale = 64 / sum(a)
            v = tuple(x * scale for x in a)
        self.samples.append((t, v))
        while self.samples and self.samples[0][0] <= t-2_000_000_000:
            self.samples.popleft()
        if self.last_eval is not None and t-self.last_eval < 250_000_000:
            return
        self.last_eval = t
        bins = [[] for _ in range(4)]
        for at, vec in self.samples:
            if vec is not None:
                bins[(t-at)//500_000_000].append(vec)
        valid = sum(map(len, bins))
        self.result = dict(state='unknown', score=None, valid=valid, total=len(self.samples),
                           threshold=self.threshold)
        if valid < 5 or not bins[0] or not bins[3] or sum(map(bool, bins)) < 3:
            return
        centers = [tuple(map(median, zip(*b))) for b in bins if b]
        # Median of all inter-bin distances limits the effect of an isolated jump.
        score = median(sum(abs(x-y) for x, y in zip(a, b)) * 100 / 64
                       for i, a in enumerate(centers) for b in centers[:i])
        self.result.update(score=round(score, 4),
                           state='motion' if score > self.threshold else 'no_motion')

    def snapshot(self, now_ns):
        if self.last_eval is None or now_ns-self.last_eval > 1_000_000_000:
            return dict(state='unknown', score=None)
        return self.result.copy()
