"""Verified, non-activating physical window placement on the existing task adapter."""
from contextlib import contextmanager, nullcontext
import ctypes as C
import time

import native_controls as nc
from desktop_inventory import _Win32, _condition, _function, _provider, _read_owner, _require_main
from desktop_lifecycle import _Watch, _state
from desktop_task import TaskError, _box, _exclusive, _native_error, check


class _WindowOp(C.Structure):
    # Upstream 1.4.1 AdWindowOp by value. Only frame operations are background-safe.
    _fields_ = [("kind", C.c_int32), ("width", C.c_double), ("height", C.c_double),
                ("x", C.c_double), ("y", C.c_double)]


@contextmanager
def _physical(source):
    """Use physical units on this thread only, including inside the synchronous ABI call."""
    if not isinstance(source, _Win32):
        yield
        return
    user = C.WinDLL("user32", winmode=0x800, use_last_error=True)
    switch = _function(user, "SetThreadDpiAwarenessContext", C.c_void_p, C.c_void_p)
    previous = switch(-4)  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
    check(previous, "cannot establish physical frame coordinates", "unsupported")
    try:
        yield
    finally:
        check(switch(previous), "unable to restore thread DPI context", "unavailable")


def _frame(source, hwnd):
    if not isinstance(source, _Win32):
        return source.frame(hwnd)
    user = C.WinDLL("user32", winmode=0x800, use_last_error=True)
    rect = (C.c_int32 * 4)()
    check(source.bounds(hwnd, rect), "missing physical window bounds", "unavailable")
    normal = not _function(user, "IsZoomed", C.c_int, C.c_void_p)(hwnd)
    return (rect[0], rect[1], rect[2]-rect[0], rect[3]-rect[1]), normal


def _rect(raw):
    box = _box(raw)
    check(box and all(x == int(x) and abs(x) <= 1_000_000 for x in box),
          "need integral physical window or display bounds", "unavailable")
    return tuple(map(int, box))


def _evidence(w, source, watch):
    """Verify DLL identity, OS ownership, usability and independent geometry together."""
    task = w.task
    with _require_main(task, w.hwnd) as frames:
        watch.remaining()
        w.verify()
        wid, app, pid, _, tid = w.scope
        rows = [r for r in task._exact_rows(app, wid) if r["window_id"] == wid]
        check(len(rows) == 1, "window unavailable or ambiguous", "window_changed")
        row, = rows
        check((row["pid"], row["thread_id"], row["app"], row["title"]) == (pid, tid, app, w.title),
              "exact document changed", "window_changed")
        check(row["accessible"], "lost access", "unavailable")
        area, normal = _frame(source, w.hwnd)
        area = _rect(area)
        check(area == _rect(row["bounds"]), "window moved during observation", "window_changed")
        _, facts = _read_owner(task, source, w.hwnd, details=True)
        check(not _condition(facts) and normal is True, "require a normal, enabled main window", "unavailable")
        check(w.backend.window_title(w.hwnd) == w.title, "document changed", "window_changed")
        w.verify()
        watch.remaining()
        # GetWindowRect also runs inside owner checks, both before and
        # after _frame. A later match cannot erase a conflicting sample.
        if frames and frames != {area}:
            task._invalidate_observations(w.hwnd)
            verifying = watch.stage == "placement_verify"
            reason = "inconsistent_frame"
            if verifying:
                # Distinguish an ongoing rollback from transient movement
                # for diagnostics only. Neither permits success or a retry.
                current, _ = _frame(source, w.hwnd)
                watch.remaining()
                if _rect(current) != area:
                    reason = "frame_changed"
            raise TaskError("verification_failed" if verifying else "unavailable",
                            "frame changed during window verification", evidence=reason)
        return row, area


def _displays(w):
    items = w.task.displays()
    check(items, "no display geometry", "unavailable")
    return sorted((item["id"], _rect(item["bounds"]), item["scale"]) for item in items)


