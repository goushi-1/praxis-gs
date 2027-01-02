"""Window state transitions. A restore candidate is not a usable UIA action source."""
import os
import sys
import unittest
from unittest.mock import patch

import test_desktop_inventory as inventory
import test_desktop_lifecycle as fixtures
from test_desktop_placement import Frames, _windows, d, place


class StateChanges(unittest.TestCase):
    def setUp(self):
        self.b = Frames()
        self.t = self.enterContext(d.DesktopTask(write=True, backend=self.b))
        self.w, = _windows(self.t, "demo.exe")
        self.calls = []
        self.enterContext(patch.object(place, "_prepare_show", self.prepare))
        self.enterContext(patch.object(place, "_prepare", self.maximize))

    def tearDown(self):
        self.b.activate.assert_not_called()
        self.assertFalse(self.b.log)

    def prepare(self, w, op):
        self.assertEqual(w.scope,self.w.scope)
        def send():
            self.calls.append(op)
            self.b.states[9]["minimized"] = op == "minimize"
            self.b.is_normal = True
        return send

    def maximize(self, native, row, op, goal):
        self.assertEqual((row["window_id"],op,goal),("w-9","maximize","maximized"))
        def send():
            self.calls.append(op)
            self.b.is_normal = False
        return send

    def key(self):
        self.b.states[9]["minimized"] = True
        self.b.dll.clear()
        item = self.t.inventory("demo.exe")
        self.assertFalse(item["candidate_ids"])
        row, = item["windows"]
        self.assertNotIn("exact",row)
        self.assertEqual(row["status"],"minimized")
        return row["restore"]

    def reject(self, code, fn, **kw):
        with self.assertRaises(d.TaskError) as err:
            fn(**kw)
        self.assertEqual((err.exception.code, err.exception.info["delivery"]), (code,"not_sent"))
        self.assertFalse(self.calls)

    def test_new_issue_supersedes_unused_record(self):
        old = self.key()
        current = self.key()
        self.reject("window_changed", self.t.restore_minimized, record=old, mode="background")
        self.assertEqual(self.t.restore_minimized(dict(current))["status"], "planned")

    def test_reissued_record_cannot_revive_consumed_copy(self):
        row = self.b.dll[9]
        previous = self.key()
        self.b.dll[9] = row
        self.assertEqual(self.t.restore_minimized(previous, mode="background")["after"], "normal")
        current = self.key()
        self.b.dll[9] = row
        with self.assertRaises(d.TaskError) as err:
            self.t.restore_minimized(dict(previous), mode="background")
        self.assertEqual((err.exception.code, err.exception.info["delivery"]), ("window_changed", "not_sent"))
        self.assertEqual(self.calls, ["restore"])
        self.assertTrue(self.b.states[9]["minimized"])
        self.assertEqual(self.t.restore_minimized(current, mode="background")["after"], "normal")
        self.assertEqual(self.calls, ["restore", "restore"])

    def test_independent_issue_in_another_task(self):
        key = self.key()
        with d.DesktopTask(write=True, backend=self.b) as task:
            issued = task.inventory("demo.exe")["windows"][0]["restore"]
            self.reject("window_changed", task.restore_minimized, record=key, mode="background")
            self.assertEqual(task.restore_minimized(issued)["status"], "planned")

    def test_restore_record_cannot_attach_after_state_change(self):
        row = self.b.dll[9]
        key = self.key()
        self.b.states[9]["minimized"] = False
        self.b.dll[9] = row
        self.reject("window_changed", self.t.attach_exact, record=key)
        valid = self.t.inventory("demo.exe")["windows"][0]["exact"]
        self.assertEqual(self.t.attach_exact(valid).scope, self.w.scope)

    def _other_title_on_saved_adapter(self, exact, *, issue_first):
        row = self.b.dll[9]
        if not issue_first:
            enumerate_windows = self.t.native.windows
        current = self.key()
        if issue_first:
            enumerate_windows = self.t.native.windows
        self.b.dll[9] = dict(row, title="unrelated document")
        seen, = enumerate_windows("demo.exe", exact=exact)
        self.assertEqual(seen["title"], "unrelated document")
        self.b.dll[9] = row
        enumerate_windows("demo.exe", exact=exact)
        self.reject("window_changed", self.t.restore_minimized, record=current, mode="background")
        self.assertNotIn("w-9", self.t._retired)
        fresh = self.key()
        self.b.dll[9] = row
        self.assertEqual(self.t.restore_minimized(fresh, mode="background")["after"], "normal")
        self.assertEqual(self.calls, ["restore"])

    def _surface_issue(self, *, prebound=False, preview=False, peer=False):
        original = self.b.dll[9]
        lookup = self.t.native._surfaces if prebound else None
        ticket = self.key()
        item = dict(pid=100, surface_id="w-9", kind="window", title="transient")
        with patch.object(self.b, "_surfaces", return_value=[item], create=True):
            if prebound:
                report = lookup(100)
            else:
                source = self.w
                if peer:
                    self.b.states[10] = dict(self.b.states[9], minimized=False)
                    self.b.hosts[10] = (100,8)
                    self.b.names[10] = "fixture"
                    source = self.t.window("w-10", "demo.exe", 100, title="fixture")
                report = source.process_surfaces()["items"]
            self.assertEqual(report, [item])
            item["title"] = ticket["title"]
            self.w.process_surfaces()
        self.b.dll[9] = original
        self.reject("window_changed", self.t.restore_minimized, record=ticket,
                    mode="read" if preview else "background")
        self.assertNotIn("w-9", self.t._retired)
        self.assertTrue(self.b.states[9]["minimized"])
        self.b.states.pop(10, None)
        self.b.hosts.pop(10, None)
        self.b.names.pop(10, None)
        fresh = self.key()
        self.b.dll[9] = original
        self.assertEqual(self.t.restore_minimized(fresh, mode="background")["delivery"], "confirmed")
        self.assertEqual(self.calls, ["restore"])

    def test_process_window_title_invalidates_restore_preview(self):
        self._surface_issue(preview=True)

    def test_process_window_title_invalidates_restore_write(self):
        self._surface_issue()

    def test_same_process_peer_also_witnesses_original_title(self):
        self._surface_issue(peer=True)

    def test_surface_method_saved_before_issue(self):
        item = dict(pid=100, surface_id="w-9", kind="window", title="transient")
        with patch.object(self.b, "_surfaces", return_value=[item], create=True):
            self._surface_issue(prebound=True)

    def test_unrelated_surfaces_do_not_invalidate_current_issue(self):
        ticket = self.key()
        rows = [dict(pid=100, surface_id="w-9", kind="window", title=ticket["title"]),
                dict(pid=100, surface_id="w-10", kind="window", title="another"),
                dict(pid=100, surface_id="w-9", kind="menu", title="commands"),
                dict(pid=100, surface_id="m-9", kind="menu", title="commands")]
        with patch.object(self.b, "_surfaces", return_value=rows, create=True):
            self.assertEqual(self.w.process_surfaces()["items"], rows)
        self.assertEqual(self.t.restore_minimized(ticket)["status"], "planned")
        self.assertFalse(self.calls)

    def test_late_error_does_not_erase_seen_caption(self):
        ticket = self.key()
        prior = self.w.verify
        calls = []

        def verify():
            calls.append(1)
            if len(calls) == 2:
                raise PermissionError()
            prior()

        item = dict(pid=100, surface_id="w-9", kind="window", title="transient")
        with patch.object(self.b, "_surfaces", return_value=[item], create=True), \
                patch.object(self.w, "verify", side_effect=verify), self.assertRaises(PermissionError):
            self.w.process_surfaces()
        self.reject("window_changed", self.t.restore_minimized, record=ticket)

    def test_same_title_later_in_one_surface_list_cannot_renew_issue(self):
        ticket = self.key()
        rows = [dict(pid=100, surface_id="w-9", kind=kind, title=title)
                for kind,title in (("sheet","temporary"),("window",ticket["title"]))]
        with patch.object(self.b, "_surfaces", return_value=rows, create=True):
            self.w.process_surfaces()
        self.reject("window_changed", self.t.restore_minimized, record=ticket)

    def test_ordinary_adapter_title_before_returning_to_original_document(self):
        self._other_title_on_saved_adapter(False, issue_first=True)

    def test_exact_adapter_title_before_returning_to_original_document(self):
        self._other_title_on_saved_adapter(True, issue_first=True)

    def test_adapter_bound_before_restore_record_was_issued(self):
        self._other_title_on_saved_adapter(True, issue_first=False)

    def test_unchanged_title_on_same_adapter_preserves_current_record(self):
        row = self.b.dll[9]
        ticket = self.key()
        self.b.dll[9] = row
        for exact in (False, True):
            self.t.native.windows("demo.exe", exact=exact)
        self.assertEqual(self.t.restore_minimized(ticket)["status"], "planned")
        self.assertFalse(self.calls)

    def _filtered_title(self, change):
        row = self.b.dll[9]
        current = self.key()
        self.b.dll[9] = dict(row, title="alternate" if change else row["title"])
        self.assertFalse(self.t.inventory("demo.exe", pid=201)["windows"])
        self.b.dll[9] = row
        if change:
            self.reject("window_changed", self.t.restore_minimized, record=current, mode="background")
        else:
            self.assertEqual(self.t.restore_minimized(current)["status"], "planned")
            self.assertFalse(self.calls)

    def test_filtered_inventory_still_observed_title_change(self):
        self._filtered_title(True)

    def test_filtered_inventory_does_not_expire_an_unchanged_title(self):
        self._filtered_title(False)

    def test_other_window_title_cannot_expire_restore_record(self):
        row = self.b.dll[9]
        ticket = self.key()
        self.b.dll[10] = dict(row, window_id="w-10", title="sibling")
        self.t.native.windows("demo.exe", exact=True)
        self.b.dll[9] = row
        self.assertEqual(self.t.restore_minimized(ticket)["status"], "planned")
        self.assertFalse(self.calls)

    def test_title_veto_in_final_native_gate_expires_issue(self):
        ticket = self.key()
        with patch.dict(self.b.names, {9:"another document"}):
            self.reject("window_changed", self.w._native_gate)
        self.reject("window_changed", self.t.restore_minimized, record=ticket)
        self.assertNotIn(self.w.scope[0], self.t._retired)

    def test_new_title_then_old_title_does_not_restore_record(self):
        row = self.b.dll[9]
        current = self.key()
        for title in ("other", "fixture"):
            self.b.dll[9] = dict(row, title=title)
            self.t.windows("demo.exe")
        self.reject("window_changed", self.t.restore_minimized, record=current)

    def test_reading_normal_invalidates_previous_record(self):
        current = self.key()
        self.b.states[9]["minimized"] = False
        self.w.verify()
        self.b.states[9]["minimized"] = True
        self.reject("window_changed", self.t.restore_minimized, record=current)

    def _omission(self, listing):
        row = self.b.dll[9]
        old = self.w.inspect()
        current = self.key()
        self.assertFalse(listing("demo.exe"))
        self.assertFalse(old._current())
        self.assertNotIn("w-9", self.t._retired)
        self.b.dll[9] = row
        self.assertEqual(self.t.restore_minimized(current, mode="background")["after"], "normal")
        self.assertEqual(self.calls, ["restore"])
        self.w.verify()

    def test_iconic_omission_in_ordinary_list(self):
        self._omission(self.t.windows)

    def test_iconic_omission_in_exact_list(self):
        self._omission(self.t.exact_windows)

    def test_omitted_then_destroyed(self):
        self.key()
        self.assertFalse(self.t.exact_windows("demo.exe"))
        self.assertNotIn("w-9", self.t._retired)
        del self.b.hosts[9]
        self.assertFalse(self.t.windows("demo.exe"))
        self.assertIn("w-9", self.t._retired)
        self.assertNotIn("w-9", self.t._restore_records)

    def test_omitted_and_replaced(self):
        self.key()
        self.b.hosts[9] = (100, 11)
        self.assertFalse(self.t.windows("demo.exe"))
        self.assertIn("w-9", self.t._retired)

    def test_omitted_with_temporarily_unreadable_owner(self):
        current = self.key()
        with patch.object(self.b, "window", side_effect=PermissionError()):
            self.assertFalse(self.t.windows("demo.exe"))
        self.assertNotIn("w-9", self.t._retired)
        self.reject("window_changed", self.t.restore_minimized, record=current)
        fresh = self.key()
        self.assertEqual(self.t.restore_minimized(fresh)["status"], "planned")

    def _iconic_drift(self, op, *, cycle=2, before=False):
        # The nested w.verify sees the contradiction, the next read matches
        # again. Neither equal endpoints nor a successful post can erase it.
        self.b.states[9]["minimized"] = op == "restore"
        read = self.b.window
        title = self.b.window_title
        rounds, samples = [], []
        def facts(hwnd):
            pair, row = read(hwnd)
            if hwnd == 9 and len(rounds) == cycle and not samples:
                samples.append(row["minimized"])
                row["minimized"] = not row["minimized"]
            return pair, row
        def note(hwnd):
            if hwnd == 9 and bool(self.calls) != before:
                rounds.append(hwnd)
            return title(hwnd)
        with patch.object(self.b, "window", facts), patch.object(self.b, "window_title", note):
            with self.assertRaises(d.TaskError) as exc:
                self.w.window_op(op, mode="background")
        self.assertEqual(len(samples), 1)
        self.assertNotIn("w-9", self.t._retired)
        self.assertEqual(exc.exception.info["dispatch_started"], not before)
        self.assertEqual(exc.exception.info["delivery"], "not_sent" if before else "unknown")
        if not before:
            self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)
            with self.assertRaises(d.TaskError):
                self.w.window_op(op, mode="background")
        self.assertEqual(self.calls, [] if before else [op])

    def test_restore_contradiction_prior_to_post(self):
        self._iconic_drift("restore", cycle=1, before=True)

    def test_minimize_rejects_first_sample_rollback(self):
        self._iconic_drift("minimize", cycle=1)

    def test_minimize_rejects_intermediate_rollback(self):
        self._iconic_drift("minimize")

    def test_restore_rejects_intermediate_rollback(self):
        self._iconic_drift("restore")

    def _between_rounds(self, op, old):
        # End of pre-transition round already witnesses target. If an
        # observation then goes back to old, a later success is too late.
        original = self.b.window
        self.b.states[9]["minimized"] = old
        trace = []
        def facts(hwnd):
            pair, row = original(hwnd)
            if self.calls and hwnd == 9:
                row["minimized"] = old if len(trace) in (0, 1, 3) else not old
                trace.append(row["minimized"])
            return pair, row
        with patch.object(self.b, "window", facts):
            with self.assertRaises(d.TaskError) as exc:
                self.w.window_op(op, mode="background")
        self.assertEqual(trace[:4], [old, old, not old, old])
        self.assertEqual(exc.exception.info["delivery"], "unknown")
        self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)
        self.assertEqual(self.calls, [op])
        self.assertNotIn("w-9",self.t._retired)

    def _restoring(self, scenario):
        # IsIconic can clear before the old physical rectangle disappears.
        # Use arbitrary geometry, not a hard-coded Windows sentinel.
        self.b.states[9]["minimized"] = True
        origin = (113, 75, 96, 35)
        target = tuple(self.b.position)
        read, pause, frame = self.b.window, place._Watch.wait, self.b.frame
        rounds, probes, samples = [], [], []
        def wait(watch, seconds):
            rounds.append(len(probes))
            return pause(watch, seconds)

        def facts(hwnd):
            pair, row = read(hwnd)
            if hwnd != 9:
                return pair, row
            rect = origin
            if self.calls:
                if scenario != "stuck" and (rounds or scenario in ("rollback", "drift", "immediate")):
                    rect = target
                if scenario == "rollback" and len(probes) == 1:
                    rect = origin
                if scenario == "drift" and len(probes) == 1:
                    rect = (target[0]+1, *target[1:])
                if scenario == "missing" and rounds:
                    return pair, row
                if not rounds and scenario == "input":
                    self.b.tick += 1
                if not rounds and scenario == "title":
                    self.b.names[9] = "different"
                probes.append(rect)
            row["frame_rect"] = rect
            return pair, row

        def measure(hwnd):
            samples.append((len(rounds), place.time.perf_counter()))
            return frame(hwnd)

        with patch.object(self.b, "window", facts), patch.object(self.b, "frame", measure), \
                patch.object(place._Watch, "wait", wait):
            if scenario in ("late", "immediate"):
                result = self.w.window_op("restore", mode="background")
                self.assertEqual((result["after"], result["delivery"]), ("normal", "confirmed"))
                self.assertGreaterEqual(samples[-1][1]-samples[0][1], .130)
                self.assertEqual(samples[0][0], 1 if scenario == "late" else 0)
                self.assertFalse(self.t.paused)
            else:
                with self.assertRaises(d.TaskError) as caught:
                    self.w.window_op("restore", mode="background", timeout_ms=240)
                error = caught.exception
                self.assertEqual(error.info["delivery"], "unknown")
                self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)
                if scenario == "stuck":
                    self.assertEqual(error.code, "timeout")
                    self.assertFalse(samples)
                if scenario in ("rollback", "drift"):
                    self.assertEqual(error.code, "verification_failed")
                    self.assertEqual(probes[0], target)
                    self.assertNotEqual(probes[1], target)
                self.t.resume(inspected=True)
                self.assertTrue(self.t.paused)
                with self.assertRaises(d.TaskError):
                    self.w.window_op("restore", mode="background")
        self.assertEqual(self.calls, ["restore"])

    def test_restored_flag_before_physical_frame_never_ages_into_a_sample(self):
        self._restoring("late")

    def test_immediate_restored_frame_needs_no_transition_delay(self):
        self._restoring("immediate")

    def test_stale_minimized_frame_exhausts_original_budget(self):
        self._restoring("stuck")

    def test_first_restored_owner_rectangle_cannot_revert(self):
        self._restoring("rollback")

    def test_first_restored_owner_rectangle_cannot_drift(self):
        self._restoring("drift")

    def test_restore_cannot_drop_previously_available_frame_evidence(self):
        self._restoring("missing")

    def test_restore_transition_with_input_conflict(self):
        self._restoring("input")

    def test_restore_transition_with_document_change(self):
        self._restoring("title")

    def test_restore_rejects_early_reverse(self):
        self._between_rounds("restore", True)

    def test_minimize_rejects_early_reverse(self):
        self._between_rounds("minimize", False)

    def _reverse_from_first_owner_read(self, op, rollback):
        old = op == "restore"
        self.b.states[9]["minimized"] = old
        read, wait = self.b.window, place._Watch.wait
        armed, after_sample, contradicted = [], [], []
        def prepare(*args):
            armed.append(True)
            return self.prepare(*args)
        def delay(watch, seconds):
            if self.calls:
                after_sample.append(True)
            return wait(watch, seconds)
        def facts(hwnd):
            pair, row = read(hwnd)
            if (hwnd == 9 and armed and not contradicted and
                    (after_sample if rollback else not self.calls)):
                row["minimized"] = not row["minimized"]
                contradicted.append(row["minimized"])
            return pair, row
        with patch.object(place, "_prepare_show", prepare), patch.object(self.b, "window", facts), \
                patch.object(place._Watch, "wait", delay):
            with self.assertRaises(d.TaskError) as exc:
                self.w.window_op(op, mode="background")
        self.assertEqual(contradicted, [old if rollback else not old])
        self.assertEqual(self.calls, [op] if rollback else [])
        self.assertEqual(exc.exception.info["delivery"], "unknown" if rollback else "not_sent")
        self.assertEqual(exc.exception.info["dispatch_started"], rollback)
        self.assertNotIn("w-9", self.t._retired)
        if rollback:
            self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)
            self.t.resume(inspected=True)
            self.assertTrue(self.t.paused)

    def test_minimize_first_owner_disagrees(self):
        self._reverse_from_first_owner_read("minimize", False)

    def test_restore_first_owner_disagrees(self):
        self._reverse_from_first_owner_read("restore", False)

    def test_minimize_first_owner_reports_rollback(self):
        self._reverse_from_first_owner_read("minimize", True)

    def test_restore_first_owner_reports_rollback(self):
        self._reverse_from_first_owner_read("restore", True)

    def test_move_requires_normal_candidate(self):
        self.b.is_normal = False
        self.reject("unavailable",self.w.window_op,operation="move",x=-300,y=70,mode="background")

    def test_preview_and_apply_once(self):
        self.assertEqual(self.w.window_op("minimize")["route"],"background")
        self.assertFalse(self.calls)
        for result in ("verified","already"):
            self.assertEqual(self.w.window_op("minimize", mode="background")["status"],result)
        self.assertEqual(self.calls,["minimize"])
        self.assertEqual(self.w.window_op("restore",mode="background")["after"],"normal")
        self.assertEqual(self.calls,["minimize","restore"])

    def test_first_observation_after_minimization(self):
        # A new task sees only the independent OS row. Do not infer process loss.
        row = self.b.dll[9]
        self.b.states[9]["minimized"] = True
        self.b.dll.clear()
        with d.DesktopTask(write=True, backend=self.b) as task:
            item = task.inventory("demo.exe")["windows"][0]["restore"]
            self.assertEqual(task.restore_minimized(item)["status"],"planned")
            self.b.dll[9] = row
            result = task.restore_minimized(item,mode="background")
            self.assertEqual(result["delivery"],"confirmed")
            with self.assertRaises(d.TaskError):
                task.restore_minimized(item,mode="background")
            self.assertEqual(self.calls,["restore"])

    def test_other_task_cannot_reuse_record(self):
        key = self.key()
        with d.DesktopTask(write=True,backend=self.b) as task:
            self.reject("window_changed",task.restore_minimized,record=key,mode="background")

    def test_edited_record_is_rejected(self):
        key = self.key()
        for extra in (dict(title="new"), dict(window_id="w-10"), dict(thread_id=77),
                      dict(inventory_class="changed"), dict(pid=200), dict(process_instance="other")):
            with self.subTest(extra=extra):
                self.reject("window_changed",self.t.restore_minimized,record=dict(key,**extra),mode="background")

    def test_no_read_only_write(self):
        key = self.key()
        self.t.write = False
        self.assertEqual(self.t.restore_minimized(key)["delivery"],"not_sent")
        self.reject("permission",self.t.restore_minimized,record=key,mode="background")

    def test_state_changed_since_inventory(self):
        row = self.b.dll[9]
        key = self.key()
        self.b.dll[9] = row
        self.b.states[9]["minimized"] = False
        self.reject("window_changed",self.t.restore_minimized,record=key,mode="background")

    def test_title_replaced_after_binding(self):
        key = self.key()
        self.b.names[9] = "other"
        self.reject("window_changed",self.t.restore_minimized,record=key,mode="background")

    def test_hidden_and_owned_are_not_restore_targets(self):
        self.b.states[9]["minimized"] = True
        self.b.dll.clear()
        for value in (dict(visible=False),dict(enabled=False),dict(cloaked=True),dict(owner_id="w-11"),
                      dict(tool=True),dict(no_activate=True)):
            with self.subTest(state=value), patch.dict(self.b.states[9],value):
                self.assertNotIn("restore",self.t.inventory("demo.exe")["windows"][0])

    def test_ambient_listing_does_not_expose_document(self):
        self.key()
        row, = self.t.inventory()["windows"]
        for name in ("title","restore","exact"):
            self.assertNotIn(name,row)

    def test_foreground_authorization_is_explicit(self):
        self.reject("policy_denied",self.w.window_op,operation="maximize",mode="background")
        self.reject("permission",self.w.window_op,operation="maximize",mode="foreground")
        self.t.allow_foreground(self.w, actions=["maximize"], authorized=True)
        self.reject("policy_denied",self.w.window_op,operation="maximize",mode="foreground")
        self.b.active = 9
        self.reject("policy_denied",self.w.window_op,operation="minimize",mode="background")
        report = self.w.window_op("maximize",mode="foreground")
        self.assertEqual(report["after"],"maximized")
        self.assertEqual(self.calls,["maximize"])

    def test_foreground_grant_revoked_after_preflight(self):
        self.b.active = 9
        self.t.allow_foreground(self.w, actions=["maximize"],authorized=True)
        def bind(*args):
            self.t.grants.clear()
            return self.maximize(*args)
        with patch.object(place,"_prepare",bind):
            self.reject("permission",self.w.window_op,operation="maximize",mode="foreground")

    def test_final_check_sees_handoff(self):
        def bind(w, op):
            self.b.tick += 1
            return self.prepare(w,op)
        with patch.object(place,"_prepare_show",bind):
            self.reject("input_conflict",self.w.window_op,operation="minimize",mode="background")
        self.assertTrue(self.t.paused)

    def test_disabled_last_identity_read_blocks_minimize(self):
        original, title = self.b.window, self.b.window_title
        staging = disabled = False
        def prepare(*args):
            nonlocal staging
            staging = True
            return self.prepare(*args)
        def read(hwnd):
            nonlocal disabled
            if staging:
                disabled = True
            return title(hwnd)
        def facts(hwnd):
            pair, row = original(hwnd)
            if disabled:
                row["enabled"] = False
            return pair, row
        with patch.object(place, "_prepare_show", prepare), patch.object(self.b, "window", facts), \
                patch.object(self.b, "window_title", read):
            self.reject("unavailable", self.w.window_op, operation="minimize", mode="background")
        self.assertTrue(disabled)
        self.assertFalse(self.t.paused or self.t._unconfirmed_dispatch)

    def test_minimized_window_blocked_by_dialog_at_last_identity_read(self):
        record = self.key()
        original, title = self.b.window, self.b.window_title
        after_title = None
        def prepare(*args):
            nonlocal after_title
            after_title = -1
            return self.prepare(*args)
        def read(hwnd):
            nonlocal after_title
            if after_title is not None:
                after_title = 0
            return title(hwnd)
        def facts(hwnd):
            nonlocal after_title
            pair, row = original(hwnd)
            if after_title is not None and after_title >= 0:
                after_title += 1
                if after_title == 2:
                    row["enabled"] = False
            return pair, row
        with patch.object(place, "_prepare_show", prepare), patch.object(self.b, "window", facts), \
                patch.object(self.b, "window_title", read):
            self.reject("unavailable", self.t.restore_minimized, record=record, mode="background")
        self.assertEqual(after_title, 2)
        self.assertNotIn(self.w.scope[0], self.t._retired)

    def test_early_snapshot_with_slow_title_needs_another_state_sample(self):
        title = self.b.window_title
        seen, now = [], [2.0]
        def advance(seconds):
            now[0] += seconds
        def read(hwnd):
            if self.calls:
                seen.append(now[0])
                if len(seen) == 2:
                    advance(.120)
            return title(hwnd)
        with patch.object(self.b, "window_title", read), patch.object(place.time, "sleep", advance), \
                patch.object(place.time, "perf_counter", lambda: now[0]):
            self.assertEqual(self.w.window_op("minimize", mode="background")["delivery"], "confirmed")
        self.assertEqual(self.calls, ["minimize"])
        self.assertAlmostEqual(seen[1] - seen[0], .025)
        self.assertGreaterEqual(seen[-1] - seen[0], .130)

    def test_screen_change_while_sampling_minimized_window(self):
        record = self.key()
        title = self.b.window_title
        prepared = False
        def prepare(*args):
            nonlocal prepared
            prepared = True
            return self.prepare(*args)
        def read(hwnd):
            if prepared:
                self.b.monitors[0]["scale"] = 2.0
            return title(hwnd)
        with patch.object(place, "_prepare_show", prepare), patch.object(self.b, "window_title", read):
            self.reject("window_changed", self.t.restore_minimized, record=record, mode="background")
        self.assertTrue(self.t.paused)

    def _during_sample(self, mode, change):
        # The old state is sampled just before ShowWindowAsync takes effect.
        read = place._read_owner
        self.b.states[9]["minimized"] = mode == "restore"
        snapshots = []
        def sampled(task, source, hwnd, **kw):
            pair, facts = read(task, source, hwnd, **kw)
            if not self.calls or not kw.get("details"):
                return pair, facts
            old = dict(facts)
            snapshots.append(old["minimized"])
            if len(snapshots) == 1:
                self.b.states[9]["minimized"] = mode == "minimize"
                change()
            return pair, old
        with patch.object(place,"_read_owner",sampled), patch.object(
                place,"_prepare_show",return_value=lambda:self.calls.append(mode)):
            result = self.w.window_op(mode,mode="background")
        self.assertEqual((result["delivery"],self.calls),("confirmed",[mode]))
        self.assertEqual(snapshots[0], mode == "restore")
        self.assertGreaterEqual(len(snapshots),3)
        return result

    def test_minimize_completes_during_first_read(self):
        report = self._during_sample("minimize", lambda: self.b.dll.clear())
        self.assertEqual(report["after"], "minimized")

    def test_restore_completes_during_first_read(self):
        report = self._during_sample("restore", lambda: None)
        self.assertEqual(report["after"], "normal")

    def test_transition_cannot_hide_document_change(self):
        with self.assertRaises(d.TaskError) as error:
            self._during_sample("minimize",lambda:self.b.names.update({9:"changed"}))
        self.assertEqual((error.exception.code,error.exception.info["delivery"]), ("window_changed","unknown"))
        self.assertTrue(self.t.paused and self.t._placement_pending)
        self.assertEqual(self.calls,["minimize"])

    def test_transition_cannot_hide_takeover(self):
        with self.assertRaises(d.TaskError) as error:
            self._during_sample("restore",lambda:setattr(self.b,"tick",self.b.tick+1))
        self.assertEqual((error.exception.code,error.exception.info["delivery"]), ("input_conflict","unknown"))
        self.assertTrue(self.t.paused and self.t._placement_pending)
        self.assertEqual(self.calls,["restore"])

    def test_posted_but_not_observed_is_unknown(self):
        with patch.object(place,"_prepare_show",return_value=lambda:self.calls.append("minimize")):
            with self.assertRaises(d.TaskError) as e:
                self.w.window_op("minimize",mode="background",timeout_ms=225)
        self.assertEqual((e.exception.code,e.exception.info["delivery"]),("timeout","unknown"))
        self.t.resume(inspected=True)
        self.assertTrue(self.t.paused)
        with self.assertRaises(d.TaskError):
            self.w.window_op("restore",mode="background")
        self.assertEqual(self.calls,["minimize"])


