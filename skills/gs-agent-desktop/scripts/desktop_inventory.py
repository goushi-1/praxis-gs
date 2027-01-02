"""Read-only Windows application inventory. Never use a PID or caption as an attachment."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import ctypes as C
from pathlib import Path
import os
import re
import secrets
import time

from desktop_task import TaskError, Windows, _creation_stamp, _native_error, _process_exited, _timeout, check


class _ProcessEntry(C.Structure):
    _fields_ = [("size", C.c_uint32), ("usage", C.c_uint32), ("pid", C.c_uint32),
                ("heap", C.c_size_t), ("module", C.c_uint32), ("threads", C.c_uint32),
                ("parent", C.c_uint32), ("priority", C.c_int32), ("flags", C.c_uint32),
                ("name", C.c_wchar * 260)]


class _IconId(C.Structure):
    _fields_ = [("size", C.c_uint32), ("hwnd", C.c_void_p), ("uid", C.c_uint32),
                ("guid", C.c_ubyte * 16)]


def _win_error():
    return C.WinError(C.get_last_error())


def _function(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.argtypes = args
    fn.restype = result
    return fn


# A synchronous provider can make several OS calls before returning one row.
# Bind only this call, never the provider or an adapter shared by other tasks.
_reader = ContextVar("desktop_inventory_reader", default=None)
_main_checks = ContextVar("desktop_main_checks", default=())


@contextmanager
def _require_main(task, hwnd, *, allowed=(None,), observe_iconic=None):
    """Check even owner reads made by a nested exact list or identity check."""
    # One journal per evidence round, never per task lifetime. Include
    # nested reads on this exact window without mixing in other tasks.
    frames = set()
    token = _main_checks.set((*_main_checks.get(), (task, hwnd, allowed, frames, observe_iconic)))
    try:
        yield frames
    finally:
        _main_checks.reset(token)



def _query(task, read, *args):
    token = _reader.set(task)
    try:
        return read(*args)
    finally:
        _reader.reset(token)


def _note_process(task, pid, name, stamp=None):
    """Only complete positive image or creation evidence can retire an instance."""
    if task is None:
        return
    for wid, bound in task.instances.items():
        if bound[2] == pid and (
                (type(name) is str and name and name.casefold() != bound[1].casefold())
                or (type(stamp) is int and 0 < stamp <= 0xffffffffffffffff and stamp != bound[3])):
            _retire(task, int(wid[2:]))


def _note_owner(task, hwnd, pair, class_name=None):
    """Record a contradiction for this HWND. A lack of evidence proves no replacement."""
    bound = task.instances.get(f"w-{hwnd}") if task is not None else None
    if not bound:
        return False
    check(type(pair) is tuple and len(pair) == 2
          and all(type(x) is int and 0 < x <= 0xffffffff for x in pair),
          "window owner unavailable", "unavailable")
    previous = task._inventory_classes.get(hwnd)
    if pair != (bound[2], bound[4]) or (
            previous and type(class_name) is str and class_name and class_name != previous):
        _retire(task, hwnd)
        return True
    return False


class _Win32:
    """Only query rights. No cross-process memory, synthetic messages or shell automation."""
    def __init__(self):
        p, u, i = C.c_void_p, C.c_uint32, C.c_int
        self.callback = C.WINFUNCTYPE(i, p, C.c_ssize_t)
        kernel, user, dwm, shell = (C.WinDLL(name, use_last_error=True, winmode=0x800)
                                    for name in ("kernel32", "user32", "dwmapi", "shell32"))
        check(C.sizeof(_ProcessEntry) == 568 and _ProcessEntry.name.offset == 44
              and C.sizeof(_IconId) == 40 and _IconId.guid.offset == 20,
              "Windows x64 inventory layout required", "unsupported")
        self.snapshot = _function(kernel, "CreateToolhelp32Snapshot", p, u, u)
        self.first = _function(kernel, "Process32FirstW", i, p, C.POINTER(_ProcessEntry))
        self.next = _function(kernel, "Process32NextW", i, p, C.POINTER(_ProcessEntry))
        self.session = _function(kernel, "ProcessIdToSessionId", i, u, C.POINTER(u))
        self.open = _function(kernel, "OpenProcess", p, u, i, u)
        self.exit_code = _function(kernel, "GetExitCodeProcess", i, p, C.POINTER(u))
        self.times = _function(kernel, "GetProcessTimes", i, p, *([C.POINTER(C.c_uint64)] * 4))
        self.image = _function(kernel, "QueryFullProcessImageNameW", i, p, u, C.c_wchar_p, C.POINTER(u))
        self.close = _function(kernel, "CloseHandle", i, p)
        self.enumerate = _function(user, "EnumWindows", i, self.callback, C.c_ssize_t)
        self.exists = _function(user, "IsWindow", i, p)
        self.thread = _function(user, "GetWindowThreadProcessId", u, p, C.POINTER(u))
        self.owner = _function(user, "GetWindow", p, p, u)
        self.style = _function(user, "GetWindowLongPtrW", C.c_ssize_t, p, i)
        self.visible = _function(user, "IsWindowVisible", i, p)
        self.iconic = _function(user, "IsIconic", i, p)
        self.enabled = _function(user, "IsWindowEnabled", i, p)
        self.bounds = _function(user, "GetWindowRect", i, p, C.POINTER(C.c_int32))
        self.attribute = _function(dwm, "DwmGetWindowAttribute", i, p, u, p, u)
        self.class_name = _function(user, "GetClassNameW", i, p, C.c_wchar_p, i)
        self.icon_rect = _function(shell, "Shell_NotifyIconGetRect", i, C.POINTER(_IconId),
                                   C.POINTER(C.c_int32))

    def _session(self, pid):
        value = C.c_uint32()
        if not self.session(pid, C.byref(value)):
            raise _win_error()
        return value.value

    def processes(self, app, pid, budget):
        current = self._session(os.getpid())
        handle = self.snapshot(2, 0)  # TH32CS_SNAPPROCESS
        if handle in (None, C.c_void_p(-1).value):
            raise _win_error()
        rows, skipped = {}, 0
        try:
            entry = _ProcessEntry(size=C.sizeof(_ProcessEntry))
            more = self.first(handle, C.byref(entry))
            while more:
                budget()
                if (entry.pid and (pid is None or entry.pid == pid)
                        and (app is None or entry.name.casefold() == app.casefold())):
                    try:
                        if self._session(entry.pid) == current:
                            check(entry.pid not in rows, "duplicate process", "ambiguous")
                            rows[entry.pid] = entry.name
                    except OSError:
                        # Do not disclose records whose session is unknown.
                        skipped += 1
                more = self.next(handle, C.byref(entry))
            if C.get_last_error() != 18:  # ERROR_NO_MORE_FILES
                raise _win_error()
        finally:
            self.close(handle)
        return rows, skipped

    def process(self, pid):
        path, stamp = self.image_identity(pid)
        return Path(path).name, stamp

    def image_identity(self, pid):
        handle = self.open(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            raise _win_error()
        try:
            name = C.create_unicode_buffer(32768)
            length = C.c_uint32(len(name))
            stamp = [C.c_uint64() for _ in range(4)]
            if not self.image(handle, 0, name, C.byref(length)):
                raise _win_error()
            exe = Path(name.value).name
            _note_process(_reader.get(), pid, exe)
            if not self.times(handle, *(C.byref(x) for x in stamp)):
                raise _win_error()
            _note_process(_reader.get(), pid, exe, stamp[0].value)
            if _process_exited(getattr(self, "exit_code", None), pid, handle, stamp[1].value):
                task = _reader.get()
                if task is not None:
                    task._retire_process(pid)
                raise TaskError("window_changed", "process exited")
            check(stamp[0].value, "missing process creation time", "unavailable")
            check(self._session(pid) == self._session(os.getpid()), "session changed", "window_changed")
            return name.value, stamp[0].value
        finally:
            self.close(handle)

    def owner_thread(self, hwnd):
        pid = C.c_uint32()
        C.set_last_error(0)
        tid = self.thread(hwnd, C.byref(pid))
        if not tid or not pid.value:
            # IsWindow can disturb last-error. No resampling of a failed owner.
            error = C.get_last_error()
            check(_exists(self, hwnd), "window disappeared", "window_changed")
            if error == 5:  # ERROR_ACCESS_DENIED
                raise PermissionError("window owner access denied")
            raise TaskError("unavailable", "window owner unavailable")
        return pid.value, tid

    def handles(self, pids, ids, budget):
        result, errors = {}, []
        task = _reader.get()  # Capture in the invoking thread, outside the native callback.

        @self.callback
        def visit(hwnd, _):
            try:
                budget()
                try:
                    pid, tid = self.owner_thread(hwnd)
                except (TaskError, OSError, C.ArgumentError) as exc:
                    _failed_owner(task, hwnd, exc)
                    raise
                # A later callback, budget check or EnumWindows itself can fail.
                _note_owner(task, hwnd, (pid, tid))
                if pid in pids or hwnd in ids:
                    check(hwnd not in result, "duplicate HWND", "ambiguous")
                    result[hwnd] = (pid, tid)
                if task is not None and task._document_tracks:
                    # Negative evidence belongs to the pending document, not
                    # to the caller's result filter. Keep it even on abort.
                    task._note_windows(((f"w-{hwnd}", pid),))
                return True
            except BaseException as error:
                errors.append(error)  # Exceptions cannot unwind through ctypes.
                return False

        ok = self.enumerate(visit, 0)
        if errors:
            raise errors[0]
        if not ok:
            raise _win_error()
        return result

    def window(self, hwnd):
        owner = self.owner_thread(hwnd)
        task = _reader.get()
        check(not _note_owner(task, hwnd, owner), "window owner replaced", "window_changed")
        name = C.create_unicode_buffer(256)
        rect, cloak = (C.c_int32 * 4)(), C.c_uint32()
        size = self.class_name(hwnd, name, len(name))
        if not size:
            raise _win_error()
        check(0 < size < len(name)-1 and name.value, "incomplete window class", "unavailable")
        check(not _note_owner(task, hwnd, owner, name.value), "window class replaced", "window_changed")
        if not self.bounds(hwnd, rect):
            raise _win_error()
        C.set_last_error(0)
        style = self.style(hwnd, -20)  # GWL_EXSTYLE
        if not style and C.get_last_error():
            raise _win_error()
        parent = self.owner(hwnd, 4)  # GW_OWNER, not the process hosting this HWND
        known = self.attribute(hwnd, 14, C.byref(cloak), C.sizeof(cloak)) == 0  # DWMWA_CLOAKED
        facts = dict(owner_id=f"w-{parent}" if parent else None, class_name=name.value,
                     visible=bool(self.visible(hwnd)), minimized=bool(self.iconic(hwnd)),
                     enabled=bool(self.enabled(hwnd)), cloaked=bool(cloak.value) if known else None,
                     tool=bool(style & 0x80), no_activate=bool(style & 0x08000000),
                     nonempty=rect[2] > rect[0] and rect[3] > rect[1])
        if _main_checks.get():
            facts["frame_rect"] = (rect[0], rect[1], rect[2]-rect[0], rect[3]-rect[1])
        check(owner == self.owner_thread(hwnd), "window changed while reading", "window_changed")
        return owner, facts

    def tray(self, hwnd, uid):
        key = _IconId(C.sizeof(_IconId), hwnd, uid)
        rect = (C.c_int32 * 4)()
        # Only S_OK for this HWND/uID pair and a nonempty icon rectangle is affirmative.
        return self.icon_rect(C.byref(key), rect) == 0 and rect[2] > rect[0] and rect[3] > rect[1]


def _provider(task):
    # A fake backend must never fall through to the actual desktop.
    if isinstance(task.backend, Windows):
        if not hasattr(task.backend, "inventory_source"):
            task.backend.inventory_source = _Win32()
    provider = getattr(task.backend, "inventory_source", None)
    check(provider is not None, "inventory not supported", "unsupported")
    return provider


def _condition(facts):
    if facts["class_name"] == "ApplicationFrameWindow":
        return "hosted_frame"
    if facts["owner_id"] or facts["tool"] or facts["no_activate"]:
        return "auxiliary"
    if not facts["visible"]:
        return "hidden"
    if facts["cloaked"] is None:
        return "unverified"
    if facts["cloaked"]:
        return "cloaked"
    if facts["minimized"]:
        return "minimized"
    if not facts["nonempty"]:
        return "zero_size"
    if not facts["enabled"]:
        return "disabled"
    return None


def _token(stamp):
    return f"windows-proc-v1:{stamp // 10000000}:{stamp % 10000000}"


def _same_token(raw, stamp):
    return stamp is not None and _creation_stamp(raw) == stamp


def _retire(task, hwnd):
    task._retire_window(hwnd)


def _exists(source, hwnd):
    value = source.exists(hwnd)
    check(type(value) in (bool, int), "cannot verify window existence", "unavailable")
    return bool(value)


def _failed_owner(task, hwnd, exc):
    """Apply to the actual HWND visited, including callbacks outside the result filter."""
    if task is not None and f"w-{hwnd}" in task.instances:
        if _native_error(exc) == "window_changed":
            _retire(task, hwnd)
        else:
            task._invalidate_observations(hwnd)


def _read_owner(task, source, hwnd, *, details=False):
    """Compare live evidence to task history, never to a caller's guessed PID or class."""
    try:
        if details:
            pair, facts = _query(task, source.window, hwnd)
        else:
            pair, facts = source.owner_thread(hwnd), None
        name = facts.get("class_name") if isinstance(facts, dict) else None
        check(not _note_owner(task, hwnd, pair, name), "window identity replaced", "window_changed")
        if details and hwnd in task._inventory_classes:
            check(type(name) is str and name, "window class unavailable", "unavailable")
        if details:
            # Internal physical evidence must not expand the public inventory.
            observed = "frame_rect" in facts
            if observed:
                facts = facts.copy()
                rect = facts.pop("frame_rect")
            if not facts["minimized"]:
                task._restore_records.pop(f"w-{hwnd}", None)
            for bound_task, target, allowed, frames, observe_iconic in _main_checks.get():
                if bound_task is task and target == hwnd:
                    # Usability and geometry are not proof of replacement.
                    check(facts["enabled"] and _condition(facts) in allowed,
                          "window no longer a main candidate", "unavailable")
                    if observe_iconic is not None:
                        observe_iconic(facts["minimized"])
                    if observed:
                        check(type(rect) is tuple and len(rect) == 4 and all(type(n) is int for n in rect),
                              "invalid window rectangle", "unavailable")
                        frames.add(rect)
        return pair, facts
    except (TaskError, OSError, C.ArgumentError) as exc:
        _failed_owner(task, hwnd, exc)
        raise


