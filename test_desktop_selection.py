"""Offsets only. No text, clicks, clipboard, typing or foreground changes."""
import ctypes as C
import os
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from test_desktop_placement import Frames, d, _windows, fixtures

with patch.object(sys, "path", [str(Path(d.__file__).parent), *sys.path]):
    import desktop_selection as sel


VALUE = "a\U0001f600中\r\nz"
TARGET = {"id": "171", "role": "textfield"}


class ReadRange(unittest.TestCase):
    def setUp(self):
        self.b = b = Frames()
        b.client_bounds = Mock(return_value=(-492,51,264,91))
        b.point_hit = Mock(return_value=("inside_window", (421,(100,8))))
        self.chain = ((42,), (43,), (45,))
        b.element_hit = Mock(return_value=(self.chain, self.chain[-1]))
        b.edit_selection = Mock(return_value=0x40001)
        b.series = Mock(return_value={"fields":[dict(proof="private proof", id="171", value=VALUE)]})
        snapshot = b.snapshot
        self.mutate = lambda data, node: None

        def frame(*args):
            data = snapshot(*args)
            item = data["tree"]["children"][0]["children"][1]
            item["bounds"] = dict(x=-480,y=55,width=80,height=22)
            item["native_id"]["value"] = "171"
            item["value"] = VALUE
            self.mutate(data, item)
            return data

        b.snapshot = frame
        self.t = self.enterContext(d.DesktopTask(backend=b))
        self.win, = _windows(self.t, "demo.exe")

    def tearDown(self):
        self.assertFalse(self.b.log or self.t.write or self.t.grants)
        self.b.activate.assert_not_called()
        self.assertTrue(all(inv.args[1] == 3 for inv in self.b.series.call_args_list))

    def read(self, where=TARGET, **opts):
        return self.win.selection(where, **(dict(plain=True, expected=VALUE) | opts))

    def blocked(self, code=None, **opts):
        with self.assertRaises(d.TaskError) as error:
            self.read(**opts)
        if code:
            self.assertEqual(error.exception.code, code)
        self.assertEqual(error.exception.info["delivery"], "not_sent")
        for secret in ("private", VALUE, "171"):
            self.assertNotIn(secret, str(error.exception.info))

    def test_emoji_selection_two_samples(self):
        answer = self.read()
        self.assertEqual(answer, dict(start=1, end=3, start_utf16=1, end_utf16=4, collapsed=False,
                                      status="observed", delivery="not_sent", samples=2))
        self.assertEqual(self.b.edit_selection.call_count, 2)
        self.assertEqual(self.b.element_hit.call_count, 2)
        self.assertEqual(self.b.series.call_count, 2)
        self.assertEqual(len(self.b.observations), 2)

    def test_caret_after_newline(self):
        self.b.edit_selection.return_value = 0x60006
        info = self.read()
        self.assertEqual((info["start"],info["end"],info["collapsed"]), (5,5,True))

    def test_empty_value_needs_its_own_read(self):
        self.mutate = lambda data, item: item.pop("value")
        self.b.edit_selection.return_value = 0
        self.blocked("window_changed", expected="")
        self.b.edit_selection.assert_not_called()
        self.b.series.return_value["fields"][0]["value"] = ""
        self.assertTrue(self.read(expected="")["collapsed"])

    def test_non_plain_before_native_read(self):
        for args in (dict(expected=None), dict(expected="bad\0"), dict(expected="\ufffc"),
                     dict(expected="\ud800"), dict(plain=False), dict(plain=1),
                     dict(expected="中"*65535)):
            with self.subTest(keys=list(args)):
                self.blocked(**args)
        self.b.edit_selection.assert_not_called()
        self.assertFalse(self.b.observations)

    def test_only_exact_id_selector(self):
        for item in ({"name":"Name"},dict(TARGET,id="0"),dict(TARGET,id="0171"),
                     dict(TARGET,id="2147483648"),dict(TARGET,role="combobox")):
            with self.subTest(item=item):
                self.blocked("unsupported", where=item)
        self.assertFalse(self.b.observations)

    def test_missing_or_malformed_range(self):
        for result in (None, False, -1, 0xffffffff, 0xffffffffffffffff, 0x10002, 0x80001):
            with self.subTest(result=result):
                self.b.edit_selection.return_value = result
                self.blocked()

    def test_split_surrogate(self):
        self.b.edit_selection.return_value = 0x20001
        self.blocked("unavailable")

    def test_split_newline(self):
        self.b.edit_selection.return_value = 0x60005
        self.blocked("unavailable")

    def test_other_document(self):
        self.mutate = lambda data, item: item.update(value="private")
        self.blocked("window_changed")
        self.b.edit_selection.assert_not_called()

    def test_protected_field(self):
        self.b.fault = "protected"
        self.blocked()
        self.b.edit_selection.assert_not_called()
        self.b.series.assert_not_called()

    def test_embedded_object(self):
        self.b.fault = "rich"
        self.blocked()
        self.b.edit_selection.assert_not_called()

    def test_visible_only(self):
        self.mutate = lambda data, item: data.update(visible_only=True)
        self.blocked()
        self.b.edit_selection.assert_not_called()

    def test_covered(self):
        self.b.point_hit.return_value = "obstructed", None
        self.blocked("unavailable")
        self.b.edit_selection.assert_not_called()

    def test_sibling_process_thread_and_broadcast_handle(self):
        for owner in ((421,(101,8)), (421,(100,9)), (0xffff,(100,8)), (9,(100,8))):
            with self.subTest(owner=owner):
                self.b.point_hit.return_value = "inside_window", owner
                self.blocked("window_changed")
        self.b.edit_selection.assert_not_called()

    def test_change_between_frames(self):
        self.b.edit_selection.side_effect = [0x40001, 0x30001]
        self.blocked("window_changed")
        self.assertIsNone(self.win.latest)

    def test_local_proof_changed(self):
        self.b.series.side_effect = [self.b.series.return_value,
                                     {"fields":[dict(id="171", proof="private replacement", value=VALUE)]}]
        self.blocked("window_changed")

    def test_parent_replaced(self):
        self.b.element_hit.side_effect = [(self.chain, (45,)), (((42,), (88,), (45,)), (45,))]
        self.blocked("window_changed")

    def test_second_observation_cannot_outlive_deadline(self):
        clock = [4.]
        def read(*args):
            if self.b.edit_selection.call_count == 2:
                clock[0] += .051
            return 0x40001
        self.b.edit_selection.side_effect = read
        with patch.object(time, "perf_counter", side_effect=lambda: clock[0]):
            self.blocked("timeout", timeout_ms=50)
        self.assertEqual(self.b.edit_selection.call_count, 2)

    def test_takeover(self):
        def read(*args):
            self.b.tick += 1
            return 0x40001
        self.b.edit_selection.side_effect = read
        self.blocked("input_conflict")
        self.assertTrue(self.t.paused)

    def test_read_cannot_clear_pending_delivery(self):
        self.t.paused = self.t._unconfirmed_dispatch = True
        self.assertEqual(self.read()["status"], "observed")
        self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)

    def test_cancelled_observation_is_invalid(self):
        interrupted = KeyboardInterrupt()
        self.b.edit_selection.side_effect = interrupted
        with self.assertRaises(KeyboardInterrupt) as caught:
            self.read()
        self.assertIs(caught.exception, interrupted)
        self.assertIsNone(self.win.latest)


