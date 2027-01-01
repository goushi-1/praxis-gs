"""Toggle via one guarded ABI 7 panel transition. No input devices."""
from copy import deepcopy
import ctypes as C
import os
import sys
import time
import unittest
from unittest.mock import Mock, patch

from test_desktop_receipts import Client, d, widget

BOX = dict(role="checkbox", name="Overlay", id="127")
ARGS = dict(where=BOX, verb="toggle", expected=False)


class AutoBox(Client):
    def __init__(self):
        super().__init__()
        self.ticket = dict(window=9, pid=100, thread=8, app="demo.exe", title="caption-proof",
                           instance="windows-proc-v1:0:200", id=127, name="Overlay", hwnd=27,
                           kind="checkbox", style=0x50000003, parent=9, ancestors=[], peers=[27],
                           rect=[10,10,50,30], checked=False, active=0, focus=0, **{"class":"Button"})
        self.gate = None
        self.reads = []
        self.phases = []
        self.calls = []
        self.writes = []
        self.send = Mock(side_effect=AssertionError("no generic toggle or reference write"))

    def window_title(self, hwnd):
        return self.title

    def snapshot(self, hwnd, depth, root, ms):
        data = super().snapshot(hwnd, depth, root, ms)
        box = widget("checkbox", "Overlay", "127", states=["checked"] if self.ticket["checked"] else [],
                     ref_id="@"+data["snapshot_id"]+":e4", available_actions=["Toggle"])
        data["tree"]["children"].append(box)
        if self.fault == "duplicate":
            data["tree"]["children"].append(widget("group","Other","127"))
        if self.fault == "virtual":
            data["visible_only"] = True
        if self.fault == "mixed":
            box["states"] = ["mixed"]
        if self.fault == "rollback" and len(self.reads) == 2:
            self.ticket["checked"] = False
            box["states"] = []
        if self.fault == "missing_state":
            box.pop("states")
        return data

    def series(self, scope, mode, payload, pulse=None):
        self.calls.append(mode)
        row, = payload["rows"]
        if mode in (0,4):
            self.reads.append(time.perf_counter())
            result = deepcopy(self.ticket)
            if self.fault == "contradiction":
                result["checked"] = True
            if self.fault == "missing":
                result.pop("checked")
            if self.fault == "replaced" and self.writes:
                result["hwnd"] += 1
            return dict(targets=[result])
        if mode != 1 or row["target"] != self.ticket or row["hwnd"] != 27:
            raise AssertionError("missing original ticket")
        for phase in range(3):
            if self.gate is not None:
                self.gate(phase)
            self.phases.append(phase)
            if pulse(0,phase) != 1 or (phase == 1 and row["target"] != self.ticket):
                raise OSError("refused")
            if phase == 1:
                self.ticket["checked"] = row["want"]
                self.writes.append(row["want"])
                if self.fault == "lost":
                    raise TimeoutError()
        if self.fault == "input":
            self.tick += 1
        return dict(writes=True if self.fault=="incorrect" else 1, targets=[deepcopy(self.ticket)])


