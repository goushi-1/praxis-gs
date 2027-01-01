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
