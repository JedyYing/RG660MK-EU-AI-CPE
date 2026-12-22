import unittest

from walking import Walking, NS


class WalkTest(unittest.TestCase):
    def setUp(self):
        self.model = Walking()
        self.i = 0

    def feed(self, seconds, shape=True, power=True, extra=0, rx=1, spike=False):
        for j in range(seconds*5):
            i = self.i
            high = j==8 if spike else bool(i%2)
            t = i*NS//5
            self.model.push(dict(amp=([10,20]*32 if high and shape else [10]*64),
                                 rx_path=rx, rx_ts_ns=t, extra=extra,
                                 rssi=-50 if high and power else -40))
            self.i += 1
        return self.model.snapshot(t)['state']

    def test_both_required(self):
        for shape, power in [(True,False),(False,True),(False,False)]:
            self.setUp()
            self.assertEqual(self.feed(6, shape, power), 'not_walking')
        self.assertEqual(self.feed(6), 'walking')
        self.assertEqual(self.feed(6,False,False), 'not_walking')

    def test_spike(self):
        self.assertEqual(self.feed(4, spike=True), 'not_walking')

    def test_reset(self):
        self.assertEqual(self.feed(6), 'walking')
        self.assertEqual(self.feed(1, rx=2), 'unknown')
        self.assertEqual(self.feed(6, rx=2), 'walking')
        self.assertEqual(self.feed(5, extra=16, rx=2), 'unknown')
        self.assertEqual(self.feed(6), 'walking')
        self.assertEqual(self.model.snapshot(self.i*NS//5+2*NS)['state'], 'unknown')
        self.i += 15
        self.assertEqual(self.feed(1), 'unknown')
