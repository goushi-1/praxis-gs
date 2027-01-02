"""Windows ABI 7 image ownership and exact window capture. No monitor captures."""
import ctypes as C
import math
import os
from pathlib import Path
import struct
import sys
import time
import unittest
from unittest.mock import Mock, patch
import zlib

import test_desktop_lifecycle as fixtures
from test_desktop_placement import Frames, _windows, d, nc

with patch.object(sys, "path", [str(Path(d.__file__).parent), *sys.path]):
    import desktop_capture as capture


def _chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def _image(w=280, h=130, *, rows=None, tag=b""):
    if rows is None:
        rows = (b"\x00" + b"\x34\x55\x65\xff" * w) * h
    header = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    return (capture._SIGNATURE + _chunk(b"IHDR", header) + _chunk(b"IDAT", zlib.compress(rows) + tag)
            + _chunk(b"IEND", b""))


class NativeImage(unittest.TestCase):
    def setUp(self):
        self.native = nc.NativeControls()
        self.native._ready = Mock()
        self.native.handle = 12
        self.lib = self.native._lib = Mock()
        self.png = _image()
        self.buf = C.create_string_buffer(self.png)
        self.lib.ad_image_buffer_data.return_value = C.addressof(self.buf)
        self.lib.ad_image_buffer_size.return_value = len(self.png)
        self.lib.ad_image_buffer_width.return_value = 280
        self.lib.ad_image_buffer_height.return_value = 130
        self.lib.ad_image_buffer_format.return_value = 0
        self.lib.ad_image_buffer_scale_factor.return_value = 1.25
        self.ptr = 17
        self.code = 0

        def grab(handle, record, out):
            C.cast(out, C.POINTER(C.c_void_p))[0] = self.ptr
            self.assertEqual(handle, 12)
            self.assertEqual(C.cast(record, C.POINTER(nc._ExactWindow)).contents.window.id, b"w-9")
            return self.code

        self.lib.ad_screenshot_window_exact.side_effect = grab
        self.addCleanup(self.lib.ad_screenshot.assert_not_called)

    def read(self, remaining=lambda: 400):
        try:
            return capture._copy_image(self.native, nc._exact_input(Frames().dll[9]), remaining)
        finally:
            self.lib.ad_screenshot_window_exact.assert_called_once()
            if self.ptr:
                self.lib.ad_image_buffer_free.assert_called_once()
                self.assertEqual(self.lib.ad_image_buffer_free.call_args.args[0].value, self.ptr)
            else:
                self.lib.ad_image_buffer_free.assert_not_called()

    def test_owned_bytes_after_free(self):
        image = self.read()
        C.memset(self.buf, 0, len(self.png))
        self.assertEqual(image, (self.png, 280, 130, 1.25))

    def test_late_native_error_with_nonnull_handle(self):
        self.code = -9
        with self.assertRaises(nc.NativeFailure) as err:
            self.read()
        self.assertEqual(err.exception.rc, -9)

    def test_expired_while_reading(self):
        with self.assertRaises(d.TaskError):
            self.read(Mock(side_effect=[5, d.TaskError("timeout", "late")]))

    def test_non_png_not_read(self):
        self.lib.ad_image_buffer_format.return_value = 1
        with self.assertRaises(d.TaskError):
            self.read()
        self.lib.ad_image_buffer_data.assert_not_called()

    def test_null_image(self):
        self.ptr = 0
        with self.assertRaises(d.TaskError):
            self.read()

    def test_null_data(self):
        self.lib.ad_image_buffer_data.return_value = 0
        with self.assertRaises(d.TaskError):
            self.read()

    def test_oversize_rejected_before_copy(self):
        self.lib.ad_image_buffer_size.return_value = 2**63
        with self.assertRaises(d.TaskError):
            self.read()
        self.lib.ad_image_buffer_data.assert_not_called()

    def test_nonfinite_scale(self):
        self.lib.ad_image_buffer_scale_factor.return_value = math.nan
        with self.assertRaises(d.TaskError):
            self.read()


