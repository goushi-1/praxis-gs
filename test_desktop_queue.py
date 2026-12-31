"""Queue head deadlines and batch delivery across failed final observations."""
import json
import os
import time
import unittest
from unittest.mock import patch

from test_desktop_review import Fixture, d, f, save
from test_desktop_series import desktop_queue, series


class Clock:
    """Advance only on explicit delays. Native observers remain on the owner thread."""
    def __init__(self):
        self.now = 0.

    def monotonic(self):
        return self.now

    perf_counter = monotonic

    def sleep(self, seconds):
        assert seconds >= 0
        self.now += max(seconds, .000001)


class WaitHeads(Fixture):
    def setUp(self):
        super().setUp()
        self.clock = Clock()
        for module in (desktop_queue, series, save, d):
            self.enterContext(patch.object(module, "time", self.clock))
        self.jobs = self.task.queue()

    def timeout(self, completed=(), *, has_post=False):
        if not has_post:
            self.jobs.call("write", self.b, self.write_other)
        with self.assertRaises(d.TaskError) as caught:
            self.jobs.run()
        info = caught.exception.info
        self.assertEqual((info["code"], info["step"]), ("timeout", "B"))
        self.assertEqual(info["completed"], list(completed))
        self.assertNotIn("w-11", self.backend.dispatches)
        return info

    def delay_verify(self, seconds, count=1):
        verify = self.b.verify
        def slow():
            nonlocal count
            if self.jobs.started and count:
                count -= 1
                self.clock.sleep(seconds)
            verify()
        self.enterContext(patch.object(self.b, "verify", slow))

    def racing_save(self, timeout):
        # Isolate re-selection after three slow identity checks. Keep the real
        # save stability interval. A's initial editor check costs only 2 ms here.
        self.enterContext(patch.object(series, "_SETTLE", .002))
        self.path.write_bytes(b"old-1")
        self.backend.on_send = lambda: self.path.write_bytes(b"new")
        self.jobs.edit_saved("A", self.a, self.q, "old-1", "new",
                             save.SavedFile(self.path, timeout_ms=1600))
        self.jobs.wait("B", self.b, self.other, lambda n: n["value"] == "ready", timeout_ms=timeout)
        self.jobs.call("post", self.b, lambda w: w.replace_text(
            self.other, "ready", "post", mode="background", local=False))
        self.delay_verify(.062, 3)
        original = self.backend.snapshot
        def snapshot(hwnd, *args):
            if hwnd == 11 and self.clock.now >= .147 and self.backend.values[1] == "old-2":
                self.backend.values[1] = "ready"
            return original(hwnd, *args)
        self.backend.snapshot = snapshot

    def test_85ms_wait_yielding_to_save_never_writes(self):
        self.racing_save(85)
        info = self.timeout(has_post=True)
        self.assertEqual(info["unconfirmed_saves"], ["A"])
        self.assertTrue(self.task.paused)
        self.assertGreaterEqual(self.task.counts["save_polls"], 2)
        self.assertEqual(self.backend.dispatches, ["w-9"])

    def test_500ms_wait_can_still_finish(self):
        self.racing_save(500)
        result = self.jobs.run()
        self.assertEqual([result[k]["status"] for k in ("A", "B", "post")],
                         ["saved", "observed", "verified"])
        self.assertEqual(self.backend.dispatches, ["w-9", "w-11"])
        self.assertEqual(self.backend.values[1], "post")

    def test_wait_includes_identity_verification(self):
        self.jobs.wait("B", self.b, self.q, lambda _: True, timeout_ms=85)
        self.delay_verify(.090)
        self.timeout()

    def test_panel_includes_identity_verification(self):
        panel = series.FieldPanel(self.b, [self.other])
        self.jobs.wait_panel("B", panel, lambda row: row["field1"] == "old-2", timeout_ms=85)
        self.delay_verify(.090)
        self.timeout()

    def test_editor_second_sample_must_fit_original_budget(self):
        self.backend.direct_fields = True
        original = self.backend.series
        def direct(*args):
            result = original(*args)
            result["fields"][0]["direct"] = True
            return result
        self.backend.series = direct
        self.jobs.wait_editor("B", self.b, self.other, "old-2", timeout_ms=180)
        self.delay_verify(.060)
        self.timeout()
        self.assertIsNone(self.b._editor_sample)
        self.assertEqual(self.task.counts["editor_ready"], 0)

    def test_all_initial_heads_start_together(self):
        self.jobs.call("first", self.a, lambda _: self.clock.sleep(.100))
        self.jobs.wait("B", self.b, self.q, lambda _: True, timeout_ms=85)
        self.timeout(["first"])

    def test_promoted_head_expires_while_other_lane_runs(self):
        self.jobs.call("before", self.b, lambda _: self.clock.sleep(.200))
        self.jobs.wait("B", self.b, self.q, lambda _: True, timeout_ms=85)
        self.jobs.call("other", self.c, lambda _: self.clock.sleep(.100))
        self.timeout(["before", "other"])

    def test_predecessor_and_time_before_run_do_not_consume_budget(self):
        self.jobs.call("before", self.b, lambda _: self.clock.sleep(.300))
        self.jobs.wait("B", self.b, self.q, lambda _: True, timeout_ms=85)
        self.jobs.call("write", self.b, self.write_other)
        self.clock.sleep(1)
        self.assertEqual(self.jobs.run()["write"]["status"], "verified")
        self.assertEqual(self.backend.dispatches, ["w-11"])

    def test_wait_expires_during_unrelated_write_preflight(self):
        self.jobs.wait("B", self.b, self.other, lambda _: False, timeout_ms=85)
        self.jobs.call("other", self.c, self.write_other)
        verify = self.c.verify
        def slow():
            self.clock.sleep(.100)
            verify()
        with patch.object(self.c, "verify", slow):
            self.timeout()
        self.assertEqual(self.backend.dispatches, [])

    def test_slow_true_predicate_cannot_release_next_write(self):
        def late(_):
            self.clock.sleep(.090)
            return True
        self.jobs.wait("B", self.b, self.q, late, timeout_ms=85)
        self.timeout()

    def expired_together(self, predicate):
        self.path.write_bytes(b"old-1")
        self.jobs.edit_saved("A", self.a, self.q, "old-1", "new",
                             save.SavedFile(self.path, timeout_ms=180))
        self.jobs.wait("B", self.b, self.q, predicate, timeout_ms=250)
        self.jobs.call("C", self.c, self.write_other)
        with self.assertRaises(d.TaskError) as caught:
            self.jobs.run()
        self.assertEqual(caught.exception.code, "save_unconfirmed")
        self.assertEqual(caught.exception.info["unconfirmed_saves"], ["A"])
        self.assertEqual(self.backend.dispatches, ["w-9"])

    def test_overdue_save_still_precedes_expired_wait(self):
        self.delay_verify(.260)
        self.expired_together(lambda _: True)

    def test_overdue_save_precedes_late_observation(self):
        def late(_):
            self.clock.sleep(.260)
            return True
        self.expired_together(late)


