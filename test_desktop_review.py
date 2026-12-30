"""Regressions for delayed saves, paused queues and exact JSON save evidence."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from test_desktop_task import d, f
from test_desktop_evidence import Writer, save


class LoggedWriter(Writer):
    def __init__(self):
        super().__init__()
        self.dispatches = []

    def send(self, scope, *args):
        self.dispatches.append(scope[0])
        return super().send(scope, *args)


class Fixture(unittest.TestCase):
    def setUp(self):
        self.backend = LoggedWriter()
        self.task = self.enterContext(d.DesktopTask(write=True, backend=self.backend))
        self.a, self.b, self.c = (self.task.window(f"w-{n}", "demo.exe", 100) for n in (9, 11, 12))
        self.q = dict(role="textfield", id="field0", name="Name")
        self.other = dict(self.q, id="field1")
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "document.json"

    def write_other(self, w, old="old-2"):
        return w.replace_text(self.other, old, "C", mode="background", local=False)


class SaveDeadlines(Fixture):
    def queue(self, timeout=180):
        self.path.write_text("old-1", encoding="utf8")
        jobs = self.task.queue()
        jobs.edit_saved("A", self.a, self.q, "old-1", "new",
                        save.SavedFile(self.path, timeout_ms=timeout))
        return jobs

    def stopped(self, jobs, completed):
        with self.assertRaises(d.TaskError) as caught:
            jobs.run()
        info = caught.exception.info
        self.assertEqual(self.backend.dispatches.count("w-12"), 0, info)
        self.assertEqual(self.backend.dispatches.count("w-9"), 1)
        self.assertEqual(info["step"], "A")
        self.assertEqual(info["code"], "save_unconfirmed")
        self.assertEqual(info["cause"], "timeout")
        self.assertEqual(info["completed"], completed)
        self.assertIn("A", info["unconfirmed_saves"])
        self.assertTrue(info["recheck_before_retry"] and self.task.paused)
        return info

    def slow_wait(self, satisfied):
        jobs = self.queue()
        original = self.backend.snapshot
        def snapshot(hwnd, *args):
            if hwnd == self.b.hwnd:
                time.sleep(.260)
            return original(hwnd, *args)
        self.backend.snapshot = snapshot
        jobs.wait("B", self.b, self.q, lambda _: satisfied, timeout_ms=1600)
        jobs.call("C", self.c, self.write_other)
        self.stopped(jobs, ["B"] if satisfied else [])

    def test_slow_wait_false_blocks_actual_write(self):
        self.slow_wait(False)

    def test_slow_wait_true_blocks_actual_write(self):
        self.slow_wait(True)

    def test_slow_pending_poll_blocks_actual_write(self):
        jobs = self.queue()
        second = self.path.with_name("second.txt")
        second.write_text("old-2", encoding="utf8")
        original = save.SavedFile.sample
        polled = []
        def sample(probe, window, ms):
            if window is self.b:
                polled.append(window.hwnd)
                time.sleep(.260)
            return original(probe, window, ms)
        jobs.edit_saved("B", self.b, self.other, "old-2", "B", save.SavedFile(second, timeout_ms=1600))
        jobs.call("C", self.c, lambda w: self.write_other(w, "B"))
        with patch.object(save.SavedFile, "sample", sample):
            info = self.stopped(jobs, [])
        self.assertEqual(polled, [11])
        self.assertEqual(set(info["unconfirmed_saves"]), {"A", "B"})
        self.assertEqual(self.backend.dispatches, ["w-9", "w-11"])

    def test_deadline_during_callback_identity_check(self):
        jobs = self.queue()
        jobs.call("C", self.c, self.write_other)
        original = self.c.verify
        def verify():
            time.sleep(.260)
            original()
        with patch.object(self.c, "verify", verify):
            self.stopped(jobs, [])

    def test_other_window_can_write_before_deadline(self):
        jobs = self.queue(1600)
        def send(w):
            self.assertEqual(self.task.counts["save_pending"], 1)
            result = self.write_other(w)
            self.path.write_text("new", encoding="utf8")
            return result
        jobs.call("C", self.c, send)
        results = jobs.run()
        self.assertEqual(results["C"]["status"], "verified")
        self.assertEqual(results["A"]["status"], "saved")
        self.assertEqual(self.backend.dispatches, ["w-9", "w-12"])
        self.assertFalse(self.task.paused)


class BatchQueue(Fixture):
    def run_batch(self, plan, **options):
        jobs = self.task.queue()
        jobs.call("batch", self.a, lambda w: f.batch(w, plan, self.path, apply=True, **options))
        jobs.call("later", self.a, self.write_other)
        return jobs.run()

    def paused(self, plan, writes, **options):
        try:
            self.run_batch(plan, **options)
        except d.TaskError as error:
            info = error.info
        else:
            self.fail(f"queue continued after incomplete batch, writes={len(self.backend.log)}")
        self.assertEqual(len(self.backend.log), writes)
        self.assertEqual(self.backend.values[1], "old-2")
        self.assertEqual(info["step"], "batch")
        self.assertEqual(info["completed"], [])
        self.assertEqual(info["batch"]["writes"], writes)
        self.assertEqual(info["batch"]["status"], "paused")
        self.assertEqual(info["batch"]["items"], [dict(id="1", status="verified")] if writes else [])
        return info

    def test_first_step_missing_blocks_followup(self):
        plan = f.renames([({"id":"absent"}, "old", "new")])
        info = self.paused(plan, 0, on_failure="pause")
        self.assertEqual(info["batch"]["failures"]["1"]["code"], "missing")
        self.assertEqual(info["delivery"], "not_sent")
        self.assertTrue(self.task.paused)

    def test_partial_failure_preserves_done_and_resume(self):
        plan = f.renames([(self.q, "old-1", "new"), ({"id":"missing"}, "old-2", "two")])
        info = self.paused(plan, 1, on_failure="pause")
        self.assertEqual(info["code"], "batch_paused")
        self.assertEqual(info["batch"]["failures"]["2"]["code"], "missing")
        self.assertTrue(self.task.paused)
        self.assertEqual(json.loads(self.path.read_bytes())["steps"], {d.digest("1"):"done"})
        self.task.resume(inspected=True)
        original = self.backend.snapshot
        def restored(*args):
            view = original(*args)
            view["tree"]["children"][1]["children"][1]["native_id"]["value"] = "missing"
            return view
        self.backend.snapshot = restored
        resumed = f.batch(self.a, plan, self.path, apply=True)
        self.assertEqual((resumed["status"], resumed["writes"]), ("complete", 1))
        self.assertEqual(self.backend.values, ["new", "two"])
        self.assertEqual(len(self.backend.log), 2)

    def test_success_allows_followup(self):
        result = self.run_batch(f.renames([(self.q,"old-1","new")]))
        self.assertEqual(result["batch"]["status"], "complete")
        self.assertEqual(result["later"]["status"], "verified")
        self.assertEqual(len(self.backend.log), 2)

    def test_limit_is_incomplete_but_not_a_failure(self):
        plan = f.renames([(self.q,"old-1","new"),(self.other,"old-2","two")])
        info = self.paused(plan, 1, limit=1)
        self.assertEqual(info["code"], "batch_limit")
        self.assertFalse(info["batch"]["failures"] or self.task.paused)
        resumed = f.batch(self.a, plan, self.path, apply=True)
        self.assertEqual((resumed["status"], resumed["writes"]), ("complete",1))
        self.assertEqual(len(self.backend.log), 2)

    def test_exact_limit_on_last_item_is_success(self):
        self.assertEqual(self.run_batch(f.renames([(self.q,"old-1","new")]),limit=1)["later"]["status"],
                         "verified")

    def test_skipped_failure_is_not_a_limit(self):
        plan = f.renames([(self.q,"old-1","new"),({"id":"absent"},"a","b")])
        info = self.paused(plan, 1, on_failure="skip")
        self.assertEqual(info["code"], "batch_paused")
        self.assertTrue(self.task.paused)

    def test_final_validation_blocks_followup_without_step_failures(self):
        plan = f.renames([(self.q,"old-1","new")])
        original = self.backend.snapshot
        def changed(*args):
            view = original(*args)
            if self.backend.log and self.backend.values[0] == "new":
                self.backend.values[0] = "external"
            return view
        self.backend.snapshot = changed
        info = self.paused(plan, 1)
        self.assertEqual(info["code"], "batch_paused")
        self.assertEqual(info["batch"]["invalid"], ["1"])
        self.assertFalse(info["batch"]["failures"])
        self.assertTrue(self.task.paused)

    def test_uncertain_batch_retains_pending_checkpoint_and_does_not_replay(self):
        self.backend.fault = "timeout"
        plan = f.renames([(self.q,"old-1","new")])
        with self.assertRaises(d.TaskError) as caught:
            self.run_batch(plan)
        info = caught.exception.info
        self.assertEqual(info["delivery"], "unknown")
        self.assertEqual(info["batch"]["failures"]["1"]["code"], "unknown")
        self.assertTrue(self.task.paused)
        self.assertEqual(json.loads(self.path.read_bytes())["steps"], {d.digest("1"):"pending"})
        self.task.resume(inspected=True)
        self.backend.fault = None
        self.assertEqual(f.batch(self.a, plan, self.path, apply=True)["status"], "paused")
        self.assertEqual(self.backend.dispatches, ["w-9"])

    def test_plain_dictionary_is_application_data(self):
        data = dict(status="paused", pause_reason="failure", items=[], failures={"1":{"code":"missing"}}, invalid=[], writes=0)
        jobs = self.task.queue()
        jobs.call("data",self.a,lambda w:data)
        jobs.call("write",self.a,self.write_other)
        self.assertEqual(jobs.run(), {"data":data,"write":{"status":"verified","mode":"background",
                                                         "delivery":"confirmed"}})


class ExactJSON(Fixture):
    def edit(self, before, after):
        self.path.write_text('{"a":"old-1","v":'+before+'}', encoding="utf8")
        def commit():
            self.path.write_text('{\n  "v": '+after+', "a": "new"\n}', encoding="utf8")
        self.backend.on_send = commit
        return self.a.replace_text(self.q,"old-1","new",mode="background",
                                   save=save.SavedFile(self.path, ("a",)),timeout_ms=1500)

    def rejected(self, before, after):
        with self.assertRaises(d.TaskError) as caught:
            self.edit(before,after)
        self.assertEqual(caught.exception.code, "save_unconfirmed")
        self.assertTrue(caught.exception.info["recheck_before_retry"] and self.task.paused)
        self.assertEqual(self.backend.dispatches, ["w-9"])
        self.assertEqual(self.task.counts["save_confirmed"],0)

    def test_neighboring_large_decimals(self):
        self.rejected("9007199254740992.0", "9007199254740993.0")

    def test_high_precision_fraction(self):
        self.rejected("1.0000000000000001", "1.0")

    def test_nested_long_fraction(self):
        self.rejected('[{"x":1.1234567890123456789012345678901}]',
                      '[{"x":1.1234567890123456789012345678902}]')

    def test_large_integer(self):
        self.rejected("9"*80,"9"*79+"8")

    def test_decimal(self):
        self.rejected("10.25","10.26")

    def test_underflow(self):
        self.rejected("1e-440","0.0")

    def test_number_is_not_a_string(self):
        self.rejected('1.0','"1.0"')

    def test_number_is_not_boolean(self):
        self.rejected("true","1")

    def test_object_is_not_array(self):
        self.rejected('{"v":1}', '[["v",1]]')

    def test_formatting_and_member_order_are_ignored(self):
        data='{"x":[true, null, 9007199254740993.0], "y":1.0000000000000001}'
        actual='{"y":1.0000000000000001,"x":[true,null,9007199254740993.0]}'
        self.assertEqual(self.edit(data,actual)["status"],"saved")
        self.assertEqual(self.backend.dispatches, ["w-9"])

    def test_decimal_is_not_an_internal_tag_lookalike(self):
        self.rejected("1.0", '["decimal",0,[1],0]')

    def test_integer_and_decimal_are_not_interchangeable(self):
        self.rejected("1", "1.0")

    def test_decimal_trailing_zeroes_do_not_round_significant_digits(self):
        result = self.edit("1.000000000000000100", "10000000000000001e-16")
        self.assertEqual(result["status"], "saved")

    def test_invalid_number_after_dispatch_is_not_a_save(self):
        self.rejected("1.0", "Infinity")

    def test_nonfinite_before_dispatch_denied(self):
        self.error_before_dispatch("NaN")

    def error_before_dispatch(self, value):
        with self.assertRaises(d.TaskError) as caught:
            self.edit(value, value)
        self.assertEqual(caught.exception.info["delivery"],"not_sent")
        self.assertFalse(self.backend.dispatches)