def _window_dpi(source, hwnd):
    if not isinstance(source, _Win32):
        return source.window_dpi(hwnd)
    user = C.WinDLL("user32", winmode=0x800, use_last_error=True)
    context = _function(user, "GetWindowDpiAwarenessContext", C.c_void_p, C.c_void_p)
    awareness = _function(user, "GetAwarenessFromDpiAwarenessContext", C.c_int, C.c_void_p)
    dpi = _function(user, "GetDpiForWindow", C.c_uint, C.c_void_p)
    return awareness(context(hwnd)), dpi(hwnd)


def _roundtrip(value, native, physical):
    """Test integer virtualization in monitor-relative physical pixels."""
    logical = (2 * value * native + physical) // (2 * physical)
    return (2 * logical * physical + native) // (2 * native) == value


def _grid(source, hwnd, op, before, goal, screens):
    """Do not ask a scaled, legacy HWND for a known inexact coordinate."""
    kind, native = _window_dpi(source, hwnd)
    check(type(kind) is int and kind in (0, 1, 2) and type(native) is int and native > 0,
          "missing target DPI evidence", "unavailable")
    if kind == 2 or goal == before:
        return kind, native
    left, top, width, height = goal
    matches = [(x, y, scale) for _, (x, y, dx, dy), scale in screens
               if x <= left and y <= top and left+width <= x+dx and top+height <= y+dy]
    check(len(matches) == 1, "require one display for a scaled target", "unavailable")
    x, y, scale = matches[0]
    check(type(scale) in (float, int) and 0 < scale <= 64, "missing display scale", "unavailable")
    physical = round(96 * scale)
    check(physical and abs(96 * scale - physical) < .001,
          "inexact display DPI", "unavailable")
    values = (left-x, top-y) if op == "move" else (width, height)
    check(all(_roundtrip(v, native, physical) for v in values),
          "target DPI cannot preserve these physical pixels", "policy_denied", evidence="dpi_roundtrip")
    return kind, native


def _target(op, frame, x, y, width, height, displays):
    if op == "move":
        check(width is height is None and all(type(v) is int and abs(v) <= 1_000_000 for v in (x,y)),
              "move needs signed physical x and y only")
        goal = (x, y, *frame[2:])
    else:
        check(op == "resize" and x is y is None and
              all(type(v) is int and 0 < v <= 1_000_000 for v in (width,height)),
              "resize needs positive integer width and height only")
        goal = (*frame[:2], width, height)
    # Check individual screens, not the bounding rectangle across gaps.
    left, top, dx, dy = goal
    check(any(a <= left and b <= top and left+dx <= a+size_x and top+dy <= b+size_y
              for _, (a,b,size_x,size_y), _ in displays),
          "choose a frame contained in a verified display", "policy_denied")
    return goal


def _prepare(native, row, op, goal):
    check(isinstance(native, nc.NativeControls) and native.path == nc.BUNDLED_DLL,
          "require bundled window placement adapter", "unsupported")
    native._ready()
    check(C.sizeof(_WindowOp) == 40 and [getattr(_WindowOp,k).offset for k,_ in _WindowOp._fields_]
          == [0,8,16,24,32], "unsupported placement ABI", "unsupported")
    call = nc._bind(native._lib, "window_op_exact", C.c_int32, C.c_void_p,
                    C.POINTER(nc._ExactWindow), _WindowOp)
    # Owned ctypes copies. No borrowed pointers survive the native list free.
    record = nc._Window(row["window_id"].encode(), row["title"].encode(), row["app"].encode(),
                        row["pid"], (C.c_double * 4)(*row["bounds"]), True, row["focused"])
    exact = nc._ExactWindow(2, C.sizeof(nc._ExactWindow), record,
                            row["process_instance"].encode(), True)
    request = (_WindowOp(1, x=goal[0], y=goal[1]) if op == "move"
               else _WindowOp(0, width=goal[2], height=goal[3]))

    def send():
        rc = call(native.handle, C.byref(exact), request)
        if rc:
            raise nc.NativeFailure("window_op_exact", rc, native._lib)
    return send


