"""Exact, no-activation desktop startup and same-instance document relocation."""
from __future__ import annotations

import ctypes as C
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath
import os
import re
import stat
import threading
import time

import native_controls as nc
from desktop_inventory import _Win32, _exists, _function, _note_process, _provider, _query, _retire, _same_token, _token
from desktop_task import TaskError, _conflict, _exclusive, _native_error, _timeout, check, digest


def _path(value):
    check(type(value) is str or isinstance(value, Path), "expected an executable path")
    raw = str(value).replace("/", "\\")
    path = PureWindowsPath(raw)
    reserved = getattr(os.path, "isreserved", lambda part: PureWindowsPath(part).is_reserved())
    check(re.fullmatch(r'[A-Za-z]:\\[^:*?"<>|\x00-\x1f]+', raw)
          and str(path) == raw and path.suffix.lower() == ".exe" and ".." not in raw
          and all(not p.endswith((" ", ".")) and not reserved(p)
                  for p in path.parts[1:]), "require a local absolute EXE, without arguments", "policy_denied")
    return path


@contextmanager
def _pin(source, path):
    """Hold the selected file against writes/deletion through dispatch and verification."""
    if not isinstance(source, _Win32):
        # Test providers cannot touch the host filesystem or start a process.
        with source.pin(path) as verify:
            yield verify
        return
    k = C.WinDLL("kernel32", use_last_error=True, winmode=0x800)
    u, p = C.c_uint32, C.c_void_p
    drive = _function(k, "GetDriveTypeW", u, C.c_wchar_p)
    create = _function(k, "CreateFileW", p, C.c_wchar_p, u, u, p, u, u, p)
    check(drive(path.anchor) == 3, "a fixed local drive is required", "policy_denied")
    file = Path(path)

    def inspect():
        for part in (*reversed(file.parents), file):
            entry = part.lstat()
            check(not entry.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                  "redirected launch path", "policy_denied")
        check(stat.S_ISREG(entry.st_mode) and str(file.resolve(strict=True)) == str(path),
              "require the exact executable path", "policy_denied")
        return entry.st_dev, entry.st_ino, entry.st_size, entry.st_mtime_ns

    before = inspect()
    # GENERIC_READ, FILE_SHARE_READ, OPEN_EXISTING. Never grant write or delete sharing.
    handle = create(str(path), 0x80000000, 1, None, 3, 0, None)
    if handle in (None, C.c_void_p(-1).value):
        raise C.WinError(C.get_last_error())
    try:
        def verify():
            check(before == inspect(), "executable changed", "window_changed")
        verify()
        yield verify
    finally:
        source.close(handle)


def _launcher(native):
    """Bind both ABI endpoints before the last input check. No launch route on the raw adapter."""
    check(isinstance(native, nc.NativeControls) and native.path == nc.BUNDLED_DLL,
          "bundled adapter required", "unsupported")
    native._ready()
    ptr = C.POINTER(nc._ExactWindow)
    call = nc._bind(native._lib, "launch_app_exact", C.c_int32, C.c_void_p, C.c_char_p,
                    C.c_uint64, ptr)
    release = nc._bind(native._lib, "release_exact_window_fields", None, ptr)

    def invoke(path, enter):
        result = nc._ExactWindow()
        remaining = enter()
        try:
            rc = call(native.handle, path, remaining, C.byref(result))
            if rc:
                # Capture thread-local disposition *before* freeing even an error result.
                raise nc.NativeFailure("launch", rc, native._lib)
            return nc._decode_window(result)
        finally:
            release(C.byref(result))
    return invoke


class _Watch:
    """A deadline and a latched input/foreground guard, also around a blocking FFI call."""
    def __init__(self, task, timeout):
        task.ready()
        self.task = task
        self.end = time.perf_counter() + _timeout(timeout)/1000
        self.stage = "preflight"
        self.stop = threading.Event()
        self.signal = {}

    def _sample(self):
        try:
            b = self.task.backend
            front, tick = b.front(), b.input_tick()
            if not front or type(tick) is not int:
                raise ValueError()
            return front, tick
        except Exception:
            self.signal.setdefault("first", ("monitor_failed", self.stage))
            return None, None

    def _poll(self):
        front, tick = self._sample()
        if front != self.front or tick != self.tick:
            reason = "foreground_changed" if front != self.front else "input_changed"
            self.signal.setdefault("first", (reason, self.stage))

    def _worker(self):
        while not self.stop.wait(.008):
            self._poll()
            if self.signal:
                break

    def _interrupt(self):
        if self.signal:
            self.task.paused = True
            raise _conflict(*self.signal["first"])

    def remaining(self):
        self._poll()
        self._interrupt()
        left = self.end - time.perf_counter()
        check(left > 0, "application deadline", "timeout", stage=self.stage)
        return max(1, int(left*1000))

    def wait(self, seconds):
        time.sleep(min(self.remaining()/1000, seconds))
        self.remaining()

    def __enter__(self):
        self.front, self.tick = self._sample()
        self._interrupt()
        self.thread = threading.Thread(target=self._worker, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, kind, exc, tb):
        self.stop.set()
        self.thread.join()
        self._poll()
        if self.signal:
            self.task.paused = True
            if kind is None:
                self._interrupt()
        if kind is None:
            self.remaining()


