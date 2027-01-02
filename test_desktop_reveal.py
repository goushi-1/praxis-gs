"""Semantic scroll into view. No physical input and no live application."""
import ctypes as C
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from test_desktop_receipts import Client, d, widget
import desktop_identity as identity


ROW = {"id": "item", "role": "listitem"}
CALL = dict(where=ROW, verb="scroll_to", mode="background")


class Collection(Client):
    def __init__(self):
        super().__init__()
        self.number = 0
        self.rows = []
        self.change = None
        self.stuck = False
        self.unconfirmed = False
        self.probes = 0
        self.replace_at = None

    def snapshot(self, *args):
        data = super().snapshot(*args)
        self.number += 1
        visible = bool(self.log) and not self.stuck
        row = widget("listitem", "private label", "item", states=[] if visible else ["offscreen"],
                     ref_id="@"+data["snapshot_id"]+":e4", available_actions=["ScrollTo", "Click"])
        row["bounds"]["y"] = 20 if visible else 400
        parent = widget("list", "rows", "container", states=[], children=[row])
        parent["bounds"] = [0, 0, 150, 90]
        data["tree"].update(bounds=[0, 0, 200, 120], children=[parent], states=[])
        if self.change:
            self.change(data, parent, row)
        self.rows.append(data["snapshot_id"])
        return data

    def list_identity(self, view, path, remaining):
        self.probes += 1
        proof = super().control_identity(view, path, remaining)
        if self.probes == self.replace_at:
            return (proof[0], (42, 1700), proof[-1])
        return proof

    def send(self, scope, ref, action, headed):
        reply = super().send(scope, ref, action, headed)
        if self.unconfirmed:
            reply["disposition"]["delivery"] = "unknown"
        return reply


