"""Positive evidence from a Win32 query must survive a later failed field."""
import ctypes as C
import os
import sys
import unittest
from unittest.mock import Mock, patch

import test_desktop_inventory as fixtures
from test_desktop_inventory import Catalog, d, inv


class PartialIdentity(unittest.TestCase):
    def setUp(self):
        if not hasattr(C, "get_last_error"):
            # Emulate the last-error slot only for portable, offline test collection.
            slot = [0]
            for key, item in (("get_last_error", lambda:slot[0]),
                              ("set_last_error", lambda n:slot.__setitem__(0,n)),
                              ("WINFUNCTYPE", C.CFUNCTYPE),
                              ("WinError", lambda n:PermissionError() if n==5 else OSError())):
                self.enterContext(patch.object(C,key,item,create=True))
        self.addCleanup(C.set_last_error, C.get_last_error())
        self.b = Catalog()
        self.t = self.enterContext(d.DesktopTask(write=True, backend=self.b))
        self.record = self.t.inventory("demo.exe")["windows"][0]["exact"]
        self.w = self.t.attach_exact(self.record)
        self.alias = self.t.attach_exact(self.record, depth=24)
        self.t.allow_foreground(self.w, actions=["activate"], authorized=True)
        self.grant = ("window", self.w.grant_key("window"), "activate")
        self.view = self.w.inspect()
        self.addCleanup(self.b.activate.assert_not_called)

    def edit(self):
        return self.alias.perform({"id":"field0", "role":"textfield"}, "set_value",
                                  mode="background", expected="old-1", value="new",
                                  plain=True, expect={"value":"new"})

    def stale(self):
        self.assertFalse(self.view._current())
        self.assertNotIn(self.grant, self.t.grants)
        self.assertIn("w-9", self.t._retired)
        self.t.resume(inspected=True)
        for operation in (self.w.verify, self.alias.verify, lambda: self.t.attach_exact(self.record), self.edit):
            with self.assertRaises(d.TaskError) as refused:
                operation()
            self.assertEqual(refused.exception.code, "window_changed")
            self.assertEqual(refused.exception.info["delivery"], "not_sent")
        self.assertEqual((self.b.log, self.b.values[0]), ([], "old-1"))

    def unchanged(self):
        self.assertFalse(self.view._current())
        self.assertIn(self.grant, self.t.grants)
        self.assertNotIn("w-9", self.t._retired)
        self.t.attach_exact(self.record)
        self.w.verify()
        self.assertEqual(self.edit()["delivery"], "confirmed")
        self.assertEqual((len(self.b.log), self.b.values[0]), (1,"new"))

    def sample(self, pair=(100,8), name=None, *, via=None):
        # Only query functions are substituted. Run the real multi-field Win32 reader.
        source = object.__new__(inv._Win32)
        source.owner_thread = Mock(return_value=pair)
        def read_class(hwnd, out, capacity):
            if name is None:
                raise PermissionError("class unavailable")
            out.value = name
            return len(name)
        source.class_name = Mock(side_effect=read_class)
        source.bounds = Mock(side_effect=PermissionError("bounds unavailable"))
        with patch.object(self.b, "window", side_effect=source.window):
            with self.assertRaises(d.TaskError) as err:
                (via or self.w.verify)()
        self.assertEqual(err.exception.info["delivery"], "not_sent")
        self.assertNotIn("SecondFrame", repr(err.exception.info))
        source.owner_thread.assert_called_once_with(9)
        return err.exception.code

    def test_changed_pid_then_no_class(self):
        self.assertEqual(self.sample((222,91)), "window_changed")
        self.stale()

    def test_changed_thread_then_no_class(self):
        self.assertEqual(self.sample((100,91)), "window_changed")
        self.stale()

    def test_changed_thread_then_no_bounds_on_attach(self):
        self.assertEqual(self.sample((100,91), "Fixture", via=lambda:self.t.attach_exact(self.record)),
                         "window_changed")
        self.stale()

    def test_changed_class_then_no_bounds(self):
        self.assertEqual(self.sample(name="SecondFrame"), "window_changed")
        self.stale()

    def test_changed_class_then_no_bounds_on_alias(self):
        self.assertEqual(self.sample(name="SecondFrame", via=self.alias.verify), "window_changed")
        self.stale()

    def test_changed_pid_then_no_bounds_on_attempted_write(self):
        self.assertEqual(self.sample((222,8), "Fixture", via=self.edit), "window_changed")
        self.stale()

    def test_only_class_permission_failure(self):
        self.assertEqual(self.sample(), "permission")
        self.unchanged()

    def test_only_bounds_permission_failure(self):
        self.assertEqual(self.sample(name="Fixture"), "permission")
        self.unchanged()

    def test_invalid_owner_is_not_an_alternate_identity(self):
        self.assertIn(self.sample((0,0)), ("permission","unavailable"))
        self.unchanged()

    def test_unrelated_window_failure_does_not_revoke_original(self):
        source = object.__new__(inv._Win32)
        source.owner_thread = Mock(return_value=(222,91))
        source.class_name = Mock(side_effect=PermissionError)
        with self.assertRaises((OSError, d.TaskError)):
            inv._read_owner(self.t, source, 55, details=True)
        self.assertTrue(self.view._current())
        self.assertIn(self.grant, self.t.grants)
        self.assertEqual(self.edit()["delivery"], "confirmed")
        self.assertEqual(len(self.b.log), 1)

    def test_unknown_dispatch_cannot_be_recovered_by_old_alias(self):
        self.b.fault = "timeout"
        with self.assertRaises(d.TaskError) as err:
            self.edit()
        self.assertEqual(err.exception.info["delivery"],"unknown")
        action = self.t.inspect_interruption()
        self.assertEqual(self.sample((100,91)), "window_changed")
        retired = self.t.inspect_interruption()
        self.assertTrue(retired["retired"])
        self.assertEqual((retired["effect"],retired["delivery"]), ("unverified","unknown"))
        self.assertEqual(retired["action_id"], action["action_id"])
        self.b.fault = None
        self.t.resume(inspected=True)
        self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)
        with self.assertRaises(d.TaskError):
            self.edit()
        self.assertEqual(len(self.b.log), 1)

    def raw(self, *, owner_error=5, denied=1, cls="Fixture", failing=None, exists=True):
        src = object.__new__(inv._Win32)
        calls=[]
        def thread(hwnd,out):
            calls.append(hwnd)
            if len(calls)==denied:
                C.set_last_error(owner_error)
                return 0
            C.cast(out,C.POINTER(C.c_uint32))[0]=100
            return 8
        def name(hwnd,out,size):
            out.value=cls
            return len(cls)
        def failure(*a):
            C.set_last_error(5)
            return 0
        src.thread, src.class_name = thread, name
        src.bounds = lambda *a: 1
        src.style = failure if failing=="style" else lambda *a: 0
        src.owner = lambda *a: None
        src.attribute = lambda *a: 0
        src.exists = lambda *a: exists
        src.visible = src.enabled = lambda *a: 1
        src.iconic = lambda *a: 0
        return src

    def raw_failure(self, code, **options):
        with patch.object(self.b, "window", side_effect=self.raw(**options).window):
            with self.assertRaises(d.TaskError) as exc:
                self.alias.verify()
        self.assertEqual(exc.exception.code, code)

    def test_no_initial_thread_query_permission(self):
        self.raw_failure("permission")
        self.unchanged()

    def test_no_final_thread_query_permission(self):
        self.raw_failure("permission",denied=2)
        self.unchanged()

    def test_missing_thread_without_error_is_inconclusive(self):
        C.set_last_error(5)
        self.raw_failure("unavailable",owner_error=0)
        self.unchanged()

    def test_disappearance_is_different_from_unreadable_owner(self):
        self.raw_failure("window_changed",exists=False)
        self.stale()

    def test_changed_class_and_final_thread_denial(self):
        self.raw_failure("window_changed",cls="Other",denied=2)
        self.stale()

    def test_changed_class_then_style_denial_during_inventory(self):
        src = self.raw(denied=0,cls="Other",failing="style")
        with patch.object(self.b,"window",src.window):
            info = self.t.inventory("demo.exe",pid=100)
        self.assertFalse(info["complete"])
        self.assertFalse(info["candidate_ids"])
        self.assertEqual(info["status"],"window_changed")
        self.stale()

    def test_stable_class_then_style_denial_during_inventory(self):
        with patch.object(self.b,"window",self.raw(denied=0,failing="style").window):
            info = self.t.inventory("demo.exe",pid=100)
        self.assertFalse(info["complete"])
        self.assertFalse(info["candidate_ids"])
        self.assertEqual(info["status"],"permission")
        self.unchanged()

    def census(self, current, failing="apps", code="permission"):
        def failure(*args,**kwargs):
            if code=="permission":
                raise PermissionError()
            raise TimeoutError()
        with patch.object(self.b,"process",return_value=current), \
                patch.object(self.b,failing,side_effect=failure):
            with self.assertRaises(d.TaskError) as cm:
                self.t.inventory("demo.exe")
        self.assertEqual(cm.exception.code,code)

    def test_changed_instance_then_census_denied(self):
        self.census(("demo.exe",201))
        self.stale()

    def test_changed_instance_then_later_timeout(self):
        self.census(("demo.exe",201),"windows","timeout")
        self.stale()

    def test_different_image_then_later_timeout(self):
        self.census(("other.exe",200),"handles","timeout")
        self.stale()

    def test_stable_instance_then_census_denied(self):
        self.census(("demo.exe",200))
        self.unchanged()

    def test_invalid_stamp_is_not_replacement(self):
        self.census(("demo.exe",0))
        self.unchanged()

    def enumeration(self, sample, *, callback_failure=False):
        src = object.__new__(inv._Win32)
        src.callback = C.WINFUNCTYPE(C.c_int,C.c_void_p,C.c_ssize_t)
        src.owner_thread = Mock(side_effect=[sample,TimeoutError("interrupted")])
        def enumerate_some(visit,unused):
            visit(9,0)
            if callback_failure:
                visit(10,0)
            C.set_last_error(5)
            return 0
        src.enumerate = enumerate_some
        with patch.object(self.b, "handles", src.handles):
            with self.assertRaises(d.TaskError) as cm:
                self.t.inventory("demo.exe",pid=100)
        self.assertEqual(cm.exception.code,"timeout" if callback_failure else "permission")

    def test_early_enum_pid_and_enumeration_interrupted(self):
        self.enumeration((222,8))
        self.stale()

    def test_early_enum_thread_and_enumeration_interrupted(self):
        self.enumeration((100,91))
        self.stale()

    def test_early_enum_thread_and_next_callback_timeout(self):
        self.enumeration((100,91),callback_failure=True)
        self.stale()

    def test_early_enum_stable_and_next_callback_timeout(self):
        self.enumeration((100,8),callback_failure=True)
        self.unchanged()

    def test_early_enum_stable_and_enumeration_interrupted(self):
        self.enumeration((100,8))
        self.unchanged()

    def failed_image(self, name, stamp=None):
        src = object.__new__(inv._Win32)
        src.open, src.close = Mock(return_value=73),Mock()
        def image(handle, flags, output, size):
            output.value=name
            return 1
        def times(handle,created,*args):
            if stamp is None:
                raise PermissionError("missing process times")
            C.cast(created,C.POINTER(C.c_uint64))[0]=stamp
            return 1
        src.image,src.times=image,times
        src._session=Mock(side_effect=PermissionError("session unavailable"))
        with patch.object(self.b,"process",src.process), \
                patch.object(self.b,"apps",side_effect=TimeoutError()):
            with self.assertRaises(d.TaskError) as caught:
                self.t.inventory("demo.exe")
        self.assertEqual(caught.exception.code,"timeout")
        src.close.assert_called_once_with(73)

    def test_image_replaced_then_process_times_denied(self):
        self.failed_image("other.exe")
        self.stale()

    def test_same_image_and_no_process_times(self):
        self.failed_image("demo.exe")
        self.unchanged()

    def test_process_stamp_replaced_then_session_denied(self):
        self.failed_image("DEMO.EXE",201)
        self.stale()

    def test_session_denied_without_replacement(self):
        self.failed_image("DEMO.EXE",200)
        self.unchanged()

    def test_raw_provider_outside_failed_call_cannot_revoke_task(self):
        self.raw_failure("permission")
        with self.assertRaises(PermissionError):
            self.raw(denied=0,cls="Other",failing="style").window(9)
        self.unchanged()

    def test_independent_task_same_numeric_window(self):
        other = Catalog()
        with d.DesktopTask(backend=other) as t:
            record = t.inventory("demo.exe")["windows"][0]["exact"]
            window = t.attach_exact(record)
            with patch.object(other,"window",self.raw(denied=0,cls="Other",failing="style").window):
                with self.assertRaises(d.TaskError):
                    window.verify()
            self.assertIn("w-9",t._retired)
            self.assertTrue(self.view._current())
            self.assertNotIn("w-9",self.t._retired)
            self.assertIn(self.grant,self.t.grants)
            self.w.verify()
        self.assertFalse(self.b.log or other.log)

    def _callback_unreadable(self, exists, app="demo.exe", *, hwnd=9):
        src = self.raw(exists=exists)
        src.callback = C.WINFUNCTYPE(C.c_int,C.c_void_p,C.c_ssize_t)
        src.enumerate = lambda visit, _: visit(hwnd,0)
        with patch.object(self.b,"handles",src.handles):
            with self.assertRaises(d.TaskError) as cm:
                self.t.inventory(app)
        self.assertEqual(cm.exception.code,"permission" if exists else "window_changed")
        self.assertEqual(cm.exception.info["delivery"],"not_sent")
        self.assertNotIn("windows",cm.exception.info)

    def test_disappeared_in_enum_callback(self):
        self._callback_unreadable(False)
        self.stale()

    def test_unselected_disappeared_in_enum_callback(self):
        self._callback_unreadable(False, "other.exe")
        self.stale()

    def test_unselected_present_but_inaccessible(self):
        self._callback_unreadable(True, "other.exe")
        self.unchanged()

    def test_missing_existence_evidence_preserves_binding(self):
        self.raw_failure("unavailable", exists=None)
        self.unchanged()

    def test_denied_in_enum_callback(self):
        self._callback_unreadable(True)
        self.unchanged()

    def test_unrelated_disappearance_does_not_destroy_binding(self):
        self._callback_unreadable(False, "other.exe", hwnd=50)
        self.assertTrue(self.view._current())
        self.assertIn(self.grant, self.t.grants)
        self.w.verify()

    def _sample_exit(self, status, *, when=0, created=200, abort=True, signal=None):
        src = object.__new__(inv._Win32)
        src.open = Mock(return_value=73)
        src.close = Mock()
        src._session = Mock(return_value=4)
        def image(handle, flags, buf, size):
            buf.value = "demo.exe"
            return 1
        def times(handle, born, end, *_):
            C.cast(born,C.POINTER(C.c_uint64))[0] = created
            C.cast(end,C.POINTER(C.c_uint64))[0] = when
            return 1
        def query(handle, out):
            self.assertEqual(handle, 73)
            if status is None:
                raise PermissionError()
            C.cast(out,C.POINTER(C.c_uint32))[0] = status
            return 1
        src.image,src.times,src.exit_code = image,times,query
        def signaled(pid,h):
            self.assertEqual((pid,h),(100,73))
            if signal is None:
                raise d.TaskError("unavailable","no matching synchronization handle")
            return signal
        with patch.object(self.b,"process",src.process), \
                patch.object(d,"_process_signaled",signaled,create=True):
            if abort:
                with patch.object(self.b,"apps",side_effect=TimeoutError()), \
                        self.assertRaises(d.TaskError) as cm:
                    self.t.inventory("demo.exe")
                self.assertEqual(cm.exception.code,"timeout")
                self.assertNotIn("windows", cm.exception.info)
            else:
                result = self.t.inventory("demo.exe")
                self.assertFalse(result["complete"] or result["candidate_ids"])
                self.assertNotIn("exact",result["windows"][0])
        src.close.assert_called_once_with(73)

    def test_exit_zero_survives_aborted_list(self):
        self._sample_exit(0, when=301)
        self.stale()

    def test_exit_nonzero_survives_aborted_list(self):
        self._sample_exit(37)
        self.stale()

    def test_exit_before_missing_stamp(self):
        self._sample_exit(0, created=0)
        self.stale()

    def test_process_access_lost_after_stamp_change(self):
        self._sample_exit(None, created=201)
        self.stale()

    def test_exit_query_denied_rejects_current_listing(self):
        self._sample_exit(None, abort=False)
        self.unchanged()

    def test_exit_time_without_status_is_inconclusive(self):
        self._sample_exit(None, when=301, abort=False)
        self.unchanged()

    def test_still_active_with_undefined_exit_field(self):
        self._sample_exit(259, when=301, abort=False)
        self.unchanged()

    def test_application_exited_with_code_still_active(self):
        self._sample_exit(259, when=301, signal=True)
        self.stale()

    def test_unsignaled_process_survives_undefined_field(self):
        self._sample_exit(259, when=301, signal=False)
        self.unchanged()

    def test_abort_on_same_live_owner(self):
        self._sample_exit(259)
        self.unchanged()

    def _native_status(self, status, when=0, stamp=200):
        kernel = Mock()
        kernel.OpenProcess.return_value = 47
        def owner(hwnd, out):
            C.cast(out,C.POINTER(C.c_uint32))[0]=100
            return 8
        def image(handle, flags, output, size):
            output.value="demo.exe"
            return 1
        def times(handle, start, end, *_):
            C.cast(start,C.POINTER(C.c_uint64))[0]=stamp
            C.cast(end,C.POINTER(C.c_uint64))[0]=when
            return 1
        def query(handle, out):
            self.assertEqual(handle,47)
            if status is None:
                return 0
            C.cast(out,C.POINTER(C.c_uint32))[0]=status
            return 1
        kernel.GetProcessTimes.side_effect = times
        kernel.QueryFullProcessImageNameW.side_effect = image
        kernel.GetExitCodeProcess.side_effect = query
        with patch.object(self.b,"_ready",create=True), \
                patch.object(self.b,"identity",d.Windows.identity.__get__(self.b)), \
                patch.object(self.b,"kernel",kernel,create=True), \
                patch.object(d,"_process_signaled",create=True,
                             side_effect=d.TaskError("unavailable","ambiguous process")), \
                patch.object(d.nc,"_owner_query",return_value=owner), \
                self.assertRaises(d.TaskError) as cm:
            self.alias.verify()
        kernel.CloseHandle.assert_called_once_with(47)
        self.assertEqual(cm.exception.info["delivery"],"not_sent")
        return cm.exception.code

    def test_second_check_reads_same_handle_exit_code(self):
        self.assertEqual(self._native_status(0),"window_changed")
        self.stale()

    def test_second_check_exit_status_unavailable(self):
        self.assertEqual(self._native_status(None),"permission")
        self.unchanged()

    def test_second_check_conflicting_time_is_not_termination(self):
        self.assertEqual(self._native_status(259,when=301),"unavailable")
        self.unchanged()

    def test_new_instance_precedes_failed_status(self):
        self.assertEqual(self._native_status(None,stamp=201),"window_changed")
        self.stale()


