"""Physical pixel projection. Hit checks never inject input or grant write authority."""
import os
import sys
import unittest
from unittest.mock import Mock

import test_desktop_lifecycle as fixtures
from test_desktop_placement import Frames, _windows, d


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
        with self.assertRaises(d.TaskError) as err:
            d._require_hit("foreground","click")
        self.assertEqual(err.exception.info["evidence"], "physical_hit_unverified")


@unittest.skipUnless(sys.platform=="win32" and os.getenv("GS_DESKTOP_LIVE_TEST")=="1",
                     "only explicitly compiled disposable test windows")
class LivePoint(unittest.TestCase):
    fixture = fixtures.LiveLifecycle.fixture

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
