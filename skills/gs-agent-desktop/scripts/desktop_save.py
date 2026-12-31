"""Read-only save evidence for a single guarded background text edit."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import stat
import time

from desktop_task import TaskError, View, _protected, _timeout, check, digest
from desktop_series import _field_probe, _fields, _SETTLE, _remember_editor, _same_editor


def replacements(old, changes):
    """All literals refer to the original text. Never cascade or replace all."""
    check(type(old) is str and "\ufffc" not in old and "\0" not in old
          and type(changes) in (tuple, list) and 1 <= len(changes) <= 64, "expected 1..64 plain changes")
    spans = []
    for pair in changes:
        check(type(pair) in (tuple, list) and len(pair) == 2 and all(
            type(v) is str and "\0" not in v and "\ufffc" not in v for v in pair)
            and pair[0] and pair[0] != pair[1], "invalid text change")
        needle, new = pair
        start = old.find(needle)
        check(start >= 0, "literal absent in original text", "missing")
        check(old.find(needle, start+1) < 0, "literal occurs more than once", "ambiguous")
        spans.append((start, start+len(needle), new))
    result, cursor = [], 0
    for start, stop, new in sorted(spans):
        check(start >= cursor, "overlapping changes", "ambiguous")
        result.extend((old[cursor:start], new))
        cursor = stop
    result.append(old[cursor:])
    value = "".join(result)
    check(len(value.encode()) <= 65535 and old != value, "no change or field too large")
    return value


def _unique(pairs):
    obj = dict(pairs)
    check(len(obj) == len(pairs), "duplicate saved key", "ambiguous")
    return obj


def _decimal(token):
    # Decimal(text) is exact. Never pass through float, normalize() or a rounded context.
    try:
        number = Decimal(token)
    except InvalidOperation as exc:
        raise TaskError("unsupported", "unverifiable JSON number") from exc
    check(number.is_finite(), "non-finite JSON number", "unsupported")
    return number


def _document_digest(value):
    """Keep decimals distinct from all JSON values, including look-alike arrays."""
    def encode(v):
        if type(v) is dict:
            return {key: encode(item) for key, item in v.items()}
        if type(v) is list:
            return ["array", [encode(item) for item in v]]
        if type(v) is Decimal:
            sign, digits, exponent = v.as_tuple()
            if v.is_zero():
                return ["decimal", sign, [0], 0]
            # Only decimal trailing zeroes are immaterial. Keep all significant digits.
            end = len(digits)
            while digits[end-1] == 0:
                end -= 1
            return ["decimal", sign, digits[:end], exponent + len(digits) - end]
        # Unmodified JSON strings, integers, booleans and null retain their types.
        return v

    return digest(encode(value))


def _identity(meta):
    return meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns


def _read(path):
    # Explicit user-selected regular file only. No directory search or link traversal.
    check(path.is_absolute() and ".." not in path.parts, "absolute local path required", "permission")
    if os.name == "nt":
        import ctypes
        import re
        reserved = os.path.isreserved(path) if hasattr(os.path, "isreserved") else path.is_reserved()
        check(re.fullmatch("[a-zA-Z]:", path.drive) and ":" not in str(path)[2:] and not reserved,
              "local file required", "permission")
        drive = ctypes.WinDLL("kernel32", winmode=0x800).GetDriveTypeW
        drive.argtypes = [ctypes.c_wchar_p]
        check(drive(path.anchor) == 3, "local fixed drive required", "permission")
    for part in (*reversed(path.parents), path):
        meta = part.lstat()
        check(not stat.S_ISLNK(meta.st_mode) and not getattr(meta, "st_file_attributes", 0) & 1024,
              "redirected file or directory", "permission")
    limit = 4 * 1024 * 1024
    check(stat.S_ISREG(meta.st_mode) and meta.st_size <= limit, "need a small regular file", "unsupported")
    with path.open("rb") as f:
        data = f.read(limit+1)
        if (_identity(meta) != _identity(os.fstat(f.fileno())) or len(data) != meta.st_size
                or _identity(meta) != _identity(path.lstat())):
            raise OSError("document changed during read")
    return data.decode("utf-8-sig")


@dataclass(frozen=True)
class SavedFile:
    """Existing UTF-8 document or one string at an explicit JSON key/index path."""
    path: Path
    keys: tuple = ()
    timeout_ms: int | None = None
    kind = "local_file"

    def _value(self, old=None, new=None):
        raw = _read(Path(self.path))
        obj = (json.loads(raw, object_pairs_hook=_unique, parse_float=_decimal,
                          parse_constant=_decimal) if self.keys else raw)
        before = _document_digest(obj)
        if old is None:
            return before
        if not self.keys:
            current, obj = raw, new
        else:
            parent = obj
            for key in self.keys:
                check((type(parent) is dict and type(key) is str and key in parent)
                      or (type(parent) is list and type(key) is int and 0 <= key < len(parent)),
                      "unknown saved field", "window_changed")
                current = parent[key]
                container, parent = parent, current
            container[key] = new
        check(type(current) is str and current == old, "document and editor disagree before writing", "window_changed")
        return before, _document_digest(obj)

    def prepare(self, view, old, new):
        check(type(self.keys) is tuple and len(self.keys) <= 32, "use an explicit JSON path")
        try:
            return self._value(old, new)
        except TaskError:
            raise
        except (OSError, ValueError, RecursionError) as exc:
            raise TaskError("unavailable", "cannot verify existing document") from exc

    def sample(self, win, ms):
        try:
            return self._value()
        except TaskError:
            raise
        except (FileNotFoundError, PermissionError, json.JSONDecodeError, UnicodeDecodeError):
            # Temporary atomic replacement or incomplete JSON, never proof of success.
            return None


@dataclass(frozen=True)
class SavedRevision:
    """Application's document-specific, versioned save signal. Never a generic check mark."""
    selector: dict
    previous: str
    expected: str
    saving: str | None = None
    timeout_ms: int | None = None
    kind = "app_revision"

    def _value(self, view):
        q = self.selector
        View._validate(q)
        check(q.get("id") and q.get("role") and set(q) <= {"id", "role", "within"},
              "bind an independent saved revision by stable ID and role")
        path = view._one({"id":q["id"]}, full=True)
        node = view._values(path)
        check(view._match(path, q) and node["visible"] and not node["editable"]
              and node["role"] in {"statictext", "text", "status", "statusbar"}
              and not any(_protected(view._nodes[path[:i]]) for i in range(len(path)+1)),
              "revision not observable", "unavailable")
        return node["name"]

    def prepare(self, view, old, new):
        check(all(type(v) is str and v.strip() for v in (self.previous,self.expected))
              and self.previous != self.expected, "distinct saved revisions required")
        check(self.saving is None or type(self.saving) is str and self.saving.strip()
              and self.saving not in (self.previous, self.expected), "invalid pending status")
        check(self._value(view) == self.previous, "saved revision changed", "window_changed")
        return self.previous, self.expected

    def sample(self, win, ms):
        value = self._value(win.inspect(timeout_ms=ms))
        return None if value == self.saving else value