class ProcessSignal(unittest.TestCase):
    def sample(self, result=258, *, opened=True, same=True):
        kernel,base = Mock(),Mock()
        kernel.OpenProcess.return_value=15 if opened else 0
        kernel.WaitForSingleObject.return_value=result
        base.CompareObjectHandles.return_value=int(same)
        with patch.object(C,"WinDLL",side_effect=[kernel,base],create=True):
            if opened and same and result in (258,0):
                self.assertIs(d._process_signaled(100,73),result==0)
            else:
                with self.assertRaises(d.TaskError) as exc:
                    d._process_signaled(100,73)
                self.assertEqual(exc.exception.code,"unavailable" if opened else "permission")
        kernel.OpenProcess.assert_called_once_with(0x100000,False,100)
        if opened:
            base.CompareObjectHandles.assert_called_once_with(73,15)
            kernel.CloseHandle.assert_called_once_with(15)
        else:
            base.CompareObjectHandles.assert_not_called()
            kernel.CloseHandle.assert_not_called()
        if opened and same:
            kernel.WaitForSingleObject.assert_called_once_with(15,0)
        else:
            kernel.WaitForSingleObject.assert_not_called()

    def test_only_query_signal_when_same_object(self):
        self.sample(same=False)

    def test_no_elevation_if_synchronize_denied(self):
        self.sample(opened=False)

    def test_failed_wait_is_inconclusive(self):
        self.sample(0xffffffff)

    def test_unsignaled_is_not_exit(self):
        self.sample(258)

    def test_signaled_on_same_object(self):
        self.sample(0)


