"""The final local precondition cannot be followed by another window enumeration."""
import unittest

import test_desktop_clear as target


class ClearDispatch(unittest.TestCase):
    setUp = target.Clear.setUp
    tearDown = target.Clear.tearDown
    clear = target.Clear.clear
    denied = target.Clear.denied

    def exercise(self, change=None, declarative=False):
        b = self.b
        listing = b.windows
        seen = []

        def windows(app):
            rows = listing(app)
            if not b.log:
                n = len(b.reads)
                seen.append(("list", n))
                if n == 2 or change == "before" and n == 1:
                    b.values[0] = "changed externally"
            return rows

        def title(hwnd):
            self.assertEqual(hwnd, self.w.hwnd)
            seen.append(("direct", len(b.reads)))
            if change == "title":
                return "other document"
            if change == "missing":
                raise OSError("private provider error")
            if change == "time":
                self.time.sleep(.10)
            if change == "tick":
                b.tick += 1
            if change == "grant":
                self.t.write = False
            return b.title

        b.windows, b.window_title = windows, title

        def run():
            if declarative:
                return self.w.perform(target.FIELD, "set_value", plain=True, expected="old-1",
                                      mode="background", value="", expect={"value": ""})
            return self.clear(timeout_ms=200 if change == "time" else 3000)

        if change:
            info = self.denied(run)
            self.assertFalse(info["dispatch_started"])
            self.assertNotIn("private provider error", str(info))
            self.assertEqual(b.values[0], "changed externally" if change == "before" else "old-1")
            if change == "tick":
                self.assertTrue(self.t.paused)
        else:
            self.assertEqual(run()["delivery"], "confirmed")
            self.assertEqual((b.values[0], len(b.log)), ("", 1))
        self.assertIn(("list", 1), seen)
        self.assertNotIn(("list", 2), seen)
        self.assertIn(("direct", 2), seen)
        self.assertEqual(sum(not r[0] for r in b.reads), 2)

    def test_clear_last_read_is_local(self):
        self.exercise()

    def test_declarative_clear_last_read_is_local(self):
        self.exercise(declarative=True)

    def test_bulk_enumeration_changed_the_value(self):
        self.exercise("before")

    def test_replaced_document(self):
        self.exercise("title")

    def test_unavailable_direct_title(self):
        self.exercise("missing")

    def test_original_deadline(self):
        self.exercise("time")

    def test_takeover(self):
        self.exercise("tick")

    def test_revoked(self):
        self.exercise("grant")
