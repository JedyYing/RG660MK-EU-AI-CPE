import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
import lan_gateway as gw


class Schedule(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.boot = str(uuid.uuid4())
        state = patch.multiple(gw, STATE=Path(tmp.name), dialog=None,
                               preferred=None, reason='starting', health=(None, []),
                               LAST_OK={}, board_boot=None, last_init=None)
        state.start()
        self.addCleanup(state.stop)

    @patch.object(gw, 'preference', return_value=0)
    @patch.object(gw, 'Dialog', side_effect=RuntimeError('0 unavailable'))
    def test_no_second_device_on_failed_load(self, start, pref):
        gw.warm(self.boot)
        gw.warm(self.boot)
        start.assert_called_once_with(0, self.boot)
        self.assertIsNone(gw.active_device())

    @patch.object(gw, 'preference', side_effect=[0, 1])
    @patch.object(gw, 'Dialog')
    def test_no_switch_while_resident(self, start, pref):
        gw.warm(self.boot)
        gw.warm(self.boot)
        start.assert_called_once_with(0, self.boot)
        start.return_value.close.assert_not_called()

    @patch.object(gw, 'Dialog')
    def test_worker_exit_disables_route(self, start):
        gw.warm(self.boot)
        gw.publish(npu=True)
        start.return_value.p.poll.return_value = 1
        self.assertIsNone(gw._pick()[0])
        with patch.object(gw, 'snapshot', return_value=(self.boot, 3000000, False)):
            gw.inspect_idle()
        start.return_value.close.assert_called_once()
        start.assert_called_once()