def _confirm(w, source, watch, screens, goal):
    """The DLL allows placement tolerance. Require two exact OS/ABI observations."""
    watch.stage = "placement_verify"
    due = None
    while True:
        # Bound the whole second observation from below. A slow owner/title
        # check after the rectangle was read cannot age that rectangle into
        # a fresh sample. Still reject every rollback observed in the gap.
        started = time.perf_counter()
        check(_displays(w) == screens, "display layout changed", "window_changed")
        _, area = _evidence(w, source, watch)
        check(_displays(w) == screens, "display layout changed", "window_changed")
        watch.remaining()
        if due is None:
            if area == goal:
                due = time.perf_counter() + .130
        else:
            check(area == goal, "placement rolled back", "verification_failed")
            if started >= due:
                return
        delay = .025 if due is None else min(.025, due - time.perf_counter())
        if delay > 0:
            watch.wait(delay)


def placement(w, op, mode, x, y, width, height, timeout_ms):
    task = w.task
    watch = _Watch(task, timeout_ms)
    writing = mode == "background"
    check(type(mode) is str and mode in ("read", "background")
          and (type(op) is str and op in ("move", "resize") or op is None and not writing),
          "expected a frame operation in read or background mode")
    check(w._exact and w.hwnd in task._inventory_classes and w.title,
          "bind an exact inventory candidate first", "unavailable")
    if writing:
        _state(task)
    entered = refused = False
    try:
        with (_exclusive() if writing else nullcontext()), watch:
            source = _provider(task)
            with _physical(source):
                screens = _displays(w)
                row, before = _evidence(w, source, watch)
                check(_displays(w) == screens, "display layout changed", "window_changed")
                report = dict(operation=op, window_id=w.scope[0], before=before, status="observed",
                              delivery="not_sent", dispatch_started=False)
                if op is None:
                    return report
                goal = _target(op, before, x, y, width, height, screens)
                grid = _grid(source, w.hwnd, op, before, goal, screens)
                watch.remaining()
                report.update(target=goal, status="planned")
                if not writing:
                    return report
                _state(task)
                if goal == before:
                    report["status"] = "already"
                    return report
                invoke = _prepare(task.backend.native, row, op, goal)
                task._invalidate_observations()
                watch.stage = "placement_dispatch"
                check(_displays(w) == screens, "display layout changed", "window_changed")
                check(_grid(source, w.hwnd, op, before, goal, screens) == grid,
                      "target DPI changed before dispatch", "window_changed")
                _, current = _evidence(w, source, watch)
                check(current == before, "placement changed before dispatch", "window_changed")
                # A native list and its owner/title checks can block. Keep the
                # original request and revalidate its inputs on the far side.
                check(_displays(w) == screens, "display layout changed", "window_changed")
                check(_window_dpi(source, w.hwnd) == grid,
                      "target DPI changed before dispatch", "window_changed")
                watch.remaining()
                _state(task)
                entered = True
                try:
                    invoke()
                except nc.NativeFailure as native_error:
                    # Only this call's own disposition can prove non-delivery.
                    refused = native_error.disposition == (1, 1)
                    raise
                _confirm(w, source, watch, screens, goal)
                _state(task)
                watch.remaining()
        report.update(status="verified", delivery="confirmed", dispatch_started=True, after=goal)
        return report
    except BaseException as exc:
        uncertain = entered and not refused
        if uncertain:
            task._placement_pending = task._unconfirmed_dispatch = True
            task.paused = True
        code = _native_error(exc)
        if code in ("window_changed", "input_conflict") or watch.signal:
            task.paused = True
        if not isinstance(exc, Exception):
            raise
        error = exc if isinstance(exc, TaskError) else TaskError(code, "window placement failed")
        if watch.signal:
            reason, stage = watch.signal["first"]
            error = TaskError("input_conflict", "foreground or input changed", conflict_reason=reason, stage=stage)
        error.info.setdefault("stage", watch.stage)
        error.info.update(operation=op, dispatch_started=entered, delivery="unknown" if uncertain else "not_sent",
                          recheck_before_retry=uncertain)
        if uncertain:
            error.info["recovery"] = "Inspect the current frame. This task cannot replay an uncertain placement."
        raise error from None
