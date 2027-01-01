"""Window queue, indexed observations, journal and writer exclusion regressions."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_desktop_task import Fake, d

SCRIPTS = Path(__file__).parent / "skills" / "gs-agent-desktop" / "scripts"
with patch.object(sys,"path",[str(SCRIPTS), *sys.path]):
    import desktop_queue
    import desktop_series as series


class Panels(Fake):
    def __init__(self):
        super().__init__()
        self.checks = [False,False]
        self.group = "document"
        self.thread_focus = 400
        self.sent = []
        self.instead = None

    def series(self, scope, mode, payload, pulse=None):
        rows = payload["rows"]

        def tickets():
            return [dict(hwnd=i+1,window=9,pid=100,kind="checkbox",checked=v,
                         group=self.group,focus=self.thread_focus) for i,v in enumerate(self.checks)]

        if mode == 0:
            return {"targets":tickets()}
        if mode == 3:
            # Local UIA reads and full snapshots must describe the same
            # fixture, including controls renamed between checkpoint attempts.
            keys = [self.field_id(i) for i in range(len(self.values))]
            return {"fields":[dict(id=r["id"],proof=self.group,value=self.values[keys.index(r["id"])])
                              for r in rows]}
        if mode == 1:
            assert [r["target"] for r in rows] == tickets()
        n = 0
        for i,r in enumerate(rows):
            if mode == 2:
                idx = int(r["id"][-1])
                if self.values[idx] != r["old"]:
                    raise ValueError("STALE")
                target, goal = self.values, r["new"]
            else:
                idx, target, goal = i,self.checks,r["want"]
            if not pulse(i,0):
                raise ValueError("gate failed")
            if target[idx] != goal:
                if not pulse(i,1):
                    raise ValueError("journal rejected")
                self.sent.append(idx)
                n += 1
                if self.fault == "lost":
                    raise ValueError("timeout")
                target[idx] = goal
                if self.fault == "delivered":
                    raise ValueError("timeout")
                if self.fault == "changed":
                    self.active = 31
            if not pulse(i,2):
                raise ValueError("paused")
        if self.fault == "late":
            self.checks[0] = not self.checks[0]
        return dict(writes=n,observations=2,targets=tickets(),field_reads=3*n,field_queries=3*n,receipt_reads=0,
                    preflight_us=1,dispatch_us=1,verify_us=1)


class SeriesTests(unittest.TestCase):
    def setUp(self):
        self.b = Panels()
        self.t = self.enterContext(d.DesktopTask(write=True,backend=self.b))
        self.w = self.t.window("w-9","demo.exe",100)
        self.v = self.t.window("w-11","demo.exe",100)
        self.file = Path(self.enterContext(tempfile.TemporaryDirectory()))/"journal.json"
        self.q = dict(id="field0",name="Name",within={"name":"G0"})
        self.edits = [(self.q,"old-1","new-1"), ({"id":"field1","name":"Name"},"old-2","new-2")]

    def error(self, code, f, *args, **kwargs):
        with self.assertRaises(d.TaskError) as e:
            f(*args, **kwargs)
        self.assertEqual(e.exception.code, code)
        return e.exception.info

    def test_query_cache_is_local_and_caller_safe(self):
        v = self.w.inspect()
        r = v.one(self.q)
        r["states"].append("disabled")
        r["path"].clear()
        seen = v.cache_info()["visits"]
        self.assertNotIn("disabled",v.one(self.q)["states"])
        self.assertEqual(v.cache_info()["visits"],seen)
        self.assertEqual(v.cache_info()["hits"],1)
        self.b.values[0] = "moved"
        self.assertEqual(self.w.inspect().one(self.q)["value"],"moved")
        self.assertEqual(v.one(self.q)["value"],"old-1")
        self.assertIs(self.w,self.t.window("w-9","demo.exe",100))
        self.error("window_changed",self.v.locate,v,self.q)

    def test_ambiguity_is_not_cached_across_snapshots(self):
        self.assertEqual(self.w.inspect().query({"name":"Name"})["count"],2)
        self.assertEqual(self.b.log,[])
        self.b.fault="partial"
        self.error("unavailable",self.w.replace_text,self.q,"old-1","x",mode="background")
        self.assertEqual(self.b.log,[])

    def test_local_reads_reuse_root_only(self):
        for value in ["one","two"]:
            self.b.values[0] = value
            v=self.w.refresh({"id":"g0"})
            self.assertEqual(v.one({"id":"field0"})["value"],value)
        self.assertEqual(self.t.counts["root_cache_hits"],1)
        self.assertEqual(len(self.b.observations),3)
        self.error("window_changed",self.w.refresh,{"id":"g1"})
        self.assertIsNone(self.w.latest)

    def test_fields_reread_and_reject_replacement(self):
        panel=series.FieldPanel(self.w,[self.q])
        self.b.values[0]="changed"
        self.assertEqual(panel.read(),{"field0":"changed"})
        self.b.group="replaced"
        self.error("window_changed",panel.read)
        self.assertFalse(self.b.sent)

    def test_cooperative_round_robin(self):
        log=[]
        panel=series.FieldPanel(self.w,[self.q])
        def update(win):
            log.append(win.hwnd)
            return win.replace_text(self.q,"old-1","x",mode="background")
        queue=self.t.queue()
        queue.wait_panel("ready",panel,lambda a:a["field0"]=="x",timeout_ms=800)
        queue.call("after",self.w,lambda w:log.append(w.hwnd))
        queue.call("update",self.v,update)
        result=queue.run()
        self.assertEqual(log,[11,9])
        self.assertEqual(result["ready"]["polls"],2)
        self.assertEqual(len(self.b.log),1)
        self.error("permission",queue.run)

    def test_queued_timeout_and_order(self):
        queue=self.t.queue()
        queue.wait("never",self.w,self.q,lambda n:False,timeout_ms=25)
        queue.call("blocked",self.w,lambda w:self.fail("wait bypassed"))
        queue.call("other",self.v,lambda w:None)
        r=self.error("timeout",queue.run)
        self.assertEqual(r["step"],"never")
        self.assertEqual(r["completed"],["other"])

    def test_conflict_stops_all_lanes(self):
        self.b.fault="changed"
        queue=self.t.queue()
        queue.call("one",self.w,lambda w:series.native_renames(w,self.edits,self.file,apply=True))
        queue.call("two",self.v,lambda w:self.fail("second lane ran"))
        r=self.error("unknown",queue.run)
        self.assertEqual(r["cause"],"input_conflict")
        self.assertTrue(self.t.paused)
        self.assertEqual(self.b.sent,[0])

    def test_single_writer_rejects_reentry(self):
        self.b.active=9
        self.t.allow_foreground(self.w,actions=["focus"],authorized=True)
        with d._exclusive():
            self.error("input_conflict",self.w.perform,self.q,"focus",mode="foreground")
        self.assertFalse(self.b.log)

    @unittest.skipUnless(os.name=="nt","Windows session mutex")
    def test_writer_excludes_other_process(self):
        code = """import sys
