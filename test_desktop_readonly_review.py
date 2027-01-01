"""Safety regressions for the first independent review of the read-only layer."""
from contextlib import contextmanager
import ctypes as C
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from test_desktop_task import Fake, d, f, widget
from test_desktop_series import Panels, series


BUTTON = {"role": "button", "name": "Count"}
FIELD = {"id": "field0"}
EDIT = dict(plain=True, expected="old-1", value="new")
SECOND = "GS second document"


@unittest.skipUnless(sys.platform == "win32" and os.getenv("GS_DESKTOP_LIVE_TEST") == "1",
                     "opt-in disposable Windows pair")
class ExactTitleWindows(unittest.TestCase):
    @contextmanager
    def pair(self, *, physical_pixels=False, plain_editor=False, nested_manual=False, popup=False):
        # The temporary process owns both windows. Always reap it, even on an assertion.
        source = Path(__file__).resolve().parent / "tests/desktop/InactiveWindows.cs"
        compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            exe = root / f"GsDoc{os.getpid()}.exe"
            subprocess.run([compiler, "/nologo", "/target:winexe", "/platform:x64", f"/out:{exe}", source],
                           check=True, cwd=root, timeout=30)
            with patch.dict(os.environ, AGENT_DESKTOP_HOME=str(root/"state")), d.DesktopTask(write=True) as task:
                args = [exe, str(os.getpid())]
                if physical_pixels:
                    args.append("--physical-pixels")
                if plain_editor:
                    args.append("--plain-editor")
                if nested_manual:
                    args.append("--nested-manual")
                if popup:
                    args.append("--popup")
                proc = subprocess.Popen(args, cwd=root)

                def wait_for(name):
                    end = time.monotonic()+5
                    while not (root/name).exists():
                        self.assertIsNone(proc.poll())
                        self.assertLess(time.monotonic(), end, name)
                        time.sleep(.01)

                def records():
                    return {r["window_id"]: r for r in task.exact_windows(exe.name) if r["pid"] == proc.pid}

                def finish():
                    (root / "done").touch()
                    proc.wait(timeout=8)
                    self.assertEqual(proc.returncode,0)
                    self.assertFalse(list(root.glob("*.activated")))

                try:
                    wait_for("ready")
                    pair = records()
                    a, b = ["w-" + (root / (side+".hwnd")).read_text() for side in "AB"]
                    self.assertEqual(set(pair), {a,b})
                    self.assertEqual(pair[a]["title"], pair[b]["title"])
                    yield task, root, proc, records, pair, a, b, wait_for, finish
                finally:
                    if proc.poll() is None:
                        finish()

    def exercise(self, scenario):
        # Capture the application's own events after the process has closed.
        with self.pair() as (task, root, _, records, pair, a, b, wait_for, finish):
            def events(side):
                file = root / (side + ".events")
                return file.read_text().splitlines() if file.exists() else []

            state = {}
            win = task.attach_exact(pair[a])

            def change():
                state["view"] = win.latest
                state["cursor"] = win.latest.page({}, limit=1)["next_cursor"]
                if scenario != "stable":
                    (root/"rename").touch()
                    wait_for("renamed")
                    if scenario == "enumerated":
                        after = records()
                        self.assertEqual((after[a]["title"], after[b]["title"]), (SECOND, "GS test"))
                        state["current"] = state["view"]._current()

            with patch.object(task.backend,"send",wraps=task.backend.send) as send:
                try:
                    r = win.perform(BUTTON,"click",mode="background",before_send=change,
                                    verify=lambda _: events("A")==["101/A-Count/0/2/2"])
                    result = r["status"], r["delivery"]
                except d.TaskError as e:
                    result = e.code, e.info["delivery"]
            finish()
            active = len(list(root.glob("*.activated")))
            print("GS title", json.dumps(dict(case=scenario,send=send.call_count,result=result,
                  events=[events("A"),events("B")],activations=active)))
            self.assertEqual(active,0)
            self.assertFalse(events("B"))
            if scenario == "stable":
                self.assertEqual((result,send.call_count,events("A")),
                                 (("verified","confirmed"),1,["101/A-Count/0/2/2"]))
            else:
                self.assertEqual((result,send.call_count,events("A")), (("window_changed","not_sent"),0,[]))
                if scenario=="enumerated":
                    self.assertFalse(state["current"])
                self.assertFalse(state["view"]._current())
                self.assertIsNone(state["view"].one(BUTTON)["ref_id"])
                self.assertIsNotNone(state["cursor"])
                with self.assertRaises(d.TaskError):
                    state["view"].page({}, limit=1, cursor=state["cursor"])

    def test_journal_veto_and_explicit_resubmission(self):
        with self.pair() as (task, root, _, records, pair, a, b, wait_for, finish):
            path = root / "progress.json"
            q = dict(role="checkbox", name="Preview")
            plan = [dict(id="preview",verb="check",where=q,observe=dict(q,states=["checked"]),
                         expect={"name":"Preview"})]

            def events(side):
                file = root / (side + ".events")
                return file.read_text().splitlines() if file.exists() else []

            def disk():
                return list(json.loads(path.read_bytes())["steps"].values())

            replace = os.replace
            def after_replace(src, dst):
                replace(src, dst)
                if Path(dst) == path and disk() == ["pending"]:
                    (root/"rename").touch()
                    wait_for("renamed")

            first = task.attach_exact(pair[a])
            with patch.object(f.os,"replace",after_replace), patch.object(
                    task.backend,"send",wraps=task.backend.send) as send:
                refused = f.batch(first,plan,path,apply=True)
            before = disk()
            self.assertEqual((refused["failures"]["preview"]["code"],refused["delivery"],refused["writes"]),
                             ("window_changed","not_sent",0))
            self.assertEqual((send.call_count,events("A"),events("B")),(0,[],[]))
            self.assertFalse(list(root.glob("*.activated")))
            self.assertEqual(records()[a]["title"],SECOND)
            (root/"restore").touch()
            wait_for("restored")
            with d.DesktopTask(write=True) as fresh:
                win = fresh.attach_exact(pair[a])
                self.assertNotIn("checked",win.inspect().one(q)["states"])
                with patch.object(fresh.backend,"send",wraps=fresh.backend.send) as retry:
                    done = f.batch(win,plan,path,apply=True)
                    if done["status"] == "complete":
                        self.assertEqual(f.batch(win,plan,path,apply=True)["writes"],0)
                        self.assertIn("checked",win.inspect().one(q)["states"])
            finish()
            print("GS journal",json.dumps(dict(first=[refused["delivery"],send.call_count,before],
                  resubmitted=[done["status"],done["delivery"],retry.call_count,disk()],
                  events=[events("A"),events("B")],activations=len(list(root.glob("*.activated"))))))
            self.assertEqual((before,refused["checkpoints"]),([],{}))
            self.assertEqual((done["status"],done["writes"],retry.call_count,disk()),("complete",1,1,["done"]))
            self.assertEqual((events("A"),events("B")),(["102/A-Preview/1/2/2"],[]))

    def test_native_checkpoint_veto_inside_final_gate(self):
        with self.pair() as (task, root, _, records, pair, a, b, wait_for, finish):
            path = root / "panel.json"
            win = task.attach_exact(pair[a])
            panel = series.CheckboxPanel.locate(win,[dict(role="checkbox",id="102",name="Preview")])
            self.assertEqual(panel.values,(False,))
            replace = os.replace
            def rename(src,dst):
                replace(src,dst)
                if Path(dst) == path and "pending" in json.loads(path.read_bytes())["steps"].values():
                    (root/"rename").touch()
                    wait_for("renamed")

            with patch.object(f.os,"replace",rename), self.assertRaises(d.TaskError) as refused:
                panel.set([True],path,apply=True)
            info = refused.exception.info
            self.assertEqual((info["code"],info["delivery"],info["attempted"]),("window_changed","not_sent",0))
            self.assertEqual(json.loads(path.read_bytes())["steps"],{})
            self.assertFalse(list(root.glob("*.events")))
            self.assertEqual(records()[a]["title"],SECOND)
            (root/"restore").touch()
            wait_for("restored")
            self.assertEqual(panel.read(),(False,))
            task.resume(inspected=True)
            result = panel.set([True],path,apply=True)
            self.assertEqual(panel.set([True],path,apply=True)["writes"],0)
            self.assertEqual((panel.read(),result["writes"]),((True,),1))
            finish()
            events = (root/"A.events").read_text().splitlines()
            self.assertEqual(events,["102/A-Preview/1/2/2"])
            self.assertFalse((root/"B.events").exists())
            self.assertEqual(list(json.loads(path.read_bytes())["steps"].values()),["done"])
            print("GS native gate",json.dumps(dict(attempted=info["attempted"],resubmitted=result["writes"],
                  events=[events,[]],activations=len(list(root.glob("*.activated"))))))

    def test_handoff_invalidates_native_panel_coverage(self):
        # The windows, DLL reads, panel and event logs are real. Inject only
        # the foreground sample and the provider's change in visible scope.
        with self.pair() as (task, root, _, _, pair, a, _, _, finish):
            win = task.attach_exact(pair[a])
            panel = series.CheckboxPanel.locate(win,[dict(role="checkbox",id="102",name="Preview")])
            path = root / "handoff.json"
            original = task.backend.snapshot
            old = win.inspect()
            cursor = old.page({},limit=1)["next_cursor"]
            with patch.object(task.backend,"front",return_value=win.hwnd), self.assertRaises(d.TaskError) as caught:
                win.perform(BUTTON,"click",mode="background",verify=lambda _:True)
            self.assertEqual((caught.exception.code,caught.exception.info["delivery"]),("input_conflict","not_sent"))
            self.assertTrue(task.paused)
            expired_on_pause = not old._current()
            self.assertEqual(panel.read(),(False,))
            task.resume(inspected=True)
            expired_on_resume = not old._current()

            def visible(*args):
                return dict(original(*args),visible_only=True)

            with patch.object(task.backend,"snapshot",side_effect=visible) as observed:
                try:
                    result = panel.set([True],path,apply=True)
                except d.TaskError as error:
                    result = error.info
            checked = panel.read()
            finish()
            events = [(root/name).read_text().splitlines() if (root/name).exists() else []
                      for name in ("A.events","B.events")]
            print("GS handoff",json.dumps(dict(injected=["foreground","visible_only"],scans=observed.call_count,
                  writes=task.counts["background"],expired=[expired_on_pause,expired_on_resume],checked=checked,
                  journal=path.exists(),events=events,activations=len(list(root.glob("*.activated"))))))
            self.assertTrue(expired_on_pause and expired_on_resume)
            self.assertIsNotNone(cursor)
            with self.assertRaises(d.TaskError):
                old.page({},limit=1,cursor=cursor)
            self.assertEqual((observed.call_count,task.counts["background"],checked,events), (1,0,(False,),[[],[]]))
            self.assertFalse(path.exists())
            self.assertEqual((result["delivery"],result["evidence"]), ("not_sent","virtualized"))

    def test_unsafe_pixel_routes_reject_before_dispatch(self):
        with self.pair() as (task, root, proc, _, pair, a, b, _, finish):
            api = task.native
            child = int((root/"A.canvas").read_text())
            # Use the real canvases, marks, coordinates and DLL. If the desktop
            # has no mismatch, vary only the monitor scale reading in this test.
            monitor, dpi, scale = d.nc._dpi_queries()
            actual = C.c_int32()
            self.assertEqual(scale(monitor(child,0),C.byref(actual)),0)
            actual_dpi = dpi(child)
            simulated = actual_dpi*100 == actual.value*96
            if simulated:
                def different_scale(handle, output):
                    C.cast(output,C.POINTER(C.c_int32))[0] = 125 if actual.value != 125 else 100
                    return 0
                self.enterContext(patch.object(d.nc,"_dpi_queries",return_value=(monitor,dpi,different_scale)))
            with self.assertRaisesRegex(ValueError,"POLICY_DENIED"):
                d.nc._check_pixel_dpi(child)
            first = (a,pair[a]["app"],child)
            second = (b,pair[b]["app"],int((root/"B.canvas").read_text()))
            kw = dict(expected_pid=proc.pid)
            region = (20,18,64,64)
            before = api.raster_mark(*first,region,**kw)
            after = api.raster_mark(*second,(112,18,64,64),**kw)
            hit = api.raster_locate(*first,before,after,**kw)
            self.assertEqual(hit["point"],[52,50])
            reports = [api.raster_select(*first,before,after,hit["target"],**kw,release_only=True,apply=True)]
            sample = api.raster_sample(*first,region,**kw)
            for delta in (None,(16,0)):
                found = api.raster_find(*first,sample,**kw,drag_by=delta)
                self.assertEqual(found["point"],[52,50])
                reports.append(api.raster_gesture(*first,sample,found["target"],**kw,drag_by=delta,
                                                  background_safe=True,apply=True))
            for report in reports:
                self.assertIn("POLICY_DENIED",report["error"])
                self.assertEqual((report["results"],report["recheck_before_retry"]),([],False))
            finish()
            self.assertFalse(list(root.glob("*.tile")))
            self.assertFalse(list(root.glob("*.events")))
            print("GS pixel",json.dumps(dict(simulated_scale=simulated,actual_percent=actual.value,
                                             window_dpi=actual_dpi,reports=reports)))

    def test_changed_title_observed_in_callback(self):
        self.exercise("enumerated")

    def test_changed_title_caught_at_dispatch(self):
        self.exercise("direct")

    def test_stable_title_one_delivery(self):
        self.exercise("stable")


