"""ActionResult wire evidence and the lifetime of interrupted actions."""
import ctypes as C
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_desktop_receipts import Client, CLEAR, ENTER, FIELD, d
from test_desktop_task import f


APP = "demo.exe"
HAND_BACK = dict(inspected=True, control_returned=True)


def returned(action="press", delivery="delivered_unverified", **extra):
    return dict(action=action, disposition=dict(delivery=delivery, retry="unsafe"),
                steps=[dict(label="Fixture", outcome="succeeded", verified=False)], **extra)


def skipped():
    return dict(action="set-value", disposition=dict(delivery="not_delivered", retry="safe"),
                steps=[dict(label="AlreadyInState", outcome="skipped", verified=True)],
                post_state=dict(role="textfield", enabled=True, offscreen=False, value=""))


class NativeEvidence(unittest.TestCase):
    def test_wire_names_and_positive_delivery_for_every_action(self):
        with d.DesktopTask(write=True, backend=Client()) as task:
            w = task.window("w-9", APP, 100, title="bound")
            for verb in d.KINDS:
                with self.subTest(verb=verb):
                    receipt = d.Receipt(w, "foreground", verb)
                    wire = {"key":"press", "set_value":"set-value", "double_click":"double-click",
                            "right_click":"right-click", "scroll_to":"scroll-to"}.get(verb, verb)
                    self.assertEqual(receipt.native_delivery(returned(wire), None), "acknowledged")
                    self.assertEqual(receipt.native_delivery(returned("other"), None), "unknown")
                    if wire != verb:
                        self.assertEqual(receipt.native_delivery(returned(verb), None), "unknown")

    def assert_blocked(self, task, row):
        self.assertTrue(row["dispatch_started"] and task.paused)
        self.assertFalse(row["can_continue"] or row["retry_safe"])
        self.assertEqual((row["business"], row["persistence"]), ("not_checked", "not_checked"))
        self.assertNotIn("acknowledged", row["order"])
        with self.assertRaises(d.TaskError) as cm:
            task.resume_verified(row["action_id"], **HAND_BACK)
        self.assertEqual(cm.exception.code, "permission")
        self.assertTrue(task.paused)
        self.assertEqual(len(task.backend.log), 1)
        task.backend.activate.assert_not_called()

    def test_an_observed_effect_cannot_supply_delivery_even_during_handoff(self):
        invalid = {
            "diagnostics": {"trace_id":"fixture"}, "legacy_status": {"status":"returned"},
            "unknown": returned(delivery="unknown"), "not_delivered": returned(delivery="not_delivered"),
            "wrong_verb": returned("focus"), "missing_action": dict(returned(), action=None),
            "no_steps": dict(returned(), steps=[]), "malformed": dict(returned(), steps=[False]),
            "partial": dict(returned(), disposition={"delivery":"delivered_verified"}),
            "non_object": None, "conflicting_top": dict(returned(), delivery="confirmed"),
            "bad_nested": dict(returned(), disposition=[]), "failed": dict(returned(), ok=False),
            "wrong_retry": dict(returned(), disposition=dict(delivery="delivered_verified", retry="safe")),
            "not_verified": returned(delivery="delivered_verified"),
            "wrong_step": dict(returned(), steps=skipped()["steps"]),
        }
        for fault in (None, "input"):
            for name, reply in invalid.items():
                b = Client()
                with self.subTest(fault=fault, reply=name), d.DesktopTask(write=True, backend=b) as task:
                    w = task.window("w-9", APP, 100, title="bound")
                    task.allow_foreground(w, actions=["key"], authorized=True)
                    b.active, b.fault = 9, fault
                    send = b.send

                    def dispatch(*args):
                        send(*args)  # The UI reaches the goal even with an unusable receipt.
                        return reply

                    with patch.object(b, "send", dispatch), self.assertRaises(d.TaskError) as cm:
                        w.perform(FIELD, "key", **ENTER)
                    row = cm.exception.info["receipt"]
                    self.assertEqual((row["delivery"], row["effect"]), ("unknown", "verified"))
                    self.assertEqual(row["interaction_conflict"], bool(fault))
                    self.assertTrue(task._unconfirmed_dispatch and b.state)
                    task.resume(inspected=True)
                    self.assert_blocked(task, row)

    def test_callback_cannot_promote_incomplete_native_reply(self):
        b = Client()
        with d.DesktopTask(write=True, backend=b) as task:
            w = task.window("w-9", APP, 100, title="bound")
            check = Mock(return_value=True)
            send = b.send

            def dispatch(*args):
                send(*args)
                return {"trace_id":"fixture"}

            with patch.object(b, "send", dispatch), self.assertRaises(d.TaskError) as cm:
                w.perform(FIELD, "set_value", **dict(CLEAR, expect=None, verify=check))
            check.assert_not_called()
            row = cm.exception.info["receipt"]
            self.assertEqual((row["delivery"], row["effect"]), ("unknown", "unverified"))
            self.assert_blocked(task, row)

    def test_skipped_requires_consistent_native_evidence(self):
        with d.DesktopTask(write=True, backend=Client()) as task:
            w = task.window("w-9", APP, 100, title="bound")
            r = d.Receipt(w, "background", "set_value")
            self.assertEqual(r.native_delivery(skipped(), ""), "not_sent")
            for bad in (dict(skipped(), post_state=None),
                        dict(skipped(), post_state=dict(skipped()["post_state"], value="wrong")),
                        dict(skipped(), steps=[dict(skipped()["steps"][0], verified=1)]),
                        dict(skipped(), steps=returned()["steps"] + skipped()["steps"]),
                        dict(skipped(), disposition=dict(delivery="unknown", retry="safe")),
                        dict(skipped(), status="confirmed")):
                with self.subTest(bad=bad):
                    self.assertEqual(r.native_delivery(bad, ""), "unknown")

    def test_native_element_verification_must_agree_with_requested_value(self):
        with d.DesktopTask(write=True, backend=Client()) as task:
            w = task.window("w-9", APP, 100, title="bound")
            r = d.Receipt(w, "background", "set_value")
            post = skipped()["post_state"]
            result = returned("set-value", "delivered_verified", post_state=post,
                              details=dict(verification_scope="element_value"))
            self.assertEqual(r.native_delivery(result, ""), "acknowledged")
            self.assertEqual(r.native_delivery(result, "another value"), "unknown")
            for invalid in (None, {}, dict(post, states=[{}]), dict(post, enabled=1)):
                with self.subTest(post=invalid):
                    self.assertEqual(r.native_delivery(dict(result, post_state=invalid), ""), "unknown")

    def test_native_skip_during_input_conflict_never_unlocks(self):
        b = Client()
        with d.DesktopTask(write=True, backend=b) as task:
            w = task.window("w-9", APP, 100, title="bound")
            task.allow_foreground(w, actions=["set_value"], authorized=True)
            b.active, b.fault = 9, "input"
            send = b.send

            def dispatch(*args):
                send(*args)
                return skipped()

            with patch.object(b, "send", dispatch), self.assertRaises(d.TaskError) as cm:
                w.perform(FIELD, "set_value", **dict(CLEAR, mode="foreground"))
            row = cm.exception.info["receipt"]
            self.assertEqual((row["code"], row["delivery"], row["effect"]),
                             ("input_conflict", "not_sent", "already"))
            self.assertFalse(task._unconfirmed_dispatch)
            task.resume(inspected=True)
            self.assert_blocked(task, row)

    def test_batch_stops_at_native_skip_and_does_not_resend(self):
        b = Client()
        with d.DesktopTask(write=True, backend=b) as task, tempfile.TemporaryDirectory() as root:
            w = task.window("w-9", APP, 100, title="bound")
            path = Path(root) / "steps.json"
            steps = [dict(id=str(i), where=dict(FIELD, id=f"field{i}"), verb="set_value",
                          old=old, value="", plain=True) for i, old in enumerate(b.values)]
            send = b.send

            def dispatch(*args):
                send(*args)
                return skipped()

            with patch.object(b, "send", dispatch):
                report = f.batch(w, steps, path, apply=True, on_failure="skip")
            self.assertEqual((report["status"], report["writes"], report["delivery"]), ("paused", 0, "not_sent"))
            self.assertEqual(report["checkpoints"], {"0":"done"})
            self.assertEqual(b.values, ["","old-2"])
            self.assert_blocked(task, report["failures"]["0"]["receipt"])
            self.assertEqual(w.inspect().one(FIELD)["value"], "")
            task.resume(inspected=True)
            report = f.batch(w, steps, path, apply=True)
            self.assertEqual((report["status"], report["writes"]), ("complete", 1))
            self.assertEqual([ref[-1] for ref, *_ in b.log], ["1","2"])


