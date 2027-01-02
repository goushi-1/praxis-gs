"""Only original, clean, single-document application fixtures may receive WM_CLOSE."""
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import test_desktop_lifecycle as fixture
from test_desktop_inventory import d

with patch.object(sys, "path", [str(Path(d.__file__).parent), *sys.path]):
    import desktop_close as close


CLEAN = ("example-project", "revision-1", False)



class PinnedProcess(unittest.TestCase):
    """The waitable object, not the optional exit FILETIME, identifies a completed process."""
    def setUp(self):
        self.source = object.__new__(close._Win32)
        self.source.open = Mock(return_value=123)
        self.source.close = Mock()
        self.stamp, self.exit_field = 200, 0

        def times(handle, created, exited, kernel, user):
            self.assertEqual(handle, 123)
            created._obj.value = self.stamp
            exited._obj.value = self.exit_field
            return True

        self.source.times = times
        self.wait = Mock(return_value=258)
        self.enterContext(patch.object(close.C, "WinDLL", create=True))
        self.enterContext(patch.object(close, "_function", return_value=self.wait))
        self.scope = ("w-9", "demo.exe", 100, 200, 8)

    def tearDown(self):
        self.source.open.assert_called_once_with(0x00101000, False, 100)
        self.source.close.assert_called_once_with(123)

    def test_live_handle_ignores_unspecified_exit_time(self):
        self.exit_field = 41
        with close._pin_process(self.source, self.scope) as exited:
            self.assertFalse(exited())
            self.wait.return_value = 0
            self.assertTrue(exited())
        self.assertTrue(all(call.args == (123, 0) for call in self.wait.call_args_list))

    def test_signaled_before_inspection_even_without_exit_time(self):
        self.wait.return_value = 0
        with self.assertRaises(close._ProcessGone):
            with close._pin_process(self.source, self.scope):
                self.fail("do not inspect a document from an exited instance")
        self.wait.assert_called_once_with(123, 0)

    def test_inconclusive_wait_refuses_without_retiring_original(self):
        self.wait.return_value = 0xffffffff
        with self.assertRaises(d.TaskError) as err:
            with close._pin_process(self.source, self.scope):
                self.fail("missing process signal")
        self.assertEqual(err.exception.code, "unavailable")
        self.assertNotIsInstance(err.exception, close._ProcessGone)

    def test_creation_change_survives_later_unavailable_signal(self):
        self.stamp = 201
        self.wait.return_value = 0xffffffff
        with self.assertRaises(close._ProcessGone):
            with close._pin_process(self.source, self.scope):
                self.fail("wrong process")
        self.wait.assert_not_called()


