"""Single-dispatch receipts and passive same-window observation. No user input."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

from test_desktop_task import Fake, d, widget

with patch.object(sys, "path", [str(Path(d.__file__).parent), *sys.path]):
    import desktop_queue

FIELD = {"role":"textfield", "id":"field0"}
EDITOR = {"role":"group", "id":"editor"}
# A tree item can expand in the background. Non-tree popups are refused
# before dispatch and exercised independently by test_desktop_policy.
MENU = {"role":"treeitem", "id":"menu"}
ENTER = dict(value="enter", mode="foreground", observe=EDITOR, expect={"selected":True})
CLEAR = dict(value="", expected="old-1", plain=True, mode="background", expect={"value":""})


class Client(Fake):
    """No timer, input or window is shared with the actual desktop."""
    def __init__(self):
        super().__init__()
        self.state = False
        self.title = "bound"
        self.activate = Mock(side_effect=AssertionError)
        self.on_send = self.on_read = None
        self.after = 0
        self.thread = 8

    def target_thread(self, hwnd):
        return self.thread

    def windows(self, app):
        return [dict(app=app,window_id="w-"+str(w),pid=100,title=self.title) for w in (9,10)]

    def snapshot(self, hwnd, depth, root, ms):
        snap = super().snapshot(hwnd,depth,root,ms)
        snap["window"]["title"] = self.title
        children = snap["tree"]["children"]
        children.append(widget("treeitem","Options","menu",states=["expanded"] if self.state else ["collapsed"],
                               available_actions=["Expand", "Collapse"],ref_id="@"+snap["snapshot_id"]+":e3"))
        if self.state:
            children.append(widget("group","Opened","editor",states=["selected"]))
        if self.log:
            self.after += 1
            if self.on_read:
                self.on_read(snap)
        return snap

    def send(self,scope,ref,a,headed):
        receipt = super().send(scope,ref,a,headed)
        if a.kind in (14,6):
            self.state = True
        if self.on_send:
            self.on_send()
        return receipt


class Receipts(unittest.TestCase):
    def setUp(self):
        self.b = Client()
        self.t = self.enterContext(d.DesktopTask(write=True,backend=self.b))
        self.w = self.t.window("w-9","demo.exe",100,title="bound")
        self.other = self.t.window("w-10","demo.exe",100,title="bound")
        self.t.allow_foreground(self.w,actions=["key"],authorized=True)
        self.b.active=9

    def tearDown(self):
        self.b.activate.assert_not_called()

    def error(self, code, fn, *a, **kw):
        with self.assertRaises(d.TaskError) as cm:
            fn(*a,**kw)
        self.assertEqual(cm.exception.code,code)
        return cm.exception.info

    def enter(self, **kw):
        return self.w.perform(FIELD,"key",**{**ENTER,**kw})

    def handoff(self, **kw):
        self.b.fault="input"
        return self.error("input_conflict",self.enter,**kw)["receipt"]

    def resume(self, row, **kw):
        return self.t.resume_verified(row["action_id"],inspected=True,control_returned=True,**kw)

    def test_existing_callback_is_not_replayed_during_interruption(self):
        self.b.fault="input"
        verify=Mock(return_value=True)
        err=self.error("input_conflict",self.w.perform,FIELD,"key",mode="foreground",
                       value="enter",verify=verify)
        self.assertTrue(self.b.state and self.t.paused)
        self.assertEqual(len(self.b.log),1)
        verify.assert_not_called()
        self.assertEqual(err["receipt"]["effect"],"unverified")
        self.assertEqual(self.t.inspect_interruption(),err["receipt"])

    def test_actual_state_and_conflict_are_independent(self):
        previous=self.other.inspect()
        row=self.handoff()
        self.assertEqual((row["dispatch_started"],row["delivery"],row["effect"]),
                         (True,"acknowledged","verified"))
        self.assertEqual((row["conflict_reason"],row["stage"],row["input_source"]),
                         ("input_changed","dispatch","unknown"))
        self.assertTrue(row["interaction_conflict"] and row["requires_inspection"])
        self.assertFalse(row["retry_safe"] or row["can_continue"])
        self.assertTrue(self.t.paused)
        self.assertGreaterEqual(self.b.after,2)
        self.assertFalse(previous._current())
        self.assertIsNone(self.w.latest)
        self.assertEqual(len(self.b.log),1)
        self.assertEqual(self.b.values,["old-1","old-2"])
        self.assertEqual(row,self.t.inspect_interruption())
        for token in ("old-1","enter","bound","field0","editor"):
            self.assertNotIn(token,json.dumps(row))

    def test_receipt_is_a_copy_and_resume_needs_explicit_return(self):
        row=self.handoff()
        row["effect"]="forged"
        self.assertEqual(self.t.inspect_interruption()["effect"],"verified")
        self.error("permission",self.t.resume_verified,row["action_id"],inspected=True)
        self.error("permission",self.t.resume_verified,row["action_id"],control_returned=True)
        self.error("permission",self.t.resume_verified,"stale",control_returned=True,inspected=True)
        self.t.resume(inspected=True)
        self.assertTrue(self.t.paused)
        self.error("permission",lambda:self.t.native)
        self.error("permission",self.other.perform,FIELD,"set_value",**CLEAR)
        ticket=self.t.inspect_interruption()
        self.assertEqual(ticket["action_id"],row["action_id"])
        self.assertEqual(len(self.b.log),1)
        visits=self.b.after
        resumed=self.resume(row)
        self.assertTrue(resumed["can_continue"])
        self.assertGreaterEqual(self.b.after-visits,2)
        self.assertIsNone(self.t.inspect_interruption())
        self.error("permission",self.resume,row)
        self.assertFalse(self.t.paused)
        self.assertEqual(len(self.b.log),1)

    def test_unknown_after_effect_never_becomes_confirmed_or_replayed(self):
        def lost():
            raise OSError("TIMEOUT")
        self.b.on_send=lost
        row=self.error("unknown",self.enter)["receipt"]
        self.assertEqual((row["delivery"],row["effect"]),("unknown","verified"))
        self.assertEqual(self.t.reconcile(row["action_id"])["delivery"],"unknown")
        self.t.resume(inspected=True)
        self.error("permission",self.resume,row)
        self.error("permission",self.enter)
        self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)
        self.assertEqual(self.w.capability(FIELD,"key",mode="foreground",value="enter")["status"],"unknown")
        self.assertEqual(len(self.b.log),1)

    def test_blocked_queue_never_dispatches_next_window(self):
        self.b.fault="input"
        op=Mock()
        jobs=self.t.queue().call("first",self.w,lambda w:self.enter()).call("next",self.other,op)
        err=self.error("input_conflict",jobs.run)
        op.assert_not_called()
        self.assertEqual((err["step"],err["completed"]),("first",[]))
        self.error("permission",self.t.queue().call("new",self.other,op).run)
        op.assert_not_called()
        self.resume(err["receipt"])
        self.assertEqual(len(self.b.log),1)

    def test_only_read_on_explicit_reconcile_and_reject_rollback(self):
        row=self.handoff()
        self.b.state=False
        report=self.t.reconcile(row["action_id"],timeout_ms=45)
        self.assertEqual(report["effect"],"unverified")
        self.assertEqual(report["review_error"],"timeout")
        self.error("verification_failed",self.resume,row,timeout_ms=45)
        self.assertTrue(self.t.paused)
        self.assertEqual(len(self.b.log),1)

    def test_first_observation_cannot_substitute_for_stability(self):
        def rollback(snap):
            if self.b.after==1:
                self.b.state=False
        self.b.on_read=rollback
        row=self.handoff(timeout_ms=200)
        self.assertEqual(row["effect"],"unverified")
        self.assertFalse(row["can_continue"])
        self.assertTrue(self.t.paused)
        self.assertEqual(len(self.b.log),1)

    def test_unchanged_or_preexisting_menu_is_not_credited(self):
        self.b.active=44
        self.b.state=True
        err=self.error("unavailable",self.w.perform,MENU,"expand",mode="background",
                       expect={"expanded":True})
        self.assertEqual(err["evidence"],"already_present")
        self.assertFalse(err["receipt"]["dispatch_started"])
        self.assertFalse(self.b.log or self.t.paused)
        self.b.state=False
        row=self.w.perform(MENU,"expand",mode="background",expect={"expanded":True})["receipt"]
        self.assertTrue(row["can_continue"])
        self.assertEqual((len(self.b.log),row["delivery"],row["effect"]),(1,"confirmed","verified"))

    def test_clear_string_verified_but_none_is_not_an_empty_string(self):
        self.b.active=44
        self.assertEqual(self.w.perform(FIELD,"set_value",**CLEAR)["receipt"]["effect"],"verified")
        self.b.values[0]="old-1"
        def unreadable(snap):
            if len(self.b.log)==2:
                snap["tree"]["children"][0]["children"][1]["value"]=None
        self.b.on_read=unreadable
        info=self.error("verification_failed",self.w.perform,FIELD,"set_value",timeout_ms=200,**CLEAR)
        self.assertEqual(info["receipt"]["effect"],"unverified")
        self.assertEqual((self.b.values,len(self.b.log)),(["","old-2"],2))
        self.assertTrue(self.t.paused)

    def test_request_validation_cannot_renew_deadline(self):
        now=[10.]
        original=d.View._validate
        def slow(*args,**kwargs):
            original(*args,**kwargs)
            if now[0]==10.:
                now[0]=10.31
        def advance(seconds):
            now[0]+=seconds
        with patch.object(d.time,"perf_counter",lambda:now[0]),patch.object(d.time,"sleep",advance), \
                patch.object(d.View,"_validate",side_effect=slow):
            err=self.error("timeout",self.enter,timeout_ms=300)
        self.assertFalse(err["dispatch_started"] or self.b.log or self.b.observations)

    def test_unchanged_edit_does_not_satisfy_a_missing_secondary_condition(self):
        self.b.active=44
        same=dict(expected="old-1",plain=True,mode="background",value="old-1")
        err=self.error("unavailable",self.w.perform,FIELD,"set_value",**same,
                       expect={"value":"old-1","selected":True})
        self.assertEqual(err["delivery"],"not_sent")
        self.assertFalse(err["receipt"]["can_continue"])
        result=self.w.perform(FIELD,"set_value",**same,expect={"value":"old-1","focused":True})
        self.assertEqual((result["status"],result["delivery"]),("already","not_sent"))
        self.assertFalse(self.b.log or self.t.paused)

    def test_input_before_first_review_sample_stops_without_replay(self):
        self.b.active = 44
        self.b.on_send = Mock(side_effect=TimeoutError)
        observe = d.Receipt.observe

        def interrupt(receipt, guard):
            self.assertEqual(receipt.review_mode, "automatic")
            self.b.tick += 1
            return observe(receipt, guard)

        with patch.object(d.Receipt, "observe", interrupt):
            row = self.error("unknown", self.w.perform, MENU, "expand", mode="background",
                             expect={"expanded": True})["receipt"]
        self.assertEqual((row["effect"], row["delivery"], row["samples"]), ("unverified", "unknown", 0))
        self.assertEqual((row["review_error"], row["review_conflict"]), ("input_conflict", "input_changed"))
        self.assertEqual((row["input_source"], row["can_continue"], self.b.after), ("unknown", False, 0))
        self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)
        self.t.resume(inspected=True)
        self.error("permission", self.resume, row)
        stable = self.t.reconcile(row["action_id"])
        self.assertEqual((stable["effect"], stable["delivery"]), ("verified", "unknown"))
        self.assertGreaterEqual(stable["samples"], 2)
        self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)
        self.assertEqual(len(self.b.log), 1)

    def test_unexpanded_sibling_is_readable_but_not_write_coverage(self):
        self.b.active = 44
        snapshot = self.b.snapshot

        def limited(*args):
            doc = snapshot(*args)
            doc["tree"]["children"].append(widget("group", "More", "more", children_count=1))
            return doc

        with patch.object(self.b, "snapshot", limited):
            view = self.w.inspect()
            self.assertTrue(view.partial)
            self.assertTrue(view.one({"id":"more"})["truncated"])
            self.assertEqual(view.one(FIELD)["value"], "old-1")
            self.assertEqual(self.w.capability(MENU, "expand", mode="background")["status"],
                             "insufficient_evidence")
            result = self.error("unavailable", self.w.perform, MENU, "expand", mode="background",
                                expect={"expanded":True})
            self.assertEqual(result["delivery"], "not_sent")
            self.assertFalse(self.b.log)

    def test_omitted_sibling_during_passive_review_cannot_verify(self):
        self.b.active = 44
        self.b.on_send = Mock(side_effect=TimeoutError)
        self.b.on_read = lambda snap: snap["tree"]["children"].append(
            widget("group", "More", "more", children_count=1))
        row = self.error("unknown", self.w.perform, MENU, "expand", mode="background",
                         expect={"expanded":True})["receipt"]
        self.assertEqual((row["delivery"], row["effect"], row["review_error"]),
                         ("unknown", "unverified", "unavailable"))
        again = self.t.reconcile(row["action_id"])
        self.assertEqual((again["effect"], again["review_error"]), ("unverified", "unavailable"))
        self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)
        self.assertEqual(len(self.b.log), 1)

    def test_background_review_stops_on_new_input_without_activation(self):
        self.b.active=44
        def lost():
            raise TimeoutError()
        def changed(_):
            self.b.tick+=1
        self.b.on_send=lost
        self.b.on_read=changed
        row=self.error("unknown",self.w.perform,FIELD,"set_value",**CLEAR)["receipt"]
        self.assertEqual((row["delivery"],row["review_conflict"]),("unknown","input_changed"))
        self.assertEqual(row["effect"],"unverified")
        self.assertEqual((len(self.b.log),self.b.active,self.b.after),(1,44,1))
        self.assertTrue(self.t.paused)

    def _review_fault(self, signal, *, explicit=False, acknowledged=False):
        # Simulate two events in one synchronous observation. The observer
        # fails before it could call guard() again, but the monitor still ran.
        def broken(_):
            if signal=="input_changed":
                self.b.tick+=1
            elif signal=="foreground_changed":
                self.b.active=77
            elif signal=="target_thread_changed":
                self.b.thread+=1
            elif signal=="monitor_failed":
                self.b.input_tick=Mock(side_effect=OSError())
            raise TimeoutError()

        if not explicit:
            self.b.on_read=broken
        if acknowledged:
            row=self.handoff()
        else:
            self.b.active=44
            self.b.on_send=Mock(side_effect=TimeoutError())
            row=self.error("unknown",self.w.perform,FIELD,"set_value",**CLEAR)["receipt"]
        if explicit:
            self.assertEqual(row["effect"],"verified")
            self.b.on_read=broken
            row=self.t.reconcile(row["action_id"])

        self.assertEqual(row["review"],"explicit" if explicit else "automatic")
        self.assertEqual((row["effect"],row["review_error"]),("unverified","timeout"))
        self.assertEqual(row["delivery"],"acknowledged" if acknowledged else "unknown")
        self.assertEqual((len(self.b.log),row["can_continue"]),(1,False))
        self.assertTrue(self.t.paused)
        self.assertIsNone(self.w.latest)
        self.assertEqual(self.t.inspect_interruption(),row)
        return row

    def test_timeout_does_not_hide_input_during_passive_review(self):
        row=self._review_fault("input_changed")
        self.assertTrue(row["interaction_conflict"])
        self.assertEqual((row["review_conflict"],row["stage"]),("input_changed","verify"))
        self.assertTrue(self.t._unconfirmed_dispatch)
        self.t.resume(inspected=True)
        self.error("permission",self.resume,row)
        self.assertTrue(self.t.paused)
        self.assertEqual(len(self.b.log),1)

    def test_timeout_does_not_hide_focus_loss_in_explicit_review(self):
        row=self._review_fault("foreground_changed",explicit=True)
        self.assertEqual((row["review_conflict"],row["conflict_reason"]),
                         ("foreground_changed","foreground_changed"))
        self.assertTrue(self.t._unconfirmed_dispatch)
        self.assertEqual(self.b.active,77)

    def test_monitor_fault_and_observation_error_are_distinct(self):
        row=self._review_fault("monitor_failed")
        self.assertEqual(row["review_conflict"],"monitor_failed")
        self.assertTrue(row["interaction_conflict"])

    def test_snapshot_timeout_only_does_not_invent_an_input_conflict(self):
        row=self._review_fault(None)
        self.assertFalse(row["interaction_conflict"] or row["retired"])
        self.assertIsNone(row["review_conflict"])
        self.b.on_read=None
        fresh=self.t.reconcile(row["action_id"])
        self.assertEqual((fresh["delivery"],fresh["effect"]),("unknown","verified"))
        self.assertIsNone(fresh["review_error"])
        self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)
        self.assertEqual(len(self.b.log),1)

    def _retired_after_failed_read(self, *, explicit):
        row=self._review_fault("target_thread_changed",explicit=explicit,acknowledged=True)
        # The same numeric ID has returned. A known loss of identity is final.
        self.b.thread=8
        self.b.on_read=None
        reads=len(self.b.observations)
        self.t.resume(inspected=True)
        self.error("permission",self.resume,row)
        self.error("permission",self.t.reconcile,row["action_id"])
        self.error("permission",self.other.perform,FIELD,"set_value",**CLEAR)
        self.assertTrue(self.t.paused and row["retired"])
        self.assertEqual((len(self.b.log),len(self.b.observations)),(1,reads))
        self.assertEqual((row["conflict_reason"],row["stage"]),("input_changed","dispatch"))
        self.assertEqual(row["review_conflict"],"target_thread_changed")

    def test_changed_thread_during_failed_automatic_review_is_terminal(self):
        self._retired_after_failed_read(explicit=False)

    def test_changed_thread_during_failed_explicit_review_is_terminal(self):
        self._retired_after_failed_read(explicit=True)

    def test_new_foreground_before_automatic_review_never_replaces_original(self):
        self.b.active=44
        self.b.on_send=Mock(side_effect=TimeoutError())
        old=self.b.front
        # Simulate a handoff in the gap between the two interaction leases.
        def current():
            return 77 if self.t._interruption is not None else old()
        with patch.object(self.b,"front",side_effect=current):
            row=self.error("unknown",self.w.perform,FIELD,"set_value",**CLEAR)["receipt"]
        self.assertEqual((row["review_conflict"],row["samples"]),("foreground_changed",0))
        self.assertEqual((len(self.b.log),self.b.after),(1,0))
        self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)

    def test_focus_change_cannot_mask_concurrent_loss_of_identity(self):
        row=self.handoff()
        def interrupted(_):
            self.b.active=77
            self.b.thread+=1
            raise TimeoutError()
        self.b.on_read=interrupted
        review=self.t.reconcile(row["action_id"])
        self.b.active=9
        self.b.thread=8
        self.b.on_read=None
        self.assertEqual((review["conflict_reason"],review["review_error"]),("input_changed","timeout"))
        self.assertTrue(review["retired"])
        self.error("permission",self.resume,row)
        self.assertTrue(self.t.paused)
        self.assertEqual(len(self.b.log),1)

    def test_second_condition_cannot_mask_an_already_open_menu(self):
        self.b.active=44
        self.b.state=True
        info=self.error("unavailable",self.w.perform,MENU,"expand",mode="background",
                        expect={"expanded":True,"focused":True})
        self.assertEqual(info["evidence"],"already_present")
        self.assertFalse(self.b.log or self.t.paused)

    def test_normal_enter_and_handoff_have_distinct_sequence_and_order(self):
        first=self.enter()["receipt"]
        self.assertEqual(first["order"],["plan","dispatch","acknowledged","observe"])
        self.assertEqual(first["delivery"],"confirmed")
        self.assertTrue(first["can_continue"])
        self.b.state=False
        second=self.handoff()
        self.assertEqual(second["instance"],first["instance"])
        self.assertEqual(second["sequence"],first["sequence"]+1)
        self.assertEqual(second["order"][:2],["plan","dispatch"])
        self.assertEqual(sorted(second["order"][2:-1]),["acknowledged","conflict"])
        self.assertEqual(second["order"][-1],"review")
        self.assertEqual(second["review"],"automatic")
        self.assertFalse(second["can_continue"])
        self.assertEqual(len(self.b.log),2)

    def test_default_condition_cannot_verify_an_unrelated_document(self):
        def retitle():
            self.b.title="new document"
        self.b.on_send=retitle
        row=self.handoff()
        self.assertEqual((row["effect"],row["review_error"]),("unverified","window_changed"))
        self.assertTrue(row["retired"])
        self.assertEqual(self.b.after,0)
        self.assertEqual(len(self.b.log),1)
        self.assertTrue(self.t.paused)
        self.assertEqual(self.b.active,9)

    def test_late_send_never_resets_budget_but_later_explicit_check_can_confirm(self):
        now=[12.]
        def blocked():
            now[0]+=.301
        self.b.on_send=blocked
        with patch.object(d.time,"perf_counter",lambda:now[0]):
            err=self.error("verification_failed",self.enter,timeout_ms=300)
        row=err["receipt"]
        self.assertEqual((err["cause"],row["delivery"],row["samples"]),("timeout","acknowledged",0))
        self.assertTrue(self.t.paused)
        self.assertEqual(self.b.after,0)
        self.assertTrue(self.resume(row)["can_continue"])
        self.assertEqual(len(self.b.log),1)

    def test_preflight_deadline_includes_slow_initial_view(self):
        now=[12.]
        original=self.b.snapshot
        def slow(*args):
            now[0]+=.301
            return original(*args)
        with patch.object(self.b,"snapshot",side_effect=slow),patch.object(d.time,"perf_counter",lambda:now[0]):
            err=self.error("timeout",self.enter,timeout_ms=300)
        self.assertFalse(err["dispatch_started"] or self.b.log)
        self.assertFalse(self.t.paused)

    def test_automatic_review_spends_only_remainder(self):
        now=[0.]
        def advance(seconds):
            now[0]+=seconds
        self.b.on_send=lambda:advance(.20)
        with patch.object(d.time,"perf_counter",lambda:now[0]),patch.object(d.time,"sleep",advance):
            row=self.handoff(timeout_ms=300)
        self.assertAlmostEqual(now[0],.3)
        self.assertEqual(row["review_error"],"timeout")
        self.assertEqual(row["effect"],"unverified")
        self.assertTrue(self.t.paused)
        self.assertGreater(row["samples"],0)
        self.assertLessEqual(self.b.observations[1][-1],100)
        self.assertEqual(len(self.b.log),1)

    def test_late_stable_read_cannot_complete_or_extend_budget(self):
        now=[0.]
        def advance(seconds):
            now[0]+=seconds
        def late(_):
            if now[0]>=.130:
                advance(.3)
        self.b.on_read=late
        with patch.object(d.time,"perf_counter",lambda:now[0]),patch.object(d.time,"sleep",advance):
            err=self.error("verification_failed",self.enter,timeout_ms=300)
        self.assertEqual(err["cause"],"timeout")
        self.assertEqual(err["receipt"]["effect"],"unverified")
        self.assertTrue(self.t.paused)
        self.assertEqual(len(self.b.log),1)

    def test_insufficient_stability_budget_refused_before_send(self):
        for ms in (1,100,130):
            self.error("timeout",self.enter,timeout_ms=ms)
        for ms in (True,0,60001):
            self.error("not_sent",self.enter,timeout_ms=ms)
        self.assertFalse(self.b.log or self.t.paused)

    def test_stale_or_unsafe_review_is_not_success(self):
        def corrupt(snap,case):
            children=snap["tree"]["children"]
            if case=="partial":
                snap["complete"]=False
            elif case=="virtual":
                snap["visible_only"]=True
            elif case=="protected":
                children[-1]["states"].append("protected")
            elif case=="ambiguous":
                children.append(deepcopy(children[-1]))
            elif case=="recycled":
                snap["snapshot_id"]="s1"
            elif case=="truncated":
                children[-1]["subtree_truncated"]=True
            elif case=="wrong_owner":
                snap["window"]["id"]="w-10"

        for case,code in (("partial","unavailable"),("virtual","unavailable"),("protected","permission"),
                          ("ambiguous","ambiguous"),("recycled","unavailable"),("truncated","unavailable"),
                          ("wrong_owner","window_changed")):
            with self.subTest(case=case),d.DesktopTask(write=True,backend=Client()) as t:
                b=t.backend
                w=t.window("w-9","demo.exe",100,title="bound")
                t.allow_foreground(w,actions=["key"],authorized=True)
                b.active=9
                b.fault="input"
                b.on_read=lambda snap:corrupt(snap,case)
                row=self.error("input_conflict",w.perform,FIELD,"key",**ENTER)["receipt"]
                self.assertEqual((row["effect"],row["review_error"]),("unverified",code))
                self.assertTrue(t.paused)
                self.assertEqual(len(b.log),1)
                b.activate.assert_not_called()

    def test_effect_is_bound_to_original_expectation(self):
        target=deepcopy(EDITOR)
        condition={"selected":True}
        def mutate():
            target["id"]="different"
            condition["selected"]=False
        self.b.on_send=mutate
        row=self.handoff(observe=target,expect=condition)
        self.assertEqual(row["effect"],"verified")
        self.assertEqual(self.resume(row)["effect"],"verified")
        self.assertEqual(len(self.b.log),1)

    def test_recheck_does_not_accept_unacknowledged_or_empty_response(self):
        for answer in (None,{},{"ok":False},{"delivery":"unknown"},{"status":"failed"},{"success":False}):
            with self.subTest(answer=answer),d.DesktopTask(write=True,backend=Client()) as t:
                b=t.backend
                w=t.window("w-9","demo.exe",100,title="bound")
                send=b.send
                def incomplete(*args):
                    send(*args)
                    return answer
                with patch.object(b,"send",side_effect=incomplete):
                    row=self.error("unknown",w.perform,FIELD,"set_value",**CLEAR)["receipt"]
                self.assertEqual((row["delivery"],row["effect"]),("unknown","verified"))
                self.error("permission",t.resume_verified,row["action_id"],inspected=True,control_returned=True)
                t.resume(inspected=True)
                self.assertTrue(t.paused and t._unconfirmed_dispatch)
                self.assertEqual(len(b.log),1)

    def test_lost_call_cancellation_cannot_replay(self):
        def cancel():
            raise KeyboardInterrupt()
        self.b.on_send=cancel
        with self.assertRaises(KeyboardInterrupt):
            self.enter()
        self.t.resume(inspected=True)
        self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)
        row=self.t.inspect_interruption()
        self.assertEqual((row["dispatch_started"],row["delivery"]),(True,"unknown"))
        self.error("permission",self.resume,row)
        self.error("permission",self.enter)
        self.assertEqual(len(self.b.log),1)

    def test_enter_when_result_already_visible_has_no_causal_evidence(self):
        self.b.state=True
        err=self.error("unavailable",self.enter)
        self.assertEqual(err["evidence"],"already_present")
        self.assertEqual(err["receipt"]["effect"],"unverified")
        self.assertFalse(self.b.log or self.t.paused)

    def test_unavailable_monitor_on_dispatch_does_not_disable_guard(self):
        def fail():
            self.b.input_tick=Mock(side_effect=OSError())
        self.b.on_send=fail
        row=self.error("input_conflict",self.enter)["receipt"]
        self.assertEqual((row["conflict_reason"],row["samples"]),("monitor_failed",0))
        self.assertTrue(self.t.paused)
        self.assertEqual(len(self.b.log),1)

    def test_legacy_return_and_last_receipt_remain_separate(self):
        self.b.active=44
        self.assertIsNone(self.t.last_receipt())
        self.assertEqual(self.w.perform(FIELD,"set_value",expected="old-1",value="x",plain=True,
                                        mode="background"),
                         {"status":"verified","delivery":"confirmed","mode":"background"})
        original=self.t.last_receipt()
        self.assertTrue(original["can_continue"])
        self.assertEqual((original["dispatch_started"],original["sequence"]),(True,1))
        original["effect"]="tampered"
        self.assertEqual(self.t.last_receipt()["effect"],"verified")
        self.w.perform(FIELD,"set_value",expected="x",value="new",plain=True)
        self.assertEqual(self.t.last_receipt()["sequence"],1)
        result=self.w.perform(FIELD,"set_value",expected="x",value="x",plain=True,mode="background")
        self.assertEqual(result,{"status":"already","delivery":"not_sent"})
        self.assertFalse(self.t.last_receipt()["dispatch_started"])
        self.assertEqual(self.t.last_receipt()["sequence"],2)
        self.assertIsNone(self.t.inspect_interruption())

    def test_preflight_conflict_never_reads_effect_or_resends(self):
        original=self.b.snapshot
        def during_preflight(*args):
            self.b.tick+=1
            return original(*args)
        with patch.object(self.b,"snapshot",side_effect=during_preflight):
            row=self.error("input_conflict",self.enter)["receipt"]
        self.assertEqual((row["stage"],row["delivery"],row["samples"]),("preflight","not_sent",0))
        self.assertFalse(self.b.log)
        self.assertTrue(self.t.paused)
        self.error("permission",self.resume,row)
        self.t.resume(inspected=True)
        self.assertFalse(self.b.log or self.t.paused)
        self.assertIsNone(self.t.inspect_interruption())

    def test_user_switch_not_auto_reviewed_and_no_focus_reclaim(self):
        self.b.fault="focus"
        row=self.error("input_conflict",self.enter)["receipt"]
        self.assertEqual((row["conflict_reason"],row["stage"],row["samples"]),
                         ("foreground_changed","dispatch",0))
        self.assertTrue(self.b.state)
        self.assertTrue(self.t.paused)
        self.error("verification_failed",self.resume,row)
        self.assertEqual(self.b.active,77)
        self.assertEqual(self.b.after,0)
        self.b.active=9
        self.assertTrue(self.resume(row)["can_continue"])
        self.assertEqual(len(self.b.log),1)

    def test_missing_native_return_and_user_input_are_both_preserved(self):
        def changed():
            self.b.tick+=1
            raise TimeoutError()
        self.b.on_send=changed
        err=self.error("unknown",self.enter)
        row=err["receipt"]
        self.assertEqual((row["code"],row["cause"],row["delivery"]),("unknown","timeout","unknown"))
        self.assertEqual((row["conflict_reason"],row["stage"]),("input_changed","dispatch"))
        self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)
        self.assertEqual(self.b.log,[("@s1:e1",14,True)])
        self.assertEqual(row["effect"],"verified")

    def test_verify_phase_input_stops_after_one_read(self):
        def bump(_):
            self.b.tick+=1
        self.b.on_read=bump
        row=self.error("input_conflict",self.enter)["receipt"]
        self.assertEqual((row["stage"],row["delivery"],row["effect"]),("verify","acknowledged","unverified"))
        self.assertEqual((self.b.after,len(self.b.log)),(1,1))
        self.assertTrue(self.t.paused)

    def test_again_interrupted_during_automatic_and_explicit_review(self):
        def bump(_):
            self.b.tick+=1
        self.b.on_read=bump
        row=self.handoff()
        self.assertEqual((row["effect"],row["review_error"],row["review_conflict"]),
                         ("unverified","input_conflict","input_changed"))
        self.error("verification_failed",self.resume,row)
        self.assertTrue(self.t.paused)
        self.assertEqual((self.b.after,len(self.b.log)),(2,1))
        self.b.on_read=None
        self.resume(row)
        self.assertEqual(len(self.b.log),1)

    def test_notification_cannot_authorize_other_task_or_second_handoff(self):
        row=self.handoff()
        with d.DesktopTask(write=True,backend=Client()) as other:
            self.error("permission",other.resume_verified,row["action_id"],inspected=True,control_returned=True)
        self.resume(row)
        self.b.state=False
        row2=self.handoff()
        self.assertNotEqual(row2["action_id"],row["action_id"])
        self.error("permission",self.resume,row)
        self.assertEqual((self.t.inspect_interruption()["action_id"],len(self.b.log)),(row2["action_id"],2))

    def test_changed_title_then_restored_retires_interruption(self):
        row=self.handoff()
        self.b.title="second"
        self.t.windows("demo.exe")
        self.b.title="bound"
        self.assertTrue(self.t.inspect_interruption()["retired"])
        self.error("permission",self.resume,row)
        self.t.resume(inspected=True)
        self.assertTrue(self.t.paused)
        self.assertEqual(len(self.b.log),1)

    def test_process_replaced_after_conflict_never_reviews_other_window(self):
        def replace():
            self.b.instance+=1
        self.b.on_send=replace
        err=self.error("verification_failed",self.enter)
        row=err["receipt"]
        self.assertTrue(row["retired"] and self.t.paused)
        self.assertEqual((row["cause"],self.b.after,len(self.b.log)),("window_changed",0,1))
        self.b.instance-=1
        self.error("permission",self.resume,row)

    def test_target_thread_changed_is_not_self_input(self):
        def replace():
            self.b.thread+=1
        self.b.on_send=replace
        row=self.error("input_conflict",self.enter)["receipt"]
        self.assertTrue(row["retired"])
        self.assertEqual((row["conflict_reason"],self.b.after),("target_thread_changed",0))
        self.assertEqual(len(self.b.log),1)
        self.error("permission",self.resume,row)

    def test_target_identity_must_survive_recheck(self):
        row=self.handoff()
        def changed(snap):
            snap["tree"]["children"][-1]["name"]="replacement"
        self.b.on_read=changed
        err=self.error("verification_failed",self.resume,row)
        self.assertEqual(err["receipt"]["review_error"],"window_changed")
        self.assertTrue(self.t.paused and self.t.inspect_interruption()["retired"])
        self.b.on_read=None
        self.error("permission",self.resume,row)
        self.assertEqual(len(self.b.log),1)

    def test_reauthorization_and_healthy_monitor_required(self):
        row=self.handoff()
        grants=self.t.grants.copy()
        self.t.grants.clear()
        self.assertEqual(self.error("verification_failed",self.resume,row)["receipt"]["review_error"],"permission")
        self.t.grants.update(grants)
        with patch.object(self.b,"input_tick",side_effect=OSError()):
            review=self.error("verification_failed",self.resume,row)["receipt"]
        self.assertEqual(review["review_conflict"],"monitor_failed")
        self.assertTrue(self.t.paused)
        self.assertEqual(len(self.b.log),1)

    def test_pending_checkpoint_and_save_take_precedence(self):
        row=self.handoff()
        self.t._pending_recovery=(("file","plan"),frozenset({"step"}))
        self.error("permission",self.resume,row)
        self.t.resume(inspected=True)
        self.assertTrue(self.t._pending_recovery and self.t.paused)
        self.t._pending_recovery=None
        self.t.counts["save_pending"]=1
        self.error("permission",self.resume,row)
        self.assertTrue(self.t.paused)
        self.error("permission",setattr,self.t,"paused",False)
        self.assertEqual(len(self.b.log),1)

    def test_callback_and_transient_evidence_never_run(self):
        callback=Mock()
        for bad in (dict(verify=callback),dict(before_send=callback),dict(local=True),
                    dict(expect={"focused":False}),dict(expect={}),dict(expect={"name":"Opened"}),
                    dict(expect={"value":None}),dict(expect={"states":["unchecked"]}),
                    dict(observe={"role":"group"}),dict(observe={"id":"editor"})):
            with self.subTest(args=bad):
                self.error("not_sent",self.enter,**bad)
        callback.assert_not_called()
        self.assertFalse(self.b.log or self.b.observations)
        for field in ("ref_id","observation"):
            self.error("window_changed",self.enter,expect={field:"expired"})
            self.t.resume(inspected=True)
        self.assertFalse(self.b.log or self.b.observations)

    def test_read_permission_and_bound_title_are_mandatory(self):
        with d.DesktopTask(backend=self.b) as t:
            w=t.window("w-9","demo.exe",100,title="bound")
            self.error("permission",w.perform,FIELD,"set_value",**CLEAR)
            self.error("not_sent",w.perform,FIELD,"set_value",**{**CLEAR,"mode":"read"})
        w=self.t.window("w-9","demo.exe",100)
        self.error("not_sent",w.perform,FIELD,"set_value",**CLEAR)
        self.assertFalse(self.b.log or self.b.observations)

    def test_cannot_substitute_other_effect_for_plain_edit(self):
        for bad in (dict(expect={"value":"forged"}),dict(expect={"focused":True}),
                    dict(observe=EDITOR),dict(local=False)):
            with self.subTest(args=bad):
                self.error("not_sent",self.w.perform,FIELD,"set_value",**{**CLEAR,**bad})
        self.assertFalse(self.b.log or self.b.observations)


@unittest.skipUnless(sys.platform=="win32" and os.getenv("GS_DESKTOP_LIVE_TEST")=="1", "opt-in pair")
class NativeReceipts(unittest.TestCase):
    """Only our temporary pair. Never inject a key or focus either window."""
    def exercise(self, lost, *, handoff=False, fail_read=False, before_sample=False):
        from test_desktop_readonly_review import ExactTitleWindows
        with ExactTitleWindows.pair(self) as (task,root,_,_,pair,a,b,_,finish):
            win = task.attach_exact(pair[a])
            task.attach_exact(pair[b])
            target = dict(id="102",role="checkbox",name="Preview")
            send = task.backend.send
            sent = changed = False
            if handoff:
                # Preserve real ticks. An additional high bit models a change
                # before or during the first passive read. No OS input.
                tick = task.backend.input_tick
                snapshot = task.backend.snapshot

                def read(*args):
                    nonlocal changed
                    result = snapshot(*args)
                    if sent:
                        changed = True
                        if fail_read:
                            raise TimeoutError()
                    return result

                if before_sample:
                    observe = d.Receipt.observe

                    def interrupt(receipt, guard):
                        nonlocal changed
                        self.assertTrue(sent and receipt.review_mode == "automatic")
                        changed = True
                        return observe(receipt, guard)

                    self.enterContext(patch.object(d.Receipt, "observe", interrupt))
                else:
                    self.enterContext(patch.object(task.backend,"snapshot",read))
                self.enterContext(patch.object(task.backend,"input_tick",lambda:tick()+(changed<<32)))

            def dispatch(*args):
                nonlocal sent
                response = send(*args)
                sent = True
                if lost:
                    # Lose the return only after the actual DLL call completed.
                    raise TimeoutError()
                return response

            with patch.object(task.backend,"send",side_effect=dispatch) as spy:
                def check():
                    return win.perform(target,"check",mode="background",expect={"states":["checked"]})
                if lost:
                    with self.assertRaises(d.TaskError) as failure:
                        check()
                    row = failure.exception.info["receipt"]
                    self.assertEqual((failure.exception.code,row["delivery"]),("unknown","unknown"))
                    task.resume(inspected=True)
                    with self.assertRaises(d.TaskError):
                        task.resume_verified(row["action_id"],inspected=True,control_returned=True)
                    self.assertTrue(task.paused)
                else:
                    row = check()["receipt"]
                    self.assertEqual(row["delivery"],"confirmed")
                    self.assertFalse(task.paused)
                self.assertEqual(row["can_continue"],not lost)
                self.assertEqual(spy.call_count,1)
            finish()
            def events(side):
                file = root/(side+".events")
                return file.read_text().splitlines() if file.exists() else []
            self.assertEqual((events("A"),events("B")),(["102/A-Preview/1/2/2"],[]))
            print("GS receipt",json.dumps(dict(lost=lost,delivery=row["delivery"],effect=row["effect"],
                                                handoff=handoff,fail_read=fail_read,samples=row["samples"],
                                                review_error=row["review_error"],conflict=row["review_conflict"],
                                                paused=task.paused,sent=spy.call_count,activations=0,
                                                events=[events("A"),events("B")])))
            if handoff:
                self.assertTrue(changed)
                self.assertEqual(row["effect"],"unverified")
                if before_sample:
                    self.assertEqual(row["samples"], 0)
                self.assertEqual(row["review_error"],"timeout" if fail_read else "input_conflict")
                self.assertEqual(row["review_conflict"],"input_changed")
            else:
                self.assertEqual(row["effect"],"verified",
                                 (row["review_error"],row["review_conflict"],row["samples"]))
                self.assertIsNone(row["review_error"])
                self.assertIsNone(row["review_conflict"])
                self.assertGreaterEqual(row["samples"],2)

    def test_background_ack(self):
        self.exercise(False)

    def test_background_lost_return(self):
        self.exercise(True)

    def test_lost_return_then_input_before_first_review_sample(self):
        self.exercise(True, handoff=True, before_sample=True)

    def test_lost_return_then_input_during_review(self):
        self.exercise(True,handoff=True)

    def test_lost_return_then_concurrent_input_and_timeout(self):
        self.exercise(True,handoff=True,fail_read=True)