@unittest.skipUnless(sys.platform == "win32" and os.getenv("GS_DESKTOP_LIVE_TEST") == "1",
                     "opt-in disposable Windows inventory")
class ExitWindow(unittest.TestCase):
    programs = fixtures.LiveInventory.programs

    def test_real_exit_seen_before_interrupted_census(self):
        with self.programs("pair") as (task, app, instances, _):
            folder, proc = instances[0]
            data = task.inventory(app, pid=proc.pid)
            ids = set(data["candidate_ids"])
            self.assertEqual(len(ids),2)
            windows = [task.attach_exact(r["exact"]) for r in data["windows"] if "exact" in r]
            source = inv._provider(task)
            original = source.times
            def after_image(*args):
                # Same real Windows handle on both sides of fixture shutdown.
                (folder/"done").touch()
                self.assertEqual(proc.wait(timeout=8),0)
                return original(*args)
            with patch.object(source,"times",side_effect=after_image) as probe, \
                    patch.object(task.backend.native,"apps",side_effect=TimeoutError()), \
                    self.assertRaises(d.TaskError) as caught:
                task.inventory(app,pid=proc.pid,timeout_ms=12000)
            probe.assert_called_once()
            self.assertEqual(caught.exception.code,"timeout")
            self.assertTrue(ids <= task._retired)
            for w in windows:
                with self.assertRaises(d.TaskError):
                    w.verify()
