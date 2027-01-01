"""Independent GS read paths. No real project, physical input or user application."""
from collections import Counter
import ctypes as C
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from test_desktop_task import Fake, d, f, widget
from test_desktop_evidence import graph
from test_background_controls import shared, button, checked, entry

nc = d.nc
Q = {"id": "field0"}
EDIT = dict(expected="old-1", value="new", plain=True)


@unittest.skipUnless(sys.platform == "win32" and os.getenv("GS_DESKTOP_LIVE_TEST") == "1",
                     "opt-in isolated Windows observation")
class ReadonlyWindows(unittest.TestCase):
    def test_two_identical_titles_no_activation_or_input(self):
        source = Path(__file__).resolve().parent / "tests/desktop/InactiveWindows.cs"
        compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            exe = root / f"GsRead{os.getpid()}.exe"
            subprocess.run([compiler, "/nologo", "/target:winexe", "/platform:x64", f"/out:{exe}", source],
                           cwd=root, check=True, timeout=30)
            with patch.dict(os.environ, AGENT_DESKTOP_HOME=str(root / "state")), d.DesktopTask() as task:
                displays = task.displays()
                self.assertGreaterEqual(len(displays), 1)
                self.assertEqual(sum(item["primary"] for item in displays), 1)
                proc = subprocess.Popen([exe, str(os.getpid())], cwd=root)
                try:
                    for _ in range(100):
                        if (root / "ready").exists():
                            break
                        self.assertIsNone(proc.poll())
                        time.sleep(.05)
                    ids = {"w-" + (root / f"{s}.hwnd").read_text() for s in "AB"}
                    rows = task.exact_windows(exe.name)
                    self.assertEqual({r["window_id"] for r in rows}, ids)
                    self.assertEqual({r["pid"] for r in rows}, {proc.pid})
                    self.assertEqual({r["title"] for r in rows}, {"GS test"})
                    self.assertEqual(len({r["process_instance"] for r in rows}), 1)
                    counts = []
                    with patch.object(task.backend, "activate", side_effect=AssertionError), \
                            patch.object(task.backend, "send", side_effect=AssertionError):
                        for row in rows:
                            win = task.attach_exact(row)
                            view = win.inspect()
                            exposed = list(view.iter_query({"window_id": row["window_id"], "pid": proc.pid},
                                                           fields=("role", "name", "native_id", "ref_id")))
                            self.assertGreater(len(exposed), 2)
                            counts.append(len(exposed))
                            preview = win.capability({"role":"button","name":"Count"}, "click", mode="read")
                            self.assertEqual(preview["status"], "planned")
                            report = shared.perform(proc.pid, row["window_id"], exe.name, [("click","Count")])
                            self.assertEqual(report, {"apply":False,"results":["planned"]})
                            surfaces = win.process_surfaces()
                            self.assertEqual(surfaces["pid"], proc.pid)
                            self.assertIsNone(surfaces["owner_window"])
                            for key, wrong in (("pid", os.getpid()), ("thread_id", 0), ("title", ""),
                                               ("process_instance", "windows-proc-v1:0:1")):
                                with self.assertRaises(d.TaskError):
                                    task.attach_exact(dict(row, **{key: wrong}))
                    child = int((root / "A.canvas").read_text())
                    monitor, dpi, scale = nc._dpi_queries()
                    percent = C.c_int32()
                    self.assertEqual(scale(monitor(child, 0), C.byref(percent)), 0)
                    blocked = dpi(child)*100 != percent.value*96
                    if blocked:
                        with self.assertRaisesRegex(ValueError, "POLICY_DENIED"):
                            nc._check_pixel_dpi(child)
                    else:
                        nc._check_pixel_dpi(child)
                    print("GS live observations", json.dumps(dict(windows=len(rows), nodes=counts,
                          dpi_guard_blocked=blocked, window_dpi=dpi(child), monitor_percent=percent.value,
                          surfaces=len(surfaces["items"]), displays=[(r["bounds"], r["scale"]) for r in displays])))
                finally:
                    (root / "done").touch()
                    proc.wait(timeout=8)
                    self.assertEqual(proc.returncode, 0)
                    self.assertFalse(list(root.glob("*.activated")))
                    self.assertFalse(list(root.glob("*.events")))
                    self.assertFalse(list(root.glob("*.tile")))
                self.assertEqual(task.exact_windows(exe.name), [])
                with self.assertRaises(d.TaskError):
                    task.attach_exact(rows[0])
                with self.assertRaises(d.TaskError):
                    win.inspect()