def _process(task, source, pid):
    name, stamp = _query(task, source.process, pid)
    _note_process(task, pid, name, stamp)
    check(type(name) is str and name and type(stamp) is int and 0 < stamp <= 0xffffffffffffffff,
          "incomplete process identity", "unavailable")
    return name, stamp


def _handles(task, source, pids, ids, budget):
    pairs = _query(task, source.handles, pids, ids, budget)
    for hwnd, pair in pairs.items():
        _note_owner(task, hwnd, pair)
    return pairs


def _local_failure(exc):
    # Only a local absence of evidence can become a diagnostic row. Never
    # consume a deadline, policy refusal or task-wide failure as a partial list.
    code = _native_error(exc)
    if code not in {"permission", "window_changed", "unavailable"}:
        raise TaskError(code, "inventory provider failed") from exc
    return code


def require_candidate(task, row, class_name):
    """An earlier inventory can narrow selection, never authorize attachment."""
    hwnd = int(row["window_id"][2:])
    with task._identity_check(hwnd):
        try:
            (pid, thread), facts = _read_owner(task, _provider(task), hwnd, details=True)
        except OSError as exc:
            raise TaskError(_native_error(exc), "cannot recheck inventory candidate") from exc
        check((pid, thread) == (row["pid"], row["thread_id"]) and facts["class_name"] == class_name,
              "candidate instance changed", "window_changed")
        check(not _condition(facts), "window no longer a main candidate", "unavailable")
        check(row["title"] and task.backend.window_title(hwnd) == row["title"],
              "candidate title changed", "window_changed")
        task._inventory_classes[hwnd] = facts["class_name"]


