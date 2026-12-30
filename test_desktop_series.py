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
            return {"fields":[dict(id=r["id"],proof=self.group,value=self.values[int(r["id"][-1])])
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
        return dict(writes=n,observations=n+1,targets=tickets())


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
