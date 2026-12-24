"""Bounded history of model outputs. All calls are serialized by App.lock."""
from collections import deque

HORIZON = 600
MAX_GAP = 1.5


class WalkHistory:
    def __init__(self):
        self.changes = deque(maxlen=4096)
        self.last = self.boundary = None

    def new_session(self, now):
        self.boundary = now

    def _put(self, at, state):
        if self.changes and self.changes[-1][0] == at:
            self.changes.pop()
        if not self.changes or state != self.changes[-1][1]:
            self.changes.append((at,state))

    def observe(self, now, quality):
        if self.last is not None:
            if now < self.last:
                self.changes.clear()
                self.new_session(now)
            elif now-self.last > MAX_GAP:
                self.new_session(now)
                self._put(self.last+MAX_GAP, ('unknown','unknown',None,'gap'))
        self.last = now
        v5 = quality.get('walking_v5',{})
        state = v5.get('state','unknown')
        reason = None
        if state=='unknown':
            if quality.get('error'):
                reason = 'offline'
            elif quality.get('age_s') is None or quality['age_s'] > MAX_GAP:
                reason = 'gap'
            else:
                reason = 'quality'
        self._put(now,(quality.get('walking_v4',{}).get('state','unknown'),
                       state, v5.get('calibrated'), reason))
        start = now-HORIZON
        while len(self.changes)>1 and self.changes[1][0]<=start:
            self.changes.popleft()
        if self.changes[0][0]<start:
            self.changes[0] = start,self.changes[0][1]

    def sustained(self, now):
        """Require actual alert duration, without rounding holes into hits."""
        if not self.changes or now-self.last > MAX_GAP:
            return dict(state='unknown', seconds=0)
        cutoff = max(now-12, self.boundary if self.boundary is not None else now-12)
        end = now
        duration = 0
        for at,(_,state,_,_) in reversed(self.changes):
            start = max(cutoff, at)
            if state=='walking':
                duration += end-start
            if start <= cutoff:
                break
            end = start
        current = self.changes[-1][1][1]
        if current=='walking' and duration < 10:
            current = 'pending'
        return dict(state=current,seconds=round(duration,3))

    def snapshot(self, now, wall):
        # Anchor monotonic durations once per response to avoid negative intervals
        # when the router corrects its wall clock.
        end = round(wall*1000)
        rows = []
        for stamp,(old,current,ready,reason) in self.changes:
            at = end-round((now-stamp)*1000)
            rows.append(dict(start_ms=at,v4=old,v5=current,calibrated=ready,reason=reason))
        for i,row in enumerate(rows):
            row['end_ms'] = rows[i+1]['start_ms'] if i+1<len(rows) else end
        return dict(end_ms=end,horizon_s=HORIZON,intervals=rows,sustained=self.sustained(now))


def monitor(app):
    import time
    while not app.cap._stop.wait(.25):
        with app.lock:
            app.history.observe(time.monotonic(),app.quality())
