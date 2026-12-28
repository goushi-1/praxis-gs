"""Offline checks for the standalone gs-code-to-video skill."""
import json
from pathlib import Path
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parent / "skills" / "gs-code-to-video"


class ShotPlanTests(unittest.TestCase):
    def run_cli(self, fps, *lengths):
        return subprocess.run(
            [sys.executable, "-I", "-B", str(ROOT / "scripts" / "shotplan.py"),
             "--fps", fps, "--rate", "48000", *map(str, lengths)],
            capture_output=True, text=True, check=False,
        )

    def test_example(self):
        result = self.run_cli("24", 48, 72, 24)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual((data["frames"], data["seconds"], data["samples"]), (144, "6", 288000))
        self.assertEqual(data["shots"][1], {
            "frames": [48, 120], "samples": [96000, 240000], "inspect": [48, 84, 119]})

    def test_fractional_rate(self):
        data = json.loads(self.run_cli("30000/1001", *([1] * 100)).stdout)
        self.assertEqual(data["samples"], 160160)
        for i, shot in enumerate(data["shots"]):
            self.assertEqual(shot["inspect"], [i])
            self.assertEqual(shot["samples"], [round(i * 1601.6), round((i + 1) * 1601.6)])

    def test_invalid_timebase(self):
        for args in [("1/0", 3), ("0", 3), ("24", 0), ("24", -1)]:
            with self.subTest(args=args):
                result = self.run_cli(*args)
                self.assertEqual(result.returncode, 2)
                self.assertFalse(result.stdout)
