"""A binary checkbox must have a coherent projection at every sample."""
import os
import sys
import unittest
from unittest.mock import patch

import test_desktop_toggle as toggle

with patch.object(sys, "path", [os.path.dirname(toggle.d.__file__), *sys.path]):
    import desktop_series


class BinaryEvidence(unittest.TestCase):
    setUp = toggle.Toggle.setUp
    tearDown = toggle.Toggle.tearDown
    run_toggle = toggle.Toggle.run_toggle

    def projection(self, states, *, after=False):
        read = self.b.snapshot
        def snapshot(*args):
            result = read(*args)
            if bool(self.b.writes) == after:
                result["tree"]["children"][-1]["states"] = list(states)
            return result
        self.b.snapshot = snapshot

    def refuse(self, *states, start=False):
        self.projection(states)
        self.b.ticket["checked"] = start
        req = dict(toggle.ARGS, expected=start)
        self.assertNotEqual(self.w.capability(**req)["status"], "available")
        self.assertNotEqual(self.w.capabilities([req])["items"][0]["status"], "available")
        with self.assertRaises(toggle.d.TaskError):
            self.w.toggle(toggle.BOX, expected=start)
        with self.assertRaises(toggle.d.TaskError) as err:
            self.run_toggle(start)
        self.assertEqual((err.exception.info["delivery"], self.b.writes), ("not_sent", []))

    def test_partial_is_not_off(self):
        self.refuse("partially_checked")

    def test_partial_is_not_on(self):
        self.refuse("checked", "partially_checked", start=True)

    def test_contradictory_start(self):
        self.refuse("unchecked", "checked", start=True)

    def test_indeterminate_with_off_label(self):
        self.refuse("unchecked", "indeterminate")

    def after(self, states):
        self.projection(states, after=True)
        with self.assertRaises(toggle.d.TaskError) as err:
            self.run_toggle()
        self.assertNotEqual(err.exception.info["delivery"], "confirmed")
        self.assertTrue(self.t.paused)
        with self.assertRaises(toggle.d.TaskError):
            self.run_toggle()
        self.assertEqual(self.b.writes, [True])

    def test_contradictory_readback(self):
        self.after(["checked", "unchecked"])

    def test_partial_readback(self):
        self.after(["checked", "partially_checked"])

    def test_explicit_off_is_usable_with_native_agreement(self):
        self.projection(["unchecked"])
        self.assertEqual(self.run_toggle()["delivery"], "confirmed")
        self.assertEqual(self.b.writes, [True])