def _tray_state(task, source, pid, tray):
    hwnd, uid = int(tray[0][2:]), tray[1]
    pair, _ = _read_owner(task, source, hwnd)
    check(pair[0] == pid, "tray owner does not match the process", "window_changed")
    found = source.tray(hwnd, uid)
    after, _ = _read_owner(task, source, hwnd)
    check(pair == after, "tray owner changed", "window_changed")
    return "confirmed" if found else "unknown"


def _diagnose(rows, tray):
    kinds = {r["status"] for r in rows}
    n = sum(r["status"] == "candidate" for r in rows)
    if n:
        return "candidate" if n == 1 else "multiple_candidates"
    for status in ("permission", "window_changed", "unavailable", "unverified", "hosted_frame",
                   "minimized", "disabled", "cloaked", "untitled"):
        if status in kinds:
            return status
    if tray == "confirmed":
        return "tray_confirmed"
    if "hidden" in kinds:
        return "hidden"
    if kinds == {"zero_size"}:
        return "zero_size"
    if kinds:
        return "auxiliary_only"
    return "no_window"


_NEXT = {
    "not_running": "check_exe_pid_and_session",
    "multiple_instances": "match_process_instance",
    "multiple_candidates": "match_document_and_window_id",
    "candidate": "verify_document_before_exact_attachment",
    "hidden": "check_known_tray_id_or_app_restore_method",
    "tray_confirmed": "check_app_restore_method",
    "no_window": "check_known_tray_id_or_single_instance_handoff",
    "auxiliary_only": "look_for_main_window_in_related_instance",
    "disabled": "inspect_owned_dialogs",
    "minimized": "requires_separate_restore",
    "cloaked": "check_desktop_and_shell_visibility",
    "hosted_frame": "verify_host_and_application_separately",
    "permission": "check_session_and_permissions",
    "window_changed": "recheck_instance",
    "listed": "filter_by_executable",
}


