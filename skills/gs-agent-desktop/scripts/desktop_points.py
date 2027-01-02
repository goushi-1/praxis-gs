"""Physical point conversions. No mouse input, focus change, or reusable hit grants."""
from contextlib import contextmanager
import ctypes as C

import native_controls as nc
from desktop_inventory import _Win32, _function, _provider, _read_owner, _require_main
from desktop_lifecycle import _Watch
from desktop_placement import _displays, _evidence, _physical, _rect
from desktop_task import TaskError, _native_error, check


class _Point(C.Structure):
    _fields_ = [("x", C.c_int32), ("y", C.c_int32)]


def _client(source, hwnd):
    if not isinstance(source, _Win32):
        return _rect(source.client_bounds(hwnd))
    user = C.WinDLL("user32", use_last_error=True, winmode=0x800)
    p = C.c_void_p
    get = _function(user, "GetClientRect", C.c_int, p, p)
    convert = _function(user, "ClientToScreen", C.c_int, p, C.POINTER(_Point))
    # Never guess a mirrored coordinate from the position of an outer edge.
    C.set_last_error(0)
    flags = source.style(hwnd, -20)
    check(flags or not C.get_last_error(), "cannot confirm window layout", "unavailable")
    check(not flags & 0x00400000, "mirrored client", "unsupported")
    rect = (C.c_int32 * 4)()
    check(get(hwnd, rect) and rect[0] == rect[1] == 0, "client geometry unavailable", "unavailable")
    origin, end = _Point(), _Point(rect[2], rect[3])
    check(convert(hwnd, C.byref(origin)) and convert(hwnd, C.byref(end)),
          "client offset unavailable", "unavailable")
    return _rect((origin.x, origin.y, end.x - origin.x, end.y - origin.y))


def _contains(box, x, y):
    left, top, width, height = box
    return left <= x < left + width and top <= y < top + height


def _translate(space, x, y, area, client, screens):
    box = {"client": client, "window": area, "screen": None}[space]
    if box:
        x, y = x + box[0], y + box[1]
    check(_contains(area, x, y), "outside the target frame", "policy_denied")
    monitors = [(name, scale) for name, bounds, scale in screens if _contains(bounds, x, y)]
    check(len(monitors) == 1, "point is outside displays or overlaps displays", "unavailable")
    display, scale = monitors[0]
    local = (x - client[0], y - client[1]) if _contains(client, x, y) else None
    check(space != "client" or local is not None, "outside the client", "policy_denied")
    return dict(screen=(x, y), window=(x - area[0], y - area[1]), client=local,
                display_id=display, display_scale=scale)


def _hit(source, w, point):
    if not isinstance(source, _Win32):
        return source.point_hit(w.hwnd, point)
    user = C.WinDLL("user32", use_last_error=True, winmode=0x800)
    p = C.c_void_p
    ancestor = _function(user, "GetAncestor", p, p, C.c_uint32)
    hit = _function(user, "WindowFromPhysicalPoint", p, _Point)
    local = _function(user, "ScreenToClient", C.c_int, p, C.POINTER(_Point))
    screen = _function(user, "ClientToScreen", C.c_int, p, C.POINTER(_Point))
    x, y = point["screen"]
    at = _Point(x, y)
    if point["client"] is not None:
        check(local(w.hwnd, C.byref(at)) and (at.x, at.y) == point["client"]
              and screen(w.hwnd, C.byref(at)) and (at.x, at.y) == (x, y),
              "client coordinates do not round-trip", "unavailable")
    child = hit(at)
    if not child:
        return ("unavailable", None)
    if ancestor(child, 2) != w.hwnd:  # GA_ROOT, never GA_ROOTOWNER
        return ("obstructed", None)
    # Query only descendants of the exact frame. No names or unrelated HWNDs in results.
    pair, _ = _read_owner(w.task, source, child)
    if pair[0] != w.scope[2] or not source.enabled(child) or not source.visible(child):
        return ("unavailable", None)
    try:
        _, dpi, _ = nc._dpi_queries()
        for target in {w.hwnd, child}:
            nc._check_pixel_dpi(target)
            if dpi(target) != 96 * point["display_scale"]:
                return ("dpi_unverified", None)
    except ValueError:
        return ("dpi_unverified", None)
    check(hit(at) == child and ancestor(child, 2) == w.hwnd, "point target changed", "window_changed")
    after, _ = _read_owner(w.task, source, child)
    check(pair == after, "point ownership changed", "window_changed")
    return ("inside_window", (child, pair))


@contextmanager
def _fixed_frame(w):
    """Keep every owner check in one physical space through final guard exit."""
    expected = None
    with _require_main(w.task, w.hwnd) as observed:
        def require(area):
            nonlocal expected
            if (expected is not None and area != expected) or (observed and observed != {area}):
                w.task._invalidate_observations(w.hwnd)
                raise TaskError("window_changed", "window moved during hit verification")
            expected = area

        # All overlapping rounds for this task and HWND must see a
        # contradiction, including lists obtained by a nested identity check.
        w.task._pixel_frames.append((w.scope[0], observed))
        try:
            yield require
            if expected is not None:
                require(expected)
        finally:
            w.task._pixel_frames.pop()


def _sample(w, source, watch, space, x, y):
    screens = _displays(w)
    _, area, normal = _evidence(w, source, watch, allow_maximized=True)
    client = _client(source, w.hwnd)
    result = _translate(space, x, y, area, client, screens)
    hit, identity = _hit(source, w, result)
    w._dispatch_identity()
    check(_displays(w) == screens, "display changed during hit verification", "window_changed")
    watch.remaining()
    result.update(hit=hit, delivery="not_sent")
    # All evidence, even what will not be returned, participates in comparison.
    return result, identity, screens, area, client, normal


def _point_arguments(w, x, y, space):
    check(w._exact and w.title and w.hwnd in w.task._inventory_classes,
          "bind an exact inventory window first", "unavailable")
    check(type(space) is str and space in ("screen", "window", "client")
          and all(type(v) is int and -(2**31) <= v < 2**31 for v in (x,y)),
          "expected a point in signed physical pixels")


def point(w, x, y, space, timeout_ms):
    watch = _Watch(w.task, timeout_ms)
    _point_arguments(w, x, y, space)
    try:
        with watch, w.task.timed("point"):
            source = _provider(w.task)
            with _physical(source), _fixed_frame(w) as require:
                first = _sample(w, source, watch, space, x, y)
                require(first[3])
                second = _sample(w, source, watch, space, x, y)
                check(first == second, "point or target changed", "window_changed")
                watch.remaining()
        return second[0]
    except (OSError, ValueError, C.ArgumentError) as exc:
        w.task._invalidate_observations(w.hwnd)
        if isinstance(exc, TaskError):
            raise
        raise TaskError(_native_error(exc), "cannot verify physical coordinates") from None
