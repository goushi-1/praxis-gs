"""Exact plain-text effects on fresh same-titled windows and offline receipt checks."""
import os
import sys
import unittest
from unittest.mock import patch

from test_desktop_receipts import Client, FIELD, CLEAR, d

with patch.object(sys, "path", [os.path.dirname(d.__file__), *sys.path]):
    import desktop_series


@unittest.skipUnless(sys.platform == "win32" and os.getenv("GS_DESKTOP_LIVE_TEST") == "1",
                     "opt-in disposable Windows pair")
class NativePlainEffects(unittest.TestCase):
    def exercise(self, value, *, local=False):
        from test_desktop_readonly_review import ExactTitleWindows

        with ExactTitleWindows.pair(self, plain_editor=True) as fixture:
            task, root, proc, _, pair, a, b, wait, finish = fixture
            win, peer = task.attach_exact(pair[a]), task.attach_exact(pair[b])
            field = {"id":"122", "role":"textfield"}  # Bind the name from the observation.
            self.assertNotEqual(win.hwnd, peer.hwnd)
            self.assertEqual(win.scope[2], proc.pid)
            for w in (win, peer):
                self.assertEqual(w.inspect().one(field)["value"], "baseline")
            probe = dict(field, name="")
            options = dict(local=True) if local else dict(expect={"value":value})
            raw = []
            send = task.backend.send

            def dispatch(scope, ref, action, headed):
                self.assertIsNone(proc.poll())
                self.assertEqual((scope, action.kind, headed), (win.scope, d.KINDS["set_value"], False))
                self.assertFalse(raw)
                raw.append(send(scope, ref, action, headed))
                return raw[-1]

            with patch.object(task.backend, "send", side_effect=dispatch) as spy:
                try:
                    win.perform(probe if local else field, "set_value", mode="background",
                                plain=True, expected="baseline", value=value, **options)
                except d.TaskError as exc:
                    print("EDIT interruption", exc.code, exc.info.get("cause"))
                receipt = task.last_receipt()
                self.assertEqual(spy.call_count, 1)
                self.assertEqual(raw[0]["disposition"]["delivery"], "delivered_verified")
                self.assertEqual(raw[0]["post_state"]["value"], value)
                view = win.inspect()
                node = view._nodes[view._one(field)]
                self.assertEqual(view.one(field)["value"], node.get("value"))
                if value:
                    self.assertEqual(node["value"], value)
                for _ in range(2):
                    self.assertEqual((win.read_plain(probe), peer.read_plain(probe)), (value, "baseline"))
                self.assertEqual(peer.inspect().one(field)["value"], "baseline")
                self.assertEqual(spy.call_count, 1)
                finish()
            self.assertEqual((root/"A.edits").read_text().splitlines(), [str(len(value))])
            self.assertFalse((root/"B.edits").exists())
            self.assertFalse(list(root.glob("*.events")))
            print("GS plain effect", len(value), local, "value" in node, receipt["delivery"],
                  receipt["effect"], receipt["samples"], spy.call_count, "edits 1/0 activations 0/0")
            self.assertEqual((receipt["delivery"], receipt["effect"], receipt["can_continue"]),
                             ("confirmed","verified",True))
            self.assertFalse(task.paused)
            if not local:
                self.assertGreaterEqual(receipt["samples"], 2)

    def test_declared_clear(self):
        self.exercise("")

    def test_declared_nonempty(self):
        self.exercise("Sample")

    def test_exact_whitespace(self):
        self.exercise("   ")

    def test_local_clear(self):
        self.exercise("", local=True)

    def test_same_id_different_editor_seen_by_alias_before_handback(self):
        from test_desktop_readonly_review import ExactTitleWindows

        with ExactTitleWindows.pair(self, plain_editor=True) as fixture:
            task, root, _, _, pair, a, b, wait, finish = fixture
            win = task.attach_exact(pair[a])
            alias = task.attach_exact(pair[a], depth=23)
            peer = task.attach_exact(pair[b])
            field = dict(id="122", name="", role="textfield")
            panel = desktop_series.FieldPanel(alias, [field])
            backend = task.backend
            tick, send = backend.input_tick, backend.send
            sent = []

            def dispatch(scope, ref, action, headed):
                self.assertFalse(sent or headed)
                self.assertEqual((scope, action.kind), (win.scope, d.KINDS["set_value"]))
                sent.append(send(scope, ref, action, headed))
                return sent[0]

            # Add a handoff *after* the real return. Keep all native input changes.
            with patch.object(backend, "send", side_effect=dispatch) as calls, \
                    patch.object(backend, "input_tick", lambda: tick() + (bool(sent) << 32)):
                with self.assertRaises(d.TaskError) as stopped:
                    win.perform(field, "set_value", **{**CLEAR, "expected":"baseline"})
                self.assertEqual(stopped.exception.code, "input_conflict")
                self.assertEqual(sent[0]["disposition"]["delivery"], "delivered_verified")
                row = task.inspect_interruption()
                self.assertEqual((row["retired"], row["delivery"]), (False, "acknowledged"))
                self.assertEqual(panel.read(), {"122":""})
                (root/"exchange").touch()
                wait("exchanged")
                self.assertEqual(alias.read_plain(field), "")
                interim = task.inspect_interruption()
                with self.assertRaises(d.TaskError) as changed:
                    panel.read()
                self.assertEqual(changed.exception.code, "window_changed")
                (root/"revert").touch()
                wait("reverted")
                self.assertEqual(panel.read(), {"122":""})  # Original proof is back.
                self.assertEqual(peer.read_plain(field), "baseline")
                task.resume(inspected=True)
                with self.assertRaises(d.TaskError) as denied:
                    task.resume_verified(row["action_id"], inspected=True, control_returned=True)
                self.assertEqual(denied.exception.code, "permission")
                self.assertEqual((interim["retired"], interim["effect"], interim["can_continue"]),
                                 (True, "unverified", False))
                self.assertTrue(task.paused)
                self.assertEqual(calls.call_count, 1)
                finish()
            self.assertEqual((root/"A.edits").read_text().splitlines(), ["0"])
            self.assertFalse((root/"B.edits").exists() or (root/"alternate.edits").exists())
            self.assertFalse(list(root.glob("*.events")))


