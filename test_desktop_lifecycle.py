"""Application lifecycle. Live cases run only explicitly compiled, disposable GUI programs."""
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

from test_desktop_inventory import Catalog, d, inv, nc

with patch.object(sys, "path", [str(Path(d.__file__).parent), *sys.path]):
    import desktop_lifecycle as life
    import desktop_queue  # Lazy import when the test module runs alone.

TITLE = "Lifecycle fixture"


def _assert_events(case, folder, phases):
    activation, command = folder/"activation", folder/"command"
    events = command.read_text("utf-8-sig").splitlines() if command.exists() else []
    # EN_UPDATE and EN_CHANGE are emitted even with no GS client attached.
    expected = [f"{stage} 171 {code}" for stage in phases for code in (1024, 768)]
    case.assertFalse(activation.exists(), "unexpected window activation")
    case.assertEqual(events, expected)
    return events


@unittest.skipUnless(sys.platform == "win32" and os.getenv("GS_DESKTOP_LIVE_TEST") == "1",
                     "opt-in disposable lifecycle windows")
class LiveLifecycle(unittest.TestCase):
    @contextmanager
    def fixture(self, kind, *, running=True, write=True, rebuild=False, per_monitor=False,
                frame_events=False, message_wait=False, edit_range=False):
        compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        src = Path(__file__).resolve().parent / "tests/desktop/LifecycleWindows.cs"
        with tempfile.TemporaryDirectory(prefix="GS lifecycle ") as temp:
            folder = Path(temp)
            exe = folder / ("GsLife"+folder.name.split()[-1]+".exe")
            if per_monitor:
                # Only the disposable fixture opts in. Never change the caller's process or display.
                self.assertEqual(kind, "pair")
                text = src.read_text("utf8")
                entry = '    static int Main() {'
                self.assertEqual(text.count(entry), 1)
                if frame_events:
                    # Only the disposable child changes itself. No foreground
                    # switch and no input automation for either test event.
                    loop = "            Thread.Sleep(5);"
                    ready = '        File.WriteAllText("ready",pid);'
                    self.assertEqual((text.count(loop), text.count(ready)), (1, 1))
                    text = text.replace(entry, '''
    [DllImport(U)] static extern bool EnableWindow(IntPtr h, bool enable);
    [DllImport(U)] static extern bool SetWindowPos(IntPtr h, IntPtr order,
        int x, int y, int cx, int cy, uint flags);
''' + entry).replace(ready, '''
        File.WriteAllText("frame-main",main.ToInt64().ToString());
        bool changed=false;
''' + ready).replace(loop, '''
            if (!changed && (File.Exists("disable") || File.Exists("revert"))) {
                if (File.Exists("disable")) EnableWindow(main,false);
                else if (!SetWindowPos(main,Z,70,80,0,0,0x15)) return 12;
                changed=true;
                File.WriteAllText("frame-changed","ok");
            }
''' + loop)
                src = folder/"PhysicalViews.cs"
                src.write_text(text.replace(entry,
                    '    [DllImport(U)] static extern bool SetProcessDpiAwarenessContext(IntPtr ctx);\n'
                    + entry + '\n        if (!SetProcessDpiAwarenessContext(new IntPtr(-4))) return 11;'),"utf8")
            if message_wait:
                # Wake on synchronous UIA queries. Retain the 5 ms idle file
                # check and leave every other lifecycle fixture unchanged.
                self.assertEqual(kind, "pair")
                self.assertFalse(frame_events or rebuild or write)
                text = src.read_text("utf8")
                entry = "    static int Main() {"
                loop = "            Thread.Sleep(5);"
                self.assertEqual((text.count(entry), text.count(loop)), (1, 1))
                text = text.replace(entry, '''
    [DllImport(U)] static extern uint MsgWaitForMultipleObjectsEx(
        uint count, IntPtr handles, uint ms, uint mask, uint flags);
''' + entry).replace(loop,'''            if (MsgWaitForMultipleObjectsEx(0, Z, 5, 0x04FF, 4)==UInt32.MaxValue) return 13;''')
                if edit_range:
                    # Initialize and audit the fixture's own EDITs on the owner thread.
                    ready = '        File.WriteAllText("ready",pid);'
                    end = '        if (main!=Z) DestroyWindow(main);'
                    self.assertEqual((text.count(ready), text.count(end)), (1, 1))
                    text = text.replace(entry, '''
    [DllImport(U)] static extern IntPtr GetDlgItem(IntPtr hwnd, int id);
    [DllImport(U)] static extern IntPtr SendMessageW(IntPtr hwnd, uint msg, IntPtr a, IntPtr b);
''' + entry).replace(ready, '''
        var first = GetDlgItem(main,171);
        var second = GetDlgItem(other,171);
        if (first == Z || second == Z) return 14;
        SendMessageW(first,0xB1,new IntPtr(1),new IntPtr(4));
        SendMessageW(second,0xB1,new IntPtr(2),new IntPtr(6));
''' + ready).replace(end, '''
        if (SendMessageW(first,0xB0,Z,Z).ToInt64()!=0x40001 ||
            SendMessageW(second,0xB0,Z,Z).ToInt64()!=0x60002) return 15;
''' + end)
                src = folder/"MessagePair.cs"
                src.write_text(text, "utf8")
            if kind == "cancel":
                # Add a third view only to this disposable copy. All three
                # share the PID, class, caption and document marker.
                text = src.read_text("utf8")
                anchor = '        File.WriteAllText("ready",pid);'
                loop = '            Thread.Sleep(5);'
                self.assertEqual((text.count(anchor), text.count(loop)), (1, 1))
                text = text.replace(anchor, '''
        other=Window("doc-001",true,"sibling");
        IntPtr peer=Z;
''' + anchor).replace(loop, '''
            if (peer==Z && File.Exists("peer")) {
                peer=Window("doc-001",true,"peer");
                File.WriteAllText("pending",peer.ToInt64().ToString());
                File.Move("pending","arrived");
            }
            if (other!=Z && peer!=Z && File.Exists("drop")) {
                if (!DestroyWindow(main) || !DestroyWindow(other)) return 4;
                main=peer;
                other=Z;
                File.WriteAllText("dropped",pid);
            }
''' + loop)
                src = folder/"CancelViews.cs"
                src.write_text(text, "utf8")
            subprocess.run([compiler, "/nologo", "/target:winexe", "/platform:x64", f"/out:{exe}", src],
                           cwd=folder, timeout=30, check=True)
            (folder/"config").write_text(f"{os.getpid()}\n{kind}\n", "ascii")
            proc = None

            def wait(item):
                end = time.perf_counter()+7
                while not (folder/item).exists():
                    self.assertLess(time.perf_counter(), end, item)
                    time.sleep(.01)

            with patch.dict(os.environ, AGENT_DESKTOP_HOME=str(folder/"state")), \
                    d.DesktopTask(write=write) as t:
                try:
                    if running:
                        proc = subprocess.Popen([exe], cwd=folder)
                        wait("ready")
                    with patch.object(t.backend, "activate", side_effect=AssertionError) as activate, \
                            patch.object(t.backend, "send", side_effect=AssertionError) as send:
                        front, tick = t.backend.front(), t.backend.input_tick()
                        try:
                            yield t, exe, folder, proc, wait
                        except BaseException:
                            print("Lifecycle interruption", kind, "foreground changed", t.backend.front()!=front,
                                  "input changed", t.backend.input_tick()!=tick, "launch", t.last_launch())
                            raise
                        self.assertEqual(t.backend.front(), front)
                        self.assertEqual(t.backend.input_tick(), tick)
                        send.assert_not_called()
                        activate.assert_not_called()
                finally:
                    (folder/"done").touch()
                    if proc:
                        self.assertEqual(proc.wait(timeout=7), 0)
                    if (folder/"ready").exists():
                        wait("closed")
                    end = time.perf_counter()+6
                    while t.inventory(exe.name)["apps"]:
                        self.assertLess(time.perf_counter(), end, "fixture did not exit")
                        time.sleep(.02)
                    phases = [] if kind == "windowless" else ["init"]
                    if kind == "resident":
                        phases.append("handoff")
                    if kind == "pair":
                        phases.append("sibling")
                    if kind == "cancel":
                        phases.extend(["sibling", "peer"])
                    if rebuild:
                        phases.append("rebuild")
                    if sys.exc_info()[0] is None:
                        events = _assert_events(self, folder, phases)
                        print("Lifecycle log", kind, events, "activations 0")
                    else:
                        # Preserve the original failure and the actual partial event stream.
                        for name in ("activation", "command"):
                            path = folder/name
                            print("Interrupted fixture", name,
                                  path.read_text("utf-8-sig").splitlines() if path.exists() else [])

    def test_fixture_rebuild_retires_original(self):
        with self.fixture("normal", write=False, rebuild=True) as (t, exe, root, proc, wait):
            first, = [r for r in t.inventory(exe.name)["windows"] if "exact" in r]
            w = t.attach_exact(first["exact"])
            view = w.inspect()
            marker = view.one(dict(id="171"))
            self.assertEqual(marker["value"], "doc-001")
            (root/"rebuild").touch()
            wait("rebuilt")
            row, = [r for r in t.inventory(exe.name)["windows"] if "exact" in r]
            self.assertEqual(row["pid"], proc.pid)
            self.assertNotEqual(row["window_id"], w.scope[0])
            self.assertFalse(view._current())
            with self.assertRaises(d.TaskError):
                w.verify()
            print("Lifecycle baseline: new handle, same title, same PID, old binding rejected", marker["role"])

    def test_resident_accepts_after_launcher_exits(self):
        with self.fixture("resident") as (t, exe, root, proc, wait):
            before = t.inventory(exe.name)
            self.assertFalse(before["candidate_ids"])
            resident, = before["apps"]
            self.assertEqual(resident["status"], "hidden")
            with self.assertRaises(d.TaskError):
                t.launch(exe, title=TITLE, authorized=True)
            self.assertEqual(len(list(root.glob("*.started"))), 1)
            w = t.launch(exe, title=TITLE, authorized=True, handoff=resident)
            wait("received")
            self.assertEqual(w.scope[2], proc.pid)
            self.assertEqual(t.last_launch()["arrival"], "resident_window")
            self.assertNotEqual(int((root/"signal").read_text()), proc.pid)
            self.assertEqual(len(list(root.glob("*.started"))), 2)
            self.assertEqual(w.inspect().one(dict(id="171"))["value"], "doc-001")
            print("Lifecycle resident: 1 native call, sender exited, original owner, 0 activation")

    def test_new_process_then_attach_without_relaunch(self):
        with self.fixture("normal", running=False) as (t, exe, root, _, wait):
            with self.assertRaises(d.TaskError):
                t.launch(exe, title=TITLE)
            self.assertFalse((root/"ready").exists())
            a = t.launch(exe, title=TITLE, authorized=True)
            wait("ready")
            self.assertEqual(a.scope[2], int((root/"ready").read_text()))
            self.assertEqual(t.last_launch()["arrival"], "new_instance")
            self.assertEqual(a.inspect().one(dict(id="171"))["value"], "doc-001")
            b = t.launch(exe, title=TITLE, authorized=True)
            self.assertEqual(t.last_launch()["arrival"], "existing")
            self.assertFalse(t.last_launch()["dispatch_started"])
            self.assertEqual(a.scope, b.scope)
            self.assertEqual(len(list(root.glob("*.started"))), 1)
            self.assertEqual(t.counts["launch_calls"], 1)
            print("Lifecycle launch: one instance, second request attached, 0 activation")

    def test_attach_matching_window_among_same_title_siblings(self):
        with self.fixture("pair", write=False) as (t, exe, root, proc, _):
            with self.assertRaises(d.TaskError) as err:
                t.attach_running(exe, title=TITLE)
            self.assertEqual(err.exception.code, "ambiguous")
            census = t.inventory(exe.name)
            self.assertEqual(len(census["candidate_ids"]), 2)
            token = census["apps"][0]["process_instance"]
            windows = [t.attach_running(exe, pid=proc.pid, process_instance=token, title=TITLE, window_id=wid)
                       for wid in census["candidate_ids"]]
            self.assertEqual({w.inspect().one(dict(id="171"))["value"] for w in windows}, {"doc-001","doc-002"})
            self.assertEqual(t.counts["launch_calls"], 0)
            self.assertEqual(len(list(root.glob("*.started"))), 1)

    def test_interrupt_during_filtered_visit_excludes_real_peer_for_both_originals(self):
        with self.fixture("cancel") as (task, exe, root, proc, wait):
            rows = task.inventory(exe.name, pid=proc.pid)["windows"]
            originals = [task.attach_exact(row["exact"]) for row in rows if "exact" in row]
            self.assertEqual(len(originals), 2)
            marker = {"id":"171", "role":"textfield"}
            tickets = [w.track_document(marker, expected="doc-001") for w in originals]
            (root/"peer").touch()
            wait("arrived")
            peer = int((root/"arrived").read_text("utf-8-sig"))
            source = task.backend.inventory_source
            exists = source.exists
            owner = source.owner_thread(peer)
            self.assertEqual(owner[0], proc.pid)
            self.assertNotIn(peer, [w.hwnd for w in originals])
            observed = []
            cancel = KeyboardInterrupt("fixture cancellation")

            def interrupted(hwnd):
                present = exists(hwnd)
                if hwnd in (w.hwnd for w in originals):
                    observed.append((present, exists(peer), source.owner_thread(peer)))
                    raise cancel
                return present

            with patch.object(source, "exists", side_effect=interrupted):
                with self.assertRaises(KeyboardInterrupt) as interrupted_query:
                    task.inventory("Absent" + exe.name)
            self.assertIs(interrupted_query.exception, cancel)
            self.assertEqual(observed, [(True, True, owner)])
            (root/"drop").touch()
            wait("dropped")
            self.assertTrue(all(not exists(w.hwnd) for w in originals))
            self.assertEqual(source.owner_thread(peer), owner)
            with patch.object(task.backend, "snapshot", wraps=task.backend.snapshot) as read:
                for ticket in tickets:
                    with self.assertRaises(d.TaskError) as err:
                        ticket.relocate()
                    self.assertEqual(err.exception.code, "timeout")
                read.assert_not_called()
            self.assertEqual(source.owner_thread(peer), owner)

    def test_two_tickets_verify_real_rebuild_independently(self):
        with self.fixture("normal", rebuild=True) as (task, exe, root, proc, wait):
            original = task.attach_running(exe, title=TITLE)
            task.allow_foreground(original, actions=["activate"], scope="task", authorized=True)
            marker = {"id":"171", "role":"textfield"}
            tickets = [original.track_document(marker, expected="doc-001") for _ in range(2)]
            (root/"rebuild").touch()
            wait("rebuilt")
            current = []
            for ticket in tickets:
                with patch.object(task.backend, "snapshot", wraps=task.backend.snapshot) as snap:
                    new = ticket.relocate()
                self.assertEqual([c.args[0] for c in snap.call_args_list], [new.hwnd, new.hwnd])
                self.assertNotEqual(new.hwnd, original.hwnd)
                self.assertEqual(new.scope[2], proc.pid)
                current.append(new.scope)
                for operation in (ticket.relocate, lambda:new._approved("activate")):
                    with self.assertRaises(d.TaskError) as err:
                        operation()
                    self.assertEqual(err.exception.code, "permission")
            self.assertEqual(current[0], current[1])

    def _rebuild(self, wrong):
        with self.fixture("wrong" if wrong else "normal", rebuild=True) as (t, exe, root, proc, wait):
            w = t.attach_running(exe, title=TITLE)
            t.allow_foreground(w, actions=["activate"], scope="task", authorized=True)
            ticket = w.track_document({"id":"171", "role":"textfield"}, expected="doc-001")
            old_view = w.latest
            (root/"rebuild").touch()
            wait("rebuilt")
            if wrong:
                with self.assertRaises(d.TaskError) as err:
                    ticket.relocate()
                self.assertEqual(err.exception.code, "window_changed")
                self.assertNotIn("doc-002", str(err.exception.info))
            else:
                new = ticket.relocate()
                self.assertNotEqual(w.hwnd, new.hwnd)
                self.assertEqual(new.scope[2], proc.pid)
                self.assertIsNone(new.latest)
                with self.assertRaises(d.TaskError):
                    new._approved("activate")
                self.assertEqual(new.inspect().one(dict(id="171"))["value"], "doc-001")
            self.assertFalse(old_view._current())
            with self.assertRaises(d.TaskError):
                w.verify()
            with self.assertRaises(d.TaskError):
                ticket.relocate()
            self.assertFalse(t.counts["launch_calls"])
            print("Lifecycle rebuild: same PID + title, different document" if wrong else
                  "Lifecycle rebuild: same document, no grant transfer", "0 activation")

    def test_relocate_after_recreation(self):
        self._rebuild(False)

    def test_same_title_replacement_with_another_document(self):
        self._rebuild(True)

    def test_started_without_window_never_replays(self):
        with self.fixture("windowless", running=False) as (t, exe, root, _, wait):
            with self.assertRaises(d.TaskError) as err:
                t.launch(exe, title=TITLE, authorized=True, timeout_ms=1000)
            info = t.last_launch()
            print("Lifecycle windowless observation", info)
            wait("ready")
            self.assertTrue(t.paused and info["dispatch_started"])
            self.assertEqual((info["delivery"],err.exception.info["delivery"]), ("unknown","unknown"))
            self.assertEqual(t.inventory(exe.name)["status"], "no_window")
            t.resume(inspected=True)
            self.assertTrue(t.paused)
            with self.assertRaises(d.TaskError):
                t.launch(exe, title=TITLE, authorized=True)
            self.assertEqual(t.counts["launch_calls"], 1)
            self.assertEqual(len(list(root.glob("*.started"))), 1)
            print("Lifecycle no window:", info, "1 attempt, 0 activation")


