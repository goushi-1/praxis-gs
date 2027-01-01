"""The task must see every owner sample taken by its own native adapter."""
import ctypes as C
import unittest
from unittest.mock import Mock, patch

from test_desktop_inventory import Catalog, d, nc
from test_desktop_task import f


class AdapterEvidence(unittest.TestCase):
    def setUp(self):
        self.b = b = Catalog()
        self.api = api = nc.NativeControls()
        b.native = api
        api.windows = b.windows
        api.apps = b.apps
        api._ready = Mock()
        api._surface = api._observe_window = object()
        api._samples = {"sample": ("demo.exe",32,32)}
        self.frame = dict(window=9, pid=100, hwnd=55, app="demo.exe", kind="raster",
                          size=[160,160], frame="b"*16, gesture=dict(sample="sample",delta=[12,12]),
                          region=[8,0,32,32], point=[24,16], end=[36,28])
        api._read = Mock(return_value=self.frame)
        self.t = self.enterContext(d.DesktopTask(write=True, backend=b))
        self.prebound = self.t.native.raster_target
        self.saved_controls = self.t.native.controls
        self.record = self.t.inventory("demo.exe")["windows"][0]["exact"]
        self.w = self.t.attach_exact(self.record)
        self.alias = self.t.attach_exact(self.record, depth=23)
        self.t.allow_foreground(self.w, actions=["activate"], authorized=True)
        self.grant = ("window", self.w.grant_key("window"), "activate")
        self.old = self.w.inspect()
        self.edit = dict(where={"id":"field0", "role":"textfield"}, verb="set_value",
                         plain=True, expected="old-1", value="new", mode="background",
                         expect={"value":"new"})
        self.addCleanup(b.activate.assert_not_called)

    def owners(self, *samples):
        seen = []

        def lookup(hwnd, pointer):
            pair = samples[min(len(seen), len(samples)-1)]
            seen.append((hwnd, pair))
            if isinstance(pair, BaseException):
                raise pair
            C.cast(pointer, C.POINTER(C.c_uint32))[0] = pair[0]
            return pair[1]

        self.enterContext(patch.object(nc, "_owner_query", return_value=lookup))
        return seen

    def locate(self):
        user = Mock()
        user.ClientToScreen.return_value = True
        move = dict(id="field0", screen=[10,10,40,20], delta=[12,12])
        with patch.object(C, "WinDLL", return_value=user, create=True):
            return f.move_motif(self.w, 55, "sample", move, apply=False)

    def revoked(self):
        self.assertFalse(self.old._current())
        self.assertNotIn(self.grant, self.t.grants)
        for attempt in (self.w.verify, self.alias.verify, lambda:self.t.attach_exact(self.record),
                        lambda:self.alias.perform(**self.edit)):
            with self.assertRaises(d.TaskError) as err:
                attempt()
            self.assertEqual((err.exception.code, err.exception.info["delivery"]),
                             ("window_changed", "not_sent"))
        self.assertEqual((self.b.values, self.b.log), (["old-1","old-2"], []))

    def intact(self):
        self.assertIn(self.grant, self.t.grants)
        self.t.attach_exact(self.record).verify()
        self.alias.perform(**self.edit)
        self.assertEqual((self.b.values, len(self.b.log)), (["new","old-2"], 1))

    def owner_change(self, pair, after=False):
        samples = [(100,8)] if after else []
        seen = self.owners(*samples, pair, (100,8))
        with self.assertRaises(d.TaskError) as err:
            self.locate()
        self.assertEqual((err.exception.code, err.exception.info["delivery"]),
                         ("window_changed", "not_sent"))
        self.assertEqual(seen, [(9, item) for item in samples+[pair]])
        self.assertEqual(self.api._read.call_count, int(after))
        self.revoked()

    def test_pid_before_locating(self):
        self.owner_change((201,91))

    def test_pid_after_locating(self):
        self.owner_change((201,91), after=True)

    def test_thread_before_locating(self):
        self.owner_change((100,91))

    def test_thread_after_locating(self):
        self.owner_change((100,91), after=True)

    def test_held_adapter_method_observes_later_binding(self):
        self.owners((100,91), (100,8))
        with self.assertRaises(ValueError):
            self.prebound("w-9", "demo.exe", 55, expected_pid=100)
        self.api._read.assert_not_called()
        self.revoked()

    def test_controls_after_snapshot(self):
        self.owners((100,8), (100,91), (100,8))
        self.api._read.return_value = self.b.snapshot(9,16,None,500)
        with self.assertRaises(ValueError):
            self.api.controls("w-9", "demo.exe", expected_pid=100)
        self.api._read.assert_called_once()
        self.revoked()

    def test_surface_enumeration_before_children(self):
        self.owners((222,8), (100,8))
        with patch.object(nc, "_candidate_handles") as children, self.assertRaises(ValueError):
            self.api.raster_candidates("w-9", "demo.exe", expected_pid=100)
        children.assert_not_called()
        self.revoked()

    def test_report_converts_exception_without_losing_owner(self):
        self.owners((222,91), (100,8))
        report = self.api.raster_scroll("w-9", "demo.exe", 55, "up", "a"*64,
                                        expected_pid=100, apply=False)
        self.assertIn("error", report)
        self.api._read.assert_not_called()
        self.revoked()

    def test_stable_motif_then_one_write(self):
        seen = self.owners((100,8))
        self.assertEqual(self.locate()["point"], [24,16])
        self.assertEqual(seen, [(9,(100,8))]*2)
        self.api._read.assert_called_once()
        self.intact()

    def test_wrong_pid_argument_is_not_replacement(self):
        self.owners((100,8))
        with self.assertRaises(ValueError):
            self.prebound("w-9", "demo.exe", 55, expected_pid=201)
        self.api._read.assert_not_called()
        self.intact()

    def test_unrelated_window_does_not_revoke_target(self):
        self.owners((201,91))
        with self.assertRaises(ValueError):
            self.prebound("w-43", "demo.exe", 55, expected_pid=100)
        self.assertTrue(self.old._current())
        self.intact()

    def test_missing_thread(self):
        self.owners((100,0))
        with self.assertRaises(ValueError):
            self.locate()
        self.api._read.assert_not_called()
        self.assertFalse(self.old._current())
        self.intact()

    def test_pid_unavailable_after_read(self):
        self.owners((100,8), (0,91))
        with self.assertRaises(ValueError):
            self.locate()
        self.api._read.assert_called_once()
        self.assertFalse(self.old._current())
        self.intact()

    def test_owner_permission_denied(self):
        self.owners(PermissionError())
        with self.assertRaises((ValueError, PermissionError)):
            self.locate()
        self.api._read.assert_not_called()
        self.assertFalse(self.old._current())
        self.intact()

    def test_receipt_cannot_outlive_adapter_evidence(self):
        self.b.fault = "ignored"
        with self.assertRaises(d.TaskError):
            self.w.perform(**self.edit, timeout_ms=350)
        self.assertTrue(self.t.paused)
        key = self.t.inspect_interruption()["action_id"]
        self.owners((100,91), (100,8))
        with self.assertRaises(ValueError):
            self.locate()
        state = self.t.inspect_interruption()
        self.assertTrue(state["retired"])
        self.assertEqual(state["effect"], "unverified")
        self.b.values[0] = "new"
        self.b.fault = None
        with self.assertRaises(d.TaskError):
            self.t.resume_verified(key, inspected=True, control_returned=True)
        self.assertTrue(self.t.paused)
        self.assertEqual(len(self.b.log), 1)

    def test_held_controls_method_after_read(self):
        self.owners((100,8), (221,8), (100,8))
        self.api._read.return_value = self.b.snapshot(9,16,None,500)
        with self.assertRaises(ValueError):
            self.saved_controls("w-9", "demo.exe", expected_pid=100)
        self.api._read.assert_called_once()
        self.revoked()

    def test_independent_adapter_does_not_touch_task(self):
        separate = nc.NativeControls()
        separate._ready = Mock()
        separate._observe_window = object()
        self.owners((221,91))
        with self.assertRaises(ValueError):
            separate.controls("w-9", "demo.exe", expected_pid=100)
        self.assertTrue(self.old._current())
        self.intact()

    def test_adapter_detached_when_task_exits(self):
        b = Catalog()
        api = b.native = nc.NativeControls()
        api.apps, api.windows = b.apps, b.windows
        api._ready = Mock()
        api._observe_window = object()
        api._read = Mock(return_value=b.snapshot(9,16,None,500))
        with d.DesktopTask(backend=b) as other:
            other.attach_exact(other.inventory("demo.exe")["windows"][0]["exact"])
        self.owners((100,91))
        # A newly opened adapter with no owning task has no old TID binding.
        self.assertEqual(api.controls("w-9", "demo.exe", expected_pid=100), [])
        self.assertTrue(self.old._current())
        self.intact()

    def test_final_recheck_precedes_gesture_dispatch(self):
        self.owners((100,8), (100,8), (100,91), (100,8))
        token = nc._public_target(self.frame)["target"]
        with patch.object(nc, "_check_pixel_dpi"):
            report = self.api.raster_gesture("w-9", "demo.exe", 55, "sample", token, expected_pid=100,
                                             drag_by=(12,12), background_safe=True, apply=True)
        self.assertIn("error", report)
        self.assertFalse(report["recheck_before_retry"])
        self.api._read.assert_called_once()
        self.revoked()

    def test_uncertain_delivery_blocks_held_adapter_dispatch(self):
        self.owners((100,8))
        self.t._unconfirmed_dispatch = self.t.paused = True
        token = nc._public_target(self.frame)["target"]
        with patch.object(nc, "_check_pixel_dpi"):
            report = self.api.raster_gesture("w-9", "demo.exe", 55, "sample", token, expected_pid=100,
                                             drag_by=(12,12), background_safe=True, apply=True)
        self.assertIn("error", report)
        self.assertFalse(report["recheck_before_retry"])
        self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)
        self.assertTrue(all(call.args[-2] == 5 for call in self.api._read.call_args_list))
        self.assertFalse(self.b.log)

    def window_listing(self, *, exact=True, pid=100, token=b"windows-proc-v1:0:200", wid=b"w-9"):
        """Feed the bound adapter one well-formed result through its actual list decoder."""
        row = nc._ExactWindow(version=2, size=C.sizeof(nc._ExactWindow), instance=token, accessible=True)
        row.window = nc._Window(id=wid, pid=pid, app=b"demo.exe", title=b"fixture")
        def fetch(handle, app, unused, result):
            C.cast(result, C.POINTER(C.c_void_p))[0] = 123
            return 0

        free = Mock()
        functions = dict(list_windows_exact=fetch, exact_window_list_count=lambda *_:1,
                         exact_window_list_get=lambda *_:C.pointer(row), exact_window_list_free=free)
        with patch.object(nc, "_bind", side_effect=lambda lib, name, *_:functions[name]), \
                patch.object(self.api, "_lib", create=True):
            rows = nc.NativeControls.windows(self.api, "demo.exe", exact=exact)
        free.assert_called_once()
        self.assertEqual([(r["window_id"],r["pid"]) for r in rows], [(wid.decode(),pid)])
        return rows

    def test_native_list_reports_changed_owner(self):
        self.window_listing(exact=False, pid=222)
        self.revoked()

    def test_exact_native_list_reports_changed_instance(self):
        self.window_listing(token=b"windows-proc-v1:0:201")
        self.revoked()

    def test_exact_task_list_reports_changed_instance(self):
        with patch.dict(self.b.dll[9], process_instance="windows-proc-v1:0:201"), \
                self.assertRaises(d.TaskError) as failure:
            self.t.exact_windows("demo.exe")
        self.assertEqual(failure.exception.code, "window_changed")
        self.revoked()

    def test_other_list_entry_preserves_grant(self):
        self.window_listing(pid=222, wid=b"w-42")
        self.window_listing()
        self.intact()

    def test_non_evidence_token_is_not_a_replacement(self):
        with patch.dict(self.b.dll[9], process_instance="missing"), self.assertRaises(d.TaskError):
            self.t.exact_windows("demo.exe")
        self.intact()

    def test_controls_detect_positive_snapshot_pid_even_between_stable_samples(self):
        self.owners((100,8))
        snap = self.b.snapshot(9,16,None,500)
        snap["window"].update(pid=222)
        self.api._read.return_value = snap
        with self.assertRaises(ValueError):
            self.saved_controls("w-9", "demo.exe", expected_pid=100)
        self.revoked()

    def test_controls_detect_positive_snapshot_thread_even_between_stable_samples(self):
        self.owners((100,8))
        snap = self.b.snapshot(9,16,None,500)
        snap["window"].update(thread_id=91)
        self.api._read.return_value = snap
        with self.assertRaises(ValueError):
            self.saved_controls("w-9", "demo.exe", expected_pid=100)
        self.revoked()

    def test_misdirected_snapshot_does_not_prove_replacement(self):
        self.owners((100,8))
        snap = self.b.snapshot(9,16,None,500)
        snap["window"].update(id="w-10",thread_id=91,pid=222)
        self.api._read.return_value = snap
        with self.assertRaises(ValueError):
            self.saved_controls("w-9", "demo.exe", expected_pid=100)
        self.intact()

    def test_inventory_new_native_creation_evidence(self):
        with patch.dict(self.b.dll[9], process_instance="windows-proc-v1:0:204"):
            self.assertFalse(self.t.inventory("demo.exe")["candidate_ids"])
        self.revoked()

    def test_snapshot_missing_owner_number_is_temporary(self):
        self.owners((100,8))
        snap = self.b.snapshot(9,16,None,500)
        snap["window"].update(thread_id=0)
        self.api._read.return_value = snap
        with self.assertRaises(ValueError):
            self.saved_controls("w-9", "demo.exe", expected_pid=100)
        self.intact()
