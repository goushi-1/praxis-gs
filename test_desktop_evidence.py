"""Offline tests of guarded edits, save signals and read-only graph binding."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_desktop_task import d, f, widget
from test_desktop_series import Panels, SCRIPTS

with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    import desktop_graph as graph
    import desktop_save as save
    import desktop_series


class Writer(Panels):
    local_fields = True
    rev = "Saved r3"
    on_send = None

    def snapshot(self, *args):
        doc = super().snapshot(*args)
        doc["tree"]["children"].append(widget("status", self.rev, "receipt"))
        return doc

    def send(self, *args):
        receipt = super().send(*args)
        if self.on_send:
            self.on_send()
        return receipt


class SaveTests(unittest.TestCase):
    def setUp(self):
        self.b = Writer()
        self.t = self.enterContext(d.DesktopTask(write=True, backend=self.b))
        self.w = self.t.window("w-9", "demo.exe", 100)
        self.q = {"role":"textfield", "id":"field0", "name":"Name", "within":{"name":"G0"}}
        self.file = Path(self.enterContext(tempfile.TemporaryDirectory()))/"draft"
        self.file.write_bytes(b"old-1")
        self.evidence = save.SavedFile(self.file)
        self.enterContext(patch.object(desktop_series, "_SETTLE", .002))
        self.enterContext(patch.object(save, "_SETTLE", .002))

    def run_edit(self, *, timeout_ms=1500):
        return self.w.replace_text(self.q, "old-1", "new", save=self.evidence,
                                   mode="background", timeout_ms=timeout_ms)

    def assert_paused(self, cause, **opts):
        with self.assertRaises(d.TaskError) as failure:
            self.run_edit(**opts)
        err = failure.exception
        self.assertEqual((err.code, err.info["cause"]), ("save_unconfirmed", cause))
        self.assertTrue(err.info["recheck_before_retry"] and err.info["editor_verified"])
        self.assertTrue(self.t.paused)
        with self.assertRaises(d.TaskError):
            self.run_edit()
        self.assertEqual(len(self.b.log), 1)

    def test_two_literals_one_background_edit_with_crlf_and_emoji(self):
        old = "📸镜头01\r\n  冬天"
        self.b.values[0] = old
        self.file.write_bytes(old.encode())
        self.b.on_send = lambda:self.file.write_bytes(self.b.values[0].encode())
        changes = [("冬天","春天"),("01","02")]
        preview = self.w.patch_text(self.q, old, changes, save=self.evidence)
        self.assertEqual(preview["status"], "planned")
        self.assertFalse(self.b.log)
        result = self.w.patch_text(self.q, old, changes, mode="background", save=self.evidence)
        self.assertEqual(result["status"], "saved")
        self.assertEqual(self.b.values, ["📸镜头02\r\n  春天", "old-2"])
        self.assertEqual(len(self.b.log), 1)
        self.assertEqual(self.t.counts["save_confirmed"], 1)
        self.assertNotIn("镜头", str(result))

    def test_non_cascading_and_ambiguous_changes(self):
        self.assertEqual(save.replacements("A B", [("A","B"),("B","A")]), "B A")
        for source, changes in [("aaa",[("aa","x")]),("abcd",[("ab","x"),("bc","y")]),
                                ("abc",[("z","x")]),("abc",[("a","\ufffc")]),("\ufffcx",[("x","y")])]:
            with self.assertRaises(d.TaskError):
                save.replacements(source,changes)
        self.assertFalse(self.b.log)

    def test_delay_and_atomic_rename(self):
        self.file.write_text('{"a":[1,"old-1"],"b":false}',encoding="utf8")
        self.evidence = save.SavedFile(self.file, ("a",1))
        def commit():
            tmp = self.file.with_suffix(".next")
            tmp.write_text('{ "b":false, "a":[1,"new"] }',encoding="utf8")
            tmp.replace(self.file)
        self.b.on_send = commit
        self.assertEqual(self.run_edit()["evidence"],"local_file")

    def test_previous_field_required_before_dispatch(self):
        self.file.write_text("new")
        with self.assertRaises(d.TaskError) as failure:
            self.run_edit()
        self.assertEqual(failure.exception.code,"window_changed")
        self.assertFalse(self.b.log)

    def test_json_path_duplicate_key_wrong_type_and_redirects(self):
        for body, keys in [('{"a":"x","a":"old-1"}',("a",)),('["old-1"]',(False,)),
                           ('{"a":42}',("a",)), ('{"a":"old-1"}',("b",))]:
            self.file.write_text(body)
            with self.assertRaises(d.TaskError):
                save.SavedFile(self.file,keys).prepare(None,"old-1","new")
        for wrong in (self.file.parent, Path("relative"),self.file/".."/"draft"):
            with self.assertRaises(d.TaskError):
                save.SavedFile(wrong).prepare(None,"old-1","new")

    def test_other_json_field_changed(self):
        self.file.write_text('{"a":"old-1","asset":"v1"}')
        self.evidence = save.SavedFile(self.file,("a",))
        self.b.on_send = lambda:self.file.write_text('{"a":"new","asset":"v2"}')
        self.assert_paused("verification_failed")

    def test_timeout_does_not_resend(self):
        self.evidence = save.SavedFile(self.file, timeout_ms=170)
        self.assert_paused("timeout", timeout_ms=1500)

    def test_infeasible_save_deadline_stops_before_dispatch(self):
        self.evidence = save.SavedFile(self.file, timeout_ms=130)
        with self.assertRaises(d.TaskError) as failure:
            self.run_edit()
        self.assertEqual(failure.exception.code,"timeout")
        self.assertFalse(self.b.log)

    def test_infeasible_rich_deadline_stops_before_dispatch(self):
        with patch.object(desktop_series,"_SETTLE",.13), self.assertRaises(d.TaskError) as failure:
            f.edit_segment(self.w,{"id":"g0"},{"id":"field0"},"old-1","new",
                           mode="background",timeout_ms=35)
        self.assertEqual(failure.exception.code,"timeout")
        self.assertFalse(self.b.log)

    def test_document_rollback_during_final_field_check(self):
        self.b.on_send = lambda:self.file.write_text("new")
        original = self.b.series
        def rollback(*args):
            self.file.write_text("old-1")
            return original(*args)
        with patch.object(save, "_fields", side_effect=lambda w,rows:rollback(w.scope,3,dict(rows=rows))["fields"]):
            self.assert_paused("verification_failed")

    def test_saved_but_editor_replaced(self):
        self.b.on_send = lambda:self.file.write_text("new")
        with patch.object(save, "_fields", return_value=[dict(proof="other",value="new")]):
            self.assert_paused("window_changed")

    def test_application_revision_and_stale_status(self):
        q = dict(id="receipt",role="status",within={"id":"root"})
        self.evidence = save.SavedRevision(q,"Saved r3","Saved r4","Saving")
        self.b.on_send = lambda:setattr(self.b, "rev", "Saved r4")
        self.assertEqual(self.run_edit()["status"], "app_reported")
        self.b.values[0] = "old-1"
        with self.assertRaises(d.TaskError):
            self.run_edit()
        self.assertEqual(len(self.b.log),1)

    def test_multiwindow_wait_one_dispatch(self):
        second = self.t.window("w-11","demo.exe",100)
        order = []
        jobs = self.t.queue()
        jobs.edit_saved("save",self.w,self.q,"old-1","new",self.evidence)
        jobs.call("same",self.w,lambda w:order.append(w.hwnd))
        def complete(win):
            self.assertEqual(len(self.b.log),1)
            order.append(win.hwnd)
            self.file.write_text("new")
        jobs.call("other",second,complete)
        result = jobs.run()
        self.assertEqual(order,[11,9])
        self.assertEqual(result["save"]["status"],"saved")
        self.assertGreater(self.t.counts["yielded_waits"],0)

    def test_queue_names_unconfirmed_when_other_lane_aborts(self):
        second = self.t.window("w-11","demo.exe",100)
        jobs = self.t.queue()
        jobs.edit_saved("save",self.w,self.q,"old-1","new",self.evidence)
        jobs.call("other",second,lambda w:d.check(False,"stop"))
        with self.assertRaises(d.TaskError) as failure:
            jobs.run()
        self.assertTrue(self.t.paused)
        self.assertEqual(failure.exception.info["unconfirmed_saves"],["save"])
        self.assertEqual(len(self.b.log),1)

    def test_held_focus_or_read_only_rejected(self):
        self.b.active=9
        with self.assertRaises(d.TaskError):
            self.run_edit()
        self.assertFalse(self.b.log)
        with d.DesktopTask(backend=Writer()) as task:
            with self.assertRaises(d.TaskError):
                task.queue().edit_saved("a",task.window("w-9","demo.exe",100),
                                        self.q,"old-1","new",self.evidence)

    def test_rich_sibling_is_preserved(self):
        result=f.edit_segment(self.w,{"id":"g0"},{"id":"field0"},"old-1","updated",mode="background")
        self.assertEqual(result["status"],"verified")
        self.assertEqual(self.b.assets,["asset1","asset2"])
        self.assertEqual(len(self.b.log),1)
        self.assertGreaterEqual(len(self.b.observations),4)


class GraphTests(unittest.TestCase):
    root = {"id":"board"}
    source = "flowchart LR\nsubgraph Shot\nA[Source] --> B[Render]\nend\nB --> C[Preview]"
    def view(self, names=("Render","Source","Shot","Preview"), partial=False, protected=False):
        items = [widget("statictext",name,str(i)) for i,name in enumerate(names)]
        board = widget("group","Graph","board",children=items,is_password=protected)
        tree = widget("window","Demo","root",children=[widget("statictext","Render","outside"),board])
        return d.View(dict(snapshot_id="s1",tree=tree,complete=not partial),("w-1",),16,1)

    def test_mermaid_document_links_and_visible_labels(self):
        g = graph.Graph.flowchart(self.source)
        out = g.observe(self.view(),self.root)
        self.assertEqual(out["nodes"]["B"]["incoming"],["A"])
        self.assertEqual(out["nodes"]["B"]["outgoing"],["C"])
        self.assertEqual(out["nodes"]["A"]["group"],"Shot")
        self.assertIsNone(out["nodes"]["C"]["group"])
        self.assertEqual(out["topology"],"document")
        self.assertNotIn("ref_id", json.dumps(out))

    def test_document_not_silently_truncated(self):
        for line in ("A --> Z", "click A handler", "A --> B[Other]", "subgraph Open", "A --> B & C"):
            with self.assertRaises(d.TaskError):
                graph.Graph.flowchart(self.source+"\n"+line)
        g=graph.Graph.flowchart(self.source)
        for view in [self.view(partial=True), self.view(("Source","Shot")), self.view(protected=True),
                     self.view(("Source","Shot","Render","Preview","Extra"))]:
            with self.assertRaises(d.TaskError):
                g.observe(view,self.root)

    def test_same_labels_require_explicit_distinct_pins(self):
        g = graph.Graph.workflow(dict(nodes=[dict(id=k,data={"label":"素材"}) for k in "ab"],
                                      edges=[dict(source="a",target="b",sourceHandle="main",targetHandle="in")]))
        view=self.view(("素材","素材"))
        for pins in (None, {"a":{"id":"0"},"b":{"id":"0"}}):
            with self.assertRaises(d.TaskError):
                g.observe(view,self.root,pins=pins)
        out=g.observe(view,self.root,pins={"a":{"id":"0"},"b":{"id":"1"}})
        self.assertEqual(out["links"][0]["output"],"main")
        self.assertEqual(out["links"][0]["input"],"in")

    def test_cycles_and_unresolved_graph_members(self):
        for parts in ((graph.Part("a","A","a",True),graph.Part("b","B")),
                      (graph.Part("a","A","absent"),),
                      (graph.Part("a","A"),graph.Part("a","B"))):
            with self.assertRaises(d.TaskError):
                graph.Graph(parts,())

    def test_nested_asset_is_owned_only_once(self):
        inner = widget("group","Inner","g1",children=[widget("image","Asset","x")])
        tree = widget("group","Outer","g0",children=[inner])
        view = d.View(dict(snapshot_id="s1",tree=tree,complete=True),("w-1",),16,1)
        result = f.canvas_index(view,{"role":"group"},markers={"asset":{"role":"image"}})
        self.assertEqual(result["nodes"]["g0"]["markers"]["asset"],[])
        self.assertEqual(result["nodes"]["g1"]["markers"]["asset"][0]["name"],"Asset")


if __name__ == "__main__":
    unittest.main()
