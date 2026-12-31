import ctypes as C
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch


SCRIPT = Path(__file__).parent / "skills/gs-agent-desktop/scripts/background_controls.py"
SPEC = importlib.util.spec_from_file_location("background_controls", SCRIPT)
shared = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(shared)
# Keep the old command/JSON transport tests outside the installed skill.
OLD = Path(__file__).parent / "tests/desktop/upstream_background.py"
LEGACY = importlib.util.spec_from_file_location("legacy_background", OLD)
controls = importlib.util.module_from_spec(LEGACY)
with patch.dict(sys.modules, background_controls=shared):
    LEGACY.loader.exec_module(controls)


def button(name="Run", ref="@s1:e1"):
    return dict(name=name, role="button", available_actions=["Click"], ref_id=ref)


def checked():
    return dict(action="check", disposition={"delivery": "delivered_verified"},
                post_state=dict(role="checkbox", states=["checked"], enabled=True, offscreen=False))


def entry(index, action, **fields):
    data = checked() if action == "check" else dict(
        action="click", disposition={"delivery": "delivered_unverified"})
    return dict(index=index, command=action, ok=True, execution="completed", data=data) | fields


class WindowActivity(unittest.TestCase):
    def setUp(self):
        self.thread = Mock(return_value=54)
        self.child = Mock(return_value=19)
        self.info = Mock()
        self.enterContext(patch.object(shared, "_window_queries",
                                       return_value=(self.thread, self.child, self.info)))

    def test_native_child_rechecks_active_window_on_every_request(self):
        active = iter([7, None, 8])

        def read(tid, out):
            state = C.cast(out, C.POINTER(shared._GuiThreadInfo)).contents
            self.assertEqual(state.size, C.sizeof(shared._GuiThreadInfo))
            self.assertEqual(tid, 54)
            state.active = next(active)
            return 1

        self.info.side_effect = read
        controls.check_background_window("w-7")
        self.child.assert_called_once_with(7, 5)
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, "focus"):
                controls.check_background_window("w-7")

    def test_no_native_children_and_unavailable_thread(self):
        self.child.return_value = None
        controls.check_background_window("w-7")
        self.info.assert_not_called()
        self.child.return_value = 19
        self.info.return_value = 0
        with self.assertRaisesRegex(ValueError, "cannot check"):
            controls.check_background_window("w-7")
        self.thread.return_value = 0
        with self.assertRaisesRegex(ValueError, "closed"):
            controls.check_background_window("w-7")
        with self.assertRaisesRegex(ValueError, "invalid"):
            controls.check_background_window("w-4294967303")


