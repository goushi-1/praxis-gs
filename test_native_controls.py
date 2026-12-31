import ctypes as C
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from test_background_controls import SCRIPT, button, checked, shared as controls, entry


SPEC = importlib.util.spec_from_file_location("native_controls", SCRIPT.with_name("native_controls.py"))
module = importlib.util.module_from_spec(SPEC)
with patch.dict(sys.modules, background_controls=controls):
    SPEC.loader.exec_module(module)


@unittest.skipUnless(sys.platform == "win32" and os.getenv("GS_DESKTOP_LIVE_TEST") == "1",
                     "opt-in interactive Windows test")
class InactiveWindowTests(unittest.TestCase):
    def canvas_call(self, side, action, *args, **kwargs):
        # A whole-case input delta can include compilation and fixture startup.
        # Compare only across this call. Never log input values or infer a source.
        user = C.WinDLL("user32", winmode=0x800)
        user.GetForegroundWindow.restype = C.c_void_p

        def sample():
            tick, point = (C.c_uint32*2)(8,0), (C.c_long*2)()
            return (tick[1] if user.GetLastInputInfo(C.byref(tick)) else None,
                    tuple(point) if user.GetCursorPos(C.byref(point)) else None,
                    user.GetForegroundWindow())

        before = sample()
        result = action(*args, **kwargs)
        after = sample()
        changes = {key: None if a is None or b is None else a != b
                   for key, a, b in zip(("tick","pointer","foreground"), before, after)}
        print("GS canvas activity", json.dumps(dict(side=side, changes=changes,
              results=result["results"], native_delivery=result.get("native_delivery"))))
        return result

    def test_raster_veto_and_ignored_press_have_distinct_delivery(self):
        """Compare untouched DLL returns with the fixture's own WM_LBUTTON log."""
        from test_desktop_readonly_review import ExactTitleWindows
        # Use a fresh pair for each case. An uncertain gesture is never retried.
        for veto in (True, False):
            with self.subTest(veto=veto), ExactTitleWindows.pair(self, physical_pixels=True) as fixture:
                task, root, proc, _, pair, a, b, wait_for, finish = fixture
                api = task.native
                side, wid, x = ("A", a, 20) if veto else ("B", b, 112)
                child = int((root / (side+".canvas")).read_text())
                canvas = (wid, pair[wid]["app"], child)
                opts = dict(expected_pid=proc.pid)
                sample = api.raster_sample(*canvas, (x,18,64,64), **opts)
                hit = api.raster_find(*canvas, sample, **opts)
                self.assertEqual(hit["point"], [x+32,50])
                read, attempts = api._read, []

                def at_entry(command, fn, *args):
                    if command=="gs_surface" and args[4]:
                        self.assertIsNone(proc.poll())
                        self.assertEqual(args[:3], (int(wid[2:]), proc.pid, child))
                        self.assertFalse(attempts)
                        attempts.append(args[4])
                        self.assertEqual(attempts, [16])
                        if veto:
                            # Change the fixture's own title after the Python preflight.
                            (root / "rename").touch()
                            wait_for("renamed")
                    return read(command, fn, *args)

                with patch.object(api, "_read", at_entry):
                    result = api.raster_gesture(*canvas, sample, hit["target"],
                                                apply=True, background_safe=True, **opts)
                finish()  # Includes the zero activation check for both windows.
                self.assertEqual(attempts, [16])
                self.assertFalse(list(root.glob("*.events")))
                self.assertFalse((root/"A.tile").exists())
                events = (root/"B.tile").read_text().splitlines() if (root/"B.tile").exists() else []
                self.assertEqual(events, [] if veto else ["513/144/50","514/144/50"], result)
                self.assertEqual(result["results"], ["unknown"])
                self.assertTrue(result["recheck_before_retry"])
                self.assertEqual(result.get("native_delivery"),
                                 "not_delivered" if veto else "delivered_unverified", result)

    def test_stable_and_changed_document_canvas_previews(self):
        """The same pixels can belong to a different document. No physical input."""
        from test_desktop_readonly_review import ExactTitleWindows
        with ExactTitleWindows.pair(self,physical_pixels=True) as fixture:
            task,root,proc,_,pair,a,b,wait_for,finish = fixture
            api = task.native
            # Use the same PID, two equal titles and two different positions.
            args = {}
            marks = {}
            options = dict(expected_pid=proc.pid,release_only=True)
            for site,wid,x in (("A",a,20),("B",b,112)):
                child = int((root/(site+".canvas")).read_text())
                args[site] = wid,pair[wid]["app"],child
                marks[site] = api.raster_mark(*args[site],(x,18,64,64),expected_pid=proc.pid)

            requests = {}
            for site,other,cx in (("A","B",52),("B","A",144)):
                request = (*args[site],marks[site],marks[other])
                match = api.raster_locate(*request,expected_pid=proc.pid)
                self.assertEqual(match["point"],[cx,50])
                requests[site] = (*request, match["target"])

            def preview(site):
                plan = api.raster_select(*requests[site],**options)
                self.assertEqual(plan["results"],["planned"],(site,plan))
                self.assertFalse(plan["apply"])
                self.assertEqual(plan["point"],[52 if site=="A" else 144,50])

            with patch.object(api,"_read",wraps=api._read) as native:
                for _ in range(3):
                    preview("A")
                    preview("B")
                # Change only the fixture's own A title. Never ask it for focus.
                (root/"rename").touch()
                wait_for("renamed")
                for apply in (False,True):
                    denied = api.raster_select(*requests["A"],apply=apply,**options)
                    self.assertEqual(denied["results"],[],denied)
                    self.assertIn("canvas, match or expected appearance changed",denied["error"])
                    self.assertFalse(denied["recheck_before_retry"])
                preview("B")
                # Operation zero is a native inspection. Operation 15 sends a release.
                operations = [c.args[6] for c in native.call_args_list if c.args[0]=="gs_surface"]
                self.assertEqual(operations,[0]*9)
            finish()
            self.assertFalse(list(root.glob("*.events")))
            self.assertFalse(list(root.glob("*.tile")))
            print("GS canvas plans",json.dumps(dict(stable=7,stale=2,dispatches=0,activations=0,
                                                       error=denied["error"])))

    def test_manual_mixed_needs_all_names_even_when_snapshot_complete(self):
        from test_desktop_readonly_review import ExactTitleWindows
        with ExactTitleWindows.pair(self, nested_manual=True) as fixture:
            task, root, proc, _, pair, a, b, _, finish = fixture
            api = task.native

            def states(wid):
                view = task.backend.snapshot(int(wid[2:]), 32, None, 3000)
                self.assertTrue(view["complete"] and view["window"]["id"] == wid)
                return [bool({"mixed", "indeterminate"}.intersection(n.get("states", [])))
                        for n in module.walk(view["tree"]) if n.get("name") == "Manual"]

            def mixed(wid, apply):
                return api.single(wid, pair[wid]["app"], "mixed", "Manual",
                                  expected_pid=proc.pid, apply=apply)

            self.assertEqual((states(a), states(b)), ([False], [False, False]))
            compact = api._read("snapshot", api._observe_window, int(b[2:]))
            self.assertTrue(compact["complete"] and compact["window"]["id"] == b)
            nodes = list(module.walk(compact["tree"]))
            self.assertEqual(sum(n.get("name") == "Manual" for n in nodes), 1)
            self.assertTrue(any(n.get("children_count", 0) > len(n.get("children", [])) for n in nodes))
            with patch.object(api, "_read", wraps=api._read) as calls:
                ok = mixed(a, True)
                preview = mixed(b, False)
                refused = mixed(b, True)
            after = states(a), states(b)
            finish()
            self.assertFalse(list(root.glob("*.events")))  # BM_SETCHECK can change state silently.
            self.assertEqual(ok, dict(apply=True, results=["control_state_only"]))
            self.assertEqual(after, ([True], [False, False]))
            self.assertEqual([c.args[0] for c in calls.call_args_list],
                             ["snapshot", "execute_by_ref", "snapshot", "snapshot"])
            for row in (preview, refused):
                self.assertEqual(row["results"], [])
                self.assertIn("unexpanded", row["error"])
                self.assertFalse(row["recheck_before_retry"])

    def test_bundled_win32_notifications(self):
        """A disposable process owns both windows and logs even transient WM_ACTIVATE."""
        import time
        source = Path(__file__).resolve().parent / "tests/desktop/InactiveWindows.cs"
        compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            exe = root / "GsInactiveProbe.exe"
            subprocess.run([compiler, "/nologo", "/target:winexe", "/platform:x64", f"/out:{exe}", source],
                           check=True, cwd=root, timeout=30)
            with patch.dict(os.environ, AGENT_DESKTOP_HOME=str(root / "state")), module.NativeControls() as api:
                proc = subprocess.Popen([exe, str(os.getpid()), "--physical-pixels"], cwd=root)
                try:
                    for _ in range(100):
                        if (root / "ready").exists():
                            break
                        self.assertIsNone(proc.poll())
                        time.sleep(.05)
                    windows = {s: int((root / f"{s}.hwnd").read_text()) for s in "AB"}
                    self.assertNotEqual(windows["A"], windows["B"])
                    expected = {"A": [], "B": []}

                    def verify():
                        self.assertIsNone(proc.poll())
                        self.assertFalse(list(root.glob("*.activated")))
                        for side in windows:
                            path = root / f"{side}.events"
                            self.assertEqual(path.read_text().splitlines() if path.exists() else [], expected[side])

                    for hwnd in windows.values():
                        with self.assertRaisesRegex(ValueError, "inactive native window"):
                            module.check_background_window(f"w-{hwnd}")
                    verify()
                    # Log each notification's actual source (lParam), not just its ID.
                    # Both windows start with the automatic and manual tri-state boxes mixed.
                    sequence = (
                        ("click", "Count", 101, "0/2/2"),
                        ("check", "Preview", 102, "1/2/2"),
                        ("uncheck", "Preview", 102, "0/2/2"),
                        ("check", "Three states", 103, "0/1/2"),
                        ("mixed", "Three states", 103, "0/2/2"),
                        ("mixed", "Three states", None, "0/2/2"),
                        ("uncheck", "Three states", 103, "0/0/2"),
                        ("mixed", "Three states", 103, "0/2/2"),
                        ("check", "Manual", 106, "0/2/1"),
                        ("uncheck", "Manual", 106, "0/2/0"),
                        ("click", "Duplicate", 104, "0/2/0"),
                        ("click", "Another", 104, "0/2/0"),
                        ("click", "Drawn", 105, "0/2/0"),
                    )
                    for verb, name, control, states in sequence:
                        for side, hwnd in windows.items():
                            out = api.single(f"w-{hwnd}", exe.name, verb, name, apply=True, expected_pid=proc.pid)
                            outcome = "verify_effect" if verb == "click" else "state_verified"
                            if control is None:
                                outcome = "already_in_state"
                            else:
                                expected[side].append(f"{control}/{side}-{name}/{states}")
                            self.assertEqual(out, {"apply": True, "results": [outcome]})
                            verify()
                    for side in windows:
                        self.assertTrue((root / f"{side}.drawn").is_file())
                    for side, hwnd in windows.items():
                        wid = f"w-{hwnd}"
                        # Setting manual mixed must not invoke the host's binary toggle.
                        for answer in ("control_state_only", "already_in_state"):
                            out = api.single(wid, exe.name, "mixed", "Manual", apply=True, expected_pid=proc.pid)
                            self.assertEqual(out, {"apply": True, "results": [answer]})
                            verify()
                        targets = api.targets(wid, exe.name, expected_pid=proc.pid)
                        rule, = [x for x in targets if x["kind"] == "manual" and x["id"] == 109]
                        token = rule["target"]
                        peer_site = "A" if side == "B" else "B"
                        neighbor = (root / f"{peer_site}.model").read_text()

                        def read_rule():
                            return ["unchecked", "checked", "mixed"][int((root / f"{side}.model").read_text())]

                        # Neither host follows the declared 0 -> 1 -> 2 -> 0 policy.
                        for value in (["mixed", "checked", "unchecked"] if side == "A" else ["checked", "unchecked"]):
                            previous = read_rule()
                            out = api.surface(wid, exe.name, "advance", token, name="Rule", read_model=read_rule,
                                              expected_pid=proc.pid, apply=True)
                            self.assertTrue(out.get("model_verified"), out)
                            self.assertEqual((out["previous_state"], out["observed_state"]), (previous, value))
                            self.assertEqual(read_rule(), value)
                            self.assertEqual((root / f"{peer_site}.model").read_text(), neighbor)
                            token = out["next_target"]
                            expected[side].append(f"109/{side}-Rule/0/2/2")
                            verify()
                        twins = sorted((x for x in targets if x["kind"] == "button"), key=lambda x: x["rect"][1])
                        self.assertEqual([x["id"] for x in twins], [107, 107])
                        self.assertNotEqual(twins[0]["target"], twins[1]["target"])
                        for index in (1, 0):
                            token = twins[index]["target"]
                            out = api.surface(wid, exe.name, "click", token, name="Same",
                                              expected_pid=proc.pid, apply=True)
                            self.assertEqual(out, {"apply": True, "results": ["verify_effect"]})
                            expected[side].append(f"107/{side}-Same-{7 + index}/0/2/2")
                            verify()
                        peer = windows["B" if side == "A" else "A"]
                        wrong = api.surface(f"w-{peer}", exe.name, "click", token, name="Same",
                                            expected_pid=proc.pid, apply=True)
                        self.assertFalse(wrong["recheck_before_retry"])
                        verify()
                        view, = [x for x in targets if x["kind"] == "vertical"]
                        for cmd, pos in (("line-down", 1), ("line-up", 0)):
                            out = api.surface(wid, exe.name, cmd, view["target"], expected_pid=proc.pid, apply=True)
                            self.assertEqual(out, {"apply": True, "results": ["state_verified"]})
                            expected[side].append(f"scroll/{pos}")
                            verify()
                        # An application may override a manual binary request. Never retry it.
                        if side == "A":
                            out = api.single(wid, exe.name, "uncheck", "Manual", apply=True, expected_pid=proc.pid)
                            self.assertIn("ACTION_FAILED", out["error"])
                        else:
                            manual, = [x for x in targets if x["kind"] == "manual" and x["id"] == 106]
                            self.assertEqual(manual["state"], 2)
                            out = api.surface(wid, exe.name, "cycle", manual["target"], name="Manual",
                                              expected_pid=proc.pid, state="unchecked", apply=True)
                            self.assertIn("error", out)
                            self.assertNotIn("next_target", out)
                        self.assertTrue(out["recheck_before_retry"])
                        expected[side].append(f"106/{side}-Manual/0/2/1")
                        verify()
                    for name in ("Preview",):
                        out = api.single(f"w-{windows['A']}", exe.name, "mixed", name, apply=True, expected_pid=proc.pid)
                        self.assertIn("POLICY_DENIED", out.get("error", ""))
                        verify()
                    out = api.single(f"w-{windows['A']}", exe.name, "click", "Same", apply=True, expected_pid=proc.pid)
                    self.assertIn("ambiguous", out.get("error", ""))
                    self.assertFalse(out["recheck_before_retry"])
                    verify()
                    # A and B contain the same motif in different places and different states.
                    args = {}
                    marks = {}
                    for side, x in (("A", 20), ("B", 112)):
                        child = int((root / f"{side}.canvas").read_text())
                        args[side] = (f"w-{windows[side]}", exe.name, child)
                        marks[side] = api.raster_mark(*args[side], (x, 18, 64, 64), expected_pid=proc.pid)
                    for side, cx in (("A", 52), ("B", 144)):
                        other = "B" if side == "A" else "A"
                        request = (*args[side], marks[side], marks[other])
                        match = api.raster_locate(*request, expected_pid=proc.pid)
                        self.assertEqual(match["point"], [cx, 50])
                        options = dict(release_only=True, expected_pid=proc.pid)
                        plan = api.raster_select(*request, match["target"], **options)
                        self.assertEqual(plan["results"], ["planned"], (side, plan))
                        self.assertFalse((root / f"{side}.tile").exists())
                        result = self.canvas_call(side, api.raster_select, *request, match["target"],
                                                  apply=True, **options)
                        if side == "A":
                            self.assertEqual(result["results"], ["patch_verified"], result)
                            old = api.raster_select(*request, match["target"], apply=True, **options)
                            self.assertFalse(old["recheck_before_retry"])
                        else:
                            self.assertEqual(result["results"], ["unknown"], result)
                            self.assertTrue(result["recheck_before_retry"])
                        path = root / f"{side}.tile"
                        self.assertTrue(path.exists(), (side, result))
                        self.assertEqual(path.read_text(), f"514/{cx}/50\n", (side, result))
                        if side == "B":
                            self.assertEqual(result.get("native_delivery"), "delivered_unverified", result)
                        verify()
                    # After A's release, both tiles share an appearance but not an HWND.
                    sample = api.raster_sample(*args["A"], (20, 18, 64, 64), expected_pid=proc.pid)
                    for side, cx in (("B", 144), ("A", 52)):
                        request = (*args[side], sample)
                        spot = api.raster_find(*request, expected_pid=proc.pid)
                        self.assertEqual(spot["point"], [cx, 50])
                        result = self.canvas_call(side, api.raster_gesture, *request, spot["target"],
                                                  expected_pid=proc.pid, background_safe=True, apply=True)
                        if side == "A":
                            self.assertEqual(result["results"], ["local_change"], result)
                        else:
                            self.assertEqual(result["results"], ["unknown"], result)
                            self.assertTrue(result["recheck_before_retry"])
                        self.assertEqual((root / f"{side}.tile").read_text().splitlines(),
                                         [f"514/{cx}/50", f"513/{cx}/50", f"514/{cx}/50"], (side,result))
                        if side == "B":
                            self.assertEqual(result.get("native_delivery"), "delivered_unverified", result)
                        verify()
                finally:
                    (root / "done").touch()
                    proc.wait(timeout=8)
                    for path in root.glob("*.activated"):
                        print("GS fixture activation", path.stem, path.read_text().splitlines())
                self.assertEqual(proc.returncode, 0)
                self.assertFalse(list(root.glob("*.activated")))


