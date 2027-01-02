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

    def test_inactive_iconic_from_new_inventory(self):
        with self.programs("minimized", write=True) as (task, app, _, _):
            row, = [r for r in task.inventory(app)["windows"] if r["status"]=="minimized"]
            self.assertNotIn("exact",row)
            self.assertEqual(task.restore_minimized(row["restore"])["delivery"],"not_sent")
            self.assertEqual(task.restore_minimized(row["restore"],mode="background")["after"],"normal")
            self.assertIn(row["window_id"], task.inventory(app)["candidate_ids"])