IMAGE = r"C:\Program Files\Demo\demo.exe"
DOC = {"id":"field0","role":"textfield"}


class Application(Catalog):
    def __init__(self):
        super().__init__()
        self.path = IMAGE
        self.check_file = Mock()
        self.invocations = []
        self.phases = []
        self.template = self.states[9].copy()

    @contextmanager
    def pin(self, path):
        self.phases.append("pin")
        try:
            yield self.check_file
        finally:
            self.phases.append("unpin")

    def image_identity(self, pid):
        return self.path, self.instance

    def remove(self, hwnd):
        for table in (self.hosts, self.states, self.names, self.dll):
            table.pop(hwnd, None)

    def add(self, hwnd, title="fixture", pid=100, tid=8):
        self.rows[pid] = self.listed[pid] = "demo.exe"
        self.hosts[hwnd] = (pid,tid)
        self.names[hwnd] = title
        self.states[hwnd] = self.template.copy()
        self.dll[hwnd] = dict(window_id=f"w-{hwnd}", pid=pid, app="demo.exe", title=title,
                              accessible=True, focused=False, bounds=[10,20,300,200],
                              process_instance=inv._token(self.instance))
        return self.dll[hwnd].copy()

    def empty(self, *, hidden=False):
        self.listed.clear()
        self.dll.clear()
        if hidden:
            self.states[9]["visible"] = False
        else:
            self.remove(9)
            self.rows.clear()

    def launch(self, path, enter):
        budget = enter()
        self.invocations.append((path, budget))
        return self.outcome()

    def outcome(self):
        return self.add(11)


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.b = Application()
        self.t = self.enterContext(d.DesktopTask(write=True,backend=self.b))
        self.prepare = self.enterContext(patch.object(life, "_launcher", return_value=self.b.launch))

    def tearDown(self):
        self.assertEqual(self.b.log, [])
        self.b.activate.assert_not_called()
        self.assertEqual(self.b.phases.count("pin"), self.b.phases.count("unpin"))

    def fail_with(self, code, operation, *a, **kw):
        with self.assertRaises(d.TaskError) as exc:
            operation(*a, **kw)
        self.assertEqual(exc.exception.code, code)
        return exc.exception.info

    def launch(self, **kw):
        return self.t.launch(IMAGE, title="fixture", authorized=True, **kw)

    def attach(self, **kw):
        return self.t.attach_running(IMAGE, title="fixture", **kw)

    def test_read_only_task_never_launches(self):
        with d.DesktopTask(backend=self.b) as task:
            w = task.attach_running(IMAGE, title="fixture")
            self.assertTrue(w._exact)
            self.fail_with("permission",task.launch,IMAGE,title="fixture",authorized=True)
            self.assertFalse(task.write or task.grants)
        self.prepare.assert_not_called()

    def test_exact_authorization_and_no_command_line(self):
        for flag in (False, 1, "yes", None):
            with self.subTest(flag=flag):
                self.fail_with("permission",self.t.launch,IMAGE,title="fixture",authorized=flag)
        for path in ("demo.exe", r"..\demo.exe", IMAGE+" --activate", IMAGE+":a.exe",
                     r"\\server\share\a.exe", r"\\?\C:\a.exe", "C:\\p\\..\\x.exe",
                     r"C:\a.bat", r"C:\aux.exe", r"C:\a .\b.exe", IMAGE+"\0.exe"):
            with self.subTest(path=path):
                self.fail_with("policy_denied",self.t.launch,path,title="fixture",authorized=True)
        self.assertFalse(self.b.calls or self.b.invocations)

    def test_pause_save_unknown_journal_and_user_scope_block(self):
        for key,value in (("_paused",True),("_unconfirmed_dispatch",True),("_launch_pending",True),
                          ("_pending_recovery",{}),("_interruption",object())):
            with self.subTest(key=key),patch.object(self.t,key,value):
                self.fail_with("permission",self.launch)
        self.t.counts["save_pending"] = 1
        self.fail_with("permission",self.launch)
        self.assertFalse(self.b.calls or self.b.invocations)

    def test_existing_attaches_without_native_or_new_grant(self):
        a = self.launch()
        b = self.attach(pid=100,process_instance=inv._token(200),window_id="w-9")
        self.assertIs(a,b)
        self.assertEqual(self.t.last_launch()["arrival"], "existing")
        self.assertEqual(self.t.last_launch()["delivery"], "not_sent")
        self.assertFalse(self.t.grants)
        self.prepare.assert_not_called()

    def test_exact_path_not_just_basename(self):
        self.b.path = r"C:\different\demo.exe"
        self.fail_with("window_changed",self.attach)
        self.fail_with("window_changed",self.launch)
        self.prepare.assert_not_called()

    def test_no_first_match_without_explicit_document(self):
        self.b.add(10)
        self.fail_with("ambiguous",self.launch)
        self.fail_with("ambiguous",self.attach)
        self.assertEqual(self.attach(window_id="w-10").hwnd,10)
        self.b.add(11,pid=101)
        self.fail_with("ambiguous",self.launch)
        self.assertEqual(self.attach(pid=101).hwnd,11)
        self.prepare.assert_not_called()

    def test_filtered_token_and_missing_instance(self):
        self.fail_with("window_changed",self.attach,pid=100,process_instance=inv._token(201))
        self.fail_with("missing",self.attach,pid=101)
        self.fail_with("not_sent",self.attach,process_instance="x")
        self.b.skipped = 1
        self.fail_with("unavailable",self.launch)
        self.prepare.assert_not_called()

    def test_cannot_silently_start_hidden_instance(self):
        self.b.empty(hidden=True)
        info = self.fail_with("unavailable", self.launch)
        self.assertEqual(info["delivery"],"not_sent")
        self.fail_with("not_sent",self.launch,handoff=True)
        self.fail_with("window_changed",self.launch,handoff=dict(pid=100,app="demo.exe",process_instance="fake"))
        self.prepare.assert_not_called()

    def test_handoff_requires_same_image_instance_and_new_visibility(self):
        self.b.empty(hidden=True)
        resident, = self.t.inventory("demo.exe")["apps"]
        w = self.launch(handoff=resident)
        self.assertEqual(w.hwnd,11)
        self.assertEqual(self.t.last_launch()["arrival"],"resident_window")
        self.assertFalse(self.t.grants)
        self.fail_with("unavailable", self.launch, handoff=resident)
        self.assertEqual(len(self.b.invocations),1)

    def test_hidden_slot_revealed_with_same_thread(self):
        self.b.empty(hidden=True)
        resident, = self.t.inventory("demo.exe")["apps"]
        self.b.outcome = lambda:self.b.add(9)
        self.assertEqual(self.launch(handoff=resident).hwnd,9)

    def test_handoff_rejects_reused_hidden_id(self):
        self.b.empty(hidden=True)
        resident, = self.t.inventory("demo.exe")["apps"]
        self.b.outcome = lambda:self.b.add(9,tid=42)
        self.fail_with("window_changed",self.launch,handoff=resident)
        self.assertTrue(self.t.paused)

    def test_changed_resident_before_dispatch_is_not_sent(self):
        self.b.empty(hidden=True)
        resident, = self.t.inventory("demo.exe")["apps"]
        def changed(native):
            self.b.instance += 1
            return self.b.launch
        self.prepare.side_effect = changed
        info = self.fail_with("window_changed", self.launch, handoff=resident)
        self.assertEqual(info["delivery"],"not_sent")
        self.assertFalse(self.b.invocations)

    def test_wrong_recipient_never_hands_off_to_another_pid(self):
        self.b.empty(hidden=True)
        resident, = self.t.inventory("demo.exe")["apps"]
        self.b.outcome = lambda:self.b.add(12,pid=200)
        self.fail_with("window_changed", self.launch, handoff=resident)
        self.assertTrue(self.t.paused)
        self.assertEqual(len(self.b.invocations),1)

    def test_new_instance_once_and_detached_receipt(self):
        self.b.empty()
        w = self.launch()
        self.assertEqual(w.hwnd,11)
        receipt = self.t.last_launch()
        self.assertEqual(receipt["arrival"], "new_instance")
        self.assertTrue(receipt["window_verified"])
        self.assertNotIn("fixture",json.dumps(receipt))
        self.assertNotIn("demo.exe",json.dumps(receipt))
        receipt["arrival"] = "forged"
        self.assertNotEqual(receipt,self.t.last_launch())
        self.assertIs(self.launch(),w)
        self.assertEqual(len(self.b.invocations),1)

    def test_instance_appears_in_last_gate(self):
        self.b.empty()
        def change(native):
            self.b.add(14)
            return self.b.launch
        self.prepare.side_effect = change
        self.fail_with("window_changed", self.launch)
        self.assertFalse(self.b.invocations)

    def test_file_changed_in_last_gate(self):
        self.b.empty()
        self.b.check_file.side_effect = d.TaskError("window_changed","path redirected")
        self.fail_with("window_changed",self.launch)
        self.assertFalse(self.b.invocations)

    def test_wrong_ffi_result_is_never_evidence_for_another_window(self):
        self.b.empty()
        self.b.outcome = lambda:dict(self.b.add(11), window_id="w-22")
        self.fail_with("window_changed", self.launch)
        self.assertTrue(self.t.paused)
        self.assertEqual(self.t.last_launch()["delivery"],"unknown")

    def test_ambiguous_after_dispatch_stops(self):
        self.b.empty()
        def second():
            self.b.add(19)
            return self.b.add(11)
        self.b.outcome = second
        self.fail_with("ambiguous",self.launch)
        self.assertTrue(self.t.paused)
        self.assertEqual(len(self.b.invocations),1)

    def test_unknown_cannot_unlock_through_new_queue_resume_or_any_adapter(self):
        self.b.empty()
        def lost():
            self.b.add(11)
            raise TimeoutError("private")
        self.b.outcome = lost
        info = self.fail_with("timeout",self.launch)
        self.assertNotIn("private",json.dumps(info))
        self.assertEqual(info["delivery"],"unknown")
        self.t.resume(inspected=True)
        w = self.attach()
        self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)
        self.assertEqual(w.capability(DOC,"set_value",mode="background",plain=True,
                                      expected="old-1",value="new")["status"],"unknown")
        self.fail_with("permission",lambda:self.t.native)
        self.fail_with("permission",setattr,self.t,"paused",False)
        self.fail_with("permission", self.launch)
        self.fail_with("permission",self.t.queue().call("write",w,lambda _:self.launch()).run)
        self.assertEqual(len(self.b.invocations),1)

    def test_known_native_refusal_is_distinct(self):
        self.b.empty()
        exc = nc.NativeFailure.__new__(nc.NativeFailure)
        exc.rc, exc.disposition = -14, (1,1)
        ValueError.__init__(exc, "POLICY_DENIED")
        self.b.outcome = Mock(side_effect=exc)
        info = self.fail_with("policy_denied",self.launch)
        self.assertEqual(info["delivery"],"not_sent")
        self.assertFalse(self.t.paused)
        self.assertEqual(len(self.b.invocations),1)

    def test_windowless_native_result_is_not_a_startup_veto(self):
        self.b.empty()
        exc = nc.NativeFailure.__new__(nc.NativeFailure)
        exc.rc, exc.disposition = -7, (1,1)
        ValueError.__init__(exc, "WINDOW_NOT_FOUND")
        self.b.outcome = Mock(side_effect=exc)
        info = self.fail_with("unavailable", self.launch)
        self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)
        self.assertEqual((info["delivery"], len(self.b.invocations)), ("unknown",1))
        self.fail_with("permission", self.launch)
        self.assertEqual(len(self.b.invocations),1)

    def test_takeover_in_final_cache_invalidation_still_vetoes_launch(self):
        self.b.empty()
        clear = self.t._invalidate_observations
        def handback(*args):
            clear(*args)
            self.b.tick += 1
        with patch.object(self.t, "_invalidate_observations", side_effect=handback):
            result = self.fail_with("input_conflict",self.launch)
        self.assertEqual(result["delivery"],"not_sent")
        self.assertTrue(self.t.paused)
        self.assertFalse(self.t.counts["launch_calls"] or self.b.invocations)

    def test_mutex_busy_never_invokes_native(self):
        self.b.empty()
        with d._exclusive():
            self.fail_with("input_conflict",self.launch)
        self.assertTrue(self.t.paused)
        self.assertFalse(self.b.invocations)

    def assert_launch_conflict(self, info, reason, stage, sent):
        launch = self.t.last_launch()
        self.assertEqual(info["launch"], launch)
        for evidence in (info, launch):
            self.assertEqual(evidence["code"], "input_conflict")
            self.assertEqual((evidence.get("conflict_reason"), evidence.get("stage")), (reason, stage))
            self.assertEqual(evidence["delivery"], "unknown" if sent else "not_sent")
            self.assertEqual(evidence["recheck_before_retry"], sent)
        self.assertEqual(launch["dispatch_started"], sent)
        self.assertTrue(self.t.paused)
        self.assertEqual(self.t.counts["launch_calls"], int(sent))
        self.assertEqual(len(self.b.invocations), int(sent))
        self.assertEqual(self.t._launch_pending, sent)
        if sent:
            self.t.resume(inspected=True)
            self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)
            self.fail_with("permission", self.launch)
            self.assertEqual(len(self.b.invocations), 1)

    def test_writer_contention_keeps_entry_diagnosis_and_invalidates_view(self):
        view = self.attach().inspect()
        before = self.b.front(), self.b.input_tick()
        with d._exclusive():
            info = self.fail_with("input_conflict", self.launch)
        self.assert_launch_conflict(info, "writer_busy", "entry", False)
        self.assertEqual(before, (self.b.front(), self.b.input_tick()))
        self.assertFalse(view._current())
        self.prepare.assert_not_called()
        self.t.resume(inspected=True)
        self.assertEqual(self.launch().hwnd, 9)
        self.assertNotIn("conflict_reason", self.t.last_launch())
        self.assertFalse(self.b.invocations)

    def test_abandoned_writer_keeps_separate_reason_without_extra_fields(self):
        conflict = d.TaskError("input_conflict", "private detail", stage="entry",
                               conflict_reason="writer_abandoned", detail="private detail")
        with patch.object(life, "_exclusive", side_effect=conflict):
            info = self.fail_with("input_conflict", self.launch)
        self.assert_launch_conflict(info, "writer_abandoned", "entry", False)
        self.assertNotIn("private detail", str(info))
        self.prepare.assert_not_called()

    def test_tick_wrap_at_preflight_still_pauses_before_native(self):
        self.b.empty()
        self.b.tick = 0xffffffff
        def changed(native):
            self.b.tick = 0
            return self.b.launch
        self.prepare.side_effect = changed
        self.assert_launch_conflict(self.fail_with("input_conflict", self.launch),
                                    "input_changed", "preflight", False)

    def test_foreground_during_launcher_retains_delivery_barrier_and_cause(self):
        self.b.empty()
        def moved():
            self.b.active += 1
            return self.b.add(11)
        self.b.outcome = moved
        self.assert_launch_conflict(self.fail_with("input_conflict", self.launch),
                                    "foreground_changed", "native_launch", True)

    def test_delayed_lock_error_cannot_relabel_a_dispatched_call_as_entry(self):
        self.b.empty()
        def late():
            raise d.TaskError("input_conflict", "private detail",
                              conflict_reason="writer_busy", stage="entry")
        self.b.outcome = late
        info = self.fail_with("input_conflict", self.launch)
        self.assertEqual(info["delivery"], "unknown")
        self.assertEqual(info["launch"]["stage"], "native_launch")
        self.assertNotIn("conflict_reason", info["launch"])
        self.assertTrue(self.t.paused and self.t._launch_pending)
        self.assertEqual(len(self.b.invocations), 1)

    def test_preflight_takeover_invalidates_old_view_without_starting(self):
        v = self.attach().inspect()
        self.b.empty()
        def changed(native):
            self.b.tick += 1
            return self.b.launch
        self.prepare.side_effect = changed
        info = self.fail_with("input_conflict",self.launch)
        self.assertTrue(self.t.paused)
        self.assertFalse(self.b.invocations or v._current())
        self.assertEqual(info["delivery"],"not_sent")

    def test_monitor_failure_or_foreground_change_at_entry(self):
        self.b.active = 0
        info = self.fail_with("input_conflict",self.launch)
        self.assertEqual(info["launch"]["conflict_reason"],"monitor_failed")
        self.assertFalse(self.b.invocations)

    def test_input_during_ffi_does_not_replay(self):
        self.b.empty()
        def conflict():
            self.b.tick += 1
            return self.b.add(11)
        self.b.outcome = conflict
        info = self.fail_with("input_conflict",self.launch)
        self.assertEqual(info["launch"]["conflict_reason"],"input_changed")
        self.assertTrue(self.t.paused)
        self.assertEqual(len(self.b.invocations),1)

    def test_foreground_changed_after_native_stops_before_binding(self):
        self.b.empty()
        def moved():
            self.b.active = 11
            return self.b.add(11)
        self.b.outcome = moved
        info = self.fail_with("input_conflict",self.launch)
        self.assertTrue(info["recheck_before_retry"])
        self.assertFalse(self.t._windows)

    def test_shared_budget_includes_preflight_and_stable_read(self):
        self.b.empty()
        now = [0.]
        def prepare(_):
            now[0] += .032
            return self.b.launch
        self.prepare.side_effect = prepare
        with patch.object(life.time,"perf_counter",side_effect=lambda:now[0]), \
                patch.object(life.time,"sleep",side_effect=lambda n:now.__setitem__(0,now[0]+n+.001)):
            self.fail_with("timeout",self.launch,timeout_ms=100)
        self.assertLessEqual(self.b.invocations[0][1],68)
        self.assertTrue(self.t.paused)

    def track(self):
        self.old = self.attach(window_id="w-9")
        self.ticket = self.old.track_document(DOC,expected="old-1")
        self.view = self.old.latest
        self.b.remove(9)
        self.b.add(11)

    def test_relocation_keeps_other_window_and_expires_all_old_aliases(self):
        self.b.add(10,title="second")
        sibling = self.t.attach_running(IMAGE,title="second")
        alias = self.t.attach_exact(self.t.inventory("demo.exe")["windows"][0]["exact"],depth=20)
        for scope in ("app","task","window"):
            self.t.allow_foreground(alias,actions=["activate"],scope=scope,authorized=True)
        self.track()
        page = self.view.page({},limit=1)
        self.assertTrue(page["next_cursor"])
        new = self.ticket.relocate()
        self.assertEqual(new.hwnd,11)
        self.assertFalse(self.view._current() or new.latest)
        self.fail_with("window_changed",self.view.page,{},limit=1,cursor=page["next_cursor"])
        for old in (self.old, alias):
            self.fail_with("window_changed",old.verify)
        self.fail_with("permission",new._approved,"activate")
        other = self.t.attach_exact(self.t.inventory("demo.exe")["windows"][-1]["exact"],depth=22)
        self.fail_with("permission",other._approved,"activate")
        sibling.verify()
        sibling._approved("activate")
        self.t.allow_foreground(new,actions=["activate"],authorized=True)
        new._approved("activate")
        self.fail_with("permission",self.ticket.relocate)

    def test_preexisting_sibling_is_never_the_replacement(self):
        self.b.add(12)
        self.track()
        self.b.remove(11)
        self.fail_with("timeout",self.ticket.relocate,timeout_ms=30)
        self.assertFalse(self.view._current())
        self.assertFalse(self.b.invocations)

    def test_name_and_automation_id_do_not_prove_document(self):
        self.track()
        self.b.values[0] = "private-other-document"
        info = self.fail_with("window_changed",self.ticket.relocate)
        self.assertNotIn("private",json.dumps(info))
        self.b.values[0] = "old-1"
        self.fail_with("permission",self.ticket.relocate)
        self.fail_with("window_changed",self.old.verify)

    def test_marker_failure_does_not_echo_values_or_candidate_data(self):
        w = self.attach()
        self.b.fault = "protected"
        info = self.fail_with("unavailable", w.track_document,DOC,expected="old-1")
        self.assertNotIn("old-1",json.dumps(info))
        self.b.fault = None
        for where, expected in (({}, "old-1"), (dict(DOC,ref_id="old"),"x"), (DOC,""), (DOC,"fixture")):
            self.fail_with("not_sent", w.track_document,where,expected=expected)

    def test_virtualized_or_incomplete_marker_cannot_rebind(self):
        w = self.attach()
        original = self.b.snapshot
        for metadata in ({"complete":False},{"visible_only":True}):
            with self.subTest(meta=metadata),patch.object(self.b,"snapshot",
                    side_effect=lambda *a:dict(original(*a),**metadata)):
                self.fail_with("unavailable",w.track_document,DOC,expected="old-1")

    def test_same_title_different_instance_rejected(self):
        self.track()
        self.b.instance = 201
        self.fail_with("window_changed",self.ticket.relocate)
        self.assertFalse(self.view._current())

    def test_hidden_or_still_live_is_not_destruction(self):
        self.track()
        self.b.add(9)
        self.b.states[9]["visible"] = False
        self.fail_with("unavailable",self.ticket.relocate)
        self.fail_with("permission",self.ticket.relocate)

    def test_two_new_windows_are_ambiguous(self):
        self.track()
        self.b.add(13)
        self.fail_with("ambiguous",self.ticket.relocate)
        self.assertFalse(self.view._current())

    def test_change_in_second_stability_sample(self):
        self.track()
        with patch.object(life._Watch,"wait",side_effect=lambda _:self.b.values.__setitem__(0,"other")):
            self.fail_with("window_changed",self.ticket.relocate)
        self.assertFalse(self.view._current())

    def test_rebuilt_window_class_must_match(self):
        self.track()
        self.b.states[11]["class_name"] = "DifferentClass"
        self.fail_with("window_changed",self.ticket.relocate)

    def test_takeover_in_relocation_is_not_a_grant(self):
        self.track()
        with patch.object(life._Watch,"wait",side_effect=lambda _:setattr(self.b,"tick",32)):
            self.fail_with("input_conflict",self.ticket.relocate)
        self.assertTrue(self.t.paused)
        self.t.resume(inspected=True)
        self.fail_with("permission",self.ticket.relocate)
        self.assertFalse(self.b.invocations)

    def test_no_relocation_during_pending_confirmation(self):
        self.track()
        self.t.counts["save_pending"] = 1
        self.fail_with("permission",self.ticket.relocate)
        self.t.counts["save_pending"] = 0
        self.t.paused = self.t._unconfirmed_dispatch = True
        self.fail_with("permission",self.ticket.relocate)
        self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)

    def test_replacement_already_discovered_cannot_inherit_foreground(self):
        self.t.allow_foreground(self.attach(),actions=["activate"],scope="task",authorized=True)
        self.track()
        self.fail_with("permission", self.attach()._approved, "activate")
        w = self.ticket.relocate()
        self.t.allow_foreground(w,actions=["activate"],scope="task",authorized=True)
        w._approved("activate")

    def test_relocation_id_reuse_or_change_during_final_read(self):
        self.track()
        with patch.object(life._Watch,"wait",side_effect=lambda _:self.b.add(9)):
            self.fail_with("window_changed",self.ticket.relocate)

    def change_on_last_snapshot(self, hwnd, expected):
        self.track()
        sample = self.b.snapshot
        calls = []
        def concurrent(*args):
            calls.append(args[0])
            result = sample(*args)
            if len(calls)==2:
                self.b.add(hwnd)
            return result
        with patch.object(self.b, "snapshot", side_effect=concurrent):
            self.fail_with(expected, self.ticket.relocate)
        self.assertEqual(calls,[11,11])
        self.assertFalse(self.b.invocations or self.view._current())

    def test_old_handle_reappears_during_last_document_sample(self):
        self.change_on_last_snapshot(9, "window_changed")

    def test_another_candidate_appears_during_last_document_sample(self):
        self.change_on_last_snapshot(12, "ambiguous")

    def test_thread_affinity_even_in_readonly_attach(self):
        with patch.object(d.threading,"current_thread",return_value=object()):
            self.fail_with("not_sent",self.attach)
        self.assertFalse(self.b.calls)


