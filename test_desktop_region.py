"""Crop only local byte buffers. Virtual monitors are always synthetic."""
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch
import zlib

from test_desktop_capture import capture, d, _chunk, _image, Frames

with patch.object(sys, "path", [str(Path(d.__file__).parent), *sys.path]):
    import desktop_regions as region


def unpack(data):
    assert data[:8] == capture._SIGNATURE
    width, height = struct.unpack_from(">II", data, 16)
    size = int.from_bytes(data[33:37], "big")
    raw = zlib.decompress(data[41:41+size])
    assert len(raw) == height*(1+4*width)
    return [raw[i+1:i+1+4*width] for i in range(0,len(raw),1+4*width)]


class Regions(unittest.TestCase):
    def setUp(self):
        self.frame = capture.Capture("w-9",(-42,18,2,2),1.25,
              _image(2,2,rows=b"\0abcdefgh\0ijklmnop"))

    def test_offset_and_pixels(self):
        cut = self.frame.crop(1,0,1,2)
        self.assertEqual((cut.window_id,cut.bounds,cut.scale),("w-9",(-41,18,1,2),1.25))
        self.assertEqual(unpack(cut.png),[b"efgh",b"mnop"])
        self.assertEqual(unpack(cut.crop(0,1,1,1).png),[b"mnop"])

    def test_bad_regions(self):
        for rect in ((0,-1,1,2),(-1,0,2,2),(0,0,0,1),(0,0,2,3),(1,1,2,1),(True,0,1,1)):
            with self.subTest(rect=rect), self.assertRaises(d.TaskError):
                self.frame.crop(*rect)

    def test_png_filters(self):
        # Independent wire examples. First row channels [1..8], second [9..16].
        for kind, raw in enumerate((bytes(range(9,17)), bytes((9,10,11,12,4,4,4,4)),
                                    b"\x08"*8, bytes((9,9,10,10,6,6,6,6)), bytes((8,8,8,8,4,4,4,4)))):
            rows=b"\0"+bytes(range(1,9))+bytes([kind])+raw
            source=capture.DisplayCapture("left",(-2,0,2,2),1.5,_image(2,2,rows=rows))
            self.assertEqual(unpack(source.crop(1,1,1,1).png),[bytes(range(13,17))],kind)

    def test_rgb_to_rgba(self):
        png=(capture._SIGNATURE+_chunk(b"IHDR",struct.pack(">IIBBBBB",2,1,8,2,0,0,0))
             +_chunk(b"IDAT",zlib.compress(b"\0abcdef"))+_chunk(b"IEND",b""))
        source=capture.DisplayCapture("left",(-2,0,2,1),1.5,png)
        self.assertEqual(unpack(source.crop(0,0,2,1).png),[b"abc\xffdef\xff"])

    def test_split_compressed_blocks(self):
        compressed=zlib.compress(b"\0abcdefgh\0ijklmnop")
        data=self.frame.png[:33]+b"".join(_chunk(b"IDAT",bytes([c])) for c in compressed)+_chunk(b"IEND",b"")
        frame=capture.Capture("w-9",(-2,0,2,2),1.25,data)
        self.assertEqual(unpack(frame.crop(1,0,1,2).png),[b"efgh",b"mnop"])

    def test_crc_after_region(self):
        frame=capture.Capture("w-9",(-2,0,2,2),1.25,self.frame.png[:-2]+b"zz")
        with self.assertRaises(d.TaskError):
            frame.crop(0,0,1,1)

    def test_deadline_includes_deflate(self):
        clock=[1.]
        original=region._encode

        def expire(*args):
            image=original(*args)
            clock[0]+=.030
            return image

        with patch.object(region.time,"perf_counter",side_effect=lambda:clock[0]), \
             patch.object(region,"_encode",expire), self.assertRaises(d.TaskError) as err:
            self.frame.crop(1,1,1,1,timeout_ms=25)
        self.assertEqual(err.exception.code,"timeout")


class Mosaic(unittest.TestCase):
    def setUp(self):
        self.b=Frames()
        self.b.monitors=[dict(id="A",bounds=[0,0,2,2],primary=True,scale=1.5),
                         dict(id="B",bounds=[-2,-1,1,2],primary=False,scale=1.)]
        self.task=self.enterContext(d.DesktopTask(backend=self.b))
        self.selected=self.task.displays()
        self.effect=lambda:None
        self.grab=self.enterContext(patch.object(capture,"_copy_image",side_effect=self.read))

    def read(self,native,record,remaining):
        self.assertIs(native,self.b)
        self.assertEqual(record.kind,0)
        i=record.screen_index
        self.assertEqual(i,self.grab.call_count-1)
        remaining()
        w=1 if i else 2
        rows=(b"\0"+(b"aaaa" if not i else b"bbbb")*w)*2
        self.effect()
        return (_image(w,2,rows=rows),w,2,1.0 if i else 1.5)

    def tearDown(self):
        self.assertFalse(self.b.log)
        self.b.activate.assert_not_called()

    def test_negative_origin_and_transparent_gaps(self):
        frame=self.task.virtual_desktop(self.selected,authorized=True)
        self.assertEqual(frame.bounds,(-2,-1,4,3))
        self.assertFalse(frame.simultaneous)
        self.assertEqual([d[2] for d in frame.displays],[1.5,1.0])
        self.assertEqual(self.grab.call_count,2)
        self.assertEqual(unpack(frame.png),[b"bbbb"+bytes(12),b"bbbb"+bytes(4)+b"a"*8,bytes(8)+b"a"*8])

    def test_no_implicit_desktop(self):
        with self.assertRaises(d.TaskError):
            self.task.virtual_desktop(self.selected)
        self.grab.assert_not_called()

    def test_only_one_of_two_selected(self):
        with self.assertRaises(d.TaskError):
            self.task.virtual_desktop(self.selected[:1],authorized=True)
        self.grab.assert_not_called()

    def test_mirrored_layout_is_ambiguous(self):
        self.b.monitors[1]["bounds"]=[1,1,2,2]
        with self.assertRaises(d.TaskError) as err:
            self.task.virtual_desktop(self.selected,authorized=True)
        self.assertEqual(err.exception.code,"ambiguous")
        self.grab.assert_not_called()

    def test_oversized_gap(self):
        self.b.monitors[1]["bounds"]=[-20000,-20000,1,1]
        with self.assertRaises(d.TaskError):
            self.task.virtual_desktop(self.selected,authorized=True)
        self.grab.assert_not_called()

    def test_device_change_discards_all(self):
        self.effect=lambda:self.b.monitors.pop()
        with self.assertRaises(d.TaskError) as err:
            self.task.virtual_desktop(self.selected,authorized=True)
        self.assertEqual(err.exception.code,"window_changed")
        self.grab.assert_called_once()

    def test_input_latched_between_frames(self):
        self.effect=lambda:setattr(self.b,"tick",2)
        with self.assertRaises(d.TaskError) as err:
            self.task.virtual_desktop(self.selected,authorized=True)
        self.assertEqual(err.exception.code,"input_conflict")
        self.grab.assert_called_once()
        self.assertTrue(self.task.paused)
