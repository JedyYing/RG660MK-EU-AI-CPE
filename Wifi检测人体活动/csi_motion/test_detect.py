import unittest

from detect import Detector


def frame(seq, rx, motion=False):
    # Gain changes in quiet samples must not raise the score.
    amp = [100 + (40 if motion and (i + seq) % 2 else 0) for i in range(64)]
    return dict(tx_mac="aa", rx_path=rx, tx_path=0, frame_mode="HE-SU", rssi=-45,
                pkt_sn=seq % 256, amp=[x * (seq + 1) for x in amp])


def run_seconds(d, n, moving=(), drop=(), replay=False):
    rows = []
    for i in range(n * 5):
        if i // 5 in drop:
            continue
        for rx in (1, 2):
            rows.extend(d.feed(i / 5 + .05, frame(0 if replay else i + 250, rx, i // 5 in moving)))
    return rows + list(d.feed(n))


class Tests(unittest.TestCase):
    def test_wrap_motion_release(self):
        rows = run_seconds(Detector("aa", 5), 12, (6, 7, 8))
        self.assertEqual([x["state"] for x in rows[5:]],
                         ["quiet", "quiet", "quiet", "motion", "motion", "quiet", "quiet"])

    def test_replay(self):
        rows = run_seconds(Detector("aa", 5), 8, replay=True)
        self.assertEqual({x["state"] for x in rows}, {"unknown"})

    def test_gap(self):
        rows = run_seconds(Detector("aa", 5), 11, (5, 6, 7), (8, 9))
        self.assertEqual([r["state"] for r in rows[7:]], ["motion", "unknown", "unknown", "quiet"])

    def test_reject(self):
        d = Detector("aa")
        for bad in [dict(tx_path=1), dict(tx_mac="bb"), dict(amp=[1]*13),
                    dict(amp=[float("nan")]*64), dict(rssi=-92), dict(frame_mode="HT")]:
            list(d.feed(.1, {**frame(1, 2), **bad}))
        self.assertFalse(any(d.bins))
        with self.assertRaises(ValueError):
            list(d.feed(.01))


if __name__ == "__main__":
    unittest.main()
