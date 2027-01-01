"""Deterministic task/guard tests. These do not inject real input."""
import ctypes as C
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).parent/"skills/gs-agent-desktop/scripts"), *sys.path]):
    import desktop_task as d
    import desktop_flow as f


def widget(role, name, key, **attrs):
    return dict(role=role, name=name, native_id=dict(kind="automation_id",value=key),
                bounds=dict(x=10,y=10,width=40,height=20), **attrs)


class Fake:
    def __init__(self):
        self.active = 44
        self.tick = 0
        self.instance = 200
        self.log = []
        self.observations = []
        self.opened = self.closed = 0
        self.values = ["old-1","old-2"]
        self.assets = ["asset1","asset2"]
        self.runtime_nodes = {}
        self.field_ids = {}
        self.fault = None
        self.native = self

    def __enter__(self):
        self.opened += 1
        return self

    def __exit__(self,*args):
        self.closed += 1

    def windows(self,app):
        return [dict(app=app,window_id="w-9",pid=100,title="fixture")]

    def identity(self,*args):
        return (*args,self.instance,8)

    def front(self):
        return self.active

    def input_tick(self):
        return self.tick

    def activate(self, hwnd):
        self.active = hwnd
        return True

    def field_id(self, index):
        return self.field_ids.get(index, "field"+str(index))

    def control_identity(self, view, path, remaining):
        # Independent fixture handles. Tests may replace one without changing
        # any visible fields or the fresh snapshot's traversal order.
        return tuple(self.runtime_nodes.setdefault((view.scope, path[:i]),
                     (42, len(self.runtime_nodes)+1)) for i in range(len(path)+1))

    def snapshot(self, hwnd, depth, root, timeout):
        self.observations.append((hwnd,depth,root,timeout))
        sid = "s"+str(len(self.observations))
        groups = []
        if depth>=4:
            for i,v in enumerate(self.values):
                n = widget("textfield","Name",self.field_id(i),value=v,ref_id=f"@{sid}:e{i+1}",
                           available_actions=["SetValue","SetFocus"],states=["focused"])
                if self.fault=="protected":
                    n["states"]=["password"]
                if self.fault=="rich":
                    n["children"]=[widget("image","attached","inner")]
                groups.append(widget("group","G"+str(i),"g"+str(i),ref_id=f"@{sid}:e{i+5}",
                                     children=[widget("image",self.assets[i],"asset"),n,
                                               widget("group","","empty")]))
        tree = widget("dialog","story","root",children=groups)
        if root:
            tree = groups[0]
        return dict(snapshot_id=sid,tree=tree,complete=self.fault!="partial",
                    app="demo.exe",window=dict(id="w-"+str(hwnd)))

    def send(self,scope,ref,action,headed):
        self.log.append((ref,action.kind,headed))
        index=int(ref[-1])-1
        if self.fault=="timeout":
            raise OSError("timeout")
        if self.fault=="input":
            self.tick+=1
        if self.fault=="focus":
            self.active=77
        if self.fault=="attachment":
            self.assets[0]="different"
        if action.kind==4 and self.fault!="ignored":
            self.values[index]=action.text.decode()
        # Model the inner DLL ActionResult, including its wire action names.
        verb = next(k for k, kind in d.KINDS.items() if kind == action.kind)
        return dict(action="press" if verb=="key" else verb.replace("_","-"),
                    disposition=dict(delivery="delivered_unverified", retry="unsafe"),
                    steps=[dict(label="Simulated", outcome="succeeded", verified=False)])


