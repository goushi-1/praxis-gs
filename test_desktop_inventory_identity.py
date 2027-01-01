"""Inventory identity must survive the gap between locating a window and using it."""
import unittest
from unittest.mock import patch

from test_desktop_inventory import Catalog, d


class InventoryIdentity(unittest.TestCase):
    def setUp(self):
        self.b = Catalog()
        self.task = self.enterContext(d.DesktopTask(write=True, backend=self.b))
        self.record = self.task.inventory("demo.exe")["windows"][0]["exact"]
        self.w = self.task.attach_exact(self.record)
        self.edit = dict(where={"id":"field0","role":"textfield"}, verb="set_value",
                         mode="background", plain=True, expected="old-1", value="new",
                         timeout_ms=600)
        self.addCleanup(self.b.activate.assert_not_called)

    def changed(self, fn):
        with self.assertRaises(d.TaskError) as failed:
            fn()
        self.assertEqual(failed.exception.code, "window_changed")
        return failed.exception.info

    def swap(self):
        self.b.states[9]["class_name"] = "SecondFrame"

    def test_final_check_after_callback(self):
        result = self.changed(lambda: self.w.perform(**self.edit, before_send=self.swap,
                                                    verify=lambda n:n["value"]=="new"))
        self.assertEqual((result["delivery"], self.b.values[0], self.b.log), ("not_sent", "old-1", []))

    def test_interrupted_action_cannot_follow_replaced_class(self):
        self.b.fault = "ignored"
        with self.assertRaises(d.TaskError) as error:
            self.w.perform(**self.edit, expect={"value":"new"})
        self.assertEqual(error.exception.info["delivery"], "acknowledged")
        key = self.task.inspect_interruption()["action_id"]
        self.b.values[0] = "new"
        self.b.fault = None
        for name in ("SecondFrame", "Fixture"):
            self.b.states[9]["class_name"] = name
            with self.assertRaises(d.TaskError):
                self.task.resume_verified(key, inspected=True, control_returned=True)
            self.assertTrue(self.task.paused and self.task.inspect_interruption()["retired"])
        self.assertEqual(len(self.b.log), 1)

    def test_alias_and_unadorned_record_cannot_drop_class(self):
        record = dict(self.record)
        record.pop("inventory_class")
        other = self.task.attach_exact(record, depth=23)
        old = other.inspect()
        self.swap()
        self.changed(other.verify)
        self.b.states[9]["class_name"] = "Fixture"
        self.assertFalse(old._current())
        for fn in (self.w.verify, lambda:self.task.attach_exact(record), other._native_gate):
            self.changed(fn)
        self.assertFalse(self.b.log)

    def test_thread_change_at_reattachment_is_final(self):
        old = self.w.inspect()
        with patch.dict(self.b.hosts, {9:(100,17)}):
            self.changed(lambda:self.task.attach_exact(self.record))
        self.assertFalse(old._current())
        self.changed(lambda:self.task.window("w-9","demo.exe",100))
        self.changed(self.w.verify)

    def test_temporary_class_lookup_failure_does_not_retire(self):
        old = self.w.inspect()
        with patch.object(self.b, "window", side_effect=PermissionError()):
            with self.assertRaises(d.TaskError) as failed:
                self.w.verify()
            self.assertEqual(failed.exception.code, "permission")
        self.assertFalse(old._current())
        self.w.verify()

    def test_sibling_survives_retirement_in_same_application(self):
        b = self.b
        b.rows[201] = b.listed[201] = "demo.exe"
        b.hosts[42] = (201,8)
        b.names[42] = "sibling"
        b.states[42] = b.states[9].copy()
        b.dll[42] = dict(b.dll[9], window_id="w-42", pid=201, title="sibling")
        row = self.task.inventory("demo.exe",pid=201)["windows"][0]["exact"]
        self.swap()
        self.changed(self.w.verify)
        self.task.attach_exact(row)._dispatch_identity()
        self.changed(lambda:self.task.exact_windows("demo.exe"))
        self.assertFalse(b.log)

    def test_inventory_expires_subtree_and_cursor_on_handoff(self):
        for attr, value in (("tick", 777), ("active", 81), ("active", None)):
            with self.subTest(attr=attr, value=value), patch.object(self.b, attr, getattr(self.b,attr)):
                self.w.inspect()
                local = self.w.inspect(subtree={"id":"g0"})
                cursor = local.page({},limit=1)["next_cursor"]
                self.assertTrue(cursor)
                self.task.inventory("demo.exe")
                self.assertTrue(local._current())
                setattr(self.b, attr, value)
                self.task.inventory("demo.exe")
                self.changed(lambda:local.page({},limit=1,cursor=cursor))
                self.assertFalse(local._current() or self.w._subroots or self.w.latest)

    def test_cached_subtree_checks_anchor_even_without_inventory(self):
        self.w.inspect()
        local = self.w.inspect(subtree={"id":"g0"})
        sent = len(self.b.observations)
        self.b.tick += 1
        with self.assertRaises(d.TaskError) as failed:
            self.w.inspect(subtree={"id":"g0"})
        self.assertEqual(failed.exception.code, "input_conflict")
        self.assertFalse(local._current())
        self.assertEqual(len(self.b.observations), sent)