class RealWait(Fixture):
    def test_writer_with_slow_checks_and_late_value(self):
        self.path.write_bytes(b"old-1")
        self.backend.on_send = lambda: self.path.write_bytes(b"new")
        jobs = self.task.queue()
        jobs.edit_saved("A", self.a, self.q, "old-1", "new",
                        save.SavedFile(self.path, timeout_ms=1600))
        jobs.wait("B", self.b, self.other, lambda n: n["value"] == "ready", timeout_ms=85)
        jobs.call("post", self.b, lambda w: w.replace_text(
            self.other, "ready", "post", mode="background", local=False))
        checks = []
        verify, snapshot = self.b.verify, self.backend.snapshot
        def slow():
            checks.append(time.monotonic())
            if len(checks) <= 3:
                time.sleep(.062)
            verify()
        def observe(hwnd, *args):
            if hwnd == 11 and time.monotonic()-checks[0] >= .145 and self.backend.values[1] == "old-2":
                self.backend.values[1] = "ready"
            return snapshot(hwnd, *args)
        self.backend.snapshot = observe
        with patch.object(self.b, "verify", slow), self.assertRaises(d.TaskError) as caught:
            jobs.run()
        self.assertEqual((caught.exception.code, caught.exception.info["step"]), ("timeout", "B"))
        self.assertEqual(self.backend.dispatches, ["w-9"])