def _title(title):
    check(type(title) is str and title.strip() and "\0" not in title, "exact document title required")


def _state(task):
    check(task.write and not (task.paused or task._unconfirmed_dispatch or task._launch_pending
                              or task._pending_recovery is not None or task._interruption
                              or task.counts["save_pending"]),
          "require an authorized write task without pending actions or saves", "permission")


def _inventory(watch, path, pid=None):
    data = watch.task.inventory(path.name, pid=pid, timeout_ms=watch.remaining())
    watch.remaining()
    if not data["complete"]:
        reasons = {r["status"] for r in data["apps"] + data["windows"]}
        code = next((c for c in ("permission", "window_changed") if c in reasons), "unavailable")
        raise TaskError(code, "incomplete application inventory")
    return data


def _image(task, source, pid):
    name, stamp = _query(task, source.image_identity, pid)
    # Compare observed image and timestamp against task history only.
    # A caller-supplied path is a selection condition, never replacement evidence.
    exe = PureWindowsPath(name).name if isinstance(name, (str, PureWindowsPath, Path)) else None
    _note_process(task, pid, exe, stamp)
    check(exe and type(stamp) is int and 0 < stamp <= 0xffffffffffffffff,
          "incomplete process identity", "unavailable")
    return name, stamp


def _process(task, source, path, pid, token):
    name, stamp = _image(task, source, pid)
    check(str(name) == str(path) and _same_token(token, stamp),
          "executable or process instance changed", "window_changed")


def _choose(data, title, wid=None):
    hits = [r["exact"] for r in data["windows"] if "exact" in r and r["title"] == title
            and (wid is None or r["window_id"] == wid)]
    check(len(hits) <= 1, "multiple documents match", "ambiguous")
    check(hits, "no matching main window", "unavailable", inventory_status=data["status"])
    return hits[0]


def _bind_window(watch, source, path, record, verify, depth=16, *, unique=False, pid=None, single_app=False):
    _process(watch.task, source, path, record["pid"], record["process_instance"])
    watch.remaining()
    if unique or single_app:
        # The provisional HWND is not a caller-selected constraint. Repeat
        # the original search, then also require the *same* exact identity.
        current = _inventory(watch, path, pid)
        if single_app:
            check(len(current["apps"]) == 1, "startup owner is ambiguous", "ambiguous")
        selected = _choose(current, record["title"])
        w = watch.task._bind_exact(record, [selected], depth)
    else:
        w = watch.task.attach_exact(record, depth=depth)
    verify()
    _process(watch.task, source, path, w.scope[2], record["process_instance"])
    watch.remaining()
    return w


def _sibling_keys(task, ids):
    return {w.grant_key("window") for w in task._windows.values()
            if w.scope[0] in ids and w.scope[0] not in task._retired}


def _same_window(first, second):
    keys = ("window_id", "pid", "process_instance", "title", "app")
    check(all(first[key] == second[key] for key in keys), "window evidence changed", "window_changed")


def attach_running(task, executable, title, pid, instance, wid, timeout):
    """Read-only, including during manual inspection of an uncertain launch."""
    task.ready()
    _title(title)
    path = _path(executable)
    check(instance is None or (pid is not None and type(instance) is str and instance),
          "a process token requires a PID")
    check(wid is None or (type(wid) is str and re.fullmatch(r"w-[1-9]\d*", wid)), "bad window ID")
    try:
        with task.timed("attach_running"), _Watch(task, timeout) as watch:
            source = _provider(task)
            with _pin(source, path) as verify:
                data = _inventory(watch, path, pid)
                check(data["apps"], "application not observed", "missing")
                record = _choose(data, title, wid)
                check(instance is None or instance == record["process_instance"],
                      "requested instance changed", "window_changed")
                return _bind_window(watch, source, path, record, verify, unique=wid is None, pid=pid)
    except (OSError, C.ArgumentError) as exc:
        raise TaskError(_native_error(exc), "cannot verify running application") from None


