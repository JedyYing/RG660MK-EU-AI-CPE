"""Regression checks on anonymized office captures, not accuracy targets."""
import unittest
from pathlib import Path
from replay_walk import replay


class WalkReplayTest(unittest.TestCase):
    def check_recording(self, name, expected):
        path = Path(__file__).resolve().parents[1]/'office_20261219'/(name+'.jsonl.gz')
        rows = list(replay(path))
        first = [i['tick'] for i in rows if i['state']=='walking']
        self.assertEqual((len(rows), len(first), sum(i['state']=='unknown' for i in rows)),expected)

    def test_office(self):
        self.check_recording('ktouch_return_67I3I4', (120,0,4))
        self.check_recording('ktouch_away_3TfXWU', (120,0,3))
        self.check_recording('ktouch_rest', (60,1,5))
        self.check_recording('walk_holdout', (72,38,2))
        self.check_recording('walk_validation', (105,28,4))
