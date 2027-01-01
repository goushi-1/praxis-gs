"""Positive evidence from a Win32 query must survive a later failed field."""
import ctypes as C
import unittest
from unittest.mock import Mock, patch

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
