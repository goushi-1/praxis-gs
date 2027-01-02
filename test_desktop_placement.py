"""Placement is opt-in and scoped to live inventory records. No desktop discovery in mocks."""
import ctypes as C
import os
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

import test_desktop_lifecycle as fixtures
from test_desktop_inventory import Catalog, d, nc

with patch.object(sys, "path", [str(Path(d.__file__).parent), *sys.path]):
    import desktop_placement as place


def _windows(task, name):
    candidates = [row["exact"] for row in task.inventory(name)["windows"] if "exact" in row]
    return [task.attach_exact(record) for record in candidates]


class Frames(Catalog):
    def __init__(self):
        super().__init__()
        self.dll[9]["bounds"] = [-500, 20, 280, 130]
        self.position = self.dll[9]["bounds"][:]
        self.monitors = [dict(id="left", bounds=[-800, 0, 800, 600], scale=1.25, primary=False),
                         dict(id="right", bounds=[200, 0, 800, 600], scale=1.0, primary=True)]
        self.is_normal = True

    def window_dpi(self, hwnd):
        assert hwnd == 9
        return 2, 120

    def displays(self):
        return self.monitors

    def frame(self, hwnd):
        assert hwnd == 9
        return self.position, self.is_normal

    def set_frame(self, goal):
        self.position = list(goal)
        self.dll[9]["bounds"] = list(goal)


