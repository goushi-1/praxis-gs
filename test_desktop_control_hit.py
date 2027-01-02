"""Physical checks must identify a control, not just a window with a matching box."""
import ctypes as C
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import Mock, patch

import test_desktop_lifecycle as fixtures
from test_desktop_placement import Frames, _windows, d

with patch.object(sys, "path", [str(Path(d.__file__).parent), *sys.path]):
    import desktop_hit as hit


class ControlHit(unittest.TestCase):
    def setUp(self):
        self.b = b = Frames()
        b.client_bounds = Mock(return_value=(-492,51,264,91))
        b.point_hit = Mock(return_value=("inside_window", (421,(100,8))))
        self.chain = ((42,), (43,), (45,))
        b.element_hit = Mock(return_value=(self.chain, self.chain[-1]))
        read = b.snapshot
        self.change = lambda snap, target: None

        def frame(*args):
            snap = read(*args)
            target = snap["tree"]["children"][0]["children"][1]
            target["bounds"] = dict(x=-480,y=55,width=80,height=22)
            target["value"] = "private marker"
            self.change(snap, target)
            return snap

        b.snapshot = frame
        self.task = self.enterContext(d.DesktopTask(backend=b))
        self.w, = _windows(self.task,"demo.exe")
        self.selector = {"id":"field0"}

    def tearDown(self):
        self.b.activate.assert_not_called()
        self.assertFalse(self.b.log or self.task.grants)

    def reject(self, code, **kwargs):
        with self.assertRaises(d.TaskError) as error:
            self.w.hit_test(self.selector, **kwargs)
        self.assertEqual((error.exception.code, error.exception.info["delivery"]), (code,"not_sent"))
        self.assertNotIn("private marker", str(error.exception.info))
        self.assertIsNone(self.w.latest)

    def _change_during_final_hit(self, change, code):
        def proof(*args):
            if self.b.element_hit.call_count == 2:
                change()
            return self.chain, self.chain[-1]
        self.b.element_hit.side_effect = proof
        self.reject(code)
        self.assertEqual(self.b.element_hit.call_count, 2)

    def test_hit_invalid_when_uia_request_alters_layout(self):
        self._change_during_final_hit(lambda: self.b.monitors[0].update(scale=1.5), "window_changed")

    def test_hit_invalid_when_modal_opens_while_reading_uia(self):
        self._change_during_final_hit(lambda: self.b.states[9].update(enabled=False), "unavailable")

    def test_hit_invalid_when_frame_moves_during_uia(self):
        self._change_during_final_hit(lambda: self.b.set_frame([-410,20,280,130]), "window_changed")

    def test_hit_invalid_when_overlay_obscures_control_during_uia(self):
        self._change_during_final_hit(lambda: setattr(self.b.point_hit, "return_value",
                                                      ("obstructed", None)), "window_changed")

    def test_last_hwnd_query_changes_scale(self):
        def query(*args):
            if self.b.point_hit.call_count == 3:
                self.b.monitors[0].update(scale=1.5)
            return ("inside_window", (421,(100,8)))
        self.b.point_hit.side_effect = query
        self.reject("window_changed")
        self.assertEqual(self.b.point_hit.call_count, 3)

    def test_position_contradiction_in_post_uia_identity(self):
        read = self.b.window
        seen = []
        def sample(hwnd):
            owner, facts = read(hwnd)
            if self.b.element_hit.call_count == 2 and not seen:
                seen.append(hwnd)
                facts["frame_rect"] = (-500,20,260,130)
            return owner, facts
        with patch.object(self.b, "window", sample):
            self.reject("window_changed")
        self.assertEqual(seen, [self.w.hwnd])
        self.assertNotIn(self.w.scope[0], self.task._retired)

    def test_center(self):
        result = self.w.hit_test(self.selector)
        self.assertEqual((result["hit"], result["screen"], result["samples"], result["delivery"]),
                         ("same_control", (-440,66), 2, "not_sent"))
        self.assertEqual(self.b.element_hit.call_count, 2)
        self.assertEqual(len(self.b.observations), 2)
        for text in ("private marker","field0","421","Name"):
            self.assertNotIn(text, str(result))

    def test_equivalent_spaces(self):
        first = self.w.hit_test(self.selector, point=(-480,55))
        self.assertEqual(first, self.w.hit_test(self.selector, point=(12,4), space="client"))
        self.assertEqual(first, self.w.hit_test(self.selector, point=(20,35), space="window"))

    def test_misses_control_within_right_window(self):
        self.reject("policy_denied", point=(-400,60))
        self.b.element_hit.assert_not_called()

    def test_occluded_no_element_query(self):
        self.b.point_hit.return_value = "obstructed", None
        self.reject("unavailable")
        self.b.element_hit.assert_not_called()

    def test_unverified_dpi(self):
        self.b.point_hit.return_value = "dpi_unverified", None
        self.reject("unavailable")
        self.b.element_hit.assert_not_called()

    def test_wrong_uia_element_in_correct_hwnd(self):
        self.b.element_hit.return_value = self.chain, (90,)
        self.reject("unavailable")

    def test_incomplete_identity(self):
        self.b.element_hit.return_value = (), ()
        self.reject("unavailable")

    def test_same_leaf_different_runtime_parent(self):
        other = ((42,), (81,), (45,))
        self.b.element_hit.side_effect = [(self.chain,(45,)), (other,(45,))]
        self.reject("window_changed")

    def test_control_changed_before_second_sample(self):
        self.b.element_hit.side_effect = [(self.chain,(45,)), (self.chain,(89,))]
        self.reject("unavailable")

    def test_incomplete_and_virtualized_views(self):
        for field, setting in (("visible_only",True), ("complete",False)):
            with self.subTest(field=field):
                self.change = lambda snap, target: snap.update({field:setting})
                self.reject("unavailable")
        self.b.element_hit.assert_not_called()

    def test_hidden_or_protected(self):
        for state in ("password","protected","hidden","disabled","offscreen"):
            with self.subTest(state=state):
                self.change = lambda snap, target: target.update(states=[state])
                self.reject("unavailable")
        self.b.element_hit.assert_not_called()

    def test_ambiguity_does_not_return_values(self):
        self.selector = {"name":"Name"}
        self.reject("ambiguous")
        self.b.element_hit.assert_not_called()

    def test_duplicate_key_even_when_filtered(self):
        self.change = lambda snap, target: snap["tree"]["children"][1]["children"][1].update(
            native_id=target["native_id"])
        self.selector["within"] = {"id":"g0"}
        self.reject("unavailable")
        self.b.element_hit.assert_not_called()

    def test_user_intervention(self):
        def change(*args):
            self.b.tick += 1
            return self.chain,(45,)
        self.b.element_hit.side_effect = change
        self.reject("input_conflict")
        self.assertTrue(self.task.paused)

    def test_shared_budget(self):
        now = [0.0]
        def advance(*args):
            now[0] += .011
            return self.chain,(45,)
        self.b.element_hit.side_effect = advance
        with patch("time.perf_counter",side_effect=lambda:now[0]):
            self.reject("timeout", timeout_ms=20)

    def test_bad_point_or_space(self):
        for values in ({"point":(True,1)}, {"space":"client"}, {"point":(3,4,5)}, {"space":"logical"}):
            with self.subTest(values=values), self.assertRaises(d.TaskError):
                self.w.hit_test(self.selector, **values)
        self.assertFalse(self.b.observations)

    def test_com_point_by_value_and_release_on_foreign_pid(self):
        com, ole = Mock(), Mock()
        def create(*args):
            C.cast(args[-1], C.POINTER(C.c_void_p))[0] = 101
            return 0
        com.CoInitializeEx.return_value = 0
        com.CoCreateInstance.side_effect = create

        def read(obj, slot, kind, args=()):
            if slot == 7:
                self.assertEqual((args[0].x,args[0].y), (-31,98))
                self.assertEqual(C.sizeof(args[0]), 8)
                return 102
            self.assertEqual(slot, 20)
            return 300
        with patch.object(C,"WinDLL",side_effect=[com,ole],create=True), \
                patch.object(hit,"_read",side_effect=read), patch.object(hit,"_release") as free, \
                patch.object(hit,"_runtime") as runtime, self.assertRaises(d.TaskError):
            hit._element_at(100, (-31,98), lambda: 100)
        self.assertEqual([free.call_args_list[0].args[0], free.call_args_list[1].args[0].value], [102,101])
        com.CoUninitialize.assert_called_once_with()
        runtime.assert_not_called()


