import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from replay_v4 import ROOT, replay, metrics
from walking_v4 import NS, SustainedWalking


def frame(i, power=True, shape=True):
    return dict(rx_ts_ns=i*NS//5, rx_path=1, extra=0, tx_mac='peer',
                tx_path=0, frame_mode='VHT', bw=20, stream=65, n_sub=64,
                amp=[10,20]*32 if shape and i%2 else [10]*64,
                rssi=-44 if power and i%2 else -48)


class V4Tests(unittest.TestCase):
    def test_joint_and_release(self):
        for power, shape in [(True,False),(False,True),(True,True)]:
            m = SustainedWalking()
            for i in range(180):
                m.push(frame(i,power,shape))
            self.assertLessEqual(len(m.votes),30)
            self.assertEqual(m.result['sustained'],power and shape)
            self.assertEqual(m.result['state']=='walking',power and shape)
            for i in range(180,210):
                m.push(frame(i,False,False))
            self.assertEqual(m.result['state'],'not_walking')

    def test_reset_and_stale(self):
        for change in [dict(rx_path=2),dict(capture_session='new'),dict(rx_ts_ns=42*NS)]:
            m = SustainedWalking()
            for i in range(180):
                m.push(frame(i))
            self.assertEqual(m.snapshot(39*NS)['state'],'unknown')
            m.push(dict(frame(180),**change))
            self.assertEqual(m.result['state'],'unknown')
            self.assertFalse(any(v for _,v in m.votes))

    def test_no_extra_votes_or_spike(self):
        m = SustainedWalking()
        for i in range(175):
            f = frame(i,i==81,i==81)
            m.push(f)
            before = list(m.votes)
            m.push(f)
            self.assertEqual(before,list(m.votes))
            self.assertNotEqual(m.result['state'],'walking')
        for i in range(175,205):
            m.push(dict(frame(i),extra=16))
        self.assertEqual(m.result['state'],'unknown')

    def test_replay(self):
        rows = list(replay(ROOT/'office_20261221/ktouch_quiet_walk_1636.jsonl.gz'))
        self.assertEqual(len(rows),360)
        self.assertEqual(metrics([r[2] for r in rows[:225]]),(0,0,''))
        self.assertEqual(metrics([r[2] for r in rows[225:345]]),(73,15,16))
        self.assertEqual(metrics([r[1] for r in rows[225:345]]),(43,7,15))

    def test_opt_in(self):
        import csi_daemon
        with tempfile.TemporaryDirectory() as d, patch.object(csi_daemon,'DATA_DIR',d):
            for enabled in (False,True):
                with patch.dict(os.environ,CSI_WALK_V4=str(int(enabled))):
                    app = csi_daemon.App(SimpleNamespace(iface='ra0',frame_type=34,fix_chain=0,
                        auto_peer=True,no_config=False,algorithm='bk'))
                try:
                    app.switch_peer(('peer','192.168.1.102',34))
                    now = time.monotonic_ns()
                    for i in range(180):
                        app.on_frame(dict(frame(i),rx_ts_ns=now-(179-i)*NS//5,
                                          host_ts=time.time()-(179-i)/5,pkt_sn=i))
                    result = app.quality()
                    self.assertEqual(result['walking']['state'],'not_walking')
                    self.assertEqual('walking_v4' in result,enabled)
                    if enabled:
                        self.assertEqual(result['walking_v4']['state'],'walking')
                        app.switch_peer(None)
                        self.assertEqual(app.quality()['walking_v4']['state'],'unknown')
                finally:
                    app.stop()
