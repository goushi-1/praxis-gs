"""One observation per read. No saved references, background input or external command."""
from contextlib import redirect_stdout
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import test_desktop_lifecycle as fixture
from test_desktop_lifecycle import Application, d
from test_desktop_readonly import canvas

with patch.object(sys, "path", [str(Path(d.__file__).parent), *sys.path]):
    import desktop_queries as queries
    import gs_desktop as cli


class Queries(unittest.TestCase):
    def setUp(self):
        self.backend = Application()
        self.task = self.enterContext(d.DesktopTask(backend=self.backend))
        self.target = self.task.inventory("demo.exe", pid=100, titles=True)["windows"][0]["exact"]
        self.original = self.backend.snapshot

    def tearDown(self):
        self.assertFalse(self.backend.log or self.backend.invocations or self.task.write)
        self.backend.activate.assert_not_called()

    def read(self, command="get", key="value", **kw):
        kw.setdefault("where", {"id":"field0"})
        return queries.observe(self.task, command, self.target, key=key, **kw)

    def refuse(self, code=None, **kw):
        with self.assertRaises(d.TaskError) as err:
            self.read(**kw)
        self.assertEqual(err.exception.info["delivery"], "not_sent")
        if code:
            self.assertEqual(err.exception.code, code)
        return err.exception.info

    def change(self, update):
        def get(*args):
            result = self.original(*args)
            item = result["tree"]["children"][0]["children"][1]
            update(item, result)
            return result
        self.backend.snapshot = get

    def test_read_all_properties(self):
        for key, value in (("role","textfield"), ("text","old-1"), ("value","old-1"),
                           ("title","Name"), ("bounds",(10,10,40,20)), ("states",["focused"])):
            data = self.read(key=key)
            self.assertEqual(data["value"], value)
            self.assertEqual(data["source"], "snapshot")
            if key == "bounds":
                self.assertFalse(data["live"])
        self.assertEqual(len(self.backend.observations), 6)

    def test_value_is_fresh_and_no_implicit_trim(self):
        for value in ("", "  ", "第二行\n三"):
            self.backend.values[0] = value
            self.assertEqual(self.read()["value"], value)

    def test_unsupported_and_absent(self):
        self.change(lambda row, _: row.pop("value"))
        self.refuse("unavailable")
        self.refuse(key="not_supported")
        self.refuse("missing", where={"role":"missing"})

    def test_ambiguous_hides_candidates(self):
        info = self.refuse("ambiguous", where={"role":"textfield"})
        self.assertNotIn("old-1", str(info))
        self.assertNotIn("candidates", info)

    def test_visible_and_focused(self):
        self.assertTrue(self.read("is", "focused")["result"])
        self.assertTrue(self.read("is", "visible")["result"])
        self.change(lambda row,_:row.update(states=["offscreen"]))
        self.assertFalse(self.read("is", "visible")["result"])

    def test_contradictory_visibility_is_unknown(self):
        for facts in (dict(states=["visible","offscreen"]), dict(states=["hidden"],visible=True),
                      dict(states=["visible"],visible=False), dict(states=["visible"],bounds=None)):
            with self.subTest(facts=facts):
                self.change(lambda row,_:row.update(facts))
                data = self.read("is","visible")
                self.assertIsNone(data["result"])
                self.assertFalse(data["applicable"])

    def test_hidden_parent_conflicts_with_explicit_visibility(self):
        def hide(row, snapshot):
            row.update(states=["visible"])
            snapshot["tree"]["children"][0]["states"] = ["hidden"]
        self.change(hide)
        self.assertIsNone(self.read("is","visible")["result"])

    def test_explicit_hidden_with_retained_bounds(self):
        self.change(lambda row,_:row.update(states=[],visible=False))
        data = self.read("is","visible")
        self.assertIs(data["result"], False)
        self.assertTrue(data["applicable"])

    def test_state_membership_is_not_inferred_from_missing_list(self):
        self.change(lambda row,_:row.update(states=[]))
        for key in ("focused","selected"):
            self.assertIs(self.read("is",key)["result"], False)
        self.change(lambda row,_:row.pop("states"))
        for key in ("focused","selected"):
            self.assertIsNone(self.read("is",key)["result"])

    def test_indeterminate_and_contradictory_never_report_false(self):
        for states in (["mixed"], ["indeterminate"], ["checked","unchecked"], []):
            self.change(lambda row,_:row.update(states=states))
            data = self.read("is","checked")
            self.assertIsNone(data["result"])
            self.assertFalse(data["applicable"])

    def test_explicit_negative_state(self):
        self.change(lambda row,_:row.update(states=["disabled","collapsed","unchecked"]))
        for key in ("checked","expanded","enabled"):
            data = self.read("is",key)
            self.assertTrue(data["applicable"])
            self.assertIs(data["result"],False)

    def test_protected_values_never_projected(self):
        self.backend.fault = "protected"
        self.refuse("permission",where={"role":"textfield","within":{"id":"g0"}})
        rows = self.read("snapshot", None, where={}, fields=["id","value","name"])
        self.assertNotIn("old-1", json.dumps(rows))

    def test_reject_old_refs_and_control_shape_before_snapshot(self):
        for extra in ({"fields":["ref_id"]}, {"fields":["observation"]}, {"depth":True},
                      {"where":{"observation":"old"}}, {"where":{"within":{"ref_id":"@s1:e1"}}}):
            self.refuse(**extra)
        self.assertFalse(self.backend.observations)

    def test_virtual_list_keeps_browse_and_stops_assertion(self):
        self.change(lambda row,view:view.update(visible_only=True))
        self.refuse("unavailable")
        data = self.read("find", None)
        self.assertTrue(data["virtualized"])
        self.assertNotIn("next_cursor", data)

    def test_partial_read_never_proves_uniqueness(self):
        self.backend.fault = "partial"
        self.refuse("unavailable")
        self.assertTrue(self.read("snapshot", None)["partial"])

    def test_fresh_scope_and_bounded_projection(self):
        self.backend.snapshot = lambda *args:dict(canvas(),window={"id":"w-9","title":"fixture"})
        page = self.read("find", None, where={"parent":{"role":"region"}},limit=200,fields=["role","id"])
        self.assertEqual((len(page["items"]),page["count"],page["clipped"]), (200,247,True))
        self.assertNotIn("observation", page)
        self.assertNotIn("ref_id", json.dumps(page))
        self.refuse(command="snapshot", key=None, limit=201)

    def test_malformed_target_not_forwarded_to_ffi(self):
        with patch.object(self.backend, "windows", side_effect=AssertionError):
            for key, value in (("pid",True), ("app","other.exe\0demo.exe"), ("window_id","w-0"),
                               ("app","../demo.exe"), ("window_id","w-4294967296"),
                               ("process_instance","bad stamp"), ("title","safe\0rest")):
                with patch.dict(self.target,{key:value}):
                    self.refuse()

    def test_complex_value_not_returned_as_text(self):
        self.change(lambda row,_:row.update(value={"foreign":"sensitive"}))
        self.assertNotIn("sensitive", str(self.refuse("unavailable")))

    def test_stale_target(self):
        for key, changed in (("title","second"),("pid",200),("inventory_class","other"),
                             ("thread_id",44),("process_instance","windows-proc-v1:0:201")):
            with patch.dict(self.target,{key:changed}):
                self.refuse("window_changed")
        self.assertFalse(self.backend.observations)

    def test_post_read_deadline(self):
        clock = [0.]
        self.change(lambda row,_:clock.__setitem__(0,.011))
        with patch.object(queries.time,"perf_counter",side_effect=lambda:clock[0]):
            self.refuse("timeout",timeout_ms=10)

    def test_post_read_input_change(self):
        self.change(lambda row,_:setattr(self.backend,"tick",1))
        self.refuse("input_conflict")
        self.assertFalse(self.task._observations)

    def test_cli_observes_selected_inventory_record(self):
        with patch.object(d, "DesktopTask", return_value=d.DesktopTask(backend=Application())), \
                patch.object(sys, "stdin", io.StringIO(json.dumps(self.target))), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["get","value","--target-stdin","--id","field0"]),0)
        self.assertEqual(json.loads(out.getvalue())["data"]["value"],"old-1")

    def test_cli_bad_input_does_not_open_desktop(self):
        for payload in ('{"pid":1,"pid":2}', '[]', '{"p":NaN}', ' ' * 65537, 'private data'):
            with patch.object(d, "DesktopTask", side_effect=AssertionError), \
                    patch.object(sys, "stdin", io.StringIO(payload)), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cli.main(["snapshot","--target-stdin"]),2)
            self.assertEqual(json.loads(out.getvalue())["error"]["code"],"invalid_input")
            self.assertNotIn("private", out.getvalue())

    def test_cli_inventory_in_read_mode(self):
        for command, shown, omitted in (("list-windows","windows","apps"), ("list-apps","apps","windows")):
            backend = Application()
            with patch.object(d,"DesktopTask",return_value=d.DesktopTask(backend=backend)), \
                    redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cli.main([command,"--app","demo.exe","--pid","100"]), 0)
            answer = json.loads(out.getvalue())["data"]
            self.assertNotIn(omitted,answer)
            self.assertEqual(answer[shown][0]["pid"],100)
            self.assertFalse(backend.invocations or backend.log)
            backend.activate.assert_not_called()


@unittest.skipUnless(sys.platform == "win32" and os.getenv("GS_DESKTOP_LIVE_TEST") == "1",
                     "opt-in disposable lifecycle windows")
class RealQueries(unittest.TestCase):
    def test_same_title_window_selection(self):
        with fixture.LiveLifecycle().fixture("pair", write=False) as (task, exe, root, proc, wait):
            rows = task.inventory(exe.name, pid=proc.pid, titles=True)["windows"]
            records = [row["exact"] for row in rows if "exact" in row]
            self.assertEqual(len(records), 2)
            observed = []
            for record in records:
                data = queries.observe(task, "get", record, key="value",
                                       where={"id":"171","role":"textfield"})
                observed.append(data["value"])
            self.assertCountEqual(observed, ["doc-001", "doc-002"])
            self.assertEqual(task.counts["full_snapshots"], 2)
            self.assertFalse(task.write or task.grants)
