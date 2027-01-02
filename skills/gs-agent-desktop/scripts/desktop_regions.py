"""Local PNG regions and explicit multi-display composition in physical pixels."""
import ctypes as C
from dataclasses import dataclass, field, replace
import struct
import time
import zlib

from desktop_capture import _MAX_BYTES, _MAX_PIXELS, _SIGNATURE, _display, _ordered, _validate_png, _valid
from desktop_inventory import _provider
from desktop_lifecycle import _Watch
from desktop_placement import _physical
from desktop_task import TaskError, _native_error, _timeout, check


@dataclass(frozen=True, slots=True)
class DesktopCapture:
    bounds: tuple[int, int, int, int]
    displays: tuple
    png: bytes = field(repr=False)
    simultaneous: bool = False


def _chunk(name, data):
    return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(data, zlib.crc32(name)))


def _encode(pixels, width, height, remaining):
    """Create non-interlaced RGBA. No file, profile, text chunks or external encoders."""
    encoder = zlib.compressobj(3)
    payload = bytearray()
    stride = 4 * width
    _valid(len(pixels) == height * stride)
    for i in range(0, len(pixels), stride):
        if i % (32 * stride) == 0:
            remaining()
        payload.extend(encoder.compress(b"\0" + pixels[i:i+stride]))
        _valid(len(payload) <= _MAX_BYTES)
    payload.extend(encoder.flush())
    _valid(len(payload) + 57 <= _MAX_BYTES)
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return _SIGNATURE + _chunk(b"IHDR", header) + _chunk(b"IDAT", payload) + _chunk(b"IEND", b"")


def _unfilter(kind, row, prev, channels):
    # PNG 1.2 section 6. Each byte depends only on the already reconstructed
    # left byte and the previous row. Ties in Paeth use left, then up.
    if kind == 0:
        return
    for i in range(len(row)):
        a = row[i-channels] if i >= channels else 0
        b = prev[i]
        if kind == 1:
            value = a
        elif kind == 2:
            value = b
        elif kind == 3:
            value = (a + b) // 2
        else:
            c = prev[i-channels] if i >= channels else 0
            pa, pb, pc = abs(b-c), abs(a-c), abs(a+b-2*c)
            value = a if pa <= pb and pa <= pc else b if pb <= pc else c
        row[i] = (row[i] + value) & 255


def _blit(frame, source, pixels, stride, offset, remaining):
    """Decode only the prefix needed by the region. Still validate the entire PNG."""
    sx, sy, width, height = source
    dx, dy = offset
    prior, pending = bytearray(), bytearray()
    line = 0

    def rows(block, size, channels):
        nonlocal line, prior
        if line >= sy + height:
            return
        pending.extend(block)
        start = 0
        while start + size <= len(pending) and line < sy + height:
            if not line % 16:
                remaining()
            if not prior:
                prior = bytearray(size-1)
            # Left predictors never depend on pixels to the right of this crop.
            row = pending[start+1:start+1+(sx+width)*channels]
            _unfilter(pending[start], row, prior, channels)
            prior = row
            if line >= sy:
                colors = row[sx*channels:]
                if channels == 3:
                    rgba = bytearray(b"\xff") * (4 * width)
                    for index in range(3):
                        rgba[index::4] = colors[index::3]
                    colors = rgba
                pos = ((dy+line-sy)*stride+dx)*4
                pixels[pos:pos+4*width] = colors
            start += size
            line += 1
        del pending[:start]

    _validate_png(frame.png, *frame.bounds[2:], remaining, rows)
    _valid(line == sy + height)


def crop(frame, x, y, width, height, timeout_ms):
    """Pixel indices are relative to the captured image, including negative-origin monitors."""
    end = time.perf_counter() + _timeout(timeout_ms)/1000

    def remaining():
        check(time.perf_counter() < end, "region deadline", "timeout")

    left, top, w, h = frame.bounds
    check(all(type(v) is int for v in (x,y,width,height)) and x >= 0 and y >= 0
          and 0 < width <= w-x and 0 < height <= h-y and width * height <= _MAX_PIXELS,
          "region must be inside the captured frame")
    pixels = bytearray(width*height*4)
    try:
        _blit(frame, (x,y,width,height), pixels, width, (0,0), remaining)
        png = _encode(pixels,width,height,remaining)
    except (zlib.error, struct.error):
        raise TaskError("unavailable", "invalid frame data") from None
    remaining()
    return replace(frame, bounds=(left+x, top+y, width, height), png=png)


def _layout(rows):
    check(rows and len(rows) <= 64, "invalid display count", "unavailable")
    rects = [record[1] for record in rows]
    left = min(x for x,_,_,_ in rects)
    top = min(y for _,y,_,_ in rects)
    for i,(x,y,w,h) in enumerate(rects):
        for px,py,pw,ph in rects[:i]:
            check(x+w <= px or px+pw <= x or y+h <= py or py+ph <= y,
                  "overlapping or mirrored displays", "ambiguous")
    width = max(x+w for x,_,w,_ in rects) - left
    height = max(y+h for _,y,_,h in rects) - top
    check(0 < width*height <= _MAX_PIXELS, "virtual desktop exceeds capture budget", "unavailable")
    return left,top,width,height


def desktop(task, displays, authorized, timeout_ms):
    """All displays must be in scope. Each image is copied and released before the next."""
    from desktop_capture import _read_display
    watch = _Watch(task, timeout_ms)
    check(authorized is True, "all displays require authorization", "permission")
    check(type(displays) in (list,tuple) and 1 <= len(displays) <= 64, "need all display records")
    expected = tuple(map(_display, displays))
    rect = _layout(expected)
    x0, y0, width, height = rect
    try:
        with watch, task.timed("desktop_capture"), _physical(_provider(task)):
            check(expected == _ordered(task), "display inventory changed", "window_changed")
            pixels = bytearray(width*height*4)  # Transparent holes are not desktop pixels.
            for current, record in zip(expected, displays, strict=True):
                watch.remaining()
                check(tuple(map(_display, displays)) == _ordered(task) == expected,
                      "display inventory changed", "window_changed")
                frame = _read_display(task, record, current, watch, layout=expected)
                x,y,w,h = frame.bounds
                _blit(frame, (0,0,w,h), pixels, width, (x-x0,y-y0), watch.remaining)
            png = _encode(pixels, width, height, watch.remaining)
            check(tuple(map(_display, displays)) == _ordered(task) == expected,
                  "display inventory changed", "window_changed")
            watch.remaining()
        return DesktopCapture(rect, expected, png)
    except (ValueError, OSError, C.ArgumentError, zlib.error, struct.error, OverflowError) as exc:
        task._invalidate_observations()
        if isinstance(exc, TaskError):
            raise
        raise TaskError(_native_error(exc), "cannot capture the virtual desktop") from None
