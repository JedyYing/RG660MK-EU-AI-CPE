"""Exercise the deployed CSI response format without touching the radio."""
import io
import json
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
with patch('os.makedirs'):  # Board snapshot directory is created at import.
    from csi_vision_fusion import Fusion


class CsiSourceTest(unittest.TestCase):
    def read(self, **fields):
        response = io.BytesIO(json.dumps(fields).encode())
        with patch('urllib.request.urlopen', return_value=response):
            return Fusion().read_csi()

    def test_states(self):
        for state, expected in [('motion', True), ('quiet', False), ('unknown', None)]:
            with self.subTest(state=state):
                result = self.read(version=6, state=state, ts=time.time(),
                                   valid=2, votes=[2, 3] if expected else [])
                self.assertIs(result['present'], expected)
                self.assertEqual(result['activity'], bool(expected))
                self.assertIsNone(result['error'])
                self.assertIsNone(result['score'])

    def test_stale_motion(self):
        result = self.read(version=6, state='motion', ts=time.time()-30, valid=3)
        self.assertIsNone(result['present'])
        self.assertEqual(result['reason'], 'stale')
        self.assertFalse(result['activity'])

    def test_offline(self):
        with patch('urllib.request.urlopen', side_effect=ConnectionRefusedError('offline')):
            result = Fusion().read_csi()
        self.assertIsNone(result['present'])
        self.assertEqual(result['error'], 'offline')

    def test_legacy(self):
        self.assertEqual(self.read(present=True, score=0.11)['score'], 0.11)