def _resident(data, handoff):
    apps = data["apps"]
    check(len(apps) <= 1, "scope the running instance with attach_running", "ambiguous")
    if handoff is None:
        return None
    check(type(handoff) is dict and type(handoff.get("pid")) is int
          and type(handoff.get("process_instance")) is str, "exact resident record required")
    check(apps and all(handoff.get(k) == apps[0][k] for k in ("app", "pid", "process_instance")),
          "resident instance changed", "window_changed")
    app = apps[0]
    check(app["status"] in ("hidden", "no_window", "auxiliary_only")
          and not app["listed"] and not data["candidate_ids"],
          "resident already has a listed window", "unavailable")
    return app


def _arrived(watch, path, source, verify, before, resident, answer, title):
    check(answer["app"].casefold() == path.name.casefold() and answer["title"] == title
          and answer["accessible"], "native response is not the requested window", "window_changed")
    if resident:
        check(all(answer[k] == resident[k] for k in ("pid", "process_instance")),
              "handoff did not reach the pinned resident", "window_changed")
    previous = {r["window_id"]: r for r in before["windows"]}.get(answer["window_id"])
    first = None
    for _ in range(2):
        data = _inventory(watch, path)
        # A second process with the same name appearing during startup
        # is not evidence of a successful single-instance handoff.
        check(len(data["apps"]) == 1, "startup owner is ambiguous", "ambiguous")
        record = _choose(data, title)
        _same_window(answer, record)
        if previous:
            check(previous["status"] == "hidden" and previous["thread_id"] == record["thread_id"]
                  and previous["class_name"] == record["inventory_class"],
                  "existing window cannot prove arrival", "window_changed")
        if first:
            check(first.scope[-1] == record["thread_id"], "target thread changed", "window_changed")
        window = _bind_window(watch, source, path, record, verify, single_app=True)
        if first is None:
            first = window
            watch.wait(.13)
    return window


def launch(task, executable, title, authorized, handoff, timeout):
    task.ready()
    check(authorized is True, "authorize this exact executable for this task", "permission")
    _state(task)
    path = _path(executable)
    _title(title)
    watch = _Watch(task, timeout)
    result = dict(dispatch_started=False, delivery="not_sent", arrival=None, window_verified=False,
                  recheck_before_retry=False)
    entered = False
    try:
        with task.timed("launch"), _exclusive(), watch:
            entered = True
            source = _provider(task)
            with _pin(source, path) as verify:
                before = _inventory(watch, path)
                resident = _resident(before, handoff)
                if before["apps"] and not resident:
                    # Even an invisible instance blocks an implicit second launch.
                    record = _choose(before, title)
                    window = _bind_window(watch, source, path, record, verify, single_app=True)
                    arrival = "existing"
                else:
                    invoke = _launcher(task.backend.native)
                    encoded = str(path).encode("utf8")

                    def enter():
                        nonlocal before
                        # Revoking old grants/views can take time. Complete it under
                        # both guards *before* collecting the final launch evidence.
                        task._limit_foreground(path.name, set())
                        task._invalidate_observations()
                        watch.remaining()
                        _state(task)
                        before = _inventory(watch, path)
                        if resident:
                            _resident(before, resident)
                            _process(watch.task, source, path, resident["pid"], resident["process_instance"])
                        else:
                            check(not before["apps"], "application appeared during preflight", "window_changed")
                        verify()
                        budget = watch.remaining()
                        _state(task)
                        task.counts["launch_calls"] += 1
                        result.update(dispatch_started=True, delivery="unknown", recheck_before_retry=True)
                        watch.stage = "native_launch"
                        return budget

                    answer = invoke(encoded, enter)
                    watch.remaining()
                    watch.stage = "arrival"
                    window = _arrived(watch, path, source, verify, before, resident, answer, title)
                    arrival = "resident_window" if resident else "new_instance"
                _state(task)
                watch.remaining()
        # The C result attests an observed window, not a document write, proven
        # process creation, or delivery of arguments to another process.
        result.update(arrival=arrival, window_verified=True, pid=window.scope[2], window_id=window.scope[0],
                      delivery="acknowledged" if result["dispatch_started"] else "not_sent",
                      recheck_before_retry=False)
        task._last_launch = result
        return window
    except BaseException as exc:
        if isinstance(exc, nc.NativeFailure):
            result["native_code"] = exc.rc
            if exc.disposition == (1, 1) and exc.rc != -7:
                result.update(delivery="not_sent", recheck_before_retry=False)
        if result["delivery"] == "unknown":
            task._launch_pending = task._unconfirmed_dispatch = True
            task.paused = True
        if watch.signal or (isinstance(exc, TaskError) and exc.code == "input_conflict"):
            task.paused = True
        code = _native_error(exc)
        if isinstance(exc, nc.NativeFailure) and exc.rc == -7:
            code = "unavailable"  # No observed window. The process may have been started.
        stage = watch.stage
        if watch.signal:
            code = "input_conflict"
            result["conflict_reason"], stage = watch.signal["first"]
        elif (isinstance(exc, TaskError) and code == "input_conflict"
              and not entered and exc.info.get("stage") == "entry"
              and exc.info.get("conflict_reason") in ("writer_busy", "writer_abandoned")):
            # The writer guard runs before the input monitor. Preserve its
            # diagnosis without copying backend text or revising delivery.
            result["conflict_reason"] = exc.info["conflict_reason"]
            stage = "entry"
        result.update(code=code, stage=stage)
        task._last_launch = result
        if not isinstance(exc, Exception):
            raise
        error = TaskError(code, "launch did not establish the requested window", launch=dict(result),
                          delivery=result["delivery"], recheck_before_retry=result["recheck_before_retry"])
        if "conflict_reason" in result:
            error.info.update(conflict_reason=result["conflict_reason"], stage=result["stage"])
        if result["delivery"] == "unknown":
            error.info["recovery"] = "Inspect the running application. Do not launch again or resume this task."
        raise error from None


