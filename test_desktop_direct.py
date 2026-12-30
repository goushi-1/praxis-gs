"""Tests for scoped text dispatch, automatically discovered canvases and pending saves."""
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from test_desktop_task import d, widget
from test_desktop_evidence import Writer, graph, save, desktop_series


class Direct(Writer):
    direct_fields = True
    direct = True

    def series(self, scope, mode, payload, pulse=None):
        if mode == 3:
            value = super().series(scope, mode, payload)
            value["fields"][0]["direct"] = self.direct
            return value
        if mode != 5:
            return super().series(scope, mode, payload, pulse)
        assert pulse(0, 0)
        if self.fault == "veto":
            self.active = 9
        row, = payload["rows"]
        assert row["proof"] == self.group and row["old"] == self.values[0]
        if self.fault == "refused" or not pulse(0, 1):
            raise ValueError("refused")
        self.sent.append(scope[0])
        self.values[0] = row["new"]
        if self.fault == "lost":
            raise OSError("timeout")
        if self.fault == "replaced":
            self.group = "changed-runtime"
        if self.fault == "rollback":
            self.values[0] = row["old"]
        if self.fault == "focus":
            self.active = 9
        if self.on_send:
            self.on_send()
        return dict(writes=1,element_matches=self.fault!="unverified")


class DirectTests(unittest.TestCase):
    def setUp(self):
        self.b = Direct()
        self.t = self.enterContext(d.DesktopTask(write=True, backend=self.b))
        self.w = self.t.window("w-9","demo.exe",100)
        self.q = dict(role="textfield",id="field0",name="Name")
        self.enterContext(patch.object(desktop_series,"_SETTLE",.001))

    def change(self, **kw):
        return self.w.replace_text(self.q,"old-1","edited",mode="background",**kw)

    def test_no_full_snapshot_or_reference(self):
        self.w.inspect()
        self.assertEqual(self.change()["status"],"verified")
        self.assertEqual(self.t.counts["direct_edits"],1)
        self.assertEqual(self.b.sent,["w-9"])
        self.assertFalse(self.b.log)
        self.assertIsNone(self.w.latest)
        self.assertEqual(len(self.b.observations),1)
        self.assertEqual(self.t.counts["field_reads"],3)

    def test_late_confirmation_needs_two_new_reads(self):
        self.b.fault="unverified"
        self.change()
        self.assertEqual(self.t.counts["field_reads"],4)
        self.assertEqual(len(self.b.sent),1)

    def test_changed_old_value_and_rejected_phases(self):
        for fault in ("refused","veto","old"):
            with self.subTest(fault=fault):
                self.b.fault=fault
                self.b.active=44
                if fault=="old":
                    self.b.values[0]="other"
                with self.assertRaises(d.TaskError) as err:
                    self.change()
                self.assertEqual(err.exception.info["delivery"],"not_sent")
                self.assertFalse(self.b.sent or self.b.log)
                self.t.resume(inspected=True)

    def test_uncertain_delivery_is_not_replayed(self):
        for fault,code in [("lost","unknown"),("replaced","verification_failed"),
                           ("rollback","verification_failed"),("focus","input_conflict")]:
            with self.subTest(fault=fault):
                self.b.fault=fault
                self.b.active=44
                self.b.values[0]="old-1"
                self.b.sent.clear()
                with self.assertRaises(d.TaskError) as err:
                    self.change()
                self.assertEqual(err.exception.code,code)
                self.assertTrue(self.t.paused and err.exception.info["recheck_before_retry"])
                with self.assertRaises(d.TaskError):
                    self.change()
                self.assertEqual(self.b.sent,["w-9"])
                self.assertFalse(self.b.log)
                self.t.resume(inspected=True)

    def test_non_virtual_editor_retains_ref_resolution(self):
        self.b.direct=False
        self.assertEqual(self.change()["status"],"verified")
        self.assertEqual(len(self.b.log),1)
        self.assertFalse(self.b.sent)
        self.assertEqual(len(self.b.observations),1)

    def test_custom_preflight_stays_in_canonical_path(self):
        self.change(before_send=lambda:self.assertIsNotNone(self.w.latest))
        self.assertFalse(self.b.sent)
        self.assertEqual(len(self.b.log),1)

    def test_no_direct_action_on_preview_or_markers(self):
        self.assertEqual(self.w.replace_text(self.q,"old-1","new")["status"],"planned")
        with self.assertRaises(d.TaskError):
            self.w.replace_text(self.q,"old-1","\ufffc",mode="background")
        self.assertFalse(self.b.log or self.b.sent)

    def test_file_hints_never_confirm_an_unchanged_file(self):
        file = Path(self.enterContext(tempfile.TemporaryDirectory()))/"saved"
        file.write_bytes(b"old-1")
        with self.assertRaises(d.TaskError) as err:
            self.change(save=save.SavedFile(file,timeout_ms=460))
        self.assertEqual(err.exception.code,"save_unconfirmed")
        self.assertTrue(self.t.paused)
        self.assertGreater(self.t.counts["save_reads_skipped"],0)
        self.assertGreaterEqual(self.t.counts["save_reads"],2)
        self.assertFalse(self.t.counts["save_confirmed"])

    def test_same_metadata_is_rechecked_and_final_content_reread(self):
        file = Path(self.enterContext(tempfile.TemporaryDirectory()))/"saved"
        file.write_bytes(b"old-1")
        other=self.t.window("w-11","demo.exe",100)
        jobs=self.t.queue()
        jobs.edit_saved("save",self.w,self.q,"old-1","new-2",save.SavedFile(file),timeout_ms=1800)
        jobs.call("finish",other,lambda w:file.write_bytes(b"new-2"))
        with patch.object(save,"_identity",return_value=(0,0,5,1)):
            result=jobs.run()
        self.assertEqual(result["save"]["status"],"saved")
        self.assertGreater(self.t.counts["save_reads_skipped"],0)
        self.assertGreaterEqual(self.t.counts["save_reads"],4)
        self.assertEqual(self.t.counts["save_pending"],0)

    def test_expired_save_before_other_queued_work(self):
        other=self.t.window("w-11","demo.exe",100)
        third=self.t.window("w-12","demo.exe",100)
        file=Path(self.enterContext(tempfile.TemporaryDirectory()))/"out"
        file.write_bytes(b"old-1")
        jobs=self.t.queue()
        jobs.edit_saved("a",self.w,self.q,"old-1","new",save.SavedFile(file,timeout_ms=155))
        jobs.call("b",other,lambda w:time.sleep(.18))
        jobs.call("c",third,lambda w:self.fail("late write"))
        with self.assertRaises(d.TaskError) as error:
            jobs.run()
        self.assertEqual(error.exception.info["completed"],["b"])
        self.assertEqual(error.exception.info["unconfirmed_saves"],["a"])
        self.assertTrue(self.t.paused)


