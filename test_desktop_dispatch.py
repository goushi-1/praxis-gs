"""Regression coverage for first writes, journal identity and pre-dispatch vetoes."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_desktop_direct import Direct, save
from test_desktop_readonly_review import EDIT, FIELD, SECOND, Titles, Panels, d, f, series


APP = "demo.exe"
Q = dict(id="field0", name="Name", role="textfield")
ROWS = [(Q, "old-1", "new"), (dict(Q, id="field1"), "old-2", "next")]


class RecycledSlot(Direct):
    """The UIA ID, ancestor proof and old value survive a record switch."""
    def __init__(self):
        super().__init__()
        self.document = "script"
        self.rows = {"A":["old-1"], "B":["old-1"]}
        self.limited = True
        self.show("A")

    def show(self, row):
        self.record = row
        self.values = self.rows[row]

    def identity_from_model(self):
        return self.document, self.record

    def snapshot(self, *args):
        result = super().snapshot(*args)
        if self.limited:
            result["visible_only"] = True
        return result


class Cases(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory()))/"state.json"

    def start(self, backend):
        return self.enterContext(d.DesktopTask(write=True, backend=backend))

    def reject(self, call, *args, **kw):
        with self.assertRaises(d.TaskError) as error:
            call(*args, **kw)
        return error.exception.info

    def disk(self):
        return json.loads(self.path.read_bytes())["steps"]


class FirstWrite(Cases):
    def setUp(self):
        super().setUp()
        self.b = RecycledSlot()
        self.t = self.start(self.b)
        self.w = self.t.window("w-9", APP, 100)

    def unchanged(self):
        self.assertEqual(self.b.rows, {"A":["old-1"], "B":["old-1"]})
        self.assertFalse(self.b.sent or self.b.log)
        self.assertEqual(self.b.active, 44)
        self.assertFalse(self.path.exists())

    def routes(self, probe):
        for route in ("default","local","native","save","queued_save","batch","panel"):
            with self.subTest(route=route), d.DesktopTask(write=True, backend=self.b) as task:
                self.b.show("A")
                w = task.window("w-9", APP, 100)
                before = len(self.b.observations)
                if probe:
                    self.assertEqual(w.capability(Q,"set_value",**EDIT)["code"], "virtualized")
                self.b.show("B")
                if route=="native":
                    self.reject(series.native_renames,w,ROWS[:1],self.path,apply=True)
                elif route=="panel":
                    panel = series.CheckboxPanel(w,[1,2])
                    self.reject(panel.set,[True,False],self.path,apply=True)
                elif route=="batch":
                    report = f.batch(w,f.renames(ROWS[:1]),self.path,apply=True)
                    self.assertEqual((report["delivery"],report["writes"]),("not_sent",0))
                elif route in ("save","queued_save"):
                    file = self.path.with_name("draft")
                    file.write_text("old-1")
                    evidence = save.SavedFile(file)
                    if route=="save":
                        self.reject(w.replace_text,Q,"old-1","new",mode="background",save=evidence)
                    else:
                        self.reject(task.queue().edit_saved("change",w,Q,"old-1","new",evidence).run)
                    self.assertEqual(file.read_text(),"old-1")
                    self.assertEqual(task.counts["save_pending"],0)
                else:
                    local = True if route=="local" else None
                    err = self.reject(w.perform,Q,"set_value",mode="background",local=local,**EDIT)
                    self.assertEqual((err["delivery"],err["evidence"]),("not_sent","virtualized"))
                self.assertGreater(len(self.b.observations),before)
                self.unchanged()

    def test_cold_routes_without_a_probe(self):
        self.routes(False)

    def test_previously_observed_slice(self):
        self.routes(True)

    def test_current_full_view_reused_once_but_not_after_write(self):
        self.b.limited = False
        self.w.inspect()
        self.w.perform(Q,"set_value",mode="background",**EDIT)
        self.assertEqual((len(self.b.observations),self.t.counts["direct_edits"]),(1,1))
        self.b.show("B")
        self.b.limited = True
        self.reject(self.w.perform,Q,"set_value",mode="background",**EDIT)
        self.assertEqual((len(self.b.observations),len(self.b.sent)),(2,1))
        self.assertEqual(self.b.rows,{"A":["new"],"B":["old-1"]})

    def test_subtree_replaces_full_observation(self):
        self.b.limited = False
        old = self.w.inspect()
        self.w.inspect(subtree={"id":"g0"})
        self.assertFalse(old._current())
        self.b.limited = True
        self.reject(self.w.perform,Q,"set_value",mode="background",**EDIT)
        self.assertEqual(len(self.b.observations),3)
        self.unchanged()

    def test_shallow_or_incomplete_observation_does_not_unlock(self):
        self.b.limited = False
        self.w.inspect(depth=2)
        self.b.fault = "partial"
        self.reject(self.w.perform,Q,"set_value",mode="background",**EDIT)
        self.reject(series.native_renames,self.w,ROWS[:1],self.path,apply=True)
        self.unchanged()

    def test_alias_and_missing_metadata_do_not_erase_warning(self):
        self.b.limited = False
        old = self.w.inspect()
        alias = self.t.window("w-9",APP,100,depth=20)
        self.b.limited = True
        alias.inspect()
        self.assertFalse(old._current())
        self.b.limited = False
        self.reject(series.native_renames,self.w,ROWS[:1],self.path,apply=True)
        self.unchanged()

    def test_local_reads_do_not_prime_write_coverage(self):
        panel = series.FieldPanel(self.w,[Q])
        self.assertEqual((self.w.read_plain(Q),panel.read()["field0"]),("old-1","old-1"))
        self.assertEqual(len(self.b.observations),0)
        self.b.show("B")
        self.assertEqual(self.w.capability(Q,"set_value",field_panel=panel,**EDIT)["code"],"record_identity")
        self.reject(self.w.perform,Q,"set_value",mode="background",field_panel=panel,**EDIT)
        self.unchanged()

    def test_record_switch_despite_identical_runtime_identity(self):
        panel = series.FieldPanel(self.w,[Q],record_identity=self.b.identity_from_model)
        self.b.show("B")
        info = self.reject(self.w.perform,Q,"set_value",mode="background",field_panel=panel,**EDIT)
        self.assertEqual(info["code"],"window_changed")
        self.unchanged()

    def test_record_changed_at_final_gate(self):
        panel = series.FieldPanel(self.w,[Q],record_identity=self.b.identity_from_model)
        info = self.reject(self.w.perform,Q,"set_value",mode="background",field_panel=panel,
                           before_send=lambda:self.b.show("B"),**EDIT)
        self.assertFalse(info["dispatch_started"])
        self.unchanged()

    def test_business_evidence_and_post_write_identity(self):
        panel = series.FieldPanel(self.w,[Q],record_identity=self.b.identity_from_model)
        self.assertEqual(self.w.capability(Q,"set_value",field_panel=panel,**EDIT)["status"],"available")
        self.b.on_send = lambda: setattr(self.b,"document","other")
        info = self.reject(self.w.perform,Q,"set_value",mode="background",field_panel=panel,**EDIT)
        self.assertEqual((info["delivery"],len(self.b.log)),("acknowledged",1))
        self.assertTrue(self.t.paused)
        self.assertEqual(self.b.rows,{"A":["new"],"B":["old-1"]})

    def test_boolean_cannot_attest_to_a_record(self):
        self.reject(series.FieldPanel,self.w,[Q],record_identity=lambda:True)
        self.unchanged()

    def test_normal_batch_one_shared_preflight(self):
        b = Panels()
        t = self.start(b)
        w = t.window("w-9",APP,100)
        self.assertEqual(series.native_renames(w,ROWS,self.path,apply=True)["writes"],2)
        self.assertEqual((len(b.observations),b.sent),(1,[0,1]))
        self.assertEqual(series.native_renames(w,ROWS,self.path,apply=True)["writes"],0)
        self.assertEqual((len(b.observations),b.sent),(2,[0,1]))


class JournalIdentity(Cases):
    def setUp(self):
        super().setUp()
        self.b = Panels()

    def exercise(self, kind, mismatch):
        b = Titles() if kind=="batch" else self.b
        def window(t, changed=False):
            if kind=="batch":
                return t.attach_exact(t.exact_windows(APP)[0])
            return t.window("w-9",APP,100,depth=20 if changed and kind=="native" else 16)

        def run(w,path=None):
            path = path or self.path
            if kind=="batch":
                return f.batch(w,f.renames(ROWS),path,apply=True)
            if kind=="native":
                return series.native_renames(w,ROWS,path,apply=True)
            return series.CheckboxPanel(w,[1,2]).set([True,True],path,apply=True)

        def count():
            return len(b.log)+len(getattr(b,"sent",[]))

        b.fault = "timeout" if kind=="batch" else "lost"
        with d.DesktopTask(write=True,backend=b) as original:
            first = window(original)
            info = run(first) if kind=="batch" else self.reject(run,first)
            self.assertEqual(info["delivery"],"unknown")
            original.resume(inspected=True)
            self.assertTrue(original.paused)
            self.reject(first.perform,Q,"set_value",mode="background",**EDIT)
        self.assertEqual(count(),1)
        saved = self.path.read_bytes()
        self.assertEqual(list(self.disk().values()),["pending"])
        b.fault = None
        if mismatch:
            if kind=="batch":
                b.title = SECOND
                b.values[0] = "new"  # Apparent success in the wrong document.
            elif kind=="checks":
                b.group = "replacement"
                b.checks[0] = True
        t = self.start(b)
        w = window(t,mismatch)
        if mismatch:
            err = self.reject(run,w)
            self.assertEqual((err["code"],err["delivery"],err["previous_delivery"]),
                             ("window_changed","not_sent","unknown"))
            self.assertTrue(err["recheck_before_retry"])
        else:
            err = run(w) if kind=="batch" else self.reject(run,w)
            self.assertEqual(err["delivery"],"unknown")
        self.assertTrue(t.paused and t._unconfirmed_dispatch)
        self.assertEqual(w.capability(Q,"set_value",**EDIT)["status"],"unknown")
        t.resume(inspected=True)
        self.assertTrue(t.paused)
        self.assertEqual(w.read_text(FIELD),b.values[0])
        other = self.path.with_name("elsewhere.json")
        self.reject(run,w,other)
        self.reject(f.batch,w,f.renames(ROWS[1:]),self.path,apply=True)
        self.reject(series.native_renames,w,ROWS,other,apply=True)
        if kind!="batch":
            self.reject(series.CheckboxPanel(w,[1,2]).set,[False,True],other,apply=True)
        self.reject(w.perform,Q,"set_value",mode="background",**EDIT)
        callback = Mock()
        self.reject(t.queue().call("later",w,callback).run)
        callback.assert_not_called()
        self.reject(lambda:t.native)
        self.assertFalse(other.exists())
        self.assertEqual((count(),self.path.read_bytes()),(1,saved))
        # Recover only with the recorded window / plan and a fresh result.
        if kind=="batch":
            b.title = "GS test"
            b.values[0] = "old-1"
        if kind=="checks":
            b.group = "document"
            b.checks[0] = False
        right = window(t)
        still = run(right) if kind=="batch" else self.reject(run,right)
        self.assertEqual((still["delivery"],count(),self.path.read_bytes()),("unknown",1,saved))
        if kind=="checks":
            b.checks[0] = True
        else:
            b.values[0] = "new"
        result = run(right)
        self.assertEqual((result["writes"],result["status"],count()),(1,"complete",2))
        self.assertFalse(t.paused or t._unconfirmed_dispatch)
        self.assertEqual((run(right)["writes"],count()),(0,2))
        self.assertEqual(list(self.disk().values()),["done","done"])
        if kind=="batch":
            self.assertEqual([ref[-1] for ref,_,_ in b.log],["1","2"])
        else:
            self.assertEqual(b.sent,[0,1])

    def test_changed_document_title(self):
        self.exercise("batch",True)

    def test_changed_observation_depth(self):
        self.exercise("native",True)

    def test_changed_checkbox_group(self):
        self.exercise("checks",True)

    def test_matching_batch(self):
        self.exercise("batch",False)

    def test_matching_renames(self):
        self.exercise("native",False)

    def test_matching_checkbox_group(self):
        self.exercise("checks",False)

    def test_other_plan_cannot_confirm_prior_record(self):
        b = self.b
        b.fault = "lost"
        with d.DesktopTask(write=True,backend=b) as t:
            self.reject(series.native_renames,t.window("w-9",APP,100),ROWS,self.path,apply=True)
        b.fault = None
        saved = self.path.read_bytes()
        t = self.start(b)
        w = t.window("w-9",APP,100)
        err = self.reject(f.batch,w,f.renames(ROWS),self.path,apply=True)
        self.assertEqual((err["delivery"],err["previous_delivery"]),("not_sent","unknown"))
        self.assertEqual(self.path.read_bytes(),saved)
        self.assertTrue(t.paused)
        b.values[0] = "new"
        self.assertEqual(series.native_renames(w,ROWS,self.path,apply=True)["writes"],1)
        self.assertEqual(b.sent,[0,1])

    def test_no_pending_mismatch_does_not_invent_uncertainty(self):
        t = self.start(self.b)
        w = t.window("w-9",APP,100)
        series.native_renames(w,ROWS,self.path,apply=True)
        saved = self.path.read_bytes()
        err = self.reject(series.native_renames,w,ROWS[:1],self.path,apply=True)
        self.assertEqual((err["code"],err["delivery"]),("window_changed","not_sent"))
        self.assertFalse(t.paused or t._unconfirmed_dispatch)
        self.assertEqual(self.path.read_bytes(),saved)


class Reservation(Cases):
    def setUp(self):
        super().setUp()
        self.b = Titles()
        self.t = self.start(self.b)
        self.w = self.t.attach_exact(self.t.exact_windows(APP)[0])
        self.plan = f.renames(ROWS)

    def apply(self):
        return f.batch(self.w,self.plan,self.path,apply=True,on_failure="skip")

    def after_prepare(self, key, callback, *, reject_cancel=False):
        replace = os.replace
        def hooked(src,dst):
            if Path(dst) != self.path:
                return replace(src,dst)
            incoming = json.loads(Path(src).read_bytes())["steps"]
            if reject_cancel and key not in incoming:
                raise OSError("cancel failed")
            replace(src,dst)
            if incoming.get(key) == "pending":
                callback()
        return patch.object(f.os,"replace",hooked)

    def test_retract_only_second_after_real_first_step(self):
        with self.after_prepare(d.digest("2"),lambda:setattr(self.b,"title",SECOND)):
            refused = self.apply()
        self.assertEqual((refused["writes"],refused["checkpoints"]),(1,{"1":"done"}))
        self.assertEqual(self.disk(),{d.digest("1"):"done"})
        self.assertEqual(self.b.values,["new","old-2"])
        self.assertEqual(refused["failures"]["2"]["delivery"],"not_sent")
        self.b.title = "GS test"
        self.t.resume(inspected=True)
        self.assertEqual(self.w.read_text({"id":"field1"}),"old-2")
        self.assertEqual(self.apply()["writes"],1)
        self.assertEqual(self.apply()["writes"],0)
        self.assertEqual([ref[-1] for ref,_,_ in self.b.log],["1","2"])

    def test_failure_to_retract_holds_the_durable_token(self):
        with self.after_prepare(d.digest("1"),lambda:setattr(self.b,"title",SECOND),reject_cancel=True):
            refused = self.apply()
        err = refused["failures"]["1"]
        self.assertEqual((err["delivery"],err["dispatch_started"],refused["writes"]),("not_sent",False,0))
        self.assertIn("checkpoint_error",err)
        self.assertEqual(self.disk(),{d.digest("1"):"pending"})
        self.b.title = "GS test"
        self.t.resume(inspected=True)
        self.assertTrue(self.t.paused)
        self.assertEqual(self.w.capability(Q,"set_value",**EDIT)["status"],"unknown")
        self.assertEqual(self.apply()["delivery"],"unknown")
        self.assertFalse(self.b.log)

    def test_entered_send_is_unknown_even_when_backend_claims_not_sent(self):
        with patch.object(self.b,"send",side_effect=d.TaskError("not_sent","inside send")) as send:
            r = self.apply()
        self.assertEqual((send.call_count,r["writes"],r["delivery"]),(1,1,"unknown"))
        self.assertTrue(r["failures"]["1"]["dispatch_started"])
        self.assertEqual(self.disk(),{d.digest("1"):"pending"})
        self.t.resume(inspected=True)
        self.assertEqual(self.apply()["writes"],0)
        self.assertFalse(self.b.log)

    def test_ambiguous_replace_result_does_not_cancel_the_record(self):
        def failed_return():
            raise OSError("no completion information after replace")
        with self.after_prepare(d.digest("1"),failed_return):
            r = self.apply()
        self.assertEqual((r["writes"],self.disk(),self.b.log),(0,{d.digest("1"):"pending"},[]))
        self.t.resume(inspected=True)
        self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)
        self.assertEqual(self.apply()["delivery"],"unknown")
        self.assertFalse(self.b.log)

    def test_failed_direct_reconciliation_keeps_pending_result(self):
        self.b.fault = "timeout"
        self.assertEqual(self.apply()["delivery"],"unknown")
        self.b.fault = None
        with patch.object(self.b,"snapshot",side_effect=OSError("TIMEOUT")) as snapshot:
            report = self.apply()
        snapshot.assert_called_once()
        self.assertEqual((report["delivery"],report["writes"],report["checkpoints"]),
                         ("unknown",0,{"1":"pending"}))
        self.assertEqual(report["failures"]["1"]["code"],"timeout")
        self.assertEqual(len(self.b.log),1)
        self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)

    def test_cannot_retract_an_inherited_or_completed_token(self):
        with f._journal(self.path,"plan") as (_,_,mark):
            mark("first","pending")
            mark("first","done")
            mark("later","pending")
        with f._journal(self.path,"plan") as (_,_,mark):
            self.reject(mark,"first",None)
            self.reject(mark,"later",None)
            mark("new","pending")
            mark("new",None)
        self.assertEqual(self.disk(),{"first":"done","later":"pending"})

    def test_interruption_preserves_the_pending_step(self):
        with patch.object(self.b,"send",side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.apply()
        self.assertEqual(self.disk(),{d.digest("1"):"pending"})
        self.t.resume(inspected=True)
        self.assertTrue(self.t.paused)
        self.assertEqual(self.apply()["delivery"],"unknown")
        self.assertFalse(self.b.log)

    def test_returning_to_same_title_requires_a_new_explicit_plan(self):
        def change():
            self.b.title = SECOND
            self.t.exact_windows(APP)
            self.b.title = "GS test"
        with self.after_prepare(d.digest("1"),change):
            refused = self.apply()
        self.assertEqual((refused["writes"],refused["delivery"],self.disk()),(0,"not_sent",{}))
        self.assertFalse(self.b.log or self.t._unconfirmed_dispatch)
        self.assertEqual(self.w.read_text(Q),"old-1")
        self.t.resume(inspected=True)
        self.assertEqual(self.apply()["writes"],2)
        self.assertEqual(len(self.b.log),2)

    def native_veto(self, checkbox, fail_cancel=False):
        b = Panels()
        task = self.start(b)
        win = task.window("w-9",APP,100)
        def run():
            if checkbox:
                return series.CheckboxPanel(win,[1,2]).set([True,True],self.path,apply=True)
            return series.native_renames(win,ROWS,self.path,apply=True)
        key = d.digest(1 if checkbox else "field0")
        with self.after_prepare(key,lambda:setattr(b,"active",9),reject_cancel=fail_cancel):
            err = self.reject(run)
        self.assertEqual((err["delivery"],err["attempted"],b.sent),("not_sent",0,[]))
        b.active = 44
        task.resume(inspected=True)
        if fail_cancel:
            self.assertIn("checkpoint_error",err)
            self.assertEqual(self.disk(),{key:"pending"})
            self.assertTrue(task.paused)
            self.assertEqual(self.reject(run)["delivery"],"unknown")
            self.assertFalse(b.sent)
        else:
            self.assertEqual(self.disk(),{})
            self.assertEqual(run()["writes"],2)
            self.assertEqual(b.sent,[0,1])

    def test_native_veto_renames(self):
        self.native_veto(False)

    def test_native_veto_checks(self):
        self.native_veto(True)

    def test_native_veto_rollback_failure(self):
        self.native_veto(True,True)

    def test_native_rename_veto_rollback_failure(self):
        self.native_veto(False,True)