class ExactFrame(unittest.TestCase):
    def setUp(self):
        self.backend = Frames()
        self.task = self.enterContext(d.DesktopTask(backend=self.backend))
        self.win, = _windows(self.task, "demo.exe")
        self.grab = self.enterContext(patch.object(capture, "_copy_image", side_effect=self.read))
        self.change = lambda: None

    def read(self, native, target, remaining):
        self.assertIs(native, self.backend)
        self.assertEqual((target.version, target.size, target.window.id, target.window.pid,
                          target.instance, target.window.title), (2, 96, b"w-9", 100,
                          self.backend.dll[9]["process_instance"].encode(), b"fixture"))
        remaining()
        self.change()
        return _image(), 280, 130, 1.25

    def tearDown(self):
        self.backend.activate.assert_not_called()
        self.assertFalse(self.backend.log)
        self.assertLessEqual(self.grab.call_count, 1)

    def denied(self, code, **kw):
        with self.assertRaises(d.TaskError) as err:
            self.win.screenshot(authorized=True, **kw)
        self.assertEqual((err.exception.code, err.exception.info["delivery"]), (code, "not_sent"))

    def test_capture_requires_scope(self):
        for authorized in (False, None, 1, "yes"):
            with self.assertRaises(d.TaskError) as err:
                self.win.screenshot(authorized=authorized)
            self.assertEqual(err.exception.code, "permission")
        self.grab.assert_not_called()

    def test_read_only_negative_origin(self):
        frame = self.win.screenshot(authorized=True)
        self.assertEqual((frame.window_id, frame.bounds, frame.scale, frame.png),
                         ("w-9", (-500, 20, 280, 130), 1.25, _image()))
        self.assertNotIn("PNG", repr(frame))
        self.assertNotIn("fixture", repr(frame))

    def test_regular_alias_is_not_authority(self):
        self.win = self.task.window("w-9", "demo.exe", 100, depth=31)
        self.denied("unavailable")
        self.grab.assert_not_called()

    def test_changed_size(self):
        self.change = lambda: self.backend.set_frame((-500, 20, 260, 130))
        self.denied("window_changed")

    def test_changed_origin_same_size(self):
        self.change = lambda: self.backend.set_frame((-490, 30, 280, 130))
        self.denied("window_changed")

    def test_layout_changed_during_pre_capture_enumeration(self):
        windows = self.backend.windows
        def switch(*args, **kwargs):
            result = windows(*args, **kwargs)
            self.backend.monitors[0]["scale"] = 1.5
            return result
        with patch.object(self.backend, "windows", switch):
            self.denied("window_changed")
        self.grab.assert_not_called()

    def test_layout_changed_during_final_enumeration(self):
        windows = self.backend.windows
        def switch(*args, **kwargs):
            result = windows(*args, **kwargs)
            if self.grab.call_count:
                self.backend.monitors.pop(0)
            return result
        with patch.object(self.backend, "windows", switch):
            self.denied("window_changed")
        self.assertEqual(self.grab.call_count, 1)

    def test_changed_monitor(self):
        self.change = lambda: self.backend.monitors[1].update(scale=1.25)
        self.denied("window_changed")

    def test_changed_document(self):
        self.change = lambda: self.backend.names.update({9:"secret"})
        self.denied("window_changed")

    def test_swapped_thread(self):
        self.change = lambda: self.backend.hosts.update({9:(100, 91)})
        self.denied("window_changed")
        self.backend.hosts[9] = (100, 8)
        self.denied("window_changed")

    def test_intervening_input(self):
        self.change = lambda: setattr(self.backend, "tick", 12)
        self.denied("input_conflict")
        self.assertTrue(self.task.paused)

    def test_intervening_foreground(self):
        self.change = lambda: setattr(self.backend, "active", 9)
        self.denied("input_conflict")
        self.assertTrue(self.task.paused)

    def test_no_clear_of_existing_interruption(self):
        self.task._unconfirmed_dispatch = self.task.paused = True
        self.assertEqual(self.win.screenshot(authorized=True).png, _image())
        self.assertTrue(self.task.paused and self.task._unconfirmed_dispatch)

    def test_shared_deadline(self):
        self.change = lambda: time.sleep(.06)
        self.denied("timeout", timeout_ms=40)

    def test_different_png_extent(self):
        self.grab.side_effect = lambda *args: (_image(120, 130), 120, 130, 1.25)
        self.denied("unavailable")

    def test_missing_native_evidence_is_private(self):
        self.grab.side_effect = OSError("private-window-caption")
        with self.assertRaises(d.TaskError) as exc:
            self.win.screenshot(authorized=True)
        self.assertNotIn("private", str(exc.exception.info))

    def test_malformed_data_is_not_an_image(self):
        valid = _image(1, 1)
        for data in (b"", valid[:-1], valid + b"extra", valid[:-14]+b"x"+valid[-13:],
                     _image(2, 1), _image(1, 1, rows=b"\5xxxx"), _image(1, 1, rows=b"\0"),
                     _image(1, 1, rows=b"\0"*800), _image(1, 1, tag=b"x")):
            with self.subTest(size=len(data)), self.assertRaises(d.TaskError):
                capture._validate_png(data, 1, 1, lambda: 5)


@unittest.skipUnless(sys.platform == "win32" and os.getenv("GS_DESKTOP_LIVE_TEST") == "1",
                     "only explicitly compiled Win32 pair")
class LiveExactFrame(unittest.TestCase):
    fixture = fixtures.LiveLifecycle.fixture

    def test_two_same_title_windows(self):
        with self.fixture("pair", write=False) as (task, exe, _, proc, _):
            a, b = _windows(task, exe.name)
            self.assertNotEqual(a.hwnd, b.hwnd)
            self.assertEqual(a.title, b.title)
            self.assertEqual(a.scope[2], proc.pid)
            self.assertEqual(b.scope[2], proc.pid)
            frames = []
            bound = nc._bind
            requested, released = [], []

            def bind(lib, name, *args):
                self.assertNotEqual(name, "screenshot", "display capture is forbidden")
                fn = bound(lib, name, *args)
                if name == "image_buffer_free":
                    def free(handle):
                        released.append(handle.value)
                        return fn(handle)
                    return free
                if name != "screenshot_window_exact":
                    return fn

                def grab(handle, record, result):
                    exact = C.cast(record, C.POINTER(nc._ExactWindow)).contents
                    requested.append(exact.window.id.decode())
                    return fn(handle, record, result)
                return grab

            with patch.object(nc, "_bind", bind):
                for w in (a, b):
                    image = w.screenshot(authorized=True)
                    self.assertEqual(image.window_id, w.scope[0])
                    self.assertTrue(image.png.startswith(capture._SIGNATURE))
                    frames.append(image.png)
            self.assertEqual(requested, [a.scope[0], b.scope[0]])
            self.assertEqual(len(released), 2)
            self.assertNotEqual(*frames, "same-title fixture windows hold distinct documents")
