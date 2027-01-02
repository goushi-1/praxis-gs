"""Read-only application discovery. Real tests use only the disposable x64 fixture."""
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

from test_desktop_task import Fake, d

nc = d.nc
with patch.object(sys, "path", [str(Path(d.__file__).parent), *sys.path]):
    import desktop_inventory as inv


@unittest.skipUnless(sys.platform == "win32" and os.getenv("GS_DESKTOP_LIVE_TEST") == "1",
                     "opt-in disposable Windows inventory")
class LiveInventory(unittest.TestCase):
    @contextmanager
    def programs(self, *kinds, write=False):
        source = Path(__file__).parent / "tests/desktop/InventoryWindows.cs"
        compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            exe = root / f"GsInventory{os.getpid()}.exe"
            subprocess.run([compiler, "/nologo", "/target:winexe", "/platform:x64", f"/out:{exe}",
                            source.resolve()], cwd=root, check=True, timeout=30)
            processes = []
            def wait(folder, name):
                until = time.perf_counter()+6
                while not (folder/name).is_file():
                    for _, proc in processes:
                        self.assertIsNone(proc.poll())
                    self.assertLess(time.perf_counter(), until, name)
                    time.sleep(.01)

            with patch.dict(os.environ, AGENT_DESKTOP_HOME=str(root/"state")), d.DesktopTask(write=write) as task:
                try:
                    for i, kind in enumerate(kinds):
                        folder = root/str(i)
                        folder.mkdir()
                        proc = subprocess.Popen([exe, str(os.getpid()), kind], cwd=folder)
                        processes.append((folder, proc))
                        wait(folder, "ready")
                    with patch.object(task.backend, "activate", side_effect=AssertionError) as activate, \
                            patch.object(task.backend, "send", side_effect=AssertionError) as send:
                        front = task.backend.front()
                        tick = task.backend.input_tick()
                        yield task, exe.name, processes, wait
                        self.assertEqual(task.backend.front(), front)
                        self.assertEqual(task.backend.input_tick(), tick)
                        activate.assert_not_called()
                        send.assert_not_called()
                finally:
                    for folder, proc in processes:
                        (folder/"done").touch()
                    for folder, proc in processes:
                        self.assertEqual(proc.wait(timeout=8), 0)
                        for event in ("activation", "command", "remove-failed"):
                            self.assertFalse((folder/event).exists(), event)

    @staticmethod
    def wid(folder, name):
        return "w-"+(folder/name).read_text().strip()

    def test_hidden_and_windowless_are_running_despite_empty_legacy_list(self):
        with self.programs("hidden", "empty") as (t, app, ps, _):
            old = t.exact_windows(app)
            self.assertFalse(old)
            self.assertTrue(all(proc.poll() is None for _,proc in ps))
            print("Inventory baseline", len(ps), "running, legacy visible", len(old))
            result = t.inventory(app)
            data = {r["pid"]: r for r in result["apps"]}
            self.assertEqual(set(data), {p.pid for _,p in ps})
            self.assertEqual(data[ps[0][1].pid]["status"], "hidden")
            self.assertEqual(data[ps[1][1].pid]["status"], "no_window")
            self.assertEqual(result["status"], "multiple_instances")
            self.assertFalse(result["candidate_ids"])
            self.assertTrue(all(a["tray"]=="unknown" for a in data.values()))
            self.assertEqual(t.inventory(app, pid=ps[1][1].pid)["status"], "no_window")

    def test_same_name_windows_ownership_attachment_and_hiding(self):
        with self.programs("pair", "helper") as (t, app, ps, wait):
            folder, proc = ps[0]
            old = t.exact_windows(app)
            self.assertIn(self.wid(folder, "one"), [r["window_id"] for r in old])
            result = t.inventory(app.lower())
            data = {r["pid"]: r for r in result["apps"]}
            self.assertTrue(data[proc.pid]["listed"])
            self.assertEqual(data[ps[1][1].pid]["status"], "auxiliary_only")
            self.assertEqual(data[proc.pid]["status"], "multiple_candidates")
            rows = {r["window_id"]: r for r in result["windows"]}
            one, two, owned = (self.wid(folder, k) for k in ("one","two","owned"))
            self.assertEqual(set(result["candidate_ids"]), {one,two})
            self.assertEqual(rows[owned]["owner_id"], one)
            self.assertNotIn("exact", rows[owned])
            a, b = (t.attach_exact(rows[wid]["exact"]) for wid in (one, two))
            self.assertNotEqual(a.hwnd,b.hwnd)
            self.assertFalse(t.write or t.grants)
            (folder/"hide").touch()
            wait(folder,"hidden")
            again = t.inventory(app, pid=proc.pid)
            self.assertEqual(again["candidate_ids"], [two])
            with self.assertRaises(d.TaskError):
                t.attach_exact(rows[one]["exact"])
            b.verify()
            print("Inventory pair", len(rows), "top-levels, candidates", len(result["candidate_ids"]),
                  "then", len(again["candidate_ids"]))

    def test_minimized_is_not_ready_and_never_restored(self):
        with self.programs("minimized") as (t, app, ps, _):
            wid = self.wid(ps[0][0],"iconic")
            for _ in range(2):
                item = t.inventory(app)
                self.assertEqual(item["status"], "minimized")
                self.assertFalse(item["candidate_ids"])
                self.assertTrue(next(r for r in item["windows"] if r["window_id"]==wid)["minimized"])

    def test_pid_filtered_global_enumeration_and_diagnostic_cli(self):
        import io
        from contextlib import redirect_stdout
        with patch.object(sys, "path", [str(Path(d.__file__).parent), *sys.path]):
            import check_desktop
        with self.programs("pair") as (t, app, ps, _):
            folder, proc = ps[0]
            ids = {self.wid(folder,"one"), self.wid(folder,"two")}
            report = t.inventory(pid=proc.pid)
            self.assertEqual(set(report["candidate_ids"]),ids)
            self.assertTrue(all(row["pid"] == proc.pid for row in report["windows"]))
            self.assertNotIn("Inventory document",json.dumps(report))
            for option in (["--diagnose-app",app],["--list-apps"],["--list-windows"]):
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(check_desktop.main([*option,"--pid",str(proc.pid)]), 0)
                data = json.loads(out.getvalue())
                self.assertEqual(set(data["candidate_ids"]),ids)
                self.assertEqual((data["input"],data["delivery"]), (False,"not_sent"))
                self.assertEqual("apps" in data, option != ["--list-windows"])
                self.assertEqual("windows" in data, option != ["--list-apps"])
                if option[0] != "--diagnose-app":
                    self.assertNotIn("Inventory document",out.getvalue())

    def test_tray_requires_the_specific_registered_icon(self):
        with self.programs("tray", "hidden") as (t, app, ps, _):
            folder, proc = ps[0]
            wid = self.wid(folder,"hidden")
            self.assertEqual(t.inventory(app, pid=proc.pid)["status"], "hidden")
            icon = t.inventory(app, pid=proc.pid, tray=(wid,47))
            self.assertEqual(icon["apps"][0]["tray"], "confirmed")
            self.assertEqual(icon["status"], "tray_confirmed")
            self.assertFalse(icon["candidate_ids"])
            wrong = t.inventory(app, pid=proc.pid, tray=(wid,48))
            self.assertEqual(wrong["apps"][0]["tray"], "unknown")
            with self.assertRaises(d.TaskError):
                t.inventory(app, pid=ps[1][1].pid, tray=(wid,47))
            print("Inventory tray", icon["status"], "wrong ID", wrong["apps"][0]["tray"])