def _inspect(task, source, hwnd, pair, exact, stamp, show_titles):
    wid = f"w-{hwnd}"
    pid, thread = pair
    current, facts = _read_owner(task, source, hwnd, details=True)
    if current != pair:
        if wid in task.instances:
            _retire(task, hwnd)
        raise TaskError("window_changed", "window changed during enumeration")
    row = dict(window_id=wid, pid=pid, thread_id=thread, **facts)
    bound = task.instances.get(wid)
    if bound and stamp and bound[3] != stamp:
        _retire(task, hwnd)
    if wid in task._retired:
        return dict(row, status="window_changed")
    reason = _condition(facts)
    # The ABI omits iconic windows. Bind their independent OS evidence
    # separately; they must not become general-purpose action candidates.
    if (reason == "minimized" and stamp and show_titles and facts["enabled"]
            and (not exact or (exact["pid"] == pid and _same_token(exact["process_instance"], stamp)))):
        title = task.backend.window_title(hwnd)
        task._note_title(hwnd, title)
        after, live = _read_owner(task, source, hwnd, details=True)
        check(after == pair and live == facts, "iconic window changed", "window_changed")
        if title and (not exact or exact["title"] == title):
            row["restore"] = dict(window_id=wid, pid=pid, thread_id=thread, title=title,
                                  process_instance=_token(stamp), inventory_class=facts["class_name"])
        return dict(row, status=reason)
    if not exact:
        if bound and stamp and task._observed_titles.get(hwnd) is not None:
            task._note_title(hwnd, task.backend.window_title(hwnd))
        return dict(row, status=reason or "unverified")
    if exact["pid"] != pid:
        # A hosted app can legitimately differ from the Win32 frame owner.
        return dict(row, status="hosted_frame" if reason == "hosted_frame" else "window_changed")
    if not stamp or not _same_token(exact["process_instance"], stamp):
        return dict(row, status="unverified" if not stamp else "window_changed")
    if show_titles:
        row["title"] = exact["title"]
    row.update(focused=exact["focused"], bounds=exact["bounds"], accessible=exact["accessible"])
    task._note_title(hwnd, exact["title"])
    if reason:
        return dict(row, status=reason)
    if not exact["accessible"]:
        return dict(row, status="unverified")
    if not exact["title"]:
        return dict(row, status="untitled")
    title = task.backend.window_title(hwnd)
    after, _ = _read_owner(task, source, hwnd)
    check(after == pair, "window changed after title", "window_changed")
    task._note_title(hwnd, title)
    check(title == exact["title"], "title changed", "window_changed")
    if show_titles:
        row["exact"] = dict(exact, thread_id=thread, inventory_class=facts["class_name"])
    return dict(row, status="candidate")


