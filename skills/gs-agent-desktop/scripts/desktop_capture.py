"""Read a single explicit target into an owned PNG. A capture never authorizes input."""
import ctypes as C
from dataclasses import dataclass, field
import math
import struct
import zlib

import native_controls as nc
from desktop_inventory import _Win32, _provider
from desktop_lifecycle import _Watch
from desktop_placement import _displays, _evidence, _physical, _rect
from desktop_task import TaskError, _native_error, check


_MAX_BYTES = _MAX_PIXELS = 64 * 1024 * 1024
_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class _Regions:
    __slots__ = ()

    def crop(self, x, y, width, height, *, timeout_ms=5000):
        """Extract a region of this image without capturing any additional pixels."""
        from desktop_regions import crop
        return crop(self, x, y, width, height, timeout_ms)


@dataclass(frozen=True, slots=True)
class Capture(_Regions):
    window_id: str
    bounds: tuple[int, int, int, int]
    scale: float
    png: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class DisplayCapture(_Regions):
    display_id: str
    bounds: tuple[int, int, int, int]
    scale: float
    png: bytes = field(repr=False)


class _Screen(C.Structure):
    # ABI 7 AdScreenshotTarget. FullScreen selects display 0, not the virtual desktop.
    _fields_ = [("kind", C.c_int32), ("screen_index", C.c_uint64)]


def _valid(ok):
    check(ok, "invalid or unavailable capture", "unavailable")


