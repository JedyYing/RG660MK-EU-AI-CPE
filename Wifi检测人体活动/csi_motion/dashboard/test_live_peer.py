import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
import csi_daemon
from live_peer import links, PHONE, BULB


class LinkTest(unittest.TestCase):
    def test_association(self):
        leases = f'0 {PHONE} 192.168.1.107 phone *\n0 {BULB} 192.168.1.134 bulb *'
        stations = f'Station {PHONE} (on ra0)\nStation {BULB} (on ra0)'
        self.assertEqual(links(stations, leases, ''), [(PHONE,'192.168.1.107',34),(BULB,'192.168.1.134',2)])
        self.assertEqual(links(stations.splitlines()[1], leases, '')[0][0], BULB)
        self.assertEqual(links('', leases, ''), [])

    def test_signal(self):
        with tempfile.TemporaryDirectory() as d, patch.object(csi_daemon,'DATA_DIR', d):
            app=csi_daemon.App(SimpleNamespace(iface='ra0',frame_type=34,fix_chain=0,
                                               auto_peer=True,no_config=False,algorithm='bk'))
            try:
                self.assertIsNone(app.quality()['score'])
                app.switch_peer((PHONE,'192.168.1.107',34))
                self.assertEqual(app.cap.fix_chain,1)
                f=dict(tx_mac=PHONE,rx_path=1,tx_path=0,rssi=-43,amp=[10]*64,
                       pkt_sn=1,host_ts=time.time())
                app.on_frame(dict(f,amp=[1]*13))
                app.on_frame(dict(f,tx_mac=BULB))
                self.assertEqual(app.seq,0)
                app.on_frame(f)
                self.assertIsNone(app.quality()['score'])
                app.on_frame(dict(f,pkt_sn=2,amp=[5,15]*32))
                self.assertGreater(app.det.last_score,0)
                self.assertIsNone(app.quality()['error'])
                app.valid_at-=4
                self.assertIsNone(app.quality()['score'])
                app.switch_peer((BULB,'192.168.1.134',2))
                self.assertFalse(app.scores)
                self.assertIsNone(app.quality()['score'])
            finally:
                app.stop()

    def test_trace_before_rx_filter(self):
        with tempfile.TemporaryDirectory() as d, patch.object(csi_daemon, 'DATA_DIR', d):
            app = csi_daemon.App(SimpleNamespace(iface='ra0', frame_type=34, fix_chain=0,
                                                 auto_peer=True, no_config=False, algorithm='bk'))
            try:
                app.tap = Mock()
                app.switch_peer((PHONE, '192.168.1.107', 34))
                f = dict(tx_mac=PHONE, rx_path=1, tx_path=0, rssi=-43, amp=[10]*64,
                         i=[6]*64, q=[8]*64, pkt_sn=1, host_ts=time.time())
                app.on_frame(dict(f, tx_mac=BULB))
                app.on_frame(dict(f, rx_path=0))
                app.on_frame(f)
                app.on_frame(dict(f, rx_path=2))
                self.assertEqual(app.seq, 1)
                self.assertEqual(app.selected_rx, 1)
                self.assertEqual([call.args[1] for call in app.tap.push.call_args_list],
                                 [False, True, False])
                self.assertEqual(app.tap.push.call_args_list[1].args[0]['i'], [6]*64)
            finally:
                app.stop()