class Reveal(unittest.TestCase):
    def setUp(self):
        self.b = Collection()
        self.t = self.enterContext(d.DesktopTask(write=True, backend=self.b))
        self.w = self.t.window("w-9", "demo.exe", 100, title="bound")

    def tearDown(self):
        self.b.activate.assert_not_called()
        self.assertLessEqual(len(self.b.log), 1)

    def reject(self, **opts):
        with self.assertRaises(d.TaskError) as caught:
            self.w.perform(**(CALL | opts))
        self.assertFalse(self.b.log)
        self.assertEqual(caught.exception.info["delivery"], "not_sent")
        self.assertFalse(caught.exception.info["receipt"]["dispatch_started"])
        return caught.exception

    def test_preview_and_single_delivery(self):
        self.assertEqual(self.w.scroll_to(ROW)["status"], "planned")
        observed = self.w.capability(**CALL)
        self.assertEqual(observed["status"], "available")
        self.assertEqual(self.w.capabilities([CALL])["items"][0], observed)
        self.assertFalse(self.b.log)
        result = self.w.scroll_to(ROW, mode="background")
        self.assertEqual(result["delivery"], "confirmed")
        self.assertEqual(len(self.b.log), 1)
        self.assertEqual(self.b.log[0], ("@"+self.b.rows[-result["receipt"]["samples"]-1]+":e4", 13, False))
        self.assertGreaterEqual(result["receipt"]["samples"], 2)
        self.assertNotIn("private label", str(result))
        self.assertFalse(self.t.paused)

    def test_native_option_in_selectable_list(self):
        def project(data, parent, row):
            parent["role"] = "listbox"
            row["role"] = "option"
        self.b.change = project
        request = dict(CALL, where={"id": "item", "role": "option"})
        self.assertEqual(self.w.capability(**request)["status"], "available")
        self.assertEqual(self.w.perform(**request)["delivery"], "confirmed")
        self.assertGreaterEqual(self.b.probes, 4)
        self.assertEqual(len(self.b.log), 1)

    def test_option_in_combo_is_not_a_list_item(self):
        def project(data, parent, row):
            parent["role"] = "combobox"
            row["role"] = "option"
        self.b.change = project
        self.reject(where={"id": "item", "role": "option"})

    def test_perform_explicit_goal(self):
        result = self.w.perform(**CALL, expect={"visible": True})
        self.assertEqual(result["status"], "verified")

    def test_default_task_never_writes(self):
        with d.DesktopTask(backend=Collection()) as task:
            win = task.window("w-9", "demo.exe", 100, title="bound")
            self.assertEqual(win.scroll_to(ROW)["status"], "planned")
            with self.assertRaises(d.TaskError):
                win.scroll_to(ROW, mode="background")
            self.assertFalse(task.backend.log)

    def test_no_click_from_offscreen_exception(self):
        self.reject(verb="click", verify=lambda n: True)

    def test_visible_only_never_proves_identity(self):
        self.b.change = lambda data, *_: data.update(visible_only=True)
        self.assertEqual(self.w.capability(**CALL)["status"], "insufficient_evidence")
        self.reject()

    def test_stable_already_visible_does_not_dispatch(self):
        self.b.change = lambda data, parent, row: row.update(states=[], bounds=[10, 10, 40, 20])
        self.assertEqual(self.w.scroll_to(ROW, mode="background")["delivery"], "not_sent")
        self.assertFalse(self.b.log)

    def test_visible_preflight_uses_the_same_clip_and_proof_requirements(self):
        self.b.change = lambda data, parent, row: row.update(states=[], bounds=[10,10,40,20])
        for answer in (self.w.capability(**CALL), self.w.capabilities([CALL])["items"][0]):
            self.assertEqual(answer["status"], "available")
            self.assertFalse(answer["requires_verifier"])
            self.assertTrue(answer["native_check_pending"])
        self.b.change = lambda data, parent, row: row.update(states=[], bounds=[10,80,40,20])
        self.assertEqual(self.w.capability(**CALL)["status"], "insufficient_evidence")
        self.assertEqual(self.w.capabilities([CALL])["items"][0]["status"], "insufficient_evidence")
        self.reject()

    def test_wrong_text_options_are_not_planned_as_an_available_scroll(self):
        for options in (dict(plain=True), dict(expected="stale")):
            with self.subTest(options=options):
                call = CALL | options
                for answer in (self.w.capability(**call), self.w.capabilities([call])["items"][0]):
                    self.assertEqual(answer["status"], "policy_denied")
                self.reject(**options)

    def test_omitted_empty_vector_requires_separate_evidence(self):
        def change(data, parent, row):
            if self.b.log:
                del row["states"]
        self.b.change = change
        self.assertEqual(self.w.scroll_to(ROW, mode="background")["status"], "verified")
        self.assertGreaterEqual(self.b.probes, 4)

    def test_unconfirmed_visibility_cannot_validate_a_visible_rect(self):
        before = self.b.list_identity
        def absent(*args):
            if self.b.log:
                raise ValueError("missing")
            return before(*args)
        self.b.list_identity = absent
        self.inconclusive()

    def test_ignore_uia_default_and_clear_variant(self):
        for status, vt, flag, wanted in [(0,11,-1,True),(0,11,0,False),(0,0,0,None),(0,13,0,None),
                                        (-1,11,0,None),(0,11,1,None)]:
            with self.subTest(status=status, vt=vt, flag=flag):
                cleaned = []
                def read(element, prop, ignore, raw):
                    self.assertEqual((prop, ignore), (30022, 1))
                    value = C.cast(raw, C.POINTER(identity._Variant)).contents
                    value.vt = vt
                    C.c_int16.from_buffer(value, identity._Variant.text.offset).value = flag
                    return status
                def clear(variant):
                    cleaned.append(True)
                    return 0
                with patch.object(identity, "_function", return_value=clear), \
                        patch.object(identity, "_method", return_value=read):
                    if wanted is None:
                        with self.assertRaises(ValueError):
                            identity._boolean(None, None, 30022)
                    else:
                        self.assertIs(identity._boolean(None, None, 30022), wanted)
                self.assertEqual(cleaned, [True])

    def test_only_the_reserved_marker_can_replace_a_virtualization_flag(self):
        for code, recognized, key, accepted in (
            (0, 1, 30109, True), (0, 0, 30109, False), (-1, 1, 30109, False),
            (1, 1, 30109, False), (0, 2, 30109, False), (0, 1, 30022, False),
            (0, 1, 30035, False),
        ):
            with self.subTest(code=code, recognized=recognized, prop=key):
                released = []
                def prop(element, number, ignore, arg):
                    self.assertEqual((element, number, ignore), (12, key, 1))
                    val = C.cast(arg, C.POINTER(identity._Variant)).contents
                    val.vt, val.text = 13, 73
                    return 0

                def supported(client, value, out):
                    self.assertEqual((client, value.text), (22, 73))
                    C.cast(out, C.POINTER(identity._INT))[0] = recognized
                    return code

                def clear(arg):
                    released.append(C.cast(arg, C.POINTER(identity._Variant)).contents.text)
                    return 0

                def method(obj, slot, *args):
                    return {(12, 11): prop, (22, 53): supported}[(obj, slot)]
                with patch.object(identity, "_function", return_value=clear), \
                        patch.object(identity, "_method", side_effect=method):
                    if accepted:
                        self.assertIs(identity._boolean(None, 12, key, client=22), identity._NOT_SUPPORTED)
                    else:
                        with self.assertRaises(ValueError):
                            identity._boolean(None, 12, key, client=22)
                self.assertEqual(released, [73])

    def test_direct_pattern_error_never_means_absent_and_releases_interfaces(self):
        for hr in (-1, 1, 0):
            for pointer in (0, 19):
                released = []
                def query(element, pattern, out):
                    self.assertEqual((element, pattern), (21, 10020))
                    C.cast(out, C.POINTER(identity._PTR))[0] = pointer
                    return hr
                with self.subTest(hr=hr, pointer=pointer), \
                        patch.object(identity, "_method", return_value=query) as call, \
                        patch.object(identity, "_release", side_effect=lambda p: released.append(p.value)):
                    if hr:
                        with self.assertRaises(ValueError):
                            identity._pattern(21, 10020)
                    else:
                        self.assertIs(identity._pattern(21, 10020), bool(pointer))
                    self.assertEqual(call.call_args.args[:2], (21, 16))
                    self.assertEqual(released, [19] if pointer else [])

    def test_realized_scroll_item_requires_consistent_positive_and_negative_evidence(self):
        for flag in (False, identity._NOT_SUPPORTED, True, None):
            for virtualized, scrollable, scroll_interface in (
                (False, True, True), (True, True, True), (False, False, True), (False, True, False),
            ):
                with self.subTest(flag=flag, virtual=virtualized, prop=scrollable, handle=scroll_interface):
                    props = {30109: flag, 30035: scrollable}
                    patterns = {10020: virtualized, 10017: scroll_interface}
                    with patch.object(identity, "_boolean", side_effect=lambda _, e, k, **opts: props[k]), \
                            patch.object(identity, "_pattern", side_effect=lambda e, k: patterns[k]):
                        if (flag is False or flag is identity._NOT_SUPPORTED) and not virtualized \
                                and scrollable and scroll_interface:
                            identity._list_patterns(1, 2, 3, lambda: 10)
                        else:
                            with self.assertRaises(ValueError):
                                identity._list_patterns(1, 2, 3, lambda: 10)

    def test_deadline_between_pattern_queries_stops_before_next_interface(self):
        ticks = iter((12, 10, 8))
        def remaining():
            if not next(ticks, 0):
                raise TimeoutError()
        with patch.object(identity, "_boolean", side_effect=[identity._NOT_SUPPORTED, True]), \
                patch.object(identity, "_pattern", return_value=False) as read:
            with self.assertRaises(TimeoutError):
                identity._list_patterns(1, 2, 3, remaining)
            read.assert_called_once_with(3, 10020)

    def test_missing_automation_id(self):
        self.b.change = lambda data, parent, row: row["native_id"].update(kind="other")
        self.reject()

    def test_title_required(self):
        self.w = self.t.window("w-9", "demo.exe", 100)
        self.reject()

    def test_duplicate_across_roles(self):
        self.b.change = lambda data, *_: data["tree"]["children"].append(widget("button", "x", "item"))
        self.reject()

    def test_incomplete_observation(self):
        self.b.change = lambda data, *_: data.update(complete=False)
        self.reject()

    def test_reject_unsafe_parent_or_row(self):
        for idx in (1, 2):
            for flag in ("disabled", "protected", "hidden", "collapsed", "haspopup"):
                with self.subTest(idx=idx, state=flag):
                    self.b.change = lambda *args: args[idx]["states"].append(flag)
                    self.reject()

    def test_offscreen_ancestor(self):
        self.b.change = lambda data, parent, row: parent["states"].append("offscreen")
        self.reject()

    def test_not_a_list(self):
        self.b.change = lambda data, parent, row: parent.update(role="tree")
        self.reject()

    def test_no_action(self):
        self.b.change = lambda data, parent, row: row.update(available_actions=["Click"])
        self.reject()

    def test_cannot_use_a_different_verifier_to_authorize_scroll(self):
        self.reject(verify=lambda _: True)
        self.reject(expect={"focused": True})

    def test_foreground_never_selected(self):
        self.reject(mode="foreground")

    def test_changed_before_send(self):
        def change(data, parent, row):
            if self.b.number > 1:
                parent["states"].append("hidden")
        self.b.change = change
        self.reject()

    def test_parent_replaced_before_send(self):
        self.b.replace_at = 2
        self.reject()

    def test_already_in_view_during_second_sample(self):
        def change(data, parent, row):
            if self.b.number > 1:
                row.update(states=[], bounds=[10, 10, 40, 20])
        self.b.change = change
        self.reject()

    def test_save_pending_at_last_proof(self):
        identity = self.b.list_identity

        def pending(*args):
            result = identity(*args)
            if self.b.probes == 2:
                self.t.counts["save_pending"] += 1
            return result

        self.b.list_identity = pending
        self.reject()
        self.assertEqual(self.t.counts["save_pending"], 1)

    def test_task_write_removed_at_last_proof(self):
        identity = self.b.list_identity

        def revoke(*args):
            result = identity(*args)
            if self.b.probes == 2:
                self.t.write = False
            return result

        self.b.list_identity = revoke
        self.reject()
        self.assertFalse(self.t.write)

    def test_unrelated_value_cannot_authorize(self):
        self.reject(value="down")
        self.reject(expect={"visible":1})

    def test_input_during_final_identity_read(self):
        identity = self.b.list_identity

        def takeover(*args):
            result = identity(*args)
            if self.b.probes == 2:
                self.b.tick += 1
            return result

        self.b.list_identity = takeover
        self.assertEqual(self.reject().code, "input_conflict")
        self.assertTrue(self.t.paused)

    def test_no_runtime_proof(self):
        self.b.list_identity = None
        self.assertEqual(self.w.capability(**CALL)["status"], "insufficient_evidence")
        self.reject()

    def test_lost_delivery_is_never_replayed(self):
        self.b.unconfirmed = True
        with self.assertRaises(d.TaskError) as caught:
            self.w.perform(**CALL)
        self.assertEqual(caught.exception.info["delivery"], "unknown")
        self.assertTrue(self.t.paused)
        current = self.t.inspect_interruption()
        with self.assertRaises(d.TaskError) as denied:
            self.t.resume_verified(current["action_id"], inspected=True, control_returned=True)
        self.assertEqual(denied.exception.code, "permission")
        self.assertIsNone(self.t.resume(inspected=True))
        self.assertTrue(self.t.paused)
        self.assertTrue(self.t._unconfirmed_dispatch)
        self.assertEqual(self.t.inspect_interruption()["delivery"], "unknown")
        self.assertEqual(self.w.capability(**CALL)["status"], "unknown")
        with self.assertRaises(d.TaskError):
            self.w.perform(**CALL)
        self.assertEqual(len(self.b.log), 1)

    def test_unclipped_rect_does_not_prove_visibility(self):
        def change(data, parent, row):
            if self.b.log:
                row["bounds"]["y"] = 150
        self.b.change = change
        self.inconclusive()

    def test_malformed_states_during_readback(self):
        def change(data, parent, row):
            if self.b.log:
                row["states"] = None
        self.b.change = change
        self.inconclusive()

    def test_late_rollback(self):
        def change(data, parent, row):
            if self.b.after == 2:
                row.update(states=["offscreen"], bounds=[10, 160, 40, 20])
        self.b.change = change
        self.inconclusive()

    def test_runtime_ancestor_change_retires_action(self):
        self.b.replace_at = 3
        self.inconclusive()
        receipt = self.t.inspect_interruption()
        self.assertTrue(receipt["retired"])
        with self.assertRaises(d.TaskError):
            self.t.resume_verified(receipt["action_id"], inspected=True, control_returned=True)

    def test_takeover_after_send(self):
        self.b.fault = "input"
        with self.assertRaises(d.TaskError) as caught:
            self.w.perform(**CALL)
        self.assertEqual(caught.exception.code, "input_conflict")
        self.assertTrue(self.t.paused)
        self.assertEqual(len(self.b.log), 1)

    def inconclusive(self):
        with self.assertRaises(d.TaskError) as caught:
            self.w.perform(**CALL, timeout_ms=550)
        self.assertEqual(caught.exception.code, "verification_failed")
        self.assertEqual(caught.exception.info["delivery"], "acknowledged")
        self.assertTrue(self.t.paused)
        self.assertEqual(len(self.b.log), 1)


