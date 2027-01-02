"""Simulated pointers only. Windows geometry and hover have separate live fixtures."""
import os
import sys
import unittest
from unittest.mock import Mock, patch

import test_desktop_lifecycle as fixtures
from test_desktop_placement import Frames, _windows, d
from test_desktop_hover import hover


class MouseMove(unittest.TestCase):
    def setUp(self):
        self.b = b = Frames()
        b.active = 9
        b.client_bounds = Mock(return_value=(-492, 51, 264, 91))
        b.point_hit = Mock(return_value=("inside_window", (421, (100, 8))))
        b.pixel_target = Mock(return_value=(42, 55))
        self.start = self.pos = (-461, 64)
        self.goal = (-440, 66)
        b.pointer_state = Mock(side_effect=lambda _: self.pos)
        b.pointer_move = Mock(side_effect=self.move)
        self.task = self.enterContext(d.DesktopTask(backend=b, write=True))
        self.w, = _windows(self.task, "demo.exe")
        self.addCleanup(b.activate.assert_not_called)

    def move(self, x, y):
        self.pos = (x, y)

    def allow(self, action="mouse_move"):
        self.task.allow_foreground(self.w, actions=[action], authorized=True)

    def execute(self, point=(52, 15), **kwargs):
        return self.w.mouse_move(*point, mode="foreground", **kwargs)

    def blocked(self, code, *, sent=False, **kwargs):
        with self.assertRaises(d.TaskError) as err:
            self.execute(**kwargs)
        self.assertEqual(err.exception.code, code)
        self.assertEqual(err.exception.info["delivery"], "unknown" if sent else "not_sent")
        self.assertEqual(self.b.pointer_move.call_count, int(sent))
        self.assertFalse(self.b.log)
        if sent:
            self.assertTrue(err.exception.info["recheck_before_retry"])
            self.task.resume(inspected=True)
            self.assertTrue(self.task.paused and self.task._unconfirmed_dispatch)
            with self.assertRaises(d.TaskError):
                self.execute()
            self.b.pointer_move.assert_called_once()

    def test_default_just_translates(self):
        result = self.w.mouse_move(60, 46, space="window")
        self.assertEqual((result["screen"], result["status"]), (self.goal, "observed"))
        self.assertFalse(result["dispatch_started"])
        self.assertEqual(result["delivery"], "not_sent")
        self.b.pointer_state.assert_not_called()
        self.b.pointer_move.assert_not_called()
        self.b.pixel_target.assert_not_called()

    def test_hover_and_click_do_not_grant_motion(self):
        self.allow("hover")
        self.allow("click")
        self.blocked("permission")

    def test_motion_grant_does_not_authorize_hover(self):
        self.allow()
        with self.assertRaises(d.TaskError) as err:
            self.w.hover({"id":"field0"}, mode="foreground")
        self.assertEqual(err.exception.code, "permission")
        self.b.pointer_move.assert_not_called()

    def test_reject_background_and_auto(self):
        self.allow()
        for mode in ("auto", "background"):
            with self.assertRaises(d.TaskError) as err:
                self.w.mouse_move(52, 15, mode=mode)
            self.assertEqual(err.exception.code, "policy_denied")
        self.b.pointer_move.assert_not_called()

    def test_coordinates_all_reach_one_pixel_without_replay(self):
        self.allow()
        result = self.execute()
        self.assertEqual((result["screen"], result["status"]), (self.goal, "position_verified"))
        self.assertEqual(result["application_effect"], "unverified")
        self.assertGreaterEqual(self.b.pixel_target.call_count, 4)
        for point, space in ((self.goal,"screen"), ((60,46),"window")):
            same = self.execute(point, space=space)
            self.assertEqual((same["status"], same["delivery"]), ("already", "not_sent"))
        self.b.pointer_move.assert_called_once_with(*self.goal)
        self.assertFalse(self.b.log or self.task.paused)

    def test_boolean_or_huge_coordinates_rejected(self):
        self.allow()
        for x in (True, 3.25, "42", 2**31, -(2**31)-1):
            with self.assertRaises(d.TaskError):
                self.execute((x, 15))
        self.b.pointer_move.assert_not_called()

    def test_reject_nonclient_pixel(self):
        self.allow()
        self.blocked("policy_denied", point=(1,1), space="window")

    def test_no_identity_no_motion(self):
        self.allow()
        self.b.pixel_target.return_value = ()
        self.blocked("unavailable")

    def test_unavailable_hit_rejected_before_reading_uia(self):
        self.allow()
        self.b.point_hit.return_value = ("obstructed", None)
        self.blocked("unavailable")
        self.b.pixel_target.assert_not_called()

    def test_control_changed_within_the_same_child(self):
        self.allow()
        self.b.pixel_target.side_effect = [(42,55), (42,56)]
        self.blocked("window_changed")

    def test_new_child_in_last_cursor_check(self):
        self.allow()
        def read(_):
            if self.b.pointer_state.call_count == 2:
                self.b.point_hit.return_value = ("inside_window", (422, (100, 8)))
            return self.pos
        self.b.pointer_state.side_effect = read
        self.blocked("window_changed")

    def test_uia_id_changes_in_final_cursor_check(self):
        self.allow()
        def read(_):
            if self.b.pointer_state.call_count == 2:
                self.b.pixel_target.return_value = (55, 70)
            return self.pos
        self.b.pointer_state.side_effect = read
        self.blocked("window_changed")

    def test_pointer_drift_during_uia_without_input_tick(self):
        self.allow()
        def probe(*args):
            if self.b.pixel_target.call_count == 3:
                self.pos = (-473, 64)
            return (42,55)
        self.b.pixel_target.side_effect = probe
        self.blocked("input_conflict")
        self.assertTrue(self.task.paused)

    def test_revoked_mid_probe(self):
        self.allow()
        def probe(*args):
            self.task.grants.clear()
            return (42,55)
        self.b.pixel_target.side_effect = probe
        self.blocked("permission")

    def test_takes_over_before_dispatch(self):
        self.allow()
        self.b.pointer_state.side_effect = [self.start, (-460,64)]
        self.blocked("input_conflict")
        self.assertTrue(self.task.paused)

    def test_no_automatic_activation(self):
        self.allow()
        self.b.active = 21
        self.blocked("input_conflict")

    def test_input_after_dispatch_remains_unknown(self):
        self.allow()
        def switch(x,y):
            self.move(x,y)
            self.b.tick += 1
        self.b.pointer_move.side_effect = switch
        self.blocked("input_conflict", sent=True)

    def test_target_replaced_after_movement(self):
        self.allow()
        def switch(x,y):
            self.move(x,y)
            self.b.pixel_target.return_value = (42,56)
        self.b.pointer_move.side_effect = switch
        self.blocked("window_changed", sent=True)

    def test_deadline_consumed_by_last_probe(self):
        self.allow()
        clock = [0.0]
        def probe(*args):
            if self.b.pixel_target.call_count >= 3:
                clock[0] += 0.012
            return (42,55)
        self.b.pixel_target.side_effect = probe
        with patch.object(hover.time, "perf_counter", side_effect=lambda: clock[0]):
            self.blocked("timeout", timeout_ms=10)


