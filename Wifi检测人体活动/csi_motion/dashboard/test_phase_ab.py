import cmath
import csv
import unittest
from phase_ab import FILES, playback, phase_spread, metrics


class PhaseTest(unittest.TestCase):
    def test_linear_offset_and_missing(self):
        x = [complex(5,k%7) for k in range(64)]
        y = [z*cmath.exp(1j*(.7+.13*k)) for k,z in enumerate(x)]
        self.assertAlmostEqual(phase_spread(x,y),0)
        self.assertGreater(phase_spread(x,[z*cmath.exp(1j*.02*k*k) for k,z in enumerate(x)]),.5)
        self.assertIsNone(phase_spread(x,[0j]*64))

    def test_unknown(self):
        self.assertEqual(metrics([0,None,1,1,0,1]),[3,1,2,3])

    def test_v3_matches_saved_ticks(self):
        prior={}
        for filename in ['walk_ticks_v3.csv','seated_v3_ticks.csv','seated_v3_162248_ticks.csv']:
            with (FILES/filename).open() as stream:
                for row in csv.DictReader(stream):
                    prior.setdefault(row['segment'],[]).append(
                        {'unknown':None,'walking':1,'not_walking':0}[row['state']])
        for name, flags in prior.items():
            if (FILES/(name+'.jsonl.gz')).exists():
                with self.subTest(name=name):
                    self.assertEqual([a for _,a,_ in playback(name)],flags)
