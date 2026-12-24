import unittest

from walk_history import WalkHistory
from replay_history_v5 import replay, ROOT, metrics


class HistoryTest(unittest.TestCase):
    def setUp(self):
        self.h = WalkHistory()

    def record(self,t,state='walking',ready=True):
        self.h.observe(t,dict(age_s=.05,walking_v5=dict(state=state,calibrated=ready)))

    def test_real_duration(self):
        for i in range(10):
            self.record(i)
        self.assertEqual(self.h.sustained(9.99)['state'],'pending')
        self.record(10)
        self.assertEqual(self.h.sustained(10)['state'],'walking')
        self.record(10.1,'unknown')
        self.assertEqual(self.h.sustained(10.1)['state'],'unknown')
        self.record(11)
        self.assertEqual(self.h.sustained(11)['seconds'],10.1)
        self.record(11.5,'not_walking')
        self.assertEqual(self.h.sustained(11.5)['state'],'not_walking')
        self.h.new_session(12)
        self.record(12)
        self.assertEqual(self.h.sustained(12)['seconds'],0)

    def test_gap(self):
        for i in range(11):
            self.record(i)
        self.record(17)
        snap = self.h.snapshot(17,100)
        self.assertEqual(snap['sustained']['state'],'pending')
        self.assertEqual(snap['sustained']['seconds'],0)
        rows = snap['intervals']
        self.assertEqual(rows[1]['reason'],'gap')
        self.assertEqual(rows[1]['end_ms']-rows[1]['start_ms'],5500)
        self.assertEqual(rows[-1]['end_ms'],100000)
        self.record(1)
        self.assertEqual(len(self.h.changes),1)

    def test_retention(self):
        for i in range(1000):
            self.record(i,ready=i%2==0)
        snap=self.h.snapshot(999,2000)
        rows=snap['intervals']
        self.assertEqual(rows[0]['start_ms'],1400000)
        self.assertEqual(sum(r['end_ms']-r['start_ms'] for r in rows),600000)
        self.assertEqual(snap['sustained']['seconds'],12)

    def test_brief_alert(self):
        self.record(0,'not_walking')
        self.record(.3)
        self.record(.9,'not_walking')
        self.record(1.1,'not_walking')
        self.assertAlmostEqual(self.h.sustained(1.1)['seconds'],.6)
        self.assertEqual(len(self.h.changes),3)

    def test_replay(self):
        rows=list(replay(ROOT/'office_20261221/ktouch_1753_verify.jsonl.gz'))
        self.assertEqual(metrics([r[1] for r in rows[60:240]]),(135,10,7))
        self.assertEqual(metrics([r[2] for r in rows[60:240]]),(67,9,17))
        self.assertTrue(all(r[1]=='walking' for r in rows if r[2]=='walking'))
