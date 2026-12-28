"""Independent input fixtures for the installed-format gs-lean-code comparator."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


TOOL = Path(__file__).resolve().parent / "skills/gs-lean-code/scripts/compare_cases.py"


def case(value, limit=0):
    return {"input": {"limit": limit}, "observed": value}


class CaseComparisonTests(unittest.TestCase):
    def run_comparison(self, first, repeat, candidate, status):
        with tempfile.TemporaryDirectory() as folder:
            paths = []
            for index, data in enumerate((first, repeat, candidate)):
                path = Path(folder) / f"{index}.json"
                path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
                paths.append(path)
            proc = subprocess.run([sys.executable, "-I", "-B", str(TOOL), *map(str, paths)],
                                  text=True, capture_output=True, cwd=folder, timeout=10)
            self.assertEqual(proc.returncode, status, (proc.stdout, proc.stderr))
            self.assertNotIn("Traceback", proc.stderr)
            return json.loads(proc.stdout) if proc.stdout else None

    def test_object_order_and_identical_errors(self):
        original = {"error": case({"type": "ValueError", "code": 7}), "empty": case(None)}
        other = {"empty": case(None), "error": case({"code": 7, "type": "ValueError"})}
        result = self.run_comparison(original, other, original, 0)
        self.assertEqual(result["matched"], ["empty", "error"])

    def test_regressions_and_gaps_coexist(self):
        stable = {"zero": case(0), "list": case([1, 2]), "gone": case(False), "input": case(3)}
        first = dict(stable, noise=case(1), once=case(2))
        repeat = dict(stable, noise=case(2))
        candidate = {"zero": case(False), "list": case([2, 1]), "input": case(3, 1),
                     "noise": case(3), "once": case(2), "added": case(1)}
        self.assertEqual(self.run_comparison(first, repeat, candidate, 1), {
            "changed": ["list", "zero"], "candidate_missing": ["gone"], "matched": [],
            "input_changed": ["input"], "unstable": ["noise"], "baseline_missing": ["once"],
            "unexpected": ["added"]})

    def test_different_baseline_inputs_are_not_instability(self):
        first = {"same": case(0), "different": case(0), "missing": case(0)}
        repeat = {"same": case(0, 1), "different": case(1, 1), "missing": case(1, 1)}
        candidate = {"same": case(0), "different": case(1, 2)}
        result = self.run_comparison(first, repeat, candidate, 2)
        self.assertEqual(result["input_changed"], ["different", "missing", "same"])
        self.assertEqual(result["candidate_missing"], ["missing"])
        self.assertEqual(result["unstable"], [])
        self.assertEqual(result["matched"], [])
        self.assertEqual(result["changed"], [])

    def test_unstable_baseline_and_changed_candidate_input(self):
        result = self.run_comparison({"x": case(0)}, {"x": case(1)}, {"x": case(0, 1)}, 2)
        self.assertEqual(result["unstable"], ["x"])
        self.assertEqual(result["input_changed"], ["x"])
        self.assertEqual(result["matched"], [])
        self.assertEqual(result["changed"], [])

    def test_more_precision_than_a_float(self):
        original = '{"value":{"input":0,"observed":1.00000000000000001}}'
        other = '{"value":{"input":0,"observed":1.0}}'
        self.assertEqual(self.run_comparison(original, original, other, 1)["changed"], ["value"])

    def test_gaps_do_not_pass(self):
        original = {"a": case(0), "b": case(0)}
        result = self.run_comparison(original, {"a": case(1), "b": case(0)}, {"a": case(0)}, 2)
        self.assertEqual(result["unstable"], ["a"])
        self.assertEqual(result["candidate_missing"], ["b"])

    def test_reused_file_is_not_independent_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "only.json"
            path.write_text(json.dumps({"zero": case(0)}), encoding="utf-8")
            proc = subprocess.run([sys.executable, "-I", "-B", str(TOOL), *([str(path)] * 3)],
                                  text=True, capture_output=True, cwd=folder, timeout=10)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("three separate", proc.stderr)

    def test_malformed_evidence(self):
        ok = {"a": case(0)}
        for invalid in ({}, {"a": {"input": 0}}, {"a": case(float("nan"))},
                        '{"a":{"input":0,"observed":0,"observed":1}}'):
            with self.subTest(data=invalid):
                self.assertIsNone(self.run_comparison(ok, ok, invalid, 2))
