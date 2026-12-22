import unittest
from shadow import Shadow, flagged


class TestShadow(unittest.TestCase):
    def feed(self, change, extra=lambda i: 32):
        sh = Shadow()
        for i in range(20):
            x = change(i)
            sh.push(dict(rx_ts_ns=i*100_000_000, amp=[10+x, 10-x]*32,
                         extra=extra(i), rx_path=1))
        return sh

    def test_flags(self):
        self.assertFalse(flagged(dict(extra=32)))
        for n in [38, 40, 48, 46, 56]:
            self.assertTrue(flagged(dict(extra=n)))
        s = self.feed(lambda i: 6 if i%2 else 0, lambda i: 40 if i%2 else 32)
        self.assertEqual(s.result['state'], 'no_motion')
        self.assertEqual(s.result['valid'], 10)
        self.assertEqual(s.result['score'], 0)

    def test_movement_and_stale(self):
        s = self.feed(lambda i: i//5)
        self.assertEqual(s.result['state'], 'motion')
        self.assertEqual(s.snapshot(4_000_000_000)['state'], 'unknown')
        s.push(dict(rx_ts_ns=2_000_000_000, rx_path=2, amp=[10]*64, extra=32))
        self.assertEqual(s.result['state'], 'unknown')

    def test_bad_data(self):
        for n in [None, 40]:
            self.assertEqual(self.feed(lambda i: 1, lambda i: n).result['state'], 'unknown')
        self.assertEqual(self.feed(lambda i: 8 if i == 7 else 0).result['state'], 'no_motion')