class Toggle(unittest.TestCase):
    def setUp(self):
        self.b = AutoBox()
        self.t = self.enterContext(d.DesktopTask(write=True,backend=self.b))
        self.w = self.t.window("w-9","demo.exe",100,title="bound")

    def tearDown(self):
        self.b.activate.assert_not_called()
        self.b.send.assert_not_called()

    def run_toggle(self, expected=False, **options):
        return self.w.toggle(BOX, mode="background", expected=expected, **options)

    def stop(self, code=None, fn=None):
        with self.assertRaises(d.TaskError) as caught:
            (fn or self.run_toggle)()
        if code:
            self.assertEqual(caught.exception.code,code)
        self.assertEqual(self.b.writes,[])
        return caught.exception.info

    def test_default_only_plans(self):
        self.t.write=False
        self.assertEqual(self.w.toggle(BOX,expected=False)["status"],"planned")
        self.assertEqual(self.w.capability(**ARGS)["status"],"permission")
        self.stop("permission")
        self.assertFalse(self.b.calls)

    def test_projected_batch_reuses_one_view_native_pending(self):
        self.assertEqual(self.w.capability(**ARGS)["status"],"available")
        view=self.w.inspect()
        n=len(self.b.observations)
        response=self.w.capabilities([ARGS]*256,view=view)
        self.assertEqual((len(self.b.observations),self.b.calls),(n,[]))
        self.assertEqual(len(response["items"]),256)
        self.assertTrue(all(r["native_check_pending"] for r in response["items"]))

    def test_request_and_projection_have_same_policy(self):
        for extra in (dict(mode="foreground"),dict(value=True),dict(where={"id":"127"}),
                      dict(expected=0),dict(expected=None),dict(plain=True)):
            with self.subTest(extra=extra):
                req={**ARGS,"mode":"background",**extra}
                self.assertNotEqual(self.w.capability(**req)["status"],"available")
                self.assertNotEqual(self.w.capabilities([req])["items"][0]["status"],"available")
                self.stop(fn=lambda:self.w.perform(**req))

    def test_no_callbacks(self):
        boom=Mock(side_effect=AssertionError)
        for extra in (dict(expect={"states":["checked"]}),dict(before_send=boom),
                      dict(verify=boom),dict(local=True),dict(observe=BOX)):
            self.stop("policy_denied", lambda:self.w.perform(**ARGS,mode="background",**extra))
        boom.assert_not_called()

    def test_mismatched_expected_never_dispatches(self):
        self.b.ticket["checked"]=True
        self.stop("window_changed")
        self.assertEqual(self.b.calls,[])

    def test_global_identity_required(self):
        for fault in ("duplicate","mixed","virtual"):
            with self.subTest(fault=fault):
                self.b.fault=fault
                self.stop()
                self.assertFalse(self.b.calls)

    def test_bad_native_checkbox_or_owner(self):
        for key,val in (("style",0x50000006),("parent",88),("pid",2),("hwnd",None),
                        ("thread",11),("window",2),("rect",[10,10,60,35]),("instance","old"),
                        ("class","custom"),("checked",0)):
            with self.subTest(key=key), patch.dict(self.b.ticket,{key:val}):
                self.stop("unavailable")
                self.assertNotIn(1,self.b.calls)

    def test_unknown_state_does_not_prove_off(self):
        self.b.fault="missing"
        self.stop("unavailable")
        self.assertNotIn(1,self.b.calls)

    def test_disagreement_is_not_a_transition(self):
        self.b.fault="contradiction"
        self.stop("window_changed")

    def test_two_explicit_inversions_stable_receipt(self):
        for old in (False,True):
            self.b.reads.clear()
            row=self.run_toggle(expected=old)["receipt"]
            self.assertEqual((row["delivery"],row["verb"],row["effect"],row["can_continue"]),
                             ("confirmed","uncheck" if old else "check","verified",True))
            self.assertGreaterEqual(row["samples"],2)
            self.assertGreaterEqual(self.b.reads[-1]-self.b.reads[1],.13)
            self.assertNotIn(self.b.ticket["name"],str(row))
        self.assertEqual((self.b.writes,self.b.phases),([True,False],[0,1,2]*2))

    def test_revoked_authorization_at_native_gate(self):
        self.b.gate=lambda i:setattr(self.t,"write",False) if i==1 else None
        info=self.stop("permission")
        self.assertFalse(info["dispatch_started"])

    def test_input_change_before_gate(self):
        self.b.gate=lambda i:setattr(self.b,"tick",3) if i==1 else None
        info=self.stop("input_conflict")
        self.assertEqual(info["delivery"],"not_sent")
        self.assertTrue(self.t.paused)

    def test_native_loss_is_unknown_even_when_checked(self):
        self.b.fault="lost"
        with self.assertRaises(d.TaskError):
            self.run_toggle()
        row=self.t.inspect_interruption()
        self.assertEqual(row["delivery"],"unknown")
        self.assertTrue(self.b.ticket["checked"])
        with self.assertRaises(d.TaskError):
            self.t.resume_verified(row["action_id"],inspected=True,control_returned=True)
        self.t.resume(inspected=True)
        self.assertTrue(self.t.paused)
        self.assertEqual(self.b.writes,[True])

    def test_incomplete_native_ack_is_unknown(self):
        self.b.fault="incorrect"
        with self.assertRaises(d.TaskError) as caught:
            self.run_toggle()
        self.assertEqual(caught.exception.info["delivery"],"unknown")
        self.assertEqual(self.b.writes,[True])

    def test_no_stable_budget_no_send(self):
        self.stop("timeout",lambda:self.run_toggle(timeout_ms=125))

    def test_rollback_stops_and_does_not_replay(self):
        self.b.fault="rollback"
        with self.assertRaises(d.TaskError) as caught:
            self.run_toggle()
        self.assertEqual(caught.exception.info["delivery"],"acknowledged")
        self.assertTrue(self.t.paused)
        self.assertEqual(self.b.writes,[True])

    def test_replaced_control_cannot_unlock(self):
        self.b.fault="replaced"
        with self.assertRaises(d.TaskError):
            self.run_toggle()
        row=self.t.inspect_interruption()
        self.assertTrue(row["retired"])
        self.b.fault=None
        with self.assertRaises(d.TaskError):
            self.t.resume_verified(row["action_id"], inspected=True,control_returned=True)
        self.assertTrue(self.t.paused)
        self.assertEqual(self.b.writes,[True])

    def test_post_dispatch_conflict_requires_handover(self):
        self.b.fault="input"
        with self.assertRaises(d.TaskError):
            self.run_toggle()
        row=self.t.inspect_interruption()
        self.assertEqual((row["delivery"],row["effect"]),("acknowledged","verified"))
        self.t.resume(inspected=True)
        self.assertTrue(self.t.paused)
        result=self.t.resume_verified(row["action_id"],inspected=True,control_returned=True)
        self.assertTrue(result["can_continue"])
        self.assertEqual(self.b.writes,[True])