class TwoDocuments(Client):
    def __init__(self):
        super().__init__()
        self.threads = {"w-9":8, "w-10":12}
        self.creation = self.instance

    def identity(self, wid, app, pid):
        return wid, app, pid, self.instance, self.threads[wid]

    def windows(self, app, exact=False):
        return [dict(row, accessible=True, process_instance=f"windows-proc-v1:0:{self.creation}")
                for row in super().windows(app) if row["window_id"] in self.threads]


class ReceiptIdentity(unittest.TestCase):
    def setUp(self):
        self.b = TwoDocuments()
        self.t = self.enterContext(d.DesktopTask(write=True, backend=self.b))
        self.doc, other = self.t.exact_windows(APP)
        self.w = self.t.attach_exact(self.doc)
        self.other = self.t.attach_exact(other)
        self.t.allow_foreground(self.w, actions=["key"], authorized=True)
        self.b.active, self.b.fault = 9, "input"

    def tearDown(self):
        self.assertEqual(len(self.b.log), 1)
        self.b.activate.assert_not_called()

    def interrupt(self, *, owner_lost=False):
        with self.assertRaises(d.TaskError) as cm:
            self.w.perform(FIELD, "key", **ENTER)
        row = self.t.inspect_interruption()
        self.assertEqual((cm.exception.code, row["delivery"], self.t.paused),
                         ("input_conflict", "acknowledged", True))
        self.assertEqual(row["effect"], "unverified" if owner_lost else "verified")
        self.aid = row["action_id"]
        if not owner_lost:
            self.old = self.w.inspect()
            self.cursor = self.old.page({}, limit=1)["next_cursor"]
            self.ref = self.old.page(FIELD, fields=["ref_id","observation"])["items"][0]
            self.assertTrue(self.old.one(self.ref))

    def changed(self, fn, *args):
        with self.assertRaises(d.TaskError) as cm:
            fn(*args)
        self.assertEqual(cm.exception.code, "window_changed")

    def terminal(self, *, disappeared=False):
        row = self.t.inspect_interruption()
        self.assertEqual((row["action_id"], row["retired"], row["effect"], row["can_continue"]),
                         (self.aid, True, "unverified", False))
        if hasattr(self, "old"):
            self.assertIsNone(self.w.latest)
            self.assertFalse(self.old._current())
            self.changed(self.old.one, self.ref)
            self.changed(lambda: self.old.page({}, limit=1, cursor=self.cursor))
        self.b.threads["w-9"] = 8
        self.b.instance = self.b.creation = 200
        self.b.on_read = None
        self.b.title = "bound"
        if disappeared:
            self.changed(self.t.attach_exact, self.doc)
        else:
            self.t.attach_exact(self.doc, depth=20).inspect()
        self.t.resume(inspected=True)
        blocked = Mock()
        for attempt in (lambda: self.t.reconcile(self.aid),
                        lambda: self.t.resume_verified(self.aid, **HAND_BACK),
                        lambda: self.t.queue().call("late", self.other, blocked).run(),
                        lambda: self.other.perform(FIELD, "set_value", **CLEAR)):
            with self.assertRaises(d.TaskError):
                attempt()
            self.assertTrue(self.t.paused)
            self.assertEqual(self.t.inspect_interruption()["action_id"], self.aid)
        blocked.assert_not_called()

    def test_thread_change_seen_by_exact_enumeration(self):
        self.interrupt()
        self.b.threads["w-9"] = 99
        self.changed(self.t.exact_windows, APP)
        self.terminal()

    def test_thread_change_seen_by_reattachment(self):
        self.interrupt()
        self.b.threads["w-9"] = 99
        self.changed(self.t.attach_exact, self.doc)
        self.terminal()

    def test_thread_change_seen_by_verify(self):
        self.interrupt()
        self.b.threads["w-9"] = 99
        self.changed(self.w.verify)
        self.terminal()

    def test_process_creation_stamp_replaced(self):
        self.interrupt()
        self.b.creation += 1
        self.changed(self.t.exact_windows, APP)
        self.terminal()

    def test_matching_native_and_list_stamps_cannot_replace_original_process(self):
        self.interrupt()
        self.b.creation = self.b.instance = 201
        self.changed(self.t.exact_windows, APP)
        self.terminal()

    def test_disappearance_then_reused_handle(self):
        self.interrupt()
        del self.b.threads["w-9"]
        self.assertEqual([r["window_id"] for r in self.t.exact_windows(APP)], ["w-10"])
        self.terminal(disappeared=True)

    def test_same_title_wrong_snapshot_owner_on_an_alias(self):
        self.interrupt()
        self.b.on_read = lambda snap: snap["window"].update(id="w-10")
        self.changed(self.t.attach_exact(self.doc, depth=20).inspect)
        self.terminal()

    def test_wrong_snapshot_pid_during_explicit_review(self):
        self.interrupt()
        self.b.on_read = lambda snap: snap["window"].update(pid=101)
        self.assertTrue(self.t.reconcile(self.aid)["retired"])
        self.terminal()

    def test_snapshot_thread_mismatch_even_with_incomplete_tree(self):
        self.interrupt()
        def corrupt(snap):
            snap["window"]["thread_id"] = 99
            snap.pop("tree")
        self.b.on_read = corrupt
        self.changed(self.w.inspect)
        self.terminal()

    def test_owner_change_during_automatic_review(self):
        self.b.on_read = lambda snap: snap.update(app="different.exe")
        self.interrupt(owner_lost=True)
        self.terminal()

    def test_document_change_during_handback(self):
        self.interrupt()
        self.b.title = "other document"
        with self.assertRaises(d.TaskError):
            self.t.resume_verified(self.aid, **HAND_BACK)
        self.terminal()

    def legal_handback(self):
        self.assertFalse(self.t.inspect_interruption()["retired"])
        self.assertTrue(self.t.paused)
        again = self.t.resume_verified(self.aid, **HAND_BACK)
        self.assertEqual((again["effect"], again["can_continue"], self.t.paused), ("verified", True, False))
        self.assertIsNone(self.t.inspect_interruption())

    def test_unrelated_instance_does_not_retire_original_even_in_review(self):
        self.interrupt()
        self.b.threads["w-10"] = 99
        self.changed(self.t.exact_windows, APP)
        self.assertEqual(self.t.inspect_interruption()["effect"], "verified")
        again = self.t.reconcile(self.aid)
        self.assertEqual((again["retired"], again["review_error"]), (False, "window_changed"))
        self.b.threads["w-10"] = 12
        self.legal_handback()

    def test_temporary_observation_failure_is_not_confirmed_replacement(self):
        self.interrupt()
        with patch.object(self.b, "windows", side_effect=TimeoutError()):
            with self.assertRaises(d.TaskError):
                self.t.exact_windows(APP)
        self.assertFalse(self.old._current())
        with patch.object(self.b, "identity", side_effect=PermissionError()):
            with self.assertRaises(PermissionError):
                self.w.verify()
        self.b.on_read = lambda snap: snap["window"].update(id=None)
        with self.assertRaises(d.TaskError) as cm:
            self.w.inspect()
        self.assertEqual(cm.exception.code, "unavailable")
        self.b.on_read = None
        self.legal_handback()

    def test_stable_original_can_be_reconfirmed(self):
        self.interrupt()
        self.legal_handback()