class IndexTests(unittest.TestCase):
    def view(self, *children):
        tree=widget("window","Demo","window",children=children)
        return d.View(dict(snapshot_id="s1",tree=tree,complete=True),("w-1",),16,1)

    def board(self,uid="board"):
        return widget("group","Graph",uid,children=[
            widget("statictext","A","a"),widget("statictext","B","b")])

    def test_unrelated_label_and_anonymous_wrapper(self):
        board=self.board()
        wrapper=widget("group","","wrapper",children=[board])
        view=self.view(widget("statictext","A","outside"),wrapper)
        source="Header\n```mermaid\nflowchart LR\na[A] --> b[B]\n```"
        result=graph.semantic_index(view,source=source)
        self.assertEqual(result["root"]["id"],"board")
        self.assertEqual(result["nodes"]["b"]["incoming"],["a"])
        self.assertEqual(result["topology"],"document")
        with self.assertRaises(d.TaskError):
            graph.semantic_index(view,source=source+"\n"+source)

    def test_multiple_matching_canvases(self):
        view=self.view(self.board(),self.board("another"))
        with self.assertRaises(d.TaskError) as error:
            graph.semantic_index(view,source="flowchart LR\na[A] --> b[B]")
        self.assertEqual(error.exception.code,"ambiguous")

    def test_duplicate_label_auto_pin_requires_unique_identifiers(self):
        board=self.board()
        board["children"][0]["name"]="B"
        source="flowchart LR\na[B] --> b[B]"
        result=graph.semantic_index(self.view(board),source=source)
        self.assertEqual(set(result["nodes"]),{"a","b"})
        board["children"][1]["native_id"]["value"]="a"
        with self.assertRaises(d.TaskError):
            graph.semantic_index(self.view(board),source=source)

    def test_ui_only_reports_observed_roles_no_values_or_topology(self):
        group=widget("group","shot","g",children=[
            widget("image","asset","a"),widget("textfield","prompt","e",value="do not return")])
        view=self.view(widget("group","Board","board",children=[group]))
        result=graph.semantic_index(view,{"id":"board"})
        self.assertEqual(result["counts"],dict(group=1,asset=1,editor=1))
        self.assertEqual(result["items"][-1]["parent"],0)
        self.assertNotIn("do not return",str(result))
        self.assertNotIn("links",result)
        self.assertEqual(result["topology"],"unavailable")

    def test_visible_label_inside_clipped_wrapper_only(self):
        board=self.board()
        group=widget("group","","layer",children=board["children"])
        group["bounds"]["height"]=40
        board["children"]=[group]
        info=graph.semantic_index(self.view(board),{"id":"board"})
        self.assertIsNone(info["items"][0]["bounds"])
        group["children"][0]["bounds"]["height"]=50
        with self.assertRaises(d.TaskError):
            graph.semantic_index(self.view(board),{"id":"board"})

    def test_protected_and_incomplete_no_guess(self):
        board=self.board()
        for flag in ("subtree_truncated","is_password"):
            with self.subTest(flag=flag):
                view=self.view(dict(board,**{flag:True}))
                with self.assertRaises(d.TaskError):
                    graph.semantic_index(view,{"id":"board"})
                with self.assertRaises(d.TaskError):
                    graph.semantic_index(view,source="flowchart LR\na[A] --> b[B]")