class FirstOwnerEvidence(unittest.TestCase):
    def setUp(self):
        self.b = Catalog()
        self.t = self.enterContext(d.DesktopTask(write=True, backend=self.b))
        self.record = self.t.inventory("demo.exe")["windows"][0]["exact"]
        self.w = self.t.attach_exact(self.record)
        self.alias = self.t.attach_exact(self.record, depth=23)
        self.t.allow_foreground(self.w, actions=["activate"], authorized=True)
        self.grant = ("window", self.w.grant_key("window"), "activate")
        self.old = self.w.inspect()
        self.edit = dict(where={"id":"field0", "role":"textfield"}, verb="set_value",
                         plain=True, expected="old-1", value="new", mode="background")
        self.addCleanup(self.b.activate.assert_not_called)

    def check_revoked(self):
        self.assertFalse(self.old._current())
        self.assertNotIn(self.grant, self.t.grants)
        if self.t.paused:
            self.t.resume(inspected=True)
        for attempt in (self.w.verify, self.alias.verify, lambda: self.t.attach_exact(self.record),
                        lambda: self.t.window("w-9", "demo.exe", 100),
                        lambda: self.alias.perform(**self.edit, expect={"value":"new"})):
            with self.assertRaises(d.TaskError) as err:
                attempt()
            self.assertEqual((err.exception.code, err.exception.info["delivery"]),
                             ("window_changed", "not_sent"))
        self.assertEqual((self.b.log, self.b.values[0]), ([], "old-1"))

    def changed(self, **data):
        snap = self.b.snapshot

        def read(*args):
            state = snap(*args)
            state["window"].update(**data)
            return state

        with patch.object(self.b, "snapshot", side_effect=read), self.assertRaises(d.TaskError) as err:
            self.alias.inspect()
        return err.exception.code

    def test_first_evidence_is_snapshot_pid(self):
        self.assertEqual(self.changed(pid=101), "window_changed")
        self.check_revoked()

    def test_first_evidence_is_snapshot_thread(self):
        self.assertEqual(self.changed(thread_id=91), "window_changed")
        self.check_revoked()

    def test_first_evidence_is_monitor(self):
        thread = 8

        def replace():
            nonlocal thread
            thread = 73

        with patch.object(self.b, "target_thread", side_effect=lambda hwnd: thread, create=True):
            with self.assertRaises(d.TaskError) as err:
                self.w.perform(**self.edit, before_send=replace)
        info = err.exception.info
        self.assertEqual((info["conflict_reason"], info["delivery"]), ("target_thread_changed", "not_sent"))
        self.assertTrue(self.t.paused)
        self.check_revoked()

    def test_missing_monitor_signal(self):
        with patch.object(self.b, "target_thread", return_value=None, create=True), self.assertRaises(d.TaskError):
            with self.alias._watch(False) as guard:
                guard()
        self.t.resume(inspected=True)
        self.alias.verify()
        self.assertIn(self.grant, self.t.grants)

    def test_incomplete_snapshot_cannot_prove_replacement(self):
        for value in (None, False, 0, -1, 2**32):
            self.assertEqual(self.changed(thread_id=value), "unavailable")
        self.assertEqual(self.changed(id="w-42", pid=101), "window_changed")
        self.w.verify()
        self.assertIn(self.grant, self.t.grants)

    def test_missing_instance_evidence_blocks_without_retirement(self):
        for owners, facts in (((100, 0), {}), ((100, 8), {"class_name":None})):
            with patch.object(self.b, "window", return_value=(owners, facts)), self.assertRaises(d.TaskError) as err:
                self.w.verify()
            self.assertEqual(err.exception.code, "unavailable")
        self.t.attach_exact(self.record).verify()
        self.assertIn(self.grant, self.t.grants)