class Placement(unittest.TestCase):
    def setUp(self):
        self.b = Frames()
        self.t = self.enterContext(d.DesktopTask(backend=self.b, write=True))
        self.w, = _windows(self.t, "demo.exe")
        self.sends = []
        self.enterContext(patch.object(place, "_prepare", self.prepare))

    def prepare(self, native, row, op, goal):
        self.assertIs(native, self.b)
        self.assertEqual((row["window_id"], row["pid"], row["thread_id"]), ("w-9",100,8))
        def send():
            self.sends.append((op, goal))
            self.b.set_frame(goal)
        return send

    def tearDown(self):
        self.b.activate.assert_not_called()
        self.assertEqual(self.b.log, [])

    def move(self, **kw):
        return self.w.window_op("move", x=-361, y=69, mode="background", **kw)

    def refused(self, code, fn):
        with self.assertRaises(d.TaskError) as e:
            fn()
        self.assertEqual((e.exception.code, e.exception.info["delivery"]), (code,"not_sent"))
        self.assertFalse(e.exception.info.get("dispatch_started"))
        self.assertFalse(self.sends)
        return e.exception

    def test_read_only_observation_and_preview(self):
        self.t.write = False
        self.assertEqual(self.w.placement()["before"], tuple(self.b.position))
        result = self.w.window_op("move", x=230, y=17)
        self.assertEqual((result["target"], result["status"]), ((230,17,280,130),"planned"))
        self.refused("permission", self.move)

    def test_move_negative_origin_and_window_alias_expiration(self):
        alias = self.t.window("w-9", "demo.exe", 100, depth=5, title="fixture")
        old = alias.inspect()
        report = self.move()
        self.assertEqual(report["delivery"], "confirmed")
        self.assertEqual(report["after"], (-361,69,280,130))
        self.assertFalse(old._current())
        self.assertEqual(self.move()["status"], "already")
        self.assertEqual(self.sends, [("move", (-361,69,280,130))])

    def test_resize_keeps_origin(self):
        report = self.w.window_op("resize", width=455, height=201, mode="background")
        self.assertEqual(report["after"], (-500,20,455,201))
        self.assertEqual(self.sends, [("resize", report["after"])])

    def test_bad_request_never_reaches_adapter(self):
        for op, kw in [("move", dict(x=300, y=None)), ("move", dict(x=300,y=True)),
                       ("move", dict(x=250,y=30,height=0)), ("resize", dict(width=-1,height=3)),
                       ("resize", dict(width=4.5,height=5)), ("close", {})]:
            with self.subTest(op=op, args=kw):
                self.refused("not_sent", lambda: self.w.window_op(op, mode="background", **kw))

    def test_reject_unrepresentable_physical_frame_before_dispatch(self):
        # A 96 DPI process on a 120 DPI monitor has no logical Y for 112.
        with patch.object(place, "_window_dpi", return_value=(0,96), create=True):
            for mode in ("read","background"):
                for op,kw in (("move", dict(x=-696,y=112)),("resize",dict(width=402,height=130))):
                    with self.subTest(mode=mode, op=op):
                        err = self.refused("policy_denied", lambda: self.w.window_op(op,mode=mode,**kw))
                        self.assertEqual(err.info["evidence"],"dpi_roundtrip")
        self.assertFalse(self.t.paused or self.t._placement_pending)

    def test_exact_legacy_and_per_monitor_positions(self):
        with patch.object(place, "_window_dpi", return_value=(0,96), create=True):
            result = self.w.window_op("move",x=-696,y=113,mode="background")
            self.assertEqual(result["after"],(-696,113,280,130))
        with patch.object(place, "_window_dpi", return_value=(2,120), create=True):
            result = self.w.window_op("move",x=-696,y=112,mode="background")
            self.assertEqual(result["after"],(-696,112,280,130))
        self.assertEqual(len(self.sends),2)

    def test_system_dpi_and_fractional_scale(self):
        self.b.monitors[0]["scale"] = 1.5
        with patch.object(place,"_window_dpi",return_value=(1,96),create=True):
            self.refused("policy_denied",lambda:self.w.window_op("move",x=-695,y=121,mode="background"))
            self.assertEqual(self.w.window_op("move",x=-695,y=120,mode="background")["after"],
                             (-695,120,280,130))
        self.assertEqual(len(self.sends),1)

    def test_late_dpi_recheck_before_invocation(self):
        with patch.object(place,"_window_dpi",side_effect=[(2,120),(1,120)],create=True):
            self.refused("window_changed",self.move)

    def test_unreadable_target_dpi_stops_before_invocation(self):
        with patch.object(place,"_window_dpi",return_value=(0,0),create=True):
            self.refused("unavailable",self.move)

    def test_gap_between_displays_and_overflow(self):
        for x in (-30, 855):
            self.refused("policy_denied", lambda: self.w.window_op("move",mode="background",x=x,y=20))

    def test_requires_bound_main_window(self):
        other = self.t.window("w-9", "demo.exe", 100, depth=7)
        self.refused("unavailable", lambda: other.window_op("move", x=200,y=0,mode="background"))
        for key, value in [("enabled",False), ("cloaked",True), ("minimized",True), ("owner_id","w-130")]:
            with patch.dict(self.b.states[9], {key:value}):
                self.refused("unavailable", self.move)
        self.b.is_normal = False
        self.refused("unavailable", self.move)

    def test_observation_disagreement(self):
        self.b.position[2] += 1
        self.refused("window_changed", self.move)

    def test_save_and_unconfirmed_guards(self):
        self.t.counts["save_pending"] = 1
        self.refused("permission", self.move)
        self.t.counts["save_pending"] = 0
        self.t._unconfirmed_dispatch = True
        self.refused("permission", self.move)
        self.assertEqual(self.w.placement()["status"], "observed")

    def test_writer_mutex(self):
        with d._exclusive():
            e = self.refused("input_conflict", self.move)
        self.assertEqual(e.info["conflict_reason"], "writer_busy")
        self.assertTrue(self.t.paused)

    def late(self, fn, code):
        def prepare(*args):
            fn()
            return self.prepare(*args)
        with patch.object(place, "_prepare", prepare):
            self.refused(code, self.move)

    def test_revoke_before_call(self):
        self.late(lambda: setattr(self.t, "write", False), "permission")

    def test_owner_replaced_before_call(self):
        self.late(lambda: self.b.states[9].update(class_name="changed"), "window_changed")
        self.assertIn("w-9",self.t._retired)

    def test_title_change_before_call(self):
        self.late(lambda: self.b.names.update({9:"elsewhere"}), "window_changed")

    def test_moved_before_call(self):
        self.late(lambda: self.b.set_frame([-680,20,280,130]), "window_changed")

    def test_monitor_changes_before_dispatch(self):
        self.late(lambda: self.b.monitors[0].update(scale=1.5), "window_changed")

    def _during_final_enumeration(self, change, action, code):
        windows = self.b.windows
        pending = False
        def prepare(*args):
            nonlocal pending
            pending = True
            return self.prepare(*args)
        def enumerated(*args, **kwargs):
            nonlocal pending
            result = windows(*args, **kwargs)
            if pending:
                pending = False
                change()
            return result
        with patch.object(place, "_prepare", prepare), patch.object(self.b, "windows", enumerated):
            self.refused(code, action)
        self.assertFalse(pending)

    def test_final_list_loses_destination_display(self):
        self._during_final_enumeration(lambda: self.b.monitors.pop(0), self.move, "window_changed")

    def test_final_list_changes_target_scale(self):
        self._during_final_enumeration(lambda: self.b.monitors[0].update(scale=1.5),
                                       lambda: self.w.window_op("resize", width=400, height=200,
                                                                 mode="background"), "window_changed")

    def test_final_list_changes_target_dpi(self):
        with patch.object(self.b, "window_dpi", return_value=(2,120)) as dpi:
            self._during_final_enumeration(lambda: setattr(dpi, "return_value", (1,96)),
                                           self.move, "window_changed")

    def _late_owner_fact(self, changes, action, *, after_send=False):
        # A one-read contradiction must not be hidden by asking again.
        title, window = self.b.window_title, self.b.window
        armed = hit = False
        def get_title(hwnd):
            nonlocal armed
            actual = title(hwnd)
            if preparing and hwnd == 9 and bool(self.sends) == after_send:
                armed = True
            return actual
        def facts(hwnd):
            nonlocal hit
            owner, fields = window(hwnd)
            if armed and hwnd == 9 and not hit:
                hit = True
                fields.update(changes)
            return owner, fields
        preparing = False
        def prepare(*args):
            nonlocal preparing
            preparing = True
            return self.prepare(*args)
        with patch.object(self.b, "window", facts), patch.object(place, "_prepare", prepare), \
                patch.object(self.b, "window_title", get_title):
            if after_send:
                with self.assertRaises(d.TaskError) as error:
                    action()
                self.assertEqual((error.exception.code, error.exception.info["delivery"]), ("unavailable", "unknown"))
                self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)
                self.assertEqual(len(self.sends), 1)
            else:
                self.refused("unavailable", action)
        self.assertTrue(hit)
        self.assertNotIn("w-9", self.t._retired)

    def test_disabled_in_last_identity_read(self):
        self._late_owner_fact(dict(enabled=False), self.move)
        self.assertEqual(self.move()["delivery"], "confirmed")
        self.assertEqual(len(self.sends), 1)

    def test_ownership_change_in_last_identity_read(self):
        self._late_owner_fact(dict(owner_id="w-101"),
                              lambda: self.w.window_op("resize", width=400, height=200, mode="background"))

    def test_hidden_in_last_identity_read(self):
        self._late_owner_fact(dict(visible=False), self.move)

    def test_minimized_in_last_identity_read(self):
        self._late_owner_fact(dict(minimized=True), self.move)

    def test_cloak_unavailable_in_last_identity_read(self):
        self._late_owner_fact(dict(cloaked=None), self.move)

    def test_late_unusable_evidence_after_invocation(self):
        self._late_owner_fact(dict(enabled=False), self.move, after_send=True)

    def test_user_or_foreground_change(self):
        self.late(lambda: setattr(self.b,"tick",1), "input_conflict")
        self.t.resume(inspected=True)
        self.late(lambda: setattr(self.b,"active",77), "input_conflict")

    def test_locked_late_return(self):
        self.late(lambda: setattr(self.t,"paused",True), "permission")

    def uncertain(self, effect, code, **kw):
        def wrap(native,row,op,goal):
            def send():
                self.sends.append((op,goal))
                effect(goal)
            return send
        with patch.object(place, "_prepare", wrap):
            with self.assertRaises(d.TaskError) as e:
                self.move(**kw)
            self.assertTrue(self.t.paused)
            self.assertEqual((e.exception.code, e.exception.info["delivery"]), (code,"unknown"))
            self.assertTrue(e.exception.info["recheck_before_retry"] and e.exception.info["dispatch_started"])
            self.t.resume(inspected=True)
            self.assertTrue(self.t.paused)
            with self.assertRaises(d.TaskError):
                self.move()
            self.assertEqual(self.w.placement()["status"], "observed")
        self.assertEqual(len(self.sends), 1)

    def test_uncertain_native_timeout_never_replayed(self):
        def lose(goal):
            self.b.set_frame(goal)
            raise TimeoutError()
        self.uncertain(lose,"timeout")

    def test_dll_tolerance_cannot_confirm_off_by_one(self):
        self.uncertain(lambda g:self.b.set_frame([g[0]+1,*g[1:]]),"timeout",timeout_ms=220)

    def test_takeover_after_send(self):
        self.uncertain(lambda g:setattr(self.b,"tick",4), "input_conflict")

    def _late_frame(self, rollback=False, timeout_ms=360):
        # The second OS sample is acquired 25 ms after the first. Its
        # remaining identity checks take 115 ms. A rollback in that tail
        # must be observable before GS can finish the operation.
        now = [2.0]
        frames = []
        initial = self.b.position[:]
        original = place._read_owner

        def advance(seconds):
            now[0] += seconds

        def capture(hwnd):
            if self.sends:
                frames.append(now[0])
            return self.b.position, self.b.is_normal

        def owner(*args, **kwargs):
            result = original(*args, **kwargs)
            if kwargs.get("details") and len(frames) == 2 and now[0] == frames[1]:
                advance(.115)
                if rollback:
                    self.b.set_frame(initial)
            return result

        with patch.object(place.time, "perf_counter", lambda: now[0]), \
                patch.object(place.time, "sleep", advance), \
                patch.object(self.b, "frame", capture), patch.object(place, "_read_owner", owner):
            if rollback or timeout_ms < 140:
                with self.assertRaises(d.TaskError) as error:
                    self.move(timeout_ms=timeout_ms)
                self.assertEqual(error.exception.code, "timeout" if timeout_ms < 140 else "verification_failed")
                self.assertEqual(error.exception.info["delivery"], "unknown")
                self.assertTrue(error.exception.info["recheck_before_retry"])
                self.t.resume(inspected=True)
                self.assertTrue(self.t.paused)
                with self.assertRaises(d.TaskError):
                    self.move()
            else:
                self.assertEqual(self.move(timeout_ms=timeout_ms)["delivery"], "confirmed")
        self.assertEqual(len(self.sends), 1)
        self.assertAlmostEqual(frames[1] - frames[0], .025)
        if timeout_ms >= 140:
            self.assertGreaterEqual(frames[-1] - frames[0], .130)

    def test_slow_identity_tail_is_not_a_late_frame(self):
        self._late_frame()

    def test_rollback_during_identity_tail_is_not_verified(self):
        self._late_frame(rollback=True)

    def test_slow_identity_tail_does_not_extend_deadline(self):
        self._late_frame(timeout_ms=135)

    def test_display_loss_during_late_confirmation_is_unknown(self):
        title = self.b.window_title
        reads = []
        def slow(hwnd):
            if self.sends:
                reads.append(hwnd)
                if len(reads) == 2:
                    self.b.monitors.pop(0)
                    place.time.sleep(.155)
            return title(hwnd)
        with patch.object(self.b, "window_title", slow):
            self.uncertain(self.b.set_frame, "window_changed")
        self.assertGreaterEqual(len(reads), 2)

    def test_rollback(self):
        calls = []
        def frame(hwnd):
            if self.sends:
                calls.append(hwnd)
                if len(calls)==2:
                    self.b.set_frame([-500,20,280,130])
                    return [-361,69,280,130], True
            return self.b.position, True
        with patch.object(self.b,"frame",frame):
            self.uncertain(self.b.set_frame,"verification_failed")

    def _position_change(self, stage, op="move", *, keep=False):
        # The independent owner query can see a new rectangle even if the
        # next ABI row, explicit frame and all subsequent reads agree again.
        old = self.b.position[:]
        witnessed, sampled = [], []
        window, frame, title = self.b.window, self.b.frame, self.b.window_title
        prepared = False
        in_title = False

        def ready(*args):
            nonlocal prepared
            prepared = True
            return self.prepare(*args)

        def heading(hwnd):
            nonlocal in_title
            in_title = True
            return title(hwnd)

        def read(hwnd):
            nonlocal in_title
            in_title = False
            sampled.append((len(self.sends), place.time.perf_counter()))
            return frame(hwnd)

        def owner(hwnd):
            pair, facts = window(hwnd)
            position = self.b.position[:]
            sent = [stamp for count, stamp in sampled if count]
            if not witnessed and prepared and (
                    (stage == "before" and not self.sends and len(sampled) == 1) or
                    (stage == "title" and not self.sends and len(sampled) > 1 and in_title) or
                    (stage == "eligible" and in_title and sent and sent[-1]-sent[0] >= .130)):
                position = old[:] if sent else [old[0]+6, *old[1:]]
                witnessed.append(tuple(position))
                if keep:
                    self.b.set_frame(position)
            return pair, dict(facts, frame_rect=tuple(position))

        def request():
            if op == "resize":
                return self.w.window_op(op, width=300, height=180, mode="background")
            return self.move()

        pause = place._Watch.wait
        def between(watch, delay):
            if stage == "eligible" and sum(count for count, _ in sampled) == 1:
                place.time.sleep(.160)
            pause(watch, delay)

        with patch.object(place._Watch, "wait", between), patch.object(place, "_prepare", ready), \
                patch.object(self.b, "window", owner), \
                patch.object(self.b, "window_title", heading), patch.object(self.b, "frame", read):
            with self.assertRaises(d.TaskError) as err:
                request()
        self.assertEqual(len(witnessed), 1)
        sent = stage == "eligible"
        self.assertEqual(len(self.sends), int(sent))
        self.assertEqual(err.exception.info["delivery"], "unknown" if sent else "not_sent")
        self.assertEqual(err.exception.info["dispatch_started"], sent)
        self.assertNotIn("w-9", self.t._retired)
        if sent:
            self.assertTrue(self.t.paused and self.t._placement_pending and self.t._unconfirmed_dispatch)
            self.t.resume(inspected=True)
            with self.assertRaises(d.TaskError):
                request()
            self.assertEqual(len(self.sends), 1)
        else:
            self.assertEqual(tuple(self.b.position), witnessed[0] if keep else tuple(old))
            self.assertFalse(self.t._unconfirmed_dispatch)
            self.w.verify()
            self.assertEqual(request()["delivery"], "confirmed")
            self.assertEqual(len(self.sends), 1)

    def test_transient_owner_geometry_before_explicit_frame(self):
        self._position_change("before")

    def test_transient_owner_geometry_after_explicit_frame(self):
        self._position_change("title")

    def test_resize_preserves_external_move_before_send(self):
        self._position_change("title", "resize", keep=True)

    def test_transient_owner_contradiction_on_eligible_round(self):
        self._position_change("eligible")

    def test_resize_restored_during_final_identity_check(self):
        self._position_change("eligible", "resize", keep=True)

    def test_geometry_scope_separates_task_and_window(self):
        from desktop_inventory import _read_owner
        other = Frames()
        other.states[9]["frame_rect"] = (-30, 70, 95, 40)
        task = self.enterContext(d.DesktopTask(backend=other))
        alias, = _windows(task, "demo.exe")
        self.b.hosts[12] = (100,8)
        self.b.states[12] = dict(self.b.states[9], frame_rect=(1, 2, 3, 4))
        before = self.b.window_title
        def unrelated(hwnd):
            alias.verify()
            _read_owner(self.t, self.b, 12, details=True)
            return before(hwnd)
        with patch.object(self.b, "window_title", unrelated):
            self.assertEqual(self.move()["delivery"], "confirmed")
        self.assertEqual(len(self.sends), 1)
        self.assertNotIn("frame_rect", task.inventory("demo.exe")["windows"][0])

    def test_pending_save_during_cache_clear(self):
        clear = self.t._invalidate_observations
        def late(*args):
            clear(*args)
            self.t.counts["save_pending"] = 1
        with patch.object(self.t, "_invalidate_observations", late):
            self.refused("permission", self.move)

    def test_final_budget_rechecked_before_send(self):
        real = place.time.perf_counter
        extra = [0]
        def prepare(*args):
            extra[0] = 1
            return self.prepare(*args)
        with patch.object(place.time,"perf_counter",lambda:real()+extra[0]), patch.object(place,"_prepare",prepare):
            self.refused("timeout", lambda: self.move(timeout_ms=500))

    def test_no_retry_after_verified_call_and_read_failure(self):
        frames = self.b.frame
        def read(hwnd):
            if self.sends:
                fail = nc.NativeFailure.__new__(nc.NativeFailure)
                fail.disposition = (1,1)
                fail.rc = -9
                ValueError.__init__(fail,"TIMEOUT")
                raise fail
            return frames(hwnd)
        with patch.object(self.b,"frame",read), self.assertRaises(d.TaskError) as e:
            self.move()
        self.assertEqual((e.exception.info["delivery"], len(self.sends)), ("unknown",1))
        self.assertTrue(self.t.paused)
        self.t.resume(inspected=True)
        self.assertTrue(self.t.paused)
        self.assertEqual(self.w.placement()["before"], self.sends[0][1])

    def test_explicit_non_delivery_disposition_is_preserved(self):
        calls = []
        def send():
            calls.append(1)
            denied = nc.NativeFailure.__new__(nc.NativeFailure)
            denied.disposition = (1,1)
            denied.rc = -14
            ValueError.__init__(denied,"POLICY_DENIED")
            raise denied
        with patch.object(place,"_prepare",return_value=send), self.assertRaises(d.TaskError) as e:
            self.move()
        self.assertEqual((e.exception.code,e.exception.info["delivery"]), ("policy_denied","not_sent"))
        self.assertTrue(e.exception.info["dispatch_started"])
        self.assertFalse(e.exception.info["recheck_before_retry"] or self.t._placement_pending)
        self.assertEqual(len(calls),1)

    def test_abi_and_retained_exact_strings(self):
        seen = []
        native = nc.NativeControls()
        native.handle = 12
        native._lib = None
        def fake_call(handle, pointer, op):
            exact = C.cast(pointer,C.POINTER(nc._ExactWindow)).contents
            seen.append((exact.version, exact.size, exact.window.id, exact.window.title, exact.instance,
                         exact.window.pid, op.kind, op.x, op.y, op.width, op.height))
            return 0
        with patch.object(native,"_ready"), patch.object(nc,"_bind",return_value=fake_call) as bind:
            invoke = _actual_prepare(native,self.b.dll[9],"move",(-5,19,2,2))
            invoke()
            self.assertEqual(bind.call_args.args[1],"window_op_exact")
        self.assertEqual(seen,[(2,96,b"w-9",b"fixture",self.b.dll[9]["process_instance"].encode(),
                                100,1,-5,19,0,0)])