def canvas():
    children = []
    for i in range(247):
        box = [i*10, 2, 9, 8]
        if i < 131:
            label = "video" if i < 19 else "image" if i < 22 else f"row-{i}"
            children.append(dict(role="group", name=label, bounds=box))
        else:
            j = i-131
            label = "video" if j < 23 else "image" if j < 46 else "row-23"
            children.append(dict(role="switch", name=f"candidate-{j}", bounds=box,
                                 description=f"{label} → row-{22+j%109}", role_description="relation",
                                 subrole="path", available_actions=["Toggle"], ref_id=f"@s1:e{i}"))
    return dict(complete=True, snapshot_id="s1", window=dict(id="w-9"), app="demo.exe",
                tree=dict(role="region", name="Canvas", bounds=[0, 0, 2500, 200], children=children))


class Queries(unittest.TestCase):
    def setUp(self):
        self.b = Fake()
        self.t = self.enterContext(d.DesktopTask(write=True, backend=self.b))
        self.w = self.t.window("w-9", "demo.exe", 100)
        self.doc = canvas()
        self.b.snapshot = Mock(return_value=self.doc)
        self.v = self.w.inspect()
        self.q = {"parent": {"role": "region"}}

    def tearDown(self):
        self.assertEqual(self.b.log, [])
        self.assertEqual(self.b.active, 44)

    def test_full_iteration_and_compact_projection(self):
        first = self.v.query({"role": "group"})
        self.assertEqual((first["count"], len(first["items"])), (131, 12))
        self.assertEqual(tuple(first["items"][0]), d.DEFAULT_FIELDS)
        self.assertEqual(self.v.query({"name":"video"})["count"], 19)
        self.assertEqual(self.v.query({"name":"image"})["count"], 3)
        page = self.v.page(self.q, limit=200)
        self.assertEqual((page["count"], len(page["items"]), page["partial"], page["clipped"],
                          page["virtualized"]), (247, 200, False, True, None))
        last = self.v.page(self.q, limit=200, cursor=page["next_cursor"])
        self.assertEqual((len(last["items"]), last["clipped"], last["next_cursor"]), (47, False, None))
        rows = list(self.v.iter_query(self.q))
        self.assertEqual(page["items"] + last["items"], rows)
        self.assertEqual([r["bounds"][0] for r in rows], list(range(0,2470,10)))
        self.assertTrue(all(r["id"] is None for r in rows))
        self.b.snapshot.assert_called_once()

    def test_relation_candidates_no_inferred_edges(self):
        index = graph.semantic_index(self.v, {"role": "region"})
        self.assertEqual(index["counts"], {"switch":116, "group":131})
        self.assertEqual(len(index["items"]), 247)
        self.assertEqual(index["topology"], "unavailable")
        self.assertNotIn("links", index)
        self.assertEqual(Counter(i["reason"] for i in index["unresolved"]),
                         {"ambiguous":46,"unverified":70})
        self.assertEqual([r["item"] for r in index["unresolved"]], list(range(131,247)))
        self.assertEqual(index["unresolved"][0]["endpoint_counts"], [19,1])
        self.assertEqual(index["unresolved"][23]["endpoint_counts"], [3,1])
        for i, hint in enumerate((None, "video → missing", "row-30 → missing", "no arrow")):
            self.doc["tree"]["children"][131+i]["description"] = hint
        self.doc["tree"]["children"][134]["name"] = "one → two"
        self.doc["tree"]["children"][134]["description"] = "two → one"
        fresh = graph.semantic_index(self.w.inspect(), {"role": "region"})
        self.assertEqual([i["reason"] for i in fresh["unresolved"][:4]],
                         ["unknown", "ambiguous", "missing", "conflicting_hints"])
        with self.assertRaisesRegex(d.TaskError, "unique IDs"):
            f.canvas_index(self.v, {"role": "group"})
        with self.assertRaisesRegex(d.TaskError, "unverified hints"):
            f.canvas_index(self.v, {"role": "node"}, edge_labels={"role": "switch"})

    def test_ambiguity_stops_before_dispatch(self):
        for name in ("video","image"):
            with self.assertRaises(d.TaskError) as context:
                self.w.perform({"name":name}, "click", mode="background", verify=lambda _: True)
            self.assertEqual(context.exception.code, "ambiguous")
            self.assertEqual(context.exception.info["delivery"], "not_sent")

    def test_description_only_and_distinct_completeness_signals(self):
        query = dict(role_description="relation", subrole="path", description="video → row-22",
                     available_actions=["Toggle"], window_id="w-9", app="demo.exe", pid=100,
                     parent_role="region", group="Canvas")
        row = self.v.one(query)
        self.assertEqual(row["available_actions"], row["actions"])
        self.assertIsNone(row["native_id"])
        self.assertIsNone(row["automation_id"])
        self.assertIsNone(self.v.one({"name": "row-29"})["available_actions"])
        self.doc["tree"]["children"][131]["description"] = "changed"
        diff = self.v.diff(self.w.inspect(), self.q)
        self.assertEqual(diff["count"], 1)
        self.assertEqual(diff["items"][0]["basis"], "tree_position")
        self.assertEqual(diff["items"][0]["after"]["description"], "changed")
        self.doc["virtualized"] = False
        self.doc["tree"]["children"][3]["subtree_truncated"] = True
        r = self.w.inspect().page({"role":"switch"},limit=200)
        self.assertEqual((r["partial"],r["clipped"],r["virtualized"]), (True,False,False))
        self.doc["tree"]["children"][3] = dict(role="group", virtualized=True)
        r = self.w.inspect().page({"role":"switch"},limit=200)
        self.assertEqual((r["partial"],r["clipped"],r["virtualized"]), (False,False,True))

    def test_cursor_and_refs_stop_on_refresh_even_with_same_snapshot_id(self):
        page = self.v.page(self.q)
        token = page["next_cursor"]
        for q, fields, cur in (({},d.DEFAULT_FIELDS,token), (self.q,("role",),token),
                               (self.q,d.DEFAULT_FIELDS,"13:"+token.split(":")[1])):
            with self.assertRaises(d.TaskError):
                self.v.page(q, fields=fields, cursor=cur)
        pending = self.v.iter_query(self.q)
        next(pending)
        ref = dict(ref_id="@s1:e131", observation=page["observation"])
        self.assertEqual(self.v.one(ref)["name"], "candidate-0")
        with self.assertRaises(d.TaskError):
            self.v.query({"ref_id":"@s1:e131"})
        new = self.t.window("w-9","demo.exe",100,depth=5).inspect()
        for view in (self.v, new):
            with self.assertRaises(d.TaskError):
                view.page(self.q, cursor=token)
            with self.assertRaises(d.TaskError):
                view.query({"has":ref})
        with self.assertRaises(d.TaskError):
            next(pending)
        self.assertIsNone(self.v.one({"name":"candidate-0"})["ref_id"])
        for q in (ref, {"has":ref}):
            with self.assertRaises(d.TaskError):
                self.w.perform(q,"check",mode="background")
        self.assertEqual(self.b.snapshot.call_count,2)

    def test_native_aliases_hierarchy_and_protected_descendants(self):
        leaf = widget("button", "Open", "open", ref_id="@s1:e1", description="tip", subrole="widget",
                      available_actions=["Click"], role_description="button hint")
        self.doc["tree"]["children"] = [widget("group","G","g",children=[
            widget("node","N","n",children=[leaf])])]
        view = self.w.inspect()
        query = dict(id="open",id_kind="automation_id",native_id=leaf["native_id"],automation_id="open",
                     parent_id="n",node_id="n",group_id="g",actions=["Click"],available_actions=["Click"])
        row = view.one(query)
        row["native_id"].clear()
        row["actions"].clear()
        self.assertEqual(view.one(query)["native_id"]["value"],"open")
        self.assertEqual(view.one(query)["actions"], ["Click"])
        self.doc["tree"]["children"][0]["states"] = ["protected"]
        row = self.w.inspect().one({"role":"button"})
        self.assertEqual(row["name"], "")
        self.assertEqual(row["path"][-2:], ["",""])
        for key in ("id", "id_kind", "description", "role_description","subrole","native_id","ref_id","automation_id",
                    "value","available_actions","parent_id","group_id","node_id"):
            self.assertIsNone(row[key], key)