class CleanClose(unittest.TestCase):
    def setUp(self):
        self.b = fixture.Application()
        self.t = self.enterContext(d.DesktopTask(backend=self.b, write=True))
        record = self.t.inventory("demo.exe", pid=100)["windows"][0]["exact"]
        self.w = self.t.attach_exact(record)
        self.calls = []
        self.finished = False
        self.released = 0
        self.enterContext(patch.object(close, "_pin_process", self.pin))
        self.enterContext(patch.object(close, "_prepare_close", return_value=self.invoke))
        self.addCleanup(self.b.activate.assert_not_called)

    @contextmanager
    def pin(self, source, scope):
        self.assertEqual(scope, self.w.scope)
        self.assertIs(source, self.b)
        try:
            yield lambda: self.finished
        finally:
            self.released += 1

    def invoke(self, hwnd):
        self.calls.append(hwnd)
        self.finished = True
        return True

    def request(self, state=lambda: CLEAN, **options):
        return self.w.close_app(**dict(dict(authorized=True, mode="background", document_state=state), **options))

    def reject(self, code, *args, **kwargs):
        with self.assertRaises(d.TaskError) as err:
            self.request(*args, **kwargs)
        self.assertEqual((err.exception.code, err.exception.info["delivery"], self.calls),
                         (code, "not_sent", []))
        self.assertNotIn(CLEAN[0], repr(err.exception.info))
        self.assertNotIn(CLEAN[1], repr(err.exception.info))

    def test_disabled_after_last_title_before_close(self):
        title = self.b.window_title
        changed = []
        probes = []
        def document():
            probes.append(1)
            return CLEAN
        def modal(hwnd):
            if len(probes) == 3 and hwnd == self.w.hwnd:
                changed.append(hwnd)
                self.b.states[hwnd]["enabled"] = False
            return title(hwnd)
        with patch.object(self.b, "window_title", modal):
            self.reject("unavailable", document)
        self.assertEqual(changed, [self.w.hwnd])
        self.assertEqual(self.released, 1)
        self.assertFalse(self.t.paused or self.t._unconfirmed_dispatch)
        self.assertNotIn(self.w.scope[0], self.t._retired)
        self.b.states[self.w.hwnd]["enabled"] = True
        self.assertEqual(self.request()["status"], "exited")
        self.assertEqual(self.calls, [self.w.hwnd])

    def _transient(self, change, mode="background", *, iteration=3):
        original = self.w._dispatch_identity
        seen = []
        def inspect():
            if check_identity.call_count != iteration:
                return original()
            seen.append(change)
            if change == "disabled":
                with patch.dict(self.b.states[9], enabled=False):
                    return original()
            self.b.add(10, pid=200 if change == "other" else 100)
            try:
                if change == "hidden":
                    self.b.dll.pop(10)
                    self.b.states[10]["visible"] = False
                    self.t.inventory("demo.exe")
                return original()
            finally:
                self.b.remove(10)
        with patch.object(self.w, "_dispatch_identity", side_effect=inspect) as check_identity:
            if change == "other":
                self.assertEqual(self.request()["status"], "exited")
                self.assertEqual(self.calls, [9])
            else:
                with self.assertRaises(d.TaskError) as err:
                    self.request(mode=mode)
                self.assertIn(err.exception.code, ("unavailable", "ambiguous", "window_changed"))
                self.assertEqual((err.exception.info["delivery"],err.exception.info["dispatch_started"]),
                                 ("not_sent", False))
                self.assertFalse(self.calls or self.finished or self.t._unconfirmed_dispatch)
                self.assertNotIn("w-9", self.t._retired)
        self.assertEqual(seen, [change])
        self.assertEqual(self.released, 1)
        if change != "other":
            if self.t.paused:
                self.t.resume(inspected=True)
            self.assertEqual(self.request()["status"], "exited")
            self.assertEqual(self.calls, [9])

    def test_last_dispatch_identity_observes_disabled(self):
        self._transient("disabled")

    def test_last_dispatch_identity_observes_sibling(self):
        self._transient("sibling")

    def test_read_preview_observes_disabled(self):
        self._transient("disabled", "read")

    def test_read_preview_observes_sibling(self):
        self._transient("sibling", "read")

    def test_first_nested_identity_cannot_hide_sibling(self):
        self._transient("sibling", iteration=1)

    def test_middle_nested_identity_cannot_hide_disabled(self):
        self._transient("disabled", iteration=2)

    def test_nested_hidden_same_process_window_blocks(self):
        self._transient("hidden")

    def test_identically_named_other_process_not_counted(self):
        self._transient("other")

    def _semantic_query(self, mode, other_pid):
        pid = 200 if other_pid else self.w.scope[2]
        def clean():
            surface = dict(surface_id="w-10", kind="window", pid=pid, title="other")
            if not other_pid:
                self.b.add(10)
            try:
                with patch.object(self.t.backend.native, "_surfaces", return_value=[surface], create=True):
                    seen = (peer if other_pid else self.w).process_surfaces()
                    self.assertEqual(seen["items"][0]["surface_id"], "w-10")
            finally:
                if not other_pid:
                    self.b.remove(10)
            return CLEAN
        if other_pid:
            self.b.add(10, pid=pid)
            peer = self.t.attach_exact(self.t.inventory("demo.exe", pid=pid)["windows"][0]["exact"])
            self.assertEqual(self.request(clean, mode=mode)["status"], "exited")
            self.assertEqual(self.calls, [9])
        else:
            self.reject("ambiguous", clean, mode=mode)
            self.assertFalse(self.finished)

    def test_window_in_nested_surface_query_blocks_close(self):
        self._semantic_query("background", False)

    def test_window_in_nested_surface_query_blocks_preview(self):
        self._semantic_query("read", False)

    def test_window_in_other_pid_surface_query_is_not_a_sibling(self):
        self._semantic_query("background", True)

    def test_menu_and_child_labels_do_not_become_top_level(self):
        def clean():
            rows = [dict(surface_id=key, pid=100, kind=kind) for key,kind in
                    [("menu-3", "menu"), ("w-44", "menu"), ("w-55", "window")]]
            # Neither a menu key nor the supposed child appears in EnumWindows.
            with patch.object(self.b.native, "_surfaces", return_value=rows, create=True):
                self.assertEqual(self.w.process_surfaces()["items"], rows)
            return CLEAN
        # 55 is a live child in this PID but not a top-level window.
        handles = self.b.handles
        def top(*args):
            return {h:pair for h,pair in handles(*args).items() if h != 55}
        with patch.dict(self.b.hosts, {55:(100,8)}), patch.object(self.b, "handles", side_effect=top):
            self.assertEqual(self.request(clean)["status"], "exited")
        self.assertEqual(self.calls, [9])

    def test_unconfirmed_frame_during_surface_query_blocks_close(self):
        def clean():
            with patch.object(self.b.native, "_surfaces", create=True,
                              return_value=[dict(surface_id="w-55", pid=100, kind="window")]):
                self.w.process_surfaces()
            return CLEAN
        self.reject("unavailable", clean)
        self.assertFalse(self.finished)

    def test_caught_surface_owner_failure_does_not_authorize_close(self):
        def clean():
            with patch.object(self.b.native, "_surfaces", create=True,
                              return_value=[dict(surface_id="w-55", pid=100, kind="window")]), \
                    patch.object(self.b, "handles", side_effect=PermissionError()):
                try:
                    self.w.process_surfaces()
                except d.TaskError:
                    pass
            return CLEAN
        self.reject("unavailable", clean)
        self.assertFalse(self.finished)

    def test_previously_held_listing_during_clean_probe(self):
        listing = self.t.native.windows
        def clean():
            self.b.add(10)
            try:
                self.assertEqual(len(listing("demo.exe")), 2)
            finally:
                self.b.remove(10)
            return CLEAN
        self.reject("ambiguous", clean)

    def test_ime_temporarily_visible_in_nested_check(self):
        helper = self.ime()
        def probe():
            with patch.dict(helper, visible=True):
                close._read_owner(self.t, self.b, 17, details=True)
            return CLEAN
        with patch.object(close, "_default_ime", return_value=17):
            self.reject("ambiguous", probe)
            self.assertFalse(self.t._window_checks)
            self.assertEqual(self.request()["status"], "exited")
            self.assertEqual(self.calls, [9])

    def test_observer_cleanup_on_cancellation(self):
        with self.assertRaises(KeyboardInterrupt):
            self.request(Mock(side_effect=KeyboardInterrupt()))
        self.assertEqual((self.calls, self.released), ([], 1))
        self.assertFalse(self.t._window_checks)
        self.assertFalse(self.t._surface_checks)
        self.assertEqual(self.request()["status"], "exited")

    def test_read_only_preview(self):
        self.t.write = False
        row = self.request(mode="read", authorized=False)
        self.assertEqual((row["status"], row["delivery"], self.calls), ("planned", "not_sent", []))
        self.reject("permission")

    def test_authorized_but_dirty(self):
        self.reject("policy_denied", lambda: (*CLEAN[:2], True))

    def test_missing_evidence(self):
        for state in (False, True, "clean", (), ("", "x", False), ("d", "x", 0), (None, None, False)):
            self.reject("unavailable", lambda: state)

    def test_read_failure_is_redacted(self):
        self.reject("unavailable", Mock(side_effect=PermissionError(CLEAN[0])))

    def test_last_probe_becomes_dirty(self):
        self.reject("policy_denied", Mock(side_effect=[CLEAN, CLEAN, (*CLEAN[:2], True)]))
        self.assertEqual(self.released, 1)

    def test_last_probe_switches_revision(self):
        self.reject("window_changed", Mock(side_effect=[CLEAN, CLEAN, ("example-project","2",False)]))

    def test_second_window_refused(self):
        self.b.add(10)
        self.reject("ambiguous")

    def ime(self):
        self.b.add(17)
        self.b.dll.pop(17)
        item = self.b.states[17]
        item.update(class_name="IME", owner_id="w-9", enabled=False, visible=False, nonempty=False)
        return item

    def _nested_ime(self, change, *, mode="background", kind="window", catch=False):
        helper = self.ime()
        calls = []
        seen = []
        stable = change == "stable"
        rows = [dict(pid=100, kind=kind, surface_id="w-17" if kind == "window" else "w-44")]
        handles = self.b.handles

        def listing(*args):
            result = handles(*args)
            seen.append(result.get(17))
            return result

        def document():
            calls.append(1)
            if len(calls) == 2:
                mutation = {"visible":True} if change == "visible" else {}
                if change == "owner":
                    mutation["owner_id"] = "w-10"
                if change == "enabled":
                    mutation["enabled"] = True
                pair = {"thread":(100,9), "pid":(202,8)}.get(change, (100,8))
                with patch.dict(helper, mutation), patch.dict(self.b.hosts, {17:pair}), \
                        patch.object(self.b, "handles", side_effect=listing), \
                        patch.object(self.b, "_surfaces", create=True, return_value=rows):
                    if change == "missing":
                        del self.b.hosts[17]
                    default = 18 if change == "not_default" else 17
                    with patch.object(close, "_default_ime", return_value=default):
                        try:
                            report = self.w.process_surfaces()
                            self.assertEqual(report["items"], rows)
                        except d.TaskError:
                            if not catch:
                                raise
            return CLEAN

        with patch.object(close, "_default_ime", return_value=17):
            if stable:
                result = self.request(document, mode=mode)
                self.assertEqual(result["status"], "exited" if mode == "background" else "planned")
                self.assertEqual(self.calls, [9] if mode == "background" else [])
            else:
                with self.assertRaises(d.TaskError) as caught:
                    self.request(document, mode=mode)
                error = caught.exception.info
                self.assertFalse(error["dispatch_started"])
                self.assertEqual(error["delivery"], "not_sent")
                self.assertFalse(self.calls or self.finished)
        self.assertTrue(seen)
        self.assertFalse(self.t._window_checks or self.t._surface_checks)
        self.assertEqual(self.released, 1)

    def _during_listing(self, source, *, preview=False, kind="replacement", at=2, self_owned=True):
        from contextlib import ExitStack
        from desktop_inventory import _owner_readers

        b, task = self.b, self.t
        self.ime()
        held = task.native.windows
        reads, observed = [], []

        def state():
            reads.append(1)
            if len(reads) != at:
                return CLEAN
            with ExitStack() as restore:
                for mapping in (b.hosts, b.states, b.names, b.dll, b.rows, b.listed):
                    restore.enter_context(patch.dict(mapping))
                if source == "inventory":
                    if kind != "stable":
                        b.remove(17)
                    if kind == "incomplete":
                        restore.enter_context(patch.object(b, "skipped", 1))
                    if kind == "other":
                        b.add(29, pid=200, tid=18)
                    opts = {"pid":200 if kind == "other" else 100}
                    if kind == "all":
                        opts.clear()
                    report = task.inventory("demo.exe", **opts)
                    observed.append((report["complete"], [r["window_id"] for r in report["windows"]]))
                else:
                    if kind != "omitted":
                        b.add(27 if kind == "other" else 17, pid=200, tid=18)
                    if not self_owned:
                        other = restore.enter_context(d.DesktopTask(backend=fixture.Application()))
                        other.backend.add(17, pid=200, tid=18)
                        rows = other.windows("demo.exe")
                    elif source == "task":
                        rows = task.windows("demo.exe")
                    else:
                        rows = held("demo.exe", exact=source == "exact")
                    observed.append([(r["window_id"],r["pid"]) for r in rows if r["pid"] != 100])
            return CLEAN

        mode = "read" if preview else "background"
        with patch.object(close, "_default_ime", return_value=17):
            if self_owned and kind in ("replacement", "absent", "all"):
                with self.assertRaises(d.TaskError) as error:
                    self.request(state, mode=mode)
                self.assertEqual(error.exception.info["delivery"], "not_sent")
                self.assertFalse(error.exception.info["dispatch_started"] or self.calls or self.finished)
            else:
                response = self.request(state, mode=mode)
                self.assertEqual(response["status"], "planned" if preview else "exited")
                self.assertEqual(self.calls, [] if preview else [9])
        if source == "inventory":
            expected = {"stable":["w-9","w-17"], "other":["w-29"]}.get(kind, ["w-9"])
            self.assertEqual(observed, [(kind != "incomplete", expected)])
        else:
            expected = [] if kind == "omitted" else [("w-27" if kind == "other" else "w-17", 200)]
            self.assertEqual(observed, [expected])
        self.assertFalse(task._window_checks or task._surface_checks or _owner_readers.get())
        # A confirmed exit retires its own window. A refused preview or
        # write must not permanently retire either HWND.
        self.assertEqual("w-9" in task._retired, self.finished)
        self.assertNotIn("w-17", task._retired)
        self.assertEqual(self.released, 1)

    def test_other_pid_reuses_helper_in_held_adapter(self):
        self._during_listing("ordinary")

    def test_other_pid_reuses_helper_in_held_adapter_preview(self):
        self._during_listing("ordinary", preview=True)

    def test_other_pid_reuses_helper_in_held_exact(self):
        self._during_listing("exact")

    def test_other_pid_reuses_helper_in_held_exact_preview(self):
        self._during_listing("exact", preview=True)

    def test_other_pid_reuses_helper_in_task_list(self):
        self._during_listing("task", at=1)

    def test_other_pid_reuses_helper_in_task_list_preview(self):
        self._during_listing("task", preview=True, at=3)

    def test_helper_absent_from_full_process_inventory(self):
        self._during_listing("inventory", kind="absent")

    def test_helper_absent_from_full_process_preview(self):
        self._during_listing("inventory", kind="absent", preview=True)

    def test_helper_absent_when_application_filter_covers_all_instances(self):
        self._during_listing("inventory", kind="all", at=3)

    def test_other_pid_inventory_does_not_cover_this_hidden_helper(self):
        self._during_listing("inventory", kind="other")

    def test_abi_omission_is_not_a_complete_hidden_window_census(self):
        self._during_listing("ordinary", kind="omitted")

    def test_incomplete_inventory_does_not_prove_helper_loss(self):
        self._during_listing("inventory", kind="incomplete")

    def test_only_a_different_hwnd_in_another_pid(self):
        self._during_listing("exact", kind="other")

    def test_same_hwnd_reported_in_different_task(self):
        self._during_listing("ordinary", self_owned=False)

    def test_stable_complete_inventory_is_allowed(self):
        self._during_listing("inventory", kind="stable")

    def test_surface_helper_thread_changed_then_restored(self):
        self._nested_ime("thread")

    def test_surface_helper_thread_changed_in_preview(self):
        self._nested_ime("thread", mode="read")

    def test_menu_probe_cannot_hide_helper_thread_change(self):
        self._nested_ime("thread", kind="menu")

    def test_menu_probe_cannot_hide_helper_thread_change_in_preview(self):
        self._nested_ime("thread", kind="menu", mode="read")

    def test_surface_helper_becomes_visible(self):
        self._nested_ime("visible")

    def test_surface_helper_becomes_enabled(self):
        self._nested_ime("enabled", mode="read")

    def test_surface_helper_has_other_owner(self):
        self._nested_ime("owner", kind="menu")

    def test_surface_helper_has_different_pid(self):
        self._nested_ime("pid", kind="menu")

    def test_surface_helper_no_longer_present(self):
        self._nested_ime("missing", kind="menu")

    def test_surface_caught_change_of_default_helper(self):
        self._nested_ime("not_default", catch=True)

    def test_surface_stable_helper_and_menu_preview(self):
        self._nested_ime("stable", mode="read", kind="menu")

    def test_surface_stable_helper_observed(self):
        self._nested_ime("stable")

    def test_ime_owner_conflict_seen_before_a_nested_listing_aborts(self):
        from desktop_inventory import _note_owner, _owner_readers

        self.ime()
        probes = []

        def document():
            probes.append(1)
            if len(probes) == 2:
                def partial(*args):
                    _note_owner(self.t, 17, (100, 9))
                    raise PermissionError()
                with patch.object(self.b, "handles", side_effect=partial):
                    try:
                        self.t.inventory("demo.exe", pid=100)
                    except d.TaskError:
                        pass
            return CLEAN

        with patch.object(close, "_default_ime", return_value=17):
            self.reject("ambiguous", document)
        self.assertFalse(_owner_readers.get())
        self.assertFalse(self.t._retired)
        self.assertEqual(self.released, 1)

    def test_owner_conflict_in_another_task_does_not_revoke_ime_exception(self):
        from desktop_inventory import _note_owner, _owner_readers

        self.ime()
        with d.DesktopTask(backend=fixture.Application()) as other:
            def document():
                _note_owner(other, 17, (100, 9))
                return CLEAN
            with patch.object(close, "_default_ime", return_value=17):
                self.assertEqual(self.request(document)["status"], "exited")
        self.assertEqual(self.calls, [9])
        self.assertFalse(_owner_readers.get())

    def test_only_a_proven_inert_default_ime_is_permitted(self):
        self.ime()
        with patch.object(close, "_default_ime", return_value=17) as default:
            self.assertEqual(self.request()["status"], "exited")
        self.assertEqual(self.calls, [9])
        self.assertEqual([c.args for c in default.call_args_list], [(self.b, 9)]*4)

    def test_ime_class_name_does_not_prove_system_ownership(self):
        self.ime()
        for value in (None, 19):
            with self.subTest(handle=value), patch.object(close, "_default_ime", return_value=value):
                self.reject("ambiguous")

    def test_inert_window_does_not_permit_closing_dirty_document(self):
        self.ime()
        with patch.object(close, "_default_ime", return_value=17):
            self.reject("policy_denied", lambda:(*CLEAN[:2], True))

    def test_default_ime_must_be_inert_and_owned_by_this_main_window(self):
        helper = self.ime()
        for change in (dict(owner_id="w-16"), dict(visible=True), dict(enabled=True),
                       dict(nonempty=True), dict(tool=True), dict(cloaked=None),
                       dict(class_name="dialog")):
            with self.subTest(change=change), patch.dict(helper, change), \
                    patch.object(close, "_default_ime", return_value=17):
                self.reject("ambiguous")

    def test_default_ime_thread_is_checked(self):
        self.ime()
        self.b.hosts[17] = (100,91)
        with patch.object(close, "_default_ime", return_value=17):
            self.reject("ambiguous")

    def test_final_helper_identity_matters_even_when_handle_count_is_unchanged(self):
        self.ime()
        with patch.object(close, "_default_ime", side_effect=[17, 17, 17, 18]):
            self.reject("ambiguous")

    def test_default_ime_cannot_hide_a_third_window(self):
        self.ime()
        self.b.add(19)
        self.b.states[19]["visible"] = False
        with patch.object(close, "_default_ime", return_value=17):
            self.reject("ambiguous")

    def test_disabled_main_at_last_read_is_never_closed(self):
        def read():
            if current.call_count == 3:
                self.b.states[9]["enabled"] = False
            return CLEAN
        current = Mock(side_effect=read)
        self.reject("unavailable", current)

    def test_late_dialog_refused(self):
        def lookup():
            calls.append(1)
            if len(calls) == 3:
                self.b.add(10)
                self.b.states[10]["owner_id"] = "w-9"
            return CLEAN

        calls = []
        self.reject("window_changed", lookup)

    def test_title_change(self):
        def change():
            self.b.names[9] = "replacement"
            return CLEAN
        self.reject("window_changed", change)

    def _last_owner_check(self, pair):
        def document():
            nonlocal count
            count += 1
            if count == 3:
                self.b.handles = Mock(return_value={9:pair})
            return CLEAN
        count = 0
        alias = self.t.attach_exact(self.t.inventory("demo.exe")["windows"][0]["exact"], depth=24)
        self.t.allow_foreground(alias, actions=["activate"], authorized=True)
        self.reject("window_changed", document)
        self.assertFalse(self.t.grants)
        self.t.resume(inspected=True)
        with self.assertRaises(d.TaskError) as retired:
            alias.verify()
        self.assertEqual(retired.exception.code, "window_changed")

    def test_last_owner_change_retires_alias_even_after_recovery(self):
        self._last_owner_check((222, 91))

    def test_last_thread_change_retires_alias_even_after_recovery(self):
        self._last_owner_check((100, 91))

    def test_last_enumeration_sees_thread_change_before_timeout(self):
        src = object.__new__(fixture.inv._Win32)
        src.callback = getattr(fixture.C, "WINFUNCTYPE", fixture.C.CFUNCTYPE)(
            fixture.C.c_int, fixture.C.c_void_p, fixture.C.c_ssize_t)
        src.owner_thread = Mock(return_value=(100, 91))
        def walk(visit, arg):
            visit(9,0)
            raise TimeoutError("incomplete enumeration")
        src.enumerate = walk
        count = 0
        def document():
            nonlocal count
            count += 1
            if count == 3:
                self.b.handles = src.handles
            return CLEAN
        self.reject("timeout", document)
        self.assertIn("w-9", self.t._retired)
        self.assertEqual(self.released, 1)
        with self.assertRaises(d.TaskError):
            self.w.verify()

    def test_last_missing_owner_stops_close_without_replacement_proof(self):
        count = 0
        def document():
            nonlocal count
            count += 1
            if count == 3:
                self.b.handles = Mock(return_value={})
            return CLEAN
        self.reject("window_changed", document)
        self.t.resume(inspected=True)
        self.w.verify()

    def test_process_handle_already_signaled_invalidates_alias(self):
        self.finished = True
        self.reject("window_changed")
        self.t.resume(inspected=True)
        with self.assertRaises(d.TaskError) as retired:
            self.w.verify()
        self.assertEqual(retired.exception.code, "window_changed")


    def test_process_exit_retires_all_former_windows_of_just_that_instance(self):
        self.b.add(12)
        self.b.add(16, pid=222)
        rows = self.t.inventory("demo.exe")["windows"]
        other, separate = (self.t.attach_exact(next(r["exact"] for r in rows if r["window_id"] == wid))
                           for wid in ("w-12", "w-16"))
        self.t.allow_foreground(other, actions=["activate"], authorized=True)
        self.t.allow_foreground(separate, actions=["activate"], authorized=True)
        lost = close._ProcessGone("window_changed", "original handle is signaled")
        with patch.object(close, "_pin_process", side_effect=lost):
            self.reject("window_changed")
        self.assertEqual(len(self.t.grants), 1)
        self.t.resume(inspected=True)
        with self.assertRaises(d.TaskError) as retired:
            other.verify()
        self.assertEqual(retired.exception.code, "window_changed")
        separate.verify()

    def test_no_implicit_close_permission(self):
        self.reject("permission", authorized=False)

    def test_pending_save(self):
        self.t.counts["save_pending"] = 1
        self.reject("permission")

    def test_foreground_not_touched(self):
        self.b.active = 9
        self.reject("policy_denied")

    def test_late_revocation(self):
        def revoke():
            self.t.write = False
            return CLEAN
        self.reject("permission", revoke)

    def test_handoff(self):
        def user():
            self.b.tick += 1
            return CLEAN
        self.reject("input_conflict", user)
        self.assertTrue(self.t.paused)

    def test_timeout_while_inspecting(self):
        def slow():
            time.sleep(.025)
            return CLEAN
        self.reject("timeout", slow, timeout_ms=10)
        self.assertEqual(self.released, 1)

    def test_clean_exit_and_alias_expiry(self):
        alias = self.t.window("w-9", "demo.exe", 100, depth=23)
        view = alias.inspect()
        row = self.request()
        self.assertEqual((row["status"], row["delivery"], self.calls, self.released),
                         ("exited", "acknowledged", [9], 1))
        self.assertFalse(view._current())
        with self.assertRaises(d.TaskError):
            alias.verify()
        self.assertNotIn(CLEAN[0], repr(row))

    def test_unknown_post_stops_every_retry(self):
        def lost(hwnd):
            self.calls.append(hwnd)
            raise TimeoutError()
        with patch.object(close, "_prepare_close", return_value=lost):
            with self.assertRaises(d.TaskError) as err:
                self.request()
        self.assertEqual(err.exception.info["delivery"], "unknown")
        self.t.resume(inspected=True)
        with self.assertRaises(d.TaskError):
            self.request()
        self.assertTrue(self.t.paused)
        self.assertEqual(self.calls, [9])

    def test_message_is_not_an_exit_signal(self):
        def ignored(hwnd):
            self.calls.append(hwnd)
            return True

        with patch.object(close, "_prepare_close", return_value=ignored), self.assertRaises(d.TaskError) as err:
            self.request(timeout_ms=90)
        self.assertEqual((err.exception.code, err.exception.info["delivery"], self.calls),
                         ("timeout", "unknown", [9]))
        self.assertEqual(self.released, 1)
        self.assertTrue(self.t.paused)


