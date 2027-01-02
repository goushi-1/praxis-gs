"""One ordinary close request to an exact, clean, single-window application."""
import re
from contextlib import contextmanager, nullcontext
import ctypes as C

from desktop_inventory import (_Win32, _condition, _exists, _function, _handles, _observe_facts, _observe_owners,
                               _provider, _read_owner, _require_main, _same_token, _win_error, require_candidate)
from desktop_lifecycle import _Watch, _state
from desktop_task import TaskError, _exclusive, _native_error, check


class _ProcessGone(TaskError):
    """Positive process evidence, distinct from temporary loss of access."""


@contextmanager
def _pin_process(source, scope):
    """The original process object is the only evidence that can confirm exit."""
    if not isinstance(source, _Win32):
        raise TaskError("unsupported", "a Windows process handle is required")
    kernel = C.WinDLL("kernel32", winmode=0x800, use_last_error=True)
    wait = _function(kernel, "WaitForSingleObject", C.c_uint32, C.c_void_p, C.c_uint32)
    handle = source.open(0x00101000, False, scope[2])  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION
    if not handle:
        raise _win_error()
    try:
        stamps = [C.c_uint64() for _ in range(4)]
        if not source.times(handle, *(C.byref(x) for x in stamps)):
            raise _win_error()
        check(stamps[0].value, "missing process creation time", "unavailable")
        if stamps[0].value != scope[3]:
            raise _ProcessGone("window_changed", "bound process has exited")

        def exited():
            code = wait(handle, 0)
            check(code in (0, 258), "process signal unavailable", "unavailable")
            return code == 0

        # lpExitTime has no defined value for a running process. Check the
        # signal on the original waitable object before any business probe.
        if exited():
            raise _ProcessGone("window_changed", "bound process has exited")
        yield exited
    finally:
        source.close(handle)


def _prepare_close():
    user = C.WinDLL("user32", winmode=0x800, use_last_error=True)
    post = _function(user, "PostMessageW", C.c_int, C.c_void_p, C.c_uint32, C.c_size_t, C.c_ssize_t)
    return lambda hwnd: bool(post(hwnd, 0x10, 0, 0))  # WM_CLOSE, no PID-wide fan-out


def _clean(read):
    """An independent application-wide revision and dirty flag, never a caption heuristic."""
    try:
        state = read()
    except Exception:
        raise TaskError("unavailable", "unable to verify document state") from None
    check(type(state) is tuple and len(state) == 3
          and all(type(v) is str and v.strip() for v in state[:2])
          and type(state[2]) is bool, "need current document, revision and dirty flag", "unavailable")
    check(not state[2], "unsaved work requires user action", "policy_denied")
    return state[:2]


def _default_ime(source, hwnd):
    """The IME class alone does not identify the input method's default window."""
    check(isinstance(source, _Win32), "no default IME evidence", "unavailable")
    lib = C.WinDLL("imm32", winmode=0x800, use_last_error=True)
    return _function(lib, "ImmGetDefaultIMEWnd", C.c_void_p, C.c_void_p)(hwnd)


def _inert_ime(w, pair, facts):
    return (pair == (w.scope[2], w.scope[4]) and facts.get("owner_id") == w.scope[0]
            and facts.get("class_name") == "IME" and all(facts.get(k) is False for k in (
                "visible", "enabled", "minimized", "nonempty", "cloaked", "tool", "no_activate")))


def _check_ime(w, source, hwnd):
    # No title, text or IME contents are requested. Never send to this HWND.
    check(_default_ime(source, w.hwnd) == hwnd, "unverified auxiliary window", "ambiguous")
    pair, facts = _read_owner(w.task, source, hwnd, details=True)
    check(_inert_ime(w, pair, facts), "auxiliary window changed", "window_changed")