class NativeControlTests(unittest.TestCase):
    def setUp(self):
        self.guard = self.enterContext(patch.object(module, "check_background_window"))
        self.dpi = self.enterContext(patch.object(module, "_check_pixel_dpi"))
        env = patch.dict(os.environ, AGENT_DESKTOP_SESSION="", AGENT_DESKTOP_AGENT_ID="", AGENT_DESKTOP_TRACE="")
        env.start()
        self.addCleanup(env.stop)
        self.lib = Mock()
        self.lib.ad_init.return_value = 0
        self.lib.ad_action_size.return_value = 96
        self.lib.ad_adapter_create.return_value = 1234
        self.real_load = module._load
        loader = patch.object(module, "_load", return_value=self.lib)
        loader.start()
        self.addCleanup(loader.stop)
        self.panel = module.NativeControls("test.dll")
        self.snap = dict(complete=True, app="Demo.exe", window={"id": "w-9"}, snapshot_id="s1",
                         tree={"children": [button(), dict(role="checkbox", name="Sound",
                                                          available_actions=["Toggle"], ref_id="@s1:e3")]})
        self.buffers = []
        self.observe = self.lib.ad_snapshot
        self.act = self.lib.ad_execute_by_ref
        self.observe.side_effect = self.reply("snapshot", self.snap)
        self.act.side_effect = self.reply("execute_by_ref", entry(0, "click")["data"])

    def reply(self, command, data, *, rc=0, raw=None):
        def send(*args):
            text = raw or json.dumps(dict(ok=not rc, command=command, data=data)).encode()
            buf = C.create_string_buffer(text)
            self.buffers.append(buf)
            C.cast(args[-1], C.POINTER(C.c_void_p))[0] = C.addressof(buf)
            return rc
        return send

    def scoped(self, *, direct=False):
        """Use a real file for the per-call pin. Neither a CLI nor a native library runs."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.exe = Path(folder.name, "test.exe").resolve()
        self.exe.write_bytes(b"test")
        self.cli = self.enterContext(patch.object(subprocess, "run", side_effect=AssertionError("no CLI")))
        self.owners = {9: 120, 8: 130}

        def lookup(hwnd, out):
            C.cast(out, C.POINTER(C.c_uint32))[0] = self.owners.get(hwnd, 0)
            return int(hwnd in self.owners)

        self.enterContext(patch.object(module, "_owner_query", return_value=lookup))
        self.direct = self.lib.ad_gs_snapshot_window_v1
        if not direct:
            self.direct.side_effect = self.reply("snapshot", self.snap)
        return self.enterContext(module.NativeControls.from_window_build("test.dll", sha256="a"*64))

    def snapshots(self, rows):
        replies = iter(rows)

        def read(*args):
            row = next(replies)
            if isinstance(row, Exception):
                raise row
            return self.reply("snapshot", row)(*args)

        self.direct.side_effect = read

    def test_bundled_artifact_matches_release_and_is_not_a_pointer(self):
        base = SCRIPT.resolve().parents[1] / "bin/windows-x64"
        self.assertEqual(module.BUNDLED_DLL, base / "gs_agent_window.dll")
        self.assertEqual(module._verified(module.BUNDLED_DLL, module.BUNDLED_SHA256, ".dll"),
                         module.BUNDLED_DLL)
        data = module.BUNDLED_DLL.read_bytes()
        self.assertEqual(data[:2], b"MZ")
        self.assertIn(b"ad_gs_snapshot_window_v1", data)
        self.assertIn(b"ad_gs_execute_control_v1", data)
        self.assertIn(b"ad_gs_set_mixed_v1", data)
        self.assertIn(b"ad_gs_surface_v1", data)
        for filename in ("LICENSE", "THIRD-PARTY-NOTICES.txt", "COPYRIGHT-library.html"):
            self.assertTrue((base / filename).is_file())

    def test_default_is_pinned_and_never_starts_cli(self):
        with patch.object(subprocess, "run") as cli, module.NativeControls() as api:
            module._load.assert_called_once_with(module.BUNDLED_DLL, module.BUNDLED_SHA256)
            self.assertFalse(hasattr(api, "_window_exe"))
            self.assertEqual(api._observe_window, self.lib.ad_gs_snapshot_window_v1)
            self.assertIn("error", api.single("w-9", "Demo.exe", "click", "Run", apply=True))
            self.act.assert_not_called()
            cli.assert_not_called()
        with self.assertRaises(ValueError):
            module.NativeControls(window_exe="untrusted.exe")

    def test_explicit_surface_rechecks_snapshot_target_and_result(self):
        other = self.scoped(direct=True)
        api = self.enterContext(module.NativeControls())
        snapshot = self.direct
        snapshot.side_effect = self.reply("snapshot", self.snap)
        self.enterContext(patch.object(module, "_candidate_handles", return_value=[55]))
        probe = self.lib.ad_gs_surface_v1
        item = dict(window=9, pid=120, app="Demo.exe", hwnd=55, parent=9, id=44, instance="gen1",
                    kind="scintilla", rect=[10, 20, 60, 120], document="doc1", lines=12, first=0)
        probe.side_effect = self.reply("gs_surface", item)
        selected, = api.targets("w-9", "Demo.exe", expected_pid=120)
        token = selected["target"]
        self.assertNotIn("instance", selected)
        self.assertNotIn("document", selected)

        def attempt(client=api, verb="fold", apply=True, **changes):
            kwargs = dict(line=3, expected_pid=120, apply=apply)
            return client.surface("w-9", "Demo.exe", verb, token, **(kwargs | changes))

        self.assertEqual(attempt(apply=False), dict(apply=False, results=["planned"]))
        for change in (dict(line=True), dict(line=-1), dict(line=12), dict(expected_pid=130),
                       dict(name="text"), dict(verb="message"), dict(client=other)):
            self.assertFalse(attempt(**change)["recheck_before_retry"])
        for field, value in (("parent", 7), ("instance", "gen2"), ("document", "doc2"), ("rect", [0, 0, 1, 1])):
            probe.side_effect = self.reply("gs_surface", dict(item, **{field: value}))
            self.assertFalse(attempt()["recheck_before_retry"])
        self.assertTrue(all(c.args[-2] is None for c in probe.call_args_list))
        self.snap["complete"] = False
        with self.assertRaisesRegex(ValueError, "incomplete snapshot"):
            api.targets("w-9", "Demo.exe", expected_pid=120)
        self.snap["complete"] = True
        snapshot.reset_mock()
        for changed, ok in (({}, True), ({"line": 4}, False), ({"hwnd": 11}, False),
                            ({"status": "verify_effect"}, False), ({"op": 6}, False)):
            reply = dict(hwnd=55, op=5, line=3, status="state_verified") | changed
            probe.side_effect = lambda *args: self.reply("gs_surface", item if args[-2] is None else reply)(*args)
            before = probe.call_count
            result = attempt()
            self.assertEqual(probe.call_count, before + 2)
            self.assertEqual(probe.call_args.args[1:7], (9, 120, 55, b"Demo.exe", 5, 3))
            self.assertEqual(json.loads(probe.call_args.args[-2]), item)
            if ok:
                self.assertEqual(result["results"], ["state_verified"])
            else:
                self.assertTrue(result["recheck_before_retry"])
        self.act.assert_not_called()
        self.lib.ad_gs_execute_control_v1.assert_not_called()
        snapshot.assert_not_called()  # Explicit canvas operations reobserve the native child.

    def test_manual_cycle_requires_one_known_step_and_independent_readback(self):
        self.scoped(direct=True)
        api = self.enterContext(module.NativeControls())
        self.enterContext(patch.object(module, "_candidate_handles", return_value=[55]))
        self.snap["tree"] = dict(role="checkbox", name="Sample", available_actions=["Toggle"],
                                 native_id=dict(kind="automation_id", value="-120"))
        self.direct.side_effect = self.reply("snapshot", self.snap)
        probe = self.lib.ad_gs_surface_v1
        item = dict(window=9, pid=120, app="Demo.exe", hwnd=55, parent=21, name="Sample", state=1,
                    id=-120, instance="gen1", kind="manual", rect=[0, 0, 20, 40])
        writes = []
        ack = dict(hwnd=55, status="notification_verified", op=10, line=2)

        def reply(*args):
            if args[-2] is not None:
                writes.append((args[5], args[6]))
                self.assertEqual(json.loads(args[-2]), item)
                return self.reply("gs_surface", ack)(*args)
            return self.reply("gs_surface", item)(*args)

        probe.side_effect = reply
        c, = api.targets("w-9", "Demo.exe", expected_pid=120)
        self.assertEqual(c["state"], 1)
        self.direct.reset_mock()

        def run(**changes):
            kw = dict(name="Sample", expected_pid=120, state="mixed", apply=True)
            return api.surface("w-9", "Demo.exe", "cycle", c["target"], **(kw | changes))

        self.assertEqual(run(apply=False)["results"], ["planned"])
        for invalid in (dict(name="Other"), dict(state="unchecked"), dict(state=2), dict(point=(1, 1)),
                        dict(read_model=lambda: "mixed"), dict(read_model=lambda: True)):
            self.assertFalse(run(**invalid)["recheck_before_retry"])
        self.assertEqual(writes, [])
        self.assertNotIn("model_verified", run())
        for values in (["checked", "checked"], ["checked"]):
            out = run(read_model=iter(values).__next__)
            self.assertTrue(out["recheck_before_retry"])
            self.assertNotIn("next_target", out)
            self.assertEqual(out["results"], ["unknown"])
        good = run(read_model=iter(["checked", "mixed"]).__next__)
        self.assertTrue(good["model_verified"])
        self.assertEqual(good["next_target"], module._public_target(dict(item, state=2))["target"])
        ack["status"] = "control_state_only"
        self.assertTrue(run()["recheck_before_retry"])
        item["state"] = 2
        self.assertFalse(run()["recheck_before_retry"])
        self.assertEqual(writes, [(10, 2)] * 5)
        self.direct.assert_not_called()
        self.act.assert_not_called()

    def test_unknown_step_requires_a_changed_control_and_an_independent_model(self):
        self.scoped(direct=True)
        api = self.enterContext(module.NativeControls())
        self.enterContext(patch.object(module, "_candidate_handles", return_value=[42]))
        probe = self.lib.ad_gs_surface_v1
        item = dict(window=9, pid=120, app="Demo.exe", hwnd=42, name="Rule", id=109,
                    kind="manual", state=0, instance="one")
        token = module._public_target(item)["target"]
        ack = dict(hwnd=42, op=12, line=0, state=2, status="notification_verified")
        writes = []

        def reply(*args):
            if args[-2] is not None:
                writes.append((args[5], args[6]))
                self.assertEqual(json.loads(args[-2]), item)
                return self.reply("gs_surface", ack)(*args)
            return self.reply("gs_surface", item)(*args)
        probe.side_effect = reply

        def step(**kw):
            return api.surface("w-9", "Demo.exe", "advance", token, name="Rule", expected_pid=120, apply=True, **kw)

        self.assertFalse(step()["recheck_before_retry"])
        self.assertFalse(step(read_model=lambda: "checked")["recheck_before_retry"])
        self.assertFalse(step(read_model=lambda: "unchecked", state="mixed")["recheck_before_retry"])
        self.assertEqual(writes, [])
        for state, model in ((0, "unchecked"), (1, "mixed"), (2, "checked"), (3, "checked"), (True, "checked")):
            ack["state"] = state
            out = step(read_model=iter(["unchecked", model]).__next__)
            self.assertTrue(out["recheck_before_retry"])
            self.assertNotIn("model_verified", out)
            self.assertNotIn("next_target", out)
        ack["state"] = 2
        result = step(read_model=iter(["unchecked", "mixed"]).__next__)
        self.assertTrue(result["model_verified"])
        self.assertEqual((result["previous_state"], result["observed_state"]), ("unchecked", "mixed"))
        self.assertEqual(result["next_target"], module._public_target(dict(item, state=2))["target"])
        self.assertEqual(writes, [(12, 0)] * 6)
        self.act.assert_not_called()

    def raster_failure(self, operation, disposition, *, preflight=False, no_evidence=False):
        """Use the real _read boundary. One DLL error code can mean two different outcomes."""
        self.scoped(direct=True)
        api = self.enterContext(module.NativeControls())
        canvas = ("w-9", "Demo.exe", 55)
        live = dict(window=9, pid=120, hwnd=55, app="Demo.exe", kind="raster",
                    frame="a"*16, size=[320,240], point=[80,64], end=[80,64])
        token = module._public_target(live)["target"]
        # Supply just the read-side match. Keep the write, ABI copy and error handling intact.
        match = "_selection" if operation==15 else "_raster" if operation==14 else "_find_sample"
        if not preflight:
            self.enterContext(patch.object(api, match, return_value=live))
        trace = []

        def read_error(out):
            trace.append("copy")
            state = C.cast(out, C.POINTER(module._Delivery)).contents
            state.delivery, state.retry = disposition
            return -1 if no_evidence else 0

        def reply(*args):
            trace.append(args[5])
            return self.reply("gs_surface", {}, rc=-14)(*args)

        self.lib.ad_last_error_delivery_semantics.side_effect = read_error
        self.lib.ad_gs_surface_v1.side_effect = reply
        self.lib.ad_free_string.side_effect = lambda _: trace.append("free")
        opts = dict(expected_pid=120, apply=True)
        if operation==15:
            result = api.raster_select(*canvas, "b"*16, "c"*16, token, release_only=True, **opts)
        elif operation==14:
            result = api.raster_scroll(*canvas, "down", token, **opts)
        else:
            result = api.raster_gesture(*canvas, "b"*16, token, background_safe=True, **opts)
        self.assertEqual(trace, [0 if preflight else operation, "copy", "free"])
        self.assertEqual(result["results"], [] if preflight else ["unknown"])
        self.assertEqual(result["recheck_before_retry"], not preflight)
        self.assertIn("POLICY_DENIED", result["error"])
        self.assertNotIn("retry_safe", result)
        self.act.assert_not_called()
        return result

    def test_raster_refusal_preserves_native_veto_without_authorizing_retry(self):
        result = self.raster_failure(16, (1,1))
        self.assertEqual(result.get("native_delivery"), "not_delivered")

    def test_raster_delivered_without_effect_retains_the_native_observation(self):
        result = self.raster_failure(16, (3,2))
        self.assertEqual(result.get("native_delivery"), "delivered_unverified")

    def test_raster_release_keeps_delivery_evidence(self):
        result = self.raster_failure(15, (3,2))
        self.assertEqual(result.get("native_delivery"), "delivered_unverified")

    def test_raster_scroll_keeps_uncertainty(self):
        result = self.raster_failure(14, (2,2))
        self.assertEqual(result.get("native_delivery"), "delivery_uncertain")

    def test_raster_missing_disposition_cannot_report_non_delivery(self):
        result = self.raster_failure(16, (1,1), no_evidence=True)
        self.assertEqual(result.get("native_delivery"), "unknown")

    def test_raster_contradictory_disposition_cannot_report_non_delivery(self):
        result = self.raster_failure(16, (1,2))
        self.assertEqual(result.get("native_delivery"), "unknown")

    def test_raster_preflight_failure_is_not_an_action_receipt(self):
        result = self.raster_failure(14, (3,2), preflight=True)
        self.assertNotIn("native_delivery", result)

    def test_single_observation_and_scoped_gestures(self):
        self.scoped(direct=True)
        api = self.enterContext(module.NativeControls())
        probe = self.lib.ad_gs_surface_v1
        canvas = ("w-9", "Demo.exe", 55)
        view = dict(window=9, pid=120, hwnd=55, app="Demo.exe", parent=9, kind="raster",
                    frame="a" * 16, size=[320, 240], rect=[0, 0, 320, 240])
        calls = []
        region = [40, 24, 80, 80]
        point = [80, 64]
        key = "b" * 16

        def reply(*args):
            op, mode, payload = args[5:8]
            query = json.loads(payload)
            if op:
                self.assertEqual(mode, 0)
                calls.append(op)
                ack = dict(hwnd=55, op=op, line=0, point=point, end=query["end"],
                           status="local_change" if op == 16 else "translation_verified")
                if len(calls) == 3:
                    ack["end"] = [1, 1]
                return self.reply("gs_surface", ack)(*args)
            if mode == 4:
                self.assertEqual(query, {"region": [30, 45, 64, 64]})
                return self.reply("gs_surface", dict(view, sample=key))(*args)
            self.assertEqual(mode, 5)
            self.assertEqual(query["sample"], key)
            end = [p+d for p, d in zip(point, query["delta"])]
            item = dict(view, gesture=query, point=point, region=region, end=end)
            return self.reply("gs_surface", item)(*args)
        probe.side_effect = reply
        for bad in ([True, 1, 32, 32], [0, 0, 31, 40], [-1, 1, 60, 40], [0, 0, 40, 193]):
            with self.assertRaises(ValueError):
                api.raster_sample(*canvas, bad, expected_pid=120)
        probe.assert_not_called()
        sample = api.raster_sample(*canvas, [30, 45, 64, 64], expected_pid=120)
        self.assertEqual(sample, key)
        for delta in ((0, 0), (7, 1), (513, 0), (True, 90), (1,), (-41, 8), (0, 137)):
            with self.assertRaises(ValueError):
                api.raster_find(*canvas, sample, expected_pid=120, drag_by=delta)
        loc = api.raster_find(*canvas, sample, expected_pid=120)
        self.assertEqual(loc["point"], loc["end"])
        self.assertNotIn("gesture", loc)
        move = (12, 17)
        drag = api.raster_find(*canvas, sample, expected_pid=120, drag_by=move)
        self.assertEqual(drag["end"], [92, 81])

        def act(t=loc, delta=None, safe=True, apply=True, token=sample):
            return api.raster_gesture(*canvas, token, t["target"], expected_pid=120,
                                      drag_by=delta, background_safe=safe, apply=apply)

        self.assertEqual(act(apply=False)["results"], ["planned"])
        for bad in (act(safe=False), act(safe=1), act(apply=1), act(token="c"*16),
                    act(delta=move), act(drag), act(drag, (11, 17))):
            self.assertFalse(bad["recheck_before_retry"])
        view["frame"] = "e" * 16
        self.assertFalse(act()["recheck_before_retry"])
        view["frame"] = "a" * 16
        region[2] = 100
        self.assertFalse(act()["recheck_before_retry"])
        region[2] = 80
        self.assertFalse(calls)
        self.dpi.side_effect = ValueError("unverified canvas DPI")
        self.assertFalse(act()["recheck_before_retry"])
        self.assertFalse(act(drag, move)["recheck_before_retry"])
        self.assertFalse(calls)
        self.dpi.side_effect = None
        self.assertEqual(act()["results"], ["local_change"])
        self.assertEqual(act(drag, move)["results"], ["translation_verified"])
        unknown = act(drag, move)
        self.assertEqual(unknown["results"], ["unknown"])
        self.assertEqual(unknown["native_delivery"], "unknown")
        self.assertTrue(unknown["recheck_before_retry"])
        self.assertEqual(calls, [16, 17, 17])
        self.act.assert_not_called()

    def test_selection_binds_the_appearance_location_and_foreground_safe_route(self):
        self.scoped(direct=True)
        api = self.enterContext(module.NativeControls())
        probe = self.lib.ad_gs_surface_v1
        canvas = ("w-9", "Demo.exe", 55)
        view = dict(window=9, pid=120, hwnd=55, app="Demo.exe", parent=9, kind="raster",
                    frame="a" * 16, size=[320, 240], rect=[0, 0, 320, 240])
        point = [80, 64]
        calls = []
        ack = dict(hwnd=55, op=15, line=0, point=point, status="patch_verified")

        def reply(*args):
            op, mode, payload = args[5:8]
            query = json.loads(payload)
            if op:
                self.assertEqual((op, mode), (15, 0))
                self.assertEqual(query, dict(view, pair=dict(before="b" * 16, after="c" * 16), point=point))
                calls.append(op)
                return self.reply("gs_surface", ack)(*args)
            if mode == 2:
                return self.reply("gs_surface", dict(view, mark="b" * 16 if query["region"][0] == 1 else "c" * 16))(*args)
            self.assertEqual(mode, 3)
            return self.reply("gs_surface", dict(view, pair=query, point=point))(*args)
        probe.side_effect = reply
        for region in ([True, 1, 50, 50], [1, 2, 23, 50], [1, 2, 50, 193], [-1, 2, 50, 50], [1, 2, 3]):
            with self.assertRaises(ValueError):
                api.raster_mark(*canvas, region, expected_pid=120)
        probe.assert_not_called()
        a, b = [api.raster_mark(*canvas, (x, 32, 64, 64), expected_pid=120) for x in (1, 2)]
        loc = api.raster_locate(*canvas, a, b, expected_pid=120)
        self.assertEqual(loc["point"], point)
        self.assertNotIn("pair", loc)

        def request(before=a, after=b, release=True, apply=True):
            return api.raster_select(*canvas, before, after, loc["target"], expected_pid=120,
                                     release_only=release, apply=apply)
        self.assertEqual(request(apply=False)["results"], ["planned"])
        for bad in (request(release=False), request(release=1), request(apply=1),
                    request(a, a), request(b, a), request(after="d" * 16)):
            self.assertFalse(bad["recheck_before_retry"])
        view["frame"] = "d" * 16
        self.assertFalse(request()["recheck_before_retry"])
        view["frame"] = "a" * 16
        point[0] += 1
        self.assertFalse(request()["recheck_before_retry"])
        point[0] -= 1
        self.assertFalse(calls)
        self.dpi.side_effect = ValueError("unverified canvas DPI")
        self.assertFalse(request()["recheck_before_retry"])
        self.assertFalse(calls)
        self.dpi.side_effect = None
        self.assertEqual(request()["results"], ["patch_verified"])
        ack["point"] = [103, 28]
        mismatch = request()
        self.assertEqual(mismatch["results"], ["unknown"])
        self.assertEqual(mismatch["native_delivery"], "unknown")
        self.assertTrue(mismatch["recheck_before_retry"])
        self.assertEqual(calls, [15, 15])
        self.act.assert_not_called()

    def test_visual_scroll_is_explicit_fresh_and_direction_checked(self):
        self.scoped(direct=True)
        api = self.enterContext(module.NativeControls())
        probe = self.lib.ad_gs_surface_v1
        view = dict(window=9, pid=120, hwnd=55, app="Demo.exe", parent=9, kind="raster",
                    frame="aa" * 8, size=[320, 240], rect=[0, 0, 320, 240])
        self.direct.side_effect = self.reply("snapshot", self.snap)
        with patch.object(module, "_candidate_handles", return_value=[dict(hwnd=55)]):
            self.assertEqual(api.raster_candidates("w-9", "Demo.exe", expected_pid=120), [dict(hwnd=55)])
        probe.assert_not_called()
        writes = []
        ack = dict(hwnd=55, op=14, line=0, shift=17, status="shift_verified")

        def reply(*args):
            if args[-2] is not None:
                self.assertEqual(json.loads(args[-2]), view)
                writes.append((args[5], args[6]))
                return self.reply("gs_surface", ack)(*args)
            self.assertEqual(args[5:7], (0, 1))
            return self.reply("gs_surface", view)(*args)
        probe.side_effect = reply
        public = api.raster_target("w-9", "Demo.exe", 55, expected_pid=120)
        self.assertNotIn("frame", public)

        def scroll(child=55, direction="down", apply=True):
            return api.raster_scroll("w-9", "Demo.exe", child, direction, public["target"],
                                     expected_pid=120, apply=apply)

        self.assertEqual(scroll(apply=False), {"apply": False, "results": ["planned"]})
        for child in (9, 0, True, 1 << 32, 56):
            self.assertFalse(scroll(child)["recheck_before_retry"])
        self.assertFalse(scroll(direction="click")["recheck_before_retry"])
        for field, value in (("frame", "bb" * 8), ("parent", 7), ("kind", "button"), ("size", [350, 240])):
            old = view[field]
            view[field] = value
            self.assertFalse(scroll()["recheck_before_retry"])
            view[field] = old
        self.assertEqual(writes, [])
        for delta in (0, True, -10, 78):
            ack["shift"] = delta
            self.assertTrue(scroll()["recheck_before_retry"])
        ack["shift"] = 20
        self.assertEqual(scroll(), dict(apply=True, results=["shift_verified"], shift_pixels=20))
        self.assertEqual(writes, [(14, 0)] * 5)
        self.act.assert_not_called()

    def test_caret_accepts_only_bounded_scintilla_points(self):
        self.scoped(direct=True)
        api = self.enterContext(module.NativeControls())
        self.enterContext(patch.object(module, "_candidate_handles", return_value=[55]))
        probe = self.lib.ad_gs_surface_v1
        item = dict(window=9, pid=120, app="Demo.exe", hwnd=55, parent=9, kind="scintilla", document="doc")
        writes = []

        def reply(*args):
            out = item
            if args[-2] is not None:
                writes.append((args[5], args[6]))
                out = dict(hwnd=55, status="state_verified", op=11, line=(8 << 16) | 2)
            return self.reply("gs_surface", out)(*args)

        probe.side_effect = reply

        def attempt(point, **kw):
            return api.surface("w-9", "Demo.exe", "caret", module._public_target(item)["target"],
                               expected_pid=120, point=point, apply=True, **kw)

        for bad in (None, [1], [-1, 0], (0, 32768), [False, 1], "12", [1, 2, 3]):
            self.assertFalse(attempt(bad)["recheck_before_retry"])
        self.assertFalse(attempt((2, 8), line=1)["recheck_before_retry"])
        self.assertEqual(attempt((2, 8))["results"], ["state_verified"])
        for kind in ("vertical", "button", "manual", "pixels"):
            item["kind"] = kind
            self.assertFalse(attempt((2, 8))["recheck_before_retry"])
        self.assertEqual(writes, [(11, (8 << 16) | 2)])
        self.act.assert_not_called()

    def test_twins_require_snapshot_and_explicit_identity(self):
        self.scoped(direct=True)
        api = self.enterContext(module.NativeControls())
        self.enterContext(patch.object(module, "_candidate_handles", return_value=[31, 32]))
        self.direct.side_effect = self.reply("snapshot", self.snap)
        hit = dict(role="button", name="Same", native_id=dict(kind="automation_id", value="107"),
                   available_actions=["Click"])
        self.snap["tree"] = {"children": [hit, dict(hit, states=["disabled"])]}
        probe = self.lib.ad_gs_surface_v1

        def reply(*args):
            child = args[3]
            out = dict(window=9, pid=120, app="Demo.exe", hwnd=child, kind="button",
                       name="Same", id=107, parent=9, rect=[0, child, 5, child+1])
            if args[-2] is not None:
                out = dict(hwnd=child, status="verify_effect", op=1, line=0)
            return self.reply("gs_surface", out)(*args)
        probe.side_effect = reply
        self.assertEqual(api.targets("w-9", "Demo.exe", expected_pid=120), [])
        self.snap["tree"]["children"][1] = hit.copy()
        a, b = api.targets("w-9", "Demo.exe", expected_pid=120)
        self.assertNotEqual(a["target"], b["target"])
        out = api.surface("w-9", "Demo.exe", "click", b["target"], expected_pid=120, name="Other", apply=True)
        self.assertFalse(out["recheck_before_retry"])
        out = api.surface("w-9", "Demo.exe", "click", b["target"], expected_pid=120, name="Same", apply=True)
        self.assertEqual(out, {"apply": True, "results": ["verify_effect"]})
        self.assertEqual([c.args[3] for c in probe.call_args_list if c.args[-2] is not None], [32])

    def test_manual_mixed_claim_stops_at_control_state(self):
        reply = checked()
        reply.update(action="toggle", steps=[dict(label="Win32.ManualMixedControlOnly")])
        reply["post_state"]["states"] = ["indeterminate"]
        self.assertEqual(controls.outcome("mixed", reply), "control_state_only")
        reply["post_state"]["states"] = ["checked"]
        with self.assertRaises(ValueError):
            controls.outcome("mixed", reply)

    def test_bundled_action_binds_ref_window_and_pid_without_fallback(self):
        self.scoped(direct=True)
        api = self.enterContext(module.NativeControls())
        scoped = self.lib.ad_gs_execute_control_v1
        self.assertIs(api._control, scoped)
        self.owners[8] = 120
        for hwnd, verb in ((9, "click"), (8, "check"), (9, "uncheck")):
            sid = "s" + str(self.direct.call_count + 1)
            ref = f"@{sid}:e1"
            target = (button(ref=ref) if verb == "click" else
                      dict(self.snap["tree"]["children"][1], ref_id=ref))
            self.direct.side_effect = self.reply("snapshot", dict(
                self.snap, window={"id": f"w-{hwnd}"}, snapshot_id=sid, tree=target))
            scoped.side_effect = self.reply("execute_by_ref", {}, rc=2)
            result = api.single(f"w-{hwnd}", "Demo.exe", verb, target["name"], apply=True, expected_pid=120)
            self.assertTrue(result["recheck_before_retry"])
            self.assertEqual(result["results"], ["unknown"])
            args = scoped.call_args.args
            self.assertEqual(args[:2], (1234, ref.encode()))
            self.assertEqual(C.cast(args[2], C.POINTER(module._Action)).contents.kind, module.KINDS[verb])
            self.assertEqual(args[3:5], (hwnd, 120))
        self.assertEqual(scoped.call_count, 3)
        self.assertEqual(self.lib.ad_free_string.call_count, 6)
        self.guard.assert_not_called()
        self.act.assert_not_called()
        self.cli.assert_not_called()

    def test_mixed_requires_bundled_state_confirmation_and_never_falls_back(self):
        other = self.scoped(direct=True)
        api = self.enterContext(module.NativeControls())
        tri = self.snap["tree"]["children"][1]
        tri["states"] = ["indeterminate"]
        self.direct.side_effect = self.reply("snapshot", self.snap)
        special = self.lib.ad_gs_set_mixed_v1
        normal = self.lib.ad_gs_execute_control_v1

        def request(client, verb, apply=True):
            return client.single("w-9", "Demo.exe", verb, "Sound", apply=apply, expected_pid=120)

        self.assertFalse(request(other, "mixed")["recheck_before_retry"])
        self.assertFalse(request(other, "check")["recheck_before_retry"])
        self.assertEqual(request(api, "mixed", False)["results"], ["planned"])
        special.assert_not_called()
        normal.side_effect = self.reply("execute_by_ref", checked())
        self.assertEqual(request(api, "check")["results"], ["state_verified"])
        tri["states"] = ["checked"]
        reply = checked()
        reply["action"] = "toggle"
        for states in ([], ["checked"], ["checked", "mixed"], ["indeterminate"]):
            reply["post_state"]["states"] = states
            special.side_effect = self.reply("execute_by_ref", reply)
            out = request(api, "mixed")
            if states == ["indeterminate"]:
                self.assertEqual(out["results"], ["state_verified"])
            else:
                self.assertTrue(out["recheck_before_retry"])
                self.assertIn("unconfirmed", out["error"])
        self.assertEqual(special.call_count, 4)
        self.assertEqual(special.call_args.args[:4], (1234, b"@s1:e3", 9, 120))
        normal.assert_called_once()
        self.act.assert_not_called()
        self.cli.assert_not_called()

    def test_bundled_preview_and_pid_change_never_dispatch(self):
        self.scoped(direct=True)
        api = self.enterContext(module.NativeControls())
        self.direct.side_effect = self.reply("snapshot", self.snap)
        self.assertEqual(api.single("w-9", "Demo.exe", "click", "Run", expected_pid=120),
                         {"apply": False, "results": ["planned"]})

        def changed(*args):
            self.owners[9] = 121
            return self.reply("snapshot", self.snap)(*args)

        self.direct.side_effect = changed
        error = api.single("w-9", "Demo.exe", "click", "Run", apply=True, expected_pid=120)
        self.assertFalse(error["recheck_before_retry"])
        self.assertIn("process mismatch", error["error"])
        self.lib.ad_gs_execute_control_v1.assert_not_called()
        self.act.assert_not_called()
        self.cli.assert_not_called()

    def test_bundle_missing_tampered_and_incompatible_stop_before_load(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(module.sys, "platform", "win32"), \
                patch.object(module.sysconfig, "get_platform", return_value="win-amd64") as platform, \
                patch.object(module, "_load", self.real_load), patch.object(C, "CDLL") as load, \
                patch.object(subprocess, "run") as cli:
            path = Path(folder, "gs_agent_window.dll").resolve()
            with patch.object(module, "BUNDLED_DLL", path):
                with self.assertRaisesRegex(ValueError, "missing"), module.NativeControls():
                    self.fail("loaded a missing DLL")
                path.write_bytes(b"wrong bytes")
                with self.assertRaisesRegex(ValueError, "SHA-256"), module.NativeControls():
                    self.fail("loaded an untrusted DLL")
                platform.return_value = "win-arm64"
                with self.assertRaisesRegex(ValueError, "x64"), module.NativeControls():
                    self.fail("wrong architecture")
            load.assert_not_called()
            cli.assert_not_called()

    def test_window_list_filters_exact_app_and_frees_native_records(self):
        a, b = module._ExactWindow(), module._ExactWindow()
        for row, app in ((a, b"Demo.exe"), (b, b"OtherDemo.exe")):
            row.version, row.size = 2, C.sizeof(row)
            row.window.id, row.window.pid = b"w-9", 120
            row.window.app, row.window.title = app, b"Document"

        def fetch(handle, name, focused, out):
            C.cast(out, C.POINTER(C.c_void_p))[0] = 42
            return 0

        self.lib.ad_list_windows_exact.side_effect = fetch
        self.lib.ad_exact_window_list_count.return_value = 2
        self.lib.ad_exact_window_list_get.side_effect = lambda ptr, i: C.pointer([a, b][i])
        with module.NativeControls() as api:
            self.assertEqual(api.windows("Demo.exe"),
                             [dict(app="Demo.exe", window_id="w-9", pid=120, title="Document")])
            b.version = 0
            with self.assertRaisesRegex(ValueError, "incompatible"):
                api.windows("Demo.exe")
        self.assertEqual(self.lib.ad_exact_window_list_free.call_count, 2)
        self.act.assert_not_called()

    def test_control_listing_requires_matching_owner_and_hides_refs(self):
        api = self.scoped(direct=True)
        self.direct.side_effect = self.reply("snapshot", self.snap)
        result = api.controls("w-9", "Demo.exe", expected_pid=120)
        self.assertEqual([item["name"] for item in result], ["Run", "Sound"])
        self.assertTrue(all("ref_id" not in item for item in result))
        with self.assertRaisesRegex(ValueError, "process mismatch"):
            api.controls("w-9", "Demo.exe", expected_pid=121)
        self.assertEqual(self.direct.call_count, 1)
        self.act.assert_not_called()

    def test_script_default_is_preview_and_rejects_mixed_modes(self):
        args = ["--app", "Demo.exe", "--window-id", "w-9", "--pid", "120", "--action", "click", "Run"]
        with patch.object(module, "NativeControls") as factory, patch("builtins.print"):
            api = factory.return_value.__enter__.return_value
            api.single.return_value = {"results": ["planned"]}
            self.assertEqual(module.main(args), 0)
            factory.assert_called_once_with()
            api.single.assert_called_once_with("w-9", "Demo.exe", "click", "Run", expected_pid=120, apply=False)
            with patch.object(sys, "stderr"), self.assertRaises(SystemExit):
                module.main(["--self-test", "--apply"])
            self.assertEqual(factory.call_count, 1)

    def test_pinned_build_requires_explicit_trust_and_extension(self):
        make = module.NativeControls.from_window_build
        for invalid in (None, "", "a"*63, "z"*64, module.DLL_SHA256.upper()):
            with self.assertRaises(ValueError):
                make("test.dll", sha256=invalid)
        with tempfile.TemporaryDirectory() as folder, patch.object(module.sys, "platform", "win32"), \
                patch.object(C, "CDLL") as load:
            path = Path(folder, "candidate.dll").resolve()
            path.write_bytes(b"candidate")
            digest = hashlib.sha256(b"candidate").hexdigest()
            with patch.object(module, "_load", self.real_load):
                with self.assertRaises(ValueError), module.NativeControls(path):
                    self.fail("custom build accepted as official")
                with self.assertRaises(ValueError), make(path, sha256="d"*64):
                    self.fail("incorrect pin accepted")
                load.assert_not_called()
                del self.lib.ad_gs_snapshot_window_v1
                load.return_value = self.lib
                with self.assertRaises(AttributeError), make(path, sha256=digest.upper()):
                    self.fail("missing extension accepted")
                load.assert_called_once_with(str(path), winmode=0x800)
                self.lib.ad_adapter_create.assert_not_called()

    def test_direct_focus_risk_stops_before_click_or_toggle(self):
        api = self.scoped(direct=True)
        self.direct.side_effect = self.reply("snapshot", self.snap)
        self.guard.side_effect = ValueError("inactive native window may take focus")
        for verb, name in (("click", "Run"), ("check", "Sound"), ("uncheck", "Sound")):
            report = api.single("w-9", "Demo.exe", verb, name, expected_pid=120, apply=True)
            self.assertFalse(report["recheck_before_retry"])
            self.assertIn("focus", report["error"])
            self.assertEqual(report["results"], ["planned"])
        self.assertEqual(self.guard.call_count, 3)
        self.act.assert_not_called()
        self.cli.assert_not_called()

    def test_direct_window_same_pid_unique_refs_no_subprocess(self):
        api = self.scoped(direct=True)
        self.owners[8] = 120
        for hwnd in (9, 8, 9):
            sid = "s" + str(self.direct.call_count + 1)
            snap = dict(self.snap, window={"id": f"w-{hwnd}"}, snapshot_id=sid,
                        tree=button(ref=f"@{sid}:e1"))
            self.direct.side_effect = self.reply("snapshot", snap)
            result = api.single(f"w-{hwnd}", "Demo.exe", "click", "Run", expected_pid=120, apply=True)
            self.assertEqual(result, {"apply": True, "results": ["verify_effect"]})
            self.assertEqual(self.direct.call_args.args[:2], (1234, hwnd))
            self.assertEqual(self.act.call_args.args[:2], (1234, f"@{sid}:e1".encode()))
            self.assertEqual(self.act.call_args.args[3], 0)
        self.assertEqual(self.direct.call_count, 3)
        self.assertEqual(self.lib.ad_free_string.call_count, 6)
        self.observe.assert_not_called()
        self.cli.assert_not_called()

    def test_snapshot_veto_distinguishes_coverage_and_owner_before_dispatch(self):
        self.scoped(direct=True)
        api = self.enterContext(module.NativeControls())
        cases = [
            (dict(complete=False), "incomplete snapshot"),
            (dict(complete=False, truncated=True), "truncated"),
            (dict(complete=False, identity_unproven=True), "unproven"),
            (dict(identity_unproven=True), "unproven"),
            (dict(truncated=True), "truncated"),
            (dict(window={"id": "w-8"}), "window mismatch"),
            (dict(app="confidential.exe"), "app mismatch"),
        ]
        for change, reason in cases:
            with self.subTest(reason=reason, keys=list(change)):
                self.direct.side_effect = self.reply("snapshot", dict(self.snap, **change))
                out = api.single("w-9", "Demo.exe", "mixed", "Sound", expected_pid=120, apply=True)
                self.assertEqual(out["results"], [])
                self.assertIn(reason, out["error"])
                self.assertNotIn("confidential", out["error"])
                self.assertFalse(out["recheck_before_retry"])
        self.lib.ad_gs_set_mixed_v1.assert_not_called()
        self.assertEqual(self.direct.call_count, len(cases))

    def test_late_omitted_children_stop_single_and_discovery(self):
        self.scoped(direct=True)
        api = self.enterContext(module.NativeControls())
        for edge in (dict(subtree_truncated=True), dict(children_count=1),
                     dict(children_count=2, children=[button("Child")]),
                     dict(children_count=-1), dict(children_count=True), dict(children_count="1")):
            with self.subTest(edge=edge):
                snap = dict(self.snap, tree=dict(children=[self.snap["tree"], edge]))
                self.direct.side_effect = self.reply("snapshot", snap)
                out = api.single("w-9", "Demo.exe", "check", "Sound", expected_pid=120, apply=True)
                self.assertEqual(out["results"], [])
                self.assertFalse(out["recheck_before_retry"])
                with self.assertRaisesRegex(ValueError, "incomplete snapshot"):
                    api.controls("w-9", "Demo.exe", expected_pid=120)
                with self.assertRaisesRegex(ValueError, "incomplete snapshot"):
                    api.targets("w-9", "Demo.exe", expected_pid=120)
        self.lib.ad_gs_execute_control_v1.assert_not_called()
        self.lib.ad_gs_surface_v1.assert_not_called()

    def test_matching_child_count_still_allows_scoped_actions(self):
        self.scoped(direct=True)
        api = self.enterContext(module.NativeControls())
        self.snap["tree"]["children_count"] = 2
        self.snap["tree"]["children"][0]["children_count"] = 0
        self.direct.side_effect = self.reply("snapshot", self.snap)
        self.lib.ad_gs_execute_control_v1.side_effect = self.reply("execute_by_ref", checked())
        out = api.single("w-9", "Demo.exe", "check", "Sound", expected_pid=120, apply=True)
        self.assertEqual(out, dict(apply=True, results=["state_verified"]))
        self.direct.assert_called_once()
        self.lib.ad_gs_execute_control_v1.assert_called_once()

    def test_direct_rejects_stale_targets_and_ownership_changes(self):
        api = self.scoped(direct=True)
        for owner in (None, 130, True):
            result = api.single("w-9", "Demo.exe", "check", "Sound", expected_pid=owner, apply=True)
            self.assertFalse(result["recheck_before_retry"])
        self.direct.assert_not_called()
        for snap in (dict(self.snap, window={"id": "w-8"}), dict(self.snap, complete=False),
                     dict(self.snap, app="Other.exe"), dict(self.snap, snapshot_id="s2")):
            self.direct.side_effect = self.reply("snapshot", snap)
            result = api.single("w-9", "Demo.exe", "check", "Sound", expected_pid=120, apply=True)
            self.assertFalse(result["recheck_before_retry"])

        def close_during_snapshot(*args):
            del self.owners[9]
            return self.reply("snapshot", self.snap)(*args)

        self.direct.side_effect = close_during_snapshot
        result = api.single("w-9", "Demo.exe", "check", "Sound", expected_pid=120, apply=True)
        self.assertIn("window closed", result["error"])
        self.act.assert_not_called()
        self.cli.assert_not_called()
        self.observe.assert_not_called()

    def test_direct_preview_checkbox_and_uncertain_result_no_retry(self):
        api = self.scoped(direct=True)
        self.direct.side_effect = self.reply("snapshot", self.snap)
        def check(apply=False):
            return api.single("w-9", "Demo.exe", "check", "Sound", expected_pid=120, apply=apply)
        self.assertEqual(check(), {"apply": False, "results": ["planned"]})
        self.act.assert_not_called()
        self.act.side_effect = self.reply("execute_by_ref", checked())
        self.assertEqual(check(True)["results"], ["state_verified"])
        self.act.side_effect = self.reply("execute_by_ref", {}, rc=2)
        result = check(True)
        self.assertTrue(result["recheck_before_retry"])
        self.assertEqual(result["results"], ["unknown"])
        self.direct.side_effect = self.reply("snapshot", {}, raw=b"{")
        self.assertFalse(check(True)["recheck_before_retry"])
        self.assertEqual(self.direct.call_count, 4)
        self.assertEqual(self.act.call_count, 2)
        self.assertEqual(self.lib.ad_free_string.call_count, 6)
        self.cli.assert_not_called()
        self.observe.assert_not_called()

    def test_alternating_windows_only_use_fresh_scoped_refs(self):
        api = self.scoped()
        other = dict(self.snap, window={"id": "w-8"}, snapshot_id="s2", tree=button(ref="@s2:e6"))
        self.snapshots([self.snap, other, dict(self.snap, snapshot_id="s3", tree=button(ref="@s3:e7"))])
        for index, (window, owner, ref) in enumerate((
                ("w-9", 120, b"@s1:e1"), ("w-8", 130, b"@s2:e6"), ("w-9", 120, b"@s3:e7")), 1):
            result = api.single(window, "Demo.exe", "click", "Run", expected_pid=owner, apply=True)
            self.assertEqual(result, {"apply": True, "results": ["verify_effect"]})
            self.cli.assert_not_called()
            self.assertEqual(self.direct.call_args.args[:2], (1234, int(window[2:])))
            self.assertEqual(self.direct.call_count, index)
            self.assertEqual(self.act.call_count, index)
            self.assertEqual(self.act.call_args.args[:2], (1234, ref))
            self.assertEqual(self.act.call_args.args[3], module.HEADLESS)
        self.observe.assert_not_called()

    def test_explicit_window_preview_and_checked_noop(self):
        api = self.scoped()
        result = api.single("w-9", "Demo.exe", "check", "Sound", expected_pid=120)
        self.assertEqual(result, {"apply": False, "results": ["planned"]})
        self.snap["tree"]["children"][1]["states"] = ["checked"]
        result = api.single("w-9", "Demo.exe", "check", "Sound", expected_pid=120, apply=True)
        self.assertEqual(result, {"apply": True, "results": ["observed_checked"]})
        self.assertEqual(self.direct.call_count, 2)
        self.observe.assert_not_called()
        self.act.assert_not_called()

    def test_window_owner_missing_changed_or_closed(self):
        api = self.scoped()
        for window, owner in (("w-9", None), ("w-9", True), ("w-9", 130), ("w-10", 120),
                              ("w-4294967305", 120)):
            result = api.single(window, "Demo.exe", "click", "Run", expected_pid=owner, apply=True)
            self.assertFalse(result["recheck_before_retry"])
        self.cli.assert_not_called()

        def reassign(*args):
            self.owners[9] = 130
            return self.reply("snapshot", self.snap)(*args)

        self.direct.side_effect = reassign
        result = api.single("w-9", "Demo.exe", "click", "Run", expected_pid=120, apply=True)
        self.assertIn("process mismatch", result["error"])
        self.direct.assert_called_once()
        self.cli.assert_not_called()
        self.observe.assert_not_called()
        self.act.assert_not_called()

    def test_scoped_snapshot_error_never_uses_app_lookup(self):
        api = self.scoped()
        failures = [TimeoutError("snapshot"), ValueError("snapshot failed"), None,
                    dict(self.snap, window={"id": "w-8"}), dict(self.snap, app="Other.exe"),
                    dict(self.snap, complete=False), dict(self.snap, tree=button(ref="@s2:e1"))]
        self.snapshots(failures)
        for _ in failures:
            result = api.single("w-9", "Demo.exe", "click", "Run", expected_pid=120, apply=True)
            self.assertFalse(result["recheck_before_retry"])
        self.assertEqual(self.direct.call_count, len(failures))
        self.observe.assert_not_called()
        self.act.assert_not_called()

    def test_changed_executable_and_namespace_abort(self):
        api = self.scoped()
        with patch.dict(os.environ, AGENT_DESKTOP_HOME="changed"):
            self.assertIn("namespace", api.single("w-9", "Demo.exe", "click", "Run", expected_pid=120)["error"])
        self.assertEqual(api.single("w-9", "Demo.exe", "click", "Run", expected_pid=120)["results"], ["planned"])
        pin = hashlib.sha256(b"test").hexdigest()
        self.assertEqual(module._verified(self.exe, pin, ".exe"), self.exe)
        with self.assertRaisesRegex(ValueError, "retired"):
            module.NativeControls("test.dll", window_exe=self.exe)
        self.exe.write_bytes(b"replaced")
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            module._verified(self.exe, pin, ".exe")
        with self.assertRaisesRegex(ValueError, "retired"):
            module.NativeControls("test.dll", window_exe=self.exe)
        self.direct.assert_called_once()
        self.cli.assert_not_called()
        self.observe.assert_not_called()
        self.act.assert_not_called()

    def test_no_redelivery_or_scope_downgrade(self):
        with self.panel as api:
            self.assertIn("window_exe", api.single("w-9", "Demo.exe", "click", "Run", expected_pid=120)["error"])
        api = self.scoped()
        self.act.side_effect = self.reply("execute_by_ref", {}, rc=2)
        result = api.single("w-9", "Demo.exe", "click", "Run", expected_pid=120, apply=True)
        self.assertTrue(result["recheck_before_retry"])
        self.assertEqual(result["results"], ["unknown"])
        self.direct.assert_called_once()
        self.cli.assert_not_called()
        self.observe.assert_not_called()
        self.act.assert_called_once()

    def test_release_pin_before_load(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(module.sys, "platform", "win32"), \
                patch.object(C, "CDLL") as load:
            dll = Path(directory, "test.dll").resolve()
            dll.write_bytes(b"untrusted")
            with self.assertRaises(ValueError):
                # Real files with an unexpected digest must not be executed.
                self.real_load(dll)
            load.assert_not_called()

    def test_bad_abi_never_creates_an_adapter(self):
        for rc, size in ((1, 96), (0, 64)):
            self.lib.ad_init.return_value = rc
            self.lib.ad_action_size.return_value = size
            with self.assertRaises(ValueError), self.panel:
                self.fail("incompatible ABI")
        self.lib.ad_adapter_create.assert_not_called()

    def test_open_preview_click_free_and_close(self):
        self.assertEqual(C.sizeof(module._Action), 96)
        with self.panel as api:
            self.assertEqual(api.single("w-9", "Demo.exe", "click", "Run"),
                             {"apply": False, "results": ["planned"]})
            self.act.assert_not_called()
            report = api.single("w-9", "Demo.exe", "click", "Run", apply=True)
            self.assertEqual(report, {"apply": True, "results": ["verify_effect"]})
            self.assertEqual(self.observe.call_count, 2)
            self.assertEqual(self.observe.call_args.args[:-1], (1234, b"Demo.exe", 0, 10, True, True))
            self.assertEqual(self.act.call_args.args[:2], (1234, b"@s1:e1"))
            self.assertEqual(self.act.call_args.args[3], 0)
            self.assertEqual(self.lib.ad_free_string.call_count, 3)
        self.lib.ad_adapter_destroy.assert_called_once_with(1234)
        self.assertFalse(api.single("w-9", "Demo.exe", "click", "Run", apply=True)["recheck_before_retry"])

    def test_checkbox_kinds_and_positive_noop(self):
        with self.panel as api:
            for cmd, value in (("check", 10), ("uncheck", 11)):
                data = checked()
                data["action"] = cmd
                if cmd == "uncheck":
                    data["post_state"].pop("states")
                self.act.side_effect = self.reply("execute_by_ref", data)
                self.assertEqual(api.single("w-9", "Demo.exe", cmd, "Sound", apply=True)["results"],
                                 ["state_verified"])
                action = C.cast(self.act.call_args.args[2], C.POINTER(module._Action)).contents
                self.assertEqual(action.kind, value)
                self.assertEqual(bytes(action)[4:], bytes(92))
                self.assertEqual(self.act.call_args.args[3], 0)
            self.snap["tree"]["children"][1]["states"] = ["checked"]
            self.assertEqual(api.single("w-9", "Demo.exe", "check", "Sound", apply=True)["results"],
                             ["observed_checked"])
            self.assertEqual(self.act.call_count, 2)

    def test_snapshot_must_match_even_when_app_matches(self):
        with self.panel as api:
            for update in ({"window": {"id": "w-8"}}, {"app": "Other.exe"}, {"complete": False},
                           {"tree": {"children": [button(), button(ref="@s1:e2")]}}):
                with patch.dict(self.snap, update):
                    result = api.single("w-9", "Demo.exe", "click", "Run", apply=True)
                    self.assertFalse(result["recheck_before_retry"])
        self.act.assert_not_called()

    def test_no_session_downgrade_or_wrong_thread_or_implicit_apply(self):
        with self.panel as api:
            for key in ("AGENT_DESKTOP_SESSION", "AGENT_DESKTOP_AGENT_ID", "AGENT_DESKTOP_TRACE"):
                with patch.dict(os.environ, {key: "scoped"}):
                    self.assertIn("error", api.single("w-9", "Demo.exe", "click", "Run", apply=True))
            with patch.object(threading, "current_thread", return_value=object()):
                self.assertIn("error", api.single("w-9", "Demo.exe", "click", "Run", apply=True))
            for app, flag in (("Demo.exe", "false"), ("Demo.exe\0", True), ("", True)):
                self.assertIn("error", api.single("w-9", app, "click", "Run", apply=flag))
        self.observe.assert_not_called()
        self.act.assert_not_called()

    def test_error_and_broken_json_free_output_and_never_replay(self):
        with patch.object(subprocess, "run") as cli, self.panel as api:
            for i, reply in enumerate((self.reply("execute_by_ref", {}, rc=2),
                                       self.reply("execute_by_ref", {}, raw=b"{"),
                                       self.reply("wrong", {})), 1):
                self.act.side_effect = reply
                result = api.single("w-9", "Demo.exe", "click", "Run", apply=True)
                self.assertTrue(result["recheck_before_retry"])
                self.assertEqual(result["results"], ["unknown"])
                self.assertEqual(self.act.call_count, i)
                self.assertEqual(self.lib.ad_free_string.call_count, 2*i)
            cli.assert_not_called()
        self.lib.ad_adapter_destroy.assert_called_once_with(1234)
