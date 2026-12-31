"""Cold Chromium editors and read-only reconciliation of a single old-value interval."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_desktop_direct import Direct, d, desktop_series, save


class Editor(Direct):
    def __init__(self):
        super().__init__()
        self.after = []
        self.pre = 0
        self.after_count = 0
        self.cold = 0
        self.before_probe = None
        self.on_read = None

    def snapshot(self, *args):
        view = super().snapshot(*args)
        if self.cold:
            self.cold -= 1
            view["tree"]["children"] = []
        return view

    def series(self, scope, mode, payload, pulse=None):
        if mode == 3 and not self.sent:
            self.pre += 1
            if self.before_probe:
                self.before_probe(self.pre)
        response = super().series(scope, mode, payload, pulse)
        if mode == 3 and self.sent:
            self.after_count += 1
            if self.on_read:
                self.on_read(self.after_count)
            if self.after:
                response["fields"][0].update(self.after.pop(0))
        return response


class EditorTests(unittest.TestCase):
    def setUp(self):
        self.b = Editor()
        self.task = self.enterContext(d.DesktopTask(write=True, backend=self.b))
        self.win = self.task.window("w-9","demo.exe",100)
        self.q = dict(role="textfield",id="field0",name="Name",within={"name":"G0"})
        self.file = Path(self.enterContext(tempfile.TemporaryDirectory())) / "document.txt"
        self.file.write_text("old-1",encoding="utf8")
        self.evidence = save.SavedFile(self.file)
        self.b.on_send = self.commit
        self.enterContext(patch.object(desktop_series,"_SETTLE",.006))
        self.enterContext(patch.object(save,"_SETTLE",.006))

    def commit(self):
        self.file.write_text(self.b.values[0],encoding="utf8")

    def edit(self, old="old-1", new="new"):
        return self.win.replace_text(self.q,old,new,mode="background",save=self.evidence,timeout_ms=1500)

    def error(self, fn, code):
        with self.assertRaises(d.TaskError) as caught:
            fn()
        self.assertEqual(caught.exception.code,code,caught.exception.info)
        return caught.exception.info

    def stopped(self, code="verification_failed"):
        info = self.error(self.edit, code)
        self.assertTrue(self.task.paused and info["recheck_before_retry"])
        self.assertEqual(info["delivery"], "acknowledged")
        self.error(self.edit, "permission")
        self.assertEqual(self.b.sent, ["w-9"])
        self.assertNotIn("old-1",str(info))
        self.assertFalse(self.task.counts["save_confirmed"])
        return info

    def ready(self):
        return self.win.wait_editor(self.q,"old-1",timeout_ms=1000)

    def test_missing_mount_yields_to_another_window(self):
        self.b.cold = 2
        other = self.task.window("w-11","demo.exe",100)
        jobs = self.task.queue()
        jobs.wait_editor("ready",self.win,self.q,"old-1")
        jobs.edit_saved("edit",self.win,self.q,"old-1","new",self.evidence)
        jobs.call("other",other,lambda w: (self.b.cold,len(self.b.sent)))
        result = jobs.run()
        self.assertEqual(result["other"],(1,0))
        self.assertEqual(result["ready"],dict(status="ready",polls=4))
        self.assertEqual(result["edit"]["status"],"saved")
        self.assertEqual(self.task.counts["editor_warm"],1)
        self.assertEqual(self.b.pre,3)
        self.assertEqual(self.b.sent,["w-9"])

    def test_persistent_absence_never_writes(self):
        self.b.cold = 100
        jobs = self.task.queue()
        jobs.wait_editor("wait",self.win,self.q,"old-1",timeout_ms=50)
        jobs.edit_saved("no",self.win,self.q,"old-1","new",self.evidence)
        self.error(jobs.run,"timeout")
        self.assertFalse(self.b.sent or self.b.pre)

    def test_incomplete_or_ambiguous_startup_is_not_a_mount_delay(self):
        self.b.fault = "partial"
        self.error(self.ready,"unavailable")
        self.b.fault = None
        self.error(lambda:self.win.wait_editor({"name":"Name","role":"textfield"},"old-1"),"ambiguous")
        self.assertEqual(len(self.b.observations),2)
        self.assertFalse(self.b.sent or self.b.pre)

    def test_protected_or_embedded_editor_is_not_ready(self):
        for fault in ["rich","protected"]:
            self.b.fault = fault
            self.error(self.ready,"unsupported")
        self.assertFalse(self.b.sent or self.b.pre)

    def test_native_refusal_is_not_retried(self):
        def refuse(i):
            raise ValueError("gs_series failed: POLICY_DENIED")
        self.b.before_probe = refuse
        self.error(self.ready,"policy_denied")
        self.assertEqual(self.b.pre,1)
        self.assertFalse(self.b.sent)

    def test_readonly_readiness_does_not_authorize_writes(self):
        with d.DesktopTask(backend=Editor()) as task:
            win = task.window("w-9","demo.exe",100)
            self.assertEqual(win.wait_editor(self.q,"old-1")["status"], "ready")
            self.error(lambda:win.replace_text(self.q,"old-1","new",mode="background"),"permission")
            self.assertFalse(task.backend.sent)

    def test_changed_value_on_first_pair_is_not_sent(self):
        def change(n):
            if n==2:
                self.b.values[0]="someone else"
        self.b.before_probe=change
        self.assertEqual(self.error(self.edit,"window_changed")["delivery"],"not_sent")
        self.assertFalse(self.b.sent)

    def test_changed_identity_on_first_pair_is_not_sent(self):
        self.b.before_probe=lambda n:setattr(self.b,"group",str(n))
        self.error(self.edit,"window_changed")
        self.assertFalse(self.b.sent)

    def test_change_after_explicit_readiness_is_not_sent(self):
        self.assertEqual(self.ready()["status"],"ready")
        self.b.group="another"
        self.error(self.edit,"window_changed")
        self.assertFalse(self.b.sent)

    def test_ready_cache_is_scoped_and_one_use(self):
        self.ready()
        self.assertNotIn("old-1",repr(self.win._editor_sample))
        self.assertIsNone(self.task.window("w-11","demo.exe",100)._editor_sample)
        self.edit()
        self.edit("new","next")
        self.assertEqual(self.task.counts["editor_ready"],1)
        self.assertEqual(self.task.counts["editor_warm"],2)
        self.assertEqual(len(self.b.sent),2)
        self.task.resume(inspected=True)
        self.assertIsNone(self.win._editor_sample)

    def test_expiration_requires_another_fresh_pair(self):
        self.ready()
        key, proof, when = self.win._editor_sample
        self.win._editor_sample=(key,proof,when-6)
        self.edit()
        self.assertEqual(self.b.pre,4)
        self.assertEqual(self.task.counts["editor_ready"],2)

    def test_cold_queue_does_not_skip_old_value_or_identity_checks(self):
        self.ready()
        self.b.values[0]="other"
        self.error(self.edit,"window_changed")
        self.assertFalse(self.b.sent)

    def test_old_interval_requires_two_new_samples_and_independent_file(self):
        self.b.on_send=None
        self.b.after=[{"value":"old-1"}]*3
        self.b.on_read=lambda n:self.commit() if n==4 else None
        self.assertEqual(self.edit()["status"],"saved")
        self.assertEqual(self.task.counts["editor_old_samples"],3)
        self.assertEqual(self.task.counts["editor_restabilized"],1)
        self.assertEqual(self.b.after_count,6)
        self.assertEqual(self.b.sent,["w-9"])

    def test_realistic_unconfirmed_receipt_then_new_old_new(self):
        self.b.fault="unverified"
        self.b.after=[{},{"value":"old-1"}]
        self.assertEqual(self.edit()["status"],"saved")
        self.assertEqual(self.b.after_count,5)
        self.assertEqual(self.b.sent,["w-9"])

    def test_stale_only_on_final_editor_check(self):
        self.b.after=[{},{"value":"old-1"}]
        self.assertEqual(self.edit()["status"],"saved")
        self.assertEqual(self.b.after_count,4)
        self.assertEqual(self.task.counts["editor_restabilized"],1)
        self.assertEqual(self.b.sent,["w-9"])

    def test_sustained_rollback_times_out_without_replay(self):
        self.evidence=save.SavedFile(self.file,timeout_ms=230)
        self.b.after=[{"value":"old-1"}]*20
        self.assertEqual(self.stopped()["editor_state"],"unsettled")

    def test_new_old_new_without_file_evidence_stops_on_old(self):
        self.b.after=[{"value":"old-1"},{}]
        self.error(lambda:self.win.replace_text(self.q,"old-1","new",mode="background"),
                   "verification_failed")
        self.assertEqual(self.b.after_count,1)
        self.assertTrue(self.task.paused)
        self.assertEqual(self.b.sent,["w-9"])

    def test_another_value_is_never_waited_out(self):
        self.b.after=[{"value":"third"}]
        self.assertEqual(self.stopped()["editor_state"],"diverged")
        self.assertEqual(self.b.after_count,1)

    def test_rebound_after_starting_reconciliation(self):
        self.b.after=[{"value":"old-1"},{"proof":"other"}]
        self.assertEqual(self.stopped()["editor_state"],"replaced")

    def test_second_rollback_is_a_conflict(self):
        self.b.after=[{"value":"old-1"},{},{"value":"old-1"}]
        self.assertEqual(self.stopped()["editor_state"],"repeated")

    def test_second_interval_at_save_acceptance_fails(self):
        self.b.after=[{"value":"old-1"},{},{},{"value":"old-1"}]
        self.assertEqual(self.stopped("save_unconfirmed")["editor_state"],"old")

    def test_file_rollback_during_recheck_stops(self):
        self.b.after=[{"value":"old-1"}]
        self.b.on_read=lambda n:self.file.write_text("old-1") if n==2 else None
        self.assertEqual(self.stopped()["editor_state"],"file_changed")

    def test_ui_recovery_alone_is_not_a_save(self):
        self.b.after=[{"value":"old-1"}]
        self.b.on_send=None
        self.evidence=save.SavedFile(self.file,timeout_ms=300)
        self.stopped("save_unconfirmed")
        self.assertEqual(self.task.counts["editor_restabilized"],1)

    def test_file_rollback_after_recheck_is_not_a_pending_save(self):
        self.b.after=[{"value":"old-1"}]
        edit=save.SavedEdit(self.win,self.q,"old-1","new",self.evidence,1200)
        edit.dispatch()
        self.file.write_text("old-1")
        self.assertEqual(self.error(edit.poll,"save_unconfirmed")["cause"],"verification_failed")
        self.assertTrue(self.task.paused)
        self.assertEqual(self.b.sent,["w-9"])

    def test_focus_change_during_recheck_stops_queue(self):
        self.b.after=[{"value":"old-1"}]
        self.b.on_read=lambda n:setattr(self.b,"active",9) if n==2 else None
        other=self.task.window("w-11","demo.exe",100)
        jobs=self.task.queue()
        jobs.edit_saved("save",self.win,self.q,"old-1","new",self.evidence)
        jobs.call("later",other,lambda w:self.fail("continued after conflict"))
        self.error(jobs.run,"input_conflict")
        self.assertTrue(self.task.paused)
        self.assertEqual(self.b.sent,["w-9"])


if __name__ == "__main__":
    unittest.main()