class Catalog(Fake):
    """Native and Win32 evidence deliberately vary independently."""
    def __init__(self):
        super().__init__()
        self.inventory_source = self
        self.rows = {100:"demo.exe"}
        self.states = {9:dict(class_name="Fixture", owner_id=None, visible=True, minimized=False,
                              enabled=True, cloaked=False, tool=False, no_activate=False, nonempty=True)}
        self.hosts = {9:(100,8)}
        self.names = {9:"fixture"}
        self.dll = {9:dict(window_id="w-9", pid=100, app="demo.exe", focused=False, accessible=True,
                           bounds=[-30,0,200,100], title="fixture", process_instance=inv._token(200))}
        self.listed = dict(self.rows)
        self.skipped = 0
        self.calls = []
        self.activate = Mock(side_effect=AssertionError)
        self.tray = Mock(return_value=False)

    def processes(self, app, pid, budget):
        return {k:v for k,v in self.rows.items() if (app is None or app.lower()==v.lower())
                and (pid is None or k==pid)}, self.skipped

    def process(self, pid):
        return self.rows[pid], self.instance

    def exists(self, hwnd):
        return hwnd in self.hosts

    def apps(self):
        self.calls.append("apps")
        return [dict(app=name,pid=owner) for owner,name in self.listed.items()]

    def windows(self, app, *, exact=False):
        self.calls.append(("windows", app))
        return [dict(row) for row in self.dll.values() if not app or row["app"].lower()==app.lower()]

    def owner_thread(self, hwnd):
        return self.hosts[hwnd]

    def handles(self, pids, ids, budget):
        return {k:v for k,v in self.hosts.items() if k in ids or v[0] in pids}

    def window(self, hwnd):
        return self.owner_thread(hwnd), self.states[hwnd].copy()

    def window_title(self, hwnd):
        return self.names[hwnd]

    def snapshot(self, hwnd, *args):
        snap = super().snapshot(hwnd, *args)
        snap["window"]["title"] = self.names[hwnd]
        return snap


