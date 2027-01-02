"""Synthetic pointer state only. Validate the exit of the guarded movement."""
import threading
import unittest

import test_desktop_hover as target


class PointerExit(unittest.TestCase):
    def exercise(self, change, move=False):
        if move:
            import test_desktop_mouse_move
            fixture = test_desktop_mouse_move.MouseMove()
        else:
            fixture = target.Hover()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.allow()
        b, task = fixture.b, fixture.task
        original, cursor = b.window, b.pointer_state.side_effect
        workers = set()
        before = set(threading.enumerate())
        order = []

        def window(hwnd):
            row = original(hwnd)
            workers.update(set(threading.enumerate()) - before)
            if b.pointer_move.called and workers and not any(t.is_alive() for t in workers) and not order:
                order.append("window")
                if change == "drift":
                    setattr(fixture, "pos" if move else "cursor", (-451, 60))
            return row

        def pointer(scope):
            if order:
                order.append("cursor")
                if change == "busy":
                    raise target.d.TaskError("input_conflict", "busy", conflict_reason="pointer_busy")
                if change == "tick":
                    b.tick += 1
                if change == "front":
                    b.active = 44
                if change == "grant":
                    task.grants.clear()
                if change == "missing":
                    raise OSError("no cursor")
            return cursor(scope)

        b.window, b.pointer_state.side_effect = window, pointer
        if change:
            with self.assertRaises(target.d.TaskError) as failure:
                fixture.execute()
            info = failure.exception.info
            self.assertEqual(info["delivery"], "unknown")
            self.assertTrue(info["dispatch_started"] and info["recheck_before_retry"])
            self.assertTrue(task.paused and task._pointer_pending and task._unconfirmed_dispatch)
            if change in ("tick", "busy", "front"):
                self.assertEqual(failure.exception.code, "input_conflict")
            b.active = 9
            task.resume(inspected=True)
            self.assertTrue(task.paused)
            with self.assertRaises(target.d.TaskError):
                fixture.execute()
        else:
            reply = fixture.execute()
            self.assertEqual((reply["status"], reply["delivery"]), ("position_verified", "acknowledged"))
            self.assertFalse(task.paused or task._pointer_pending)
        self.assertEqual(order, ["window", "cursor"])
        self.assertEqual(b.pointer_move.call_count, 1)
        self.assertFalse(b.log)

    def test_cursor_drift(self):
        self.exercise("drift")

    def test_menu_or_capture(self):
        self.exercise("busy")

    def test_lost_pointer(self):
        self.exercise("missing")

    def test_tick_in_exit_probe(self):
        self.exercise("tick")

    def test_foreground_in_exit_probe(self):
        self.exercise("front")

    def test_grant_in_exit_probe(self):
        self.exercise("grant")

    def test_stable_hover(self):
        self.exercise(None)
