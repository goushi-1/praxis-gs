"""One authorized pointer move to a freshly proven foreground control. No clicks."""
import ctypes as C
import os
import time

from background_controls import _GuiThreadInfo
from desktop_hit import _arguments, _element_at, _read_hit, _recheck_point
from desktop_inventory import _Win32, _function, _provider
from desktop_lifecycle import _state
from desktop_placement import _physical
from desktop_points import _Point, _fixed_frame, _point_arguments, _sample
from desktop_task import TaskError, _native_error, _timeout, check


def _integrity(source, pid):
    """TokenIntegrityLevel, with all native handles closed even when the SID is unusable."""
    adv = C.WinDLL("advapi32", winmode=0x800)
    p, u = C.c_void_p, C.c_uint32
    token_for = _function(adv, "OpenProcessToken", C.c_int, p, u, C.POINTER(p))
    info = _function(adv, "GetTokenInformation", C.c_int, p, C.c_int, p, u, C.POINTER(u))
    process = source.open(0x1000, False, pid)
    check(process, "process access unavailable", "permission")
    token = p()
    try:
        check(token_for(process, 8, C.byref(token)) and token.value,
              "token query denied", "permission")
        need = u()
        info(token, 25, None, 0, C.byref(need))
        check(28 <= need.value <= 4096, "integrity level unavailable", "permission")
        buf = C.create_string_buffer(need.value)
        check(info(token, 25, buf, len(buf), C.byref(need)) and 28 <= need.value <= len(buf),
              "missing integrity label", "permission")
        # TOKEN_MANDATORY_LABEL contains an in-buffer SID pointer on x64.
        # Parse only the bounded S-1-16-RID form, never dereference arbitrary memory.
        address = p.from_buffer(buf).value
        offset = (address or 0) - C.addressof(buf)
        check(16 <= offset <= need.value-12 and buf[offset:offset+8] == b"\1\1\0\0\0\0\0\x10",
              "invalid mandatory label", "permission")
        return int.from_bytes(buf[offset+8:offset+12], "little")
    finally:
        if token.value:
            source.close(token)
        source.close(process)


def _cursor(source, w):
    """Return the physical position only when no press, menu, capture or move loop is active."""
    if not isinstance(source, _Win32):
        return source.pointer_state(w.scope)
    user = C.WinDLL("user32", winmode=0x800)
    info = _GuiThreadInfo(C.sizeof(_GuiThreadInfo))
    query = _function(user, "GetGUIThreadInfo", C.c_int, C.c_uint32, C.POINTER(_GuiThreadInfo))
    check(query(w.scope[4], C.byref(info)), "foreground thread unavailable", "unavailable")
    check(info.active == w.hwnd and not (info.capture or info.menu or info.move or info.flags & 0x1e),
          "pointer interaction in progress", "input_conflict", conflict_reason="pointer_busy")
    key = _function(user, "GetAsyncKeyState", C.c_int16, C.c_int)
    # Buttons and modifiers only. No key events, text or pointer history are recorded.
    check(not any(key(k) & 0x8000 for k in (1,2,4,5,6,16,17,18,91,92)),
          "button or modifier held", "input_conflict", conflict_reason="pointer_busy")
    point = _Point()
    read = _function(user, "GetPhysicalCursorPos", C.c_int, C.POINTER(_Point))
    check(read(C.byref(point)), "cursor unavailable", "unavailable")
    return point.x, point.y


def _prepare(source, w):
    if not isinstance(source, _Win32):
        return source.pointer_move
    check(source._session(os.getpid()) == source._session(w.scope[2]) and
          _integrity(source, os.getpid()) >= _integrity(source, w.scope[2]),
          "input across sessions or integrity levels refused", "permission")
    user = C.WinDLL("user32", winmode=0x800)
    move = _function(user, "SetPhysicalCursorPos", C.c_int, C.c_int32, C.c_int32)

    def invoke(x, y):
        check(move(x, y), "cursor move unconfirmed", "unavailable")
    return invoke


class _Budget:
    def __init__(self, end, guard):
        self.end = end
        self.guard = guard

    def remaining(self):
        self.guard()
        left = self.end - time.perf_counter()
        check(left > 0, "pointer movement deadline", "timeout")
        return max(1, int(left*1000))


def _pixel_target(w, source, sample, budget):
    position, owner = sample[:2]
    check(position["client"] is not None, "non-client pointer move refused", "policy_denied")
    check(position["hit"] == "inside_window" and owner,
          "unverified pointer target", "unavailable", evidence=position["hit"])
    # The caller selected a position, not a control. Never return a runtime
    # identifier, promote it into an element reference or infer a field name.
    at = _element_at if isinstance(source, _Win32) else source.pixel_target
    runtime = at(w.scope[2], position["screen"], budget.remaining)
    check(type(runtime) is tuple and 1 <= len(runtime) <= 128 and all(type(v) is int for v in runtime),
          "no reliable element at the destination", "unavailable")
    budget.remaining()
    return runtime


