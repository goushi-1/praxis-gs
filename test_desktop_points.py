"""Physical pixel projection. Hit checks never inject input or grant write authority."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

import test_desktop_lifecycle as fixtures
from test_desktop_placement import Frames, _windows, d


with patch.object(sys, "path", [str(Path(d.__file__).parent), *sys.path]):
    import desktop_points as points


class Points(unittest.TestCase):
    def setUp(self):
        self.b = Frames()
        self.b.client_bounds = Mock(return_value=(-492, 51, 264, 91))
        self.b.point_hit = Mock(return_value=("inside_window", (421, (100,8))))
        self.task = self.enterContext(d.DesktopTask(backend=self.b))
        self.w, = _windows(self.task,"demo.exe")

    def tearDown(self):
        self.b.activate.assert_not_called()
        self.assertFalse(self.b.log)
        self.assertFalse(self.task.grants)

    def reject(self, code, *args, **kwargs):
        with self.assertRaises(d.TaskError) as err:
            self.w.point(*args, **kwargs)
        self.assertEqual((err.exception.code,err.exception.info["delivery"]), (code,"not_sent"))

    def test_three_coordinates_agree_on_negative_display(self):
        a = self.w.point(20, 4)
        self.assertEqual(a, self.w.point(-472,55,space="screen"))
        self.assertEqual(a, self.w.point(28,35,space="window"))
        self.assertEqual(a, dict(screen=(-472,55),window=(28,35),client=(20,4),display_id="left",
                                display_scale=1.25,hit="inside_window",delivery="not_sent"))

    def test_no_rescaling_physical_pixels(self):
        for scale in (1.0,1.25,1.5,2.0):
            self.b.monitors[0]["scale"] = scale
            self.assertEqual(self.w.point(10,7)["screen"], (-482,58))

    def test_last_owner_read_cannot_contradict_screen_position(self):
        read = self.b.window
        seen = []
        def sample(hwnd):
            owner, facts = read(hwnd)
            if self.b.point_hit.call_count == 2 and not seen:
                seen.append(hwnd)
                facts["frame_rect"] = (-490,20,280,130)
            return owner, facts
        with patch.object(self.b, "window", sample):
            self.reject("window_changed", 3, 7)
        self.assertEqual(seen, [self.w.hwnd])
        self.assertNotIn(self.w.scope[0], self.task._retired)
        self.assertEqual(self.w.point(3,7)["hit"], "inside_window")

    def test_nonclient(self):
        self.assertIsNone(self.w.point(0,0,space="window")["client"])

    def test_client_half_open(self):
        self.assertEqual(self.w.point(263,90)["client"], (263,90))
        for x,y in ((264,90),(263,91),(-1,0),(0,-1)):
            self.reject("policy_denied",x,y)

    def test_outside_window(self):
        self.reject("policy_denied",0,0,space="screen")
        self.reject("policy_denied",280,30,space="window")
        self.b.point_hit.assert_not_called()

    def test_display_gap(self):
        self.b.monitors[0]["bounds"][2] = 300
        self.reject("unavailable",0,0)

    def test_overlapping_displays(self):
        self.b.monitors[1]["bounds"] = self.b.monitors[0]["bounds"][:]
        self.reject("unavailable",0,0)

    def test_bad_input(self):
        for x in (False,None,1.0,"0",2**31):
            self.reject("not_sent",x,0)
        self.reject("not_sent",0,0,space="desktop")
        self.b.point_hit.assert_not_called()

    def test_unknown_and_obstructed_never_infer_hit(self):
        for state in ("dpi_unverified","obstructed","unavailable"):
            self.b.point_hit.return_value = (state,None)
            result = self.w.point(16,16)
            self.assertEqual(result["hit"],state)
            self.assertNotIn("hwnd", result)

    def test_distinct_sibling_with_identical_geometry(self):
        self.b.point_hit.side_effect = [("inside_window",(420,(100,8))),("inside_window",(421,(100,8)))]
        self.reject("window_changed",1,1)

    def test_changed_client_insets(self):
        self.b.client_bounds.side_effect = [(-492,51,264,91),(-492,51,263,91)]
        self.reject("window_changed",2,2)

    def test_second_hit_changes_scale_before_return(self):
        def hit(*args):
            if self.b.point_hit.call_count == 2:
                self.b.monitors[0]["scale"] = 1.5
            return "inside_window", (421,(100,8))
        self.b.point_hit.side_effect = hit
        self.reject("window_changed", 1, 1)
        self.assertEqual(self.b.point_hit.call_count, 2)

    def test_second_hit_opens_modal_before_return(self):
        def hit(*args):
            if self.b.point_hit.call_count == 2:
                self.b.states[9]["enabled"] = False
            return "inside_window", (421,(100,8))
        self.b.point_hit.side_effect = hit
        self.reject("unavailable", 1, 1)
        self.assertEqual(self.b.point_hit.call_count, 2)
        self.assertNotIn("w-9", self.task._retired)

    def test_changed_monitor(self):
        self.b.point_hit.side_effect = lambda *_: (self.b.monitors[1].update(scale=1.25) or ("obstructed",None))
        self.reject("window_changed",1,1)

    def test_title_switch(self):
        self.b.point_hit.side_effect = lambda *_: (self.b.names.update({9:"other"}) or ("obstructed",None))
        self.reject("window_changed",1,1)

    def test_ownership_changed_while_sampling(self):
        self.b.point_hit.side_effect = lambda *_: (self.b.hosts.update({9:(100,91)}) or ("unavailable",None))
        self.reject("window_changed",1,1)
        self.b.hosts[9] = (100,8)
        self.reject("window_changed",1,1)

    def test_input_change_pauses(self):
        self.b.point_hit.side_effect = lambda *_: (setattr(self.b,"tick",1) or ("obstructed",None))
        self.reject("input_conflict",2,2)
        self.assertTrue(self.task.paused)

    def test_foreground_change_pauses(self):
        self.b.point_hit.side_effect = lambda *_: (setattr(self.b,"active",9) or ("obstructed",None))
        self.reject("input_conflict",2,2)
        self.assertTrue(self.task.paused)

    def test_hit_is_not_authorization(self):
        self.assertEqual(self.w.point(1,2)["hit"], "inside_window")
        self.assertFalse(self.task.grants)
        # Even an explicit grant cannot turn the earlier window hit into a
        # current control hit. Exercise the public policy and actual guard.
        self.b.active = 9
        with d.DesktopTask(backend=self.b, write=True) as writer:
            current, = _windows(writer, "demo.exe")
            writer.allow_foreground(current, actions=["click"], authorized=True)
            self.assertEqual(current.point(1,2)["hit"], "inside_window")
            where = {"id":"field0"}
            cap = current.capability(where, "click", mode="foreground")
            self.assertEqual((cap["code"], cap["delivery"]), ("physical_hit_unverified","not_sent"))
            pre = Mock()
            with self.assertRaises(d.TaskError) as err:
                current.perform(where, "click", mode="foreground", before_send=pre, verify=lambda n: n["focused"])
            self.assertEqual(err.exception.info["evidence"], "physical_hit_unverified")
            self.assertEqual(err.exception.info["delivery"], "not_sent")
            pre.assert_not_called()

    def _frame_hit(self, owners):
        # WindowFromPhysicalPoint can return the bound frame itself. The
        # transient sample then belongs to a tracked HWND, not a random child.
        api = Mock(spec=points._Win32)
        api.owner_thread.side_effect = owners
        api.enabled = api.visible = lambda hwnd: True
        services = {"GetAncestor": lambda *args: 9, "WindowFromPhysicalPoint": lambda *args: 9}
        point = dict(screen=(-492,51), client=None, display_scale=1.25)
        with patch.object(points.C, "WinDLL", create=True), \
                patch.object(points, "_function", side_effect=lambda _, name, *args: services.get(name)), \
                patch.object(points.nc, "_dpi_queries", return_value=(None, lambda hwnd: 120, None)), \
                patch.object(points.nc, "_check_pixel_dpi"):
            return points._hit(api, self.w, point)

    def _changed_frame(self, *owners):
        original = self.w.inspect()
        with self.assertRaises(d.TaskError) as error:
            self._frame_hit(owners)
        self.assertEqual(error.exception.code, "window_changed")
        self.assertFalse(original._current())
        with self.assertRaises(d.TaskError) as retired:
            self.w.verify()
        self.assertEqual(retired.exception.code, "window_changed")

    def test_hit_on_bound_frame_records_first_pid_change(self):
        self._changed_frame((222,91))

    def test_hit_on_bound_frame_records_second_thread_change(self):
        self._changed_frame((100,8), (100,91))

    def test_verified_frame_hit_keeps_alias(self):
        self.assertEqual(self._frame_hit([(100,8), (100,8)]), ("inside_window", (9,(100,8))))
        self.w.verify()


@unittest.skipUnless(sys.platform=="win32" and os.getenv("GS_DESKTOP_LIVE_TEST")=="1",
                     "only explicitly compiled disposable test windows")
class LivePoint(unittest.TestCase):
    fixture = fixtures.LiveLifecycle.fixture

    def test_per_monitor_pair_has_one_actual_pixel_owner(self):
        with self.fixture("pair", write=False, per_monitor=True) as (task,exe,_,proc,_):
            windows = _windows(task, exe.name)
            self.assertEqual(len(windows), 2)
            self.assertTrue(all(w.scope[2] == proc.pid for w in windows))
            points = [w.point(15, 15) for w in windows]
            self.assertEqual(points[0]["screen"], points[1]["screen"])
            print("Per-monitor overlap", [p["hit"] for p in points])
            self.assertCountEqual([p["hit"] for p in points], ["inside_window", "obstructed"])
            for w, result in zip(windows, points):
                self.assertEqual(result["client"], (15, 15))
                for space in ("screen", "window"):
                    self.assertEqual(result, w.point(*result[space], space=space))
                self.assertEqual(result["delivery"], "not_sent")
            self.assertFalse(task.grants or task.write)

    def test_overlap_of_self_created_windows(self):
        with self.fixture("pair", write=False) as (task,exe,folder,proc,wait):
            windows = _windows(task,exe.name)
            self.assertEqual(len(windows),2)
            for w in windows:
                self.assertEqual(w.scope[2],proc.pid)
            a,b = [w.point(15,15) for w in windows]
            self.assertEqual(a["screen"], b["screen"])
            # The windows share an identical outer frame. At most one can own this pixel.
            self.assertIn("obstructed", (a["hit"], b["hit"]))
            for w, p in zip(windows, (a,b)):
                self.assertEqual(p,w.point(*p["screen"],space="screen"))
                self.assertEqual(p,w.point(*p["window"],space="window"))
                self.assertEqual(p["client"],(15,15))
            print("Point round-trip, overlapping windows", a["hit"], b["hit"])