class Titles(Fake):
    title = "GS test"

    def windows(self, app, *, exact=False):
        return [dict(app=app, window_id="w-9", pid=100, title=self.title, accessible=True,
                     process_instance="windows-proc-v1:0:200")]

    def snapshot(self, *args):
        snap = super().snapshot(*args)
        snap["window"]["title"] = self.title
        snap["tree"]["children"].append(widget("button","Count","btn",available_actions=["Click"],
                                                ref_id=f"@{snap['snapshot_id']}:e8"))
        return snap


class DispatchIdentity(unittest.TestCase):
    def setUp(self):
        self.b = Titles()
        self.t = self.enterContext(d.DesktopTask(write=True, backend=self.b))
        self.w = self.t.attach_exact(self.t.exact_windows("demo.exe")[0])
        self.b.activate = Mock(side_effect=AssertionError("unexpected activation"))

    def click(self, callback):
        return self.w.perform(BUTTON, "click", mode="background", before_send=callback,
                              verify=lambda _: len(self.b.log) == 1)

    def blocked(self, change):
        state = {}

        def callback():
            view = state["view"] = self.w.latest
            state["cursor"] = view.page({},limit=1)["next_cursor"]
            state["selector"] = view.one(BUTTON)
            change()
            state["still_live"] = view._current()

        with self.assertRaises(d.TaskError) as error:
            self.click(callback)
        self.assertEqual((error.exception.code,error.exception.info["delivery"]),("window_changed","not_sent"))
        self.assertFalse(self.b.log)
        self.b.activate.assert_not_called()
        view, target = state["view"], state["selector"]
        self.assertFalse(view._current())
        self.assertIsNone(view.one(BUTTON)["ref_id"])
        self.assertIsNotNone(state["cursor"])
        with self.assertRaises(d.TaskError):
            view.page({},limit=1,cursor=state["cursor"])
        with self.assertRaises(d.TaskError):
            view.one({k:target[k] for k in ("ref_id","observation")})
        return state

    def test_direct_title_check(self):
        self.blocked(lambda: setattr(self.b, "title", SECOND))

    def test_observed_change_even_if_title_returns(self):
        def change():
            self.b.title = SECOND
            self.assertEqual(self.t.exact_windows("demo.exe")[0]["title"],SECOND)
            self.b.title = "GS test"
        self.assertFalse(self.blocked(change)["still_live"])

    def test_process_replacement_invalidates_even_if_callback_catches_error(self):
        def change():
            self.b.instance += 1
            with self.assertRaises(d.TaskError):
                self.t.exact_windows("demo.exe")
            self.b.instance -= 1
        self.assertFalse(self.blocked(change)["still_live"])

    def test_unchanged_exact_target(self):
        self.assertEqual(self.click(lambda: self.t.exact_windows("demo.exe"))["status"],"verified")
        self.assertEqual(len(self.b.log),1)
        self.b.activate.assert_not_called()