class BackgroundControls(unittest.TestCase):
    def setUp(self):
        self.guard = self.enterContext(patch.object(controls, "check_background_window"))
        self.box = dict(name="Sound", role="checkbox", available_actions=["Toggle"], ref_id="@s1:e3")
        self.nodes = [button(), button("Run copy", "@s1:e2"), self.box]
        self.snap = dict(complete=True, window={"id": "w-7"}, app="Probe.exe", snapshot_id="s1",
                         tree={"children": self.nodes})
        self.batch = dict(total_entries=2, completed_entries=2, not_started_entries=0,
                          results=[entry(0, "click"), entry(1, "check")])
        self.ops = [("click", "Run"), ("check", "Sound")]

    def invoke(self, actions=None, *, apply=True, independent=True, response=None):
        argv = ["gs", "--exe", "C:/tool.exe", "--window-id", "w-7", "--app", "Probe.exe"]
        for cmd, label in actions or self.ops:
            argv.extend(["--action", cmd, label])
        if independent:
            argv.append("--independent")
        if apply:
            argv.append("--apply")
        output = io.StringIO()
        with patch.object(sys, "argv", argv), patch.object(sys, "stdout", output), \
                patch.object(Path, "is_absolute", return_value=True), \
                patch.object(Path, "is_file", return_value=True), \
                patch.object(controls, "run", side_effect=[self.snap, response or self.batch]) as run:
            code = controls.main()
        report = json.loads(output.getvalue())
        self.assertEqual(code, 2 if "error" in report else 0)
        return report, [call.args[1:] for call in run.call_args_list]

    def call_api(self, run, actions=None, **flags):
        with patch.object(Path, "is_absolute", return_value=True), \
                patch.object(Path, "is_file", return_value=True), patch.object(controls, "run", run):
            return controls.perform("C:/tool.exe", "w-7", "Probe.exe",
                                    self.ops if actions is None else actions, **flags)

    def test_focus_risk_blocks_whole_batch_before_dispatch(self):
        self.guard.side_effect = ValueError("inactive native window may take focus")
        self.invoke(apply=False)
        self.guard.assert_not_called()
        report, calls = self.invoke()
        self.guard.assert_called_once_with("w-7")
        self.assertFalse(report["recheck_before_retry"])
        self.assertIn("focus", report["error"])
        self.assertEqual(report["results"], ["planned", "planned"])
        self.assertEqual([c[0] for c in calls], ["snapshot"])

    def test_import_defaults_to_preview_and_matches_cli(self):
        run = Mock(side_effect=[self.snap, self.snap, self.batch])
        dry = self.call_api(run, independent=True)
        self.assertEqual(dry, self.invoke(apply=False)[0])
        self.assertEqual(run.call_count, 1)
        self.assertEqual(self.call_api(run, apply=True, independent=True), self.invoke()[0])
        self.assertEqual(run.call_count, 3)

    def test_import_rejects_truthy_strings_and_malformed_arguments(self):
        run = Mock()
        for flags in ({"apply": "false", "independent": True},
                      {"apply": True, "independent": "no"}, {"apply": 1, "independent": True},
                      {"apply": True}):
            self.assertFalse(self.call_api(run, **flags)["recheck_before_retry"])
        for invalid in ("click", [], ["Run"], [{"click": "Run"}], [("click", 2)], self.ops * 5):
            self.assertFalse(self.call_api(run, invalid, apply=True, independent=True)["recheck_before_retry"])
        run.assert_not_called()

    def test_import_never_reuses_a_ref_across_calls(self):
        fresh = dict(self.snap, snapshot_id="s2", tree={"children": [button(ref="@s2:e7")]})
        data = entry(0, "click")["data"]
        run = Mock(side_effect=[self.snap, data, fresh, data, dict(fresh, app="Other.exe")])
        for ref in ("@s1:e1", "@s2:e7"):
            self.assertEqual(self.call_api(run, self.ops[:1], apply=True)["results"], ["verify_effect"])
            self.assertEqual(run.call_args.args[1:], ("click", ref))
        report = self.call_api(run, self.ops[:1], apply=True)
        self.assertFalse(report["recheck_before_retry"])
        self.assertEqual([c.args[1] for c in run.call_args_list],
                         ["snapshot", "click", "snapshot", "click", "snapshot"])

    def test_import_does_not_reuse_checked_state_or_failed_results(self):
        now_checked = dict(self.snap, tree={"children": [dict(self.box, states=["checked"])]})
        run = Mock(side_effect=[now_checked, self.snap, subprocess.TimeoutExpired("check", 15),
                                self.snap, checked()])
        first = self.call_api(run, self.ops[1:], apply=True)
        failed = self.call_api(run, self.ops[1:], apply=True)
        self.assertEqual(first["results"], ["observed_checked"])
        self.assertEqual(failed["results"], ["unknown"])
        self.assertTrue(failed["recheck_before_retry"])
        self.assertEqual(run.call_count, 3)
        # A later caller makes a new decision, after checking the application independently.
        final = self.call_api(run, self.ops[1:], apply=True)
        self.assertEqual(final["results"], ["state_verified"])
        self.assertEqual(failed["results"], ["unknown"])

    def test_last_duplicate_in_nested_tree_blocks_entire_group(self):
        self.nodes.extend([button("Other", "@s1:e8"), {"children": [button("Run", "@s1:e9")]}])
        run = Mock(return_value=self.snap)
        report = self.call_api(run, apply=True, independent=True)
        self.assertIn("ambiguous", report["error"])
        self.assertEqual(run.call_count, 1)

    def test_caller_cannot_change_the_action_list_during_observation(self):
        ops = [["click", "Run"]]

        def respond(exe, command, *args):
            if command == "snapshot":
                ops[0][1] = "Run copy"
                return self.snap
            self.assertEqual((command, *args), ("click", "@s1:e1"))
            return entry(0, "click")["data"]

        self.assertEqual(self.call_api(respond, ops, apply=True)["results"], ["verify_effect"])

    def test_native_process_keeps_pipes_and_headless_arguments(self):
        # Simulate the Windows flag on every test host.
        with patch.object(subprocess, "DETACHED_PROCESS", 8, create=True), \
                patch.object(subprocess, "run") as launch:
            for command, args in (("snapshot", ("--window-id", "w-7", "-i", "--compact")),
                                  ("click", ("@s1:e1",)), ("check", ("@s1:e3",)),
                                  ("uncheck", ("@s1:e3",)), ("batch", ("--stop-on-error", "[]"))):
                payload = {"command": command, "ok": True, "data": {"name": "选择"}}
                launch.return_value = subprocess.CompletedProcess(
                    [], 0, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                self.assertEqual(controls.run("tool.exe", command, *args), payload["data"])
                launch.assert_called_with(
                    ["tool.exe", command, *args], stdin=subprocess.DEVNULL, capture_output=True,
                    timeout=70 if command == "batch" else 15, creationflags=8)

    def test_failed_native_launch_and_uncertain_output_are_not_replayed(self):
        for failure in (OSError("cannot start"), subprocess.TimeoutExpired("click", 15),
                        subprocess.CompletedProcess([], 0, b"not json")):
            snapshot = json.dumps(dict(command="snapshot", ok=True, data=self.snap)).encode()
            with patch.object(Path, "is_absolute", return_value=True), \
                    patch.object(Path, "is_file", return_value=True), \
                    patch.object(subprocess, "run", side_effect=[
                        subprocess.CompletedProcess([], 0, snapshot), failure]) as launch:
                report = controls.perform("tool.exe", "w-7", "Probe.exe", self.ops[:1], apply=True)
                self.assertTrue(report["recheck_before_retry"])
                self.assertEqual(report["results"], ["unknown"])
                self.assertEqual([call.args[0][1] for call in launch.call_args_list], ["snapshot", "click"])

    def test_default_only_observes(self):
        report, calls = self.invoke(apply=False)
        self.assertEqual(calls, [("snapshot", "--window-id", "w-7", "-i", "--compact")])
        self.assertEqual(report["results"], ["planned", "planned"])

    def test_one_snapshot_one_headless_batch_and_no_blind_click_success(self):
        report, calls = self.invoke()
        self.assertEqual(report["results"], ["verify_effect", "state_verified"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1][:-1], ("batch", "--stop-on-error"))
        self.assertEqual(json.loads(calls[1][-1]), [
            {"command": "click", "args": {"ref_id": "@s1:e1"}},
            {"command": "check", "args": {"ref_id": "@s1:e3"}}])

    def test_unsupported_or_dependent_requests_cannot_dispatch(self):
        for ops, flag in [(self.ops, False), ([("toggle", "Sound")], True),
                          ([("check", " ")], True), (self.ops * 5, True)]:
            report, calls = self.invoke(ops, independent=flag)
            self.assertFalse(report["recheck_before_retry"])
            self.assertEqual(calls, [])

    def test_snapshot_scope_and_completeness(self):
        for key, value in (("window", {"id": "w-70"}), ("app", "Other.exe"), ("complete", False)):
            with patch.dict(self.snap, {key: value}):
                report, calls = self.invoke()
                self.assertFalse(report["recheck_before_retry"])
                self.assertEqual(len(calls), 1)

    def test_second_target_preflight_before_first_click(self):
        for change in ({"name": "Sound copy"}, {"role": "button"}, {"available_actions": []},
                       {"ref_id": "@s2:e3"}, {"ref_id": "@s1:e1"}, {"states": ["disabled"]},
                       {"states": ["offscreen"]}, {"states": ["checked", "mixed"]}):
            with patch.dict(self.box, change):
                report, calls = self.invoke()
                self.assertFalse(report["recheck_before_retry"])
                self.assertEqual(len(calls), 1)
        self.nodes.append(self.box.copy())
        self.assertEqual(len(self.invoke()[1]), 1)

    def test_observed_checked_elides_only_that_write(self):
        self.box["states"] = ["checked"]
        report, calls = self.invoke(response=entry(0, "click")["data"])
        self.assertEqual(calls[1:], [("click", "@s1:e1")])
        self.assertEqual(report["results"], ["verify_effect", "observed_checked"])
        self.assertEqual(len(self.invoke(self.ops[1:])[1]), 1)

    def test_absent_states_do_not_skip_uncheck_and_native_noop_needs_proof(self):
        data = checked()
        data["post_state"].pop("states")
        data.update(action="uncheck", disposition={"delivery": "not_delivered"})
        args = [("uncheck", "Sound")]
        self.assertTrue(self.invoke(args, response=data)[0]["recheck_before_retry"])
        data["steps"] = [dict(label="AlreadyInState", verified=True, outcome="skipped")]
        report, calls = self.invoke(args, response=data)
        self.assertEqual(calls[1], ("uncheck", "@s1:e3"))
        self.assertEqual(report["results"], ["already_in_state"])

    def test_partial_or_malformed_batch_never_replayed(self):
        for change in ({"ok": False}, {"execution": "not_started"}, {"index": 0},
                       {"command": "click"}, {"data": {}}, {"data": checked() | {"post_state": {}}}):
            with patch.dict(self.batch["results"][1], change):
                report, calls = self.invoke()
                self.assertTrue(report["recheck_before_retry"])
                self.assertEqual(report["results"], ["verify_effect", "unknown"])
                self.assertEqual(len(calls), 2)
        for bad in ({"not_started_entries": 1}, {"completed_entries": 1}, {"results": []},
                    {"stopped": {"index": 1}}):
            with patch.dict(self.batch, bad):
                self.assertTrue(self.invoke()[0]["recheck_before_retry"])

    def test_uncertain_delivery_or_timeout_requires_observation(self):
        for data in ({"action": "click", "disposition": {"delivery": "not_delivered"}},
                     subprocess.TimeoutExpired("click", 15)):
            report, calls = self.invoke(self.ops[:1], response=data)
            self.assertTrue(report["recheck_before_retry"])
            self.assertEqual(len(calls), 2)

    def test_wrong_checkbox_state_rejected(self):
        for state in ([], ["mixed"], ["checked", "indeterminate"]):
            data = checked()
            data["post_state"]["states"] = state
            self.assertTrue(self.invoke(self.ops[1:], response=data)[0]["recheck_before_retry"])


if __name__ == "__main__":
    unittest.main()
