import ctypes as C
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from unittest.mock import Mock, patch

from test_background_controls import SCRIPT, button, checked, controls, entry


SPEC = importlib.util.spec_from_file_location("native_controls", SCRIPT.with_name("native_controls.py"))
module = importlib.util.module_from_spec(SPEC)
with patch.dict(sys.modules, background_controls=controls):
    SPEC.loader.exec_module(module)


class NativeControlTests(unittest.TestCase):
    def setUp(self):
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

    def test_release_pin_before_load(self):
        with patch.object(module.sys, "platform", "win32"), patch.object(C, "CDLL") as load:
            with self.assertRaises(ValueError):
                # Real files with an unexpected digest must not be executed.
                self.real_load(SCRIPT.resolve())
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