class FinalAcceptance(Fixture):
    def setUp(self):
        super().setUp()
        self.plan = f.renames([(self.q, "old-1", "new-1")])

    def state(self):
        return json.loads(self.path.read_bytes())["steps"][d.digest("1")]

    def fail_final(self, failure, *, state="done"):
        # Arm only at final acceptance. Probing the journal from every snapshot
        # can itself fail the action's readback or consume the wrong fault.
        accept = f._accept_batch
        seen = []
        self.addCleanup(self.assertEqual, seen, [state])

        def at_final(window, steps, completed):
            if seen:  # A later explicit recovery uses the unmodified backend.
                return accept(window, steps, completed)
            self.assertIs(window, self.a)
            self.assertEqual(self.backend.dispatches, ["w-9"])
            seen.append(self.state())
            snapshot = self.backend.snapshot

            def failed_read(*args):
                if failure == "partial":
                    return dict(snapshot(*args), complete=False)
                raise failure

            with patch.object(self.backend, "snapshot", side_effect=failed_read) as read:
                result = accept(window, steps, completed)
            read.assert_called_once()
            return result

        self.enterContext(patch.object(f, "_accept_batch", at_final))

    def apply(self, win, **options):
        return f.batch(win, self.plan, self.path, apply=True, **options)

    def stopped(self, code, delivery="acknowledged", state="done", **options):
        jobs = self.task.queue()
        jobs.call("plan", self.a, lambda win: self.apply(win, **options))
        jobs.call("later", self.a, self.write_other)
        with self.assertRaises(d.TaskError) as caught:
            jobs.run()
        info = caught.exception.info
        self.assertEqual(self.backend.dispatches, ["w-9"])
        self.assertEqual(self.backend.values[1], "old-2")
        self.assertEqual(self.state(), state, info["batch"])
        self.assertEqual(info["delivery"], delivery)
        self.assertEqual((info["code"], info["step"], info["completed"]), ("batch_paused", "plan", []))
        self.assertTrue(self.task.paused and info["recheck_before_retry"])
        report = info["batch"]
        self.assertEqual(report["status"], "paused")
        self.assertEqual(report["writes"], 1)
        self.assertEqual(report["checkpoints"], {"1": state})
        self.assertEqual(report["items"], [{"id":"1", "status":"verified"}] if state == "done" else [])
        if code:
            self.assertIn("final_error", report, report)
            self.assertEqual(report["final_error"]["code"], code)
        return report

    def test_timeout_after_verified_write(self):
        self.fail_final(OSError("TIMEOUT"))
        report = self.stopped("timeout")
        self.assertFalse(report["failures"])
        self.assertEqual(self.backend.values[0], "new-1")

    def test_final_fault_never_probes_the_journal_during_write_verification(self):
        wait = self.a.wait
        probes = []

        def verify(*args, **kwargs):
            self.assertEqual(self.backend.dispatches, ["w-9"])
            with patch.object(self, "state", wraps=self.state) as state:
                result = wait(*args, **kwargs)
                probes.append(state.call_count)
                return result

        self.fail_final(OSError("TIMEOUT"))
        with patch.object(self.a, "wait", verify):
            report = self.stopped("timeout")
        self.assertEqual(probes, [0])
        self.assertFalse(report["failures"])

    @unittest.skipUnless(os.name == "nt", "Windows byte-range locking")
    def test_unreadable_reservation_during_readback_does_not_inject_a_step_failure(self):
        import msvcrt
        wait = self.a.wait
        locked = []

        def verify(*args, **kwargs):
            # Exclude readers only during the simulated UI readback. Release
            # before the real atomic replacement, without changing any bytes.
            with self.path.open("r+b") as handle:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                try:
                    with self.assertRaises(PermissionError):
                        self.path.read_bytes()
                    locked.append(True)
                    return wait(*args, **kwargs)
                finally:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)

        self.fail_final(OSError("TIMEOUT"))
        with patch.object(self.a, "wait", verify):
            report = self.stopped("timeout")
        self.assertEqual(locked, [True])
        self.assertFalse(report["failures"])
        self.assertEqual(self.backend.values[0], "new-1")

    def test_step_timeout_and_final_unavailability_keep_their_own_evidence(self):
        snapshot = self.backend.snapshot
        post = []

        def lose_readback(*args):
            if self.backend.log:
                post.append(True)
                raise TimeoutError()
            return snapshot(*args)

        with patch.object(self.backend, "snapshot", lose_readback):
            self.fail_final(OSError("unavailable"), state="pending")
            report = self.stopped("unavailable", state="pending")
        self.assertEqual(post, [True])
        error = report["failures"]["1"]
        self.assertEqual((error["code"], error["cause"], error["delivery"]),
                         ("verification_failed", "timeout", "acknowledged"))
        self.assertTrue(error["dispatch_started"])
        self.confirm_without_replay()

    def confirm_without_replay(self):
        self.task.resume(inspected=True)
        self.assertTrue(self.task.paused and self.task._unconfirmed_dispatch)
        with self.assertRaises(d.TaskError) as blocked:
            self.task.queue().call("escape", self.b, self.write_other).run()
        self.assertEqual(blocked.exception.code, "permission")
        self.assertEqual(self.a.read_text(self.q), "new-1")
        result = self.apply(self.a)
        self.assertEqual((result["status"], result["writes"]), ("complete", 0))
        self.assertEqual(self.state(), "done")
        self.assertFalse(self.task.paused or self.task._unconfirmed_dispatch)
        self.assertEqual(self.backend.dispatches, ["w-9"])
        self.assertEqual(self.backend.values, ["new-1", "old-2"])

    @unittest.skipUnless(os.name == "nt", "Windows replacement sharing rules")
    def test_real_reader_blocks_done_and_recovery_without_replaying(self):
        replace = os.replace
        rejected = []

        def hold_destination(src, dst):
            if dst == self.path and self.backend.log:
                with self.path.open("rb"):
                    try:
                        return replace(src, dst)
                    except PermissionError as exc:
                        rejected.append(exc.winerror)
                        raise
            return replace(src, dst)

        with patch.object(f.os, "replace", hold_destination):
            report = self.stopped(None, state="pending", on_failure="skip")
            self.assertNotIn("final_error", report)
            error = report["failures"]["1"]
            self.assertEqual((error["code"], error["delivery"]), ("permission", "acknowledged"))
            self.assertTrue(error["recheck_before_retry"])
            again = self.apply(self.a)
            self.assertEqual((again["status"], again["writes"], again["delivery"]),
                             ("paused", 0, "unknown"))
            self.assertEqual(again["failures"]["1"]["code"], "permission")
            self.assertEqual(self.state(), "pending")
        self.assertEqual(len(rejected), 2)
        self.assertTrue(all(code in (5, 32) for code in rejected))
        self.confirm_without_replay()

    def test_failed_done_flush_and_failed_final_read_stay_separate(self):
        flush = os.fsync
        attempted = []

        def fail_flush(fd):
            if self.backend.log:
                attempted.append(True)
                raise OSError("unavailable")
            return flush(fd)

        self.fail_final(OSError("TIMEOUT"), state="pending")
        with patch.object(f.os, "fsync", fail_flush):
            report = self.stopped("timeout", state="pending")
        self.assertEqual(attempted, [True])
        self.assertEqual(report["failures"]["1"]["code"], "unavailable")
        self.assertEqual(report["failures"]["1"]["delivery"], "acknowledged")
        self.confirm_without_replay()

    def test_unavailable_after_verified_write(self):
        self.fail_final(OSError("unavailable"))
        self.stopped("unavailable")

    def test_unexpected_read_error_does_not_expose_native_text(self):
        self.fail_final(RuntimeError("private application data"))
        report = self.stopped("unavailable")
        self.assertNotIn("private application data", json.dumps(report))

    def test_prior_failure_survives_final_timeout(self):
        self.plan.append(dict(self.plan[0], id="2", where={"id":"missing"}))
        self.fail_final(OSError("TIMEOUT"))
        report = self.stopped("timeout", on_failure="pause")
        self.assertEqual(report["failures"]["2"]["code"], "missing")

    def test_unknown_is_not_downgraded_and_pending_is_not_replayed(self):
        self.backend.fault = "timeout"
        self.fail_final(OSError("TIMEOUT"), state="pending")
        report = self.stopped("timeout", "unknown", "pending")
        self.assertEqual(report["failures"]["1"]["delivery"], "unknown")
        self.backend.fault = None
        self.assertEqual(self.a.read_text(self.q), "old-1")
        self.task.resume(inspected=True)
        self.assertEqual(self.apply(self.a)["status"], "paused")
        self.assertEqual(self.state(), "pending")
        self.backend.values[0] = "new-1"  # The original write finally became visible.
        self.assertEqual(self.apply(self.a)["writes"], 0)
        self.assertEqual(self.state(), "done")
        self.assertEqual(self.backend.dispatches, ["w-9"])

    def test_final_snapshot_incomplete(self):
        self.fail_final("partial")
        report = self.stopped("unavailable")
        self.assertEqual(report["invalid"], ["1"])

    def test_incomplete_final_even_for_transient_step(self):
        self.plan[0]["persistent"] = False
        self.fail_final("partial")
        self.stopped("unavailable")

    def test_exception_during_final_comparison(self):
        original = f._satisfied
        def compare(view, step):
            if self.backend.log:
                raise OSError("TIMEOUT")
            return original(view, step)
        with patch.object(f, "_satisfied", compare):
            self.stopped("timeout")

    def test_new_queue_and_direct_writes_blocked_until_inspection(self):
        self.fail_final(OSError("TIMEOUT"))
        with self.assertRaises(d.TaskError):
            self.task.queue().call("plan", self.a, self.apply).run()
        other = self.path.with_name("other.json")
        edits = [(self.other, "old-2", "after")]
        for operation in (lambda: self.task.queue().call("escape", self.c, self.write_other).run(),
                          lambda: self.write_other(self.a),
                          lambda: f.batch(self.a, f.renames(edits), other, apply=True),
                          lambda: series.native_renames(self.a, edits, other, apply=True),
                          lambda: self.task.native, lambda: self.task.resume(inspected=False)):
            with self.assertRaises(d.TaskError) as caught:
                operation()
            self.assertEqual(caught.exception.code, "permission")
        self.assertFalse(other.exists())
        self.assertEqual(self.backend.dispatches, ["w-9"])
        self.assertEqual(self.a.read_text(self.q), "new-1")
        self.task.resume(inspected=True)
        result = self.task.queue().call("retry", self.a, self.apply).call("later", self.a, self.write_other).run()
        self.assertEqual(result["retry"]["writes"], 0)
        self.assertEqual(result["later"]["status"], "verified")
        self.assertEqual(self.backend.dispatches, ["w-9", "w-9"])

    def test_direct_call_retains_report_and_pauses(self):
        self.fail_final(OSError("unavailable"))
        report = self.apply(self.a)
        self.assertEqual(report["status"], "paused")
        self.assertEqual(report["final_error"]["code"], "unavailable")
        self.assertTrue(self.task.paused)

    def test_limit_with_failed_final_is_not_a_clean_limit(self):
        self.plan += [dict(self.plan[0], id="2", where=self.other, old="old-2", value="two")]
        self.fail_final(OSError("TIMEOUT"))
        report = self.stopped("timeout", limit=1)
        self.assertEqual(report["pause_reason"], "invalid")
        self.assertEqual(self.a.read_text(self.q), "new-1")
        self.task.resume(inspected=True)
        resumed = self.apply(self.a)
        self.assertEqual((resumed["status"], resumed["writes"]), ("complete", 1))
        self.assertEqual(self.backend.values, ["new-1", "two"])
        self.assertEqual(len(self.backend.log), 2)

    def test_done_checkpoint_failure_preserves_durable_pending(self):
        replace = f.os.replace
        def fail_done(src, dst):
            if self.backend.log:
                raise OSError("unavailable")
            replace(src, dst)
        with patch.object(f.os, "replace", fail_done):
            report = self.stopped(None, state="pending")
        self.assertEqual(report["failures"]["1"]["delivery"], "acknowledged")
        self.assertEqual(self.a.read_text(self.q), "new-1")
        self.task.resume(inspected=True)
        self.assertEqual(self.apply(self.a)["writes"], 0)
        self.assertEqual(self.state(), "done")
        self.assertEqual(self.backend.dispatches, ["w-9"])

    def test_no_dispatch_if_pending_checkpoint_cannot_be_saved(self):
        with patch.object(f.os, "replace", side_effect=OSError("unavailable")):
            with self.assertRaises(d.TaskError) as caught:
                self.task.queue().call("plan", self.a, self.apply).run()
        self.assertEqual(caught.exception.info["delivery"], "not_sent")
        self.assertEqual(caught.exception.info["batch"]["writes"], 0)
        self.assertFalse(caught.exception.info["batch"]["checkpoints"])
        self.assertFalse(self.path.exists() or self.backend.dispatches)

    def test_pending_from_previous_run_is_not_a_fresh_dispatch(self):
        self.backend.fault = "timeout"
        report = self.apply(self.a)
        self.assertEqual(report["writes"], 1)
        self.assertEqual(self.state(), "pending")
        self.assertEqual(self.a.read_text(self.q), "old-1")
        self.task.resume(inspected=True)
        self.backend.fault = None
        with self.assertRaises(d.TaskError) as caught:
            self.task.queue().call("plan", self.a, self.apply).run()
        self.assertEqual(caught.exception.info["delivery"], "unknown")
        self.assertEqual(caught.exception.info["batch"]["writes"], 0)
        self.assertEqual(self.backend.dispatches, ["w-9"])

    def test_read_error_on_resume_preserves_prior_uncertainty(self):
        self.backend.fault = "timeout"
        self.apply(self.a)
        self.assertEqual(self.state(), "pending")
        self.assertEqual(self.a.read_text(self.q), "old-1")
        self.task.resume(inspected=True)
        self.backend.fault = None
        with patch.object(self.backend, "snapshot", side_effect=OSError("TIMEOUT")):
            with self.assertRaises(d.TaskError) as caught:
                self.task.queue().call("resume", self.a, self.apply).run()
        self.assertEqual(caught.exception.info["delivery"], "unknown")
        self.assertTrue(self.task.paused and caught.exception.info["recheck_before_retry"])
        self.assertEqual(caught.exception.info["batch"]["checkpoints"], {"1": "pending"})
        self.assertEqual(caught.exception.info["batch"]["writes"], 0)
        self.assertEqual(self.backend.dispatches, ["w-9"])

    def test_unavailable_journal_cannot_be_skipped_to_write_other_field(self):
        self.plan += [dict(self.plan[0], id="2", where=self.other, old="old-2", value="two")]
        replace = f.os.replace
        def fail_once(src, dst):
            f.os.replace = replace
            raise OSError("unavailable")
        with patch.object(f.os, "replace", fail_once):
            with self.assertRaises(d.TaskError) as caught:
                self.task.queue().call("plan", self.a, lambda w: self.apply(w, on_failure="skip")).run()
        self.assertEqual(caught.exception.info["delivery"], "not_sent")
        self.assertFalse(self.path.exists() or self.backend.dispatches)

    def test_successful_final_allows_dependents(self):
        result = self.task.queue().call("plan", self.a, self.apply).call("later", self.a, self.write_other).run()
        self.assertEqual(result["plan"]["status"], "complete")
        self.assertEqual(result["later"]["status"], "verified")
        self.assertEqual(self.state(), "done")
        self.assertEqual(self.backend.values, ["new-1", "C"])
        self.assertEqual(len(self.backend.log), 2)
