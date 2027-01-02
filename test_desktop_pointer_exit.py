"""The owner thread's final window verification can outlive its input monitor."""
import threading
import unittest

import test_desktop_hover as target


def _after_monitor(case, fixture, change):
    case.addCleanup(fixture.doCleanups)
    fixture.setUp()
    fixture.allow()
    b, task = fixture.b, fixture.task
    workers = []
    before = set(threading.enumerate())
    tail = []
    original = b.window

    def window(hwnd):
        facts = original(hwnd)
        if not workers and b.pointer_move.called:
            workers.extend(set(threading.enumerate()) - before)
        if workers and not tail and all(not thread.is_alive() for thread in workers):
            tail.append(hwnd)
            if change in ("input", "both"):
                b.tick += 1
            if change in ("foreground", "both"):
                b.active = 99
        return facts

    b.window = window
    if change:
        with case.assertRaises(target.d.TaskError) as failure:
            fixture.execute()
        info = failure.exception.info
        case.assertEqual((failure.exception.code, info["delivery"]), ("input_conflict", "unknown"))
        case.assertTrue(info["dispatch_started"] and info["recheck_before_retry"])
        case.assertTrue(task.paused and task._pointer_pending and task._unconfirmed_dispatch)
        case.assertEqual(task.counts["focus_changes"], int(change in ("foreground", "both")))
        b.active = 9
        task.resume(inspected=True)
        case.assertTrue(task.paused)
        with case.assertRaises(target.d.TaskError):
            fixture.execute()
    else:
        result = fixture.execute()
        case.assertEqual((result["status"], result["delivery"]), ("position_verified", "acknowledged"))
        case.assertFalse(task.paused or task._unconfirmed_dispatch)
    case.assertEqual(tail, [9])
    case.assertEqual(b.pointer_move.call_count, 1)
    case.assertFalse(b.log)


class HoverExit(unittest.TestCase):
    def test_final_input(self):
        _after_monitor(self, target.Hover(), "input")

    def test_final_foreground(self):
        _after_monitor(self, target.Hover(), "foreground")

    def test_both_changed(self):
        _after_monitor(self, target.Hover(), "both")

    def test_stable(self):
        _after_monitor(self, target.Hover(), None)
