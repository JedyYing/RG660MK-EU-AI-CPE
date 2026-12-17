import json
import subprocess
import sys
import unittest
from pathlib import Path


class FieldTest(unittest.TestCase):
    def test_field_reproduction(self):
        root = Path(__file__).parent
        for name, flags in [("validation", ["--initial"]), ("tuned", [])]:
            with self.subTest(name=name):
                out = subprocess.check_output([
                    sys.executable, "detect.py", "validation_frames.jsonl.gz",
                    "--mac", "peer", "--calibration", "15", "--seconds", "80", *flags
                ], cwd=root, text=True)
                expected = (root / (name + ".jsonl")).read_text().splitlines()
                self.assertEqual(len(out.splitlines()), 80)
                for left, right in zip(out.splitlines(), expected):
                    a, b = json.loads(left), json.loads(right)
                    for key in ("second", "state", "n"):
                        self.assertEqual(a[key], b[key])
                    self.assertAlmostEqual(a["score"], b["score"], places=10)
