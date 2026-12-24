import csv
import io
import json
import math
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from analyze_trace import analyze
from csi_tap import Tap, collect


class TraceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / 'input.jsonl'
        self.out = self.root / 'result'

    def stream(self, frames, limit=8192):
        tap = Tap(self.root, limit=limit)
        self.addCleanup(tap.close)
        buf = io.BytesIO()
        with ThreadPoolExecutor(1) as pool:
            task = pool.submit(collect, tap.path, 1, buf)
            deadline = time.monotonic() + 2
            while tap.active is None and time.monotonic() < deadline:
                time.sleep(.005)
            self.assertIsNotNone(tap.active)
            for f in frames:
                tap.push(dict(f, rx_ts_ns=time.monotonic_ns()), True, 2, 0)
            ok = task.result(timeout=5)
        self.source.write_bytes(buf.getvalue())
        return ok

    def test_stream_and_scale(self):
        frames = [dict(i=[3*s, 0], q=[4*s, 0], amp=[5*s, 0]) for s in (1, 2)]
        self.assertTrue(self.stream(frames))
        report = analyze(self.source, self.out, export=True)
        link, = report['links']
        self.assertEqual(link['iq_frames'], 2)
        self.assertEqual(link['accepted'], 2)
        self.assertEqual(link['median_norm_rms'], 0)
        self.assertEqual(link['median_raw_rms'], 5)
        with (self.out / 'frames.csv').open() as f:
            self.assertAlmostEqual(float(list(csv.DictReader(f))[1]['scale_db']), 6.0206, 4)
        v = json.loads((self.out / 'vectors.jsonl').read_text().splitlines()[0])
        self.assertEqual(v['phase_rad'], [math.atan2(4, 3), None])
        self.assertEqual(v['norm_amp'], [2, 0])

    def test_empty(self):
        self.assertFalse(self.stream([]))
        with self.assertRaisesRegex(ValueError, 'no CSI'):
            analyze(self.source, self.out)

    def test_limit(self):
        self.assertFalse(self.stream([dict(amp=[1])], limit=1))
        self.assertEqual(json.loads(self.source.read_text().splitlines()[-1])['reason'], 'limit')

    def test_incomplete(self):
        self.source.write_text('{"kind":"start","seconds":1}\n')
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            analyze(self.source, self.out)

    def test_split_and_gaps(self):
        frames = [dict(t_rel=t, rx_path=rx, amp=a, rx_mcs=m)
                  for t, rx, a, m in [(0, 1, [1, 2], 1), (.05, 2, [1, 2], 1),
                                      (.1, 1, [2, 1], 2), (1, 1, [1, 2], 2),
                                      (1.1, 1, [0, 0], 2)]]
        self.source.write_text(''.join(json.dumps(f)+'\n' for f in frames))
        a, b = analyze(self.source, self.out)['links']
        self.assertEqual((a['pairs'], a['spikes'], a['gaps'], a['zero_frames']), (1, 1, 1, 1))
        self.assertEqual(a['changes']['rx_mcs']['changed_spikes'], 1)
        self.assertEqual(a['changes']['stream']['observed'], 0)
        self.assertEqual((b['pairs'], b['iq_frames']), (0, 0))

    def test_reject_shared_directory(self):
        self.root.chmod(0o755)
        with self.assertRaises(PermissionError):
            Tap(self.root)

class DurationTest(unittest.TestCase):
    def test_duration(self):
        from csi_tap import duration_request, read_duration
        from unittest.mock import Mock
        for n in [1, 60, 150, 151, 240, 300, 480, 600]:
            raw = duration_request(n)
            if n <= 150:
                self.assertEqual(raw, bytes([n]))
            receiver = Mock()
            receiver.recv.side_effect = [bytes([part]) for part in raw]
            self.assertEqual(read_duration(receiver), n)
        for n in (0, -1, 601):
            with self.assertRaises(ValueError):
                duration_request(n)
        receiver.recv.side_effect = [b'\xff', b'\x01', b'']
        with self.assertRaises(ValueError):
            read_duration(receiver)
