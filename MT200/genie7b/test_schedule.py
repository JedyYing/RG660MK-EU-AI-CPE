import unittest
from unittest.mock import patch,Mock
import lan_gateway as gw

def fake(index):
    d=Mock(device=index)
    d.p.poll.return_value=None
    return d

class Schedule(unittest.TestCase):
    def setUp(self):
        gw.preferred=gw.dialog=gw.failed_device=None
        gw.retry_at=0

    def tearDown(self):
        gw.release()

    @patch.object(gw,'preference',return_value=0)
    @patch.object(gw,'Dialog',side_effect=[RuntimeError('0 unavailable'),fake(1)])
    def test_second_on_failed_load(self,start,pref):
        gw.warm()
        gw.warm()
        self.assertEqual(start.call_count,2)
        self.assertEqual(gw.active_device(),1)

    @patch.object(gw,'preference',side_effect=[0,1])
    @patch.object(gw,'Dialog',side_effect=fake)
    def test_releases_before_switch(self,start,pref):
        gw.warm()
        first=gw.dialog
        gw.warm()
        first.close.assert_called_once()
        self.assertEqual(gw.active_device(),1)

    @patch.object(gw,'preference',return_value=0)
    @patch.object(gw,'Dialog',side_effect=fake)
    def test_worker_exit(self,start,pref):
        gw.warm()
        gw.dialog.p.poll.return_value=1
        gw.warm()
        self.assertEqual(gw.active_device(),1)