sys.path.insert(0,sys.argv[1])
import desktop_task as d
try:
    with d._exclusive(): pass
except d.TaskError as e:
    sys.exit(0 if e.code=="input_conflict" else 2)
sys.exit(1)"""
        with d._exclusive():
            child=subprocess.run([sys.executable,"-I","-B","-c",code,str(SCRIPTS)],timeout=10,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
            self.assertEqual(child.returncode,0)

    def test_dry_run_duplicate_and_protected(self):
        self.assertEqual(series.native_renames(self.w,self.edits,self.file)["writes"],0)
        self.error("not_sent",series.native_renames,self.w,self.edits*2,self.file)
        self.b.fault="protected"
        self.error("unsupported",series.native_renames,self.w,self.edits,self.file)
        self.assertFalse(self.file.exists())
        self.assertFalse(self.b.sent)

    def test_series_resolves_observed_pending_without_replay(self):
        self.b.fault="delivered"
        self.error("unknown",series.native_renames,self.w,self.edits,self.file,apply=True)
        self.assertNotIn("old-1",self.file.read_text())
        self.t.resume(inspected=True)
        self.b.fault=None
        report=series.native_renames(self.w,self.edits,self.file,apply=True)
        self.assertEqual((report["writes"],self.b.sent),(1,[0,1]))
        self.assertEqual(series.native_renames(self.w,self.edits,self.file,apply=True)["writes"],0)
        self.assertEqual(self.b.sent,[0,1])

    def test_unknown_delivery_not_replayed(self):
        self.b.fault="lost"
        self.error("unknown",series.native_renames,self.w,self.edits,self.file,apply=True)
        self.t.resume(inspected=True)
        self.error("unknown",series.native_renames,self.w,self.edits,self.file,apply=True)
        self.assertEqual(self.b.sent,[0])

    def test_panel_allows_new_local_focus_but_not_new_document(self):
        panel=series.CheckboxPanel(self.w,[1,2])
        self.b.thread_focus=500
        self.assertEqual(panel.set([True,True],self.file,apply=True)["writes"],2)
        self.assertEqual(panel.set([True,True],self.file,apply=True)["writes"],0)
        self.b.group="other"
        self.error("window_changed",panel.read)
        self.assertEqual(self.b.sent,[0,1])

    def test_stale_state_and_wrong_plan(self):
        panel=series.CheckboxPanel(self.w,[1,2])
        self.b.checks[0]=True
        self.error("window_changed",panel.set,[False,True],self.file,apply=True)
        self.assertFalse(self.b.sent)
        self.b.group="other"
        self.error("window_changed",panel.set,[True,True],self.file,apply=True)

    def test_late_change_is_not_success(self):
        panel=series.CheckboxPanel(self.w,[1,2])
        self.b.fault="late"
        self.error("verification_failed",panel.set,[True,True],self.file,apply=True)
        self.assertTrue(self.t.paused)
        self.assertEqual(self.b.sent,[0,1])

    def test_initial_read_returns_a_value_without_a_snapshot(self):
        panel = series.FieldPanel(self.w, [self.q])
        self.assertEqual(panel.initial, {"field0":"old-1"})
        panel.initial["field0"] = "bogus"
        self.assertEqual(self.w.read_plain(self.q), "old-1")
        self.assertEqual(panel.read(), {"field0":"old-1"})
        self.assertFalse(self.b.observations)
        self.assertEqual(self.t.counts["field_reads"], 3)
        self.error("not_sent", self.w.read_plain, {"name":"Name"})
        self.error("not_sent", self.w.read_plain, dict(self.q, id="x"*513))
        self.error("not_sent", self.w.read_plain, dict(self.q, has={"role":"image"}))
        self.assertFalse(self.b.log)

    def test_read_only_narrow_scope_and_wrong_title(self):
        win=self.t.window("w-9","demo.exe",100,title="other")
        self.error("window_changed",win.read_plain,self.q)
        with patch.object(self.b,"series",return_value={"fields":[{"id":"field0","proof":"a","value":"\ufffc"}]}):
            self.error("window_changed",self.w.read_plain,self.q)
        with patch.object(self.b,"series",side_effect=ValueError("POLICY_DENIED")):
            self.error("policy_denied",self.w.read_plain,self.q)
        self.assertFalse(self.b.observations)

    def test_local_dry_run_and_protected_preflight(self):
        self.b.local_fields=True
        q=dict(self.q,role="textfield")
        self.assertEqual(self.w.replace_text(q,"old-1","next")["status"],"planned")
        self.error("unsupported",self.w.replace_text,q,"old-1","\ufffc",mode="background")
        self.b.fault="protected"
        self.error("permission",self.w.replace_text,{"id":"field0"},"old-1","next",mode="background",local=True)
        self.assertFalse(self.b.log)

    def test_field_change_inside_before_send(self):
        self.b.local_fields=True
        q=dict(self.q,role="textfield")
        self.error("window_changed",self.w.replace_text,q,"old-1","next",mode="background",
                   before_send=lambda:setattr(self.b,"group","different"))
        self.assertFalse(self.b.log)
        self.assertTrue(self.t.paused)

    def test_guarded_readback_discards_stale_snapshot(self):
        self.b.local_fields=True
        q=dict(self.q,role="textfield")
        receipt=self.w.replace_text(q,"old-1","next",mode="background")
        self.assertEqual(receipt["status"],"verified")
        self.assertEqual(len(self.b.observations),1)
        self.assertIsNone(self.w.latest)
        self.assertEqual(len(self.b.log),1)
        self.assertGreaterEqual(self.t.counts["field_reads"],3)
        self.assertEqual(self.t.counts["receipt_reads"],0)

    def test_custom_verifier_keeps_full_observation(self):
        self.b.local_fields=True
        q=dict(self.q,role="textfield")
        self.w.replace_text(q,"old-1","next",mode="background",verify=lambda x:x["value"]=="next")
        self.assertEqual(self.t.counts["field_reads"],0)
        self.assertEqual(len(self.b.observations),2)

    def _responses(self, *values):
        items=[{"fields":[dict(id="field0",value=v,proof=p)]} for v,p in values]
        def sample(scope,mode,payload):
            self.assertEqual(mode,3)
            return items.pop(0) if len(items)>1 else items[0]
        return patch.object(self.b,"series",side_effect=sample)

    def test_late_delivery_only_polls(self):
        self.b.local_fields=True
        with self._responses(("old-1","p"),("old-1","p"),("next","p")):
            self.w.replace_text(self.q,"old-1","next",mode="background",local=True)
        self.assertEqual(len(self.b.log),1)
        self.assertGreaterEqual(self.t.counts["field_reads"],4)

    def test_replacement_or_rollback_stops_the_task(self):
        self.b.local_fields=True
        for late in [("next","new-element"),("old-1","p"),("normalized","p")]:
            with self.subTest(late=late), self._responses(("old-1","p"),("next","p"),late):
                self.b.values[0]="old-1"
                self.b.log.clear()
                info=self.error("verification_failed",self.w.replace_text,self.q,"old-1","next",
                                mode="background",local=True)
                self.assertEqual(info["delivery"],"acknowledged")
                self.assertTrue(info["recheck_before_retry"] and self.t.paused)
                self.assertEqual(len(self.b.log),1)
                self.t.resume(inspected=True)

    def test_exact_native_receipt_needs_an_independent_read(self):
        self.b.local_fields=True
        receipt={"action":"set-value", "disposition":{"delivery":"delivered_verified","retry":"unsafe"},
                 "steps":[{"outcome":"succeeded","verified":True,"label":"SetValue"}],
                 "details":{"verification_scope":"element_value"},
                 "post_state":{"role":"textfield","enabled":True,"offscreen":False,"value":"next"}}
        with patch.object(self.b,"send",return_value=receipt) as send:
            # The live editor stayed unchanged. The receipt cannot mask a rollback.
            self.error("verification_failed",self.w.replace_text,self.q,"old-1","next",
                       mode="background",local=True)
            send.assert_called_once()
        self.assertEqual(self.t.counts["field_reads"],2)
        self.assertEqual(self.t.counts["receipt_reads"],1)

    def test_local_timeout_never_replays(self):
        self.b.local_fields=True
        self.b.fault="ignored"
        self.error("verification_failed",self.w.replace_text,self.q,"old-1","next",
                   mode="background",timeout_ms=170,local=True)
        self.assertEqual(len(self.b.log),1)
        self.assertTrue(self.t.paused)

    def test_local_counters_and_missing_evidence(self):
        send=self.b.series
        def missing(*args):
            r=send(*args)
            r["field_reads"]=1
            return r
        with patch.object(self.b,"series",side_effect=missing):
            self.error("verification_failed",series.native_renames,self.w,self.edits,self.file,apply=True)
        self.assertTrue(self.t.paused)
        self.assertEqual(self.b.sent,[0,1])
        self.t.resume(inspected=True)
        self.assertEqual(series.native_renames(self.w,self.edits,self.file,apply=True)["writes"],0)

    def test_checkboxes_require_matching_native_identity(self):
        q={"id":"1","name":"Preview","role":"checkbox"}
        with patch.object(self.b,"series",return_value={"targets":[dict(id=1,name="Other")]}):
            self.error("window_changed",series.CheckboxPanel.locate,self.w,[q])
        self.error("not_sent",series.CheckboxPanel.locate,self.w,[q,q])
        self.assertFalse(self.b.observations)
        self.assertFalse(self.b.sent)

    def test_original_receipt_cannot_confirm_before_late_rollback(self):
        # A lookup begun immediately after the receipt can still be reading
        # the previous renderer frame when it finishes. Gate its start time.
        from types import SimpleNamespace
        now=[0.]
        def advance(sec):
            now[0]+=sec
        clock=SimpleNamespace(monotonic=lambda:now[0], sleep=advance)
        seen=[]
        def sample(scope,mode,payload):
            seen.append(now[0])
            value="old-1" if now[0]>=.1 else "next"
            advance(.055)
            return {"fields":[dict(id="field0",proof="same",value=value)]}
        receipt=dict(disposition={"delivery":"delivered_verified"},
                     details={"verification_scope":"element_value"},post_state={"value":"next"})
        with patch.object(series,"time",clock), patch.object(self.b,"series",side_effect=sample):
            self.error("verification_failed",series._confirm,self.w,self.q,
                       {"proof":"same","value":"old-1"},"next",lambda:None,3000,receipt)
        self.assertEqual(len(seen),1)
        self.assertGreaterEqual(seen[0],.130)

    def test_unachievable_deadline_fails_before_sending(self):
        self.b.local_fields=True
        self.error("timeout",self.w.replace_text,self.q,"old-1","next",mode="background",
                   local=True,timeout_ms=130)
        self.error("timeout",series.native_renames,self.w,self.edits,self.file,apply=True,timeout_ms=100)
        self.assertFalse(self.file.exists() or self.b.log or self.b.sent)

    def test_no_id_requires_exact_unique_name(self):
        selector={"role":"textfield","name":"Name"}
        with patch.object(self.b,"series",return_value={
                "fields":[{"id":None,"proof":"a","value":"old-1"}]}) as call:
            self.assertEqual(self.w.read_plain(selector),"old-1")
            self.assertIsNone(call.call_args.args[2]["rows"][0]["id"])
        self.error("not_sent",self.w.read_plain,{"role":"textfield","name":""})
        self.error("not_sent",self.w.read_plain,dict(selector,visible=True))
        self.error("ambiguous",self.w.replace_text,selector,"old-1","next",mode="background")
        self.assertFalse(self.b.log)
