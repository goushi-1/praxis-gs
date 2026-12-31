"""2A. No physical input. The optional pair uses real native reads and event logs."""
import os
import sys
import unittest
from unittest.mock import Mock, patch

from test_desktop_task import Fake, d

Q = {"id":"field0"}


class Backend(Fake):
    def __init__(self):
        super().__init__()
        self.requests = 0
        self.clock = 0
        self.delay = 0
        self.report = True
        self.title = "fixture"

    def windows(self, app):
        return [dict(app=app, window_id="w-9", pid=100, title=self.title)]

    def snapshot(self, *args):
        data = super().snapshot(*args)
        data["window"]["title"] = self.title
        return data

    def activate(self, hwnd):
        self.requests += 1
        if self.delay == 0:
            self.active = hwnd
        return self.report

    def sleep(self, seconds):
        self.clock += seconds
        if self.clock >= self.delay:
            self.active = 9


class Activation(unittest.TestCase):
    def setUp(self):
        self.b = b = Backend()
        self.t = self.enterContext(d.DesktopTask(write=True, backend=b))
        self.w = self.t.window("w-9","demo.exe",100,title=b.title)
        self.t.allow_foreground(self.w, actions=["activate","key","focus"], authorized=True)
        self.enterContext(patch.object(d.time, "monotonic", lambda: b.clock))
        self.enterContext(patch.object(d.time, "sleep", b.sleep))

    def error(self, fn, *a, **kw):
        with self.assertRaises(d.TaskError) as cm:
            fn(*a, **kw)
        return cm.exception.info

    def test_delayed_once(self):
        self.b.delay = .016
        v = self.w.activate()
        self.assertEqual(v.activation["status"], "delayed")
        self.assertTrue(v.activation["reported"])
        self.assertTrue(v._current())
        self.assertEqual(self.b.requests, 1)
        self.assertFalse(self.t.paused or self.b.log)

    def test_already_front_then_no_request(self):
        self.b.active = 9
        v = self.w.activate()
        self.assertEqual(v.activation["status"], "already_foreground")
        self.assertFalse(v.activation["requested"])
        self.assertEqual(self.b.requests, 0)

    def test_immediate_does_not_reactivate(self):
        v = self.w.activate()
        self.assertEqual((v.activation["status"],v.activation["delivery"]), ("confirmed","confirmed"))
        self.w.activate()
        self.assertEqual(self.b.requests,1)

    def test_timeout_stops_other_writers(self):
        self.b.delay = 5
        err = self.error(self.w.activate,timeout_ms=25)
        self.assertEqual((err["code"],err["delivery"]), ("timeout","unknown"))
        self.assertEqual(err["activation"]["status"], "unconfirmed")
        self.assertTrue(err["recheck_before_retry"] and self.t.paused)
        self.assertLessEqual(self.b.clock,.025001)
        other=self.t.window("w-10","demo.exe",100)
        self.assertEqual(other.capability(Q,"click")["status"],"unknown")
        self.error(other.replace_text,Q,"old-1","new",mode="background")
        self.error(self.w.activate)
        self.assertEqual((self.b.requests,self.b.log),(1,[]))

    def test_negative_return_with_later_target_is_not_a_grant(self):
        self.b.delay = .01
        self.b.report = False
        err = self.error(self.w.activate,timeout_ms=50)
        self.assertTrue(err["activation"]["observed"])
        self.assertFalse(err["activation"]["reported"])
        self.assertEqual(err["delivery"], "unknown")
        self.assertTrue(self.t.paused)
        self.assertEqual(self.b.requests,1)

    def test_denied_by_system(self):
        self.b.delay = 5
        self.b.report = False
        err = self.error(self.w.activate,timeout_ms=20)
        self.assertEqual(err["activation"]["status"],"rejected")
        self.assertEqual(self.b.requests,1)
        self.assertTrue(self.t.paused)

    def test_no_authorization(self):
        self.t.grants.clear()
        self.assertEqual(self.error(self.w.activate)["code"],"permission")
        self.assertEqual(self.b.requests,0)

    def test_late_success_cannot_cross_deadline(self):
        self.b.delay = .012
        err = self.error(self.w.activate,timeout_ms=12)
        self.assertEqual(err["code"],"timeout")
        self.assertTrue(self.t.paused)

    def test_callback_exception_after_call(self):
        def fail(hwnd):
            self.b.requests += 1
            raise OSError("backend")
        self.b.activate=fail
        err=self.error(self.w.activate)
        self.assertEqual(err["delivery"],"unknown")
        self.assertTrue(err["activation"]["requested"] and self.t.paused)

    def test_switch_before_request(self):
        original = self.b.snapshot
        def observe(*args):
            self.b.active=99
            return original(*args)
        self.b.snapshot=observe
        err=self.error(self.w.activate)
        self.assertEqual((err["delivery"],self.b.requests),("not_sent",0))
        self.assertTrue(self.t.paused)

    def test_handoff_during_pending_request(self):
        self.b.delay=5
        with patch.object(d.time,"sleep",side_effect=lambda s:setattr(self.b,"active",99)):
            err=self.error(self.w.activate)
        self.assertEqual((err["conflict_reason"],err["delivery"]),("foreground_changed","unknown"))
        self.assertTrue(self.t.paused)
        self.assertEqual(self.b.requests,1)

    def test_title_changes_during_poll(self):
        self.b.delay=5
        with patch.object(d.time,"sleep",side_effect=lambda s:setattr(self.b,"title","other")):
            err=self.error(self.w.activate)
        self.assertEqual((err["code"],err["delivery"]),("window_changed","unknown"))
        self.assertTrue(self.t.paused)

    def test_final_read_is_guarded(self):
        original=self.b.snapshot
        def observe(*args):
            if self.b.requests:
                self.b.tick+=1
            return original(*args)
        self.b.snapshot=observe
        err=self.error(self.w.activate)
        self.assertEqual((err["conflict_reason"],err["delivery"]),("input_changed","unknown"))
        self.assertFalse(self.t._observations)
        self.assertTrue(self.t.paused)

    def test_input_during_dispatch(self):
        self.b.active=9
        self.b.fault="input"
        err=self.error(self.w.perform,Q,"focus",mode="foreground")
        self.assertEqual((err["delivery"],err["conflict_reason"],err["stage"]),
                         ("acknowledged","input_changed","dispatch"))
        self.assertEqual(len(self.b.log),1)
        self.assertTrue(self.t.paused)

    def test_input_during_callback(self):
        self.b.active=9
        err=self.error(self.w.perform,Q,"key",mode="foreground",value="f2",verify=lambda n: n["focused"],
                       before_send=lambda:setattr(self.b,"tick",5))
        self.assertEqual((err["delivery"],err["conflict_reason"],err["stage"]),
                         ("not_sent","input_changed","before_send"))
        self.assertEqual(self.b.log,[])

    def test_thread_change(self):
        self.b.target_thread=lambda h:88
        err=self.error(self.w.replace_text,Q,"old-1","new",mode="background")
        self.assertEqual(err["conflict_reason"],"target_thread_changed")
        self.assertFalse(self.b.log)

    def test_monitor_failure(self):
        self.b.active=9
        self.b.input_tick=Mock(side_effect=OSError("read failed"))
        err=self.error(self.w.perform,Q,"focus",mode="foreground")
        self.assertEqual(err["conflict_reason"],"monitor_failed")
        self.assertTrue(self.t.paused)
        self.assertFalse(self.b.log)

    def test_foreground_pointer_routes_never_assume_a_hit(self):
        self.b.active=9
        for verb in ("click","double_click","right_click","scroll"):
            with self.subTest(verb=verb):
                opts=dict(mode="foreground",value=["down",1] if verb=="scroll" else None)
                self.t.allow_foreground(self.w,actions=[verb],authorized=True)
                cap=self.w.capability(Q,verb,**opts)
                self.assertEqual(cap["code"],"physical_hit_unverified")
                pre=Mock()
                err=self.error(self.w.perform,Q,verb,before_send=pre,verify=lambda n: n["focused"],**opts)
                self.assertEqual(err["evidence"],cap["code"])
                self.assertEqual(err["delivery"],"not_sent")
                pre.assert_not_called()
        self.assertEqual(self.b.log,[])
        self.assertFalse(self.t.paused)

    def test_native_series_preserves_conflict_reason(self):
        import tempfile
        from pathlib import Path
        from test_desktop_series import Panels, series
        backend = Panels()
        backend.fault = "changed"
        with tempfile.TemporaryDirectory() as folder, d.DesktopTask(write=True,backend=backend) as task:
            win=task.window("w-9","demo.exe",100)
            rows=[({"id":"field0","name":"Name"},"old-1","new-1")]
            err=self.error(series.native_renames,win,rows,Path(folder)/"journal",apply=True)
            self.assertEqual((err["stage"],err["conflict_reason"]),("native_batch","foreground_changed"))
            self.assertEqual((backend.sent,err["delivery"]),([0],"unknown"))
            self.assertTrue(task.paused)

    def test_interference_while_writer_busy(self):
        with d._exclusive():
            err=self.error(self.w.activate)
        self.assertEqual(err["conflict_reason"],"writer_busy")
        self.assertTrue(self.t.paused)
        self.assertFalse(self.b.requests)

    def test_lost_focus_during_final_snapshot(self):
        original=self.b.snapshot
        def observe(*args):
            if self.b.requests:
                self.b.active=88
            return original(*args)
        self.b.snapshot=observe
        err=self.error(self.w.activate)
        self.assertEqual((err["code"],err["delivery"]),("input_conflict","unknown"))
        self.assertEqual(err["stage"],"activation_verify")
        self.assertEqual(self.b.requests,1)

    def test_foreground_monitor_input_change_in_wait(self):
        self.b.delay=9
        with patch.object(d.time,"sleep",side_effect=lambda _:setattr(self.b,"tick",20)):
            err=self.error(self.w.activate)
        self.assertEqual((err["stage"],err["conflict_reason"]),("activation_wait","input_changed"))
        self.assertTrue(self.t.paused)

    def test_background_still_does_not_activate(self):
        self.w.replace_text(Q,"old-1","new",mode="background")
        self.assertEqual((len(self.b.log),self.b.requests,self.b.active),(1,0,44))


@unittest.skipUnless(sys.platform=="win32" and os.getenv("GS_DESKTOP_LIVE_TEST")=="1", "opt-in pair")
class NativePair(unittest.TestCase):
    def test_two_windows_no_physical_dispatch(self):
        from test_desktop_readonly_review import ExactTitleWindows, BUTTON
        with ExactTitleWindows.pair(self) as (task,root,_,_,pair,a,b,_,finish):
            w=task.attach_exact(pair[a])
            other=task.attach_exact(pair[b])
            self.assertTrue(other.inspect().one(BUTTON))
            task.allow_foreground(w,actions=["click"],authorized=True)
            with patch.object(task.backend,"front",return_value=w.hwnd), \
                    patch.object(task.backend,"send",side_effect=AssertionError) as send, \
                    patch.object(task.backend,"activate",side_effect=AssertionError):
                with self.assertRaises(d.TaskError) as cm:
                    w.perform(BUTTON,"click",mode="foreground",verify=lambda n:n["selected"])
                self.assertEqual(cm.exception.info["evidence"],"physical_hit_unverified")
                send.assert_not_called()
            finish()
            self.assertFalse(list(root.glob("*.events")))
