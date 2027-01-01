"""Same target, same mode and same policy before any native dispatch."""
import os
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from test_desktop_task import d, f
from test_desktop_receipts import Client


TARGET = {"id": "menu"}
EXPAND = dict(where=TARGET, verb="expand", mode="background")


class Provider(Client):
    """May change its UI without changing the foreground or the input clock."""
    def __init__(self):
        super().__init__()
        self.role = "button"
        self.actions = ["Expand", "Collapse", "Click", "SetFocus"]
        self.name = "Options"
        self.states = ["collapsed"]
        self.other = {}

    def snapshot(self, *args):
        snap = super().snapshot(*args)
        row = next(v for v in snap["tree"]["children"] if v.get("native_id", {}).get("value") == "menu")
        row.update(role=self.role, name=self.name, states=list(self.states), available_actions=self.actions, **self.other)
        if self.log and self.state:
            row["states"] = ["expanded"]
        if self.actions is None:
            del row["available_actions"]
        return snap


class Policy(unittest.TestCase):
    def setUp(self):
        self.b = Provider()
        self.task = self.enterContext(d.DesktopTask(write=True, backend=self.b))
        self.win = self.task.window("w-9", "demo.exe", 100, title="bound")

    def tearDown(self):
        self.b.activate.assert_not_called()

    def probes(self, req):
        one = self.win.capability(**req)
        many = self.win.capabilities([req], view=self.win.latest)["items"][0]
        self.assertEqual(one, many)
        self.assertFalse(self.b.log)
        return one

    def reject(self, req, status, reason):
        row = self.probes(req)
        before = Mock()
        with self.assertRaises(d.TaskError) as e:
            self.win.perform(**req, before_send=before, verify=lambda _: True)
        self.assertEqual((row["status"], row["code"], row["delivery"]), (status, reason, "not_sent"))
        info = e.exception.info
        self.assertEqual(info["code"], "unavailable" if status == "insufficient_evidence" else status)
        self.assertEqual(info["evidence"], reason)
        self.assertEqual((info["dispatch_started"], info["delivery"]), (False, "not_sent"))
        self.assertFalse(info["receipt"]["dispatch_started"] or self.b.log or self.task.paused)
        before.assert_not_called()
        return row

    def test_advertised_button_expansion_is_not_an_inline_tree_action(self):
        self.b.on_send = Mock(side_effect=OSError("POLICY_DENIED"))
        row = self.reject(EXPAND, "policy_denied", "opens_popup")
        self.assertTrue(row["advertised"] and row["adapter_supported"] and row["policy_checked"])
        self.assertIs(row["policy_allowed"], False)
        self.assertIs(row["window_ready"], True)
        self.b.on_send.assert_not_called()


    def test_popup_indicators_and_dialog_suffix_are_vetoes(self):
        for role, actions, name, states, code in (
                ("menuitem", ["Click"], "Options", [], "shows_menu"),
                ("menubutton", ["Click"], "Choice", [], "opens_popup"),
                ("combobox", ["Click"], "Choice", [], "opens_popup"),
                ("button", ["Click", "Expand"], "More", [], "opens_popup"),
                ("button", ["Click"], "Open… ", [], "opens_dialog"),
                ("button", ["Click"], "Open...", [], "opens_dialog"),
                ("button", ["Click"], "Open", ["haspopup"], "opens_popup")):
            with self.subTest(role=role, code=code, name=name):
                self.b.role, self.b.actions, self.b.name, self.b.states = role, actions, name, states
                row = self.reject(dict(EXPAND, verb="click"), "policy_denied", code)
                self.assertNotIn(name, repr(row))
                self.assertFalse(row["native_check_pending"])

    def test_old_native_planner_uses_same_popup_veto_before_any_dispatch(self):
        with patch.object(sys, "path", [str(Path(d.__file__).parent), *sys.path]):
            from background_controls import resolve_targets
        snap = self.b.snapshot(9, 10, None, 100)
        with self.assertRaisesRegex(ValueError, "policy_denied.*opens_popup"):
            resolve_targets(snap, "w-9", "demo.exe", [("click", "Options")], native_tristate=True)
        self.b.actions = ["Click"]
        jobs, results = resolve_targets(self.b.snapshot(9, 10, None, 100), "w-9", "demo.exe",
                                        [("click", "Options")], native_tristate=True)
        self.assertEqual((len(jobs), results), (1, ["planned"]))
        self.assertFalse(self.b.log)

    def test_no_advertisement_is_not_a_platform_ban(self):
        self.b.role = "treeitem"
        for actions, advertised in ((None, None), ([], False), (["Click"], False)):
            with self.subTest(actions=actions):
                self.b.actions = actions
                row = self.reject(EXPAND, "insufficient_evidence", "action_not_advertised")
                self.assertIs(row["advertised"], advertised)
                self.assertIsNone(row["policy_allowed"])

    def test_runtime_specific_selection_never_authorizes_a_popup(self):
        self.b.actions, self.b.role = ["Select"], "combobox"
        req = dict(EXPAND, verb="select", value="Choice")
        self.reject(req, "insufficient_evidence", "selection_route_unverified")
        self.b.states = ["collapsed", "haspopup"]
        self.reject(req, "policy_denied", "opens_popup")
        self.b.states, self.b.role = ["collapsed"], "treeitem"
        self.reject(req, "insufficient_evidence", "selection_route_unverified")
        self.assertEqual(self.probes(dict(req, value=self.b.name))["status"], "available")

    def test_scroll_to_tree_requires_provider_evidence(self):
        self.b.role, self.b.actions = "treeitem", ["ScrollTo"]
        self.reject(dict(EXPAND, verb="scroll_to"), "insufficient_evidence", "scroll_provider_unverified")
        self.b.role = "listitem"
        self.assertTrue(self.probes(dict(EXPAND, verb="scroll_to"))["requires_verifier"])

    def test_mixed_toggle_and_background_right_click(self):
        self.b.role, self.b.actions, self.b.states = "checkbox", ["Toggle", "RightClick"], ["mixed"]
        for verb in ("check", "uncheck"):
            self.reject(dict(EXPAND, verb=verb), "insufficient_evidence", "toggle_state")
        self.reject(dict(EXPAND, verb="right_click"), "policy_denied", "shows_menu")

    def test_preview_does_not_grant_and_background_only_limit_is_distinct(self):
        row = self.probes(dict(EXPAND, mode="read"))
        self.assertEqual((row["status"], row["code"], row["policy_allowed"]), ("planned", "preview_only", None))
        for verb in ("focus", "double_click"):
            row = self.reject(dict(EXPAND, verb=verb), "unsupported", "foreground_only")
            self.assertFalse(row["adapter_supported"])
        self.assertEqual(self.probes(dict(EXPAND, mode="foreground"))["status"], "permission")
        self.assertFalse(self.task.grants)

    def test_system_shortcut_and_held_input_denied_before_hook(self):
        self.b.active = 9
        self.task.allow_foreground(self.win, actions=["key"], authorized=True)
        for shortcut in ("ctrl+shift+escape", "shift+ctrl+escape", "alt+shift+ctrl+escape"):
            self.reject(dict(where={"id":"field0"}, verb="key", mode="foreground", value=shortcut),
                        "policy_denied", "blocked_shortcut")
        self.reject(dict(EXPAND, verb="key_down"), "policy_denied", "held_input")

    def test_safe_tree_and_latest_ref_once_after_journal(self):
        self.b.role = "treeitem"
        row = self.probes(EXPAND)
        self.assertEqual(row["status"], "available")
        self.assertTrue(row["policy_allowed"] and row["native_check_pending"])
        hook = Mock()
        result = self.win.perform(**EXPAND, before_send=hook)
        self.assertEqual(result["delivery"], "confirmed")
        hook.assert_called_once()
        self.assertEqual(self.b.log, [("@s3:e3", d.KINDS["expand"], False)])

    def test_collapse_is_not_expand(self):
        self.b.states = ["expanded"]
        req = dict(EXPAND, verb="collapse")
        self.assertEqual(self.probes(req)["status"], "available")
        self.b.on_send = lambda: self.b.states.clear()
        self.assertEqual(self.win.perform(**req)["delivery"], "confirmed")
        self.assertEqual(len(self.b.log), 1)

    def test_foreground_route_needs_grant_and_current_foreground(self):
        self.task.allow_foreground(self.win, actions=["expand"], authorized=True)
        req = dict(EXPAND, mode="foreground")
        self.assertEqual(self.win.capability(**req)["window_ready"], False)
        self.b.active = 9
        self.assertEqual(self.probes(req)["status"], "available")
        self.assertEqual(self.win.perform(**req)["status"], "verified")
        self.assertEqual(len(self.b.log), 1)
        self.assertIs(self.b.log[0][2], True)

    def test_foreground_authorization_revoked_in_hook(self):
        self.b.active = 9
        self.task.allow_foreground(self.win, actions=["expand"], authorized=True)
        with self.assertRaises(d.TaskError) as cm:
            self.win.perform(**dict(EXPAND, mode="foreground"), before_send=self.task.grants.clear)
        self.assertEqual((cm.exception.code, cm.exception.info["delivery"]), ("permission", "not_sent"))
        self.assertFalse(self.b.log)

    def test_policy_changes_after_probe_and_in_hook(self):
        for during in (False, True):
            with self.subTest(during=during):
                self.b.role = "treeitem"
                self.assertEqual(self.probes(EXPAND)["status"], "available")
                def change():
                    self.b.states = ["collapsed", "haspopup"]
                if not during:
                    change()
                with self.assertRaises(d.TaskError) as cm:
                    self.win.perform(**EXPAND, before_send=change if during else None)
                self.assertEqual(cm.exception.info["evidence"], "opens_popup")
                self.assertFalse(cm.exception.info["dispatch_started"] or self.b.log)
                self.b.states = ["collapsed"]

    def test_hook_cannot_substitute_a_different_allowed_target(self):
        self.b.role = "treeitem"
        with self.assertRaises(d.TaskError) as cm:
            self.win.perform(**EXPAND, before_send=lambda: setattr(self.b, "name", "Another"))
        self.assertEqual(cm.exception.code, "window_changed")
        self.assertFalse(self.b.log)

    def test_refusal_does_not_reserve_a_checkpoint_or_run_dependents(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder)/"plan.json"
            result = f.batch(self.win, [dict(EXPAND, id="popup", observe=TARGET, expect={"expanded":True}),
                dict(id="edit", where={"id":"field0"}, verb="set_value", old="old-1", value="new", plain=True,
                     needs=["popup"])], file, apply=True)
            self.assertEqual((result["status"], result["writes"]), ("paused", 0))
            self.assertEqual(result["failures"]["popup"]["code"], "policy_denied")
            self.assertNotIn("pending", result["checkpoints"].values())
            self.assertFalse(self.b.log)

    def test_runtime_refusal_after_entry_is_unknown_and_never_replayed(self):
        self.b.role = "treeitem"
        self.assertEqual(self.probes(EXPAND)["status"], "available")
        self.b.on_send = Mock(side_effect=OSError("POLICY_DENIED"))
        with self.assertRaises(d.TaskError) as cm:
            self.win.perform(**EXPAND)
        info = cm.exception.info
        self.assertEqual((info["cause"], info["delivery"]), ("policy_denied", "unknown"))
        self.assertTrue(self.task.paused and info["dispatch_started"])
        self.assertEqual(self.win.capability(**EXPAND)["status"], "unknown")
        with self.assertRaises(d.TaskError):
            self.win.perform(**EXPAND)
        self.assertEqual(len(self.b.log), 1)

    def test_batch_sizes_and_shared_observation(self):
        for n in range(1, 257):
            out = self.win.capabilities([EXPAND]*n)
            self.assertEqual(len(out["items"]), n)
            self.assertTrue(all(r["code"]=="opens_popup" for r in out["items"]))
        self.assertEqual(len(self.b.observations), 1)
        self.assertFalse(self.b.log)


