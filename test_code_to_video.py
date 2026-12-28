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


class CueCheckTests(unittest.TestCase):
    def run_cli(self, fps, *cues):
        return subprocess.run(
            [sys.executable, "-I", "-B", str(ROOT / "scripts" / "cuecheck.py"),
             "--fps", fps, *cues], capture_output=True, text=True, check=False,
        )

    def test_observed_onset_and_peak_are_distinct(self):
        result = self.run_cli("30", "0.510,15,24", "1.100,34", "1.240")
        self.assertEqual(result.returncode, 0, result.stderr)
        first, late, plan = json.loads(result.stdout)["events"]
        self.assertEqual(first, {
            "seconds": "0.510", "nearest_frame": 15, "onset_frame": 15,
            "offset_ms": -10, "peak_frame": 24, "rise_frames": 9, "rise_ms": 300})
        self.assertEqual(late["offset_ms"], 33.333)
        self.assertNotIn("rise_ms", late)
        self.assertEqual(plan, {"seconds": "1.240", "nearest_frame": 37})

    def test_absolute_samples_and_subframe_marks(self):
        cues = ["0,0,0", "1/48000", "1001/48000", "3003/48000", "4800000/48000,2398"]
        events = json.loads(self.run_cli("24000/1001", *cues).stdout)["events"]
        self.assertEqual([e["nearest_frame"] for e in events], [0, 0, 0, 2, 2398])
        self.assertEqual(events[0]["rise_frames"], 0)
        self.assertEqual(events[-1]["offset_ms"], 16.583)

    def test_invalid_cues_fail_without_partial_results(self):
        for fps, cue in [("0", "1"), ("1/0", "1"), ("24", "-1"),
                         ("24", "0,-1"), ("24", "1,24,23"), ("24", "1,,26"),
                         ("24", "1,24.1"), ("24", "1,2,3,4"), ("24", "nan")]:
            with self.subTest(fps=fps, cue=cue):
                result = self.run_cli(fps, "0", cue)
                self.assertEqual(result.returncode, 2)
                self.assertFalse(result.stdout)
