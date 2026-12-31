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
        with patch.object(v,"_one",side_effect=late),patch.object(d.time,"perf_counter",lambda:clock[0]):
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


class ReadOnlyBatch(unittest.TestCase):
    preview = dict(EDIT, mode="read")

    def setUp(self):
        self.b = Fake()
        self.t = self.enterContext(d.DesktopTask(backend=self.b))
        self.w = self.t.window("w-9", "demo.exe", 100)
        for method in ("activate", "send"):
            self.enterContext(patch.object(self.b, method, side_effect=AssertionError))

    def rejected(self, code, fn, *args, **kwargs):
        with self.assertRaises(d.TaskError) as error:
            fn(*args, **kwargs)
        self.assertEqual((error.exception.code, error.exception.info["delivery"]), (code, "not_sent"))
        self.assertNotIn("items", error.exception.info)

    def test_reuse_rechecks_input_and_revokes_references_across_windows(self):
        other = self.t.window("w-10", "demo.exe", 100)
        fields = {"role":"textfield"}
        for signal in ("tick", "front", "both"):
            for explicit in (True, False):
                with self.subTest(signal=signal, explicit=explicit):
                    self.b.values[0] = "old-1"
                    peer = other.inspect()
                    view = self.w.inspect()
                    cursor = view.page(fields, limit=1)["next_cursor"]
                    iterator = view.iter_query(fields)
                    next(iterator)
                    ref = view.query(Q, fields=("observation","ref_id"))["items"][0]
                    self.assertEqual(view.one(ref)["value"], "old-1")
                    self.b.values[0] = "different"
                    if signal in ("tick", "both"):
                        self.b.tick += 1
                    if signal in ("front", "both"):
                        self.b.active += 1
                    with patch.object(self.b, "snapshot", side_effect=AssertionError):
                        self.rejected("input_conflict", self.w.capabilities, [self.preview]*2,
                                      **({"view":view} if explicit else {}))
                    self.assertFalse(view._current() or peer._current())
                    self.assertIsNone(self.w.latest)
                    self.rejected("window_changed", view.page, fields, limit=1, cursor=cursor)
                    self.rejected("window_changed", next, iterator)
                    self.rejected("window_changed", view.one, ref)
                    self.assertEqual(self.w.inspect().one(Q)["value"], "different")

    def test_read_only_reuses_one_snapshot_from_one_to_256(self):
        result = self.w.capabilities([self.preview])
        view = self.w.latest
        self.assertEqual(result["observation"], view.observation)
        fields = {"role":"textfield"}
        cursor = view.page(fields, limit=1)["next_cursor"]
        iterator = view.iter_query(fields)
        next(iterator)
        for count in (1, 20, 256):
            for options in ({}, {"view":view}):
                report = self.w.capabilities([self.preview]*count, **options)
                self.assertEqual(report["observation"], view.observation)
                self.assertEqual([r["code"] for r in report["items"]], ["preview_only"]*count)
        self.assertEqual(len(self.b.observations), 1)
        self.assertEqual(next(iterator), view.page(fields, limit=1, cursor=cursor)["items"][0])
        self.assertFalse(self.t.write)

    def test_input_during_initial_inspection_prevents_later_reuse(self):
        def snapshot(*args):
            data = Fake.snapshot(self.b, *args)
            self.b.tick += 1
            return data
        with patch.object(self.b, "snapshot", side_effect=snapshot):
            view = self.w.inspect()
        self.rejected("input_conflict", self.w.capabilities, [self.preview])
        self.assertFalse(view._current())
        self.assertEqual(len(self.b.observations), 1)

    def test_missing_observation_context_allows_browsing_only(self):
        with patch.object(self.b, "input_tick", side_effect=OSError("unavailable")):
            view = self.w.inspect()
            self.assertEqual(view.one(Q)["value"], "old-1")
        self.rejected("input_conflict", self.w.capabilities, [self.preview], view=view)
        self.assertFalse(view._current())
        self.assertEqual(len(self.b.observations), 1)
        with patch.object(self.b, "input_tick", return_value=None):
            self.rejected("input_conflict", self.w.capabilities, [self.preview])
        self.assertEqual(len(self.b.observations), 2)
        self.assertIsNone(self.w.latest)

    def test_fractional_time_left_is_not_rounded_into_an_earlier_row_deadline(self):
        view = self.w.inspect()
        clock = [10.]
        validate = d.View._validate
        def prepare(*args, **kw):
            validate(*args, **kw)
            if not kw.get("snapshot"):
                clock[0] += .0006
        def resolve(*args, **kw):
            clock[0] += .0192
            return d.View._one(view, *args, **kw)
        # Use 0.6 ms before the row and 19.2 ms inside it. The final identity
        # check uses no further budget. Only the original 20 ms deadline applies.
        with patch.object(d.time, "perf_counter", lambda: clock[0]), \
                patch.object(d.View, "_validate", staticmethod(prepare)), \
                patch.object(view, "_one", side_effect=resolve):
            report = self.w.capabilities([self.preview], view=view, timeout_ms=20)
        self.assertEqual(report["items"][0]["code"], "preview_only")


