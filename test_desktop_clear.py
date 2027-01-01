"""A clear has one exact endpoint and the existing plain field receipt."""
import os
import sys
import unittest
from unittest.mock import Mock, patch

from test_desktop_plain_effects import Clock, LocalClient
from test_desktop_receipts import FIELD, d


class Clear(unittest.TestCase):
    def setUp(self):
        self.time = Clock()
        self.enterContext(patch.object(sys.modules["desktop_receipt"],"time",self.time))
        self.b = LocalClient(self.time)
        self.t = self.enterContext(d.DesktopTask(write=True, backend=self.b))
        self.w = self.t.window("w-9","demo.exe",100,title="bound")
        self.req = dict(where=FIELD, verb="clear", expected="old-1", plain=True)
        self.addCleanup(self.b.activate.assert_not_called)

    def tearDown(self):
        self.assertLessEqual(len(self.b.log),1)
        self.assertEqual(self.b.values[1],"old-2")

    def clear(self, **options):
        return self.w.clear(FIELD, **{"plain":True,"expected":"old-1","mode":"background",**options})

    def denied(self, operation, code=None):
        with self.assertRaises(d.TaskError) as caught:
            operation()
        if code:
            self.assertEqual(caught.exception.code,code)
        self.assertEqual(caught.exception.info["delivery"],"not_sent")
        self.assertEqual(self.b.log, [])
        return caught.exception.info

    def test_default_is_read_only(self):
        self.t.write=False
        self.assertEqual(self.w.clear(FIELD,plain=True,expected="old-1")["status"],"planned")
        self.assertIsNone(self.t.last_receipt())
        self.assertEqual(self.w.capability(**self.req)["status"],"permission")
        self.denied(self.clear,"permission")

    def test_preview_reuses_view_execution_rechecks(self):
        self.assertEqual(self.w.capability(**self.req)["status"],"available")
        view = self.w.inspect()
        reads = len(self.b.observations)
        plan = self.w.capabilities([self.req]*256,view=view)
        self.assertEqual([x["status"] for x in plan["items"]],["available"]*256)
        self.assertEqual((len(self.b.observations),self.b.log),(reads,[]))
        self.b.values[0] = "external"
        self.denied(self.clear,"window_changed")
        self.assertEqual(self.b.values[0],"external")

    def test_stable_exact_blank_and_full_receipt(self):
        result = self.clear()
        row = result["receipt"]
        self.assertEqual(row,self.t.last_receipt())
        self.assertEqual((row["delivery"],row["effect"],row["verb"]),("confirmed","verified","set_value"))
        self.assertTrue(row["can_continue"])
        self.assertEqual((row["business"],row["persistence"]), ("not_checked","not_checked"))
        self.assertGreaterEqual(row["samples"],2)
        self.assertGreaterEqual(self.b.reads[-1][1]-self.b.reads[1][1],.13)
        self.assertEqual((len(self.b.log), self.b.log[0][1:],self.b.values[0]), (1,(4,False),""))
        for secret in ("old-1", self.b.proof):
            self.assertNotIn(secret, str(result))

    def test_clear_spaces_is_a_real_action(self):
        self.b.values[0] = "   "
        result = self.w.perform(FIELD,"clear",expected="   ",plain=True,mode="background")
        self.assertEqual((result["status"],self.b.values[0],len(self.b.log)),("verified","",1))
        self.assertEqual(result["receipt"], self.t.last_receipt())
        self.assertEqual(result["receipt"]["verb"], "set_value")

    def test_already_exactly_empty_never_sends(self):
        self.b.values[0] = ""
        result = self.clear(expected="")
        self.assertEqual((result["status"], result["delivery"]), ("already","not_sent"))
        self.assertFalse(result["receipt"]["dispatch_started"] or self.b.log)

    def test_absent_old_text_is_not_a_blank(self):
        read=self.b.snapshot
        for missing in (True,False):
            def no_value(*args):
                snap=read(*args)
                if missing:
                    self.b.omit(snap)
                else:
                    self.b.field(snap)["value"]=None
                return snap
            with self.subTest(missing=missing), patch.object(self.b,"snapshot",side_effect=no_value):
                self.denied(lambda:self.clear(expected=""),"unavailable")
        self.assertEqual(self.b.values[0],"old-1")

    def test_forbid_different_payload_callback_and_route(self):
        callback=Mock(side_effect=AssertionError)
        for extra in (dict(value=""),dict(value="other"),dict(expect={"value":""}),
                      dict(before_send=callback),dict(local=True),dict(verify=callback),
                      dict(mode="foreground"),dict(observe=FIELD)):
            with self.subTest(extra=list(extra)):
                self.denied(lambda:self.w.perform(**{**self.req,"mode":"background",**extra}),"policy_denied")
        callback.assert_not_called()
        for option in (dict(mode="foreground"),dict(value="other")):
            r={**self.req,**option}
            self.assertEqual(self.w.capability(**r)["status"],"policy_denied")
            self.assertEqual(self.w.capabilities([r])["items"][0]["status"],"policy_denied")

    def test_title_and_unique_independent_id_required(self):
        free = self.t.window("w-10","demo.exe",100)
        self.denied(lambda:free.perform(**self.req,mode="background"),"unavailable")
        self.b.field_ids[1]="field0"
        self.assertEqual(self.w.capability(**self.req)["code"],"ambiguous")
        self.denied(self.clear,"ambiguous")

    def test_no_inference_of_readiness(self):
        for extra in (dict(expected=None),dict(plain=False),dict(where={"id":"field0"})):
            r={**self.req,**extra}
            self.assertEqual(self.w.capability(**r)["status"],"insufficient_evidence")
            self.denied(lambda:self.w.perform(**r,mode="background"),"unavailable")

    def test_embedded_content_refused(self):
        self.b.fault="rich"
        self.denied(self.clear,"unsupported")

    def test_secret_is_not_cleared(self):
        self.b.fault="protected"
        self.denied(self.clear,"permission")

    def test_pending_save_blocks_clear(self):
        self.t.counts["save_pending"]=1
        self.assertEqual(self.w.capability(**self.req)["code"],"save_pending")
        self.denied(self.clear)

    def test_unknown_cannot_be_resumed_from_empty_text(self):
        self.b.on_send=Mock(side_effect=TimeoutError)
        with self.assertRaises(d.TaskError) as exc:
            self.clear()
        self.assertEqual(exc.exception.info["delivery"],"unknown")
        self.assertEqual(self.b.values[0],"")
        self.t.resume(inspected=True)
        self.assertEqual(self.w.capability(**self.req)["status"],"unknown")
        self.assertTrue(self.t.paused)
        with self.assertRaises(d.TaskError):
            self.clear()
        self.assertEqual(len(self.b.log),1)

    def test_acknowledged_interruption_needs_recheck_and_handback(self):
        self.b.fault="input"
        with self.assertRaises(d.TaskError) as exc:
            self.clear()
        row=self.t.inspect_interruption()
        self.assertEqual(exc.exception.code,"input_conflict")
        self.assertEqual((row["delivery"], row["effect"]),("acknowledged","verified"))
        self.t.resume(inspected=True)
        self.assertTrue(self.t.paused)
        resumed=self.t.resume_verified(row["action_id"],inspected=True,control_returned=True)
        self.assertTrue(resumed["can_continue"])
        self.assertEqual(len(self.b.log),1)

    def test_lost_identity_even_with_empty_text(self):
        self.b.on_send=lambda:setattr(self.b,"proof","another editor")
        with self.assertRaises(d.TaskError):
            self.clear()
        self.assertTrue(self.t.inspect_interruption()["retired"])
        self.assertEqual((self.b.values[0],len(self.b.log)),("",1))

    def test_too_little_budget_stops_before_dispatch(self):
        self.denied(lambda:self.clear(timeout_ms=115),"timeout")