class Clock:
    """Control the receipt's clock only, never the task's locks or sampler."""
    def __init__(self):
        self.now = 0.

    def perf_counter(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class LocalClient(Client):
    local_fields = True

    def window_title(self, hwnd):
        assert hwnd == 9
        return self.title

    def __init__(self, clock):
        super().__init__()
        self.clock = clock
        self.reads = []
        self.proof = "runtime and parents"
        self.change = None
        self.on_read = self.omit

    @staticmethod
    def field(snap):
        return snap["tree"]["children"][0]["children"][1]

    @classmethod
    def omit(cls, snap):
        cls.field(snap).pop("value")

    def series(self, scope, mode, payload, pulse=None):
        assert mode == 3 and pulse is None
        assert scope == ("w-9", "demo.exe", 100, 200, 8)
        assert payload["rows"] == [dict(id="field0", name="Name", within=None)]
        self.reads.append((len(self.log), self.clock.now, len(self.observations)))
        item = dict(id="field0", proof=self.proof, value=self.values[0])
        if self.change:
            self.change(item)
        return {"fields":[item]}


class PlainEffects(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.enterContext(patch.object(sys.modules["desktop_receipt"], "time", self.clock))
        self.b = LocalClient(self.clock)
        self.t = self.enterContext(d.DesktopTask(write=True, backend=self.b))
        self.w = self.t.window("w-9","demo.exe",100,title="bound")

    def tearDown(self):
        self.b.activate.assert_not_called()
        self.assertLessEqual(len(self.b.log), 1)
        self.assertEqual(self.b.values[1], "old-2")

    def clear(self, **kw):
        return self.w.perform(FIELD, "set_value", **{**CLEAR, **kw})["receipt"]

    def stopped(self, *, code="verification_failed", **kw):
        with self.assertRaises(d.TaskError) as caught:
            self.clear(**kw)
        row = caught.exception.info["receipt"]
        self.assertEqual(caught.exception.code, code)
        self.assertTrue(self.t.paused)
        self.assertFalse(row["can_continue"] or row["retry_safe"])
        self.assertEqual(len(self.b.log), 1)
        return row

    def resume(self, row):
        return self.t.resume_verified(row["action_id"], inspected=True, control_returned=True)

    def stable(self, row, start=0):
        self.assertEqual(row["effect"], "verified")
        self.assertEqual((row["business"],row["persistence"]), ("not_checked","not_checked"))
        self.assertEqual((len(self.b.log),self.b.values[0]), (1,""))
        samples = [r for r in self.b.reads[start:] if r[0]]
        self.assertGreaterEqual(len(samples), 2)
        self.assertGreaterEqual(samples[-1][1] - samples[0][1], .130)
        self.assertEqual(len({s[2] for s in samples}), len(samples))
        self.assertEqual(self.b.reads[0][0], 0)

    def test_missing_value_needs_independent_fresh_evidence(self):
        row = self.clear()
        self.stable(row)
        self.assertTrue(row["can_continue"])
        self.assertEqual(row["delivery"], "confirmed")
        self.assertIsNone(self.w.latest.one(FIELD)["value"])

    def test_null_readback_does_not_mutate_the_observation(self):
        self.b.on_read = lambda snap: self.b.field(snap).update(value=None)
        self.stable(self.clear(expect={"value":"", "focused":True}))
        self.assertIsNone(self.w.latest.one(FIELD)["value"])

    def test_clear_does_not_satisfy_other_conditions(self):
        row = self.stopped(expect={"value":"", "selected":True}, timeout_ms=260)
        self.assertEqual(row["cause"], "timeout")
        self.assertEqual(row["effect"], "unverified")

    def test_no_supplement_without_matching_capability(self):
        self.b.local_fields = False
        self.assertEqual(self.stopped()["cause"], "unavailable")
        self.assertFalse(self.b.reads)

    def test_cannot_bind_a_new_reader_after_dispatch(self):
        self.b.local_fields = False
        self.b.on_send = lambda: setattr(self.b, "local_fields", True)
        self.assertEqual(self.stopped()["effect"], "unverified")
        self.assertFalse(self.b.reads)

    def test_preflight_disagreement_blocks_dispatch(self):
        self.b.change = lambda item: item.update(value="some other record")
        with self.assertRaises(d.TaskError) as caught:
            self.clear()
        self.assertEqual(caught.exception.info["delivery"], "not_sent")
        self.assertFalse(self.b.log)
        self.assertEqual(self.b.values[0], "old-1")

    def test_bad_local_evidence_never_confirms_or_leaks(self):
        secret = "private-reading"
        for mode in (None, False, 0, "\0", "\ufffc", " ", secret, "missing", "no proof", "blank proof",
                     PermissionError(secret), TimeoutError(secret), OSError(secret), RuntimeError(secret)):
            with self.subTest(mode=type(mode).__name__):
                def change(item):
                    if isinstance(mode, Exception):
                        raise mode
                    if mode=="missing":
                        item.pop("value")
                    elif mode=="no proof":
                        item.pop("proof")
                    elif mode=="blank proof":
                        item["proof"]="   "
                    else:
                        item["value"] = mode

                self.b.on_send = lambda: setattr(self.b, "change", change)
                if not self.b.log:
                    row = self.stopped(timeout_ms=350)
                else:
                    row = self.t.reconcile(row["action_id"], timeout_ms=350)
                self.assertTrue(self.t.paused)
                self.assertEqual(row["effect"],"unverified")
                self.assertEqual(row["delivery"],"acknowledged")
                self.assertFalse(row["can_continue"])
                for text in (secret, self.b.proof, "old-1", "field0", "Name"):
                    self.assertNotIn(text, str(row))
                self.assertEqual(len(self.b.log),1)
                self.assertFalse(row["retired"])
        self.assertEqual([sent for sent, *_ in self.b.reads], [0, 0] + [1] * 14)

    def test_local_empty_cannot_override_whole_whitespace(self):
        self.b.on_read = lambda snap: self.b.field(snap).update(value="   ")
        self.assertEqual(self.stopped()["cause"], "verification_failed")

    def test_whole_empty_cannot_override_nonempty_local_read(self):
        self.b.on_read = None
        self.b.on_send = lambda: setattr(self.b, "change", lambda item: item.update(value="nonempty"))
        self.assertEqual(self.stopped()["cause"], "verification_failed")

    def test_non_string_is_not_missing(self):
        self.b.on_read = lambda snap: self.b.field(snap).update(value=False)
        self.assertEqual(self.stopped()["effect"],"unverified")

    def test_rollback_during_stability_stops_at_first_change(self):
        def revert(snap):
            self.b.omit(snap)
            if self.b.after==2:
                self.b.values[0]="old-1"
        self.b.on_read = revert
        row = self.stopped()
        self.assertEqual((row["samples"], row["cause"]), (2, "verification_failed"))
        self.assertEqual(self.b.values[0],"old-1")

    def test_late_different_whole_text_stops_verification(self):
        def revert(snap):
            if self.b.after==2:
                self.b.field(snap)["value"]="changed"
            else:
                self.b.omit(snap)
        self.b.on_read = revert
        row = self.stopped()
        self.assertEqual((row["samples"], row["cause"]), (2,"verification_failed"))

    def test_replaced_runtime_proof_permanently_retires_action(self):
        self.b.on_send = lambda: setattr(self.b,"proof","new runtime")
        row = self.stopped()
        self.assertTrue(row["retired"])
        self.b.proof = "runtime and parents"
        for action in (lambda: self.t.reconcile(row["action_id"]), lambda: self.resume(row)):
            with self.assertRaises(d.TaskError):
                action()
        self.assertTrue(self.t.paused)
        self.assertIsNone(self.w.latest)

    def test_reparenting_is_not_an_empty_field(self):
        self.b.on_read = lambda snap: snap["tree"]["children"][0].update(name="other owner")
        row = self.stopped()
        self.assertTrue(row["retired"])
        self.assertFalse(any(sent for sent, *_ in self.b.reads))

    def test_wrong_window_retires_even_when_local_value_would_match(self):
        self.b.on_read = lambda snap: snap["window"].update(id="w-10")
        self.assertTrue(self.stopped()["retired"])
        self.assertFalse(any(sent for sent, *_ in self.b.reads))

    def test_ambiguous_field_has_no_local_shortcut(self):
        self.b.on_read = lambda snap: snap["tree"]["children"].append(self.b.field(snap).copy())
        self.assertEqual(self.stopped()["cause"], "ambiguous")
        self.assertFalse(any(sent for sent, *_ in self.b.reads))

    def test_unsafe_nodes_are_never_supplemented(self):
        for rule in ("protected","readonly","disabled","hidden","rich","embedded","virtual",
                     "disabled ancestor","no action","truncated","wrong automation id"):
            with self.subTest(rule=rule):
                def unsafe(snap):
                    self.b.omit(snap)
                    snap["virtualized"]=False
                    n = self.b.field(snap)
                    if rule=="rich":
                        n["children"]=[dict(role="image")]
                    elif rule=="embedded":
                        n["value"]="\ufffc"
                    elif rule=="virtual":
                        snap["visible_only"]=True
                    elif rule=="disabled ancestor":
                        snap["tree"]["states"]=["disabled"]
                    elif rule=="no action":
                        n.pop("available_actions")
                    elif rule=="wrong automation id":
                        n["automation_id"]="mismatch"
                    elif rule=="truncated":
                        snap["complete"]=False
                    else:
                        n["states"]=[rule]
                self.b.on_read = unsafe
                count=self.b.after
                if not self.b.log:
                    row=self.stopped(timeout_ms=260)
                else:
                    row=self.t.reconcile(row["action_id"],timeout_ms=260)
                self.assertGreater(self.b.after, count)
                self.assertEqual(row["effect"],"unverified")
                self.assertFalse(any(sent for sent, *_ in self.b.reads))
                self.assertTrue(self.t.paused)
                self.assertEqual(len(self.b.log),1)

    def test_timeout_after_clear_only_verifies_effect(self):
        def lost():
            raise TimeoutError("lost dispatch")
        self.b.on_send = lost
        row = self.stopped(code="unknown")
        self.stable(row)
        self.assertEqual((row["delivery"],row["review"]), ("unknown","automatic"))
        start=len(self.b.reads)
        review=self.t.reconcile(row["action_id"])
        self.stable(review,start)
        self.assertEqual(review["delivery"],"unknown")
        with self.assertRaises(d.TaskError):
            self.resume(row)
        self.t.resume(inspected=True)
        self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)

    def test_acknowledged_handoff_requires_another_stable_read(self):
        self.b.fault="input"
        row=self.stopped(code="input_conflict")
        self.stable(row)
        self.assertEqual((row["review"],row["delivery"],row["stage"]),
                         ("automatic","acknowledged","dispatch"))
        self.t.resume(inspected=True)
        self.assertTrue(self.t.paused)
        start=len(self.b.reads)
        review=self.t.reconcile(row["action_id"])
        self.stable(review,start)
        self.assertFalse(review["can_continue"])
        self.assertTrue(self.t.paused)
        start=len(self.b.reads)
        resumed=self.resume(row)
        self.stable(resumed,start)
        self.assertTrue(resumed["can_continue"])
        self.assertFalse(self.t.paused)

    def handoff(self):
        self.b.fault = "input"
        row = self.stopped(code="input_conflict")
        self.stable(row)
        self.assertEqual(row["delivery"], "acknowledged")
        return row

    def assert_retired(self, row):
        current = self.t.inspect_interruption()
        self.assertEqual((current["action_id"], current["delivery"]), (row["action_id"], row["delivery"]))
        self.assertEqual((current["retired"], current["effect"], current["can_continue"]),
                         (True, "unverified", False))
        for secret in ("field0", "Name", "runtime and parents", "replacement"):
            self.assertNotIn(secret, str(current))
        self.t.resume(inspected=True)
        for attempt in (lambda: self.t.reconcile(row["action_id"]), lambda: self.resume(row),
                        lambda: self.w.perform(FIELD, "set_value", **CLEAR)):
            with self.assertRaises(d.TaskError) as caught:
                attempt()
            self.assertEqual(caught.exception.code, "permission")
            self.assertTrue(self.t.paused)
        self.assertEqual(self.t.inspect_interruption(), current)
        self.assertEqual((len(self.b.log), self.b.values[0]), (1, ""))

    def swapped(self, *, panel=False, alias=False):
        row = self.handoff()
        win = self.t.window(*self.w.scope[:3], depth=27) if alias else self.w
        probe = dict(FIELD, name="Name")
        reader = desktop_series.FieldPanel(win, [probe]) if panel else None
        peer = self.t.window("w-10", "demo.exe", 100, title="bound").inspect()
        view = self.w.inspect()
        cursor = view.page({}, limit=1)["next_cursor"]
        self.assertTrue(cursor and view.one(FIELD)["ref_id"])
        self.b.proof = "replacement"
        if reader:
            with self.assertRaises(d.TaskError) as error:
                reader.read()
            self.assertEqual(error.exception.code, "window_changed")
        else:
            self.assertEqual(win.read_plain(probe), "")
        self.assertTrue(self.t.inspect_interruption()["retired"])
        self.assertFalse(view._current())
        self.assertIsNone(view.one(FIELD)["ref_id"])
        self.assertIsNone(self.w.latest)
        with self.assertRaises(d.TaskError) as stale:
            view.page({}, limit=1, cursor=cursor)
        self.assertEqual(stale.exception.code, "window_changed")
        self.assertTrue(peer._current())
        self.b.proof = "runtime and parents"
        self.assertEqual(self.w.read_plain(probe), "")
        self.assert_retired(row)

    def test_plain_read_retires_reused_id(self):
        self.swapped()

    def test_panel_error_also_retires_reused_id(self):
        self.swapped(panel=True)

    def test_plain_read_from_unbound_depth_alias(self):
        self.swapped(alias=True)

    def test_panel_from_unbound_depth_alias(self):
        self.swapped(panel=True, alias=True)

    def test_field_replacement_revokes_subtree_and_warm_editor_across_aliases(self):
        row = self.handoff()
        alias = self.t.window(*self.w.scope[:3], title="bound", depth=24)
        alias.inspect()
        # The subtree starts at g0, one level below the whole-window fixture.
        with patch.object(self.b, "on_read", lambda snap: snap["tree"]["children"][1].pop("value")):
            subtree = alias.inspect(subtree={"id":"g0"})
        self.assertTrue(subtree._current() and alias._subroots)
        probe = dict(FIELD, name="Name")
        desktop_series._remember_editor(alias, desktop_series._field_probe(probe), self.b.proof, "")
        self.b.proof = "replacement"
        self.assertEqual(self.w.read_plain(probe), "")
        self.assertFalse(subtree._current() or alias._subroots)
        self.assertIsNone(alias._editor_sample)
        self.assertIsNone(alias._coverage_context)
        self.assert_retired(row)

    def test_panel_creation_checks_each_field_even_without_its_own_baseline(self):
        row = self.handoff()
        fields = [dict(id="field1", proof="sibling", value="old-2"),
                  dict(id="field0", proof="replacement", value="")]
        with patch.object(self.b, "series", return_value=dict(fields=fields)):
            panel = desktop_series.FieldPanel(self.w, [dict(id="field1", name="Name"),
                dict(FIELD, name="Name", within={"name":"G0"})])
            self.assertEqual(panel.initial, {"field1":"old-2", "field0":""})
        self.assert_retired(row)

    def test_explicit_review_retires_same_target_once(self):
        row = self.handoff()
        self.b.proof = "replacement"
        review = self.t.reconcile(row["action_id"])
        self.assertEqual(review["review_error"], "window_changed")
        self.b.proof = "runtime and parents"
        self.assert_retired(row)

    def test_other_field_or_window_does_not_retire_original(self):
        row = self.handoff()
        peer = self.t.window("w-10", "demo.exe", 100, title="bound")
        view = self.w.inspect()
        for win, key in ((peer, "field0"), (self.w, "field1"), (self.w, None)):
            probe = dict(role="textfield", name="Name")
            if key:
                probe["id"] = key
            item = dict(id=key, proof="different control", value="")
            with patch.object(self.b, "series", return_value=dict(fields=[item])):
                self.assertEqual(win.read_plain(probe), "")
        with patch.object(self.b, "series", return_value=dict(fields=[
                dict(id="field0", proof=self.b.proof, value=""),
                dict(id="field1", proof="sibling", value="old-2")])):
            panel = desktop_series.FieldPanel(self.w, [dict(FIELD, name="Name"), dict(id="field1", name="Name")])
            self.b.series.return_value["fields"][1]["proof"] = "changed sibling"
            with self.assertRaises(d.TaskError) as changed:
                panel.read()
            self.assertEqual(changed.exception.code, "window_changed")
        self.assertTrue(view._current())
        self.assertFalse(self.t.inspect_interruption()["retired"])
        self.assertTrue(self.resume(row)["can_continue"])

    def test_failed_or_unattributed_read_does_not_retire_original(self):
        row = self.handoff()
        for change, code in ((dict(side_effect=TimeoutError()), "timeout"),
                             (dict(side_effect=ValueError("POLICY_DENIED")), "policy_denied"),
                             (dict(return_value={"fields":[dict(id="field0", value="")]}), "unavailable"),
                             (dict(return_value={"fields":[dict(id="field1", proof="other", value="")]}),
                              "window_changed")):
            with patch.object(self.b, "series", **change):
                with self.assertRaises(d.TaskError) as error:
                    self.w.read_plain(dict(FIELD, name="Name"))
                self.assertEqual(error.exception.code, code)
                with self.assertRaises(d.TaskError):
                    self.resume(row)
                current = self.t.inspect_interruption()
                self.assertEqual((current["retired"], current["effect"], current["review_error"]),
                                 (False, "unverified", code))
                self.assertTrue(self.t.paused)
        start = len(self.b.reads)
        resumed = self.resume(row)
        self.stable(resumed, start)
        self.assertTrue(resumed["can_continue"])

    def test_stale_panel_baseline_cannot_retire_a_later_action_on_the_same_id(self):
        self.b.proof = "former control"
        panel = desktop_series.FieldPanel(self.w, [dict(FIELD, name="Name")])
        self.b.proof = "runtime and parents"
        row = self.handoff()
        with self.assertRaises(d.TaskError) as changed:
            panel.read()
        self.assertEqual(changed.exception.code, "window_changed")
        self.assertFalse(self.t.inspect_interruption()["retired"])
        self.assertTrue(self.resume(row)["can_continue"])

    def test_lost_delivery_stays_unknown_after_editor_replacement(self):
        def lose_reply():
            raise TimeoutError()
        self.b.on_send = lose_reply
        row = self.stopped(code="unknown")
        self.assertEqual(row["delivery"], "unknown")
        self.b.proof = "replacement"
        self.assertEqual(self.w.read_plain(dict(FIELD, name="Name")), "")
        self.b.proof = "runtime and parents"
        self.assert_retired(row)
        self.assertTrue(self.t._unconfirmed_dispatch)

    def test_permission_error_allows_read_only_review_but_not_resume(self):
        def fail(item):
            raise PermissionError("denied")
        self.b.on_send=lambda: setattr(self.b,"change",fail)
        row=self.stopped()
        self.assertEqual(row["cause"],"permission")
        self.assertFalse(row["retired"])
        self.b.change=None
        start=len(self.b.reads)
        self.stable(self.t.reconcile(row["action_id"]),start)
        self.assertTrue(self.t.paused)
        with self.assertRaises(d.TaskError) as denied:
            self.resume(row)
        self.assertEqual(denied.exception.code,"permission")
        self.assertTrue(self.t.paused)
        self.b.proof="replacement"
        self.assertTrue(self.t.reconcile(row["action_id"])["retired"])
        self.assertTrue(self.t.paused and self.t.inspect_interruption()["retired"])

    def test_changed_editor_during_handback_cannot_be_restored_by_id(self):
        self.b.fault="input"
        row=self.stopped(code="input_conflict")
        self.stable(row)
        self.b.proof="replacement"
        with self.assertRaises(d.TaskError) as err:
            self.resume(row)
        self.assertEqual(err.exception.code,"verification_failed")
        self.b.proof="runtime and parents"
        self.assertTrue(self.t.inspect_interruption()["retired"])
        with self.assertRaises(d.TaskError):
            self.resume(row)
        self.assertTrue(self.t.paused)

    def signal(self, attr, changed, reason):
        def interrupt(item):
            if self.b.log:
                setattr(self.b,attr,changed)
        self.b.change=interrupt
        row=self.stopped(code="input_conflict")
        self.assertEqual((row["conflict_reason"],row["stage"]), (reason,"verify"))
        self.assertEqual(row["effect"],"unverified")
        return row

    def test_input_during_local_read(self):
        self.signal("tick",1,"input_changed")

    def test_foreground_during_local_read(self):
        self.signal("active",77,"foreground_changed")

    def test_thread_during_local_read_retires(self):
        self.assertTrue(self.signal("thread",99,"target_thread_changed")["retired"])

    def test_process_replacement_during_local_read(self):
        self.b.change=lambda item: setattr(self.b,"instance",201) if self.b.log else None
        self.assertTrue(self.stopped()["retired"])

    def test_document_replacement_during_local_read(self):
        self.b.change=lambda item: setattr(self.b,"title","other") if self.b.log else None
        self.assertTrue(self.stopped()["retired"])

    def test_no_dispatch_if_binding_consumes_stability_budget(self):
        self.b.change=lambda item: self.clock.sleep(.071)
        with self.assertRaises(d.TaskError) as err:
            self.clear(timeout_ms=200)
        self.assertEqual((err.exception.code,err.exception.info["delivery"]),("timeout","not_sent"))
        self.assertFalse(self.b.log)

    def test_late_supplement_cannot_extend_shared_deadline(self):
        def slow(item):
            if self.b.log and self.clock.now>=.130:
                self.clock.sleep(.021)
        self.b.change=slow
        row=self.stopped(timeout_ms=150)
        self.assertEqual((row["cause"],row["effect"]),("timeout","unverified"))
        self.assertGreaterEqual(len(self.b.reads),3)
        self.assertLessEqual(self.clock.now,.152)

    def test_late_supplement_in_passive_review_preserves_unknown(self):
        def lost():
            self.clock.sleep(.105)
            raise TimeoutError()
        self.b.on_send=lost
        self.b.change=lambda item: self.clock.sleep(.100) if self.b.log else None
        row=self.stopped(code="unknown",timeout_ms=200)
        self.assertEqual((row["review_error"],row["delivery"],row["samples"]),("timeout","unknown",1))
        self.assertEqual([sent for sent, *_ in self.b.reads], [0, 0] + [1])

    def test_stability_interval_starts_after_supplement(self):
        def slow(item):
            if self.b.log and self.b.after==1:
                self.clock.sleep(.075)
        self.b.change=slow
        self.stable(self.clear())
        self.assertGreaterEqual(self.b.reads[-1][1], .075+.130)

    def test_input_check_during_explicit_reconciliation(self):
        self.b.on_send=lambda: setattr(self.b, "active", 77)
        row=self.stopped(code="input_conflict")
        self.b.active=44
        self.b.change=lambda item: setattr(self.b, "tick", self.b.tick+1)
        review=self.t.reconcile(row["action_id"])
        self.assertEqual((review["review_conflict"],review["effect"]),("input_changed","unverified"))
        self.assertTrue(self.t.paused)
        with self.assertRaises(d.TaskError):
            self.resume(row)
        self.assertTrue(self.t.paused)

    def test_a_disappearing_reader_cannot_be_replaced_by_post_state(self):
        self.b.on_send=lambda: setattr(self.b,"local_fields",False)
        self.assertEqual(self.stopped()["cause"],"unavailable")
        self.assertEqual([sent for sent, *_ in self.b.reads], [0, 0])

    def test_missing_field_and_nonempty_read_stop_without_another_probe(self):
        self.b.on_send=lambda: setattr(self.b,"change",lambda item: item.update(value="  "))
        row=self.stopped()
        self.assertEqual((row["cause"],row["samples"]),("verification_failed",1))
        self.assertEqual([sent for sent, *_ in self.b.reads], [0, 0] + [1])

    def test_supplemental_read_never_reuses_a_superseded_view(self):
        self.b.on_send=lambda: setattr(self.b,"change",lambda item: self.w.inspect())
        row=self.stopped()
        self.assertEqual((row["cause"],row["effect"]),("unavailable","unverified"))
        self.assertEqual([sent for sent, *_ in self.b.reads], [0, 0] + [1])

    def test_stale_input_during_preflight_cannot_dispatch(self):
        self.b.change=lambda item: setattr(self.b,"tick",1)
        with self.assertRaises(d.TaskError) as caught:
            self.clear()
        self.assertEqual((caught.exception.code,caught.exception.info["delivery"]),("input_conflict","not_sent"))
        self.assertTrue(self.t.paused)
        self.assertFalse(self.b.log)

    def test_supplemental_failure_does_not_expose_text_in_exception_chain(self):
        import traceback
        def fail(item):
            raise OSError("sensitive field details")
        self.b.on_send=lambda: setattr(self.b,"change",fail)
        try:
            self.clear()
        except d.TaskError as exc:
            self.assertNotIn("sensitive field details", traceback.format_exc())
            self.assertNotIn("sensitive field details", str(exc.info))
            self.assertEqual(exc.info["receipt"]["effect"], "unverified")
        else:
            self.fail("unreadable field accepted")
        self.assertEqual(len(self.b.log), 1)
        self.assertTrue(self.t.paused)