@unittest.skipUnless(sys.platform == "win32" and os.getenv("GS_DESKTOP_LIVE_TEST") == "1",
                     "disposable single-window Win32 process")
class NativeClose(unittest.TestCase):
    @contextmanager
    def program(self, ignore):
        compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        # Instrument the self-owned message loop only. The original lifecycle
        # fixture and production window, process and post functions stay intact.
        src = (Path(__file__).parent/"tests/desktop/LifecycleWindows.cs").read_text("utf8")
        anchor = '        if (m==6 &&'
        self.assertEqual(src.count(anchor), 1)
        src = src.replace(anchor, r'''        if (m==16) {
            File.AppendAllText("close-events", "request\n");
            if (!File.Exists("ignore")) File.WriteAllText("done", "1");
            return Z;
        }
''' + anchor)
        with tempfile.TemporaryDirectory(prefix="GS-close-") as tmp:
            folder = Path(tmp)
            exe = folder/("GsClose"+folder.name[9:]+".exe")
            text = folder/"Fixture.cs"
            text.write_text(src, "utf8")
            subprocess.run([compiler, "/nologo", "/target:winexe", "/platform:x64", f"/out:{exe}", text],
                           cwd=folder, timeout=30, check=True)
            (folder/"config").write_text(f"{os.getpid()}\nnormal\n","ascii")
            if ignore:
                (folder/"ignore").touch()
            with patch.dict(os.environ, AGENT_DESKTOP_HOME=str(folder/"state")), d.DesktopTask(write=True) as t:
                proc = subprocess.Popen([exe], cwd=folder)
                try:
                    deadline = time.perf_counter()+6
                    while not (folder/"ready").exists():
                        self.assertLess(time.perf_counter(), deadline)
                        time.sleep(.015)
                    front, tick = t.backend.front(), t.backend.input_tick()
                    row, = [r["exact"] for r in t.inventory(exe.name,pid=proc.pid)["windows"] if "exact" in r]
                    w = t.attach_exact(row)
                    with patch.object(t.backend, "activate", side_effect=AssertionError) as activate:
                        yield w, proc, folder
                        activate.assert_not_called()
                    self.assertEqual((t.backend.front(), t.backend.input_tick()), (front, tick))
                finally:
                    (folder/"done").touch()
                    self.assertEqual(proc.wait(timeout=6), 0)
                    fixture._assert_events(self, folder, ["init"])

    def test_ordinary_close_waits_for_process(self):
        with self.program(False) as (w, proc, folder):
            report = w.close_app(authorized=True, mode="background", document_state=lambda:CLEAN)
            self.assertEqual((report["status"],proc.poll()), ("exited",0))
            self.assertEqual((folder/"close-events").read_text().splitlines(), ["request"])

    def test_dirty_application_is_not_closed(self):
        with self.program(False) as (w, proc, folder):
            with self.assertRaises(d.TaskError) as err:
                w.close_app(authorized=True, mode="background", document_state=lambda:(*CLEAN[:2],True))
            self.assertEqual((err.exception.code,err.exception.info["delivery"]), ("policy_denied","not_sent"))
            self.assertIsNone(proc.poll())
            self.assertFalse((folder/"close-events").exists())

    def test_user_must_resolve_a_veto(self):
        with self.program(True) as (w, proc, folder):
            with self.assertRaises(d.TaskError) as err:
                w.close_app(authorized=True, mode="background", document_state=lambda:CLEAN, timeout_ms=1600)
            self.assertEqual((err.exception.code,err.exception.info["delivery"]), ("timeout","unknown"))
            self.assertIsNone(proc.poll())
            w.task.resume(inspected=True)
            self.assertTrue(w.task.paused)
            with self.assertRaises(d.TaskError):
                w.close_app(authorized=True, mode="background", document_state=lambda:CLEAN)
            self.assertEqual((folder/"close-events").read_text().splitlines(), ["request"])
