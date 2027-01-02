"""No pointer injection in tests. Only simulated cursors and self-owned process handles."""
import ctypes as C
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

import test_desktop_lifecycle as fixtures
from test_desktop_placement import Frames, _windows, d

with patch.object(sys, "path", [str(Path(d.__file__).parent), *sys.path]):
    import desktop_hover as hover


class Hover(unittest.TestCase):
    def setUp(self):
        self.b = b = Frames()
        b.active = 9
        b.client_bounds = Mock(return_value=(-492,51,264,91))
        b.point_hit = Mock(return_value=("inside_window", (421,(100,8))))
        self.proof = (((42,), (43,), (45,)), (45,))
        b.element_hit = Mock(return_value=self.proof)
        read = b.snapshot
        def shot(*args):
            snap = read(*args)
            target = snap["tree"]["children"][0]["children"][1]
            target["bounds"] = dict(x=-480,y=55,width=80,height=22)
            target["value"] = "not-for-logs"
            return snap
        b.snapshot = shot
        self.origin = (-461,64)
        self.expected = (-440,66)
        self.cursor = self.origin
        b.pointer_state = Mock(side_effect=lambda _: self.cursor)
        b.pointer_move = Mock(side_effect=self.move)
        self.task = self.enterContext(d.DesktopTask(backend=b, write=True))
        self.w, = _windows(self.task,"demo.exe")
        self.where = {"id":"field0"}
        self.addCleanup(b.activate.assert_not_called)

    def move(self, x, y):
        self.cursor = (x, y)

    def allow(self):
        self.task.allow_foreground(self.w, actions=["hover"], authorized=True)

    def execute(self, **options):
        return self.w.hover(self.where, mode="foreground", **options)

    def reject(self, code, sent=False, **options):
        with self.assertRaises(d.TaskError) as error:
            self.execute(**options)
        exc = error.exception
        self.assertEqual((exc.code,exc.info["delivery"]),(code,"unknown" if sent else "not_sent"))
        self.assertNotIn("not-for-logs", str(exc.info))
        self.assertEqual(self.b.pointer_move.call_count,int(sent))
        if sent:
            self.assertTrue(exc.info["dispatch_started"] and exc.info["recheck_before_retry"])
            self.task.resume(inspected=True)
            self.assertTrue(self.task.paused and self.task._unconfirmed_dispatch)
            with self.assertRaises(d.TaskError):
                self.execute()
            self.assertEqual(self.b.pointer_move.call_count,1)

    def test_read_only_does_not_prepare_input(self):
        self.task.write = False
        result = self.w.hover(self.where)
        self.assertEqual(result["hit"], "same_control")
        self.assertEqual(result["delivery"], "not_sent")
        self.assertFalse(result["dispatch_started"])
        self.b.pointer_state.assert_not_called()
        self.reject("permission")

    def test_grant_not_implied_by_hit_or_click(self):
        self.task.allow_foreground(self.w, actions=["click"], authorized=True)
        self.w.hit_test(self.where)
        self.reject("permission")

    def test_background_and_auto_do_not_move(self):
        self.allow()
        for mode in ("auto","background"):
            with self.assertRaises(d.TaskError) as err:
                self.w.hover(self.where, mode=mode)
            self.assertEqual(err.exception.code, "policy_denied")
        self.b.pointer_move.assert_not_called()

    def test_exact_foreground_and_positive_recheck(self):
        self.allow()
        result = self.execute()
        self.assertEqual((result["status"], result["delivery"], result["application_effect"]),
                         ("position_verified","acknowledged","unverified"))
        self.assertEqual(result["screen"], self.expected)
        self.assertGreaterEqual(self.b.element_hit.call_count,4)
        self.assertNotIn("not-for-logs", repr(result))
        self.b.pointer_move.assert_called_once_with(*self.expected)
        self.assertEqual(self.execute()["status"], "already")
        self.b.pointer_move.assert_called_once()
        self.assertFalse(self.task.paused or self.b.log)

    def test_explicit_window_point(self):
        self.allow()
        self.assertEqual(self.execute(point=(20,35),space="window")["screen"], (-480,55))
        self.b.pointer_move.assert_called_once_with(-480,55)

    def test_overlay_after_second_uia_read_blocks_movement(self):
        self.allow()
        def proof(*args):
            if self.b.element_hit.call_count == 2:
                self.b.point_hit.return_value = ("obstructed", None)
            return self.proof
        self.b.element_hit.side_effect = proof
        self.reject("window_changed")

    def test_late_display_change_before_hover(self):
        self.allow()
        def proof(*args):
            if self.b.element_hit.call_count == 2:
                self.b.monitors[0]["scale"] = 1.5
            return self.proof
        self.b.element_hit.side_effect = proof
        self.reject("window_changed")

    def test_target_disabled_in_final_pointer_query(self):
        self.allow()
        def cursor(*args):
            if self.b.pointer_state.call_count == 2:
                self.b.states[9]["enabled"] = False
            return self.cursor
        self.b.pointer_state.side_effect = cursor
        self.reject("unavailable")
        self.assertNotIn("w-9", self.task._retired)

    def test_overlay_during_cursor_query(self):
        self.allow()
        def cursor(*args):
            if self.b.pointer_state.call_count == 2:
                self.b.point_hit.return_value = ("obstructed", None)
            return self.cursor
        self.b.pointer_state.side_effect = cursor
        self.reject("window_changed")

    def test_late_overlay_during_readback_retains_pending(self):
        self.allow()
        def evidence(*args):
            if self.b.element_hit.call_count == 4:
                self.b.point_hit.return_value = ("obstructed", None)
            return self.proof
        self.b.element_hit.side_effect = evidence
        self.reject("window_changed", True)
        self.assertTrue(self.task._pointer_pending)

    def _late_guard_read(self, sent):
        self.allow()
        probe = self.b.window
        seen = []
        def sample(hwnd):
            owner, facts = probe(hwnd)
            if (not seen and self.b.point_hit.call_count >= (5 if sent else 3)
                    and bool(self.b.pointer_move.call_count) == sent):
                seen.append(hwnd)
                facts["frame_rect"] = (-490,20,280,130)
            return owner, facts
        with patch.object(self.b, "window", sample):
            self.reject("window_changed", sent)
        self.assertEqual(seen, [self.w.hwnd])
        self.assertNotIn(self.w.scope[0], self.task._retired)

    def test_late_owner_read_never_moves_pointer(self):
        self._late_guard_read(False)

    def test_late_owner_read_cannot_confirm_hover(self):
        self._late_guard_read(True)

    def test_drift_without_input_tick_during_final_projection(self):
        self.allow()
        observations = []
        def hit(*args):
            if self.b.pointer_state.call_count >= 2 and not self.b.pointer_move.called:
                observations.append(self.cursor)
                self.cursor = (-459, 63)
            return ("inside_window", (421, (100, 8)))
        self.b.point_hit.side_effect = hit
        self.reject("input_conflict")
        self.assertTrue(observations and self.task.paused)
        self.assertFalse(self.task._unconfirmed_dispatch)
        self.assertEqual(self.cursor, (-459, 63))

    def test_busy_at_end_of_preflight_keeps_authorization_separate(self):
        self.allow()
        def pointer(*args):
            if self.b.point_hit.call_count >= 3 and not self.b.pointer_move.called:
                raise d.TaskError("input_conflict", "pointer captured")
            return self.cursor
        self.b.pointer_state.side_effect = pointer
        self.reject("input_conflict")
        self.assertTrue(self.task.paused)

    def test_last_pointer_check_cannot_renew_budget(self):
        self.allow()
        now = [2.0]
        def pointer(*args):
            if self.b.point_hit.call_count >= 3 and not self.b.pointer_move.called:
                now[0] += 0.012
            return self.cursor
        self.b.pointer_state.side_effect = pointer
        # If the unsafe implementation sends first, still advance the mock
        # deadline. The delivery and zero-send assertions must then fail.
        def clock():
            return now[0] + (0.012 if self.b.pointer_move.called else 0)
        with patch.object(hover.time, "perf_counter", side_effect=clock):
            self.reject("timeout", timeout_ms=10)

    def _takeover_in_pointer_read(self, change):
        self.allow()
        noticed = []
        def read(*args):
            if self.b.point_hit.call_count >= 3 and not self.b.pointer_move.called:
                noticed.append(True)
                change()
            return self.cursor
        self.b.pointer_state.side_effect = read
        self.reject("input_conflict")
        self.assertTrue(noticed and self.task.paused)
        self.assertFalse(self.task._unconfirmed_dispatch)
        self.assertEqual(self.cursor, self.origin)

    def test_new_input_in_last_pointer_read(self):
        def interrupt():
            self.b.tick += 1
        self._takeover_in_pointer_read(interrupt)

    def test_new_foreground_in_last_pointer_read(self):
        def switch():
            self.b.active = 21
        self._takeover_in_pointer_read(switch)

    def test_user_intervened_before_dispatch(self):
        self.allow()
        self.b.pointer_state.side_effect = [self.origin, (-457,64)]
        self.reject("input_conflict")
        self.assertTrue(self.task.paused)

    def test_inactive_ancestor_never_leads_to_movement(self):
        self.allow()
        read = self.b.snapshot
        def disabled(*args):
            snap = read(*args)
            snap["tree"]["children"][0]["states"] = ["disabled"]
            return snap
        self.b.snapshot = disabled
        self.reject("unavailable")
        self.b.pointer_move.assert_not_called()

    def test_inactive_does_not_activate(self):
        self.allow()
        self.b.active = 50
        self.reject("input_conflict")

    def test_other_window_authorization(self):
        self.allow()
        self.task.grants = {("window", (("w-14", "demo.exe", 100, 200, 8), "fixture"), "hover")}
        self.reject("permission")

    def test_same_location_ancestor_replaced(self):
        self.allow()
        self.b.element_hit.side_effect = [self.proof, (((42,), (91,), (45,)), (45,))]
        self.reject("window_changed")

    def test_missed_element(self):
        self.allow()
        self.b.element_hit.return_value = (self.proof[0], (82,))
        self.reject("unavailable")

    def test_no_physical_hit(self):
        self.allow()
        self.b.point_hit.return_value = ("obstructed", None)
        self.reject("unavailable")

    def test_revoked_grant_at_final_sample(self):
        self.allow()
        def verify(*args):
            if self.b.element_hit.call_count==2:
                self.task.grants.clear()
            return self.proof
        self.b.element_hit.side_effect = verify
        self.reject("permission")

    def test_late_pending_save(self):
        self.allow()
        def busy(*args):
            self.task.counts["save_pending"] = 1
            return self.proof
        self.b.element_hit.side_effect = busy
        self.reject("permission")

    def test_button_held_in_preflight(self):
        self.allow()
        self.b.pointer_state.side_effect = d.TaskError("input_conflict","mouse busy")
        self.reject("input_conflict")
        self.assertTrue(self.task.paused)

    def test_lost_return_is_not_replayed(self):
        self.allow()
        self.b.pointer_move.side_effect = TimeoutError()
        self.reject("timeout", True)

    def test_input_change_never_exempted(self):
        self.allow()
        def change(*args):
            self.move(*args)
            self.b.tick += 1
        self.b.pointer_move.side_effect = change
        self.reject("input_conflict", True)

    def test_verify_does_not_renew_timeout(self):
        self.allow()
        self.reject("timeout", True, timeout_ms=100)

    def test_position_rollback(self):
        self.allow()
        seen = []
        def after_move(*args):
            if not self.b.pointer_move.called:
                return self.origin
            value = self.expected if len(seen) < 2 else self.origin
            seen.append(value)
            return value
        self.b.pointer_state.side_effect = after_move
        self.reject("verification_failed", True)
        self.assertEqual(seen, [self.expected, self.expected, self.origin])

    def test_unverified_target_after_move(self):
        self.allow()
        self.b.element_hit.side_effect = [self.proof, self.proof, (self.proof[0], (0,))]
        self.reject("unavailable", True)

    def test_no_input_above_caller_integrity(self):
        source = Mock(spec=hover._Win32)
        source._session = Mock(return_value=2)
        with patch.object(hover, "_integrity", side_effect=[0x2000,0x3000]), \
                patch.object(C,"WinDLL",side_effect=AssertionError,create=True), \
                self.assertRaises(d.TaskError) as error:
            hover._prepare(source,self.w)
        self.assertEqual(error.exception.code, "permission")


@unittest.skipUnless(sys.platform=="win32" and os.getenv("GS_DESKTOP_LIVE_TEST")=="1",
                     "read integrity level of self and own disposable window only")
class LiveIntegrity(unittest.TestCase):
    fixture = fixtures.LiveLifecycle.fixture

    def test_process_integrity_on_own_window_without_movement(self):
        with self.fixture("pair", write=False) as (task, exe, _, proc, _):
            pair = _windows(task, exe.name)
            self.assertEqual(len(pair),2)
            source = hover._provider(task)
            self.assertEqual(hover._integrity(source,os.getpid()),hover._integrity(source,proc.pid))
            with patch.object(hover, "_prepare", side_effect=AssertionError):
                for w in pair:
                    with self.assertRaises(d.TaskError) as err:
                        w.hover({"id":"171"}, mode="foreground")
                    self.assertEqual(err.exception.code, "permission")