@unittest.skipUnless(sys.platform == "win32" and os.getenv("GS_DESKTOP_LIVE_TEST") == "1",
                     "only with opt-in self-owned WPF windows")
class RevealWindows(unittest.TestCase):
    def test_only_original_window_scrolls_once(self):
        net = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319"
        source = Path(__file__).resolve().parent / "tests/desktop/RevealList.cs"
        libraries = ["PresentationFramework", "WindowsBase", "PresentationCore", "UIAutomationTypes"]
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, AGENT_DESKTOP_HOME=str(Path(tmp)/"state")):
            root = Path(tmp)
            exe = root / f"GsList{os.getpid()}.exe"
            subprocess.run([net/"csc.exe", "/nologo", "/target:winexe", "/platform:x64",
                            f"/out:{exe}", f"/reference:{net/'System.Xaml.dll'}",
                            *(f"/reference:{net / 'WPF' / (lib+'.dll')}" for lib in libraries),
                            source], cwd=root, timeout=30, check=True)
            with d.DesktopTask(write=True) as task, subprocess.Popen([exe, str(os.getpid())], cwd=root) as proc:
                front, tick = task.backend.front(), task.backend.input_tick()
                try:
                    end = time.monotonic()+8
                    while not (root/"ready").exists():
                        self.assertIsNone(proc.poll())
                        self.assertLess(time.monotonic(), end)
                        time.sleep(.02)
                    ids = ["w-" + (root/f"{i}.id").read_text() for i in (0,1)]
                    pair = {r["window_id"]:r for r in task.exact_windows(exe.name) if r["pid"] == proc.pid}
                    self.assertEqual(set(pair), set(ids))
                    a,b = (task.attach_exact(pair[i]) for i in ids)
                    target = {"id":"row20", "role":"option"}
                    self.assertFalse(a.inspect().one(target)["visible"])
                    self.assertFalse(b.inspect().one(target)["visible"])
                    with patch.object(task.backend, "send", wraps=task.backend.send) as native:
                        result = a.scroll_to(target, mode="background", timeout_ms=5000)
                        self.assertEqual(result["delivery"], "confirmed")
                        self.assertTrue(a.inspect().one(target)["visible"])
                        self.assertFalse(b.inspect().one(target)["visible"])
                        self.assertEqual(native.call_count, 1)
                    self.assertEqual((task.backend.front(), task.backend.input_tick()), (front, tick))
                finally:
                    (root/"stop").touch()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=5)
            self.assertEqual(proc.returncode, 0)
            activations, first, second = map(int, (root/"final").read_text().split())
            self.assertEqual((activations,second), (0,0))
            self.assertGreater(first, 0)
            self.assertFalse((root/"1.scrolled").exists())
