"""Simulated focus after the final bulk document check. Never inject a key."""
import unittest

import test_desktop_navigation as keys


class DispatchFocus(unittest.TestCase):
    setUp = keys.ApplicationKeys.setUp
    tearDown = keys.ApplicationKeys.tearDown
    press = keys.ApplicationKeys.press

    def exercise(self, change, function=False):
        b = self.b
        listing, keyboard = b.windows, b.keyboard_focus
        evidence = []

        def windows(app):
            rows = listing(app)
            if not b.log and len(b.focus_samples) >= 2:
                evidence.append("list")
                if change in ("other", "lost"):
                    b.handle = 72 if change == "other" else 0
            return rows

        def focus(scope):
            result = keyboard(scope)
            if evidence:
                evidence.append("focus")
                if change == "menu":
                    raise keys.d.TaskError("input_conflict", "menu", conflict_reason="keyboard_busy")
                if change == "document":
                    b.title = "changed"
                if change == "grant":
                    self.task.grants.clear()
            return result

        def title(hwnd):
            self.assertEqual(hwnd, 9)
            if not b.log:
                evidence.append("title")
                if change == "tick":
                    b.tick += 1
                if change == "pending":
                    self.task.counts["save_pending"] = 1
            return b.title

        b.windows, b.keyboard_focus, b.window_title = windows, focus, title

        def run():
            if function:
                return self.w.perform(keys.FIELD, "key", value="F3", mode="foreground",
                                      observe=keys.EDITOR, expect={"selected": True})
            return self.press()

        if change is None:
            self.assertEqual(run()["delivery"], "confirmed")
            self.assertEqual((len(b.log), len(b.chords)), (1, 1))
            self.assertEqual(evidence, ["list", "focus", "title"])
        else:
            with self.assertRaises(keys.d.TaskError) as failed:
                run()
            self.assertEqual((b.log, b.chords), ([], []))
            self.assertFalse(failed.exception.info["dispatch_started"])
            self.assertEqual(failed.exception.info["delivery"], "not_sent")
            self.assertEqual(evidence[:2], ["list", "focus"])
            if change in ("document", "pending", "tick"):
                self.assertEqual(evidence[-1], "title")
            if change == "tick":
                self.assertTrue(self.task.paused)

    def test_page_other_child(self):
        self.exercise("other")

    def test_key_other_child(self):
        self.exercise("other", True)

    def test_page_focus_missing(self):
        self.exercise("lost")

    def test_key_focus_missing(self):
        self.exercise("lost", True)

    def test_page_menu(self):
        self.exercise("menu")

    def test_key_menu(self):
        self.exercise("menu", True)

    def test_focus_query_switched_document(self):
        self.exercise("document")

    def test_focus_query_revoked_authority(self):
        self.exercise("grant")

    def test_handback_during_target_title(self):
        self.exercise("tick")

    def test_pending_during_target_title(self):
        self.exercise("pending")

    def test_page_stable(self):
        self.exercise(None)

    def test_key_stable(self):
        self.exercise(None, True)
