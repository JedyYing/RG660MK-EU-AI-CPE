import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from live_peer import BULB, links
from replay_v5 import ROOT, metrics, paired
from walking import Walking
from walking_v5 import AdaptiveWalking, NS

PEER = '02:01:02:03:04:05'


def frame(i, level=-50, motion=False):
    high = motion and i%2
    return dict(rx_ts_ns=i*NS//5, rx_path=1, extra=0, tx_mac=PEER,
                tx_path=0, frame_mode='VHT', bw=20, stream=65, n_sub=64,
                amp=[10,20]*32 if high else [10]*64, rssi=level+(4 if high else 0))


class AdaptiveTest(unittest.TestCase):
    def setUp(self):
        self.det = AdaptiveWalking()
        self.i = 0

    def feed(self,seconds,**kw):
        for _ in range(seconds*5):
            self.det.push(frame(self.i,**kw))
            self.i += 1
        return self.det.result

    def test_causal(self):
        self.assertFalse(self.feed(20)['calibrated'])
        self.assertTrue(self.feed(15)['calibrated'])
        self.assertTrue(self.feed(10,level=-46,motion=True)['adaptive'])
        self.assertEqual(self.feed(6)['state'],'not_walking')
        self.assertEqual(self.det.snapshot(60*NS)['state'],'unknown')

    def test_level_step(self):
        self.feed(35)
        for i in range(50):
            self.det.push(frame(self.i+i,level=-39))
            self.assertEqual(self.det.result['state'],'not_walking')

    def test_unknown_reset(self):
        self.feed(35)
        self.feed(10,level=-46,motion=True)
        self.i += 10
        self.assertEqual(self.feed(1)['state'],'unknown')
        self.assertIsNotNone(self.det.reference)
        self.assertFalse(self.det.moving)
        self.det.push(dict(frame(self.i),rx_path=2))
        self.assertIsNone(self.det.reference)
        self.assertEqual(self.det.result['state'],'unknown')

    def test_outage_and_rewind(self):
        for new_time in (1,500):
            self.setUp()
            self.feed(35)
            self.det.push(frame(new_time))
            self.assertIsNone(self.det.reference)

    @patch.dict(os.environ,CSI_FIXED_PHONE=PEER,CSI_WALK_V5='1')
    def test_fixed(self):
        leases = f'0 {PEER} 192.168.1.2 mobile *\n0 {BULB} 192.168.1.3 lamp *'
        stations = f'Station {BULB} (on ra0)'
        self.assertEqual(links(stations,leases,''),[])
        self.assertEqual(links(stations+f'\nStation {PEER} (on ra0)',leases,''),
                         [(PEER,'192.168.1.2',34)])
        import csi_daemon
        with tempfile.TemporaryDirectory() as d, patch.object(csi_daemon,'DATA_DIR',d):
            app = csi_daemon.App(SimpleNamespace(iface='ra0',frame_type=34,fix_chain=0,
                auto_peer=True,no_config=False,algorithm='bk'))
            try:
                app.switch_peer((PEER,'192.168.1.2',34))
                now = time.monotonic_ns()
                control = Walking()
                for i in range(225):
                    f = dict(frame(i, -46 if i>=175 else -50, i>=175),
                             rx_ts_ns=now-(224-i)*NS//5,host_ts=time.time()-(224-i)/5,pkt_sn=i)
                    control.push(f)
                    app.on_frame(f)
                self.assertTrue(app.quality()['walking_v5']['adaptive'])
                self.assertEqual(app.quality()["walking"],control.snapshot(time.monotonic_ns()))
                app.on_frame(dict(f,frame_mode='HT',pkt_sn=226))
                self.assertEqual(app.quality()['walking_v5']['state'],'unknown')
                app.switch_peer(None)
                self.assertEqual(app.quality()['walking_v5']['state'],'unknown')
            finally:
                app.stop()

    def test_paired(self):
        rows=list(paired(ROOT/'office_20261221/ktouch_1753_verify.jsonl.gz'))
        self.assertEqual(len(rows),300)
        self.assertEqual(metrics([x[2] for x in rows[:60]]),(0,0,''))
        self.assertEqual(metrics([x[1] for x in rows[60:240]]),(87,12,14))
        self.assertEqual(metrics([x[2] for x in rows[60:240]]),(135,10,7))
