"""Only original, clean, single-document application fixtures may receive WM_CLOSE."""
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import test_desktop_lifecycle as fixture
from test_desktop_inventory import d

with patch.object(sys, "path", [str(Path(d.__file__).parent), *sys.path]):
    import desktop_close as close


CLEAN = ("example-project", "revision-1", False)


class CleanClose(unittest.TestCase):
    def setUp(self):
        self.b = fixture.Application()
        self.t = self.enterContext(d.DesktopTask(backend=self.b, write=True))
        record = self.t.inventory("demo.exe", pid=100)["windows"][0]["exact"]
        self.w = self.t.attach_exact(record)
        self.calls = []
        self.finished = False
        self.released = 0
        self.enterContext(patch.object(close, "_pin_process", self.pin))
        self.enterContext(patch.object(close, "_prepare_close", return_value=self.invoke))
        self.addCleanup(self.b.activate.assert_not_called)

    @contextmanager
    def pin(self, source, scope):
        self.assertEqual(scope, self.w.scope)
        self.assertIs(source, self.b)
        try:
            yield lambda: self.finished
        finally:
            self.released += 1

    def invoke(self, hwnd):
        self.calls.append(hwnd)
        self.finished = True
        return True

    def request(self, state=lambda: CLEAN, **options):
        return self.w.close_app(**dict(dict(authorized=True, mode="background", document_state=state), **options))

    def reject(self, code, *args, **kwargs):
        with self.assertRaises(d.TaskError) as err:
            self.request(*args, **kwargs)
        self.assertEqual((err.exception.code, err.exception.info["delivery"], self.calls),
                         (code, "not_sent", []))
        self.assertNotIn(CLEAN[0], repr(err.exception.info))
        self.assertNotIn(CLEAN[1], repr(err.exception.info))

    def test_read_only_preview(self):
        self.t.write = False
        row = self.request(mode="read", authorized=False)
        self.assertEqual((row["status"], row["delivery"], self.calls), ("planned", "not_sent", []))
        self.reject("permission")

    def test_authorized_but_dirty(self):
        self.reject("policy_denied", lambda: (*CLEAN[:2], True))

    def test_missing_evidence(self):
        for state in (False, True, "clean", (), ("", "x", False), ("d", "x", 0), (None, None, False)):
            self.reject("unavailable", lambda: state)

    def test_read_failure_is_redacted(self):
        self.reject("unavailable", Mock(side_effect=PermissionError(CLEAN[0])))

    def test_last_probe_becomes_dirty(self):
        self.reject("policy_denied", Mock(side_effect=[CLEAN, CLEAN, (*CLEAN[:2], True)]))
        self.assertEqual(self.released, 1)

    def test_last_probe_switches_revision(self):
        self.reject("window_changed", Mock(side_effect=[CLEAN, CLEAN, ("example-project","2",False)]))

    def test_second_window_refused(self):
        self.b.add(10)
        self.reject("ambiguous")

    def test_late_dialog_refused(self):
        def lookup():
            calls.append(1)
            if len(calls) == 3:
                self.b.add(10)
                self.b.states[10]["owner_id"] = "w-9"
            return CLEAN

        calls = []
        self.reject("window_changed", lookup)

    def test_title_change(self):
        def change():
            self.b.names[9] = "replacement"
            return CLEAN
        self.reject("window_changed", change)

    def _last_owner_check(self, pair):
        def document():
            nonlocal count
            count += 1
            if count == 3:
                self.b.handles = Mock(return_value={9:pair})
            return CLEAN
        count = 0
        alias = self.t.attach_exact(self.t.inventory("demo.exe")["windows"][0]["exact"], depth=24)
        self.t.allow_foreground(alias, actions=["activate"], authorized=True)
        self.reject("window_changed", document)
        self.assertFalse(self.t.grants)
        self.t.resume(inspected=True)
        with self.assertRaises(d.TaskError) as retired:
            alias.verify()
        self.assertEqual(retired.exception.code, "window_changed")

    def test_last_owner_change_retires_alias_even_after_recovery(self):
        self._last_owner_check((222, 91))

    def test_last_thread_change_retires_alias_even_after_recovery(self):
        self._last_owner_check((100, 91))

    def test_last_enumeration_sees_thread_change_before_timeout(self):
        src = object.__new__(fixture.inv._Win32)
        src.callback = getattr(fixture.C, "WINFUNCTYPE", fixture.C.CFUNCTYPE)(
            fixture.C.c_int, fixture.C.c_void_p, fixture.C.c_ssize_t)
        src.owner_thread = Mock(return_value=(100, 91))
        def walk(visit, arg):
            visit(9,0)
            raise TimeoutError("incomplete enumeration")
        src.enumerate = walk
        count = 0
        def document():
            nonlocal count
            count += 1
            if count == 3:
                self.b.handles = src.handles
            return CLEAN
        self.reject("timeout", document)
        self.assertIn("w-9", self.t._retired)
        self.assertEqual(self.released, 1)
        with self.assertRaises(d.TaskError):
            self.w.verify()

    def test_last_missing_owner_stops_close_without_replacement_proof(self):
        count = 0
        def document():
            nonlocal count
            count += 1
            if count == 3:
                self.b.handles = Mock(return_value={})
            return CLEAN
        self.reject("window_changed", document)
        self.t.resume(inspected=True)
        self.w.verify()

    def test_process_handle_already_signaled_invalidates_alias(self):
        self.finished = True
        self.reject("window_changed")
        self.t.resume(inspected=True)
        with self.assertRaises(d.TaskError) as retired:
            self.w.verify()
        self.assertEqual(retired.exception.code, "window_changed")

    def test_no_implicit_close_permission(self):
        self.reject("permission", authorized=False)

    def test_pending_save(self):
        self.t.counts["save_pending"] = 1
        self.reject("permission")

    def test_foreground_not_touched(self):
        self.b.active = 9
        self.reject("policy_denied")

    def test_late_revocation(self):
        def revoke():
            self.t.write = False
            return CLEAN
        self.reject("permission", revoke)

    def test_handoff(self):
        def user():
            self.b.tick += 1
            return CLEAN
        self.reject("input_conflict", user)
        self.assertTrue(self.t.paused)

    def test_timeout_while_inspecting(self):
        def slow():
            time.sleep(.025)
            return CLEAN
        self.reject("timeout", slow, timeout_ms=10)
        self.assertEqual(self.released, 1)

    def test_clean_exit_and_alias_expiry(self):
        alias = self.t.window("w-9", "demo.exe", 100, depth=23)
        view = alias.inspect()
        row = self.request()
        self.assertEqual((row["status"], row["delivery"], self.calls, self.released),
                         ("exited", "acknowledged", [9], 1))
        self.assertFalse(view._current())
        with self.assertRaises(d.TaskError):
            alias.verify()
        self.assertNotIn(CLEAN[0], repr(row))

    def test_unknown_post_stops_every_retry(self):
        def lost(hwnd):
            self.calls.append(hwnd)
            raise TimeoutError()
        with patch.object(close, "_prepare_close", return_value=lost):
            with self.assertRaises(d.TaskError) as err:
                self.request()
        self.assertEqual(err.exception.info["delivery"], "unknown")
        self.t.resume(inspected=True)
        with self.assertRaises(d.TaskError):
            self.request()
        self.assertTrue(self.t.paused)
        self.assertEqual(self.calls, [9])

    def test_message_is_not_an_exit_signal(self):
        def ignored(hwnd):
            self.calls.append(hwnd)
            return True

        with patch.object(close, "_prepare_close", return_value=ignored), self.assertRaises(d.TaskError) as err:
            self.request(timeout_ms=90)
        self.assertEqual((err.exception.code, err.exception.info["delivery"], self.calls),
                         ("timeout", "unknown", [9]))
        self.assertEqual(self.released, 1)
        self.assertTrue(self.t.paused)