class ShortBudget(unittest.TestCase):
    preview = dict(EDIT, mode="read")

    def setUp(self):
        self.coarse, self.precise = 10., 100.
        self.enterContext(patch.object(d.time, "monotonic", lambda: self.coarse))
        self.enterContext(patch.object(d.time, "perf_counter", lambda: self.precise))
        self.b = Fake()
        self.t = self.enterContext(d.DesktopTask(backend=self.b))
        self.w = self.t.window("w-9", "demo.exe", 100)
        for method in ("activate", "send"):
            self.enterContext(patch.object(self.b, method, side_effect=AssertionError))

    def expired(self, **options):
        with self.assertRaises(d.TaskError) as error:
            self.w.capabilities([self.preview]*2, timeout_ms=10, **options)
        self.assertEqual((error.exception.code, error.exception.info["delivery"]), ("timeout", "not_sent"))
        self.assertNotIn("items", error.exception.info)

    def check_paths(self, coarse_ms, precise_ms, expired):
        validate = d.View._validate
        def advance_once(*args, **kw):
            validate(*args, **kw)
            self.coarse = 10. + coarse_ms/1000
            self.precise = 100. + precise_ms/1000

        def state():
            return self.t.paused, self.t._unconfirmed_dispatch, self.t.counts["save_pending"]

        for path in ("cold", "explicit", "implicit", "paused", "save_pending", "unknown"):
            with self.subTest(path=path):
                self.coarse, self.precise = 10., 100.
                self.t.paused = path in ("paused", "unknown")
                self.t._unconfirmed_dispatch = path == "unknown"
                self.t.counts["save_pending"] = int(path == "save_pending")
                view = self.w.inspect() if path in ("explicit", "implicit") else None
                options = {"view":view} if path == "explicit" else {}
                before, reads = state(), len(self.b.observations)
                with patch.object(d.View, "_validate", staticmethod(advance_once)):
                    if expired:
                        self.expired(**options)
                    else:
                        report = self.w.capabilities([self.preview]*2, timeout_ms=10, **options)
                        expected = path if any(before) else "preview_only"
                        self.assertEqual([item["code"] for item in report["items"]], [expected]*2)
                        self.assertEqual(report["observation"], None if any(before) else self.w.latest.observation)
                self.assertEqual(before, state())
                self.assertEqual(len(self.b.observations)-reads, int(path == "cold" and not expired))

    def test_one_coarse_tick_cannot_spend_ten_ms(self):
        self.check_paths(15, .25, False)

    def test_real_timeout_while_coarse_clock_stalls(self):
        self.check_paths(0, 11, True)

    def test_real_timeout_across_coarse_tick(self):
        self.check_paths(16, 11, True)

    def test_cold_snapshot_keeps_fraction_and_cannot_extend_deadline(self):
        identity = self.w._dispatch_identity
        def prepare():
            identity()
            self.precise = max(self.precise, 100.00025)
        def read(*args):
            # Only the backend accepts whole milliseconds. A 9.6 ms read
            # still fits the 9.75 ms left after the first identity check.
            self.assertEqual(args[-1], 10)
            self.precise = finish
            return Fake.snapshot(self.b, *args)
        for finish in (100.00985, 100.010, 100.011):
            with self.subTest(finish=finish), patch.object(self.w, "_dispatch_identity", side_effect=prepare), \
                    patch.object(self.b, "snapshot", side_effect=read):
                self.t._invalidate_observations()
                self.precise = 100.
                if finish < 100.010:
                    result = self.w.capabilities([self.preview], timeout_ms=10)
                    self.assertEqual(result["items"][0]["code"], "preview_only")
                else:
                    self.expired()
        self.assertEqual(len(self.b.observations), 3)

    def test_final_identity_and_delivery_share_the_original_deadline(self):
        view = self.w.inspect()
        identity, context = self.w._dispatch_identity, self.w._interaction_context
        for phase in ("identity", "delivery", "in_time"):
            calls = []
            self.precise = 100.

            def verify():
                identity()
                calls.append(True)
                if len(calls) == 2:
                    self.precise = 100.011 if phase == "identity" else 100.00999

            def sample():
                if len(calls) == 2 and phase == "delivery":
                    self.precise = 100.011
                return context()
            with self.subTest(phase=phase), patch.object(self.w, "_dispatch_identity", side_effect=verify), \
                    patch.object(self.w, "_interaction_context", side_effect=sample):
                if phase == "in_time":
                    result = self.w.capabilities([self.preview]*2, view=view, timeout_ms=10)
                    self.assertEqual([r["code"] for r in result["items"]], ["preview_only"]*2)
                else:
                    self.expired(view=view)
                self.assertEqual(len(calls), 2)

    def test_original_integer_timeout_bounds(self):
        for ms in (0, 60001, 1.5, True):
            with self.subTest(ms=ms), self.assertRaises(d.TaskError):
                self.w.capabilities([self.preview], timeout_ms=ms)
        self.assertFalse(self.b.observations)
        for ms in (1, 60000):
            result = self.w.capabilities([self.preview], timeout_ms=ms)
            self.assertEqual(result["items"][0]["code"], "preview_only")


