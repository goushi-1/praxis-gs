"""Regressions for changes between lookup, final binding and startup."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_desktop_lifecycle as suite
from test_desktop_lifecycle import Application, d, DOC, IMAGE, life


class LifecycleReview(unittest.TestCase):
    def setUp(self):
        self.backend = Application()
        self.task = self.enterContext(d.DesktopTask(write=True, backend=self.backend))
        self.enterContext(patch.object(life, "_launcher", return_value=self.backend.launch))

    def tearDown(self):
        self.backend.activate.assert_not_called()
        self.assertEqual(self.backend.log, [])
        self.assertEqual(self.backend.phases.count("pin"), self.backend.phases.count("unpin"))

    def attach(self, **scope):
        return self.task.attach_running(IMAGE, title="fixture", **scope)

    def launch(self, handoff=None):
        return self.task.launch(IMAGE, title="fixture", authorized=True, handoff=handoff)

    def refuse(self, code, operation, delivery="not_sent"):
        with self.assertRaises(d.TaskError) as exc:
            operation()
        self.assertEqual((exc.exception.code, exc.exception.info["delivery"]), (code, delivery))

    def during_cleanup(self, change, code, handoff=None):
        clean = self.task._invalidate_observations
        pending = [change]

        def changed(*args):
            clean(*args)
            if pending and not args:
                pending.pop()()
        with patch.object(self.task, "_invalidate_observations", side_effect=changed):
            self.refuse(code, lambda:self.launch(handoff))
        self.assertFalse(pending)
        self.assertEqual(self.task.counts["launch_calls"], 0)
        self.assertFalse(self.backend.invocations)
        receipt = self.task.last_launch()
        self.assertEqual((receipt["dispatch_started"], receipt["delivery"]), (False, "not_sent"))

    def test_paused_during_cleanup(self):
        self.backend.empty()
        self.during_cleanup(lambda:setattr(self.task,"paused",True), "permission")
        self.assertTrue(self.task.paused)

    def test_read_only_during_cleanup(self):
        self.backend.empty()
        self.during_cleanup(lambda:setattr(self.task,"write",False), "permission")
        self.assertFalse(self.task.write)

    def test_save_wait_started_during_cleanup(self):
        self.backend.empty()
        self.during_cleanup(lambda:self.task.counts.update(save_pending=1), "permission")
        self.assertEqual(self.task.counts["save_pending"], 1)

    def test_pending_during_cleanup(self):
        self.backend.empty()
        self.during_cleanup(lambda:setattr(self.task,"_unconfirmed_dispatch",True), "permission")
        self.assertTrue(self.task._unconfirmed_dispatch)

    def test_an_unlisted_process_arrives_during_cleanup(self):
        self.backend.empty()
        def appeared():
            self.backend.add(33)
            self.backend.dll.clear()
            self.backend.listed.clear()
            self.backend.states[33]["visible"] = False
        self.during_cleanup(appeared, "window_changed")
        self.assertEqual(self.task.inventory("demo.exe")["status"], "hidden")

    def test_resident_replaced_during_cleanup(self):
        self.backend.empty(hidden=True)
        resident, = self.task.inventory("demo.exe")["apps"]
        self.during_cleanup(lambda:setattr(self.backend,"instance",1111), "window_changed",resident)

    def test_resident_already_visible_during_cleanup(self):
        self.backend.empty(hidden=True)
        resident, = self.task.inventory("demo.exe")["apps"]
        self.during_cleanup(lambda:self.backend.add(9), "unavailable",resident)
        self.assertEqual(self.attach().hwnd, 9)

    def final_binding(self, call, add):
        # Change only inside the late list, not before the initial selection.
        native = self.backend.windows
        seen = []
        def concurrent(*args, **kw):
            if len(seen)+1 == call:
                add()
            rows = native(*args, **kw)
            seen.append([r["window_id"] for r in rows])
            return rows
        self.backend.windows = concurrent
        self.addCleanup(lambda:self.assertIn("w-15", seen[call-1]))

    def test_late_duplicate_in_original_pid_scope(self):
        self.final_binding(2, lambda:self.backend.add(15))
        self.refuse("ambiguous",lambda:self.attach(pid=100))
        self.assertFalse(self.backend.invocations)

    def test_existing_launch_only_attaches_when_still_unique(self):
        self.final_binding(2, lambda:self.backend.add(15))
        self.refuse("ambiguous",self.launch)
        self.assertFalse(self.backend.invocations or self.task.paused)
        self.assertFalse(self.task.last_launch()["window_verified"])

    def test_late_duplicate_on_arrival_pauses_without_replay(self):
        self.backend.empty()
        self.final_binding(6, lambda:self.backend.add(15))
        self.refuse("ambiguous",self.launch,"unknown")
        self.assertEqual(len(self.backend.invocations),1)
        self.assertTrue(self.task.last_launch()["recheck_before_retry"])
        self.task.resume(inspected=True)
        self.assertTrue(self.task.paused)
        self.refuse("permission",self.launch)
        self.assertEqual(len(self.backend.invocations),1)

    def test_late_duplicate_does_not_broaden_explicit_handle(self):
        self.final_binding(2, lambda:self.backend.add(15))
        self.assertEqual(self.attach(window_id="w-9").hwnd,9)

    def test_unrelated_process_does_not_block_pid_scoped_attach(self):
        self.final_binding(2, lambda:self.backend.add(15,pid=500))
        self.assertEqual(self.attach(pid=100).hwnd,9)

    def test_late_tool_window_is_not_a_main_candidate(self):
        def auxiliary():
            self.backend.add(15)
            self.backend.states[15]["tool"] = True
        self.final_binding(2, auxiliary)
        self.assertEqual(self.attach().hwnd,9)

    def test_late_replacement_is_never_selected_in_place_of_original(self):
        def replace():
            self.backend.remove(9)
            self.backend.add(15)
        self.final_binding(2, replace)
        self.refuse("window_changed",self.attach)

    def record(self):
        w = self.attach()
        self.task.allow_foreground(w, actions=["activate"],scope="task",authorized=True)
        return w, w.track_document(DOC, expected="old-1")

    def exclude(self, w, ticket):
        self.backend.remove(9)
        with patch.object(self.backend,"snapshot",wraps=self.backend.snapshot) as read:
            self.refuse("timeout",lambda:ticket.relocate(timeout_ms=350))
            read.assert_not_called()
        self.refuse("permission",ticket.relocate)
        self.refuse("window_changed",w.verify)
        self.assertFalse(self.backend.invocations)

    def native_sibling(self, *, exact, retained=False, global_list=False):
        query = self.task.native.windows if retained else None
        w, ticket = self.record()
        self.backend.add(10)
        if query is None:
            query = self.task.native.windows
        app = None if global_list else "demo.exe"
        start = len(self.backend.calls)
        rows = query(app, exact=exact)
        self.assertEqual(self.backend.calls[start:], [("windows", app)])
        self.assertEqual({(r["window_id"], r["pid"]) for r in rows}, {("w-9", 100), ("w-10", 100)})
        # The caller's copy is mutable. It cannot erase the evidence in a ticket.
        rows[1]["window_id"] = "w-99"
        rows.clear()
        self.exclude(w, ticket)

    def test_native_ordinary_list_excludes_known_view_before_document_read(self):
        self.native_sibling(exact=False)

    def test_native_exact_list_excludes_known_view_before_document_read(self):
        self.native_sibling(exact=True)

    def test_native_bound_method_retained_before_ticket(self):
        self.native_sibling(exact=False, retained=True)

    def test_native_retained_global_exact_query(self):
        self.native_sibling(exact=True, retained=True, global_list=True)

    def test_native_list_notifies_all_live_tickets(self):
        adapter = self.task.native
        w, first = self.record()
        second = w.track_document(DOC, expected="old-1")
        self.backend.add(10)
        adapter.windows("demo.exe", exact=True)
        self.exclude(w, first)
        with patch.object(self.backend, "snapshot", wraps=self.backend.snapshot) as read:
            self.refuse("timeout", lambda:second.relocate(timeout_ms=350))
            read.assert_not_called()
        self.refuse("permission", second.relocate)

    def test_native_filtered_list_can_omit_a_still_existing_original(self):
        w, ticket = self.record()
        ten = self.backend.add(10)
        with patch.object(self.backend, "windows", return_value=[ten]):
            self.task.native.windows("demo.exe")
        self.exclude(w, ticket)

    def test_native_sibling_does_not_hide_real_rebuild_or_transfer_grants(self):
        adapter = self.task.native
        w, ticket = self.record()
        self.backend.add(10)
        adapter.windows("demo.exe")
        self.backend.remove(9)
        self.backend.add(11)
        adapter.windows(None, exact=True)
        with patch.object(self.backend, "snapshot", wraps=self.backend.snapshot) as read:
            fresh = ticket.relocate()
        self.assertEqual([call.args[0] for call in read.call_args_list], [11, 11])
        self.assertEqual(fresh.hwnd, 11)
        self.refuse("permission", lambda:fresh._approved("activate"))
        self.refuse("window_changed", w.verify)
        self.refuse("permission", ticket.relocate)
        self.assertFalse(self.backend.invocations)

    def test_native_unrelated_pid_does_not_exclude_new_handle(self):
        _, ticket = self.record()
        self.backend.add(11, pid=200)
        self.task.native.windows(None, exact=True)
        self.backend.remove(11)
        self.backend.remove(9)
        self.backend.add(11)
        self.assertEqual(ticket.relocate().hwnd, 11)
        self.assertFalse(self.backend.invocations)

    def test_bundled_list_notifies_after_free_and_detaches_at_exit(self):
        from test_desktop_readonly import Lists
        fixture = Lists()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        api = fixture.api
        b = Application()
        b.native = api
        w = d.nc._Window(b"w-10", b"fixture", b"demo.exe", 100, (0, 0, 300, 200), True, False)
        item = d.nc._ExactWindow(2, 96, w, b"windows-proc-v1:0:200", True)
        fixture.feed("windows_exact", "exact_window", [item])
        released = fixture.lib.ad_exact_window_list_free
        observed = []
        class Ticket:
            pid = 100
            def observe(self, ids):
                observed.append((released.call_count, ids))
        with d.DesktopTask(backend=b, write=True) as task:
            native = task.native
            self.assertIs(native, api)
            ticket = Ticket()
            task._document_tracks.add(ticket)
            native.windows("demo.exe")
            b.native.windows(None, exact=True)
            self.assertEqual(observed, [(1, {"w-10"}), (2, {"w-10"})])
            with patch.object(ticket, "observe", side_effect=OSError("observer")):
                with self.assertRaisesRegex(OSError, "observer"):
                    native.windows("demo.exe")
            self.assertEqual(released.call_count, 3)
            item.version = 0
            with self.assertRaisesRegex(ValueError, "incompatible"):
                native.windows("demo.exe")
            self.assertEqual(released.call_count, 4)
        item.version = 2
        api.windows("demo.exe")
        self.assertEqual(released.call_count, 5)
        self.assertEqual(len(observed), 2)
        self.assertFalse(api._window_observers)

    def test_failed_adapter_registration_closes_provider(self):
        class Broken:
            def __enter__(self):
                self.closed = False
            @property
            def native(self):
                raise OSError("cannot attach observer")
            def __exit__(self, *args):
                self.closed = True

        provider = Broken()
        with self.assertRaisesRegex(OSError, "cannot attach observer"):
            with d.DesktopTask(backend=provider):
                self.fail("missing native adapter")
        self.assertTrue(provider.closed)

    def _two_tickets(self, *, path, replacement=False, unavailable=False, reverse=False):
        w, first = self.record()
        alias = self.task.attach_exact(self.task.exact_windows("demo.exe")[0], depth=21)
        self.assertIsNot(w, alias)
        self.assertEqual(w.scope, alias.scope)
        tokens = [first, alias.track_document(DOC, expected="old-1")]
        self.backend.add(10)
        del self.backend.dll[9]  # The original is still present on the OS side.
        seen = []

        def exists(hwnd):
            self.assertEqual(hwnd, 9)
            seen.append(hwnd)
            present = hwnd in self.backend.hosts
            self.backend.remove(hwnd)
            if unavailable:
                raise PermissionError()
            return present

        if path == "callback":
            source = object.__new__(suite.inv._Win32)
            source.callback = getattr(suite.C, "WINFUNCTYPE", suite.C.CFUNCTYPE)(
                suite.C.c_int, suite.C.c_void_p, suite.C.c_ssize_t)
            source.owner_thread = self.backend.owner_thread
            source.enumerate = lambda visit, arg: visit(10, 0)
            invoke = lambda:suite.inv._query(self.task, source.handles, set(), set(), lambda:None)
        else:
            held = self.task.native.windows
            invoke = lambda:held("demo.exe", exact=path == "exact")
        with patch.object(self.backend, "exists", side_effect=exists):
            if unavailable:
                with self.assertRaises(PermissionError):
                    invoke()
            else:
                invoke()
        if replacement:
            self.backend.add(11)
        if reverse:
            tokens.reverse()
        with patch.object(self.backend, "snapshot", wraps=self.backend.snapshot) as read:
            for ticket in tokens:
                if replacement:
                    current = ticket.relocate()
                    self.assertEqual(current.hwnd, 11)
                    self.refuse("permission", lambda:current._approved("activate"))
                else:
                    self.refuse("timeout", lambda:ticket.relocate(timeout_ms=350))
                self.refuse("permission", ticket.relocate)
        self.assertEqual([c.args[0] for c in read.call_args_list], [11]*4 if replacement else [])
        self.assertEqual(seen, [9])
        self.assertFalse(self.backend.invocations)

    def test_same_original_hidden_during_ordinary_list(self):
        self._two_tickets(path="ordinary")

    def test_same_original_across_aliases_in_exact_list(self):
        self._two_tickets(path="exact", reverse=True)

    def test_filtered_visit_two_active_tickets(self):
        self._two_tickets(path="callback")

    def test_two_active_tickets_inconclusive_existence(self):
        self._two_tickets(path="callback", unavailable=True, reverse=True)

    def test_two_active_tickets_and_matching_new_window(self):
        self._two_tickets(path="ordinary", replacement=True)

    def test_failed_probe_preserves_evidence_for_other_originals(self):
        # Both documents share a process. Whichever WeakSet entry runs
        # first fails. The other must still receive the same enumeration.
        _, a = self.record()
        self.backend.add(20, title="other")
        other = self.task.attach_running(IMAGE, title="other")
        b = other.track_document(DOC, expected="old-1")
        self.backend.add(10)
        self.backend.add(21, title="other")
        for hwnd in (9, 20):
            del self.backend.dll[hwnd]
        with patch.object(self.backend, "exists", side_effect=[PermissionError("first"), True]) as probe:
            with self.assertRaisesRegex(PermissionError, "first"):
                self.task.native.windows("demo.exe")
        self.assertCountEqual([c.args[0] for c in probe.call_args_list], [9, 20])
        self.backend.remove(9)
        self.backend.remove(20)
        with patch.object(self.backend, "snapshot", wraps=self.backend.snapshot) as read:
            for ticket in (a, b):
                self.refuse("timeout", lambda:ticket.relocate(timeout_ms=350))
                self.refuse("permission", ticket.relocate)
            read.assert_not_called()

    def _cancelled_list(self, *, callback=False, exact=False, fresh=False, after_error=False):
        # Same document in two originals. The first existence probe can
        # interrupt either one. Never depend on WeakSet traversal order.
        held = self.task.native.windows
        wa, a = self.record()
        self.backend.add(20)
        wb = self.attach(window_id="w-20")
        b = wb.track_document(DOC, expected="old-1")
        self.backend.add(10)
        views = [w.inspect() for w in (wa, wb)]
        for hwnd in (9, 20):
            del self.backend.dll[hwnd]
        if callback:
            source = object.__new__(suite.inv._Win32)
            source.callback = getattr(suite.C, "WINFUNCTYPE", suite.C.CFUNCTYPE)(
                suite.C.c_int, suite.C.c_void_p, suite.C.c_ssize_t)
            source.owner_thread = self.backend.owner_thread
            source.enumerate = lambda visit, arg: visit(10, 0)
            invoke = lambda:suite.inv._query(self.task, source.handles, set(), set(), lambda:None)
        else:
            invoke = lambda:held("demo.exe", exact=exact)
        cancel = KeyboardInterrupt("interrupted")
        failures = [PermissionError(), cancel] if after_error else [cancel]
        with patch.object(self.backend, "exists", side_effect=failures) as probe:
            with self.assertRaises(KeyboardInterrupt) as exc:
                invoke()
        self.assertIs(exc.exception, cancel)
        self.assertEqual(probe.call_count, len(failures))
        expired = [not view._current() for view in views]
        self.backend.remove(9)
        self.backend.remove(20)
        if fresh:
            self.backend.add(11)
        with patch.object(self.backend, "snapshot", wraps=self.backend.snapshot) as read:
            for ticket in (a, b):
                if fresh:
                    current = ticket.relocate()
                    self.assertEqual(current.hwnd, 11)
                    self.refuse("permission", lambda:current._approved("activate"))
                else:
                    self.refuse("timeout", lambda:ticket.relocate(timeout_ms=350))
                self.refuse("permission", ticket.relocate)
        self.assertEqual([c.args[0] for c in read.call_args_list], [11]*4 if fresh else [])
        self.assertEqual(expired, [True, True])
        self.assertFalse(self.backend.invocations)

    def test_two_originals_cancel_during_ordinary_list(self):
        self._cancelled_list()

    def test_two_originals_cancel_during_exact_list(self):
        self._cancelled_list(exact=True, fresh=True)

    def test_filtered_callback_cancel_does_not_lose_remaining_original(self):
        self._cancelled_list(callback=True)

    def test_cancellation_survives_an_earlier_read_error(self):
        self._cancelled_list(after_error=True, fresh=True)

    def test_cancelled_group_does_not_exclude_a_new_window_of_another_process(self):
        # Original 30 is gone before 10 arrives. A list for PID 100 must
        # neither query nor reject 10 as a replacement for PID 222.
        _, a = self.record()
        self.backend.add(30, pid=222)
        w = self.attach(window_id="w-30", pid=222)
        b = w.track_document(DOC, expected="old-1")
        self.backend.remove(30)
        self.backend.add(10)
        del self.backend.dll[9]
        with patch.object(self.backend, "exists", side_effect=KeyboardInterrupt()) as probe:
            with self.assertRaises(KeyboardInterrupt):
                self.task.native.windows("demo.exe")
        probe.assert_called_once_with(9)
        self.backend.remove(9)
        self.backend.remove(10)
        # PID 100 is still running but now owns no agent-visible windows.
        self.backend.listed.pop(100)
        self.backend.add(10, pid=222)
        self.assertEqual(b.relocate().hwnd, 10)
        self.refuse("permission", b.relocate)
        self.refuse("timeout", lambda:a.relocate(timeout_ms=350))

    def test_interruption_does_not_undo_another_originals_completed_check(self):
        _, a = self.record()
        self.backend.add(20)
        b = self.attach(window_id="w-20").track_document(DOC, expected="old-1")
        for hwnd in (9, 20):
            self.backend.remove(hwnd)
        self.backend.add(11)
        tickets = {9:a, 20:b}
        with patch.object(self.backend, "exists", side_effect=[False, KeyboardInterrupt()]) as probe:
            with self.assertRaises(KeyboardInterrupt):
                self.task.native.windows("demo.exe", exact=True)
        first, interrupted = (tickets[c.args[0]] for c in probe.call_args_list)
        with patch.object(self.backend, "snapshot", wraps=self.backend.snapshot) as read:
            self.refuse("timeout", lambda:interrupted.relocate(timeout_ms=350))
            read.assert_not_called()
            current = first.relocate()
            self.assertEqual(current.hwnd, 11)
            self.assertEqual([c.args[0] for c in read.call_args_list], [11, 11])
            self.refuse("permission", lambda:current._approved("activate"))

    def test_two_originals_same_process_have_different_replacements(self):
        _, a = self.record()
        self.backend.add(20, title="other")
        b = self.task.attach_running(IMAGE, title="other").track_document(DOC, expected="old-1")
        self.backend.remove(9)
        self.backend.add(11)
        self.task.native.windows("demo.exe")
        self.backend.remove(20)
        self.backend.add(21, title="other")
        with patch.object(self.backend, "snapshot", wraps=self.backend.snapshot) as read:
            self.assertEqual(a.relocate().hwnd, 11)
            self.assertEqual(b.relocate().hwnd, 21)
        self.assertEqual([c.args[0] for c in read.call_args_list], [11, 11, 21, 21])

    def test_consuming_one_ticket_does_not_detach_the_other(self):
        w, a = self.record()
        b = w.track_document(DOC, expected="old-1")
        self.refuse("unavailable", a.relocate)
        self.backend.add(10)
        self.task.native.windows(None)
        self.exclude(w, b)
        self.refuse("permission", a.relocate)

    def test_close_after_enumeration_needs_one_probe_per_original(self):
        w, a = self.record()
        b = w.track_document(DOC, expected="old-1")
        self.backend.add(10)
        del self.backend.dll[9]
        with patch.object(self.backend, "exists", wraps=self.backend.exists) as probe:
            self.task.native.windows(None, exact=True)
            probe.assert_called_once_with(9)
        self.exclude(w, b)
        self.exclude(w, a)

    def test_same_original_keeps_separate_document_proofs(self):
        w, a = self.record()
        self.backend.values[0] = "second-document"
        b = w.track_document(DOC, expected="second-document")
        self.backend.remove(9)
        self.backend.add(11)
        self.refuse("window_changed", a.relocate)
        self.assertEqual(b.relocate().hwnd, 11)
        for ticket in (a, b):
            self.refuse("permission", ticket.relocate)

    def test_unrelated_pid_then_new_window_same_number_for_two_tickets(self):
        w, a = self.record()
        b = w.track_document(DOC, expected="old-1")
        self.backend.add(11, pid=200)
        with patch.object(self.backend, "exists", side_effect=AssertionError):
            self.task.native.windows(None, exact=True)
        self.backend.remove(11)
        self.backend.remove(9)
        self.backend.add(11)
        for ticket in (b, a):
            self.assertEqual(ticket.relocate().hwnd, 11)
            self.refuse("permission", ticket.relocate)

    def test_sibling_seen_while_reading_marker(self):
        original = self.backend.snapshot
        def concurrent(*args):
            data = original(*args)
            self.backend.add(10)
            return data
        with patch.object(self.backend, "snapshot", side_effect=concurrent):
            self.exclude(*self.record())

    def test_sibling_seen_later_in_census(self):
        w, ticket = self.record()
        self.backend.add(10)
        self.task.inventory(pid=100)
        self.exclude(w, ticket)

    def test_sibling_seen_later_only_in_exact_list(self):
        w, ticket = self.record()
        self.backend.add(10)
        self.task.exact_windows("demo.exe")
        self.exclude(w, ticket)

    def test_sibling_seen_later_in_ordinary_list(self):
        w, ticket = self.record()
        self.backend.add(10)
        self.task.windows("demo.exe")
        self.exclude(w, ticket)

    def test_failed_native_walk_still_excludes_a_known_sibling(self):
        w, ticket = self.record()
        self.backend.add(10)
        del self.backend.dll[10]
        source = object.__new__(suite.inv._Win32)
        source.callback = getattr(suite.C, "WINFUNCTYPE", suite.C.CFUNCTYPE)(
            suite.C.c_int, suite.C.c_void_p, suite.C.c_ssize_t)
        source.owner_thread = self.backend.owner_thread

        def interrupted(visit, arg):
            visit(9, 0)
            visit(10, 0)
            raise TimeoutError("no final list")

        source.enumerate = interrupted
        with patch.object(self.backend,"handles",source.handles):
            self.refuse("timeout", lambda:self.task.inventory("demo.exe"))
        self.backend.add(10)
        self.exclude(w, ticket)

    def test_image_probe_sees_process_replacement_before_tracking(self):
        w = self.attach()
        prior = w.inspect()
        with patch.object(self.backend,"image_identity",return_value=(IMAGE,201)):
            self.refuse("window_changed",lambda:w.track_document(DOC, expected="old-1"))
        self.assertFalse(prior._current())
        self.refuse("window_changed",w.verify)
        self.refuse("window_changed",self.attach)

    def test_image_permission_failure_is_not_a_replacement(self):
        w = self.attach()
        with patch.object(self.backend,"image_identity",side_effect=PermissionError):
            self.refuse("permission",lambda:w.track_document(DOC, expected="old-1"))
        self.assertNotIn("w-9",self.task._retired)
        w.verify()
        self.assertIsNotNone(w.track_document(DOC,expected="old-1"))

    def test_untrusted_path_does_not_revoke_original_owner(self):
        w = self.attach()
        with patch.object(self.backend,"image_identity",return_value=(r"D:\Elsewhere\demo.exe",200)):
            self.refuse("window_changed",self.attach)
        w.verify()
        self.assertEqual(self.attach().scope,w.scope)


    def _filtered_walk(self, *, other_pid=False, interrupted=False, reverse=False, replacement=False):
        w, ticket = self.record()
        self.backend.add(10)
        # A hidden peer has no DLL list row. The OS still visits both HWNDs.
        del self.backend.dll[10]
        source = object.__new__(suite.inv._Win32)
        source.callback = getattr(suite.C, "WINFUNCTYPE", suite.C.CFUNCTYPE)(
            suite.C.c_int, suite.C.c_void_p, suite.C.c_ssize_t)
        source.owner_thread = self.backend.owner_thread
        def enumerate_all(visit, arg):
            for hwnd in ((10,9) if reverse else (9,10)):
                if not visit(hwnd,0):
                    return 0
            if interrupted:
                raise TimeoutError("cancelled after both windows")
            return 1
        source.enumerate = enumerate_all
        def filtered():
            if other_pid:
                return self.task.inventory("demo.exe",pid=1234)
            return self.task.inventory("other.exe")
        with patch.object(self.backend,"handles",source.handles):
            if interrupted:
                self.refuse("timeout",filtered)
            else:
                result=filtered()
                self.assertEqual((result["apps"],result["windows"],result["candidate_ids"]),([],[],[]))
        self.backend.add(10)
        if not replacement:
            self.exclude(w,ticket)
            return
        self.backend.remove(9)
        self.backend.add(11)
        calls = []
        original = self.backend.snapshot
        def sample(hwnd,*args,**kw):
            calls.append(hwnd)
            return original(hwnd,*args,**kw)
        with patch.object(self.backend,"snapshot",side_effect=sample):
            current=ticket.relocate()
        self.assertEqual((current.hwnd,calls),(11,[11,11]))
        self.refuse("permission",lambda:current._approved("activate"))
        self.assertFalse(self.backend.invocations)

    def test_partial_os_walk_unrelated_app_excludes_hidden_peer(self):
        self._filtered_walk()

    def test_partial_os_walk_unrelated_pid_excludes_hidden_peer(self):
        self._filtered_walk(other_pid=True)

    def test_partial_os_walk_filter_does_not_erase_peer_before_timeout(self):
        self._filtered_walk(interrupted=True,reverse=True)

    def test_partial_os_walk_filter_still_allows_new_window(self):
        self._filtered_walk(other_pid=True,reverse=True,replacement=True)

    def test_filtered_sibling_with_missing_existence(self):
        w, ticket = self.record()
        self.backend.add(10)
        del self.backend.dll[9]  # original exists but the native list omitted it
        with patch.object(self.backend,"exists",side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.task.native.windows("demo.exe")
        self.assertNotIn("w-9", self.task._retired)
        self.exclude(w,ticket)

    def test_filtered_list_detects_loss_before_reference_reuse(self):
        w, ticket = self.record()
        self.backend.remove(9)
        self.backend.add(11)
        self.task.native.windows("demo.exe")
        self.assertIn("w-9",self.task._retired)
        self.assertEqual(ticket.relocate().hwnd,11)
        self.refuse("window_changed",w.verify)

    def test_hidden_sibling_seen_only_in_win32_census(self):
        w, ticket = self.record()
        self.backend.add(10)
        del self.backend.dll[10]
        self.backend.states[10]["visible"] = False
        self.task.inventory("demo.exe")
        self.backend.add(10)
        self.exclude(w, ticket)

    def test_directly_bound_sibling_excluded(self):
        w, ticket = self.record()
        self.backend.add(10)
        self.task.window("w-10","demo.exe",100)
        self.exclude(w,ticket)

    def test_sibling_does_not_block_genuinely_new_document_window(self):
        w, ticket = self.record()
        self.backend.add(10)
        self.task.inventory("demo.exe")
        self.backend.remove(9)
        self.backend.add(11)
        # Discovered after destruction, before relocate was requested.
        self.task.inventory("demo.exe")
        new = ticket.relocate()
        self.assertEqual(new.hwnd,11)
        self.refuse("permission",lambda:new._approved("activate"))
        self.refuse("window_changed",w.verify)
        self.refuse("permission",ticket.relocate)
        self.assertFalse(self.backend.invocations)


class LifecycleEvents(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.command = self.folder/"command"
        self.initial = "init 171 1024\ninit 171 768\n"
        self.command.write_text(self.initial, "ascii")

    def test_creation_pairs_in_phase_order(self):
        for stage in ("sibling", "handoff", "rebuild"):
            with self.subTest(stage=stage):
                self.command.write_text(self.initial+self.initial.replace("init",stage), "ascii")
                suite._assert_events(self, self.folder, ["init",stage])

    def test_empty_windowless_log(self):
        self.command.unlink()
        suite._assert_events(self, self.folder, [])

    def test_unexpected_activation_even_if_focus_returns(self):
        (self.folder/"activation").write_text("active\n", "ascii")
        with self.assertRaisesRegex(AssertionError, "activation"):
            suite._assert_events(self, self.folder, ["init"])

    def test_extra_commands_including_same_control(self):
        for more in ("runtime 171 768\n", "runtime 200 0\n", self.initial):
            with self.subTest(extra=more):
                self.command.write_text(self.initial+more, "ascii")
                with self.assertRaises(AssertionError):
                    suite._assert_events(self, self.folder, ["init"])

    def test_wrong_phase_control_or_order(self):
        for change in (self.initial.replace("init","runtime"), self.initial.replace("171","172"),
                       "init 171 768\ninit 171 1024\n", "init 171 1024\n", ""):
            with self.subTest(stream=change):
                self.command.write_text(change, "ascii")
                with self.assertRaises(AssertionError):
                    suite._assert_events(self, self.folder, ["init"])

    def test_missing_rebuild_notifications(self):
        with self.assertRaises(AssertionError):
            suite._assert_events(self, self.folder, ["init","rebuild"])
