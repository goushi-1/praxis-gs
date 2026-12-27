"""Check scroll-to-frame mapping without a browser, dependencies or media."""
import json
from pathlib import Path
import subprocess
import sys
import unittest


TOOL = Path(__file__).resolve().parent / "skills" / "scroll-story" / "scripts" / "scroll_map.py"


class ScrollMapTests(unittest.TestCase):
    def run_plan(self, counts, keys, samples):
        return subprocess.run(
            [sys.executable, "-I", "-B", str(TOOL), "--frames", *counts.split(),
             "--keys", *keys.split(), "--at", *samples.split()],
            capture_output=True, text=True,
        )

    def test_hold_seam_reverse_and_clamp(self):
        result = self.run_plan("41 61", "0:0 1:1 2:1 4:2", "-1 0.99 1 1.5 2 2.5 4 5 2.5 0")
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = json.loads(result.stdout)
        self.assertEqual([(r["clip"], r["frame"]) for r in rows], [
            (0, 0), (0, 40), (1, 0), (1, 0), (1, 0), (1, 15),
            (1, 60), (1, 60), (1, 15), (0, 0),
        ])
        self.assertEqual(rows[5], rows[8])
        self.assertEqual(rows[5]["t"], "5/4")

    def test_reverse_section_single_frame_and_half_step(self):
        result = self.run_plan("3 1", "0:2 1:1 2:0", "0 0.5 1 1.25 1.75 2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([r["frame"] for r in json.loads(result.stdout)], [0, 0, 0, 2, 1, 0])

    def test_reject_invalid_plans_without_partial_output(self):
        for keys in ["0:0", "0:0 0:1", "2:0 1:1", "0:0 1:2", "0:-1 1:0", "0:0 1", "0:0 1:1/0"]:
            with self.subTest(keys=keys):
                result = self.run_plan("3", keys, "0 1")
                self.assertEqual(result.returncode, 2)
                self.assertFalse(result.stdout)
        for count, samples in [("0", "1"), ("3", "1 nan")]:
            result = self.run_plan(count, "0:0 1:1", samples)
            self.assertEqual(result.returncode, 2)
            self.assertFalse(result.stdout)
