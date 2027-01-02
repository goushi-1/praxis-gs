"""Offline only. Never request a real display, even when the live fixture flag is set."""
import ctypes as C
import unittest
from unittest.mock import Mock, patch

from test_desktop_capture import capture, d, nc, Frames, _image


class Displays(unittest.TestCase):
    def setUp(self):
        self.b = Frames()
        self.b.monitors = [dict(id="z", bounds=[0, 0, 320, 240], primary=True, scale=1.0),
                           dict(id="a", bounds=[-280, 20, 280, 130], primary=False, scale=1.25)]
        self.task = self.enterContext(d.DesktopTask(backend=self.b))
        self.display = self.task.displays()[1].copy()
        self.sample = (_image(),280,130,1.25)
        self.effect = lambda: None
        self.grab = self.enterContext(patch.object(capture, "_copy_image", side_effect=self.read))

    def read(self, native, target, remaining):
        self.assertIs(native,self.b)
        self.assertEqual((target.kind, target.screen_index),(0,1))
        self.effect()
        remaining()
        return self.sample

    def tearDown(self):
        self.assertFalse(self.b.log or self.task.grants)
        self.b.activate.assert_not_called()
        self.assertLessEqual(self.grab.call_count,1)

    def deny(self, code):
        with self.assertRaises(d.TaskError) as err:
            self.task.screenshot(self.display, authorized=True)
        self.assertEqual((err.exception.code,err.exception.info["delivery"]),(code,"not_sent"))

    def test_display_record_preserves_order_negative_origin_and_scale(self):
        image = self.task.screenshot(self.display,authorized=True)
        self.assertEqual(image.bounds,(-280,20,280,130))
        self.assertEqual((image.display_id,image.scale,image.png),("a",1.25,self.sample[0]))
        self.assertNotIn("PNG",repr(image))

    def test_no_authority_no_capture(self):
        for confirmed in (1, "yes", None, False):
            with self.assertRaises(d.TaskError) as err:
                self.task.screenshot(self.display,authorized=confirmed)
            self.assertEqual(err.exception.code,"permission")
        self.grab.assert_not_called()

    def test_no_bare_index(self):
        self.display=1
        self.deny("unavailable")
        self.grab.assert_not_called()

    def test_not_present_anymore(self):
        self.b.monitors.pop()
        self.deny("window_changed")
        self.grab.assert_not_called()

    def test_stale_scale_before(self):
        self.b.monitors[1]["scale"]=1.5
        self.deny("window_changed")
        self.grab.assert_not_called()

    def test_duplicate_id(self):
        self.b.monitors[0]["id"]="a"
        self.deny("unavailable")
        self.grab.assert_not_called()

    def test_scale_changes_during_read(self):
        self.effect=lambda:self.b.monitors[1].update(scale=1.5)
        self.deny("window_changed")

    def test_primary_changes_during_read(self):
        self.effect=lambda:self.b.monitors[0].update(primary=False)
        self.deny("window_changed")

    def test_request_mutated_during_read(self):
        self.effect=lambda:self.display.update(id="z")
        self.deny("window_changed")

    def test_order_changes_during_read(self):
        self.effect=self.b.monitors.reverse
        self.deny("window_changed")

    def test_native_extent_mismatch(self):
        self.sample=(_image(320,240),320,240,1.25)
        self.deny("window_changed")

    def test_native_scale_mismatch(self):
        self.sample=(_image(),280,130,1.0)
        self.deny("window_changed")

    def test_takeover(self):
        self.effect=lambda:setattr(self.b,"tick",13)
        self.deny("input_conflict")
        self.assertTrue(self.task.paused)

    def test_timeout_no_fallback(self):
        self.grab.side_effect=TimeoutError("do not retry")
        self.deny("timeout")
        self.grab.assert_called_once()


class ScreenABI(unittest.TestCase):
    def test_pointer_value_and_single_release(self):
        native = nc.NativeControls()
        native._ready = Mock()
        lib = native._lib = Mock()
        native.handle = 11
        png = _image()
        data = C.create_string_buffer(png)
        lib.ad_image_buffer_data.return_value = C.addressof(data)
        lib.ad_image_buffer_size.return_value = len(png)
        lib.ad_image_buffer_width.return_value = 280
        lib.ad_image_buffer_height.return_value = 130
        lib.ad_image_buffer_scale_factor.return_value = 1.25
        lib.ad_image_buffer_format.return_value = 0

        def take(handle, record, result):
            self.assertEqual(handle, 11)
            target = C.cast(record,C.POINTER(capture._Screen)).contents
            self.assertEqual((C.sizeof(target),target.kind,target.screen_index),(16,0,2))
            C.cast(result,C.POINTER(C.c_void_p))[0]=13
            return 0

        lib.ad_screenshot.side_effect=take
        image=capture._copy_image(native,capture._Screen(0,2),lambda: 900)
        self.assertEqual(image,(png,280,130,1.25))
        lib.ad_screenshot_window_exact.assert_not_called()
        lib.ad_screenshot.assert_called_once()
        lib.ad_image_buffer_free.assert_called_once()
        self.assertEqual(lib.ad_image_buffer_free.call_args.args[0].value,13)