@unittest.skipUnless(sys.platform=="win32" and os.getenv("GS_DESKTOP_LIVE_TEST")=="1",
                     "only the two disposable controls created by this test")
class LiveOverlap(unittest.TestCase):
    fixture = fixtures.LiveLifecycle.fixture

    def test_per_monitor_control_proof_has_one_positive_and_one_refusal(self):
        # The default-DPI fixture may have no safe positive hit at 125%.
        # Never let two refusals stand in for ElementFromPoint success.
        with self.fixture("pair", write=False, per_monitor=True, message_wait=True) as (task, exe, _, proc, _):
            windows = _windows(task, exe.name)
            self.assertEqual(len(windows), 2)
            self.assertTrue(all(w.scope[2] == proc.pid for w in windows))
            points = [w.point(15,15) for w in windows]
            self.assertEqual(points[0]["screen"], points[1]["screen"])
            self.assertCountEqual([p["hit"] for p in points], ["obstructed","inside_window"])
            where = {"id":"171", "role":"textfield"}
            for w, point in zip(windows, points):
                if point["hit"] == "obstructed":
                    with self.assertRaises(d.TaskError) as rejected:
                        w.hit_test(where, point=(15,15), space="client")
                    self.assertEqual(rejected.exception.info["delivery"], "not_sent")
                    continue
                result = w.hit_test(where, point=(15,15), space="client")
                self.assertEqual(result["screen"], point["screen"])
                self.assertEqual((result["hit"],result["samples"],result["delivery"]),
                                 ("same_control",2,"not_sent"))
                self.assertTrue({"name","value","ref_id","runtime_id"}.isdisjoint(result))
            self.assertFalse(task.grants or task.write)
            print("Per-monitor element proof", "same_control", "obstructed")

    def test_blocked_sibling_cannot_claim_the_same_pixel(self):
        with self.fixture("pair", write=False, message_wait=True) as (task, exe, _, proc, _):
            windows = _windows(task, exe.name)
            self.assertEqual(len(windows),2)
            for w in windows:
                self.assertEqual(w.scope[2],proc.pid)
            states = [w.point(15,15) for w in windows]
            self.assertEqual(states[0]["screen"], states[1]["screen"])
            self.assertIn("obstructed", [row["hit"] for row in states])
            for w, physical in zip(windows, states):
                where = {"id":"171","role":"textfield"}
                if physical["hit"] != "inside_window":
                    with self.assertRaises(d.TaskError) as error:
                        w.hit_test(where, point=(15,15), space="client")
                    self.assertEqual(error.exception.info["delivery"],"not_sent")
                else:
                    result = w.hit_test(where, point=(15,15), space="client")
                    self.assertEqual((result["hit"], result["samples"]), ("same_control",2))
            self.assertFalse(task.grants)
            print("Overlapping controls", [x["hit"] for x in states])

    def test_slow_original_loop_must_not_return_a_late_hit(self):
        # Keep the sleeping message pump as a separate negative control.
        # Hold one real read past the default deadline, regardless of timer
        # granularity. Do not change the returned data or the clock.
        with self.fixture("pair", write=False, per_monitor=True) as (task, exe, _, proc, _):
            windows = _windows(task, exe.name)
            self.assertEqual(len(windows), 2)
            target, = [w for w in windows if w.point(15,15)["hit"] == "inside_window"]
            self.assertEqual(target.scope[2], proc.pid)
            original = task.backend.snapshot
            finished = []

            def late(*args):
                result = original(*args)
                finished.append(True)
                time.sleep(max(0, started + 3.05 - time.perf_counter()))
                return result

            with patch.object(task.backend, "snapshot", side_effect=late) as reads:
                started = time.perf_counter()
                with self.assertRaises(d.TaskError) as error:
                    target.hit_test({"id":"171", "role":"textfield"}, point=(15,15), space="client")
            self.assertEqual(error.exception.code, "timeout")
            self.assertEqual(error.exception.info["delivery"], "not_sent")
            self.assertEqual(finished, [True])
            self.assertEqual(reads.call_count, 1)
            self.assertFalse(task.write or task.grants)
