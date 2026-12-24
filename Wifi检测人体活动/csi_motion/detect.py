"""One-second CSI motion estimates. All times are relative host read times."""
import argparse
import gzip
import json
import math
import statistics as stats
from collections import Counter, deque


def score(samples):
    # Collapse bursts before measuring variation across time.
    groups = {}
    for t, v in samples:
        groups.setdefault(int(t * 5), []).append(v)
    if len(groups) < 3 or len(samples) < 5:
        return None
    centers = [[stats.median(col) for col in zip(*g)] for g in groups.values()]
    return stats.mean(stats.pstdev(col) for col in zip(*centers))


class Detector:
    def __init__(self, mac, calibration=10, tx=0, legacy=False, initial=False):
        self.mac = mac.lower()
        self.tx = tx
        self.legacy = legacy
        self.initial = initial
        self.calibration = calibration
        self.second = 0
        self.bins = [[] for _ in range(4)]
        self.history = [deque(maxlen=256) for _ in self.bins]
        self.baseline = []
        self.threshold = None
        self.votes = deque(maxlen=3)
        self.active = False
        self.stats = Counter()
        self.last = 0

    def feed(self, t, f=None):
        if not math.isfinite(t) or t < self.last or t - self.last > 3600:
            raise ValueError("invalid relative time or mixed sessions")
        self.last = t
        while self.second + 1 <= t:
            yield self.finish()
            self.second += 1
            self.bins = [[] for _ in self.bins]
        if f is None:
            return
        self.stats["rows"] += 1
        if f.get("tx_mac", "").lower() != self.mac:
            return
        rx = f.get("rx_path")
        if rx not in range(4) or f.get("tx_path", None if self.legacy else -1) != self.tx:
            return
        if not self.legacy and (f.get("frame_mode") != "HE-SU" or f.get("bw", 20) != 20):
            return
        amp = f.get("amp", [])
        if len(amp) != 64 or not all(math.isfinite(x) and x >= 0 for x in amp):
            return
        m = sum(amp) / 64
        if m <= 0 or not -75 <= f.get("rssi", -128) < 0:
            return
        # Keep raw sequence numbers intact. They wrap and can repeat across paths.
        key = tuple(amp)
        if key in self.history[rx]:
            self.stats["repeat"] += 1
            return
        self.history[rx].append(key)
        self.bins[rx].append((t, [x / m for x in amp]))
        self.stats["rx" + str(rx)] += 1

    def finish(self):
        paths = {i: score(b) for i, b in enumerate(self.bins)}
        valid = [x for x in paths.values() if x is not None]
        value = stats.median(valid) if len(valid) >= 2 or (self.legacy and valid) else None
        state = "unknown"
        if self.second < self.calibration:
            if value is not None:
                self.baseline.append(value)
                state = "calibrating"
            if self.second + 1 == self.calibration and len(self.baseline) >= .8 * self.calibration:
                med = stats.median(self.baseline)
                mad = stats.median(abs(x - med) for x in self.baseline)
                self.threshold = max(.025 if self.initial else .06, med * 1.6, med + 3 * mad)
        elif value is not None and self.threshold is not None:
            self.votes.append(value > self.threshold)
            if sum(self.votes) >= (2 if self.initial else 3):
                self.active = True
            elif not any(list(self.votes)[-3 if self.initial else -2:]):
                self.active = False
            state = "motion" if self.active else "quiet"
        else:
            self.active = False
            self.votes.clear()
        return dict(second=self.second, state=state, score=value, threshold=self.threshold,
                    paths=paths, n=[len(b) for b in self.bins])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("file")
    parser.add_argument("--mac", required=True)
    parser.add_argument("--live", metavar="PEER_IP")
    parser.add_argument("--seconds", type=int)
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--calibration", type=int, default=10)
    parser.add_argument("--legacy", action="store_true", help="diagnostic only, no TX tags")
    parser.add_argument("--initial", action="store_true", help="reproduce first field trial")
    args = parser.parse_args()
    if args.calibration < 5 or (args.live and args.legacy):
        parser.error("need >=5 calibration seconds and labeled TX paths for live mode")
    d = Detector(args.mac, args.calibration, None if args.legacy else 0, args.legacy, args.initial)

    def emit(t, f=None):
        for row in d.feed(t, f):
            print(json.dumps(row), flush=True)

    if args.live:
        from capture import capture
        import ipaddress
        capture(args.seconds or 30, ipaddress.IPv4Address(args.live), args.file, args.refresh, emit)
    else:
        opener = gzip.open if args.file.endswith(".gz") else open
        with opener(args.file, "rt") as src:
            for line in src:
                f = json.loads(line)
                emit(f["t_rel"], f)
    end = args.seconds or (30 if args.live else 0)
    if end > d.last:
        emit(end)


if __name__ == "__main__":
    main()