@unittest.skipUnless(sys.platform=="win32" and os.getenv("GS_DESKTOP_LIVE_TEST")=="1",
                     "requires disposable Win32 windows")
class LiveState(unittest.TestCase):
    fixture = fixtures.LiveLifecycle.fixture
    programs = inventory.LiveInventory.programs

    def test_same_title_pair_minimize_and_restore(self):
        with self.fixture("pair") as (task, exe, _, proc, _):
            a, b = _windows(task,exe.name)
            other = b.placement()["before"]
            docs = [w.inspect().one({"id":"171"})["value"] for w in (a,b)]
            self.assertEqual(set(docs), {"doc-001","doc-002"})
            with patch.object(place,"_prepare_show",wraps=place._prepare_show) as calls:
                self.assertEqual(a.window_op("minimize",mode="background")["after"],"minimized")
                info = task.inventory(exe.name, pid=proc.pid)
                selected, = [r for r in info["windows"] if r["window_id"] == a.scope[0]]
                self.assertEqual(selected["status"],"minimized")
                self.assertNotIn("exact",selected)
                self.assertEqual(info["candidate_ids"],[b.scope[0]])
                result = task.restore_minimized(selected["restore"],mode="background")
                self.assertEqual(result["after"],"normal")
                self.assertEqual(calls.call_count,2)
            self.assertEqual(b.placement()["before"],other)
            self.assertEqual([w.inspect().one({"id":"171"})["value"] for w in (a,b)], docs)

    def test_same_title_restore_is_task_local_and_single_issue(self):
        with self.fixture("pair") as (task, exe, _, proc, _):
            a, b = _windows(task, exe.name)
            peer = b.placement()["before"]
            def issue(t):
                rows = t.inventory(exe.name, pid=proc.pid)["windows"]
                return next(r["restore"] for r in rows if r["window_id"] == a.scope[0])
            with patch.object(place, "_prepare_show", wraps=place._prepare_show) as prepare:
                a.window_op("minimize", mode="background")
                first = issue(task)
                with d.DesktopTask() as other:
                    other_key = issue(other)
                    with self.assertRaises(d.TaskError):
                        other.restore_minimized(first)
                    self.assertEqual(other.restore_minimized(other_key)["status"], "planned")
                self.assertEqual(task.restore_minimized(first, mode="background")["after"], "normal")
                with self.assertRaises(d.TaskError):
                    task.attach_exact(first)
                a.window_op("minimize", mode="background")
                fresh = issue(task)
                with self.assertRaises(d.TaskError) as exc:
                    task.restore_minimized(first, mode="background")
                self.assertEqual(exc.exception.info["delivery"], "not_sent")
                self.assertEqual(prepare.call_count, 3)
                self.assertTrue(task.backend.inventory_source.iconic(a.hwnd))
                self.assertEqual(task.restore_minimized(fresh, mode="background")["after"], "normal")
                self.assertEqual(prepare.call_count, 4)
            self.assertEqual(b.placement()["before"], peer)

    def test_inactive_iconic_from_new_inventory(self):
        with self.programs("minimized", write=True) as (task, app, _, _):
            row, = [r for r in task.inventory(app)["windows"] if r["status"]=="minimized"]
            self.assertNotIn("exact",row)
            self.assertEqual(task.restore_minimized(row["restore"])["delivery"],"not_sent")
            self.assertEqual(task.restore_minimized(row["restore"],mode="background")["after"],"normal")
            self.assertIn(row["window_id"], task.inventory(app)["candidate_ids"])