@unittest.skipUnless(sys.platform == "win32" and os.getenv("GS_DESKTOP_LIVE_TEST") == "1",
                     "only disposable per-monitor windows, with movement forbidden")
class LiveMovementRead(unittest.TestCase):
    fixture = fixtures.LiveLifecycle.fixture

    def test_read_only_physical_hit_cannot_move_cursor(self):
        with self.fixture("pair", write=False, per_monitor=True) as (task,exe,_,proc,_):
            pair = _windows(task,exe.name)
            self.assertEqual(len(pair), 2)
            self.assertTrue(all(w.scope[2] == proc.pid for w in pair))
            with patch.object(hover, "_prepare", side_effect=AssertionError), \
                    patch.object(hover, "_cursor", side_effect=AssertionError):
                results = [w.mouse_move(15,15) for w in pair]
                self.assertCountEqual([p["hit"] for p in results], ["inside_window","obstructed"])
                for w, point in zip(pair, results):
                    self.assertEqual(point["delivery"], "not_sent")
                    self.assertFalse(point["dispatch_started"])
                    with self.assertRaises(d.TaskError) as err:
                        w.mouse_move(15,15, mode="foreground")
                    self.assertEqual(err.exception.code, "permission")
                    self.assertEqual(err.exception.info["delivery"], "not_sent")
                self.assertFalse(task.grants or task.write)
