"""A journal hook may run arbitrary application code before the one allowed send."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_desktop_task import d, f
from test_desktop_receipts import Client
from test_desktop_direct import Direct
from test_desktop_dispatch import Q, EDIT as CHANGE, RecycledSlot, series


FIELD = dict(role="textfield", id="field0", name="Name")
EDIT = dict(where=FIELD, verb="set_value", expected="old-1", value="new", plain=True)


class Controls(Client):
    def __init__(self):
        super().__init__()
        self.instances = [(42, 9), (42, 31), (42, 118)]
        self.kind = "button"
        self.after_read = None

    def control_identity(self, view, path, remaining):
        return tuple(self.instances)

    def snapshot(self, *args):
        snap = super().snapshot(*args)
        target = snap["tree"]["children"][-1]
        target.update(role=self.kind, available_actions=["Toggle" if self.kind=="checkbox" else "Click"],
                      states=["checked"] if self.log and self.kind=="checkbox" else [])
        if self.after_read:
            self.after_read(snap["tree"]["children"][0])
        return snap


class Continuity(unittest.TestCase):
    def setup_window(self, provider=None):
        self.b = provider or Controls()
        self.t = self.enterContext(d.DesktopTask(write=True,backend=self.b))
        self.w = self.t.window("w-9","demo.exe",100)
        if isinstance(self.b.activate, Mock):
            self.addCleanup(self.b.activate.assert_not_called)

    def veto(self, hook, **kwargs):
        with self.assertRaises(d.TaskError) as caught:
            self.w.perform(**kwargs, mode="background", before_send=hook)
        info = caught.exception.info
        self.assertEqual((info["dispatch_started"],info["delivery"],self.b.log), (False,"not_sent",[]))
        self.assertFalse(info["receipt"]["dispatch_started"])
        return info

    def test_button_same_projection_new_instance(self):
        self.setup_window()
        issue = self.veto(lambda: self.b.instances.__setitem__(-1,(42,999)),
                          where={"id":"menu"}, verb="click", verify=lambda _:True)
        self.assertEqual(issue["code"],"window_changed")

    def test_checkbox_same_projection_replaced_ancestor(self):
        self.setup_window()
        self.b.kind = "checkbox"
        issue = self.veto(lambda: self.b.instances.__setitem__(1,(42,199)),
                          where={"id":"menu"}, verb="check")
        self.assertEqual(issue["code"],"window_changed")

    def test_absent_or_malformed_proof_cannot_fall_back_to_projection(self):
        self.setup_window()
        for proof in (None, (), ((42, 1), ()), ((42, 1), (42, 1)), ("control",)):
            with self.subTest(proof=proof), patch.object(self.b, "control_identity", return_value=proof):
                hook = Mock()
                self.veto(hook,where={"id":"menu"},verb="click",verify=lambda _:True)
                hook.assert_not_called()

    def test_last_probe_unavailable_after_hook(self):
        self.setup_window()
        self.veto(self.b.instances.clear,where={"id":"menu"},verb="click",verify=lambda _:True)

    def test_stable_checkbox_uses_new_reference_once(self):
        self.setup_window()
        self.b.kind = "checkbox"
        result = self.w.perform({"id":"menu"},"check",mode="background",before_send=lambda:None)
        self.assertEqual(result["delivery"],"confirmed")
        self.assertEqual(self.b.log,[("@s2:e3",d.KINDS["check"],False)])

    def test_full_edit_rechecks_value_and_keeps_external_update(self):
        self.setup_window()
        info = self.veto(lambda:self.b.values.__setitem__(0,"external"), **EDIT,local=False)
        self.assertEqual((info["code"],self.b.values[0]),("window_changed","external"))

    def test_old_value_check_with_custom_effect_and_observe(self):
        self.setup_window(Direct())
        callback = Mock(return_value=True)
        self.veto(lambda:self.b.values.__setitem__(0,"external"),**EDIT,observe=FIELD,verify=callback)
        self.assertEqual(self.b.values[0],"external")
        callback.assert_not_called()

    def test_local_proof_change_prevents_edit(self):
        self.setup_window(Direct())
        self.veto(lambda:setattr(self.b,"group","different"),**EDIT,local=True)
        self.assertFalse(self.b.sent)

    def test_local_callback_can_still_commit_once(self):
        self.setup_window(Direct())
        result = self.w.perform(**EDIT, mode="background", local=True, before_send=lambda:None)
        self.assertEqual((result["delivery"],self.b.values[0],len(self.b.log)),("confirmed","new",1))

    def test_same_text_different_editor(self):
        self.setup_window()
        self.veto(lambda:self.b.instances.__setitem__(-1,(42,999)),**EDIT,local=False)

    def test_changed_editor_or_ancestor_conditions(self):
        for mutate in (lambda p:p.update(states=["disabled"]),
                       lambda p:p["children"][1].update(states=["readonly"]),
                       lambda p:p["children"][1].update(children=[{"role":"image"}]),
                       lambda p:p["children"][1].update(available_actions=[])):
            with self.subTest(mutate=mutate):
                self.setup_window()
                self.veto(lambda:setattr(self.b,"after_read",mutate),**EDIT,local=False)

    def test_deadline_includes_final_identity_read(self):
        self.setup_window()
        now = [100.]
        def slow():
            now[0] += .31
        with patch.object(d.time,"perf_counter",side_effect=lambda:now[0]):
            issue = self.veto(slow,**EDIT,timeout_ms=300,local=False)
        self.assertEqual(issue["code"],"timeout")

    def test_real_journal_reservation_cancelled_without_advancing_dependency(self):
        self.setup_window()
        path = Path(self.enterContext(tempfile.TemporaryDirectory()))/"plan.json"
        steps = f.renames([(FIELD,"old-1","new"),(dict(FIELD,id="field1"),"old-2","later")])
        steps[1]["needs"] = ["1"]
        replace = os.replace
        seen = []
        def changed(src,dst):
            replace(src,dst)
            if Path(dst)==path and "pending" in json.loads(path.read_bytes())["steps"].values():
                seen.append(True)
                self.b.values[0]="external"
        with patch.object(f.os,"replace",side_effect=changed):
            report=f.batch(self.w,steps,path,apply=True)
        self.assertEqual((report["status"],report["writes"],seen),("paused",0,[True]))
        self.assertEqual((report["failures"]["1"]["delivery"],report["failures"]["1"]["dispatch_started"]),
                         ("not_sent",False))
        self.assertEqual((self.b.values,self.b.log),(["external","old-2"],[]))
        self.assertFalse(json.loads(path.read_bytes())["steps"])
        self.assertFalse(report["checkpoints"])


@unittest.skipUnless(sys.platform=="win32" and os.getenv("GS_DESKTOP_LIVE_TEST")=="1",
                     "opt-in disposable Windows pair")
class NativeContinuity(unittest.TestCase):
    def exercise(self, kind, *, batch=False, stable=False, local=False):
        from test_desktop_readonly_review import ExactTitleWindows

        with ExactTitleWindows.pair(self, plain_editor=True) as fixture:
            task, folder, proc, _, pair, a, b, wait, finish = fixture
            win, peer = task.attach_exact(pair[a]), task.attach_exact(pair[b])
            where = dict(button=dict(id="101",name="Count",role="button"),
                         checkbox=dict(id="102",name="Preview",role="checkbox"),
                         text=dict(id="122",name="",role="textfield"))[kind]
            verb = dict(button="click", checkbox="check", text="set_value")[kind]
            edit = kind == "text"
            req = dict(expected="baseline",value="new",plain=True,local=local) if edit else {}
            count = []

            def events(key):
                file = folder/key
                return file.read_text().splitlines() if file.exists() else []

            def hook():
                count.append(1)
                self.assertIsNone(proc.poll())
                if stable:
                    return
                if edit:
                    (folder/"gate-revise").touch()
                    wait("gate-revised")
                else:
                    if kind == "checkbox":
                        (folder/"gate-check").touch()
                    (folder/"gate-swap").touch()
                    wait("gate-swapped")
                    old, new = (folder/"gate-swapped").read_text().split("/")
                    self.assertNotEqual(old,new)

            if kind == "button":
                req["verify"] = lambda _:len(events("A.events")) == 1
            with patch.object(task.backend,"send",wraps=task.backend.send) as send, \
                    patch.object(task.backend,"activate",wraps=task.backend.activate) as activate:
                if batch:
                    plan = folder/"changes.json"
                    step = (f.renames([(where,"baseline","new")])[0] if edit else
                            dict(id="1",where=where,verb=verb,observe=where,expect={"states":["checked"]}))
                    replace = os.replace

                    def persist(tmp,dest):
                        replace(tmp,dest)
                        if Path(dest)==plan and "pending" in json.loads(plan.read_bytes())["steps"].values():
                            hook()
                    with patch.object(f.os,"replace",side_effect=persist):
                        result = f.batch(win,[step],plan,apply=True)
                    self.assertEqual((result["writes"],result["status"]),(0,"paused"))
                    self.assertFalse(result["checkpoints"] or json.loads(plan.read_bytes())["steps"])
                    info = result["failures"]["1"]
                elif stable:
                    result = win.perform(where,verb,mode="background",before_send=hook,**req)
                    self.assertEqual((result["status"],result["delivery"]),("verified","confirmed"))
                else:
                    with self.assertRaises(d.TaskError) as err:
                        win.perform(where,verb,mode="background",before_send=hook,**req)
                    info = err.exception.info
                self.assertEqual(count, [1], None if stable else {
                    k:info.get(k) for k in ("code", "delivery", "stage", "conflict_reason", "dispatch_started")})
                if not stable:
                    self.assertEqual((info["code"],info["delivery"],info["dispatch_started"]),
                                     ("window_changed","not_sent",False))
                self.assertEqual(send.call_count,int(stable))
                activate.assert_not_called()
                self.assertEqual(peer.inspect().one({"id":"122"})["value"],"baseline")
                if edit:
                    self.assertEqual(win.inspect().one(where)["value"],"new" if stable else "external")
                elif kind=="checkbox":
                    self.assertEqual("checked" in win.inspect().one(where)["states"],stable)
                finish()
                self.assertFalse(events("B.events") or events("B.edits"))
                self.assertEqual(events("A.edits"),(["3"] if stable else ["8"]) if edit else [])
                self.assertEqual(len(events("A.events")),int(stable and not edit))
                self.assertNotIn("replacement","".join(events("A.events")))

    def test_button_recreated_before_send(self):
        self.exercise("button")

    def test_checkbox_recreated_during_checkpoint(self):
        self.exercise("checkbox",batch=True)

    def test_stable_checkbox(self):
        self.exercise("checkbox",stable=True)

    def test_stable_button(self):
        self.exercise("button",stable=True)

    def test_external_text_during_checkpoint(self):
        self.exercise("text",batch=True)

    def test_external_text_before_full_edit(self):
        self.exercise("text")

    def test_external_text_before_local_edit(self):
        self.exercise("text",local=True)

    def test_stable_full_edit(self):
        self.exercise("text",stable=True)

    def record_change(self, phase):
        from test_desktop_readonly_review import ExactTitleWindows

        with ExactTitleWindows.pair(self, plain_editor=True) as fixture:
            task, folder, _, _, pair, a, b, wait, finish = fixture
            win, peer = (task.attach_exact(pair[x]) for x in (a, b))
            where = dict(id="122", name="", role="textfield")

            def row():
                return "fixture", "B" if (folder/"row-switched").exists() else "A"

            panel = series.FieldPanel(win, [where], record_identity=row)
            name = "snapshot" if phase == "snapshot" else "series"
            read = getattr(task.backend, name)
            armed = False

            def hook():
                nonlocal armed
                armed = True

            def synchronized(*args, **kwargs):
                nonlocal armed
                if armed and (name == "snapshot" or args[1] == 3):
                    armed = False
                    (folder/"gate-row").touch()
                    wait("row-switched")
                return read(*args, **kwargs)

            with patch.object(task.backend, name, side_effect=synchronized), \
                    patch.object(task.backend, "send", wraps=task.backend.send) as send, \
                    patch.object(task.backend, "activate", wraps=task.backend.activate) as activate:
                with self.assertRaises(d.TaskError) as err:
                    win.perform(where, "set_value", expected="baseline", value="new", plain=True,
                                mode="background", field_panel=panel, before_send=hook)
                info = err.exception.info
                self.assertEqual((info["code"], info["delivery"], info["dispatch_started"]),
                                 ("window_changed", "not_sent", False))
                self.assertEqual(row(), ("fixture", "B"))
                send.assert_not_called()
                activate.assert_not_called()
                self.assertEqual([w.inspect().one(where)["value"] for w in (win, peer)],
                                 ["baseline", "baseline"])
                finish()
                self.assertFalse(list(folder.glob("*.row-edits")) or list(folder.glob("*.edits")))

    def test_record_rebound_during_full_snapshot(self):
        self.record_change("snapshot")

    def test_record_rebound_during_local_probe(self):
        self.record_change("field")


class BusinessBinding(unittest.TestCase):
    def setUp(self):
        self.b = RecycledSlot()
        self.task = self.enterContext(d.DesktopTask(backend=self.b, write=True))
        self.win = self.task.window("w-9", "demo.exe", 100)
        self.panel = series.FieldPanel(self.win, [Q], record_identity=self.b.identity_from_model)

    def exercise(self, obj, name, change, *, code="window_changed"):
        original = getattr(obj, name)
        fired = False

        def read(*args, **kwargs):
            nonlocal fired
            value = original(*args, **kwargs)
            if name == "series":
                self.assertEqual(args[1], 3)
            if not fired:
                fired = True
                change()
            return value

        def hook():
            self.enterContext(patch.object(obj, name, side_effect=read))

        def write():
            return self.win.perform(Q, "set_value", field_panel=self.panel, mode="background",
                                    before_send=hook, **CHANGE)

        if code is None:
            result = write()
            self.assertEqual((result["status"], len(self.b.log)), ("verified", 1))
            self.assertEqual(self.b.rows, {"A":["new"], "B":["old-1"]})
        else:
            with self.assertRaises(d.TaskError) as err:
                write()
            info = err.exception.info
            self.assertEqual((info["code"], info["delivery"], info["dispatch_started"]),
                             (code, "not_sent", False))
            self.assertFalse(self.b.log or self.b.sent)
            self.assertEqual(self.b.rows, {"A":["old-1"], "B":["old-1"]})
        self.assertTrue(fired)

    def test_change_during_refresh(self):
        self.exercise(self.b, "snapshot", lambda: self.b.show("B"))

    def test_change_during_local_probe(self):
        self.exercise(self.b, "series", lambda: self.b.show("B"))

    def test_change_at_document_recheck(self):
        self.exercise(self.win, "_dispatch_identity", lambda: self.b.show("B"))

    def test_new_document_with_unchanged_row(self):
        self.exercise(self.b, "series", lambda: setattr(self.b, "document", "another"))

    def test_identity_lost_at_final_read(self):
        self.exercise(self.win, "_dispatch_identity", lambda: setattr(self.b, "document", None),
                      code="unavailable")

    def test_stable_binding(self):
        self.exercise(self.b, "series", lambda: None, code=None)