def _validate_png(png, width, height, remaining, consume=None):
    """Check the complete native WIC frame, including compressed row sizes and CRCs."""
    _valid(0 < width <= _MAX_PIXELS and 0 < height <= _MAX_PIXELS // width)
    _valid(len(png) <= _MAX_BYTES and png.startswith(_SIGNATURE))
    stream = zlib.decompressobj()
    offset, produced, row_size = 8, 0, 0
    raw = memoryview(png)
    while offset + 12 <= len(raw):
        remaining()
        size, kind = struct.unpack_from(">I4s", raw, offset)
        end = offset + size + 8
        _valid(end + 4 <= len(raw) and zlib.crc32(raw[offset+4:end]) == int.from_bytes(raw[end:end+4], "big"))
        data = raw[offset+8:end]
        if not row_size:
            _valid(kind == b"IHDR" and size == 13)
            w, h, bits, color, compression, filtering, interlace = struct.unpack(">IIBBBBB", data)
            _valid((w, h) == (width, height) and bits == 8 and color in (2, 6)
                   and compression == filtering == interlace == 0)
            row_size = 1 + width * (4 if color == 6 else 3)
        elif kind == b"IDAT":
            while data:
                remaining()
                # No large allocation even if native data is corrupt.
                block = stream.decompress(data, min(1 << 20, row_size * height - produced + 1))
                _valid(not stream.unused_data and produced + len(block) <= row_size * height)
                _valid(all(f <= 4 for f in block[(-produced) % row_size::row_size]))
                if consume is not None:
                    consume(block, row_size, 4 if color == 6 else 3)
                produced += len(block)
                data = stream.unconsumed_tail
        elif kind == b"IEND":
            _valid(size == 0 and end + 4 == len(raw) and stream.eof and produced == row_size * height)
            return
        else:
            _valid(kind[0] & 32 and kind not in (b"acTL", b"fcTL", b"fdAT"))
        offset = end + 4
    _valid(False)


def _copy_image(native, target, remaining):
    """Bind release before capture. No borrowed memory escapes even on invalid metadata."""
    check(isinstance(native, nc.NativeControls) and native.path == nc.BUNDLED_DLL,
          "require the bundled Windows adapter", "unsupported")
    native._ready()
    lib = native._lib
    ptr = C.c_void_p
    release = nc._bind(lib, "image_buffer_free", None, ptr)
    data = nc._bind(lib, "image_buffer_data", ptr, ptr)
    length = nc._bind(lib, "image_buffer_size", C.c_uint64, ptr)
    width = nc._bind(lib, "image_buffer_width", C.c_uint32, ptr)
    height = nc._bind(lib, "image_buffer_height", C.c_uint32, ptr)
    fmt = nc._bind(lib, "image_buffer_format", C.c_int32, ptr)
    scale = nc._bind(lib, "image_buffer_scale_factor", C.c_double, ptr)
    if type(target) is nc._ExactWindow:
        name = "screenshot_window_exact"
        capture = nc._bind(lib, "screenshot_window_exact", C.c_int32, ptr,
                           C.POINTER(nc._ExactWindow), C.POINTER(ptr))
    else:
        check(type(target) is _Screen and target.kind == 0 and C.sizeof(_Screen) == 16
              and _Screen.screen_index.offset == 8, "invalid display capture ABI", "unsupported")
        name = "screenshot"
        capture = nc._bind(lib, "screenshot", C.c_int32, ptr, C.POINTER(_Screen), C.POINTER(ptr))
    result = ptr()
    remaining()
    try:
        code = capture(native.handle, C.byref(target), C.byref(result))
        if code:
            raise nc.NativeFailure(name, code, lib)
        remaining()
        _valid(result.value and fmt(result) == 0)
        w, h, size, factor = width(result), height(result), length(result), scale(result)
        _valid(0 < w * h <= _MAX_PIXELS and 0 < size <= _MAX_BYTES and math.isfinite(factor) and factor > 0)
        address = data(result)
        _valid(address)
        return C.string_at(address, size), w, h, factor
    finally:
        if result.value:
            release(result)


def _sample(w, source, watch):
    row, area, normal = _evidence(w, source, watch, allow_maximized=True)
    frames = {area}
    if isinstance(source, _Win32):
        # Modern capture can omit invisible frame edges. Never guess an inset.
        rect = (C.c_int32 * 4)()
        if source.attribute(w.hwnd, 9, C.byref(rect), C.sizeof(rect)) == 0:
            frames.add(_rect((rect[0], rect[1], rect[2]-rect[0], rect[3]-rect[1])))
    return row, area, normal, frames


def screenshot(w, authorized, timeout_ms):
    watch = _Watch(w.task, timeout_ms)
    check(w._exact and w.title and w.hwnd in w.task._inventory_classes,
          "bind an exact inventory window before capture", "unavailable")
    check(authorized is True, "window capture is outside the authorized scope", "permission")
    try:
        with watch, w.task.timed("screenshot"):
            source = _provider(w.task)
            with _physical(source):
                screens = _displays(w)
                before = _sample(w, source, watch)
                check(screens == _displays(w), "display changed before capture", "window_changed")
                watch.remaining()
                exact = nc._exact_input(before[0])
                watch.stage = "window_capture"
                png, width, height, scale = _copy_image(w.backend.native, exact, watch.remaining)
                watch.stage = "capture_verify"
                watch.remaining()
                _validate_png(png, width, height, watch.remaining)
                candidates = [frame for frame in before[3] if frame[2:] == (width, height)]
                check(len(candidates) == 1, "unproven capture coordinates", "unavailable")
                check(screens == _displays(w) and before == _sample(w, source, watch)
                      and screens == _displays(w),
                      "display, frame or window changed during capture", "window_changed")
                watch.remaining()
        return Capture(w.scope[0], candidates[0], scale, png)
    except (OSError, ValueError, C.ArgumentError, zlib.error, struct.error, OverflowError) as exc:
        w.task._invalidate_observations(w.hwnd)
        if isinstance(exc, TaskError):
            raise
        raise TaskError(_native_error(exc), "exact window capture failed") from None


def _display(record):
    check(type(record) is dict and type(record.get("id")) is str and record["id"]
          and type(record.get("scale")) in (float, int) and math.isfinite(record["scale"])
          and record["scale"] > 0 and type(record.get("primary")) is bool,
          "use an intact display record", "unavailable")
    return (record["id"], _rect(record.get("bounds")), record["scale"], record["primary"])


def _ordered(task):
    # The native index follows the original enumeration, never the spatial or ID sort.
    rows = tuple(_display(item) for item in task.displays())
    check(rows and len(set(r[0] for r in rows)) == len(rows),
          "ambiguous display inventory", "unavailable")
    return rows


def _read_display(task, display, expected, watch, *, layout=None):
    rows = _ordered(task)
    # A mosaic authorizes a specific *ordered* topology. Two matching
    # samples from another layout cannot authorize an intermediate grab.
    check(layout is None or rows == layout, "display inventory changed", "window_changed")
    check(expected == _display(display) and expected in rows, "recheck the selected display", "window_changed")
    target = _Screen(0, rows.index(expected))
    watch.remaining()
    watch.stage = "display_capture"
    png, width, height, scale = _copy_image(task.backend.native, target, watch.remaining)
    watch.stage = "display_verify"
    watch.remaining()
    _validate_png(png, width, height, watch.remaining)
    check(rows == _ordered(task) and expected == _display(display)
          and (width, height) == expected[1][2:] and scale == expected[2],
          "display geometry, scale or order changed", "window_changed")
    watch.remaining()
    return DisplayCapture(expected[0], expected[1], scale, png)


def screenshot_display(task, display, authorized, timeout_ms):
    watch = _Watch(task, timeout_ms)
    check(authorized is True, "full display capture requires authorization", "permission")
    expected = _display(display)
    try:
        with watch, task.timed("display_capture"):
            with _physical(_provider(task)):
                return _read_display(task, display, expected, watch)
    except (OSError, ValueError, C.ArgumentError, zlib.error, struct.error, OverflowError) as exc:
        task._invalidate_observations()
        if isinstance(exc, TaskError):
            raise
        raise TaskError(_native_error(exc), "display capture failed") from None