def mouse_move(w, x, y, space, mode, timeout_ms):
    """A position inside the bound client's area, never a click or a window activation."""
    w.task.ready()
    end = time.perf_counter() + _timeout(timeout_ms) / 1000
    check(type(mode) is str and mode in ("read", "foreground"), "explicit foreground only", "policy_denied")
    if mode == "read":
        return dict(w.point(x, y, space=space, timeout_ms=timeout_ms), status="observed", dispatch_started=False)
    _state(w.task)
    w._approved("mouse_move")
    _point_arguments(w, x, y, space)

    def probe(source, budget):
        sample = _sample(w, source, budget, space, x, y)
        return sample, _pixel_target(w, source, sample, budget)

    def recheck(source, result, budget):
        sample, runtime = result
        check(_pixel_target(w, source, sample, budget) == runtime,
              "pointer destination changed", "window_changed")
        _recheck_point(w, source, result, budget)

    return _move(w, "mouse_move", end, probe, recheck)


def hover(w, where, point, space, mode, timeout_ms):
    """Hover is a foreground-only position change, not proof of an application response."""
    task = w.task
    task.ready()
    end = time.perf_counter() + _timeout(timeout_ms) / 1000
    check(type(mode) is str and mode in ("read","foreground"), "explicit foreground only", "policy_denied")
    if mode == "read":
        return dict(w.hit_test(where, point=point, space=space, timeout_ms=timeout_ms),
                    status="observed", dispatch_started=False)
    operation = "hover"
    _state(task)
    w._approved(operation)
    _arguments(w, where, point, space)

    def probe(source, budget):
        return _read_hit(w, source, where, point, space, budget)

    def recheck(source, result, budget):
        _recheck_point(w, source, result, budget)

    return _move(w, operation, end, probe, recheck)


def _move(w, operation, end, probe, recheck):
    task = w.task
    source = _provider(task)
    started = False
    stage = operation + "_preflight"

    def confirm_position():
        # The monitor has joined and its last owner query can block. A
        # programmatic move or a new capture need not change the input tick.
        check(_cursor(source, w) == screen, "pointer changed at handoff",
              "input_conflict", conflict_reason="pointer_changed")
        _state(task)
        w._approved(operation)
        require(first[0][3])
        check(time.perf_counter() < end, "pointer movement deadline", "timeout")

    try:
        with (_physical(source), _fixed_frame(w) as require,
              w._guard(True, exit_probe=confirm_position) as guard, task.timed(operation)):
            budget = _Budget(end, guard)
            budget.remaining()
            before = _cursor(source, w)
            first = probe(source, budget)
            require(first[0][3])
            screen = first[0][0]["screen"]
            task._invalidate_observations()
            move = _prepare(source, w)
            stage = operation + "_dispatch"
            second = probe(source, budget)
            check(first == second, "target moved or was replaced", "window_changed")
            check(before == _cursor(source, w), "pointer moved", "input_conflict", conflict_reason="pointer_changed")
            recheck(source, second, budget)

            def final_pointer():
                # A programmatic move need not advance the system input tick.
                check(before == _cursor(source, w), "pointer moved", "input_conflict",
                      conflict_reason="pointer_changed")

            budget.remaining()
            guard("dispatch", final_probe=final_pointer)
            check(time.perf_counter() < end, "pointer movement deadline", "timeout")
            w._approved(operation)
            _state(task)
            require(first[0][3])
            if before == screen:
                return dict(status="already", delivery="not_sent", dispatch_started=False, screen=screen)
            started = True
            move(*screen)
            stage = operation + "_verify"
            guard("verify")
            task._invalidate_observations()
            due = None
            while True:
                sampled = time.perf_counter()
                budget.remaining()
                check(_cursor(source, w) == screen, "cursor position changed", "verification_failed")
                check(probe(source, budget) == first,
                      "pointer target changed", "window_changed")
                recheck(source, first, budget)
                check(_cursor(source, w) == screen, "cursor moved during readback", "verification_failed")
                _state(task)
                w._approved(operation)
                budget.remaining()
                require(first[0][3])
                if due is None:
                    due = time.perf_counter() + .130
                elif sampled >= due:
                    break
                delay = min(due - time.perf_counter(), budget.remaining()/1000)
                if delay > 0:
                    time.sleep(delay)
        check(time.perf_counter() < end, "pointer movement deadline", "timeout")
        return dict(status="position_verified", delivery="acknowledged", dispatch_started=True,
                    screen=screen, application_effect="unverified")
    except BaseException as exc:
        if started:
            task._pointer_pending = task._unconfirmed_dispatch = True
            task.paused = True
        if not isinstance(exc, Exception):
            raise
        failure = exc if isinstance(exc, TaskError) else TaskError(_native_error(exc), "cannot verify pointer position")
        failure.info.setdefault("stage", stage)
        failure.info.update(operation=operation, dispatch_started=started,
                            delivery="unknown" if started else "not_sent", recheck_before_retry=started)
        if started:
            failure.info["recovery"] = "Inspect the cursor and application. Do not replay a possible pointer move."
        raise failure from None