_actual_prepare = place._prepare


@unittest.skipUnless(sys.platform=="win32" and os.getenv("GS_DESKTOP_LIVE_TEST")=="1",
                     "requires disposable Win32 frame pair")
class LivePlacement(unittest.TestCase):
    fixture = fixtures.LiveLifecycle.fixture

    def exercise(self, op, *, legacy=False):
        with self.fixture("pair", per_monitor=not legacy) as (task, exe, _, proc, _):
            a,b = _windows(task, exe.name)
            self.assertEqual((a.scope[2],b.scope[2]),(proc.pid,proc.pid))
            self.assertNotEqual(a.hwnd,b.hwnd)
            other = b.placement()["before"]
            original = a.placement()["before"]
            x,y,width,height = original
            options = dict(x=x+16,y=y+12) if op=="move" else dict(width=width+40,height=height+30)
            if legacy:
                # A separate, exactly representable displacement on the legacy grid.
                scale, = [m["scale"] for m in task.displays() if m["primary"]]
                options = dict(x=x+round(16*scale), y=y+round(12*scale)) if op=="move" else dict(
                    width=width+round(32*scale), height=height+round(24*scale))
            first = a.window_op(op, **options)
            self.assertFalse(first["dispatch_started"])
            calls = []
            bind = nc._bind

            def counted(lib, name, *signature):
                fn = bind(lib, name, *signature)
                if name != "window_op_exact":
                    return fn

                def actual(handle, pointer, request):
                    row = C.cast(pointer, C.POINTER(nc._ExactWindow)).contents
                    calls.append((row.window.id.decode(), request.kind))
                    return fn(handle, pointer, request)
                return actual

            with patch.object(nc, "_bind", counted):
                result = a.window_op(op, mode="background", **options)
                self.assertEqual(result["delivery"], "confirmed")
                self.assertEqual(result["after"], first["target"])
                self.assertEqual(a.placement()["before"], result["after"])
                self.assertNotEqual(result["after"], original)
                self.assertEqual(b.placement()["before"], other)
                self.assertEqual(a.window_op(op,mode="background",**options)["status"], "already")
                self.assertEqual(calls, [(a.scope[0], 1 if op=="move" else 0)])
            print("Placement", op, original, result["after"], "sibling unchanged", other,
                  "input and foreground stable", "no repeat")

    def test_rebuild_after_preparation_does_not_move_replacement(self):
        with self.fixture("normal", rebuild=True) as (task, exe, folder, _, wait):
            w, = _windows(task, exe.name)
            before = w.placement()["before"]
            calls = []

            def prepare(*args):
                send = _actual_prepare(*args)
                (folder/"rebuild").touch()
                wait("rebuilt")

                def invoke():
                    calls.append(1)
                    send()
                return invoke

            with patch.object(place,"_prepare",prepare), self.assertRaises(d.TaskError) as err:
                w.window_op("move", x=before[0]+12, y=before[1]+10, mode="background")
            self.assertEqual((err.exception.info["delivery"],calls), ("not_sent",[]))
            self.assertFalse(err.exception.info["dispatch_started"])
            replacement, = _windows(task, exe.name)
            self.assertNotEqual(replacement.hwnd,w.hwnd)
            self.assertEqual(replacement.placement()["before"],before)

    def _during_title(self, event, *, pre=False, eligible=False, resize=False):
        with self.fixture("pair", per_monitor=True, frame_events=True) as (task, exe, folder, proc, wait):
            main = int((folder/"frame-main").read_text())
            a, b = sorted(_windows(task, exe.name), key=lambda w: w.hwnd != main)
            self.assertEqual((a.hwnd, a.scope[2], b.scope[2]), (main, proc.pid, proc.pid))
            initial, other = (w.placement()["before"] for w in (a,b))
            source = task.backend.inventory_source
            if pre:
                setup = a.window_op("move", x=initial[0]+32, y=initial[1]+16, mode="background")
                self.assertEqual(setup["delivery"], "confirmed")
                self.assertNotEqual(a.placement()["before"], initial)
            original_title, frame = task.backend.window_title, place._frame
            calls, samples, triggered = [], [], []
            ready = False

            def prepare(*args):
                nonlocal ready
                invoke = _actual_prepare(*args)
                ready = True

                def send():
                    calls.append(main)
                    return invoke()

                return send

            def sample(provider, hwnd):
                result = frame(provider, hwnd)
                if hwnd == main and calls:
                    samples.append(place.time.perf_counter())
                return result

            def title(hwnd):
                if pre or event == "disable":
                    fire = not calls
                elif eligible:
                    fire = len(samples) >= 2 and samples[-1]-samples[0] >= .130
                else:
                    fire = len(samples) == 1
                if hwnd == main and ready and not triggered and fire:
                    triggered.append(event)
                    (folder/event).touch()
                    wait("frame-changed")
                return original_title(hwnd)

            # A rectangle read after 130 ms may still belong to an earlier
            # round. Delay the start of the next round, not the title read.
            pause = place._Watch.wait
            def between(watch, delay):
                if eligible and len(samples) == 1:
                    place.time.sleep(.160)
                pause(watch, delay)

            with patch.object(place._Watch, "wait", between), patch.object(place, "_prepare", prepare), \
                    patch.object(place, "_frame", sample), \
                    patch.object(task.backend, "window_title", title), self.assertRaises(d.TaskError) as error:
                if resize:
                    a.window_op("resize", width=360, height=155, mode="background")
                else:
                    a.window_op("move", x=initial[0]+20, y=initial[1]+16, mode="background")
            self.assertEqual(triggered, [event])
            expected = event == "revert" and not pre
            self.assertEqual(calls, [main] if expected else [])
            self.assertEqual(error.exception.info["dispatch_started"], expected)
            self.assertEqual(error.exception.info["delivery"], "unknown" if expected else "not_sent")
            self.assertEqual(task._unconfirmed_dispatch, expected)
            self.assertEqual(task.paused, expected)
            with place._physical(source):
                self.assertEqual(frame(source, main)[0], initial)
                self.assertEqual(frame(source, b.hwnd)[0], other)
            if expected:
                self.assertGreaterEqual(len(samples), 2)
                task.resume(inspected=True)
                self.assertTrue(task.paused)
            elif event == "disable":
                self.assertFalse(source.window(main)[1]["enabled"])
            if eligible:
                self.assertGreaterEqual(samples[-1] - samples[0], .130)
            self.assertNotIn(a.scope[0], task._retired)
            print("Child", event, "calls", len(calls), "original frames intact")

    def test_revert_in_final_identity_read_before_move(self):
        self._during_title("revert", pre=True)

    def test_revert_in_final_identity_read_before_resize(self):
        self._during_title("revert", pre=True, resize=True)

    def test_revert_after_eligible_frame(self):
        self._during_title("revert", eligible=True)

    def test_disabled_during_title_is_never_moved(self):
        self._during_title("disable")

    def test_child_reverts_after_first_frame(self):
        self._during_title("revert")

    def test_move_same_title_pair(self):
        self.exercise("move")

    def test_legacy_move_and_resize(self):
        self.exercise("move",legacy=True)
        self.exercise("resize",legacy=True)

    def test_unscaled_process_physical_request(self):
        # Repeat the original request on unaware windows. On a 125% screen
        # Y=112 is between representable rows 111 and 113. No pixel tolerance.
        with self.fixture("pair") as (task, exe, _, proc, _):
            a,b = _windows(task, exe.name)
            self.assertEqual(a.scope[2],proc.pid)
            before,other = (v.placement()["before"] for v in (a,b))
            x,y = before[0]+16, before[1]+12
            scale, = [m["scale"] for m in task.displays() if m["primary"]]
            reachable = {int(v*scale + .5) for v in range(2048)}
            with patch.object(place,"_prepare",wraps=place._prepare) as calls:
                if x in reachable and y in reachable:
                    r=a.window_op("move",x=x,y=y,mode="background")
                    self.assertEqual((calls.call_count,r["delivery"],r["after"]), (1,"confirmed",(x,y,*before[2:])))
                else:
                    for mode in ("read","background"):
                        with self.assertRaises(d.TaskError) as refusal:
                            a.window_op("move",x=x,y=y,mode=mode)
                        err=refusal.exception
                        self.assertEqual((err.code,err.info["delivery"],err.info["evidence"]),
                                         ("policy_denied","not_sent","dpi_roundtrip"))
                        self.assertFalse(err.info["dispatch_started"])
                    calls.assert_not_called()
                    self.assertEqual(a.placement()["before"],before)
            self.assertEqual(b.placement()["before"],other)
            self.assertFalse(task.paused or task._unconfirmed_dispatch)

    def test_resize_same_title_pair(self):
        self.exercise("resize")