class LaunchAbi(unittest.TestCase):
    def setUp(self):
        from test_desktop_readonly import Lists
        self.fixture = Lists()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.lib = self.fixture.lib
        self.invoke = life._launcher(self.fixture.api)
        self.output = nc._ExactWindow(2,96,nc._Window(b"w-9",b"title",b"demo.exe",100),
                                      b"windows-proc-v1:0:123",True)
        self.lib.ad_launch_app_exact.side_effect = self.write

    def write(self, handle, path, budget, out):
        self.assertEqual((handle,path,budget),(1234,IMAGE.encode(),174))
        C.cast(out,C.POINTER(nc._ExactWindow))[0] = self.output
        return 0

    def test_abi_and_owned_fields_released_once(self):
        answer = self.invoke(IMAGE.encode(),lambda:174)
        self.assertEqual((answer["pid"],answer["title"]),(100,"title"))
        self.lib.ad_release_exact_window_fields.assert_called_once()
        self.assertEqual(self.lib.ad_launch_app_exact.argtypes[2], C.c_uint64)

    def test_release_on_decode_failure(self):
        self.output.version = 3
        with self.assertRaises(ValueError):
            self.invoke(IMAGE.encode(),lambda:174)
        self.lib.ad_release_exact_window_fields.assert_called_once()

    def test_error_evidence_is_copied_before_release(self):
        order = []
        def disposition(out):
            C.cast(out,C.POINTER(nc._Delivery))[0] = nc._Delivery(3,2)
            order.append("disposition")
            return 0
        self.lib.ad_launch_app_exact.side_effect = lambda *a:-9
        self.lib.ad_last_error_delivery_semantics.side_effect = disposition
        self.lib.ad_release_exact_window_fields.side_effect = lambda _:order.append("free")
        with self.assertRaises(nc.NativeFailure) as err:
            self.invoke(IMAGE.encode(),lambda:174)
        self.assertEqual(err.exception.disposition,(3,2))
        self.assertEqual(order,["disposition","free"])

    def test_missing_final_permission_never_calls_launch(self):
        with self.assertRaises(d.TaskError):
            self.invoke(IMAGE.encode(),Mock(side_effect=d.TaskError("permission","denied")))
        self.lib.ad_launch_app_exact.assert_not_called()
        self.lib.ad_release_exact_window_fields.assert_not_called()
