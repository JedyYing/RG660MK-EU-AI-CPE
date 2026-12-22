import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from channel_profile import NS, Profile, calibrate, link

FRAME = dict(iface='ra0', tx_mac='peer', tx_path=0, rx_path=1, frame_mode='VHT',
             bw=20, prim_ch_idx=0, stream=65, n_sub=64, extra=0, rssi=-45, amp=[1]*64)
REF = dict(version=1, shape=[1]*64, link=link(FRAME), channel=6, spread=0)


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.det = Profile(REF)
        self.i = 0

    def feed(self, seconds, delta=0, channel=6, **kwargs):
        for _ in range(seconds*5):
            t = self.i*NS//5
            f = dict(FRAME, rx_ts_ns=t, amp=[10+delta, 10-delta]*32)
            f.update(kwargs)
            self.det.push(f, channel)
            self.i += 1
        return self.det.snapshot(self.i*NS//5)['state']

    def test_transitions(self):
        self.assertEqual(self.feed(4), 'unknown')
        self.assertEqual(self.feed(4), 'reference')
        self.assertEqual(self.feed(1, 6), 'reference')
        self.assertEqual(self.feed(6, 6), 'changed')
        self.assertEqual(self.feed(1), 'changed')
        self.assertEqual(self.feed(7), 'reference')
        self.assertEqual(self.feed(9, 1), 'unknown')

    def test_bad_link(self):
        for key, value in [('tx_mac','bulb'), ('rx_path',2), ('bw',40),
                           ('frame_mode','HT'),('extra',32),('stream',66)]:
            self.assertEqual(self.feed(8, 5), 'changed')
            self.assertEqual(self.feed(1, **{key:value}), 'unknown')
        self.assertEqual(self.feed(8, 5), 'changed')
        self.assertEqual(self.feed(1, channel=11), 'unknown')

    def test_invalid_and_stale(self):
        self.assertEqual(self.feed(8, 4), 'changed')
        self.assertEqual(self.det.snapshot(12*NS)['state'], 'unknown')
        self.i += 30
        self.assertEqual(self.feed(1, 4), 'unknown')
        for opts in [dict(extra=16), dict(amp=[0]*64), dict(extra=None), dict(amp=[1]*8)]:
            self.assertEqual(self.feed(8, **opts), 'unknown')

    def test_calibrate(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'trace'
            def save(frames, drops=0):
                records = [dict(kind='start', seconds=30, start_ns=0), *frames,
                           dict(kind='end', frames=len(frames), reason='complete', dropped=drops)]
                path.write_text(''.join(json.dumps(r)+'\n' for r in records))
            rows = [dict(FRAME, accepted=True, rx_ts_ns=i*NS//5) for i in range(150)]
            save(rows)
            self.assertEqual(calibrate(path, 6), REF)
            save(rows, 1)
            with self.assertRaises(ValueError):
                calibrate(path, 6)
            save(rows[:100])
            with self.assertRaises(ValueError):
                calibrate(path, 6)
            for r in rows[:25]:
                r['amp'] = [1, 5]*32
            save(rows)
            with self.assertRaises(ValueError):
                calibrate(path, 6)

    def test_app(self):
        import csi_daemon
        with tempfile.TemporaryDirectory() as d, patch.object(csi_daemon, 'DATA_DIR', d):
            path = Path(d)/'ref'
            path.write_text(json.dumps(REF))
            app = csi_daemon.App(SimpleNamespace(iface='ra0', frame_type=34, fix_chain=0,
                auto_peer=True, no_config=False, algorithm='bk', profile_ref=path))
            try:
                app.switch_peer(('peer','192.168.1.102',34))
                app.profile_channel = 6
                app.channel_checked = time.monotonic()
                now = time.monotonic_ns()
                for i in range(40):
                    app.on_frame(dict(FRAME, rx_ts_ns=now-(39-i)*NS//5,
                                      host_ts=time.time()-(39-i)/5, pkt_sn=i))
                self.assertEqual(app.quality()['profile']['state'], 'reference')
                self.assertEqual(app.quality()['walking']['state'], 'not_walking')
                self.assertEqual(app.seq, 40)
                app.channel_checked -= 6
                self.assertEqual(app.quality()['profile']['state'], 'unknown')
                self.assertEqual(app.quality()['walking']['state'], 'unknown')
                app.switch_peer(None)
                self.assertEqual(app.quality()['profile']['state'], 'unknown')
            finally:
                app.stop()
