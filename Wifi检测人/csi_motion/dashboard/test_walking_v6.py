import unittest
from walking_v6 import CHAINS, MultiRx, NS
from run_v6 import classify

LIMITS = {k:.04 for k in CHAINS}


def frame(i,k,active=True):
    high = active and i%2
    return dict(tx_mac='a',rx_ts_ns=i*NS//10,rx_path=k,t_rel=i/10,iface='ra0',
                frame_mode='HE-SU',bw=20,capture_session='session',
                rssi=-50 if high else -43,amp=[10,20]*32 if high else [10]*64)


class TestMultiRx(unittest.TestCase):
    def setUp(self):
        self.det = MultiRx('a', LIMITS)

    def feed(self,active,chains=CHAINS):
        results = []
        for i in range(50):
            for k in chains:
                self.det.push(frame(i,k,k in active))
            if i%10==9:
                results.append(self.det.step((i+1)*NS//10))
        return results

    def test_two_chains_and_confirmation(self):
        states = self.feed([1,3])
        self.assertEqual([r['state'] for r in states],
                         ['unknown','unknown','quiet','motion','motion'])
        self.assertEqual(states[-1]['votes'],[1,3])
        self.assertEqual(self.det.step(6*NS)['state'],'unknown')

    def test_single_or_missing_chain(self):
        self.assertEqual(self.feed([3])[-1]['state'],'quiet')
        self.det.reset()
        self.assertEqual(self.feed([1],[1])[-1]['state'],'unknown')

    def test_static_and_spike(self):
        for i in range(50):
            for k in CHAINS:
                self.det.push(frame(i,k,i==31))
        self.assertEqual(self.det.step(5*NS)['votes'],[])

    def test_invalid(self):
        for kwargs in (dict(tx_mac='other'),dict(bw=40),dict(frame_mode='legacy'),
                       dict(amp=[float('nan')]*64),dict(rssi=None),dict(amp=[0]*64),
                       dict(rx_path=0),dict(rssi=-90),dict(amp=[1]*63)):
            self.det.push(dict(frame(0,1),**kwargs))
        self.assertFalse(self.det.rx[1].samples)

    def test_gap_and_session(self):
        self.feed([1,2])
        self.det.push(frame(80,1))
        self.assertEqual(self.det.step(9*NS)['state'],'unknown')
        self.det.push(dict(frame(0,1),capture_session='new'))
        self.assertEqual(self.det.step(NS)['state'],'unknown')

    def test_burst_is_not_history(self):
        for i in range(100):
            for k in CHAINS:
                f = dict(frame(i,k),rx_ts_ns=3*NS-100+i)
                self.det.push(f)
                self.det.push(f)
        self.assertEqual(self.det.step(3*NS)['state'],'unknown')

    def test_stream(self):
        frames = [frame(i,k) for i in range(51) for k in CHAINS]
        result = list(classify(frames,'a',LIMITS))
        self.assertEqual(len(result),5)
        self.assertEqual(result[-1]['state'],'motion')
        self.assertEqual(result[-1]['end_ns'],5*NS)
        with self.assertRaises(ValueError):
            list(classify(frames+frames[:1],'a',LIMITS))