class Capability(unittest.TestCase):
    def setUp(self):
        self.b = Fake()
        self.t = self.enterContext(d.DesktopTask(write=True, backend=self.b))
        self.w = self.t.window("w-9","demo.exe",100)
        self.b.activate = Mock(side_effect=AssertionError("never activate"))

    def tearDown(self):
        self.b.activate.assert_not_called()

    def test_no_send_and_no_fallback(self):
        self.b.send = Mock(side_effect=AssertionError("probe cannot send"))
        self.assertEqual(self.w.capability(Q,"set_value",**EDIT)["status"], "available")
        self.assertEqual(self.w.capability(Q,"double_click",mode="read")["status"], "planned")
        self.assertEqual(self.w.perform(Q,"double_click")["status"], "planned")
        self.assertEqual(self.w.capability(Q,"double_click")["status"], "unsupported")
        self.assertEqual(self.w.capability(Q,"focus",mode="foreground")["status"], "permission")
        self.assertEqual(self.w.capability(Q,"key-down")["status"], "policy_denied")
        self.assertEqual(self.w.capability(Q,"click")["status"], "insufficient_evidence")
        self.assertEqual(self.w.capability({"role":"textfield"},"focus")["code"], "ambiguous")
        self.t.allow_foreground(self.w, actions=["focus","double_click"], authorized=True)
        self.assertEqual(self.w.capability(Q,"focus",mode="foreground")["status"], "policy_denied")
        self.b.active = 9
        self.assertEqual(self.w.capability(Q,"double_click",mode="foreground")["status"],
                         "insufficient_evidence")
        self.assertEqual(self.w.capability(Q,"focus",mode="foreground")["status"], "available")
        self.assertEqual(self.w.capability(Q,"set_value",**EDIT)["code"], "input_conflict")
        self.b.active = 44
        self.b.fault = "protected"
        self.assertEqual(self.w.capability(Q,"set_value",**EDIT)["status"], "permission")
        self.b.fault = "partial"
        self.assertEqual(self.w.capability(Q,"click")["status"], "insufficient_evidence")
        self.b.send.assert_not_called()
        self.assertEqual(self.t.counts["foreground"], 0)
        self.assertEqual(self.t.counts["background"], 0)

    def test_subtree_anchor_is_renewed_and_refreshed_after_another_view(self):
        full = self.w.inspect()
        local = self.w.refresh({"id":"g0"})
        self.assertNotEqual(full.observation,local.observation)
        self.w.refresh({"id":"g0"})
        self.assertEqual([r[2] for r in self.b.observations], [None,"@s1:e5","@s2:e5"])
        self.t.window("w-9","demo.exe",100,depth=6).inspect()
        self.w.refresh({"id":"g0"})
        self.assertEqual([r[2] for r in self.b.observations[-2:]], [None,"@s5:e5"])
        with self.assertRaises(d.TaskError):
            full._ref((0,))

    def test_pre_send_observation_invalidates_dispatch(self):
        with self.assertRaisesRegex(d.TaskError,"preflight changed"):
            self.w.perform(Q,"set_value",mode="background",before_send=self.w.inspect,**EDIT)
        self.assertEqual(self.b.log, [])

    def test_read_task_cannot_grant_writes(self):
        with d.DesktopTask(backend=Fake()) as task:
            w = task.window("w-9","demo.exe",100)
            self.assertEqual(w.capability(Q,"set_value",**EDIT)["code"], "write_required")
            self.assertEqual(w.capability(Q,"set_value",mode="read",**EDIT)["status"], "planned")
            self.assertFalse(task.write)
            self.assertEqual(task.backend.log, [])

    def test_error_codes_and_deadline(self):
        for error, status, code in (
                (ValueError("POLICY_DENIED"), "policy_denied", "policy_denied"),
                (ValueError("PERM_DENIED"), "permission", "permission"),
                (PermissionError(), "permission", "permission"),
                (TimeoutError(), "insufficient_evidence", "timeout"),
                (OSError("ACTION_NOT_SUPPORTED"), "unsupported", "unsupported"),
                (ValueError("DELIVERY_UNKNOWN"), "unknown", "unknown"),
                (OSError("TIMEOUT"), "insufficient_evidence", "timeout"),
                (OSError("unavailable"), "insufficient_evidence", "unavailable")):
            with self.subTest(error=error), patch.object(self.b,"snapshot",side_effect=error) as observe:
                result = self.w.capability(Q,"set_value",**EDIT)
                self.assertEqual((result["status"],result["code"],result["probe_delivery"]),
                                 (status,code,"not_sent"))
                self.assertEqual(result["delivery"], "unknown" if status=="unknown" else "not_sent")
                observe.assert_called_once()
        with patch.object(self.b,"snapshot",return_value=None):
            self.assertEqual(self.w.capability(Q,"click")["status"], "insufficient_evidence")
        with patch.object(d.time, "monotonic", side_effect=[80,81]):
            self.assertEqual(self.w.capability(Q,"set_value",timeout_ms=50,**EDIT)["code"], "timeout")
        self.assertEqual(self.b.log, [])

    def test_unknown_and_pending_block_probes_until_recheck(self):
        self.b.fault = "timeout"
        with self.assertRaises(d.TaskError) as ctx:
            self.w.perform(Q,"set_value",mode="background",**EDIT)
        self.assertEqual(ctx.exception.info["delivery"], "unknown")
        count = len(self.b.observations)
        self.b.fault = None
        r = self.w.capability(Q,"set_value",**EDIT)
        self.assertEqual((r["status"], r["probe_delivery"], r["delivery"]), ("unknown","not_sent","unknown"))
        self.assertTrue(r["recheck_before_retry"])
        self.assertEqual(len(self.b.observations),count)
        self.t.resume(inspected=True)
        self.t.counts["save_pending"] = 1
        self.assertEqual(self.w.capability(Q,"set_value",**EDIT)["code"],"save_pending")
        self.t.counts["save_pending"] = 0
        self.assertEqual(self.w.capability(Q,"set_value",**EDIT)["status"],"available")
        self.assertEqual(len(self.b.log),1)