@unittest.skipUnless(sys.platform == "win32" and os.getenv("GS_DESKTOP_LIVE_TEST") == "1",
                     "opt in to the temporary Win32 pair")
class NativeReceipts(unittest.TestCase):
    def exercise(self, *, race):
        from test_desktop_readonly_review import ExactTitleWindows
        with ExactTitleWindows.pair(self) as (task, root, proc, _, pair, a, b, _, finish):
            w = task.attach_exact(pair[a])
            other = task.attach_exact(pair[b])
            u = C.WinDLL("user32", winmode=0x800)
            u.CheckDlgButton.argtypes = [C.c_void_p, C.c_int, C.c_uint]
            u.IsDlgButtonChecked.argtypes = [C.c_void_p, C.c_int]
            u.GetWindowThreadProcessId.argtypes = [C.c_void_p, C.POINTER(C.c_uint32)]
            u.GetWindowThreadProcessId.restype = C.c_uint32
            send = task.backend.send
            replies = []

            def deliver(scope, ref, action, headed):
                self.assertEqual((scope, action.kind, headed), (w.scope, d.KINDS["check"], False))
                self.assertIsNone(proc.poll())
                self.assertNotEqual(w.hwnd, other.hwnd)
                pid = C.c_uint32()
                thread = u.GetWindowThreadProcessId(w.hwnd, C.byref(pid))
                self.assertEqual((pid.value, thread), (proc.pid, pair[a]["thread_id"]))
                self.assertEqual(u.IsDlgButtonChecked(w.hwnd, 102), 0)
                if race:
                    # BM_SETCHECK on this fixture only, between preflight and
                    # DLL entry. The application receives no click notification.
                    self.assertTrue(u.CheckDlgButton(w.hwnd, 102, 1))
                native = send(scope, ref, action, headed)
                replies.append(native)
                return native

            with patch.object(task.backend, "send", side_effect=deliver) as spy:
                row = w.perform(dict(role="checkbox", id="102", name="Preview"), "check",
                                mode="background", expect={"states":["checked"]})["receipt"]
                self.assertEqual((spy.call_count, len(replies)), (1, 1))
                self.assertEqual(u.IsDlgButtonChecked(w.hwnd, 102), 1)
                self.assertEqual(u.IsDlgButtonChecked(other.hwnd, 102), 0)
                self.assertTrue(row["dispatch_started"])
                with self.assertRaises(d.TaskError):
                    task.resume_verified(row["action_id"], **HAND_BACK)
                self.assertEqual(spy.call_count, 1)
            finish()  # Also asserts neither fixture window was activated.
            events = [p.read_text().splitlines() if p.exists() else [] for p in (root/"A.events", root/"B.events")]
            raw, = replies
            step, = raw["steps"]
            self.assertEqual(raw["action"], "check")
            self.assertIs(step["verified"], True)
            self.assertEqual(raw["disposition"]["delivery"], "not_delivered" if race else "delivered_verified")
            self.assertEqual((step["label"], step["outcome"]), ("AlreadyInState","skipped") if race
                             else ("Win32.CheckNotification","succeeded"))
            self.assertEqual(events, [[], []] if race else [["102/A-Preview/1/2/2"], []])
            self.assertEqual((row["delivery"], row["effect"], task.paused, row["can_continue"]),
                             ("not_sent", "already", True, False) if race else ("confirmed","verified",False,True))

    def test_checkbox_delivered_once(self):
        self.exercise(race=False)

    def test_checkbox_already_satisfied_at_native_entry(self):
        self.exercise(race=True)