def _relocation_ready(task):
    task.ready()
    check(not (task.paused or task._unconfirmed_dispatch or task._launch_pending or task._interruption
               or task._pending_recovery is not None or task.counts["save_pending"]),
          "inspect pending actions before relocation", "permission")


def _document(watch, window, selector, field, expected):
    view = window.inspect(timeout_ms=watch.remaining())
    watch.remaining()
    view._require_global()
    check(view._current() and not view.partial and view.complete,
          "require complete document evidence", "unavailable")
    # Do not include candidate names, values or references in exceptions.
    paths = view._find(selector)
    check(len(paths) <= 1, "multiple document markers", "ambiguous")
    check(paths and paths[0] and paths[0] not in view._redacted, "missing document marker", "unavailable")
    path, = paths
    projected = view._project(path)
    observed = view._nodes[path].get(field)
    check(projected["visible"] and not projected["truncated"] and type(observed) is str
          and observed.strip(), "no reliable document identifier", "unavailable")
    check(digest(observed) == expected, "document identifier changed", "window_changed")


class _Siblings:
    """Each ticket owns its registration, but coexisting HWNDs belong to the original instance."""
    def __init__(self, window, source):
        self.hwnd, self.pid = window.hwnd, window.scope[2]
        self.source = source
        self.task = window.task
        # Depth, title and document selector are not part of OS coexistence.
        # Share only exclusions, never document proof, use state or grants.
        self.scope = window.scope
        self.known = next((track.known for track in self.task._document_tracks
                           if isinstance(track, _Siblings) and track.scope == self.scope),
                          {self.scope[0]})
        self.task._document_tracks.add(self)

    def exclude_unverified(self, ids):
        """Only keep negative evidence. Never probe a window while unwinding."""
        self.known.update(ids)
        self.task._invalidate_observations(self.hwnd)

    def observe(self, ids):
        # A filtered list can omit a hidden original. Never promote a
        # previously observed sibling after an inconclusive existence probe.
        if not ids - self.known:
            return
        if f"w-{self.hwnd}" in ids:
            self.known.update(ids)
            return
        try:
            present = _exists(self.source, self.hwnd)
        except Exception:
            self.exclude_unverified(ids)
            raise
        if present:
            self.known.update(ids)
        else:
            _retire(self.task, self.hwnd)