class ExactIdentity(unittest.TestCase):
    def test_observed_disappearance_retires_a_recycled_handle(self):
        b = Fake()
        row = dict(window_id="w-9",app="demo.exe",title="test",pid=100,accessible=True,
                   process_instance="windows-proc-v1:0:200")
        b.windows = Mock(side_effect=[[row.copy()], [row.copy()], [], [row.copy()]])
        with d.DesktopTask(backend=b) as task:
            record, = task.exact_windows("demo.exe")
            w = task.attach_exact(record)
            self.assertEqual(task.exact_windows("demo.exe"), [])
            with self.assertRaisesRegex(d.TaskError, "reappeared"):
                task.attach_exact(record)
            with self.assertRaises(d.TaskError):
                w.inspect()
            self.assertFalse(b.observations)

    def test_stamps_ownership_and_changed_instance(self):
        b = Fake()
        row = dict(window_id="w-9",app="demo.exe",title="test",pid=100,accessible=True,
                   process_instance="windows-proc-v1:0:200")
        b.windows = Mock(return_value=[row.copy()])
        with d.DesktopTask(backend=b) as task:
            record, = task.exact_windows("demo.exe")
            self.assertEqual(record["thread_id"],8)
            w = task.attach_exact(record)
            b.windows.return_value = [dict(row, accessible=False)]
            with self.assertRaisesRegex(d.TaskError,"accessibility"):
                task.attach_exact(record)
            b.windows.return_value = [row,row]
            with self.assertRaisesRegex(d.TaskError,"duplicate"):
                task.exact_windows("demo.exe")
            b.windows.return_value = [dict(row,process_instance="windows-proc-v1:0:201")]
            with self.assertRaisesRegex(d.TaskError,"stale"):
                task.attach_exact(record)
            def reused(pid):
                b.instance += 1
                return []
            b._surfaces = reused
            with self.assertRaisesRegex(d.TaskError,"process changed"):
                w.process_surfaces()
            with self.assertRaisesRegex(d.TaskError,"stale"):
                task.attach_exact(record)
        self.assertEqual(b.log, [])