class BatchDeadline(unittest.TestCase):
    blocked = ("paused", "save_pending", "unknown")
    preview = dict(EDIT, mode="read")

    def setUp(self):
        self.b = Fake()
        self.t = self.enterContext(d.DesktopTask(backend=self.b))
        self.w = self.t.window("w-9", "demo.exe", 100)
        self.enterContext(patch.object(d.time, "monotonic", lambda: 10.))
        self.precise = 100.
        self.enterContext(patch.object(d.time, "perf_counter", lambda: self.precise))
        for method in ("activate", "send", "identity", "front", "input_tick", "snapshot"):
            self.enterContext(patch.object(self.b, method, side_effect=AssertionError))

    def state(self):
        return self.t.paused, self.t._unconfirmed_dispatch, self.t.counts["save_pending"]

    def block(self, code):
        self.t.paused = code in ("paused", "unknown")
        self.t._unconfirmed_dispatch = code == "unknown"
        self.t.counts["save_pending"] = int(code == "save_pending")
        return self.state()

    def expires(self, count, timeout_ms=20):
        before = self.state()
        with self.assertRaises(d.TaskError) as error:
            self.w.capabilities([self.preview]*count, timeout_ms=timeout_ms)
        self.assertEqual(error.exception.code, "timeout")
        self.assertNotIn("items", error.exception.info)
        self.assertEqual(before, self.state())

    def test_validation_consumes_budget_before_any_window_access(self):
        validate = d.View._validate
        def slow(*args, **kw):
            validate(*args, **kw)
            self.precise += .025
        with patch.object(d.View, "_validate", staticmethod(slow)):
            for code in ("normal", *self.blocked):
                with self.subTest(code=code):
                    self.block(code)
                    self.expires(1)

    def test_short_deadline_expires_between_coarse_clock_ticks(self):
        validate = d.View._validate
        def slow(*args, **kw):
            validate(*args, **kw)
            self.precise += .002
        with patch.object(d.View, "_validate", staticmethod(slow)):
            for code in ("normal", *self.blocked):
                with self.subTest(code=code):
                    self.block(code)
                    self.expires(1, timeout_ms=1)

    def test_blocked_row_construction_shares_deadline_even_on_last_row(self):
        probe = self.w.capability
        def slow(**kw):
            row = probe(**kw)
            self.precise += .011
            return row
        for code in self.blocked:
            for count in (2, 256):
                with self.subTest(code=code, count=count), patch.object(self.w, "capability", side_effect=slow) as call:
                    self.block(code)
                    self.expires(count)
                    self.assertEqual(call.call_count, 2)

    def test_validation_and_blocked_result_do_not_get_separate_budgets(self):
        validate, probe = d.View._validate, self.w.capability
        def first(*args, **kw):
            validate(*args, **kw)
            self.precise += .012
        def second(**kw):
            row = probe(**kw)
            self.precise += .009
            return row
        with patch.object(d.View, "_validate", staticmethod(first)), \
                patch.object(self.w, "capability", side_effect=second):
            for code in self.blocked:
                with self.subTest(code=code):
                    self.block(code)
                    self.expires(1)

    def test_blocked_results_preserve_delivery_and_recovery_with_time_left(self):
        for code in self.blocked:
            with self.subTest(code=code):
                before = self.block(code)
                report = self.w.capabilities([self.preview]*256, timeout_ms=20)
                self.assertIsNone(report["observation"])
                self.assertEqual(len(report["items"]), 256)
                for row in report["items"]:
                    self.assertEqual(row["code"], code)
                    self.assertEqual(row["status"], "unknown" if code=="unknown" else "insufficient_evidence")
                    self.assertEqual(row["delivery"], "unknown" if code=="unknown" else "not_sent")
                    self.assertEqual(row["probe_delivery"], "not_sent")
                    self.assertTrue(row["recheck_before_retry"])
                self.assertEqual(before, self.state())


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