def track_document(window, where, expected, field, timeout):
    task = window.task
    _relocation_ready(task)
    check(window._exact and window.title and type(where) is dict and set(where) == {"role", "id"}
          and all(type(v) is str and v.strip() for v in where.values())
          and field in ("value", "name") and type(expected) is str and expected.strip()
          and expected != window.title, "exact window and separate document ID required")
    selector, fingerprint = dict(where), digest(expected)
    try:
        with _exclusive(), _Watch(task, timeout) as watch:
            source = _provider(task)
            siblings = _Siblings(window, source)
            window._dispatch_identity()
            name, stamp = _image(task, source, window.scope[2])
            path = _path(name)
            check(path.name.casefold() == window.scope[1].casefold() and stamp == window.scope[3],
                  "application changed", "window_changed")
            with _pin(source, path) as verify:
                data = _inventory(watch, path, window.scope[2])
                row = _choose(data, window.title, window.scope[0])
                _bind_window(watch, source, path, row, verify, window.depth)
                _document(watch, window, selector, field, fingerprint)
                window._dispatch_identity()
                watch.remaining()
                # A newly attached alias must not inherit broad task/app permissions
                # even if discovered before the caller asks to relocate.
                task._limit_foreground(path.name, _sibling_keys(task, set(task.instances)))
                return _Document(window, path, siblings, row["inventory_class"], selector, field, fingerprint)
    except (OSError, C.ArgumentError) as exc:
        raise TaskError(_native_error(exc), "cannot establish original document") from None


class _Document:
    """One task-local proof, consumed even on failure. No write, retry or grant transfer."""
    def __init__(self, original, path, siblings, category, where, field, fingerprint):
        self._original = original
        self._path = path
        self._siblings = siblings
        self._class = category
        self._selector = where
        self._field = field
        self._fingerprint = fingerprint
        self._used = False

    def relocate(self, *, timeout_ms=5000):
        w = self._original
        task = w.task
        _relocation_ready(task)
        check(not self._used, "document check already consumed", "permission")
        self._used = True
        task._document_tracks.discard(self._siblings)
        try:
            with task.timed("relocate"), _exclusive(), _Watch(task, timeout_ms) as watch:
                source = _provider(task)
                with _pin(source, self._path) as verify:
                    return self._locate(watch, source, verify)
        except (OSError, C.ArgumentError) as exc:
            raise TaskError(_native_error(exc), "cannot recheck document window") from None

    def _locate(self, watch, source, verify):
        old = self._original
        task, path = old.task, self._path
        wid, _, pid, stamp, _ = old.scope
        # Loss from a filtered list alone is not destruction. A hidden, minimized
        # or recycled HWND must not be followed to a second document.
        check(not _exists(source, old.hwnd), "original HWND still exists", "unavailable")
        _retire(task, old.hwnd)
        keep = {other for other, scope in task.instances.items()
                if scope[2] != pid or (other in self._siblings.known and other != wid)}
        task._limit_foreground(path.name, _sibling_keys(task, keep))
        watch.stage = "relocate"
        first = None

        def candidates():
            watch.remaining()
            _process(watch.task, source, path, pid, _token(stamp))
            data = _inventory(watch, path, pid)
            check(len(data["apps"]) == 1 and not _exists(source, old.hwnd),
                  "original instance lost or handle reused", "window_changed")
            matches = [r["exact"] for r in data["windows"]
                       if r["window_id"] not in self._siblings.known and "exact" in r and r["title"] == old.title]
            check(len(matches) <= 1, "ambiguous replacement", "ambiguous")
            return matches

        while True:
            current = candidates()
            if not current:
                check(first is None, "replacement disappeared", "window_changed")
                watch.wait(.04)
                continue
            row, = current
            check(row["inventory_class"] == self._class and _same_token(row["process_instance"], stamp),
                  "wrong replacement class or process", "window_changed")
            if first:
                _same_window(first, row)
                check(first["thread_id"] == row["thread_id"], "replacement thread changed", "window_changed")
            new = _bind_window(watch, source, path, row, verify, old.depth)
            try:
                _document(watch, new, self._selector, self._field, self._fingerprint)
                new._dispatch_identity()
                watch.remaining()
                if first is not None:
                    # The read itself may have taken long enough for another
                    # candidate or the old handle to appear. Recheck the set
                    # before returning, without taking a third UI snapshot.
                    final = candidates()
                    check(final, "replacement disappeared during review", "window_changed")
                    _same_window(row, final[0])
                    check(final[0]["thread_id"] == row["thread_id"]
                          and final[0]["inventory_class"] == self._class,
                          "replacement changed during review", "window_changed")
                    verify()
                    _relocation_ready(task)
                    watch.remaining()
                    return new
                first = row
                watch.wait(.13)
            finally:
                # Samples prove relocation only. A subsequent write must inspect anew.
                task._invalidate_observations(new.hwnd)