class RestoredDispatch(unittest.TestCase):
    edits = [({"id":f"field{i}","name":"Name"},f"old-{i+1}",f"new-{i+1}") for i in range(2)]

    def setUp(self):
        self.backend = Panels()
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "checkpoint.json"

    def dispatches(self):
        return len(self.backend.log) + len(self.backend.sent)

    def run_plan(self, win, kind, path=None):
        file = path or self.path
        if kind == "batch":
            return f.batch(win,f.renames(self.edits),file,apply=True,on_failure="skip")
        if kind == "native":
            return series.native_renames(win,self.edits,file,apply=True)
        return series.CheckboxPanel(win,[1,2]).set([True,True],file,apply=True)

    def unknown(self, win, kind):
        if kind == "batch":
            report = self.run_plan(win,kind)
            self.assertEqual(report["status"],"paused")
            self.assertEqual(report["checkpoints"], {"1":"pending"})
        else:
            with self.assertRaises(d.TaskError) as caught:
                self.run_plan(win,kind)
            report = caught.exception.info
        self.assertEqual(report["delivery"],"unknown")
        self.assertTrue(report["recheck_before_retry"])
        self.assertTrue(win.task.paused and win.task._unconfirmed_dispatch)
        self.assertEqual(self.dispatches(),1)

    def restore(self, kind):
        b = self.backend
        b.fault = "timeout" if kind == "batch" else "lost"
        with d.DesktopTask(write=True,backend=b) as task:
            self.unknown(task.window("w-9","demo.exe",100),kind)
        b.fault = None
        task = self.enterContext(d.DesktopTask(write=True,backend=b))
        return task.window("w-9","demo.exe",100)

    def blocked(self, win):
        task = win.task
        self.assertTrue(task.paused and task._unconfirmed_dispatch)
        self.assertEqual(win.capability(FIELD,"set_value",**EDIT)["status"],"unknown")
        self.assertEqual(win.read_text(FIELD),"old-1")
        other = task.window("w-11","demo.exe",100)
        def write(w):
            return w.perform(FIELD,"set_value",mode="background",**EDIT)
        for w in (win,other):
            with self.assertRaises(d.TaskError):
                write(w)
        with self.assertRaises(d.TaskError):
            task.queue().call("later",other,write).run()
        with self.assertRaises(d.TaskError):
            _ = task.native
        for kind in ("batch","native","checks"):
            with self.assertRaises(d.TaskError):
                self.run_plan(win,kind,self.path.with_name("other.json"))
        self.assertFalse(self.path.with_name("other.json").exists())
        self.assertEqual(self.dispatches(),1)

    def exercise(self, kind):
        win = self.restore(kind)
        self.unknown(win,kind)
        self.blocked(win)
        win.task.resume(inspected=True)
        self.blocked(win)
        # Independent evidence of the earlier delivery arrives later.
        if kind == "checks":
            self.backend.checks[0] = True
        else:
            self.backend.values[0] = "new-1"
        report = self.run_plan(win,kind)
        self.assertEqual((report["status"],report["writes"]),("complete",1))
        self.assertFalse(win.task.paused or win.task._unconfirmed_dispatch)
        self.assertEqual(self.run_plan(win,kind)["writes"],0)
        self.assertEqual(self.dispatches(),2)
        self.assertEqual(list(json.loads(self.path.read_text())["steps"].values()),["done","done"])
        if kind == "batch":
            self.assertEqual([item[0][-1] for item in self.backend.log],["1","2"])
        else:
            self.assertEqual(self.backend.sent,[0,1])

    def test_batch_recovery(self):
        self.exercise("batch")

    def test_native_recovery(self):
        self.exercise("native")

    def test_checkbox_recovery(self):
        self.exercise("checks")

    def test_unreadable_native_postcondition_remains_unknown(self):
        win = self.restore("native")
        with patch.object(self.backend,"snapshot",side_effect=OSError("TIMEOUT")):
            self.unknown(win,"native")
        self.blocked(win)

    def test_panel_recovery_read_fails(self):
        win = self.restore("checks")
        panel = series.CheckboxPanel(win,[1,2])
        with patch.object(self.backend,"series",side_effect=OSError("unavailable")):
            with self.assertRaises(d.TaskError) as caught:
                panel.set([True,True],self.path,apply=True)
        self.assertEqual(caught.exception.info["delivery"],"unknown")
        self.blocked(win)

    def test_missing_journal_does_not_unlock(self):
        win = self.restore("batch")
        self.unknown(win,"batch")
        self.path.unlink()
        with self.assertRaises(d.TaskError):
            self.run_plan(win,"batch")
        self.blocked(win)

    def test_later_pending_blocks_earlier_unattempted_step(self):
        # First pass skips a missing first row and times out sending the second.
        self.backend.fault = "timeout"
        original = self.backend.snapshot
        def only_second(*args):
            snap = original(*args)
            snap["tree"]["children"].pop(0)
            return snap
        with d.DesktopTask(write=True,backend=self.backend) as task, patch.object(
                self.backend,"snapshot",only_second):
            r = self.run_plan(task.window("w-9","demo.exe",100),"batch")
            self.assertEqual((r["writes"],r["checkpoints"]),(1,{"2":"pending"}))
        self.backend.fault = None
        with d.DesktopTask(write=True,backend=self.backend) as task:
            win = task.window("w-9","demo.exe",100)
            r = self.run_plan(win,"batch")
            self.assertEqual((r["delivery"],r["writes"],r["checkpoints"]),("unknown",0,{"2":"pending"}))
            self.blocked(win)

    def test_checkpoint_failure_after_independent_match_keeps_barrier(self):
        win = self.restore("native")
        self.backend.values[0] = "new-1"
        with patch.object(f.os,"replace",side_effect=OSError("write failed")):
            self.unknown(win,"native")
        self.assertEqual(win.capability(FIELD,"set_value",**EDIT)["status"],"unknown")
        self.assertEqual(self.run_plan(win,"native")["writes"],1)
        self.assertEqual(self.backend.sent,[0,1])