def _single(w, watch):
    wid, app, pid, stamp, thread = w.scope
    task = w.task
    info = task.inventory(app, pid=pid, timeout_ms=watch.remaining())
    for row in (*info["apps"], *info["windows"]):
        if (row.get("window_id", wid) == wid and row.get("pid") == pid
                and row.get("status") in ("window_changed", "permission")):
            raise TaskError(row["status"], "cannot reverify bound application")
    check(info["complete"] and len(info["apps"]) == 1, "incomplete application inventory", "unavailable")
    targets = [r for r in info["windows"] if r["window_id"] == wid]
    others = [r for r in info["windows"] if r["window_id"] != wid]
    check(len(targets) == 1 and len(others) <= 1, "require a single window and no dialogs", "ambiguous")
    helper = None
    if others:
        extra, = others
        check(extra.get("status") == "auxiliary" and
              _inert_ime(w, (extra["pid"], extra["thread_id"]), extra),
              "additional application window", "ambiguous")
        helper = int(extra["window_id"][2:])
        _check_ime(w, _provider(task), helper)
    row, = targets
    evidence = row.get("exact")
    check(row.get("status") == "candidate" and evidence and evidence["window_id"] == wid
          and evidence["pid"] == pid and evidence["thread_id"] == thread
          and _same_token(evidence["process_instance"], stamp)
          and evidence["inventory_class"] == task._inventory_classes.get(w.hwnd)
          and evidence["title"] == w.title, "window or document changed", "window_changed")
    w._dispatch_identity()
    watch.remaining()
    return helper


def _preflight(w, watch, writing, document_state, exited):
    """Nested lists and owner probes can disprove safety, never authorize closing."""
    task = w.task
    seen, foreign, non_ime = set(), set(), set()
    unavailable = False
    continuous = None

    def listed(wid, pid):
        # Even a list filtered to another process can disprove ownership
        # of this exact HWND. Do not infer absence from a projected list.
        (seen if pid == w.scope[2] else foreign).add(wid)

    def census(selected, pairs):
        nonlocal continuous
        if selected(w.scope[1], w.scope[2]):
            # Include the first census, before the default helper is known.
            owned = {hwnd for hwnd, pair in pairs.items() if pair[0] == w.scope[2]}
            continuous = owned if continuous is None else continuous & owned

    def observed(hwnd, pair, facts):
        nonlocal unavailable
        if hwnd == w.hwnd:
            unavailable |= _condition(facts) is not None
        elif pair[0] == w.scope[2]:
            seen.add(f"w-{hwnd}")
            if not _inert_ime(w, pair, facts):
                non_ime.add(hwnd)

    helper = None
    unresolved = False

    def owner_sample(hwnd, pair, name):
        # The auxiliary HWND is never attached as a task target. Remember
        # negative evidence even inside a filtered or interrupted owner walk.
        if hwnd == helper or (pair and pair[0] == w.scope[2]):
            if pair != (w.scope[2], w.scope[4]) or name not in (None, "IME"):
                non_ime.add(hwnd)

    def surfaces(scope, items):
        nonlocal unresolved
        if scope[2] != w.scope[2]:
            return
        # A semantic kind alone does not establish top-level membership.
        # Confirm with Win32 while the frame is still observable, under
        # the original deadline. Do not retain titles or other surface data.
        pid = w.scope[2]
        try:
            candidates = {(row["surface_id"], row.get("kind")) for row in items
                          if row.get("pid") == pid and row.get("surface_id") != w.scope[0]
                          and re.fullmatch(r"w-[1-9][0-9]{0,19}", row.get("surface_id") or "")}
            if not candidates and helper is None:
                return
            source = _provider(task)
            ids = {w.hwnd}
            if helper is not None:
                ids.add(helper)
            frames = _handles(task, source, {pid}, ids, watch.remaining)
            for hwnd, pair in frames.items():
                listed(f"w-{hwnd}", pair[0])
            if any(frames.get(hwnd) != (pid, w.scope[4]) for hwnd in ids):
                unresolved = True
            elif helper is not None:
                # Even a menu-only result may have caused this enumeration.
                # Recheck the exemption now, not after the callback returns.
                watch.remaining()
                _check_ime(w, source, helper)
                watch.remaining()
            for key, kind in candidates:
                if kind != "window":
                    continue
                watch.remaining()
                hwnd = int(key[2:])
                if hwnd not in frames:
                    # A live child is excluded by EnumWindows. A frame
                    # that vanished before this check cannot be cleared.
                    if (hwnd >= 1 << 64 or not _exists(source, hwnd)
                            or _read_owner(task, source, hwnd)[0][0] != pid):
                        unresolved = True
        except BaseException:
            # The outer application callback may choose to catch this error.
            unresolved = True
            raise

    task._window_checks.add(listed)
    task._surface_checks.add(surfaces)
    try:
        with _observe_facts(task, observed), _observe_owners(task, owner_sample, census=census):
            check(w.hwnd != watch.front, "background close requires an inactive window", "policy_denied")
            helper = _single(w, watch)
            before = _clean(document_state)
            watch.remaining()
            invoke = _prepare_close() if writing else None
            if writing:
                task._invalidate_observations()
            watch.stage = "close_preflight"
            check(_single(w, watch) == helper, "window set changed", "window_changed")
            check(_clean(document_state) == before, "document or revision changed", "window_changed")
            # The application callback can take time. Revalidate process, window
            # set, title and task gates after it and before entering PostMessage.
            check(_single(w, watch) == helper, "window set changed", "window_changed")
            # One UIA slot may present another document by the end of the
            # inventory. Never let that inventory be the last business probe.
            check(_clean(document_state) == before, "document or revision changed", "window_changed")
            source = _provider(task)
            pair = (w.scope[2], w.scope[4])
            expected = {w.hwnd:pair}
            if helper is not None:
                expected[helper] = pair
            owners = _handles(task, source, {w.scope[2]}, set(expected), watch.remaining)
            check(owners == expected, "application window set changed", "window_changed")
            if helper is not None:
                _check_ime(w, source, helper)
            # A dialog can disable the target during the final title query.
            # Apply the main-window gate to the nested owner read as well.
            with _require_main(task, w.hwnd):
                require_candidate(task, dict(window_id=w.scope[0], pid=pair[0], thread_id=pair[1], title=w.title),
                                  task._inventory_classes[w.hwnd])
                w.verify()
            if exited():
                raise _ProcessGone("window_changed", "original process exited")
            watch.remaining()
        # Evidence is scoped to this request. A current clean result cannot
        # cancel an observed disabled main frame or a transient second window.
        allowed = {f"w-{hwnd}" for hwnd in expected}
        changed = (not seen <= allowed or not foreign.isdisjoint(allowed) or helper in non_ime
                   or continuous is None or not expected.keys() <= continuous)
        if unavailable or changed or unresolved:
            task._invalidate_observations(w.hwnd)
            if unresolved:
                raise TaskError("unavailable", "could not verify process surface ownership")
            if unavailable:
                raise TaskError("unavailable", "main window became unavailable")
            raise TaskError("ambiguous", "additional application window observed")
        watch.remaining()
        return invoke
    finally:
        task._surface_checks.remove(surfaces)
        task._window_checks.remove(listed)