@unittest.skipUnless(sys.platform == "win32" and os.getenv("GS_DESKTOP_LIVE_TEST") == "1",
                     "disposable single-window Win32 process")
class NativeClose(unittest.TestCase):
    @contextmanager
    def program(self, ignore):
        compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        # Instrument the self-owned message loop only. The original lifecycle
        # fixture and production window, process and post functions stay intact.
        src = (Path(__file__).parent/"tests/desktop/LifecycleWindows.cs").read_text("utf8")
        anchor = '        if (m==6 &&'
        self.assertEqual(src.count(anchor), 1)
        src = src.replace(anchor, r'''        if (m==16) {
            File.AppendAllText("close-events", "request\n");
            if (!File.Exists("ignore")) File.WriteAllText("done", "1");
            return Z;
        }
''' + anchor)
        with tempfile.TemporaryDirectory(prefix="GS-close-") as tmp:
            folder = Path(tmp)
            exe = folder/("GsClose"+folder.name[9:]+".exe")
            text = folder/"Fixture.cs"
            text.write_text(src, "utf8")
            subprocess.run([compiler, "/nologo", "/target:winexe", "/platform:x64", f"/out:{exe}", text],
                           cwd=folder, timeout=30, check=True)
            (folder/"config").write_text(f"{os.getpid()}\nnormal\n","ascii")
            if ignore:
                (folder/"ignore").touch()
            with patch.dict(os.environ, AGENT_DESKTOP_HOME=str(folder/"state")), d.DesktopTask(write=True) as t:
                proc = subprocess.Popen([exe], cwd=folder)
                try:
                    deadline = time.perf_counter()+6
                    while not (folder/"ready").exists():
                        self.assertLess(time.perf_counter(), deadline)
                        time.sleep(.015)
                    front, tick = t.backend.front(), t.backend.input_tick()
                    row, = [r["exact"] for r in t.inventory(exe.name,pid=proc.pid)["windows"] if "exact" in r]
                    w = t.attach_exact(row)
                    with patch.object(t.backend, "activate", side_effect=AssertionError) as activate:
                        yield w, proc, folder
                        activate.assert_not_called()
                    self.assertEqual((t.backend.front(), t.backend.input_tick()), (front, tick))
                finally:
                    (folder/"done").touch()
                    self.assertEqual(proc.wait(timeout=6), 0)
                    fixture._assert_events(self, folder, ["init"])

    def test_ordinary_close_waits_for_process(self):
        with self.program(False) as (w, proc, folder):
            report = w.close_app(authorized=True, mode="background", document_state=lambda:CLEAN)
            self.assertEqual((report["status"],proc.poll()), ("exited",0))
            self.assertEqual((folder/"close-events").read_text().splitlines(), ["request"])

    def test_dirty_application_is_not_closed(self):
        with self.program(False) as (w, proc, folder):
            with self.assertRaises(d.TaskError) as err:
                w.close_app(authorized=True, mode="background", document_state=lambda:(*CLEAN[:2],True))
            self.assertEqual((err.exception.code,err.exception.info["delivery"]), ("policy_denied","not_sent"))
            self.assertIsNone(proc.poll())
            self.assertFalse((folder/"close-events").exists())

    def test_user_must_resolve_a_veto(self):
        with self.program(True) as (w, proc, folder):
            with self.assertRaises(d.TaskError) as err:
                w.close_app(authorized=True, mode="background", document_state=lambda:CLEAN, timeout_ms=1600)
            self.assertEqual((err.exception.code,err.exception.info["delivery"]), ("timeout","unknown"))
            self.assertIsNone(proc.poll())
            w.task.resume(inspected=True)
            self.assertTrue(w.task.paused)
            with self.assertRaises(d.TaskError):
                w.close_app(authorized=True, mode="background", document_state=lambda:CLEAN)
            self.assertEqual((folder/"close-events").read_text().splitlines(), ["request"])
