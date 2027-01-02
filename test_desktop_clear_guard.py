"""The old value and original field binding must survive late document checks."""
import unittest
from unittest.mock import patch

import test_desktop_clear as fixture


class ClearGuard(unittest.TestCase):
    setUp = fixture.Clear.setUp
    tearDown = fixture.Clear.tearDown
    clear = fixture.Clear.clear
    denied = fixture.Clear.denied

    def after_document(self, change, *, method=None, code="window_changed"):
        dispatch_identity = self.w._dispatch_identity
        called = []
        def check_document():
            result = dispatch_identity()
            if not called:
                called.append(True)
                change()
            return result
        with patch.object(self.w, "_dispatch_identity", check_document):
            info = self.denied(method or self.clear, code)
        self.assertFalse(info["dispatch_started"])
        self.assertEqual(called, [True])
        self.assertNotIn("external", str(info))
        self.assertNotIn(self.b.proof, str(info))

    def replace(self):
        self.b.values[0] = "external"

    def test_change_after_first_local_return(self):
        def change(_):
            if len(self.b.reads) == 1:
                self.replace()
        self.b.change = change
        self.denied(self.clear, "window_changed")
        self.assertEqual(self.b.values[0], "external")

    def test_document_check_changed_text(self):
        self.after_document(self.replace)
        self.assertEqual(self.b.values[0], "external")

    def test_equivalent_declarative_empty_value(self):
        self.after_document(self.replace, method=lambda: self.w.perform(
            fixture.FIELD, "set_value", expected="old-1", plain=True, value="",
            expect={"value":""}, mode="background"))

    def test_same_text_new_proof_cannot_be_rebound(self):
        self.after_document(lambda: setattr(self.b, "proof", "replacement"))
        self.assertEqual(self.b.values[0], "old-1")

    def test_lost_reader_cannot_fall_back(self):
        self.after_document(lambda: setattr(self.b, "local_fields", False), code="unavailable")

    def test_originally_whole_only_requires_fresh_value(self):
        self.b.local_fields = False
        self.after_document(self.replace)
        self.assertFalse(self.b.reads)

    def test_late_input_blocks_send(self):
        self.after_document(lambda: setattr(self.b, "tick", self.b.tick+1), code="input_conflict")
        self.assertTrue(self.t.paused)

    def test_late_save_blocks_send(self):
        self.after_document(lambda: self.t.counts.update(save_pending=1), code="permission")
        self.assertEqual(self.t.counts["save_pending"], 1)

    def test_revoked_during_final_sample(self):
        def change(_):
            if len(self.b.reads) == 2:
                self.t.write = False
        self.b.change = change
        self.denied(self.clear, "permission")

    def test_last_probe_shares_dispatch_deadline(self):
        def change(_):
            if len(self.b.reads) == 2:
                self.time.sleep(.080)
        self.b.change = change
        self.denied(lambda: self.clear(timeout_ms=200), "timeout")

    def test_two_preconditions_and_one_dispatch(self):
        self.assertEqual(self.clear()["delivery"], "confirmed")
        self.assertEqual([sent for sent, *_ in self.b.reads[:4]], [0,0,1,1])
        self.assertEqual(len(self.b.log), 1)