@unittest.skipUnless(sys.platform == "win32" and os.getenv("GS_DESKTOP_LIVE_TEST") == "1",
                     "opt-in disposable Windows pair")
class NativePolicy(unittest.TestCase):
    def test_background_popup_is_refused_without_entering_dll_dispatch(self):
        from test_desktop_readonly_review import ExactTitleWindows

        with ExactTitleWindows.pair(self, popup=True) as fixture:
            task, root, _, _, pair, a, b, _, finish = fixture
            win, peer = (task.attach_exact(pair[key]) for key in (a, b))
            target = dict(id="125", role="combobox")
            req = dict(where=target, verb="expand", mode="background")
            with patch.object(task.backend, "send", wraps=task.backend.send) as sends, \
                    patch.object(task.backend, "activate", wraps=task.backend.activate) as activations:
                one = win.capability(**req)
                view = win.latest
                original = view.one(target)
                self.assertIn("Expand", original["actions"])
                self.assertFalse(original["expanded"])
                self.assertFalse(peer.inspect().one(target)["expanded"])
                n = task.counts["full_snapshots"]
                many = win.capabilities([req]*256, view=view)["items"]
                self.assertEqual(task.counts["full_snapshots"], n)
                self.assertEqual(many, [one]*256)
                with self.assertRaises(d.TaskError) as e:
                    win.perform(**req, expect={"expanded": True})
                info = e.exception.info
                self.assertFalse(win.inspect().one(target)["expanded"] or peer.inspect().one(target)["expanded"])
                finish()
                print("GS popup", one["status"], one["code"], info["code"], info.get("cause"),
                      info["delivery"], "dispatches", sends.call_count, "activations", activations.call_count,
                      "events", len(list(root.glob("*.events"))))
                self.assertFalse(list(root.glob("*.events")))
                self.assertEqual((one["status"], one["code"]), ("policy_denied", "opens_popup"))
                self.assertEqual((info["code"], info["delivery"]), ("policy_denied", "not_sent"))
                self.assertFalse(info["dispatch_started"] or task.paused)
                sends.assert_not_called()
                activations.assert_not_called()