class TaskTests(unittest.TestCase):
    def setUp(self):
        self.backend=Fake()
        self.task=self.enterContext(d.DesktopTask(write=True,backend=self.backend))
        self.window=self.task.window("w-9","demo.exe",100)
        self.q={"name":"Name","within":{"id":"g0"}}
        self.plan=f.renames([({"id":"field0"},"old-1","new-1"),({"id":"field1"},"old-2","new-2")])
        self.plan[1]["needs"]=["1"]
        self.file=Path(self.enterContext(tempfile.TemporaryDirectory()))/"progress.json"

    def error(self,code,fn,*args,**kw):
        with self.assertRaises(d.TaskError) as ctx:
            fn(*args,**kw)
        self.assertEqual(ctx.exception.code,code,ctx.exception.info)
        return ctx.exception.info

    def check_raster_pause(self, *, conflict):
        # Model the point conversion only. Keep the real task and writer guard.
        from unittest.mock import Mock
        win = self.window
        user = Mock()
        user.ClientToScreen.return_value = True
        loader = getattr(C, "WinDLL", None)

        def library(name, **kw):
            return user if name=="user32" else loader(name, **kw)

        def refused(*args, **kwargs):
            if conflict:
                self.backend.active = 77
            return dict(results=["unknown"], error="POLICY_DENIED", native_delivery="delivered_unverified",
                        recheck_before_retry=True)

        self.backend.raster_find = Mock(return_value=dict(point=[24,14], target="token"))
        self.backend.raster_gesture = Mock(side_effect=refused)
        move = dict(id="field0", screen=[10,10,40,20], delta=[12,12])
        with patch.object(C, "WinDLL", library, create=True):
            info = self.error("unknown", f.move_motif, win, 55, "sample", move,
                              target="token", background_safe=True, apply=True)
        self.assertTrue(self.task.paused and self.task._unconfirmed_dispatch)
        self.error("permission", win.perform, {"id":"field1"}, "set_value",
                   mode="background", plain=True, expected="old-2", value="next")
        self.backend.raster_gesture.assert_called_once()
        self.assertFalse(self.backend.log)
        self.assertEqual(info["delivery"], "unknown")
        self.assertEqual(info.get("native_delivery"), "delivered_unverified")
        self.assertTrue(info["recheck_before_retry"])
        if conflict:
            self.assertEqual((info["cause"], info["conflict_reason"], info["stage"]),
                             ("input_conflict", "foreground_changed", "dispatch"))
        else:
            self.assertNotIn("conflict_reason", info)

    def test_raster_error_preserves_evidence_and_pauses(self):
        self.check_raster_pause(conflict=False)

    def test_raster_error_and_concurrent_focus_change_keep_the_same_barrier(self):
        self.check_raster_pause(conflict=True)

    def test_one_observation_combines_filters(self):
        t=self.task
        v=self.window.inspect()
        a=self.window.locate(v,{"name":"Name"},fields=["id","path"],limit=1)
        self.assertEqual(a,dict(status="ambiguous",count=2,partial=False,clipped=True,depth=16,
                                differences=["id","path"],items=[dict(id="field0",path=["story","G0"])]))
        self.assertEqual(v.one({"role":"group","has":{"name":"asset1"}})["id"],"g0")
        self.assertEqual(v.one({"name":"","parent":{"name":"G0"}})["id"],"empty")
        self.assertTrue(v.one(dict(self.q,relative=[0,0,1,1],focused=True,visible=True,
                                    actions=["SetValue"],path=["story","G0"]))["editable"])
        self.error("not_sent",v.query,{"unrecognized":True})
        self.assertEqual(len(self.backend.observations),1)
        self.assertEqual(t.metrics()["stages"]["dll_init"]["n"],1)
        self.assertEqual(self.backend.opened,1)

    def test_depth_subtree_and_diff(self):
        w=self.window
        self.assertEqual(w.explore(self.q,depths=[2,5,9])["depth"],5)
        sub=w.inspect(subtree={"id":"g0"})
        self.assertEqual(sub.one({"role":"textfield"})["value"],"old-1")
        self.assertEqual(self.backend.observations[-1][2],"@s2:e5")
        self.backend.values[0]="changed"
        changed=sub.diff(w.inspect(subtree={"id":"g0"}),{"role":"textfield"},fields=["value"])
        self.assertEqual(changed["count"],1)
        self.assertEqual(changed["items"][0]["after"]["value"],"changed")
        self.error("window_changed",sub.diff,w.inspect(),self.q)
        self.assertEqual(self.task.wait_window("demo.exe",pid=100).scope,w.scope)

    def test_no_write_from_dry_or_ambiguous(self):
        w=self.window
        self.assertEqual(w.replace_text(self.q,"old-1","new-1")["status"],"planned")
        err=self.error("ambiguous",w.replace_text,{"name":"Name"},"old-1","new-1",mode="background")
        self.assertEqual(err["candidates"]["count"],2)
        self.error("missing",w.replace_text,{"id":"missing"},"a","b",mode="background")
        self.backend.fault="partial"
        self.error("unavailable",w.replace_text,self.q,"old-1","x",mode="background")
        self.assertFalse(self.backend.log)

    def test_readonly_task_cannot_enable_writes(self):
        b=Fake()
        with d.DesktopTask(backend=b) as task:
            w=task.window("w-9","demo.exe",100)
            self.error("permission",w.replace_text,self.q,"old-1","x",mode="background")
            self.error("permission",task.allow_foreground,w,actions=["click"],authorized=True)
        self.assertEqual(b.closed,1)
        self.error("not_sent",w.inspect)

    def test_fresh_identity_and_old_value(self):
        self.assertEqual(self.window.read_text(self.q),"old-1")
        self.error("window_changed",self.window.replace_text,self.q,"wrong","new",mode="background")
        self.backend.instance+=1
        self.error("window_changed",self.window.inspect)
        self.assertFalse(self.backend.log)

    def test_protected_or_structured_control_refused(self):
        self.backend.fault="protected"
        self.assertIsNone(self.window.inspect().one({"id":"field0"})["value"])
        self.error("permission",self.window.read_text,{"id":"field0"})
        self.backend.fault="rich"
        self.error("unsupported",self.window.replace_text,self.q,"old-1","new",mode="background")
        self.assertFalse(self.backend.log)

    def test_scope_and_conflict(self):
        w=self.window
        other=self.task.window("w-10","demo.exe",100)
        self.error("permission",w.activate)
        self.task.allow_foreground(w,authorized=True,actions=["activate","focus"])
        self.error("permission",other.activate)
        w.activate()
        self.backend.fault="input"
        err=self.error("input_conflict",w.perform,self.q,"focus",mode="foreground")
        self.assertTrue(err["recheck_before_retry"])
        self.error("permission",w.perform,self.q,"focus",mode="foreground")
        self.assertEqual(len(self.backend.log),1)
        self.assertTrue(self.backend.log[0][-1])

    def test_app_and_task_scope_end_with_task(self):
        self.task.allow_foreground(self.window,scope="app",actions=["activate"],authorized=True)
        other=self.task.window("w-10","demo.exe",100)
        other.activate()
        newer=self.task.window("w-11","demo.exe",101)
        self.error("permission",newer.activate)
        self.task.allow_foreground(other,scope="task",actions=["activate"],authorized=True)
        newer.activate()
        self.assertEqual(self.backend.active,11)

    def test_aborted_on_foreground_change(self):
        self.backend.fault="focus"
        self.error("input_conflict",self.window.replace_text,self.q,"old-1","new",mode="background")
        self.assertTrue(self.task.paused)
        self.assertEqual(len(self.backend.log),1)

    def test_verified_write_and_typed_actions(self):
        self.assertEqual(C.sizeof(d._Action),96)
        self.assertEqual(d._make_action("key","ctrl+shift+a").count,2)
        self.assertEqual(d._make_action("scroll",["up",3]).amount,3)
        self.error("not_sent",d._make_action,"key","alt+tab")
        self.error("not_sent",d._make_action,"set_value","ab\0cd")
        self.window.replace_text(self.q,"old-1","new",mode="background")
        self.assertEqual(self.backend.values,["new","old-2"])
        self.assertEqual(self.task.metrics()["background_success"],1)
        self.assertEqual(len(self.backend.log),1)

    def test_independent_verification_failure_blocks_replay(self):
        self.backend.fault="ignored"
        self.error("verification_failed",self.window.replace_text,self.q,"old-1","new",
                   mode="background",timeout_ms=35)
        self.assertEqual(len(self.backend.log),1)
        self.assertTrue(self.task.paused)

    def test_batch_resumes_once(self):
        self.assertEqual(f.batch(self.window,self.plan,self.file)["status"],"planned")
        self.assertFalse(self.file.exists())
        for limit, count in [(1,1),(None,1),(None,0)]:
            self.assertEqual(f.batch(self.window,self.plan,self.file,apply=True,limit=limit)["writes"],count)
        self.assertEqual(len(self.backend.log),2)
        self.assertNotIn("old-1",self.file.read_text())
        self.backend.values[0]="unexpected"
        self.assertEqual(f.batch(self.window,self.plan,self.file,apply=True)["status"],"paused")
        self.assertEqual(len(self.backend.log),2)
        self.plan[1]["value"]="another"
        self.error("window_changed",f.batch,self.window,self.plan,self.file,apply=True)

    def test_pending_journal_is_never_replayed(self):
        self.backend.fault="timeout"
        r=f.batch(self.window,self.plan,self.file,apply=True,on_failure="skip")
        self.assertEqual(r["failures"]["1"]["code"],"unknown")
        self.task.resume(inspected=True)
        self.backend.fault=None
        self.assertEqual(f.batch(self.window,self.plan,self.file,apply=True)["status"],"paused")
        self.assertEqual(len(self.backend.log),1)
        self.backend.values[0]="new-1"
        self.assertEqual(f.batch(self.window,self.plan,self.file,apply=True)["writes"],1)
        self.assertEqual(len(self.backend.log),2)

    def test_dependency_and_skips(self):
        self.plan[0]["where"]={"id":"gone"}
        self.plan.append(dict(id="3",verb="wait",where=self.q,observe=self.q,expect={"value":"old-1"}))
        r=f.batch(self.window,self.plan,self.file,apply=True,on_failure="skip")
        self.assertEqual(set(r["failures"]),{"1","2"})
        self.assertEqual(r["items"],[dict(id="3",status="observed")])
        self.assertFalse(self.backend.log)

    def test_nontext_embeds_require_preservation(self):
        self.backend.fault="attachment"
        self.error("verification_failed",f.edit_segment,self.window,{"id":"g0"},{"id":"field0"},
                   "old-1","updated",mode="background",timeout_ms=500)
        self.assertEqual(len(self.backend.log),1)

    def test_canvas_measurement_and_explicit_edges(self):
        t=f.Transform.measure([((0,0),(10,5)),((20,40),(40,65)),((40,80),(70,125))])
        self.assertEqual(t.zoom,1.5)
        self.assertEqual(t.canvas(t.screen((30,56))),(30,56))
        self.error("unavailable",f.Transform.measure,[((0,0),(0,0)),((25,10),(0,35))])
        v=self.window.inspect()
        nodes={"role":"group","parent":{"role":"dialog"}}
        idx=f.canvas_index(v,nodes,transform=t,markers={"asset":{"role":"image"}},links=[("g0","g1")])
        self.assertEqual(idx["nodes"]["g0"]["markers"]["asset"][0]["name"],"asset1")
        self.assertEqual(f.layout_moves(v,idx,{"g0":(50,30)},t)[0]["delta"],(75,40))
        self.error("missing",f.canvas_index,v,nodes,links=[("g0","unknown")])
