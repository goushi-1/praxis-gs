"""Phase 2B. A read-only capability batch has one window, epoch and deadline."""
import os
import sys
import unittest
from unittest.mock import patch

from test_desktop_task import Fake, d
from test_desktop_readonly import canvas

Q = {"id":"field0"}
EDIT = dict(where=Q, verb="set_value", expected="old-1", value="new", plain=True)


class Bulk(unittest.TestCase):
    def setUp(self):
        self.b = Fake()
        self.t = self.enterContext(d.DesktopTask(write=True,backend=self.b))
        self.w = self.t.window("w-9","demo.exe",100)

    def error(self, fn, *a, **kw):
        with self.assertRaises(d.TaskError) as e:
            fn(*a, **kw)
        self.assertEqual(e.exception.info["delivery"], "not_sent")
        return e.exception.code

    def tearDown(self):
        self.assertFalse(self.b.log)

    def test_twenty_on_current_view_leave_iterator_and_page_usable(self):
        v=self.w.inspect()
        q={"role":"textfield"}
        page=v.page(q,limit=1)
        it=v.iter_query(q)
        next(it)
        with patch.object(self.b,"snapshot",side_effect=AssertionError), \
                patch.object(self.b,"activate",side_effect=AssertionError):
            res=self.w.capabilities([EDIT]*20,view=v)
            again=self.w.capabilities([EDIT]*20)
        self.assertEqual(res["observation"],v.observation)
        self.assertEqual(again["items"],res["items"])
        self.assertEqual([x["status"] for x in res["items"]],["available"]*20)
        self.assertTrue(all(x["probe_delivery"]=="not_sent" for x in res["items"]))
        self.assertEqual(next(it),v.page(q,limit=1,cursor=page["next_cursor"])["items"][0])
        self.assertEqual(self.t.counts["full_snapshots"],1)

    def test_twenty_without_view_cost_one_read(self):
        report=self.w.capabilities([EDIT]*20)
        self.assertEqual(len(report["items"]),20)
        self.assertEqual(self.t.counts["full_snapshots"],1)
        self.assertEqual({x["observation"] for x in report["items"]},{report["observation"]})

    def test_single_keeps_fresh_default(self):
        v=self.w.inspect()
        self.assertEqual(self.w.capability(**EDIT)["status"],"available")
        self.assertFalse(v._current())
        self.assertEqual(len(self.b.observations),2)

    def test_247_canvas_no_inferred_targets(self):
        with patch.object(self.b,"snapshot",return_value=canvas()) as get:
            v=self.w.inspect()
            requests=[dict(where={"name":r["name"]},verb="click") for r in v.iter_query({"parent":{"role":"region"}})]
            result=self.w.capabilities(requests,view=v)
            self.assertEqual(len(result["items"]),247)
            self.assertEqual(sum(r["code"]=="ambiguous" for r in result["items"]),22)
            self.assertFalse(any(r["status"]=="available" for r in result["items"]))
            self.assertTrue(v._current())
            get.assert_called_once()

    def test_per_item_parity_including_policy_and_evidence(self):
        probes=[EDIT,dict(EDIT,mode="read"),dict(EDIT,plain=False),
                dict(EDIT,where={"id":"missing"}),dict(EDIT,where={"name":"Name"}),
                dict(where=Q,verb="double_click"),dict(where=Q,verb="click"),
                dict(where=Q,verb="mouse-down"),dict(where=Q,verb="press"),
                dict(where=Q,verb="focus",mode="foreground"),dict(where=Q,verb="key",value="alt+tab"),
                dict(where=Q,verb="select",value="abc"),dict(where=Q,verb="scroll",value=["bad",1])]
        def facts(r):
            return {k:v for k,v in r.items() if k!="observation"}
        actual=[facts(r) for r in self.w.capabilities(probes)["items"]]
        self.assertEqual(actual,[facts(self.w.capability(**req)) for req in probes])
        self.assertFalse(self.t.paused)

    def test_wrong_expected_value_pauses_like_single_and_discards_batch(self):
        wrong=dict(EDIT,expected="wrong")
        with d.DesktopTask(write=True,backend=Fake()) as other:
            w=other.window("w-9","demo.exe",100)
            self.assertEqual(w.capability(**wrong)["code"],"window_changed")
            self.assertTrue(other.paused)
        self.assertEqual(self.error(self.w.capabilities,[EDIT,wrong,EDIT]),"window_changed")
        self.assertTrue(self.t.paused)
        self.assertIsNone(self.w.latest)

    def test_grants_checked_without_changing_foreground(self):
        self.b.active=9
        v=self.w.inspect()
        req=dict(where=Q,verb="focus",mode="foreground")
        self.assertEqual(self.w.capabilities([req])["items"][0]["status"],"permission")
        self.t.allow_foreground(self.w,actions=["focus","click"],authorized=True)
        out=self.w.capabilities([req,dict(req,verb="click"),EDIT],view=v)
        self.assertEqual([r["code"] for r in out["items"]],
                         ["preflight_only","physical_hit_unverified","input_conflict"])
        self.assertTrue(v._current())
        self.assertEqual(self.b.active,9)
        self.assertEqual(len(self.b.observations),1)

    def test_default_read_task(self):
        with d.DesktopTask(backend=self.b) as t:
            w=t.window("w-9","demo.exe",100)
            result=w.capabilities([EDIT,dict(EDIT,mode="read")])
            self.assertEqual([i["status"] for i in result["items"]],["permission","planned"])

    def test_wrong_alias_or_task(self):
        v=self.w.inspect()
        other=self.t.window("w-9","demo.exe",100,depth=8)
        with d.DesktopTask(backend=Fake()) as t2:
            for w in (other,t2.window("w-9","demo.exe",100),self.t.window("w-10","demo.exe",100)):
                self.assertEqual(self.error(w.capabilities,[EDIT],view=v),"window_changed")
        self.assertTrue(v._current())

    def test_stale_token_does_not_trigger_substitution(self):
        v=self.w.inspect()
        self.t.window("w-9","demo.exe",100,depth=8).inspect()
        self.assertEqual(self.error(self.w.capabilities,[EDIT],view=v),"window_changed")
        self.assertEqual(len(self.b.observations),2)

    def test_reject_subset_shallow_and_partial(self):
        self.w.inspect()
        for v in (self.w.inspect(subtree={"id":"g0"}),self.w.inspect(depth=3)):
            self.error(self.w.capabilities,[EDIT],view=v)
        self.b.fault="partial"
        v=self.w.inspect()
        self.assertEqual(self.error(self.w.capabilities,[EDIT],view=v),"unavailable")
        self.assertEqual(self.error(self.w.capabilities,[EDIT]),"unavailable")

    def test_untrusted_requests_fail_before_snapshot(self):
        for payload in ([],[EDIT]*257,[EDIT,dict(EDIT,verify=lambda n:True)],
                        [dict(EDIT,where={"within":{"observation":"old"}})],
                        [dict(EDIT,where={"ref_id":"@s1:e1"})],[{}]):
            self.error(self.w.capabilities,payload)
        self.assertFalse(self.b.observations)

    def test_input_after_view_revokes_epoch(self):
        v=self.w.inspect()
        self.b.tick+=1
        self.assertEqual(self.error(self.w.capabilities,[EDIT],view=v),"input_conflict")
        self.assertFalse(v._current())

    def test_pause_then_resume_does_not_restore_view(self):
        v=self.w.inspect()
        self.t.paused=True
        self.assertEqual(self.w.capabilities([EDIT])["items"][0]["code"],"paused")
        self.t.resume(inspected=True)
        self.error(self.w.capabilities,[EDIT],view=v)
        self.assertEqual(len(self.b.observations),1)

    def test_unknown_and_save_pending_never_read(self):
        self.t.counts["save_pending"]=1
        self.assertEqual(self.w.capabilities([EDIT])["items"][0]["code"],"save_pending")
        self.t._unconfirmed_dispatch=True
        issue=self.w.capabilities([EDIT])["items"][0]
        self.assertEqual((issue["status"],issue["delivery"],issue["probe_delivery"]),
                         ("unknown","unknown","not_sent"))
        self.assertFalse(self.b.observations)

    def test_title_change_without_snapshot(self):
        w=self.t.window("w-9","demo.exe",100,title="fixture")
        self.b.snapshot=lambda *a: dict(Fake.snapshot(self.b,*a),window=dict(id="w-9",title="fixture"))
        v=w.inspect()
        with patch.object(self.b,"windows",return_value=[]):
            self.assertEqual(self.error(w.capabilities,[EDIT],view=v),"window_changed")
        self.assertFalse(v._current())

    def test_replaced_instance(self):
        v=self.w.inspect()
        self.b.instance+=1
        self.assertEqual(self.error(self.w.capabilities,[EDIT],view=v),"window_changed")
        self.assertFalse(v._current())

    def test_no_partial_results_after_refresh(self):
        v=self.w.inspect()
        original=v._one
        def rotate(*args,**kw):
            self.w.inspect()
            return original(*args,**kw)
        with patch.object(v,"_one",side_effect=rotate):
            self.assertEqual(self.error(self.w.capabilities,[EDIT]*3,view=v),"window_changed")

    def test_input_during_batch_invalidates_all_windows(self):
        other=self.t.window("w-10","demo.exe",100).inspect()
        v=self.w.inspect()
        def change(*args,**kw):
            self.b.tick+=1
            return (0,1)
        with patch.object(v,"_one",side_effect=change):
            self.assertEqual(self.error(self.w.capabilities,[EDIT]*3,view=v),"input_conflict")
        self.assertFalse(v._current() or other._current())

    def test_one_deadline_even_after_last_row(self):
        v=self.w.inspect()
        clock=[10.]
        original=v._one
        def late(*args,**kw):
            clock[0]+=.03
            return original(*args,**kw)
        with patch.object(v,"_one",side_effect=late),patch.object(d.time,"monotonic",lambda:clock[0]):
            self.assertEqual(self.error(self.w.capabilities,[EDIT],view=v,timeout_ms=20),"timeout")

    def test_weak_virtual_identity_and_redaction(self):
        with patch.object(self.b,"snapshot",side_effect=lambda *a:dict(Fake.snapshot(self.b,*a),visible_only=True)):
            r=self.w.capabilities([EDIT])["items"][0]
            self.assertEqual(r["code"],"virtualized")
        self.b.fault="protected"
        v=self.w.inspect()
        out=self.w.capabilities([EDIT],view=v)
        self.assertEqual(out["items"][0]["status"],"permission")
        self.assertNotIn("old-1",str(out))

    def test_available_is_never_a_write_token(self):
        self.assertEqual(self.w.capabilities([EDIT])["items"][0]["status"],"available")
        self.b.values[0]="changed"
        self.assertEqual(self.error(self.w.perform,mode="background",**EDIT),"window_changed")
        self.assertEqual(len(self.b.observations),2)


@unittest.skipUnless(sys.platform=="win32" and os.getenv("GS_DESKTOP_LIVE_TEST")=="1", "opt-in pair")
class NativeBatch(unittest.TestCase):
    def test_disjoint_windows_and_20_queries(self):
        from test_desktop_readonly_review import ExactTitleWindows, BUTTON
        with ExactTitleWindows.pair(self) as (task,root,_,_,pair,a,b,_,finish):
            first, second = task.attach_exact(pair[a]),task.attach_exact(pair[b])
            v=first.inspect()
            u=second.inspect()
            req=dict(where=BUTTON,verb="click",mode="read")
            with patch.object(task.backend,"snapshot",side_effect=AssertionError), \
                    patch.object(task.backend,"activate",side_effect=AssertionError), \
                    patch.object(task.backend,"send",side_effect=AssertionError):
                for w,view in ((first,v),(second,u)):
                    results=w.capabilities([req]*20,view=view)["items"]
                    self.assertEqual([r["status"] for r in results],["planned"]*20)
            self.assertTrue(v._current() and u._current())
            self.assertEqual(task.counts["full_snapshots"],2)
            finish()
            self.assertFalse(list(root.glob("*.events")))
