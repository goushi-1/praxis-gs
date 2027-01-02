"""Application navigation inputs only go to an offline backend."""
import time
import unittest

from test_desktop_receipts import Client, d, FIELD, EDITOR


class Focus(Client):
    def __init__(self):
        super().__init__()
        self.active=9
        self.handle=71
        self.focus_samples=[]
        self.chords=[]
        self.on_focus=None

    def window_title(self, hwnd):
        assert hwnd == 9
        return self.title

    def keyboard_focus(self,scope):
        self.focus_samples.append(scope)
        if self.on_focus:
            self.on_focus(len(self.focus_samples))
        return self.handle

    def snapshot(self,*args):
        data=super().snapshot(*args)
        groups=data["tree"]["children"]
        first=groups[0]["children"][1]
        second=groups[1]["children"][1]
        if self.fault!="dual":
            second["states"]=[]
        if len(self.observations)>1:
            if self.fault=="steal":
                first["states"],second["states"]=[],["focused"]
            elif self.fault=="text":
                first["value"]="another record"
            elif self.fault=="ancestor":
                groups[0]["name"]="another group"
        if self.fault=="virtual":
            data["visible_only"]=True
        return data

    def send(self,scope,ref,a,headed):
        self.chords.append((a.key,tuple(a.modifiers[i] for i in range(a.count))))
        return super().send(scope,ref,a,headed)


class ApplicationKeys(unittest.TestCase):
    def setUp(self):
        self.b=Focus()
        self.task=self.enterContext(d.DesktopTask(write=True,backend=self.b))
        self.w=self.task.window("w-9","demo.exe",100,title="bound")
        self.task.allow_foreground(self.w,actions=["key"],authorized=True)

    def tearDown(self):
        self.b.activate.assert_not_called()

    def press(self,combo="ctrl+pagedown",**extra):
        return self.w.press(FIELD,combo,mode="foreground",observe=EDITOR,expect={"selected":True},**extra)

    def denied(self,fn=None):
        with self.assertRaises(d.TaskError) as ctx:
            (fn or self.press)()
        self.assertFalse(self.b.log)
        self.assertEqual(ctx.exception.info["delivery"],"not_sent")
        return ctx.exception

    def test_preview_has_no_input_and_no_authority(self):
        self.task.write=False
        self.assertEqual(self.w.press(FIELD,"F10")["status"],"planned")
        self.assertEqual(self.denied().code,"permission")
        self.assertFalse(self.b.focus_samples)

    def test_batch_navigation_projects_no_native_presses(self):
        keys=["pageup","pagedown","shift+pageup"]+["F"+str(i) for i in range(1,13)]
        requests=[dict(verb="key",where=FIELD,mode="foreground",value=k) for k in keys]
        report=self.w.capabilities(requests)
        self.assertEqual([r["status"] for r in report["items"]],["available"]*len(keys))
        self.assertTrue(all(r["requires_verifier"] and r["native_check_pending"] for r in report["items"]))
        self.assertEqual(len(self.b.observations),1)
        self.assertFalse(self.b.focus_samples or self.b.log)

    def test_verified_single_chord(self):
        result=self.press("Ctrl+PageDown")
        self.assertEqual(result["delivery"],"confirmed")
        self.assertEqual((self.b.log,self.b.chords),([("@s2:e1",14,True)],[(b"pagedown",(1,))]))
        self.assertEqual(self.b.focus_samples,[self.w.scope]*3)
        self.assertGreaterEqual(result["receipt"]["samples"],2)

    def test_blocked_combinations_including_supersets(self):
        for combo in ("alt+F4","ctrl+F4","shift+alt+f4","ctrl+shift+alt+F4",
                      "ctrl+shift+escape","shift+ctrl+escape"):
            with self.subTest(combo=combo):
                req=dict(verb="key",where=FIELD,mode="foreground",value=combo)
                self.assertEqual(self.w.capability(**req)["code"],"blocked_shortcut")
                self.assertEqual(self.w.capabilities([req])["items"][0]["code"],"blocked_shortcut")
                self.assertEqual(self.denied(lambda:self.press(combo)).code,"policy_denied")

    def test_unsupported_not_sent(self):
        for combo in ("F13","ctrl+ctrl+F9","meta+f4","alt+tab","Delete","Backspace","shift+delete"):
            with self.subTest(combo=combo):
                self.denied(lambda:self.press(combo))

    def test_no_callbacks_or_no_evidence(self):
        self.denied(lambda:self.w.perform(FIELD,"key",mode="foreground",value="f3",verify=lambda _:True))
        self.denied(lambda:self.w.press(FIELD,"f3",mode="foreground"))

    def test_foreground_required_not_activated(self):
        self.b.active=44
        self.denied()

    def test_cannot_target_background(self):
        self.b.active=44
        self.denied(lambda:self.w.perform(FIELD,"key",mode="background",value="f11",
                                          observe=EDITOR,expect={"selected":True}))

    def test_unbound_document(self):
        free=self.task.window("w-9","demo.exe",100)
        self.task.allow_foreground(free,actions=["key"],authorized=True)
        self.denied(lambda:free.press(FIELD,"f1",mode="foreground",observe=EDITOR,expect={"selected":True}))

    def test_ambiguous_focus(self):
        self.b.fault="dual"
        self.denied()

    def test_virtualized_target(self):
        self.b.fault="virtual"
        self.denied()

    def test_focus_stolen_between_snapshots(self):
        self.b.fault="steal"
        self.denied()

    def test_same_control_text_changes(self):
        self.b.fault="text"
        self.denied()

    def test_different_parent(self):
        self.b.fault="ancestor"
        self.denied()

    def test_late_native_focus_change(self):
        self.b.on_focus=lambda i:setattr(self.b,"handle",72) if i==2 else None
        self.assertEqual(self.denied().code,"window_changed")

    def test_reused_slot_runtime_replaced(self):
        self.b.on_focus=lambda i:self.b.runtime_nodes.update({(self.w.scope,()):(42,179)}) if i==1 else None
        self.assertEqual(self.denied().code,"window_changed")

    def test_input_changed_at_final_probe(self):
        self.b.on_focus=lambda i:setattr(self.b,"tick",1) if i==2 else None
        self.assertEqual(self.denied().code,"input_conflict")

    def test_grant_revoked_at_final_probe(self):
        self.b.on_focus=lambda i:self.task.grants.clear() if i==2 else None
        self.assertEqual(self.denied().code,"permission")

    def test_pending_during_last_read(self):
        self.b.on_focus=lambda i:self.task.counts.update(save_pending=1) if i==2 else None
        self.denied()
        self.assertEqual(self.task.counts["save_pending"],1)

    def test_no_late_dispatch(self):
        self.b.on_focus=lambda i:time.sleep(.18) if i==2 else None
        self.assertEqual(self.denied(lambda:self.press(timeout_ms=250)).code,"timeout")

    def test_missing_receipt_not_replayed(self):
        def lost():
            raise TimeoutError()
        self.b.on_send=lost
        with self.assertRaises(d.TaskError) as exc:
            self.press()
        self.assertEqual(exc.exception.info["delivery"],"unknown")
        self.task.resume(inspected=True)
        self.assertTrue(self.task.paused)
        self.assertEqual(len(self.b.log),1)