@unittest.skipUnless(sys.platform=="win32" and os.getenv("GS_DESKTOP_LIVE_TEST")=="1","own disposable pair only")
class LiveToggle(unittest.TestCase):
    def test_binary_transitions_one_notification_each_no_activation(self):
        from test_desktop_readonly_review import ExactTitleWindows
        with ExactTitleWindows.pair(self) as (task,root,_,_,pair,a,b,_,finish):
            w,other=task.attach_exact(pair[a]),task.attach_exact(pair[b])
            user=C.WinDLL("user32",winmode=0x800)
            user.IsDlgButtonChecked.argtypes=[C.c_void_p,C.c_int]
            target=dict(role="checkbox",id="102",name="Preview")
            with patch.object(task.backend,"series",wraps=task.backend.series) as spy:
                for old in (False,True):
                    self.assertEqual(user.IsDlgButtonChecked(w.hwnd,102),int(old))
                    result=w.toggle(target,expected=old,mode="background")
                    self.assertEqual(result["delivery"],"confirmed")
                    self.assertGreaterEqual(result["receipt"]["samples"],2)
                    self.assertEqual(user.IsDlgButtonChecked(w.hwnd,102),int(not old))
                    self.assertEqual(user.IsDlgButtonChecked(other.hwnd,102),0)
                self.assertEqual(sum(call.args[1]==1 for call in spy.call_args_list),2)
            finish()
            self.assertEqual((root/"A.events").read_text().splitlines(),
                             ["102/A-Preview/1/2/2","102/A-Preview/0/2/2"])
            self.assertFalse((root/"B.events").exists())