class Slice(Panels):
    local_fields = True
    direct_fields = True
    visible = 0
    have_id = False
    marker = "visible_only"

    def snapshot(self,*args):
        snap = super().snapshot(*args)
        row = snap["tree"]["children"][self.visible]
        if not self.have_id:
            row["children"][1].pop("native_id")
        snap["tree"]["children"] = [row]
        if self.marker:
            snap[self.marker] = True
        return snap


class ScopedFields(unittest.TestCase):
    def setUp(self):
        self.b = Slice()
        self.b.values = ["old-1","old-1"]
        self.t = self.enterContext(d.DesktopTask(write=True,backend=self.b))
        self.w = self.t.window("w-9","demo.exe",100)
        self.weak = dict(role="textfield",name="Name")
        self.exact = dict(self.weak,id="field0")

    def refuse(self, where, **options):
        with self.assertRaises(d.TaskError) as err:
            self.w.perform(where,"set_value",mode="background",**EDIT,**options)
        self.assertEqual(err.exception.info["delivery"],"not_sent")
        self.assertEqual(self.b.values,["old-1","old-1"])
        self.assertFalse(self.b.log or self.b.sent)

    def test_swapped_visible_slice_no_prior_capability(self):
        self.assertEqual(self.w.read_text(self.weak),"old-1")
        self.b.visible = 1
        self.refuse(self.weak)
        self.assertEqual(self.w.read_text(self.weak),"old-1")
        for i in (0,1):
            self.b.visible = i
            r = self.w.capability(self.weak,"set_value",**EDIT)
            self.assertEqual((r["status"],r["code"]),("insufficient_evidence","virtualized"))
            self.refuse(self.weak,local=True)

    def test_first_idless_local_write_checks_visibility_before_native_dispatch(self):
        with patch.object(self.b,"series",side_effect=AssertionError("must not use fast path")) as native:
            self.refuse(self.weak,local=True)
        native.assert_not_called()
        self.assertTrue(self.w.latest.virtualized)

    def test_marker_alone_or_exposed_id_cannot_authorize_a_fast_path(self):
        self.b.have_id = True
        self.b.marker = "virtualized"
        self.assertTrue(self.w.inspect().virtualized)
        with patch.object(self.b,"series",side_effect=AssertionError("no native fast path")):
            self.refuse(self.exact)
            self.refuse(self.weak,local=True)
        self.assertEqual(self.w.capability(self.exact,"set_value",**EDIT)["code"],"virtualized")

    def test_independently_pinned_stable_field_only(self):
        self.b.have_id = True
        panel = series.FieldPanel(self.w,[self.exact],record_identity=lambda:("project",str(self.b.visible)))
        r = self.w.capability(self.exact,"set_value",field_panel=panel,**EDIT)
        self.assertEqual(r["status"],"available")
        self.assertFalse(self.b.log or self.b.sent)
        result = self.w.perform(self.exact,"set_value",mode="background",field_panel=panel,**EDIT)
        self.assertEqual((result["status"],self.b.values,len(self.b.log)),("verified",["new","old-1"],1))

    def test_different_editor_reusing_the_id(self):
        self.b.have_id = True
        panel = series.FieldPanel(self.w,[self.exact])
        self.b.group = "replacement"
        self.assertEqual(self.w.capability(self.exact,"set_value",field_panel=panel,**EDIT)["code"],
                         "window_changed")
        self.t.resume(inspected=True)
        self.refuse(self.exact,field_panel=panel)

    def test_replacement_during_callback(self):
        self.b.have_id = True
        panel = series.FieldPanel(self.w,[self.exact],record_identity=lambda:("project",str(self.b.visible)))
        self.refuse(self.exact,field_panel=panel,before_send=lambda:setattr(self.b,"group","changed"))

    def test_panel_cannot_certify_another_window_or_idless_field(self):
        self.b.have_id = True
        panel = series.FieldPanel(self.t.window("w-11","demo.exe",100),[self.exact])
        self.refuse(self.exact,field_panel=panel)
        self.refuse(self.weak,field_panel=series.FieldPanel(self.w,[self.exact]))

    def test_no_marker_unique_plain_field_still_works(self):
        self.b.marker = None
        self.assertEqual(self.w.capability(self.weak,"set_value",**EDIT)["status"],"available")
        receipt = self.w.perform(self.weak,"set_value",mode="background",**EDIT)
        self.assertEqual((receipt["status"],self.b.values),("verified",["new","old-1"]))

    def test_partial_warning_survives_missing_metadata_across_window_aliases(self):
        self.assertTrue(self.w.inspect().virtualized)
        self.b.marker = None
        self.b.visible = 1
        self.w = self.t.window("w-9","demo.exe",100,depth=20)
        self.refuse(self.weak)
        self.assertIsNone(self.w.latest.virtualized)
        self.assertEqual(self.w.capability(self.weak,"set_value",**EDIT)["code"],"virtualized")

    def test_simple_named_controls_use_the_same_boundary(self):
        snap = Titles().snapshot(9,8,None,3000)
        args = (snap,"w-9","demo.exe",[("click","Count")])
        self.assertEqual(d.nc.resolve_targets(*args)[1],["planned"])
        for key in ("visible_only","virtualized"):
            with patch.dict(snap,{key:True}), self.assertRaisesRegex(ValueError,"virtualized"):
                d.nc.resolve_targets(*args)
        snap["tree"]["children"][0]["states"] = ["virtualizing"]
        with self.assertRaisesRegex(ValueError,"virtualized"):
            d.nc.resolve_targets(*args)

    def test_batch_cannot_confirm_a_pending_step_from_one_visible_row(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "journal"
        self.b.marker = None
        self.b.fault = "timeout"
        steps = f.renames([(self.weak,"old-1","new")])
        self.assertEqual(f.batch(self.w,steps,path,apply=True)["delivery"],"unknown")
        self.b.marker = "visible_only"
        self.b.visible = 1
        self.b.values[1] = "new"
        self.b.fault = None
        with d.DesktopTask(write=True,backend=self.b) as task:
            r = f.batch(task.window("w-9","demo.exe",100),steps,path,apply=True)
            self.assertEqual((r["checkpoints"],r["delivery"],r["writes"]),({"1":"pending"},"unknown",0))
            self.assertTrue(task.paused and task._unconfirmed_dispatch)
            self.assertEqual(len(self.b.log),1)


class StableOutcomes(unittest.TestCase):
    def setUp(self):
        self.b = Fake()
        self.t = self.enterContext(d.DesktopTask(write=True,backend=self.b))
        self.w = self.t.window("w-9","demo.exe",100)
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "journal"

    def ephemeral(self, verb):
        projection = self.w.inspect().page(FIELD,fields=("observation","ref_id"))["items"][0]
        for field in ("ref_id","observation"):
            self.assertTrue(projection[field])
            for tail in (False,True):
                with self.subTest(field=field,tail=tail,verb=verb):
                    steps = f.renames([(FIELD,"old-1","new")]) if tail else []
                    steps.append(dict(id="bad",verb=verb,where=FIELD,observe=FIELD,
                                      expect={"name":"Name",field:projection[field]},timeout_ms=60))
                    with self.assertRaises(d.TaskError) as e:
                        f.batch(self.w,steps,self.path,apply=True,on_failure="skip")
                    self.assertEqual(e.exception.info["delivery"],"not_sent")
                    self.assertEqual(self.b.values,["old-1","old-2"])
                    self.assertFalse(self.b.log)
                    self.assertFalse(list(self.path.parent.iterdir()))

    def test_wait_expect(self):
        self.ephemeral("wait")

    def test_write_expect(self):
        self.ephemeral("click")

    def test_stable_wait_and_rename(self):
        steps = f.renames([(FIELD,"old-1","new")])
        steps.append(dict(id="2",verb="wait",where=FIELD,observe=FIELD,expect={"value":"new"}))
        r = f.batch(self.w,steps,self.path,apply=True)
        self.assertEqual((r["status"],r["writes"],len(self.b.log)),("complete",1,1))

    def missing(self, key, reason):
        original = self.b.snapshot
        def incomplete(*args):
            result = original(*args)
            node = result["tree"]["children"][0]["children"][1]
            node.pop(key)
            node["states"] = ["editable"]
            return result
        with patch.object(self.b,"snapshot",incomplete), patch.object(self.b,"activate") as activate:
            r = self.w.capability(FIELD,"set_value",**EDIT)
            self.assertEqual((r["status"],r["code"],r["probe_delivery"]),
                             ("insufficient_evidence",reason,"not_sent"))
            with self.assertRaises(d.TaskError) as error:
                self.w.perform(FIELD,"set_value",mode="background",**EDIT)
            self.assertEqual(error.exception.info["delivery"],"not_sent")
            self.assertEqual(self.w.capability(FIELD,"double_click")["status"],"unsupported")
            activate.assert_not_called()
        self.assertEqual(self.w.capability(FIELD,"set_value",**EDIT)["status"],"available")
        self.assertFalse(self.b.log)

    def test_missing_value(self):
        self.missing("value","value_unavailable")

    def test_missing_actions_even_with_editable_state(self):
        self.missing("available_actions","action_not_advertised")