def close_app(w, mode, authorized, document_state, timeout_ms):
    task = w.task
    watch = _Watch(task, timeout_ms)
    check(type(mode) is str and mode in ("read", "background") and type(authorized) is bool,
          "expect read or background mode and explicit task authorization")
    check(w._exact and w.title and w.hwnd in task._inventory_classes,
          "bind an exact inventory candidate first", "unavailable")
    check(callable(document_state), "application-wide saved state required", "unavailable")
    writing = mode == "background"
    if writing:
        _state(task)
        check(authorized, "require authorization for this application's normal exit", "permission")
    started = rejected = False
    try:
        with (_exclusive() if writing else nullcontext()), watch, _pin_process(_provider(task), w.scope) as exited:
            invoke = _preflight(w, watch, writing, document_state, exited)
            if not writing:
                return dict(status="planned", window_id=w.scope[0], delivery="not_sent", dispatch_started=False)
            _state(task)
            watch.stage = "close_dispatch"
            started = True
            if not invoke(w.hwnd):
                rejected = True
                raise _win_error()
            watch.stage = "close_verify"
            while not exited():
                # Never answer an application prompt. A hidden or closed
                # window is insufficient evidence of process termination.
                watch.wait(.025)
            task._retire_process(w.scope[2])
            watch.remaining()
        return dict(status="exited", window_id=w.scope[0], dispatch_started=True,
                    delivery="acknowledged", process_exit="verified")
    except BaseException as exc:
        if isinstance(exc, _ProcessGone):
            task._retire_process(w.scope[2])
        pending = started and not rejected
        if pending:
            task._close_pending = task._unconfirmed_dispatch = True
            task.paused = True
        if not isinstance(exc, Exception):
            raise
        err = exc if isinstance(exc, TaskError) else TaskError(_native_error(exc), "close request failed")
        if watch.signal:
            reason, stage = watch.signal["first"]
            err = TaskError("input_conflict", "foreground or input changed", conflict_reason=reason, stage=stage)
        if err.code in ("window_changed", "input_conflict"):
            task.paused = True
        err.info.setdefault("stage", watch.stage)
        err.info.update(operation="close_app", dispatch_started=started,
                        delivery="unknown" if pending else "not_sent", recheck_before_retry=pending)
        if pending:
            err.info["recovery"] = "Inspect the original application and any prompt. Never replay this close."
        raise err from None