class Lists(unittest.TestCase):
    def setUp(self):
        self.lib = Mock()
        self.lib.ad_init.return_value = 0
        self.lib.ad_action_size.return_value = 96
        self.lib.ad_adapter_create.return_value = 1234
        self.enterContext(patch.object(nc, "_load", return_value=self.lib))
        self.api = self.enterContext(nc.NativeControls())
        self.owned = []
        self.rows = [nc._Display(1,64,b"left",(-1600,-100,1600,900),False,1.25),
                     nc._Display(1,64,b"main",(0,0,2560,1440),True,1.5)]
        self.feed("displays","display",self.rows)

    def feed(self, name, base, rows, *, rc=0):
        def read(*args):
            C.cast(args[-1], C.POINTER(C.c_void_p))[0] = 5678
            return rc
        self.owned.extend(rows)
        getattr(self.lib,"ad_list_"+name).side_effect = read
        getattr(self.lib,"ad_"+base+"_list_count").return_value = len(rows)
        getattr(self.lib,"ad_"+base+"_list_get").side_effect = lambda _, i: C.pointer(rows[i])

    def test_mixed_dpi_and_release_on_decode_errors(self):
        rows = self.api.displays()
        self.assertEqual(rows[0],dict(id="left",bounds=[-1600,-100,1600,900],primary=False,scale=1.25))
        self.assertEqual(rows[1]["scale"],1.5)
        for k, v in (("version",2),("size",1),("scale",0),("scale",float("nan")),
                     ("id",b"main"),("id",None),("id",b"\xff")):
            old = getattr(self.rows[0],k)
            setattr(self.rows[0],k,v)
            with self.assertRaises(ValueError):
                self.api.displays()
            setattr(self.rows[0],k,old)
        self.lib.ad_display_list_get.side_effect = lambda *_: None
        with self.assertRaisesRegex(ValueError,"missing native item"):
            self.api.displays()
        self.assertEqual(self.lib.ad_display_list_free.call_count,9)
        self.assertEqual(rows[0]["id"],"left")

    def test_borrowed_strings_copied_before_free(self):
        w = nc._Window(b"w-9", b"old", b"demo.exe", 100, (-20,0,300,200), True, False)
        item = nc._ExactWindow(2,96,w,b"windows-proc-v1:0:200",True)
        self.feed("windows_exact","exact_window",[item])
        self.lib.ad_exact_window_list_free.side_effect = lambda _: setattr(item.window,"title",b"overwritten")
        row, = self.api.windows("demo.exe",exact=True)
        self.assertEqual((row["title"],row["bounds"][0]),("old",-20))
        self.lib.ad_exact_window_list_free.assert_called_once()
        item.version = 1
        with self.assertRaisesRegex(ValueError,"incompatible"):
            self.api.windows("demo.exe",exact=True)
        self.assertEqual(self.lib.ad_exact_window_list_free.call_count,2)
        surface = nc._ExactSurface(2,48,b"s",nc._Surface(b"menu",None,-1),b"sheet,dialog")
        self.feed("surfaces_exact","exact_surface",[surface])
        candidate, = self.api._surfaces(100)
        self.assertEqual(candidate,dict(surface_id="s",kind="menu",pid=100,title=None,
                                        item_count=None,unclassified=["sheet","dialog"]))
        self.lib.ad_exact_surface_list_free.assert_called_once()

    def test_disposition_before_free_on_typed_failure(self):
        events = []
        def capture(ptr):
            events.append("capture")
            state = C.cast(ptr,C.POINTER(nc._Delivery)).contents
            state.delivery, state.retry = 1, 0
            return 0
        self.lib.ad_last_error_delivery_semantics.side_effect = capture
        self.lib.ad_display_list_free.side_effect = lambda _: events.append("free")
        for rc, code in ((-14,"policy_denied"),(-1,"permission"),(-5,"unsupported"),(-9,"timeout"),
                         (-7,"window_changed"),(-15,"ambiguous"),(-2,"missing")):
            self.feed("displays","display",[],rc=rc)
            with self.assertRaises(nc.NativeFailure) as ctx:
                self.api.displays()
            self.assertEqual(d._native_error(ctx.exception),code)
            self.assertEqual(ctx.exception.disposition,(1,0))
        self.assertEqual(events,["capture","free"]*7)
        def uncertain(ptr):
            C.cast(ptr,C.POINTER(nc._Delivery)).contents.delivery = 2
            return 0
        with patch.object(self.lib.ad_last_error_delivery_semantics,"side_effect",uncertain):
            err = nc.NativeFailure("execute_by_ref",-5,self.lib)
            self.assertEqual(d._native_error(err),"unknown")
        self.lib.ad_last_error_delivery_semantics.side_effect = capture
        self.lib.ad_list_displays.side_effect = lambda *_: -1
        with self.assertRaises(nc.NativeFailure):
            self.api.displays()
        self.assertEqual(events[-2:],["free","capture"])

    def test_virtualized_or_unreadable_dpi_rejected(self):
        def scale(h, out):
            C.cast(out, C.POINTER(C.c_int32))[0] = 125
            return 0
        monitor, dpi = Mock(return_value=11), Mock(return_value=120)
        with patch.object(nc, "_dpi_queries", return_value=(monitor, dpi, scale)):
            nc._check_pixel_dpi(1)
            for value in (0, 96, 144):
                dpi.return_value = value
                with self.assertRaisesRegex(ValueError, "POLICY_DENIED"):
                    nc._check_pixel_dpi(1)
            dpi.return_value = 120
            monitor.side_effect = [11,12]
            with self.assertRaises(ValueError):
                nc._check_pixel_dpi(1)
        with patch.object(nc, "_dpi_queries", return_value=(lambda *_:11, dpi, lambda *_:-1)):
            with self.assertRaises(ValueError):
                nc._check_pixel_dpi(1)

    def test_adapter_lifetime_and_thread(self):
        errors = []
        def run():
            for op in (self.api.displays, lambda: self.api._surfaces(11), lambda: self.api.__exit__()):
                try:
                    op()
                except ValueError as exc:
                    errors.append(str(exc))
        thread = threading.Thread(target=run)
        thread.start()
        thread.join()
        self.assertEqual(len(errors),3)
        self.lib.ad_adapter_destroy.assert_not_called()
        self.api.__exit__()
        with self.assertRaises(ValueError):
            self.api.displays()
        self.lib.ad_adapter_destroy.assert_called_once_with(1234)
        self.lib.ad_list_displays.assert_not_called()


