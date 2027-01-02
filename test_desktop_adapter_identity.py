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
        self.held_scroll = self.t.native.raster_scroll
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

    def _held_scroll(self, change=None, *, later=False):
        # Only _read spans the adapter boundary. Keep its real arguments and
        # count the nonzero write op separately from the read-only query.
        calls = []
        target = nc._public_target(self.frame)["target"]

        def observe(cmd, fn, hwnd, pid, child, app, op, *rest):
            if op:
                calls.append((hwnd, pid, child, op))
                return dict(hwnd=child, op=op, line=0, status="shift_verified", shift=-8)
            if change and not later:
                change()
            return self.frame

        self.api._read.side_effect = observe
        encode = nc._ticket_bytes

        def prepare(ticket):
            data = encode(ticket)
            if later and ticket is self.frame:
                change()
            return data

        with patch.object(nc, "_ticket_bytes", side_effect=prepare):
            report = self.held_scroll("w-9", "demo.exe", 55, "up", target, expected_pid=100, apply=True)
        return calls, report

    def _replacement(self, change, *, later=False):
        self.owners((100,8))
        calls, report = self._held_scroll(change, later=later)
        self.b.states[9]["class_name"] = "Fixture"
        self.b.instance = 200
        self.assertEqual(calls, [])
        self.assertIn("error", report)
        self.assertFalse(report["recheck_before_retry"])
        self.revoked()

    def test_frame_class_switch_while_raster_is_read(self):
        self._replacement(lambda: self.b.states[9].update(class_name="Replacement"))

    def test_process_stamp_switch_while_raster_is_read(self):
        self._replacement(lambda: setattr(self.b, "instance", 900))

    def test_frame_class_switch_at_last_raster_boundary(self):
        self._replacement(lambda: self.b.states[9].update(class_name="Replacement"), later=True)

    def test_process_stamp_switch_at_last_raster_boundary(self):
        self._replacement(lambda: setattr(self.b, "instance", 901), later=True)

    def test_held_controls_detect_frame_replacement_before_read(self):
        self.owners((100,8))
        self.b.states[9]["class_name"] = "Replacement"
        self.api._read.return_value = self.b.snapshot(9,16,None,500)
        with self.assertRaises(d.TaskError) as failure:
            self.saved_controls("w-9", "demo.exe", expected_pid=100)
        self.assertEqual(failure.exception.code, "window_changed")
        self.api._read.assert_not_called()
        self.b.states[9]["class_name"] = "Fixture"
        self.revoked()

    def test_class_metadata_temporarily_unavailable(self):
        self.owners((100,8))
        calls, report = self._held_scroll(lambda: self.b.states[9].update(class_name=""))
        self.assertFalse(calls or self.old._current() or report["recheck_before_retry"])
        self.b.states[9]["class_name"] = "Fixture"
        self.intact()

    def test_ownership_permission_loss_during_query(self):
        self.owners((100,8))
        original = self.b.window
        calls, report = self._held_scroll(lambda: setattr(self.b, "window", Mock(side_effect=PermissionError())))
        self.assertFalse(calls or self.old._current() or report["recheck_before_retry"])
        self.b.window = original
        self.intact()

    def test_prebound_write_once_to_unchanged_inventory_owner(self):
        self.owners((100,8))
        calls, report = self._held_scroll()
        self.assertEqual((calls, report["results"]), ([(9,100,55,13)], ["shift_verified"]))
        self.assertFalse(self.b.log)
        self.assertIn(self.grant, self.t.grants)

    def test_changed_image_at_final_boundary(self):
        def change():
            self.b.identity = lambda name, app, pid: (name, "other.exe", pid, 200, 8)
        self._replacement(change, later=True)
        # Restoring all original image evidence must not restore the grant.
        del self.b.identity
        self.t.resume(inspected=True)
        self.revoked()

    def test_raster_gesture_with_temporary_denial_then_fresh_success(self):
        self.owners((100,8))
        token = nc._public_target(self.frame)["target"]
        calls = []
        def read(command, fn, hwnd, pid, child, name, op, mode, encoded):
            if not op:
                return self.frame
            calls.append((hwnd,pid,child,op))
            return dict(hwnd=child, op=op, line=0, status="translation_verified",
                        point=self.frame["point"], end=self.frame["end"])
        self.api._read.side_effect = read
        def drag():
            return self.api.raster_gesture("w-9", "demo.exe", 55, "sample", token, expected_pid=100,
                                            drag_by=(12,12), background_safe=True, apply=True)
        with patch.object(nc, "_check_pixel_dpi"):
            with patch.object(self.b, "window", side_effect=PermissionError("sensitive marker")):
                denied = drag()
            self.assertIn("error", denied)
            self.assertNotIn("sensitive marker", str(denied))
            self.assertFalse(denied["recheck_before_retry"] or calls or self.old._current())
            self.assertIn(self.grant, self.t.grants)
            self.assertEqual(drag()["results"], ["translation_verified"])
            self.assertEqual(calls, [(9,100,55,17)])

    def test_single_revalidates_after_scope_checks(self):
        self.owners((100,8))
        self.api._control = object()
        self.api._home = nc.os.getenv("AGENT_DESKTOP_HOME")
        self.api._read.return_value = self.b.snapshot(9,16,None,500)
        with patch.object(nc, "resolve_targets", return_value=([(0,"click","@s1:e1")], ["planned"])), \
                patch.object(nc, "_check_scope", side_effect=lambda: setattr(self.b, "instance", 901)), \
                patch.object(self.api, "_send_control") as send:
            report = self.api.single("w-9", "demo.exe", "click", "Run", apply=True, expected_pid=100)
        self.assertIn("error", report)
        self.assertFalse(report["recheck_before_retry"])
        self.api._read.assert_called_once()
        send.assert_not_called()
        self.b.instance = 200
        self.revoked()

    def test_manual_model_callback_cannot_change_owner(self):
        self.owners((100,8))
        item = dict(window=9, pid=100, hwnd=55, app="demo.exe", kind="manual", name="Mode", state=0)
        def read():
            self.b.states[9]["class_name"] = "Replacement"
            return nc._STATES[0]
        with patch.object(self.api, "_targets", return_value=[item]):
            report = self.api.surface("w-9", "demo.exe", "advance", nc._public_target(item)["target"],
                                      expected_pid=100, name="Mode", read_model=read, apply=True)
        self.assertIn("error", report)
        self.assertFalse(report["recheck_before_retry"])
        self.api._read.assert_not_called()
        self.b.states[9]["class_name"] = "Fixture"
        self.revoked()

    def test_changed_class_retires_unverified_receipt(self):
        self.b.fault = "ignored"
        with self.assertRaises(d.TaskError):
            self.w.perform(**self.edit, timeout_ms=350)
        self.assertTrue(self.t.paused)
        key = self.t.inspect_interruption()["action_id"]
        self.owners((100,8))
        self.api._read.return_value = self.b.snapshot(9,16,None,500)
        with patch.dict(self.b.states[9], class_name="Replacement"):
            with self.assertRaises(d.TaskError):
                self.saved_controls("w-9", "demo.exe", expected_pid=100)
        info = self.t.inspect_interruption()
        self.assertTrue(info["retired"])
        self.assertEqual(info["effect"], "unverified")
        self.b.values[0] = "new"
        self.b.fault = None
        with self.assertRaises(d.TaskError):
            self.t.resume_verified(key, inspected=True, control_returned=True)
        self.assertTrue(self.t.paused)
        self.assertEqual(len(self.b.log), 1)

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

    def window_listing(self, *, exact=True, pid=100, token=b"windows-proc-v1:0:200", wid=b"w-9",
                       title=b"fixture"):
        """Feed the bound adapter one well-formed result through its actual list decoder."""
        row = nc._ExactWindow(version=2, size=C.sizeof(nc._ExactWindow), instance=token, accessible=True)
        row.window = nc._Window(id=wid, pid=pid, app=b"demo.exe", title=title)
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

    def _issued_restore(self):
        self.b.states[9]["minimized"] = True
        self.b.dll.clear()
        return self.t.inventory("demo.exe")["windows"][0]["restore"]

    def _surface_list(self, query, *, pid=100, invalid=False, kind=b"window"):
        def fetch(handle, scope, result):
            C.cast(result, C.POINTER(C.c_void_p))[0] = 123
            return 0

        item = nc._ExactSurface(version=2, size=C.sizeof(nc._ExactSurface), id=b"w-9",
                                surface=nc._Surface(kind=kind, title=b"transient", item_count=-1))
        free = Mock()
        functions = dict(list_surfaces_exact=fetch, exact_surface_list_count=lambda *_:2 if invalid else 1,
                         exact_surface_list_get=lambda _,i: C.pointer(item) if not i else None,
                         exact_surface_list_free=free)
        actions = []
        note = self.t._note_title

        def observed(*args):
            free.assert_called_once()
            actions.append(args)
            return note(*args)

        with patch.object(self.t, "_note_title", side_effect=observed), \
                patch.object(nc, "_bind", side_effect=lambda lib, name, *_: functions[name]), \
                patch.object(self.api, "_lib", create=True):
            if invalid:
                with self.assertRaises((ValueError, OSError)):
                    query(pid)
            else:
                rows = query(pid)
                self.assertEqual(rows[0]["title"], "transient")
        free.assert_called_once()
        return actions

    def test_prebound_surface_query_delivers_only_after_release(self):
        query = self.t.native._surfaces
        ticket = self._issued_restore()
        self.assertEqual(self._surface_list(query), [(9, "transient")])
        self.assertNotIn(ticket["window_id"], self.t._restore_records)
        self.assertIn(self.grant, self.t.grants)
        self.assertFalse(self.t._retired)

    def test_menu_title_is_not_a_caption_even_for_matching_handle(self):
        ticket = self._issued_restore()
        self.assertFalse(self._surface_list(self.api._surfaces, kind=b"menu"))
        self.assertEqual(self.t._restore_records["w-9"], ticket)

    def test_partial_surface_list_is_discarded(self):
        ticket = self._issued_restore()
        self.assertFalse(self._surface_list(self.api._surfaces, invalid=True))
        self.assertEqual(self.t._restore_records["w-9"], ticket)

    def test_other_process_cannot_expire_restore_from_surface_title(self):
        ticket = self._issued_restore()
        self.assertFalse(self._surface_list(self.api._surfaces, pid=200))
        self.assertEqual(self.t._restore_records["w-9"], ticket)

    def test_restore_observes_ordinary_title_before_public_projection(self):
        ticket = self._issued_restore()
        self.window_listing(exact=False, title=b"temporary")
        self.window_listing(exact=False)
        with self.assertRaises(d.TaskError) as blocked:
            self.t.restore_minimized(ticket)
        self.assertEqual(blocked.exception.code, "window_changed")
        self.assertFalse(self.t._retired)
        self.assertIn(self.grant, self.t.grants)

    def test_restore_observes_exact_title_before_public_projection(self):
        ticket = self._issued_restore()
        self.window_listing(title=b"temporary")
        self.window_listing()
        self.assertNotIn(ticket["window_id"], self.t._restore_records)
        self.assertFalse(self.t._retired)

    def test_native_control_snapshot_title_invalidates_only_own_record(self):
        ticket = self._issued_restore()
        snapshot = self.api._control_snapshot
        self.api._read.return_value = dict(window=dict(id="w-10", title="other"))
        snapshot("w-10", 10)
        self.assertEqual(self.t._restore_records["w-9"], ticket)
        self.api._read.return_value = dict(window=dict(id="w-9", title="other"))
        snapshot("w-9", 9)
        self.assertNotIn("w-9", self.t._restore_records)
        self.assertNotIn("w-9", self.t._retired)

    def test_ordinary_list_retires_on_transient_creation_change(self):
        notify = self.t._listed_owner
        delivered = []
        def observer(row):
            delivered.append(row.copy())
            notify(row)
        with patch.object(self.t, "_listed_owner", side_effect=observer):
            rows = self.window_listing(exact=False, token=b"windows-proc-v1:0:201")
        self.assertEqual(rows, [dict(window_id="w-9", app="demo.exe", title="fixture", pid=100)])
        self.assertEqual([row.get("process_instance") for row in delivered], ["windows-proc-v1:0:201"])
        self.assertEqual(self.b.instance, 200)
        self.revoked()

    def test_ordinary_list_blocks_held_method_after_single_changed_sample(self):
        self.owners((100,8))
        self.window_listing(exact=False, token=b"windows-proc-v1:0:201")
        calls, report = self._held_scroll()
        self.assertFalse(calls or report["recheck_before_retry"])
        self.assertIn("error", report)
        self.api._read.assert_not_called()
        self.revoked()

    def test_ordinary_stable_or_unusable_creation_evidence(self):
        for item in (None, b"", b"missing", b"\xff", b"windows-proc-v1:0:0",
                     b"windows-proc-v1:0:200", b"windows-proc-v1:9999999999999:9000000"):
            with self.subTest(token=item):
                rows = self.window_listing(exact=False, token=item)
                self.assertEqual(set(rows[0]), {"window_id","app","pid","title"})
                self.assertIn(self.grant, self.t.grants)
        self.intact()

    def test_ordinary_creation_on_sibling_does_not_revoke(self):
        self.window_listing(exact=False, token=b"windows-proc-v1:0:201", wid=b"w-42")
        self.intact()

    def test_native_list_evidence_only_after_complete_decode_and_free(self):
        rows = []
        for version in (2,1):
            item = nc._ExactWindow(version=version, size=C.sizeof(nc._ExactWindow),
                                   instance=b"windows-proc-v1:0:201", accessible=True)
            item.window = nc._Window(id=b"w-9", app=b"demo.exe", pid=100, title=b"fixture")
            rows.append(item)
        events = []
        def free(_):
            events.append("free")
            rows[0].instance = b"windows-proc-v1:0:200"
        notify = self.t._listed_owner
        def seen(row):
            events.append("observed")
            notify(row)
        def fetch(handle, app, flag, result):
            C.cast(result, C.POINTER(C.c_void_p))[0] = 145
            return 0
        functions = dict(list_windows_exact=fetch, exact_window_list_count=lambda *_:len(rows),
                         exact_window_list_get=lambda _, index:C.pointer(rows[index]), exact_window_list_free=free)
        with patch.object(nc, "_bind", side_effect=lambda lib, name, *_:functions[name]), \
                patch.object(self.api, "_lib", create=True), patch.object(self.t, "_listed_owner", side_effect=seen):
            with self.assertRaises(ValueError):
                nc.NativeControls.windows(self.api, "demo.exe")
            self.assertEqual(events, ["free"])
            self.assertIn(self.grant, self.t.grants)
            rows.pop()
            rows[0].instance = b"windows-proc-v1:0:201"
            result = nc.NativeControls.windows(self.api, "demo.exe")
            self.assertEqual(set(result[0]), {"window_id","app","pid","title"})
        self.assertEqual(events, ["free", "free", "observed"])
        self.revoked()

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