class SavedEdit:
    """Dispatch once, then yield between bounded observations. Never replay a write."""
    def __init__(self, win, where, old, new, save, timeout_ms):
        from copy import deepcopy
        check(type(save) in (SavedFile, SavedRevision), "choose explicit save evidence")
        check(type(old) is str and type(new) is str and old != new and "\ufffc" not in new,
              "expected distinct plain values")
        self.win, self.where, self.old, self.new = win, deepcopy(where), old, new
        self.probe = _field_probe(self.where)
        self.save = deepcopy(save)
        self.ms = _timeout(timeout_ms)
        self.save_ms = self.ms if self.save.timeout_ms is None else _timeout(self.save.timeout_ms)
        check(min(self.ms, self.save_ms) > 130, "allow time for confirmation", "timeout")
        self.started = self.first = self.start_wait = None
        self.done = False
        self.polls = 0
        self.next_poll = 0.
        self._file_hint = None
        self._audit = 0.
        self._delay = .012
        self.direct = self.rechecked = self.saw_commit = False

    def arm(self, view):
        self.before, self.expected = self.save.prepare(view, self.old, self.new)

    def recheck_old(self, guard, deadline):
        """One bounded read-only reconciliation. Never retry input or accept file rollback."""
        task = self.win.task
        task.counts["editor_old_samples"] += 1
        check(not self.rechecked and type(self.save) is SavedFile,
              "repeated or unsupported rollback", "verification_failed", editor_state="old")
        self.rechecked = True
        end = min(deadline, time.monotonic()+min(2., self.save_ms/1000))

        def remaining():
            guard()
            ms = int((end-time.monotonic())*1000)
            check(ms > 0, "editor reconciliation deadline", "timeout", editor_state="unsettled")
            return ms

        def evidence():
            value = self.save.sample(self.win, remaining())
            task.counts["save_reads"] += 1
            check(value == self.expected or (not self.saw_commit and value == self.before),
                  "file diverged during editor recheck", "verification_failed", editor_state="file_changed")
            self.saw_commit |= value == self.expected
            remaining()

        with task.timed("editor_recheck"):
            evidence()
            # One continuous interval of the exact old value may span several
            # provider updates. A second reversal or a third value is a conflict.
            recovered = False
            delay = .060
            while True:
                due = time.monotonic()+delay
                check(due < end, "insufficient time for editor recheck", "timeout", editor_state="unsettled")
                while True:
                    remaining()
                    left = due-time.monotonic()
                    if left <= 0:
                        break
                    time.sleep(min(.020, left))
                item = _fields(self.win, [self.probe])[0]
                remaining()
                if item["value"] == self.old:
                    _same_editor(item, self.proof, self.old)
                    check(not recovered, "second reversal", "verification_failed", editor_state="repeated")
                    task.counts["editor_old_samples"] += 1
                    delay = min(.150, delay*1.5)
                else:
                    _same_editor(item, self.proof, self.new)
                    delay = _SETTLE
                evidence()
                if item["value"] == self.new:
                    if recovered:
                        break
                    recovered = True
        task.counts["editor_restabilized"] += 1

    def dispatch(self):
        check(self.started is None, "already started")
        self.started = time.monotonic()
        result = self.win.perform(self.where, "set_value", value=self.new, expected=self.old,
                                  plain=True, mode="background", local=True, timeout_ms=self.ms, _saving=self)
        check(result["status"] == "verified", "editor confirmation required", "verification_failed")
        self.start_wait = time.monotonic()
        self.end = self.start_wait + self.save_ms/1000
        self.win.task.counts["save_pending"] += 1

    def _remaining(self):
        self.win.verify()
        fg = self.win.backend.front()
        check(fg and fg != self.win.hwnd, "background target activated", "input_conflict",
              conflict_reason="foreground_changed" if fg else "foreground_unavailable", stage="save_wait")
        ms = int((self.end-time.monotonic())*1000)
        check(ms > 0, "save confirmation deadline", "timeout")
        return ms

    def _observe(self):
        # File metadata is a hint to skip a negative read only. It is never
        # proof of a match. Audit periodically even if a writer preserves it.
        task = self.win.task
        ms = self._remaining()
        now = time.monotonic()
        identity = None
        if not self.saw_commit and self.first is None and isinstance(self.save, SavedFile):
            try:
                identity = _identity(Path(self.save.path).lstat())
            except (FileNotFoundError, PermissionError):
                pass
            if (identity is not None and identity == self._file_hint and now < self._audit
                    and ms > 180):
                task.counts["save_reads_skipped"] += 1
                return self.before
        current = self.save.sample(self.win, ms)
        task.counts["save_reads"] += 1
        self._file_hint = identity if current == self.before else None
        self._audit = now + .2
        return current

    def poll(self):
        check(self.start_wait is not None and not self.done, "no pending save")
        task = self.win.task
        try:
            self.polls += 1
            task.counts["save_polls"] += 1
            began = time.monotonic()
            current = self._observe()
            self._remaining()
            now = time.monotonic()
            if current != self.expected:
                check(not self.saw_commit and self.first is None and current in (None, self.before),
                      "saved document diverged or rolled back", "verification_failed")
                self.next_poll = min(self.end, now+self._delay)
                self._delay = min(.040 if isinstance(self.save, SavedFile) else .160, self._delay*1.65)
                return None
            self.saw_commit = True
            if self.first is None:
                self.first = now
            if began-self.first < _SETTLE:
                # Keep sampling after the first match to catch short rollbacks.
                self.next_poll = min(self.end, self.first+_SETTLE, now+.04)
                return None
            field = _fields(self.win, [self.probe])[0]
            check(field["proof"] == self.proof and (not self.direct or field.get("direct") is True),
                  "editor replaced", "window_changed", editor_state="replaced")
            if self.direct and field["value"] == self.old:
                with self.win._guard(False) as guard:
                    self.recheck_old(guard, self.end)
            else:
                check(field["value"] == self.new, "editor reverted or changed", "window_changed",
                      editor_state="diverged")
            task.counts["save_reads"] += 1
            check(self.save.sample(self.win, self._remaining()) == self.expected,
                  "save did not persist through editor recheck", "verification_failed")
            self._remaining()
            if self.direct:
                _remember_editor(self.win, self.probe, self.proof, self.new)
            self.done = True
            task.counts["save_pending"] -= 1
            task.counts["save_confirmed"] += 1
            task.spans.setdefault("save_wait", []).append(round((time.monotonic()-self.start_wait)*1000,3))
            return dict(status="saved" if self.save.kind=="local_file" else "app_reported",
                        evidence=self.save.kind, delivery="confirmed", mode="background", polls=self.polls)
        except Exception as exc:
            task.paused = True
            code = exc.code if isinstance(exc, TaskError) else "unavailable"
            self.done = True
            task.failures["save_unconfirmed"] += 1
            details = {}
            if isinstance(exc, TaskError):
                for key in ("editor_state","conflict_reason","stage"):
                    if key in exc.info:
                        details[key] = exc.info[key]
            raise TaskError("save_unconfirmed", "inspect the document before any further write",
                            delivery="acknowledged", editor_verified=True, cause=code,
                            recheck_before_retry=True, **details) from exc

    def run(self):
        self.dispatch()
        try:
            while True:
                result = self.poll()
                if result:
                    return result
                time.sleep(max(0, self.next_poll-time.monotonic()))
        except BaseException:
            self.win.task.paused = True
            raise