@unittest.skipUnless(sys.platform=="win32" and os.environ.get("GS_DESKTOP_LIVE_TEST")=="1",
                     "only on a disposable Windows pair")
class LiveClear(unittest.TestCase):
    def test_one_clear_one_notification_and_untouched_second_window(self):
        from test_desktop_readonly_review import ExactTitleWindows
        with ExactTitleWindows.pair(self,plain_editor=True) as case:
            task,root,proc,_,pair,a,b,wait,finish=case
            w,other = task.attach_exact(pair[a]),task.attach_exact(pair[b])
            field=dict(id="122",role="textfield")
            probe=dict(field,name="")
            for win in (w,other):
                self.assertEqual(win.inspect().one(field)["value"],"baseline")
            self.assertEqual(w.clear(field,expected="baseline",plain=True)["status"],"planned")
            with patch.object(task.backend,"send",wraps=task.backend.send) as send:
                out=w.clear(field,plain=True,expected="baseline",mode="background")
                send.assert_called_once()
                self.assertEqual((send.call_args.args[0],send.call_args.args[2].kind,send.call_args.args[3]),
                                 (w.scope,4,False))
                self.assertEqual(out["delivery"],"confirmed")
                self.assertGreaterEqual(out["receipt"]["samples"],2)
                for _ in range(2):
                    self.assertEqual((w.read_plain(probe),other.read_plain(probe)),("","baseline"))
                finish()
            self.assertEqual((root/"A.edits").read_text().splitlines(),["0"])
            self.assertFalse((root/"B.edits").exists() or list(root.glob("*.events")))