class BundledGroups(unittest.TestCase):
    def setUp(self):
        b = self.b = Fake()
        self.snap = dict(complete=True,app="demo.exe",window={"id":"w-9"},snapshot_id="s1",
                         tree={"children":[button(),dict(role="checkbox",name="Sound",
                               available_actions=["Toggle"],ref_id="@s1:e2")]})
        self.ops = [("click","Run"), ("check","Sound")]
        self.enterContext(patch.object(d, "Windows", return_value=b))
        self.guard = self.enterContext(patch.object(shared, "check_background_window"))
        b._observe_window = Mock()
        b._read = Mock(return_value=self.snap)
        b._send_control = Mock(side_effect=[entry(0,"click")["data"],checked()])
        self.cli = self.enterContext(patch.object(subprocess, "run", side_effect=AssertionError))

    def group(self, apply=True, independent=True, pid=100):
        return shared.perform(pid, "w-9", "demo.exe", self.ops, apply=apply, independent=independent)

    def tearDown(self):
        self.cli.assert_not_called()
        self.assertEqual(self.b.opened, self.b.closed)

    def test_preview_and_group_with_one_adapter(self):
        self.assertEqual(self.group(False),dict(apply=False, results=["planned","planned"]))
        self.b._send_control.assert_not_called()
        self.assertEqual(self.group(),dict(apply=True,results=["verify_effect","state_verified"]))
        self.assertEqual(self.b.opened,2)
        self.assertEqual(self.guard.call_count,2)
        self.assertEqual([c.args for c in self.b._send_control.call_args_list],
                         [("click","@s1:e1",9,100),("check","@s1:e2",9,100)])

    def test_whole_group_checked_before_first_send(self):
        self.assertIn("error",self.group(pid="tool.exe"))
        self.assertIn("error",self.group(independent=False))
        self.b._read.assert_not_called()
        for attrs in (dict(states=["mixed"]),dict(states=["disabled"]),dict(ref_id="@s9:e1"),
                      dict(name="absent"),dict(available_actions=[])):
            node = self.snap["tree"]["children"][1]
            with patch.dict(node,attrs):
                self.assertFalse(self.group()["recheck_before_retry"])
        self.b.active=9
        self.assertFalse(self.group()["recheck_before_retry"])
        self.b._send_control.assert_not_called()

    def test_process_replacement_before_second_group_send(self):
        def changed(window):
            if self.guard.call_count == 2:
                self.b.instance += 1
        self.guard.side_effect = changed
        result = self.group()
        self.assertIn("error", result)
        self.assertTrue(result["recheck_before_retry"])
        self.assertEqual(result["results"], ["verify_effect","planned"])
        self.b._send_control.assert_called_once_with("click","@s1:e1",9,100)

    def test_uncertain_first_action_not_retried(self):
        self.b._send_control.side_effect = TimeoutError()
        result = self.group()
        self.assertTrue(result["recheck_before_retry"])
        self.assertEqual(result["results"],["unknown","planned"])
        self.b._send_control.assert_called_once()
