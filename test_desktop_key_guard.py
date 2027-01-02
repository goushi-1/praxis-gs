"""Document and task state must still match after both keyboard ownership probes."""
import unittest

import test_desktop_navigation as keys


class FinalKeyGuard(unittest.TestCase):
    setUp = keys.ApplicationKeys.setUp
    tearDown = keys.ApplicationKeys.tearDown
    press = keys.ApplicationKeys.press

    def _during_probe(self, phase, *, function=False, change=None, expected="window_changed"):
        b = self.b
        identities, late, sent = [], [], []
        identity, windows, send = b.control_identity, b.windows, b.send

        def change_document():
            b.title = "different document"

        def control(*args):
            identities.append(b.title)
            result = identity(*args)
            if phase == "runtime" and len(identities) == 2:
                change_document()
            return result

        def focus(i):
            if phase == "focus" and i == 2:
                change_document()

        def read(app):
            rows = windows(app)
            if len(b.focus_samples) == 2 and not sent and not late:
                late.append(b.title)
                if change:
                    change()
            return rows

        def dispatch(*args):
            sent.append(b.title)
            return send(*args)

        b.control_identity, b.on_focus, b.windows, b.send = control, focus, read, dispatch

        def request():
            if function:
                return self.w.perform(keys.FIELD, "key", value="F3", mode="foreground",
                                      observe=keys.EDITOR, expect={"selected":True})
            return self.press()

        if expected is None:
            answer = request()
            self.assertEqual((answer["delivery"], sent), ("confirmed", ["bound"]))
            self.assertEqual(len(b.log), 1)
        else:
            with self.assertRaises(keys.d.TaskError) as stopped:
                request()
            self.assertEqual((sent, b.log, b.chords), ([], [], []))
            info = stopped.exception.info
            self.assertEqual((stopped.exception.code, info["delivery"]), (expected, "not_sent"))
            self.assertFalse(info["dispatch_started"] or info["receipt"]["dispatch_started"])
            self.assertNotIn("different document", str(info))
        self.assertEqual(len(identities), 2)
        self.assertEqual(late, [b.title])

    def test_page_after_runtime_title_change(self):
        self._during_probe("runtime")

    def test_page_after_focus_title_change(self):
        self._during_probe("focus")

    def test_function_after_runtime_title_change(self):
        self._during_probe("runtime", function=True)

    def test_function_after_focus_title_change(self):
        self._during_probe("focus", function=True)

    def test_save_started_during_final_title_read(self):
        self._during_probe("late", change=lambda: self.task.counts.update(save_pending=1),
                           expected="permission")
        self.assertEqual(self.task.counts["save_pending"], 1)

    def test_input_changed_during_final_title_read(self):
        self._during_probe("late", change=lambda: setattr(self.b, "tick", 1), expected="input_conflict")
        self.assertTrue(self.task.paused)

    def test_explicit_grant_removed_during_final_title_read(self):
        self._during_probe("late", change=self.task.grants.clear, expected="permission")

    def test_write_disabled_during_final_title_read(self):
        self._during_probe("late", change=lambda: setattr(self.task, "write", False), expected="permission")

    def test_unchanged_page_once(self):
        self._during_probe("stable", expected=None)

    def test_unchanged_function_once(self):
        self._during_probe("stable", function=True, expected=None)
