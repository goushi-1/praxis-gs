"""Handoff boundaries for shared desktop observations. No real input or application."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_desktop_dispatch import APP, EDIT, Q, ROWS, RecycledSlot, d, f, save, series


class Handoffs(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.journal = self.root / "progress"
        self.draft = self.root / "draft"
        self.draft.write_text("old-1", encoding="utf8")
        self.b = RecycledSlot()
        self.b.limited = False
        self.t = self.enterContext(d.DesktopTask(write=True, backend=self.b))
        self.w = self.t.window("w-9", APP, 100)

    def error(self, call, *args, **kw):
        with self.assertRaises(d.TaskError) as caught:
            call(*args, **kw)
        return caught.exception.info

    def write(self, win=None, **kw):
        return (win or self.w).perform(Q, "set_value", mode="background", **EDIT, **kw)

    def interrupt(self, *, entering=True, change=True, win=None):
        target = win or self.w
        captured = []

        def takeover():
            captured.append(target.latest)
            self.b.active = target.hwnd
            if change:
                self.b.show("B")
                self.b.limited = True

        if entering:
            takeover()
        issue = self.error(self.write, target, before_send=None if entering else takeover)
        self.assertEqual((issue["code"], issue["delivery"]), ("input_conflict", "not_sent"))
        self.assertTrue(self.t.paused)
        self.assertFalse(self.b.sent or self.b.log)
        return captured[0]

    def release(self):
        self.b.active = 44
        self.assertEqual(self.w.read_plain(Q), "old-1")
        self.t.resume(inspected=True)
        self.assertFalse(self.t.paused)

    def unchanged(self):
        self.assertEqual((self.b.sent, self.b.log, self.b.active), ([], [], 44))
        self.assertEqual(self.b.rows, {"A":["old-1"], "B":["old-1"]})
        self.assertEqual(self.b.checks, [False, False])
        self.assertEqual(self.draft.read_text(encoding="utf8"), "old-1")
        self.assertFalse(self.journal.exists())
        self.assertEqual(self.t.counts["save_pending"], 0)

    def request(self, route):
        if route == "native":
            return series.native_renames(self.w, ROWS[:1], self.journal, apply=True)
        if route == "checks":
            return series.CheckboxPanel(self.w, [1,2]).set([True,False], self.journal, apply=True)
        if route in ("save", "queue"):
            self.b.on_send = lambda: self.draft.write_text(self.b.values[0], encoding="utf8")
            proof = save.SavedFile(self.draft)
            if route == "queue":
                return self.t.queue().edit_saved("x", self.w, Q, "old-1", "new", proof).run()["x"]
            return self.w.replace_text(Q, "old-1", "new", mode="background", save=proof)
        if route == "patch":
            return self.w.patch_text(Q, "old-1", [("old-1","new")], mode="background")
        return self.write(local=True if route == "local" else None)

    def switched(self, route, *, entering):
        self.assertEqual(self.w.capability(Q, "set_value", **EDIT)["status"], "available")
        before = series.FieldPanel(self.w, [Q])
        old = self.interrupt(entering=entering)
        scans = len(self.b.observations)
        self.assertEqual(before.read(), {"field0":"old-1"})  # same slot, proof and parent chain
        self.release()
        self.assertEqual(len(self.b.observations), scans)
        err = self.error(self.request, route)
        self.assertEqual((err["delivery"], err["evidence"]), ("not_sent", "virtualized"))
        self.assertFalse(old._current())
        self.assertEqual((len(self.b.observations)-scans, self.t.counts["coverage_reused"]), (1, 0))
        self.unchanged()

    def test_direct_after_entry_conflict(self):
        self.switched("direct", entering=True)

    def test_direct_after_callback_conflict(self):
        self.switched("direct", entering=False)

    def test_local_after_entry_conflict(self):
        self.switched("local", entering=True)

    def test_local_after_callback_conflict(self):
        self.switched("local", entering=False)

    def test_native_after_entry_conflict(self):
        self.switched("native", entering=True)

    def test_native_after_callback_conflict(self):
        self.switched("native", entering=False)

    def test_checks_after_entry_conflict(self):
        self.switched("checks", entering=True)

    def test_checks_after_callback_conflict(self):
        self.switched("checks", entering=False)

    def test_save_after_entry_conflict(self):
        self.switched("save", entering=True)

    def test_save_after_callback_conflict(self):
        self.switched("save", entering=False)

    def test_queue_after_entry_conflict(self):
        self.switched("queue", entering=True)

    def test_queue_after_callback_conflict(self):
        self.switched("queue", entering=False)

    def test_patch_after_takeover(self):
        self.switched("patch", entering=False)

    def test_prepared_jobs_and_panel_still_recheck(self):
        self.w.inspect()
        panel = series.CheckboxPanel(self.w, [1,2])
        jobs = self.t.queue().edit_saved("x", self.w, Q, "old-1", "new", save.SavedFile(self.draft))
        self.interrupt()
        self.release()
        self.assertEqual(self.error(panel.set,[True,False],self.journal,apply=True)["evidence"], "virtualized")
        self.assertEqual(self.error(jobs.run)["evidence"], "virtualized")
        self.unchanged()

    def test_identity_reader_is_not_rebound_to_new_record(self):
        panel = series.FieldPanel(self.w, [Q], record_identity=self.b.identity_from_model)
        self.w.inspect()
        self.interrupt()
        self.release()
        self.assertEqual(self.error(self.write,field_panel=panel)["code"], "window_changed")
        self.unchanged()

    def test_virtualization_warning_outlives_tokens_and_aliases(self):
        self.b.limited = True
        self.assertTrue(self.w.inspect().virtualized)
        self.interrupt()
        self.release()
        self.b.limited = False  # metadata omitted, never explicitly ruled out
        alias = self.t.window("w-9", APP, 100, depth=24)
        self.assertIsNone(alias.inspect().virtualized)
        self.assertEqual(self.error(self.write,alias)["evidence"], "virtualized")
        self.unchanged()

    def test_aliases_references_iterator_and_cursor_expire_on_pause(self):
        alias = self.t.window("w-9", APP, 100, depth=20)
        alias.inspect()
        self.w.wait_editor(Q,"old-1")
        view = self.w.latest
        old = view.one(Q)
        query = {k:old[k] for k in ("observation","ref_id")}
        self.assertEqual(view.one(query)["value"], "old-1")
        cursor = view.page({},limit=1)["next_cursor"]
        stream = view.iter_query({})
        next(stream)
        self.assertIsNotNone(self.w._editor_sample)
        self.interrupt(win=alias)
        self.assertFalse(view._current())
        for w in (alias,self.w):
            self.assertIsNone(w.latest)
            self.assertIsNone(w._editor_sample)
        self.assertIsNone(view.one(Q)["ref_id"])
        for failure in (self.error(next,stream), self.error(view.page,{},limit=1,cursor=cursor),
                        self.error(view.one,query), self.error(view._ref,view._one(Q))):
            self.assertEqual(failure["code"], "window_changed")
        self.release()
        self.assertEqual(self.error(self.write)["evidence"], "virtualized")
        self.unchanged()

    def test_subtree_reacquires_root_after_pause(self):
        query = {"id":"g0"}
        local = self.w.refresh(query)
        self.assertTrue(local._current() and self.w._subroots)
        self.interrupt(win=self.t.window("w-9", APP, 100, depth=8))
        self.assertFalse(self.w._subroots or local._current())
        self.release()
        before = len(self.b.observations)
        self.assertTrue(self.w.refresh(query).virtualized)
        roots = [r[2] for r in self.b.observations[before:]]
        self.assertEqual(roots,[None,"@s3:e5"])
        self.assertFalse(self.t.counts["root_cache_hits"])
        self.unchanged()

    def test_other_window_can_also_change_during_handoff(self):
        old = self.w.inspect()
        other = self.t.window("w-11",APP,100)
        self.interrupt(win=other)
        self.assertFalse(old._current())
        self.release()
        self.assertEqual(self.error(self.write)["evidence"], "virtualized")
        self.unchanged()

    def test_repeated_takeover_never_revives_previous_generation(self):
        for i in range(3):
            self.w.inspect()
            view = self.interrupt(entering=i!=1, change=i==2)
            self.release()
            self.assertFalse(view._current())
        self.assertEqual(self.error(self.write)["evidence"], "virtualized")
        self.unchanged()

    def test_restored_valid_record_requires_one_new_scan(self):
        self.w.inspect()
        self.interrupt(change=False)
        self.release()
        self.assertEqual(self.write()["delivery"], "confirmed")
        self.assertEqual((len(self.b.observations),self.t.counts["coverage_reused"]), (2,0))
        self.assertEqual(self.b.sent,["w-9"])
        self.assertEqual(self.b.rows, {"A":["new"], "B":["old-1"]})

    def test_full_read_after_release_before_resume_can_be_reused(self):
        self.interrupt(change=False, entering=False)
        self.b.active = 44
        fresh = self.w.inspect()
        self.t.resume(inspected=True)
        self.assertTrue(fresh._current())
        scans = len(self.b.observations)
        self.assertEqual(self.request("native")["writes"],1)
        self.assertEqual((len(self.b.observations)-scans,self.t.counts["coverage_reused"]), (0,1))
        self.assertEqual(self.b.sent,[0])

    def test_post_resume_probe_is_reused(self):
        self.interrupt(change=False, entering=False)
        self.release()
        self.assertEqual(self.w.capability(Q, "set_value", **EDIT)["status"], "available")
        scans = len(self.b.observations)
        self.assertEqual(self.write()["status"], "verified")
        self.assertEqual((len(self.b.observations)-scans,self.t.counts["coverage_reused"]), (0,1))
        self.assertEqual(self.b.sent,["w-9"])

    def test_foreground_inspection_during_handoff_is_read_only(self):
        self.interrupt(change=False)
        self.assertEqual(self.w.inspect().one(Q)["value"], "old-1")
        self.b.show("B")
        self.b.limited = True
        self.release()
        self.assertEqual(self.error(self.write)["evidence"], "virtualized")
        self.unchanged()

    def test_new_input_after_review_invalidates_coverage(self):
        self.interrupt(change=False)
        self.b.active = 44
        self.w.inspect()
        self.b.tick += 1
        self.b.show("B")
        self.b.limited = True
        self.release()
        self.assertEqual(self.error(self.request,"native")["evidence"], "virtualized")
        self.unchanged()

    def test_known_limited_refresh_does_not_rescan(self):
        self.interrupt()
        self.release()
        self.assertTrue(self.w.inspect().virtualized)
        scans = len(self.b.observations)
        self.assertEqual(self.error(self.write)["evidence"], "virtualized")
        self.assertEqual(len(self.b.observations),scans)
        self.unchanged()

    def test_normal_inspection_and_local_reads_still_allow_fast_path(self):
        self.w.inspect()
        self.assertEqual(self.w.read_plain(Q),"old-1")
        self.assertEqual(self.request("local")["status"],"verified")
        self.assertEqual((len(self.b.observations), self.t.counts["coverage_reused"],
                          self.t.counts["direct_edits"]), (1,1,1))
        self.assertEqual((self.b.sent,self.b.log), (["w-9"],[]))

    def test_probe_conflict_expires_cache_without_pausing_readers(self):
        self.b.active = 9
        self.assertEqual(self.w.capability(Q, "set_value", **EDIT)["code"],"input_conflict")
        self.assertFalse(self.t.paused)
        self.assertIsNone(self.w.latest)
        self.b.show("B")
        self.b.limited = True
        self.b.active = 44
        self.assertEqual(self.error(self.write)["evidence"], "virtualized")
        self.unchanged()

    def test_watcher_failure_during_unrelated_exception(self):
        # The callback exits before the next periodic sample.
        def abort():
            self.b.active = 9
            raise OSError("stop")
        self.error(self.write,before_send=abort)
        self.assertTrue(self.t.paused)
        self.assertIsNone(self.w.latest)
        self.release()
        self.unchanged()

    def test_activation_interference_expires_all_caches(self):
        old = self.w.inspect()
        self.t.allow_foreground(self.w,actions=["activate"],authorized=True)
        activate = self.b.activate
        def interrupt(hwnd):
            self.b.tick += 1
            return activate(hwnd)
        with patch.object(self.b, "activate", interrupt):
            info = self.error(self.w.activate)
        self.assertEqual((info["code"],info["delivery"]), ("input_conflict","unknown"))
        self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)
        self.assertFalse(old._current())
        self.assertIsNone(self.w.latest)
        self.assertFalse(self.b.sent or self.b.log)

    def test_foreground_input_before_send(self):
        self.t.allow_foreground(self.w,actions=["focus"],authorized=True)
        self.b.active = 9
        info = self.error(self.w.perform,Q,"focus",mode="foreground",
                          before_send=lambda:setattr(self.b,"tick",1))
        self.assertEqual((info["code"],info["delivery"]), ("input_conflict","not_sent"))
        self.assertTrue(self.t.paused)
        self.assertIsNone(self.w.latest)
        self.release()
        self.unchanged()

    def test_conflict_during_save_poll_invalidates_other_views(self):
        self.b.on_send = lambda: self.draft.write_text("new",encoding="utf8")
        edit = save.SavedEdit(self.w,Q,"old-1","new",save.SavedFile(self.draft),2000)
        edit.dispatch()
        other = self.t.window("w-11",APP,100).inspect()
        self.b.active = 9
        info = self.error(edit.poll)
        self.assertEqual((info["code"],info["cause"],info["delivery"]),
                         ("save_unconfirmed","input_conflict","acknowledged"))
        self.assertTrue(self.t.paused)
        self.assertFalse(other._current())
        self.assertEqual(self.b.sent,["w-9"])

    def test_conflict_after_dispatch_preserves_done_and_pending(self):
        self.b.rows["A"].append("old-2")
        first = f.renames(ROWS)
        limited = f.batch(self.w, first, self.journal, apply=True, limit=1)
        self.assertEqual(limited["checkpoints"],{"1":"done"})
        prior = self.t.window("w-11",APP,100).inspect()
        self.b.fault = "focus"
        failed = f.batch(self.w, first, self.journal, apply=True)
        self.assertEqual(failed["failures"]["2"]["code"],"input_conflict")
        self.assertEqual(failed["checkpoints"],{"1":"done","2":"pending"})
        self.assertFalse(prior._current())
        saved = self.journal.read_bytes()
        self.assertCountEqual(json.loads(saved)["steps"].values(),["pending","done"])
        self.b.fault = None
        self.b.active = 44
        self.t.resume(inspected=True)
        self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)
        self.assertEqual(self.w.capability(Q,"set_value",**EDIT)["status"],"unknown")
        self.assertEqual(self.error(self.write)["delivery"],"not_sent")
        self.assertEqual(self.journal.read_bytes(),saved)
        self.assertEqual(len(self.b.log),2)
        restored = f.batch(self.w, first, self.journal, apply=True)
        self.assertEqual((restored["status"],restored["writes"]),("complete",0))
        self.assertEqual(restored["checkpoints"],{"1":"done","2":"done"})
        self.assertFalse(self.t.paused)
        self.assertEqual(len(self.b.log),2)

    def test_batch_verification_while_user_owns_window_cannot_prime_retry(self):
        replace = f.os.replace

        def handoff(source, dest):
            replace(source, dest)
            self.b.active = 9

        with patch.object(f.os, "replace", handoff):
            result = f.batch(self.w,f.renames(ROWS[:1]),self.journal,apply=True)
        self.assertEqual((result["writes"], result["failures"]["1"]["code"]), (0,"input_conflict"))
        self.assertTrue(self.t.paused)
        self.assertFalse(json.loads(self.journal.read_bytes())["steps"])
        self.b.show("B")
        self.b.limited = True
        self.release()
        self.assertEqual(self.error(self.write)["evidence"], "virtualized")
        self.assertFalse(self.b.log or self.b.sent)
        self.assertEqual(self.b.rows["B"],["old-1"])

    def test_handoff_between_panel_preflight_and_writer_lock(self):
        panel = series.CheckboxPanel(self.w,[1,2])
        self.interrupt(change=False)
        self.release()
        original = panel.read

        def switch():
            # The native plan has already inspected A. User interaction ends
            # before the writer takes its first foreground sample.
            self.b.show("B")
            self.b.limited = True
            self.b.tick += 1
            return original()

        with patch.object(panel, "read", switch):
            info = self.error(panel.set,[True,False],self.journal,apply=True)
        self.assertEqual((info["delivery"],info["code"]), ("not_sent","input_conflict"))
        self.assertTrue(self.t.paused)
        self.unchanged()

    def test_recheck_current_coverage_once_per_native_plan(self):
        self.w.inspect()
        panel = series.CheckboxPanel(self.w,[1,2])
        self.assertEqual(panel.set([True,True],self.journal,apply=True)["writes"],2)
        self.assertEqual((len(self.b.observations), self.t.counts["coverage_reused"]), (1,1))
        self.assertEqual(self.b.sent,[0,1])


if __name__ == "__main__":
    unittest.main()