class SelectionProtocol(unittest.TestCase):
    """Exercise the actual message layout without addressing an OS window."""
    def setUp(self):
        self.source = Mock(spec=sel._Win32)
        self.source.enabled = self.source.visible = lambda child: True
        self.win = Mock(hwnd=9, scope=("w-9", "app.exe", 100, "stamp", 8))
        self.masks = [0, 0]
        self.sent = []
        self.owner = (100, 8)
        self.style = 0x50000000
        self.wide = 1
        self.name = "Edit"
        self.error = None

        def query(child, message, wp, lp, flags, budget, out):
            self.assertEqual((child,wp,lp,flags,budget), (43,0,0,0x23,72))
            self.assertIn(message, (0xB0, 0xD2))
            self.sent.append(message)
            if self.error and message == 0xB0:
                C.set_last_error(self.error)
                return 0
            value = self.masks.pop(0) if message == 0xD2 else 0x30001
            C.cast(out, C.POINTER(C.c_size_t))[0] = value
            return 1

        def read_name(child, buf, capacity):
            buf.value = self.name
            return len(self.name)

        api = dict(GetClassNameW=read_name, IsWindowUnicode=lambda h: self.wide,
                   GetWindowLongPtrW=lambda h, key: self.style, GetAncestor=lambda h, kind: 9,
                   GetDlgCtrlID=lambda h: 171, SendMessageTimeoutW=query)
        self.enterContext(patch.object(sel.C, "WinDLL", create=True))
        self.enterContext(patch.object(sel, "_function", side_effect=lambda _, k, *a: api[k]))
        self.enterContext(patch.object(sel, "_read_owner", side_effect=lambda *a: (self.owner, None)))
        # Portable TLS stand-in when the Python build lacks Windows ctypes helpers.
        self.last = 0
        self.enterContext(patch.object(C, "set_last_error", side_effect=lambda v: setattr(self, "last", v),
                                       create=True))
        self.enterContext(patch.object(C, "get_last_error", side_effect=lambda: self.last, create=True))

    def read(self):
        return sel._range(self.source, self.win, 43, 171, lambda: 72)

    def test_read_messages_only(self):
        self.assertEqual(self.read(), 0x30001)
        self.assertEqual(self.sent, [0xD2, 0xB0, 0xD2])

    def test_wrong_native_class_thread_or_style(self):
        for attr, invalid in (("wide", 0), ("name", "RichEdit"), ("style", 0), ("style", 0x50000020),
                              ("style", 0x50000800), ("owner", (100, 9)), ("owner", (200, 8))):
            with self.subTest(attr=attr), patch.object(self, attr, invalid):
                with self.assertRaises(d.TaskError):
                    self.read()
                self.assertFalse(self.sent)

    def test_masked_before_or_after(self):
        for markers in ([42], [0,42]):
            self.masks = list(markers)
            self.sent.clear()
            with self.assertRaises(d.TaskError) as caught:
                self.read()
            self.assertEqual(caught.exception.code, "permission")
            self.assertEqual(self.sent, [0xD2] if len(markers)==1 else [0xD2,0xB0,0xD2])

    def test_transport_error_is_not_a_collapsed_selection(self):
        for self.error, reason in ((5, "permission"), (1460, "timeout"), (87, "unavailable")):
            self.masks = [0]
            self.sent.clear()
            with self.assertRaises(d.TaskError) as caught:
                self.read()
            self.assertEqual(caught.exception.code, reason)
            self.assertEqual(self.sent, [0xD2, 0xB0])


@unittest.skipUnless(sys.platform == "win32" and os.getenv("GS_DESKTOP_LIVE_TEST") == "1",
                     "opt-in temporary EDITs only")
class Pair(unittest.TestCase):
    fixture = fixtures.LiveLifecycle.fixture

    def test_read_visible_field_does_not_move_either_selection(self):
        with self.fixture("pair", write=False, per_monitor=True, message_wait=True, edit_range=True) as (task, exe, _, proc, _):
            windows = _windows(task, exe.name)
            self.assertEqual(len(windows), 2)
            reached, = [w for w in windows if w.point(15, 15)["hit"] == "inside_window"]
            self.assertEqual(reached.scope[2], proc.pid)
            value = reached.read_plain(dict(TARGET, name=""))
            self.assertIn(value, ("doc-001", "doc-002"))
            result = reached.selection(TARGET, plain=True, expected=value)
            self.assertEqual((result["start"],result["end"]), (1,4) if value=="doc-001" else (2,6))
            self.assertEqual(result["samples"], 2)
            self.assertNotIn("doc-", str(result))
            self.assertFalse(task.grants or task.write)