def inventory(task, app, pid, tray, titles, timeout_ms):
    end = time.perf_counter() + _timeout(timeout_ms)/1000
    check(app is None or (type(app) is str and re.fullmatch(r'[^/\\:*?"<>|\x00-\x1f]+\.exe', app, re.I)),
          "provide the exact EXE basename")
    check(pid is None or (type(pid) is int and 0 < pid <= 0xffffffff), "invalid PID")
    check(type(titles) is bool, "explicit title option required")
    if tray is not None:
        check(app and pid and type(tray) in (tuple, list) and len(tray) == 2 and type(tray[0]) is str
              and re.fullmatch(r"w-[1-9][0-9]{0,9}", tray[0]) and int(tray[0][2:]) <= 0xffffffff
              and type(tray[1]) is int and 0 <= tray[1] <= 0xffffffff,
              "tray lookup requires EXE, PID, window ID and icon ID")

    def budget():
        check(time.perf_counter() < end, "inventory deadline", "timeout")

    def selected(name, owner):
        return (pid is None or owner == pid) and (app is None or name.casefold() == app.casefold())

    watched = {int(w[2:]): scope for w, scope in task.instances.items() if selected(scope[1], scope[2])}
    for scope in watched.values():
        task._restore_records.pop(scope[0], None)
    try:
        source = _provider(task)
        budget()
        processes, skipped = source.processes(app, pid, budget)
        budget()
        stamps, failed = {}, {}
        for owner, name in processes.items():
            budget()
            try:
                exe, stamp = _process(task, source, owner)
                check(name.casefold() == exe.casefold(), "process changed", "window_changed")
                stamps[owner] = stamp
            except (OSError, TaskError) as exc:
                failed[owner] = _local_failure(exc)
        budget()
        # Do not turn a failed native census into an empty desktop.
        listed = {r["pid"]: r["app"] for r in task.backend.native.apps()
                  if r["pid"] in processes or selected(r["app"], r["pid"])}
        budget()
        exact = {}
        native_rows = task._adapter.windows(app, exact=True)
        for r in native_rows:
            if selected(r["app"], r["pid"]):
                hwnd = int(r["window_id"][2:])
                check(hwnd not in exact, "duplicate window", "ambiguous")
                exact[hwnd] = r
            task._listed_owner(r)
        budget()
        pairs = _handles(task, source, processes, set(exact) | set(watched), budget)
        budget()
        task._note_windows((f"w-{hwnd}", pair[0]) for hwnd, pair in pairs.items())
        for hwnd, scope in watched.items():
            owner = scope[2]
            if ((hwnd in pairs and pairs[hwnd] != (owner, scope[4]))
                    or (owner in stamps and stamps[owner] != scope[3])
                    or (hwnd not in pairs and not _exists(source, hwnd))):
                _retire(task, hwnd)
            elif hwnd not in pairs or owner not in stamps:
                task._invalidate_observations(hwnd)

        grouped = {owner: [] for owner in processes}
        skipped += len((set(listed) | {r["pid"] for r in exact.values()}) - processes.keys())
        for hwnd in sorted(pairs.keys() | exact.keys()):
            budget()
            pair, native = pairs.get(hwnd), exact.get(hwnd)
            owner = native["pid"] if native else pair[0]
            if owner not in grouped:
                continue
            try:
                check(pair, "listed window disappeared", "window_changed")
                row = _inspect(task, source, hwnd, pair, native, stamps.get(owner), titles or app is not None)
                if pair[0] != owner:
                    row.update(frame_pid=pair[0], pid=owner)
                if native and native["app"].casefold() != processes[owner].casefold():
                    raise TaskError("window_changed", "image name changed")
            except (OSError, TaskError) as exc:
                row = dict(window_id=f"w-{hwnd}", pid=owner, status=_local_failure(exc))
            if row["status"] != "candidate":
                task._invalidate_observations(hwnd)
            grouped[owner].append(row)

        apps, windows, candidates = [], [], []
        for owner, name in sorted(processes.items(), key=lambda x: (x[1].casefold(), x[0])):
            budget()
            rows = grouped[owner]
            stamp = stamps.get(owner)
            icon = "unknown"
            if stamp:
                if tray is not None:
                    icon = _tray_state(task, source, owner, tray)
                try:
                    exe, final = _process(task, source, owner)
                    check(final == stamp and exe.casefold() == name.casefold(), "process changed", "window_changed")
                except (OSError, TaskError) as exc:
                    failed[owner] = _local_failure(exc)
            if owner in listed and listed[owner].casefold() != name.casefold():
                failed[owner] = "window_changed"
            if owner in failed:
                icon = "unknown"
                for r in rows:
                    r.pop("exact", None)
                    r.pop("restore", None)
                    r.pop("title", None)
                    r["status"] = failed[owner]
                for hwnd, scope in watched.items():
                    if scope[2] == owner:
                        if failed[owner] == "window_changed":
                            _retire(task, hwnd)
                        else:
                            task._invalidate_observations(hwnd)
            status = failed.get(owner) or _diagnose(rows, icon)
            if status == "no_window" and owner in listed:
                status = "unverified"
            ids = [r["window_id"] for r in rows if r["status"] == "candidate"]
            apps.append(dict(app=name, pid=owner, status=status, listed=owner in listed, tray=icon,
                             next_check=_NEXT.get(status, "inspect_window_evidence"),
                             process_instance=_token(stamp) if stamp and owner not in failed else None,
                             window_count=len(rows), candidate_ids=ids))
            candidates.extend(ids)
            for row in rows:
                if "restore" in row:
                    row["restore"]["app"] = name
                windows.append(dict(row, app=name))

        uncertain = {"permission", "unavailable", "unverified", "window_changed", "hosted_frame"}
        complete = not skipped and not failed and not any(r["status"] in uncertain for r in windows + apps)
        status = ("listed" if app is None and pid is None else
                  "multiple_instances" if len(apps)>1 else apps[0]["status"] if apps
                  else "not_running" if complete else "unverified")
        budget()
        # Remember only disclosed exact identities, just as exact_windows does.
        # This is not attachment. A subsequent census witnessing handle loss
        # must invalidate old candidates even before their first attachment.
        for row in windows:
            if "restore" in row or "exact" in row:
                r = row.get("exact") or row["restore"]
                scope = (r["window_id"], r["app"], r["pid"], stamps[r["pid"]], r["thread_id"])
                task.instances.setdefault(r["window_id"], scope)
                task._inventory_classes[int(r["window_id"][2:])] = r["inventory_class"]
                task._listed.setdefault(r["app"].casefold(), set()).add(r["window_id"])
                if "restore" in row:
                    # A copy can preview this issue. Neither a later census
                    # nor the same document in another task can reissue it.
                    r["restore_id"] = secrets.token_hex(16)
                    task._restore_records[r["window_id"]] = dict(r)
        budget()
        return dict(status=status, next_check=_NEXT.get(status, "inspect_window_evidence"),
                    apps=apps, windows=windows, candidate_ids=candidates, skipped=skipped,
                    complete=complete, delivery="not_sent")
    except (ValueError, OSError, C.ArgumentError) as exc:
        for hwnd in watched:
            task._invalidate_observations(hwnd)
        if isinstance(exc, TaskError):
            raise
        raise TaskError(_native_error(exc), "application inventory failed") from exc