class Inventory(unittest.TestCase):
    def setUp(self):
        self.b = Catalog()
        self.t = self.enterContext(d.DesktopTask(backend=self.b))

    def tearDown(self):
        self.assertFalse(self.b.log or self.t.grants)
        self.b.activate.assert_not_called()

    def diagnose(self, **kw):
        data = self.t.inventory("demo.exe", **kw)
        self.assertEqual(data["delivery"],"not_sent")
        return data

    def refused(self, code, fn, *args, **kw):
        with self.assertRaises(d.TaskError) as cm:
            fn(*args, **kw)
        self.assertEqual((cm.exception.code,cm.exception.info["delivery"]), (code,"not_sent"))

    def test_global_single_pass_hides_titles_until_requested(self):
        self.b.rows[200] = "other.exe"
        data = self.t.inventory()
        self.assertEqual(self.b.calls, ["apps",("windows",None)])
        self.assertEqual([a["status"] for a in data["apps"]], ["candidate","no_window"])
        self.assertNotIn("fixture",json.dumps(data))
        self.assertNotIn("exact",data["windows"][0])
        self.assertEqual(self.t.inventory(titles=True)["windows"][0]["exact"]["title"],"fixture")
        self.assertEqual(self.diagnose()["candidate_ids"], ["w-9"])
        self.assertFalse(self.t.write)
        self.assertFalse(self.t._windows)
        self.assertEqual(set(self.t.instances), {"w-9"})

    def test_exact_attachment_rechecks_and_remains_read_only(self):
        r = self.diagnose()["windows"][0]["exact"]
        win = self.t.attach_exact(json.loads(json.dumps(r)))
        self.assertEqual(win.scope, ("w-9","demo.exe",100,200,8))
        self.refused("permission",win.perform,{"id":"field0"},"click",mode="background")
        self.refused("permission",win.activate)

    def test_no_first_match_or_substring_selection(self):
        self.b.rows.update({200:"demo.exe",300:"old-demo.exe"})
        data = self.diagnose()
        self.assertEqual(data["status"], "multiple_instances")
        self.assertEqual([a["pid"] for a in data["apps"]], [100,200])
        self.assertEqual(self.t.inventory("DEMO.EXE",pid=200)["status"],"no_window")
        self.assertEqual(self.t.inventory("absent.exe")["status"],"not_running")
        self.assertFalse(self.t._windows)

    def test_scope_validation_before_enumeration(self):
        for kw in (dict(app="*.exe"),dict(app="a/x.exe"),dict(app="a"),dict(app=""),dict(app=1),
                   dict(app="a\0.exe"),dict(pid=True),dict(pid=-1),dict(pid=2**32),dict(tray=("w-9",1)),
                   dict(app="a.exe",pid=100,tray=("w-0",2)),dict(app="a.exe",pid=100,tray=("w-9",True)),
                   dict(app="a.exe",pid=100,tray=("w-9",2**32)),dict(titles="yes"),dict(timeout_ms=0)):
            with self.subTest(kw=kw):
                self.refused("not_sent", self.t.inventory, **kw)
        self.assertFalse(self.b.calls)
        self.b.tray.assert_not_called()

    def test_hidden_cloaked_minimized_disabled_and_helpers_are_distinct(self):
        for flag,value,reason in (("visible",False,"hidden"),("cloaked",True,"cloaked"),
                ("cloaked",None,"unverified"),("minimized",True,"minimized"),("enabled",False,"disabled"),
                ("tool",True,"auxiliary_only"),("no_activate",True,"auxiliary_only"),
                ("owner_id","w-23","auxiliary_only"),("nonempty",False,"zero_size")):
            with self.subTest(flag=flag), patch.dict(self.b.states[9], {flag:value}):
                result = self.diagnose()
                self.assertEqual(result["status"], reason)
                self.assertNotIn("exact",result["windows"][0])
                self.assertFalse(result["candidate_ids"])
                self.assertEqual(result["apps"][0]["tray"],"unknown")
        self.b.tray.assert_not_called()

    def test_hosted_frame_records_both_pids_and_cannot_attach(self):
        self.b.hosts[9] = (300,99)
        self.b.states[9]["class_name"] = "ApplicationFrameWindow"
        result = self.diagnose()
        row, = result["windows"]
        self.assertEqual((row["frame_pid"],row["pid"],row["status"]),(300,100,"hosted_frame"))
        self.assertFalse(result["complete"] or result["candidate_ids"])
        self.assertNotIn("exact",row)

    def test_native_visibility_alone_or_raw_owner_alone_is_insufficient(self):
        self.b.dll[9]["accessible"] = False
        self.assertEqual(self.diagnose()["status"], "unverified")
        self.b.dll.clear()
        self.assertEqual(self.diagnose()["status"], "unverified")
        self.b.hosts.clear()
        self.assertEqual(self.diagnose()["status"], "unverified")
        self.b.listed.clear()
        self.assertEqual(self.diagnose()["status"], "no_window")

    def test_incomplete_sessions_do_not_imply_not_running(self):
        self.b.rows.clear()
        self.b.listed.clear()
        self.b.dll.clear()
        self.b.skipped = 1
        result = self.diagnose()
        self.assertEqual((result["status"],result["skipped"],result["complete"]),("unverified",1,False))

    def test_denied_process_not_runnable_or_absent(self):
        for failures in ([PermissionError()], [("demo.exe",200),PermissionError()]):
            with self.subTest(failures=failures), patch.object(self.b,"process",side_effect=failures):
                data = self.diagnose()
                self.assertEqual(data["status"], "permission")
                self.assertFalse(data["complete"] or data["candidate_ids"])
                self.assertIsNone(data["apps"][0]["process_instance"])
                self.assertNotIn("exact", data["windows"][0])

    def test_icon_success_does_not_override_identity_loss(self):
        self.b.tray.return_value = True
        with patch.object(self.b,"process",side_effect=[("demo.exe",200), ("demo.exe",300)]):
            data = self.diagnose(pid=100,tray=("w-9",10))
        self.assertEqual(data["apps"][0]["tray"], "unknown")
        self.assertEqual(data["status"], "window_changed")
        self.assertFalse(data["candidate_ids"])

    def test_message_only_tray_is_evidence_not_a_window(self):
        self.b.dll.clear()
        self.b.listed.clear()
        self.b.tray.return_value = True
        with patch.object(self.b,"handles",return_value={}):
            data = self.diagnose(pid=100,tray=("w-9",0))
        self.assertEqual(data["status"], "tray_confirmed")
        self.assertEqual(data["windows"], [])
        self.b.tray.assert_called_once_with(9,0)

    def test_wrong_or_changing_tray_owner_rejected(self):
        with patch.object(self.b,"owner_thread",return_value=(300,1)):
            self.refused("window_changed",self.diagnose,pid=100,tray=("w-9",1))
        self.b.tray.assert_not_called()
        with patch.object(self.b, "handles", return_value={}), \
                patch.object(self.b,"owner_thread",side_effect=[(100,8),(100,9)]):
            self.refused("window_changed",self.diagnose,pid=100,tray=("w-9",1))

    def test_changed_condition_blocks_old_candidate(self):
        record = self.diagnose()["windows"][0]["exact"]
        for flag, value in (("minimized",True),("visible",False),("tool",True),("owner_id","w-18"),
                            ("enabled",False), ("cloaked",None)):
            with self.subTest(flag=flag), patch.dict(self.b.states[9], {flag:value}):
                self.refused("unavailable",self.t.attach_exact,record)
        self.b.states[9]["class_name"]="other"
        self.refused("window_changed",self.t.attach_exact,record)

    def test_disappearance_before_initial_attachment_is_terminal(self):
        record = self.diagnose()["windows"][0]["exact"]
        with patch.dict(self.b.hosts, clear=True), patch.dict(self.b.dll, clear=True), \
                patch.dict(self.b.listed, clear=True):
            self.assertEqual(self.diagnose()["status"], "no_window")
        self.assertEqual(self.diagnose()["status"], "window_changed")
        self.refused("window_changed",self.t.attach_exact,record)

    def test_takeover_expires_references_without_activating_or_resuming(self):
        w = self.t.attach_exact(self.diagnose()["windows"][0]["exact"])
        for attr, value in (("active",12), ("tick",50)):
            old = w.inspect()
            self.diagnose()
            self.assertTrue(old._current())
            setattr(self.b,attr,value)
            self.diagnose()
            self.assertFalse(old._current())
            self.assertIsNone(w.latest)

    def test_provider_timeout_cannot_become_a_successful_empty_row(self):
        with patch.object(self.b,"window",side_effect=TimeoutError):
            self.refused("timeout",self.diagnose)
        with patch.object(self.b,"process",side_effect=TimeoutError):
            self.refused("timeout",self.diagnose)

    def test_changed_pid_name_cannot_bind_or_expose_old_title(self):
        self.b.listed[100] = "different.exe"
        data = self.diagnose()
        self.assertEqual(data["status"], "window_changed")
        self.assertNotIn("title", data["windows"][0])
        self.assertFalse(data["candidate_ids"])

    def test_changed_process_token_and_title_refused(self):
        for token in ("windows-proc-v1:0:302","invalid","",None):
            with self.subTest(token=token),patch.dict(self.b.dll[9],process_instance=token):
                self.assertFalse(self.diagnose()["candidate_ids"])
        self.b.names[9] = "other title"
        self.assertEqual(self.diagnose()["status"],"window_changed")

    def test_observed_identity_loss_invalidates_both_depths_and_is_terminal(self):
        record = self.diagnose()["windows"][0]["exact"]
        a, b = (self.t.attach_exact(record,depth=n) for n in (16,20))
        v = a.inspect()
        self.assertTrue(v._current())
        self.b.hosts[9] = (100,99)
        self.assertFalse(self.diagnose()["candidate_ids"])
        self.assertFalse(v._current())
        self.assertIsNone(a.latest)
        self.b.hosts[9] = (100,8)
        self.refused("window_changed",b.verify)
        self.refused("window_changed",self.t.attach_exact,record)

    def test_temporary_denial_invalidates_views_without_fabricating_exit(self):
        w = self.t.attach_exact(self.diagnose()["windows"][0]["exact"])
        v = w.inspect()
        with patch.object(self.b,"window",side_effect=PermissionError):
            self.assertEqual(self.diagnose()["status"], "permission")
        self.assertFalse(v._current())
        w.verify()

    def test_observed_class_change_cannot_be_undone_by_reusing_same_handle(self):
        record = self.diagnose()["windows"][0]["exact"]
        w = self.t.attach_exact(record)
        v = w.inspect()
        with patch.dict(self.b.states[9], class_name="Rebuilt"):
            self.assertEqual(self.diagnose()["status"], "window_changed")
        self.assertFalse(v._current())
        self.refused("window_changed", w.verify)
        self.refused("window_changed", self.t.attach_exact, record)

    def test_class_replacement_detected_on_reattachment_retires_old_alias(self):
        record = self.diagnose()["windows"][0]["exact"]
        w = self.t.attach_exact(record)
        with patch.dict(self.b.states[9], class_name="Rebuilt"):
            self.refused("window_changed", self.t.attach_exact, record)
        self.refused("window_changed", w.verify)

    def test_owner_lost_during_fact_read_retires_exact_identity(self):
        record = self.diagnose()["windows"][0]["exact"]
        with patch.object(self.b, "window", side_effect=d.TaskError("window_changed", "owner changed")):
            self.assertEqual(self.diagnose()["status"], "window_changed")
        self.refused("window_changed", self.t.attach_exact, record)

    def test_tray_owner_change_during_query_revokes_original_binding(self):
        record = self.diagnose()["windows"][0]["exact"]
        w = self.t.attach_exact(record)
        def swap(hwnd, uid):
            self.b.hosts[hwnd] = (300,99)
            return True
        self.b.tray.side_effect = swap
        with patch.dict(self.b.hosts):
            self.refused("window_changed",self.diagnose,pid=100,tray=("w-9",1))
        self.refused("window_changed", w.verify)

    def test_wrong_requested_pid_does_not_revoke_actual_tray_owner(self):
        w = self.t.attach_exact(self.diagnose()["windows"][0]["exact"])
        self.b.rows[200] = "demo.exe"
        self.refused("window_changed", self.diagnose, pid=200, tray=("w-9",1))
        w.verify()
        self.b.tray.assert_not_called()

    def test_no_unpause_or_replay_from_inventory(self):
        backend = Catalog()
        backend.fault = "timeout"
        with d.DesktopTask(write=True, backend=backend) as task:
            w = task.attach_exact(task.inventory("demo.exe")["windows"][0]["exact"])
            edit = dict(where={"id":"field0","role":"textfield"}, verb="set_value", mode="background", plain=True,
                        expected="old-1", value="new", expect={"value":"new"}, timeout_ms=500)
            with self.assertRaises(d.TaskError) as cm:
                w.perform(**edit)
            self.assertEqual(cm.exception.info["delivery"], "unknown")
            before = task.inspect_interruption()
            self.assertEqual(task.inventory("demo.exe")["status"], "candidate")
            task.resume(inspected=True)
            self.assertEqual(before, task.inspect_interruption())
            self.assertTrue(task.paused and task._unconfirmed_dispatch)
            self.refused("permission",lambda:task.native)
            with self.assertRaises(d.TaskError):
                w.perform(**edit)
            self.assertEqual(len(backend.log), 1)
            backend.activate.assert_not_called()

    def test_partial_or_broken_native_list_is_never_empty_success(self):
        for exc,code in ((PermissionError(),"permission"),(TimeoutError(),"timeout"),(ValueError(),"unavailable")):
            with self.subTest(code=code),patch.object(self.b,"apps",side_effect=exc):
                self.refused(code,self.diagnose)
        with patch.object(self.b,"windows",return_value=[self.b.dll[9]]*2):
            self.refused("ambiguous",self.diagnose)

    def test_one_deadline_including_last_evidence_and_no_partial_output(self):
        for phase in ("apps","handles","window","process"):
            now = [1.]
            original = getattr(self.b,phase)
            def slow(*args):
                value = original(*args)
                now[0] += .021 if phase!="process" else .011
                return value
            with self.subTest(phase=phase),patch.object(inv.time,"perf_counter",side_effect=lambda:now[0]), \
                    patch.object(self.b,phase,side_effect=slow):
                self.refused("timeout",self.diagnose,timeout_ms=20)
        self.assertFalse(self.t.paused)

    def test_unsupported_backend_cannot_read_actual_desktop(self):
        with d.DesktopTask(backend=Fake()) as task, patch.object(inv,"_Win32") as actual:
            self.refused("unsupported",task.inventory)
            actual.assert_not_called()

    def test_thread_affinity(self):
        with patch.object(self.t, "owner", object()):
            self.refused("not_sent",self.diagnose)
        self.assertFalse(self.b.calls)


class InventoryLists(unittest.TestCase):
    def setUp(self):
        # Share the existing native ABI mock without inheriting or rerunning its tests.
        from test_desktop_readonly import Lists
        self.fixture = Lists()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.lib, self.api = self.fixture.lib, self.fixture.api

    def test_app_abi_and_borrowed_strings(self):
        self.assertEqual((C.sizeof(nc._App),nc._App.pid.offset,nc._App.bundle_id.offset),(24,8,16))
        first = nc._App(b"demo.exe",100,b"original")
        self.fixture.feed("apps","app",[first, nc._App(b"demo.exe",200,None)])
        self.lib.ad_app_list_free.side_effect = lambda _: setattr(first,"name",b"changed")
        self.assertEqual(self.api.apps(), [dict(app="demo.exe",pid=100,bundle_id="original"),
                                           dict(app="demo.exe",pid=200,bundle_id=None)])
        self.lib.ad_app_list_free.assert_called_once()

    def test_invalid_app_lists_are_always_released(self):
        for i,(rows,rc) in enumerate((([nc._App(None,100,None)],0),([nc._App(b"\xff",20,None)],0),
                                      ([nc._App(b"demo.exe",0,None)],0),
                                      ([nc._App(b"a.exe",100,None),nc._App(b"b.exe",100,None)],0),
                                      ([],-9)), 1):
            self.fixture.feed("apps","app",rows,rc=rc)
            self.lib.ad_last_error_delivery_semantics.return_value = -1
            with self.assertRaises(ValueError):
                self.api.apps()
            self.assertEqual(self.lib.ad_app_list_free.call_count,i)
        self.fixture.feed("apps","app",[])
        self.lib.ad_app_list_count.return_value = 65537
        with self.assertRaisesRegex(ValueError,"list length"):
            self.api.apps()
        self.assertEqual(self.lib.ad_app_list_free.call_count,6)

    def test_only_explicit_global_exact_query_passes_null_filter(self):
        self.fixture.feed("windows_exact","exact_window",[])
        with self.assertRaises(ValueError):
            self.api.windows(None)
        self.assertEqual(self.api.windows(None,exact=True), [])
        self.assertIsNone(self.lib.ad_list_windows_exact.call_args.args[1])
        self.lib.ad_exact_window_list_free.assert_called_once()
        self.assertEqual(self.api.windows("demo.exe",exact=True), [])
        self.assertEqual(self.lib.ad_list_windows_exact.call_args.args[1], b"demo.exe")

    def test_query_only_process_handles_closed_on_failure(self):
        source = object.__new__(inv._Win32)
        source.open, source.close = Mock(return_value=73), Mock()
        source.image = Mock(side_effect=PermissionError)
        with self.assertRaises(PermissionError):
            source.process(100)
        source.open.assert_called_once_with(0x1000,False,100)
        source.close.assert_called_once_with(73)

    def test_snapshot_closed_when_deadline_interrupts_walk(self):
        source = object.__new__(inv._Win32)
        source._session = Mock(return_value=1)
        source.snapshot, source.first, source.close = Mock(return_value=74), Mock(return_value=1), Mock()
        with self.assertRaises(TimeoutError):
            source.processes(None,None,Mock(side_effect=TimeoutError))
        source.snapshot.assert_called_once_with(2,0)
        source.close.assert_called_once_with(74)
