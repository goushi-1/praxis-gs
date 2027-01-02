"""Task-scoped Windows automation. Read-only unless explicitly enabled."""
from __future__ import annotations

import ctypes as C
import hashlib
import json
import math
import os
import re
import threading
import time
from collections import Counter
from copy import deepcopy
from contextlib import contextmanager
from pathlib import Path
from secrets import token_hex
from weakref import WeakSet

import native_controls as nc
from background_controls import is_virtualized, omitted_children
from desktop_receipt import Receipt


RECOVERY = {
    "missing": "Refresh or explore more deeply. Check the window and parent.",
    "ambiguous": "Inspect the candidates. Add a parent, child, ID, state or bounds.",
    "unavailable": "Wait for a complete, visible, enabled item.",
    "unsupported": "Use a documented application adapter or a separately approved foreground action.",
    "policy_denied": "Stop. Do not change modes or retry to bypass a policy.",
    "window_changed": "Inspect the window and process again. Start a new task if identity changed.",
    "input_conflict": "Pause for the user. Inspect state and explicitly resume.",
    "permission": "Check the task scope and operating-system permissions.",
    "not_sent": "Correct the precondition before a new explicit request.",
    "unknown": "Inspect the application. Do not replay this action.",
    "verification_failed": "Check the actual value and saved state. Do not repeat the write.",
    "batch_paused": "Inspect the batch report and checkpoint before resuming the same plan.",
    "batch_limit": "Continue the same plan with its checkpoint before scheduling dependent work.",
    "save_unconfirmed": "Inspect the saved document and editor separately. Do not send the edit again.",
    "timeout": "Check the latest observation or increase the individual timeout.",
}



_WRITER = threading.Lock()


@contextmanager
def _exclusive():
    """Fail closed on re-entry or a competing task. No queued stale actions."""
    check(_WRITER.acquire(blocking=False), "another task is writing", "input_conflict",
          conflict_reason="writer_busy", stage="entry")
    handle = None
    owned = False
    try:
        if os.name == "nt":
            k = C.WinDLL("kernel32", winmode=0x800)
            k.CreateMutexW.argtypes = [C.c_void_p, C.c_int, C.c_wchar_p]
            k.CreateMutexW.restype = C.c_void_p
            k.WaitForSingleObject.argtypes = [C.c_void_p, C.c_uint32]
            k.WaitForSingleObject.restype = C.c_uint32
            k.ReleaseMutex.argtypes = k.CloseHandle.argtypes = [C.c_void_p]
            handle = k.CreateMutexW(None, False, r"Local\PraxisGS.DesktopTask.Writer.v1")
            check(handle, "cannot open the desktop writer mutex", "permission")
            result = k.WaitForSingleObject(handle, 0)
            owned = result in (0, 0x80)
            check(result == 0, "writer busy or abandoned, inspect current state", "input_conflict",
                  conflict_reason="writer_abandoned" if owned else "writer_busy", stage="entry")
        yield
    finally:
        try:
            if handle:
                if owned:
                    k.ReleaseMutex(handle)
                k.CloseHandle(handle)
        finally:
            _WRITER.release()


class TaskError(ValueError):
    def __init__(self, code, reason, **details):
        super().__init__(reason)
        self.code = code
        self.info = dict(code=code, reason=reason, recovery=RECOVERY[code], **details)
        self.info.setdefault("delivery", "not_sent")


def check(ok, reason, code="not_sent", **details):
    if not ok:
        raise TaskError(code, reason, **details)


def digest(data):
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _ms(start):
    return round((time.perf_counter()-start)*1000, 3)


def _timeout(ms):
    check(type(ms) is int and 1 <= ms <= 60000, "timeout must be 1..60000 ms")
    return ms


def _native_error(exc):
    if isinstance(exc, TaskError):
        return exc.code
    if isinstance(exc, nc.NativeFailure) and exc.disposition[0] in (2, 3, 4):
        return "unknown"
    if isinstance(exc, PermissionError):
        return "permission"
    if isinstance(exc, TimeoutError):
        return "timeout"
    message = str(exc).upper()
    for fragment, code in (("POLICY_DENIED", "policy_denied"), ("PERM_DENIED", "permission"),
                           ("PERMISSION", "permission"), ("ACCESS_DENIED", "permission"),
                           ("DELIVERY_UNCERTAIN", "unknown"), ("DELIVERY_UNKNOWN", "unknown"),
                           ("WINDOW_NOT_FOUND", "window_changed"), ("ELEMENT_NOT_FOUND", "missing"),
                           ("AMBIGUOUS", "ambiguous"), ("TIMEOUT", "timeout"),
                           ("STALE", "window_changed"), ("UNSUPPORTED", "unsupported"),
                           ("NOT_SUPPORTED", "unsupported")):
        if fragment in message:
            return code
    return "unavailable"


def _box(b):
    if isinstance(b, dict):
        b = [b.get(k) for k in ("x", "y", "width", "height")]
    if (not isinstance(b, (list, tuple)) or len(b) != 4
            or not all(type(v) in (int, float) and math.isfinite(v) for v in b) or min(b[2:]) <= 0):
        return None
    return tuple(b)


def _inside(box, area):
    if not area or not box:
        return False
    x, y, w, h = box
    a, b, u, v = area
    return a <= x and b <= y and x+w <= a+u and y+h <= b+v


def _protected(node):
    return bool(set(node.get("states", ())) & {"password", "protected", "sensitive"}
                or node.get("is_password") or node.get("role") in ("password", "password_field"))


def _node_id(node):
    return (node.get("native_id") or {}).get("value")


def _label(node):
    return "" if _protected(node) else node.get("name") or ""


def _ancestors(tree, path):
    return [tree[path[:i]] for i in range(len(path))]


FIELDS = ("role", "name", "id", "id_kind", "states", "actions", "bounds", "path", "group", "value",
          "visible", "focused", "selected", "expanded", "editable", "truncated",
          "description", "role_description", "subrole", "native_id", "ref_id", "automation_id",
          "available_actions", "window_id", "pid", "app", "parent_role", "parent_id", "group_id",
          "node_id", "observation")
OBSERVATION_FIELDS = frozenset(("ref_id", "observation"))
EXPECT_FIELDS = frozenset(FIELDS) - OBSERVATION_FIELDS
DEFAULT_FIELDS = ("role", "name", "id", "bounds", "path", "states", "actions")


class View:
    """One immutable-in-time observation. Its refs are never accepted as write arguments."""
    def __init__(self, snap, scope, depth, generation, root=None, *, live=None):
        self.scope, self.depth, self.generation, self.root = scope, depth, generation, root
        self.sid = snap["snapshot_id"]
        self.observation = token_hex(16)
        self._live = live
        self.complete = snap.get("complete") is True and not snap.get("truncated")
        self._nodes = {}
        self._projections = {}
        self._queries = {}
        self._index = {"id": {}, "role": {}}
        self.hits = self.visits = 0
        self._end = {}
        self._start = {}
        self._redacted = set()
        self.virtualized = False if snap.get("virtualized") is False else None

        def visit(node, path):
            self._start[path] = len(self._nodes)
            self._nodes[path] = node
            if _protected(node) or path and path[:-1] in self._redacted:
                self._redacted.add(path)
            if is_virtualized(node):
                self.virtualized = True
            for k, v in (("role", node.get("role")), ("id", _node_id(node))):
                if type(v) is str:
                    self._index[k].setdefault(v, []).append(path)
            for i, child in enumerate(node.get("children", ())):
                visit(child, path+(i,))
            self._end[path] = len(self._nodes)

        if is_virtualized(snap):
            self.virtualized = True
        visit(deepcopy(snap["tree"]), ())
        self._limited = self.virtualized is True
        self._paths = list(self._nodes)
        self.partial = not self.complete or any(map(omitted_children, self._nodes.values()))

    def _current(self):
        return self._live is None or self._live(self.observation)

    def _values(self, path, fields=FIELDS):
        row = self._project(path)
        data = {k: row[k].copy() if isinstance(row[k], (dict, list)) else row[k] for k in fields}
        if path in self._redacted:
            for k in ("id", "id_kind"):
                if k in data:
                    data[k] = None
        if "ref_id" in fields and not self._current():
            data["ref_id"] = None
        return data

    def _project(self, path):
        if path not in self._projections:
            self._projections[path] = self._describe(path)
        return self._projections[path]

    def _describe(self, path):
        n = self._nodes[path]
        parents = _ancestors(self._nodes, path)
        states = n.get("states") or []
        actions = n.get("available_actions") or []
        hidden = any({"hidden", "offscreen"}.intersection(q.get("states", [])) for q in [*parents, n])
        secret = path in self._redacted
        labels = ["" if path[:i] in self._redacted else _label(p) for i, p in enumerate(parents)]
        groups = [i for i,p in enumerate(parents) if p.get("role") in {"group", "grouping", "region"}]
        native = None if secret else n.get("native_id")
        if native:
            native = {k: native.get(k) for k in ("kind", "value") if type(native.get(k)) is str} or None
        aid = None if secret else n.get("automation_id")
        if native and native.get("kind") == "automation_id":
            aid = native.get("value") if aid in (None, native.get("value")) else None
        ref = n.get("ref_id")
        if secret or not self._qualified(ref):
            ref = None

        def text(key):
            return n[key] if not secret and type(n.get(key)) is str else None

        return dict(role=n.get("role"), name="" if secret else _label(n), id=_node_id(n),
                    id_kind=(n.get("native_id") or {}).get("kind"), states=list(states), actions=list(actions),
                    bounds=_box(n.get("bounds")), path=labels,
                    group=next((labels[i] for i in reversed(groups) if labels[i]), None),
                    description=text("description"), role_description=text("role_description"),
                    subrole=text("subrole"), native_id=native, ref_id=ref, observation=self.observation,
                    automation_id=aid if type(aid) is str else None,
                    available_actions=list(actions) if not secret and "available_actions" in n else None,
                    window_id=self.scope[0], app=self.scope[1] if len(self.scope)>1 else None,
                    pid=self.scope[2] if len(self.scope)>2 else None,
                    parent_role=parents[-1].get("role") if parents else None,
                    parent_id=_node_id(parents[-1]) if parents and not secret else None,
                    group_id=_node_id(parents[groups[-1]]) if groups and not secret else None,
                    node_id=next((_node_id(p) for p in reversed(parents)
                                  if p.get("role") == "node"), None) if not secret else None,
                    value=None if secret else n.get("value"), visible=not hidden,
                    focused="focused" in states, selected="selected" in states, expanded="expanded" in states,
                    editable=not secret and not {"disabled", "readonly", "read_only"}.intersection(states)
                    and ("SetValue" in actions or "editable" in states),
                    truncated=omitted_children(n))

    def _match(self, path, q):
        self.visits += 1
        v = self._project(path)
        for key, want in q.items():
            if key in ("parent", "within", "has"):
                if key == "has":
                    paths = self._paths[self._start[path]+1:self._end[path]]
                elif key == "within":
                    paths = [path[:i] for i in range(len(path))]
                else:
                    paths = [path[:-1]] if path else []
                if not any(self._match(p, want) for p in paths):
                    return False
            elif key in ("states", "actions", "available_actions"):
                if v[key] is None or not set(want).issubset(v[key]):
                    return False
            elif key == "region":
                if not _inside(v["bounds"], _box(want)):
                    return False
            elif key == "relative":
                if not path or not v["bounds"]:
                    return False
                parent = _box(self._nodes[path[:-1]].get("bounds"))
                if not parent:
                    return False
                x, y, w, h = parent
                a, b, u, t = want
                if not _inside(v["bounds"], (x+a*w, y+b*h, u*w, t*h)):
                    return False
            elif key=="bounds":
                if v[key] != _box(want):
                    return False
            elif v[key] != want:
                return False
        return True

    @staticmethod
    def _validate(q, depth=0, *, snapshot=False):
        check(type(q) is dict and depth <= 6, "bad selector or excessive nesting")
        if OBSERVATION_FIELDS.intersection(q):
            check(snapshot and q.get("observation"), "references belong to one observation", "window_changed")
        for k, v in q.items():
            check(k in (*FIELDS, "within", "parent", "has", "region", "relative"), "unknown selector field")
            if k in ("parent", "within", "has"):
                View._validate(v, depth+1, snapshot=snapshot)
            elif k in ("states", "actions", "available_actions", "path"):
                check(type(v) is list and all(type(z) is str for z in v), "expected a list of strings")
            elif k == "pid":
                check(type(v) is int and v > 0, "expected a PID")
            elif k == "native_id":
                check(type(v) is dict and set(v) == {"kind","value"} and
                      all(type(x) is str for x in v.values()), "expected native ID kind and value")
            elif k in ("region", "relative", "bounds"):
                check(_box(v) is not None, "invalid rectangle")
                if k == "relative":
                    check(_inside(_box(v), (0, 0, 1, 1)), "relative bounds exceed parent")
            elif k in ("visible", "focused", "selected", "expanded", "editable", "truncated"):
                check(type(v) is bool, "expected a boolean")
            else:
                check(type(v) is str, "expected an exact string")

    def _find(self, q):
        self._validate(q, snapshot=True)
        self._check_refs(q)
        key = digest(q)
        if key in self._queries:
            self.hits += 1
            return self._queries[key]
        candidates = min((index.get(q[k], ()) for k, index in self._index.items() if k in q),
                         key=len, default=self._paths)
        result = tuple(p for p in candidates if self._match(p, q))
        if len(self._queries) >= 128:
            self._queries.pop(next(iter(self._queries)))
        self._queries[key] = result
        return result

    def cache_info(self):
        return dict(hits=self.hits, visits=self.visits, entries=len(self._queries),
                    nodes=len(self._nodes), generation=self.generation)

    def query(self, where, *, fields=DEFAULT_FIELDS, limit=12):
        """Preserve the compact, single-page response. Use page() to continue."""
        result = self.page(where, fields=fields, limit=limit)
        for key in ("observation", "next_cursor", "virtualized"):
            result.pop(key)
        return result

    def page(self, where, *, fields=DEFAULT_FIELDS, limit=12, cursor=None):
        """A cursor only continues this filter and projection in this observation."""
        check(type(limit) is int and 1 <= limit <= 200 and type(fields) in (list, tuple)
              and fields and set(fields) <= set(FIELDS), "bad output projection")
        paths = self._find(where)
        key = digest([self.observation, self.sid, self.generation, self.root, where, fields])
        start = 0
        if cursor is not None:
            check(type(cursor) is str and re.fullmatch(r"[1-9][0-9]{0,9}:[0-9a-f]{64}", cursor)
                  and self._current(), "stale page, restart the observation", "window_changed")
            offset, tag = cursor.split(":")
            start = int(offset)
            check(start < len(paths) and tag == digest([key, start]),
                  "observation or query changed", "window_changed")
        end = min(start+limit, len(paths))
        items = [self._values(p, fields) for p in paths[start:end]]
        differences = set()
        if len(paths) > 1 and start == 0:
            first = self._project(paths[0])
            for p in paths[1:]:
                row = self._project(p)
                differences.update(k for k in fields if row[k] != first[k])
        return dict(count=len(paths), items=items, differences=sorted(differences) if not start else None,
                    partial=self.partial, clipped=end < len(paths), depth=self.depth,
                    observation=self.observation, virtualized=self.virtualized,
                    next_cursor=f"{end}:{digest([key, end])}" if end < len(paths) else None,
                    status="missing" if not paths else "ambiguous" if len(paths)>1 else "candidate")

    def iter_query(self, where, *, fields=DEFAULT_FIELDS):
        """Visit the exposed nodes once without allocating a complete result projection."""
        check(type(fields) in (list, tuple) and fields and set(fields) <= set(FIELDS), "bad projection")
        fields = tuple(fields)
        for path in self._find(where):
            check(self._current(), "stale iterator, restart the observation", "window_changed")
            yield self._values(path, fields)

    def _one(self, where, *, full=False):
        check(where, "empty action selector")
        paths = self._find(where)
        if len(paths) != 1:
            raise TaskError("ambiguous" if paths else "missing", "expected one match",
                            candidates=self.query(where, limit=5))
        check(not full or not self.partial, "incomplete observation", "unavailable")
        return paths[0]

    def one(self, where):
        return self._values(self._one(where))

    def _require_global(self):
        check(not self._limited, "visible rows cannot establish a unique target", "unavailable",
              evidence="virtualized")

    def _qualified(self, ref):
        return (type(ref) is str and re.fullmatch(r"s[a-z0-9]+", self.sid) and
                re.fullmatch(rf"@{self.sid}:e[0-9]+", ref))

    def _check_refs(self, q):
        if "observation" in q:
            check(q["observation"] == self.observation and self._current(),
                  "refresh the observation", "window_changed")
        for k in ("parent", "within", "has"):
            if k in q:
                self._check_refs(q[k])

    def _ref(self, path):
        check(self._current(), "expired reference", "window_changed")
        ref = self._nodes[path].get("ref_id", "")
        check(self._qualified(ref), "no qualified reference for this node", "unavailable")
        return ref

    def diff(self, newer, where, *, fields=("name", "states", "bounds", "description"), limit=24):
        check(self.scope == newer.scope and self.root == newer.root and self.depth == newer.depth,
              "compare the same scope and depth", "window_changed")
        check(set(fields) <= set(FIELDS) and type(limit) is int and 1 <= limit <= 200, "bad projection")

        def indexed(view):
            matches = view._find(where)
            freq = Counter((v["id"], v["id_kind"], v["role"]) for v in map(view._project, matches))
            result = {}
            for p in matches:
                v = view._project(p)
                k = (None, None, v["role"]) if p in view._redacted else (v["id"], v["id_kind"], v["role"])
                key = ("id", *k) if k[0] and freq[k] == 1 else ("position", *p)
                result[key] = view._values(p, fields)
            return result
        a, b = indexed(self), indexed(newer)
        changes = [dict(key=k, basis="tree_position" if k[0]=="position" else "local_id",
                        before=a.get(k), after=b.get(k)) for k in dict.fromkeys([*a, *b])
                   if a.get(k) != b.get(k)]
        return dict(count=len(changes), items=changes[:limit], partial=self.partial or newer.partial,
                    clipped=len(changes)>limit, virtualized=[self.virtualized, newer.virtualized])


class _LastInput(C.Structure):
    _fields_ = [("size", C.c_uint32), ("tick", C.c_uint32)]


class _Action(C.Structure):
    # ABI 7. Ref commands use the first 48 bytes. Drag stays on the bound canvas API.
    _fields_ = [("kind", C.c_int32), ("text", C.c_char_p),
                ("direction", C.c_int32), ("amount", C.c_uint32),
                ("key", C.c_char_p), ("modifiers", C.POINTER(C.c_int32)),
                ("count", C.c_uint32), ("drag", C.c_double*6)]


KINDS = {"click": 0, "double_click": 1, "right_click": 2, "set_value": 4, "focus": 5,
         "expand": 6, "collapse": 7, "select": 8, "check": 10, "uncheck": 11,
         "scroll": 12, "scroll_to": 13, "key": 14}
FOREGROUND = {"double_click", "focus", "key", "right_click", "scroll", "click", "select", "expand", "collapse", "set_value"}
BLOCKED = {"disabled", "hidden", "offscreen", "password", "protected"}
MODS = ("meta", "ctrl", "alt", "shift")


def _conflict(reason, stage):
    # The last-input tick is not an attribution mechanism. No event is exempt.
    return TaskError("input_conflict", "foreground or input changed",
                     conflict_reason=reason, stage=stage)


POINTER_ACTIONS = frozenset(("click", "double_click", "right_click", "scroll"))


def _require_hit(mode, verb):
    if mode == "foreground" and verb in POINTER_ACTIONS:
        # The reference backend cannot prove an unobstructed physical hit.
        raise TaskError("unavailable","physical hit not verified", evidence="physical_hit_unverified")


def _make_action(verb, value):
    check(verb in KINDS, "unsupported verb", "unsupported")
    a = _Action(kind=KINDS[verb])
    if verb in ("set_value", "select"):
        check(isinstance(value, str) and "\0" not in value and len(value.encode()) <= 65535, "invalid text")
        a.text = value.encode()
    elif verb == "scroll":
        check(isinstance(value, (list, tuple)) and len(value)==2 and value[0] in ("up","down","left","right")
              and type(value[1]) is int and 1 <= value[1] <= 100, "use a direction and amount")
        a.direction = ("up", "down", "left", "right").index(value[0])
        a.amount = value[1]
    elif verb == "key":
        check(type(value) is str, "use a single key combination")
        *mods, key = value.lower().split("+")
        check(len(mods)==len(set(mods)) and set(mods) <= {"ctrl","shift","alt"}
              and re.fullmatch(r"[a-z0-9]|enter|escape|space|tab|up|down|left|right|home|end|f2", key)
              and not ("alt" in mods and key in {"tab","escape","space"}), "invalid application key")
        a.key = key.encode()
        a.modifiers = (C.c_int32*len(mods))(*(MODS.index(m) for m in mods))
        a.count = len(mods)
    else:
        check(value is None, "unexpected value")
    return a


def _creation_stamp(token):
    match = type(token) is str and re.fullmatch(r"windows-proc-v1:([0-9]{1,13}):([0-9]{1,7})", token)
    if match:
        stamp = int(match[1])*10000000 + int(match[2])
        if 0 < stamp <= 0xffffffffffffffff:
            return stamp
    return None


def _process_signaled(pid, handle):
    """Rare ambiguous exit code. Require a waitable handle to the very same object."""
    kernel = C.WinDLL("kernel32", winmode=0x800, use_last_error=True)
    base = C.WinDLL("kernelbase", winmode=0x800, use_last_error=True)
    pointer, u32 = C.c_void_p, C.c_uint32
    kernel.OpenProcess.argtypes = [u32, C.c_int, u32]
    kernel.OpenProcess.restype = pointer
    kernel.CloseHandle.argtypes = [pointer]
    check(hasattr(base, "CompareObjectHandles"), "process comparison unavailable", "unavailable")
    base.CompareObjectHandles.argtypes = [pointer, pointer]
    kernel.WaitForSingleObject.argtypes = [pointer, u32]
    kernel.WaitForSingleObject.restype = u32
    signal = kernel.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE only
    check(signal, "cannot verify process termination", "permission")
    try:
        check(base.CompareObjectHandles(handle, signal), "inconclusive process identity", "unavailable")
        state = kernel.WaitForSingleObject(signal, 0)
        check(state in (0, 258), "cannot read process signal", "unavailable")
        return state == 0
    finally:
        kernel.CloseHandle(signal)


def _process_exited(query, pid, handle, exit_time):
    """An unexited process's exit-time field is undefined. Do not trust it alone."""
    check(callable(query), "process status unavailable", "unavailable")
    code = C.c_uint32(259)
    check(query(handle, C.byref(code)), "cannot read process status", "permission")
    if code.value != 259:
        return True
    # STILL_ACTIVE can also be an application's actual exit code. A possible
    # exit time warrants a zero-time wait, never retirement on its own.
    return bool(exit_time) and _process_signaled(pid, handle)


class _IdentityFailure(TaskError):
    """Keep positive native evidence private even if a later query fails."""
    def __init__(self, error, thread, stamp, replaced, exited=False):
        code = "window_changed" if replaced else _native_error(error)
        reason = error.info["reason"] if isinstance(error, TaskError) else "cannot verify window owner"
        super().__init__(code, reason)
        self.replaced = replaced
        self.exited = exited
        self.thread = thread
        self.stamp = stamp

    def contradicts(self, bound):
        return (self.replaced or (self.thread is not None and self.thread != bound[4])
                or (self.stamp is not None and self.stamp != bound[3]))


class Windows:
    local_fields = True
    direct_fields = True

    def __enter__(self):
        self.native = nc.NativeControls().__enter__()
        try:
            lib = self.native._lib
            p, u = C.c_void_p, C.c_uint32
            check(C.sizeof(_Action)==96, "ABI mismatch", "unsupported")
            self.observe = nc._bind(lib, "gs_inspect_window_v1", C.c_int, p, u, C.c_uint8, C.c_char_p, u, C.POINTER(p))
            self.action = nc._bind(lib, "execute_by_ref_timeout", C.c_int, p, C.c_char_p, C.POINTER(_Action),
                                   C.c_int, C.c_int64, C.POINTER(p))
            self.user = C.WinDLL("user32", winmode=0x800)
            self.user.GetForegroundWindow.restype = p
            self.user.SetForegroundWindow.argtypes = [p]
            self.user.GetWindowTextW.argtypes = [p, C.c_wchar_p, C.c_int]
            self.user.GetLastInputInfo.argtypes = [C.POINTER(_LastInput)]
            self.kernel = k = C.WinDLL("kernel32", winmode=0x800)
            k.OpenProcess.argtypes = [u, C.c_int, u]
            k.OpenProcess.restype = p
            k.GetExitCodeProcess.argtypes = [p, C.POINTER(u)]
            k.GetProcessTimes.argtypes = [p] + [C.POINTER(C.c_uint64)]*4
            k.CloseHandle.argtypes = [p]
            k.QueryFullProcessImageNameW.argtypes = [p, u, C.c_wchar_p, C.POINTER(u)]
            return self
        except BaseException:
            self.native.__exit__(None, None, None)
            raise

    def __exit__(self, *args):
        self.native.__exit__(*args)

    def identity(self, window, app, pid):
        self.native._ready()
        thread = stamp = None
        replaced = exited = False
        try:
            hwnd, thread = nc._check_owner(window, pid, with_thread=True)
            handle = self.kernel.OpenProcess(0x1000, 0, pid)
            check(handle, "cannot inspect process", "permission")
            try:
                buf = C.create_unicode_buffer(32768)
                size = C.c_uint32(len(buf))
                check(self.kernel.QueryFullProcessImageNameW(handle, 0, buf, C.byref(size)),
                      "cannot verify executable", "permission")
                image = Path(buf.value).name
                check(image, "missing executable name", "unavailable")
                replaced = image.casefold() != app.casefold()
                check(not replaced, "executable changed", "window_changed")
                times = [C.c_uint64() for _ in range(4)]
                check(self.kernel.GetProcessTimes(handle, *(C.byref(t) for t in times)),
                      "cannot verify process instance", "permission")
                stamp = times[0].value or None
                exited = _process_exited(self.kernel.GetExitCodeProcess, pid, handle, times[1].value)
                check(not exited, "process exited", "window_changed")
                check(stamp, "missing process instance", "unavailable")
                _, after = nc._check_owner(window, pid, with_thread=True)
                replaced = after != thread
                check(not replaced, "window thread or process changed", "window_changed")
                return (window, app, pid, stamp, thread)
            finally:
                self.kernel.CloseHandle(handle)
        except (OSError, ValueError) as exc:
            # Permission, an empty result, or an arbitrary window_changed
            # exception is not by itself proof that this handle was reused.
            replaced = replaced or isinstance(exc, nc._OwnerMismatch)
            raise _IdentityFailure(exc, thread, stamp, replaced or exited, exited) from exc

    def front(self):
        return self.user.GetForegroundWindow()

    def target_thread(self, hwnd):
        return nc._owner_query()(hwnd, None)

    def window_title(self, hwnd):
        # Phase callbacks cannot re-enter the borrowed adapter.
        buf = C.create_unicode_buffer(32768)
        n = self.user.GetWindowTextW(hwnd, buf, len(buf))
        check(0 < n < len(buf)-1, "cannot confirm bound document title", "unavailable")
        return buf.value

    def input_tick(self):
        tick = _LastInput(C.sizeof(_LastInput), 0)
        check(self.user.GetLastInputInfo(C.byref(tick)), "cannot monitor input", "permission")
        return tick.tick

    def activate(self, hwnd):
        return bool(self.user.SetForegroundWindow(hwnd))

    def snapshot(self, hwnd, depth, root, ms):
        return self.native._read("snapshot", self.observe, hwnd, depth, root.encode() if root else None, ms)

    def series(self, scope, mode, payload, pulse=None):
        self.native._ready()
        gate_type = C.CFUNCTYPE(C.c_uint32, C.c_uint32, C.c_uint32)
        fn = nc._bind(self.native._lib, "gs_series_v1", C.c_int, C.c_void_p, C.c_uint32,
                      C.c_uint32, C.c_char_p, C.c_uint32, C.c_char_p, C.c_void_p,
                      C.POINTER(C.c_void_p))
        gate = gate_type(pulse) if pulse else None
        raw = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        check(len(raw) <= 262144, "series payload too large")
        return self.native._read("gs_series", fn, int(scope[0][2:]), scope[2],
                                 scope[1].encode(), mode, raw, gate)

    def send(self, scope, ref, a, headed):
        hwnd = int(scope[0][2:])
        if not headed and a.kind in (0,10,11):
            return self.native._read("execute_by_ref", self.native._control, ref.encode(),
                                     C.cast(C.byref(a), C.POINTER(nc._Action)), hwnd, scope[2])
        # Use upstream's strict qualified-ref re-resolution. Never fall back on error.
        return self.native._read("execute_by_ref", self.action, ref.encode(), C.byref(a), (2 if a.kind in (0,1,2,12,14) else 1) if headed else 0, 0)


class _ObservedAdapter:
    """Give injected providers the same window-list boundary as NativeControls."""
    def __init__(self, task, native):
        self._task = task
        self._native = native

    def __getattr__(self, name):
        return getattr(self._native, name)

    def _surfaces(self, pid):
        self._task.ready()
        items = self._native._surfaces(pid)
        self._task._note_surfaces(pid, items)
        return items

    def windows(self, *args, **kwargs):
        self._task.ready()
        rows = self._native.windows(*args, **kwargs)
        # Match NativeControls._list: consume the complete response before
        # callers narrow their view, including a previously bound method.
        for row in rows:
            self._task._listed_owner(row)
        self._task._note_windows((row["window_id"], row["pid"]) for row in rows)
        return rows


class DesktopTask:
    """Own one native adapter for a single task. All operation modes are explicit."""
    def __init__(self, *, write=False, backend=None, startup_ms=None):
        check(type(write) is bool, "write must be boolean")
        self.write = write
        self.backend = backend if backend is not None else Windows()
        self.open = False
        self.spans = {}
        if startup_ms is not None:
            check(type(startup_ms) in (float,int) and math.isfinite(startup_ms) and startup_ms>=0, "bad startup time")
            self.spans["startup"] = [startup_ms]
        self.counts = Counter()
        self.failures = Counter()
        self.instances = {}
        self._retired = set()
        self._listed = {}
        self._inventory_classes = {}
        self._restore_records = {}
        self._document_tracks = WeakSet()
        self._windows = {}
        self._pixel_frames = []
        self._observations = {}
        self._observation_contexts = {}
        self._observed_titles = {}
        self._virtualized = set()
        self._pending_recovery = None
        self._pending_steps = None
        self.grants = set()
        self._foreground_limits = {}
        self._pointer_pending = False
        self._last_launch = None
        self._launch_pending = False
        self._placement_pending = False
        self._paused = False
        self._unconfirmed_dispatch = False
        self._receipt_scope = token_hex(16)
        self._action_number = 0
        self._last_receipt = None
        self._interruption = None
        self._guarded = None

    def _invalidate_observations(self, hwnd=None):
        """Expire live views in place, including every depth/title alias."""
        # Existing View objects close over this dictionary. Replacing it would
        # leave their cursors and references usable after a handoff.
        if hwnd is None:
            self._observations.clear()
            self._observation_contexts.clear()
        else:
            self._observations.pop(hwnd, None)
            self._observation_contexts.pop(hwnd, None)
        for win in self._windows.values():
            if hwnd is None or win.hwnd == hwnd:
                win.latest = None
                win._subroots.clear()
                win._editor_sample = None
                win._coverage_context = None

    @property
    def paused(self):
        return self._paused

    @paused.setter
    def paused(self, value):
        if not value:
            check(not self._needs_reconciliation(), "explicit reconciliation required", "permission")
            self._interruption = None
        self._paused = value
        if value:
            # The user may have visited any task window. Invalidate at the
            # pause boundary, not on resume: a later inspection may be valid.
            # Never discard identity, virtualization warnings or delivery state.
            self._invalidate_observations()

    @contextmanager
    def timed(self, stage):
        start = time.perf_counter()
        try:
            yield
        finally:
            self.spans.setdefault(stage, []).append(_ms(start))

    def __enter__(self):
        check(not self.open and not hasattr(self,"started"), "start a new task")
        self.started = time.perf_counter()
        self.owner = threading.current_thread()
        with self.timed("dll_init"):
            self.backend.__enter__()
        try:
            native = getattr(self.backend, "native", None)
            if isinstance(native, nc.NativeControls):
                # Keep the actual adapter and its ABI. Even a previously bound
                # windows() method must consult the task's *current* tickets.
                native._window_observers.add(self._note_windows)
                self._adapter = native
            else:
                self._adapter = _ObservedAdapter(self, native)
        except BaseException as exc:
            self.backend.__exit__(type(exc), exc, exc.__traceback__)
            raise
        self.open = True
        # A preview can bypass task.native and a bound method may predate
        # attachment. Install the check on this adapter for the task lifetime.
        self._control_adapter = None
        try:
            native = getattr(self.backend, "native", None)
            if isinstance(native, nc.NativeControls):
                check(native._task_owner is None, "adapter already belongs to a task", "permission")
                native._task_owner = self
                self._control_adapter = native
        except BaseException as exc:
            self.__exit__(type(exc), exc, exc.__traceback__)
            raise
        return self

    def __exit__(self, *args):
        self.open = False
        if self._control_adapter is not None:
            self._control_adapter._task_owner = None
            self._control_adapter = None
        self._interruption = None
        self._last_receipt = None
        self.grants.clear()
        self._foreground_limits.clear()
        self._document_tracks.clear()
        self._restore_records.clear()
        if isinstance(self._adapter, nc.NativeControls):
            self._adapter._window_observers.discard(self._note_windows)
        self._adapter = None
        self._last_launch = None
        self._invalidate_observations()
        self._windows.clear()
        try:
            self.backend.__exit__(*args)
        finally:
            self.elapsed = _ms(self.started)

    @property
    def native(self):
        """Use the same adapter for guarded raster operations and native controls."""
        self.ready()
        check(self.write and not self.paused, "raw adapter access requires a live write task", "permission")
        self._invalidate_observations()
        return self._adapter

    def ready(self):
        check(self.open and self.owner is threading.current_thread(), "use the live task on its owning thread")

    def metrics(self):
        def describe(v):
            a = sorted(v)
            n = len(a)
            return dict(n=n, total_ms=round(sum(a),3), p50_ms=round((a[n//2]+a[(n-1)//2])/2,3),
                        p95_ms=a[math.ceil(n*.95)-1])
        tries = self.counts["background"]
        return dict(task_ms=self.elapsed if hasattr(self, "elapsed") else _ms(self.started),
                    stages={k:describe(v) for k,v in self.spans.items()}, counts=dict(self.counts),
                    failures=dict(self.failures),
                    background_success=self.counts["background_verified"]/tries if tries else None)

    def inventory(self, app=None, *, pid=None, tray=None, titles=False, timeout_ms=5000):
        """Read current-session process and top-level evidence without changing any window."""
        from desktop_inventory import inventory
        self.ready()
        with self.timed("inventory"):
            try:
                return inventory(self, app, pid, tray, titles, timeout_ms)
            finally:
                # An inventory is not a UI observation. Revoke stale UI caches
                # on a handoff, never refresh them or lift an existing pause.
                for win in self._windows.values():
                    if win.hwnd in self._observations:
                        context = win._interaction_context()
                        if context is None or context != self._observation_contexts.get(win.hwnd):
                            self._invalidate_observations()
                            break

    def restore_minimized(self, record, *, mode="read", timeout_ms=3000):
        """Only re-open a verified iconic inventory item, without activating it."""
        from desktop_placement import restore_minimized
        return restore_minimized(self, record, mode, timeout_ms)

    def attach_running(self, executable, *, title, pid=None, process_instance=None,
                       window_id=None, timeout_ms=5000):
        """Locate an existing desktop instance. Never start, signal or activate it."""
        from desktop_lifecycle import attach_running
        return attach_running(self, executable, title, pid, process_instance, window_id, timeout_ms)

    def launch(self, executable, *, title, authorized=False, handoff=None, timeout_ms=5000):
        """One scoped request. A resident without a window needs its verified inventory record."""
        from desktop_lifecycle import launch
        return launch(self, executable, title, authorized, handoff, timeout_ms)

    def last_launch(self):
        """Detached observations, never executable arguments or document content."""
        self.ready()
        return deepcopy(self._last_launch)

    def windows(self, app):
        self.ready()
        with self.timed("lookup"):
            return self._window_rows(app)

    def _note_windows(self, pairs):
        """Give live document tickets coexisting HWNDs before selection narrows a list."""
        if not self._document_tracks:
            return
        # Keep strong references until every original has either consumed
        # this observation or conservatively excluded its unresolved rows.
        pending = {}
        for track in tuple(self._document_tracks):
            pending.setdefault(getattr(track, "scope", track), track)
        grouped, error = {}, None
        try:
            for wid, pid in pairs:
                grouped.setdefault(pid, set()).add(wid)
            # Probing twice for one original could straddle its destruction.
            for scope, track in tuple(pending.items()):
                if track.pid in grouped:
                    try:
                        track.observe(grouped[track.pid])
                    except Exception as exc:
                        # A local read failure has already recorded exclusions.
                        # Other originals can still collect independent evidence.
                        if error is None:
                            error = exc
                del pending[scope]
        except BaseException:
            # A caller may catch cancellation and keep using this task. Do
            # not start more OS probes or lose the remaining exclusion sets.
            for track in pending.values():
                if track.pid in grouped:
                    track.exclude_unverified(grouped[track.pid])
            raise
        if error is not None:
            raise error

    def _omitted_window(self, wid):
        """An iconic frame can still belong to the bound instance without a DLL row."""
        hwnd = int(wid[2:])
        bound = self.instances.get(wid)
        if not bound or hwnd not in self._inventory_classes or wid in self._retired:
            self._retire_window(hwnd)
            return
        from desktop_inventory import _exists, _provider, _read_owner
        self._invalidate_observations(hwnd)
        try:
            source = _provider(self)
            if not _exists(source, hwnd):
                self._retire_window(hwnd)
                return
            # Do not synthesize an accessible record. Recheck PID/TID, image,
            # creation, class and title even if a restore was already issued.
            with self._identity_check(hwnd):
                self._verified_scope(*bound[:3])
                self._read_title(hwnd)
                _, facts = _read_owner(self, source, hwnd, details=True)
            if facts["minimized"] is not True:
                self._retire_window(hwnd)
        except (OSError, TaskError, C.ArgumentError) as exc:
            self._restore_records.pop(wid, None)
            # Scope/class checks retire positive contradictions themselves.
            # A missing read cannot validate a restore or poison other rows.
            if _native_error(exc) not in ("window_changed", "permission", "unavailable"):
                raise

    def _window_rows(self, app, *, exact=False):
        # Include direct bindings that have never been through exact_windows().
        watched = set(self._listed.get(app.casefold(), ()))
        for receipt in (self._interruption, self._guarded):
            if receipt and receipt.identity[0][1].casefold() == app.casefold():
                watched.add(receipt.identity[0][0])
        try:
            rows = self._adapter.windows(app, exact=True) if exact else self._adapter.windows(app)
            listed = {r["window_id"] for r in rows}
            check(len(listed) == len(rows), "duplicate exact window", "ambiguous")
        except (ValueError, OSError):
            for wid in watched:
                self._invalidate_observations(int(wid[2:]))
            raise
        for wid in watched - listed:
            self._omitted_window(wid)
        for row in rows:
            self._listed_owner(row)
        return rows

    def _note_surfaces(self, pid, rows):
        """An HWND-backed process surface can contradict a document, never attach it."""
        # Match the process that produced the list and the actual window ID,
        # not the window object that requested it. Menu labels are not captions.
        if type(pid) is not int or pid <= 0:
            return
        for row in rows:
            if (type(row) is not dict or type(row.get("pid")) is not int or row["pid"] != pid
                    or row.get("kind") not in ("window", "focused", "sheet", "popover")):
                continue
            wid = row.get("surface_id")
            bound = self.instances.get(wid) if type(wid) is str else None
            if bound and bound[2] == pid and type(row.get("title")) is str:
                self._note_title(int(wid[2:]), row["title"])

    def _read_title(self, hwnd):
        title = self.backend.window_title(hwnd)
        self._note_title(hwnd, title)
        return title

    def _note_title(self, hwnd, observed):
        wid = f"w-{hwnd}"
        if wid in self._restore_records and observed != self._restore_records[wid]["title"]:
            self._restore_records.pop(wid)
        for receipt in (self._interruption, self._guarded):
            if (receipt and receipt.identity[0][0] == f"w-{hwnd}" and receipt.identity[1] is not None
                    and observed is not None and receipt.identity[1] != observed):
                self._retire_action(hwnd)
                break
        title = self._observed_titles.get(hwnd)
        if title is not None and observed != title:
            self._invalidate_observations(hwnd)

    def _note_fields(self, scope, fields):
        # A panel can observe the replacement and raise before the receipt
        # ever gets another sample. Revoke only the affected action, keeping
        # the window itself available for independent inspection.
        for receipt in (self._interruption, self._guarded):
            if receipt and receipt.field_replaced(scope, fields):
                receipt.retire()
                self._invalidate_observations(receipt.window.hwnd)

    def _retire_process(self, pid):
        """An observed process exit also invalidates other windows of that PID."""
        for wid, bound in self.instances.items():
            if bound[2] == pid:
                self._retire_window(int(wid[2:]))

    def _retire_window(self, hwnd):
        """Invalidate the handle, not the grants for other windows in this app."""
        wid = f"w-{hwnd}"
        self._retired.add(wid)
        self._restore_records.pop(wid, None)
        self.grants.difference_update(
            grant for grant in tuple(self.grants)
            if grant[0] == "window" and grant[1][0][0] == wid)
        self._retire_action(hwnd)

    def _listed_owner(self, row):
        """Consume a decoded row, before PID filters or any return to the caller."""
        wid = row["window_id"]
        bound = self.instances.get(wid)
        if not bound:
            return
        # Keep decoded physical bounds before filters or a later matching
        # list can hide a transient move. Ordinary projections omit this key.
        if "bounds" in row:
            for target, frames in self._pixel_frames:
                if wid == target:
                    frames.add(_box(row["bounds"]))
        # The ordinary and exact projections both contain the title.
        # A later return to this title cannot renew a document credential.
        self._note_title(int(wid[2:]), row.get("title"))
        pid = row.get("pid")
        if type(pid) is not int or not 0 < pid <= 0xffffffff:
            self._invalidate_observations(int(wid[2:]))
            return
        app = row.get("app")
        token = row.get("process_instance")
        stamp = _creation_stamp(token)
        if (pid != bound[2] or (type(app) is str and app and app.casefold() != bound[1].casefold())
                or (stamp is not None and stamp != bound[3])):
            self._owner_changed(int(wid[2:]))

    def _check_snapshot_owner(self, wid, owner):
        """Consider optional PID/TID only for the requested HWND, before any later sample."""
        bound = self.instances.get(wid)
        if bound is None or type(owner) is not dict or owner.get("id") != wid:
            return
        hwnd = int(wid[2:])
        if type(owner.get("title")) is str:
            self._note_title(hwnd, owner["title"])
        complete = True
        for key, expected in (("pid", bound[2]), ("thread_id", bound[4])):
            if key not in owner:
                continue
            actual = owner[key]
            if type(actual) is not int or not 0 < actual <= 0xffffffff:
                complete = False
            elif actual != expected:
                self._owner_changed(hwnd)
                raise TaskError("window_changed", "snapshot owner mismatch")
        if not complete:
            self._invalidate_observations(hwnd)
            raise TaskError("unavailable", "incomplete snapshot identity")

    def _control_owner(self, wid, pid, dispatch):
        """Consume the exact PID/TID sample used by the adapter. Never resample a failure."""
        self.ready()
        hwnd = int(wid[2:])
        bound = self.instances.get(wid)
        check(wid not in self._retired, "retired window", "window_changed")
        if bound:
            check(type(pid) is int and pid == bound[2], "wrong requested process", "window_changed")
        try:
            _, thread = nc._check_owner(wid, pid, with_thread=True)
        except nc._OwnerMismatch as exc:
            if bound:
                self._owner_changed(hwnd)
            raise TaskError("window_changed", "window process changed") from exc
        except (ValueError, OSError) as exc:
            self._invalidate_observations(hwnd)
            raise TaskError(_native_error(exc), "cannot verify control owner") from exc
        if bound and thread != bound[4]:
            self._owner_changed(hwnd)
            raise TaskError("window_changed", "window thread changed")
        # The HWND/PID/TID sample above is necessary even if the independent
        # check below succeeds. A frame class or process generation can also
        # change while *all three* numeric identifiers stay the same.
        if bound and (dispatch or hwnd in self._inventory_classes):
            with self._identity_check(hwnd):
                self._verified_scope(*bound[:3])
        if dispatch:
            check(self.write and not self.paused and not self._unconfirmed_dispatch
                  and not self.counts["save_pending"] and self._pending_recovery is None,
                  "task cannot dispatch", "permission")
        return hwnd

    def _owner_changed(self, hwnd):
        # Inventory-bound aliases must not be resurrected by the numeric ID.
        # A receipt alone still allows independent inspection after retirement.
        if hwnd in self._inventory_classes:
            self._retire_window(hwnd)
        else:
            self._retire_action(hwnd)

    def _retire_action(self, hwnd):
        """Revoke every alias of this HWND, including a dispatch still unwinding."""
        self._invalidate_observations(hwnd)
        for receipt in (self._interruption, self._guarded):
            if receipt and receipt.identity[0][0] == f"w-{hwnd}":
                receipt.retire()

    @contextmanager
    def _identity_check(self, hwnd):
        # Keep the failure scoped to the instance being checked. A different
        # row in a multi-window list can fail during an otherwise valid review.
        try:
            yield
        except (OSError, ValueError) as exc:
            if _native_error(exc) == "window_changed":
                self._retire_action(hwnd)
            else:
                self._invalidate_observations(hwnd)
            raise

    def displays(self):
        """One fresh DLL list, no screenshot and no raw adapter access."""
        self.ready()
        try:
            with self.timed("displays"):
                return self.backend.native.displays()
        except (ValueError, OSError) as exc:
            raise TaskError(_native_error(exc), "display enumeration failed") from exc

    def exact_windows(self, app):
        """Cross-check DLL process creation tokens with independent Win32 identities."""
        return self._exact_rows(app)

    def _verified_scope(self, wid, app, pid, *, mismatch="stale window or process"):
        """Recheck captured owner evidence on every alias, even without a caller-supplied class."""
        hwnd = int(wid[2:])
        check(wid not in self._retired, "window reappeared", "window_changed")
        tracked = hwnd in self._inventory_classes
        if tracked:
            from desktop_inventory import _read_owner, _provider
            try:
                _read_owner(self, _provider(self), hwnd, details=True)
            except OSError as exc:
                raise TaskError(_native_error(exc), "cannot verify window class") from exc
        bound = self.instances.get(wid)
        if tracked and bound:
            check(pid == bound[2] and app.casefold() == bound[1].casefold(),
                  "wrong requested application", "window_changed")
        try:
            scope = self.backend.identity(wid, app, pid)
        except _IdentityFailure as exc:
            if exc.exited:
                self._retire_process(pid)
            if tracked and bound and exc.contradicts(bound):
                self._retire_window(hwnd)
                if exc.code != "window_changed":
                    raise TaskError("window_changed", "owner changed before identity check completed") from exc
            raise
        if tracked and bound:
            check(type(scope) is tuple and len(scope) == 5 and scope[0] == wid
                  and type(scope[1]) is str and scope[1].strip()
                  and all(type(x) is int and 0 < x <= limit
                          for x, limit in zip(scope[2:], (0xffffffff, 0xffffffffffffffff, 0xffffffff))),
                  "missing window owner evidence", "unavailable")
            if scope[2:] != bound[2:] or scope[1].casefold() != bound[1].casefold():
                self._retire_window(hwnd)
                raise TaskError("window_changed", mismatch)
        check(scope[-1] and (not bound or bound == scope), mismatch, "window_changed")
        return scope

    def _exact_rows(self, app, selected=None):
        self.ready()
        try:
            with self.timed("lookup"):
                rows = self._window_rows(app, exact=True)
                # Only a previously cross-checked inventory identity can
                # narrow the second pass. Ordinary exact lists retain their
                # full-scope checks, including during receipt reconciliation.
                if (type(selected) is str and selected in self.instances
                        and int(selected[2:]) in self._inventory_classes):
                    rows = [row for row in rows if row["window_id"] == selected]
                seen = {}
                for row in rows:
                    wid = row["window_id"]
                    with self._identity_check(int(wid[2:])):
                        scope = self._verified_scope(wid, row["app"], row["pid"])
                        stamp = _creation_stamp(row.get("process_instance"))
                        check(stamp is not None, "incomplete process identity", "unavailable")
                        check(stamp == scope[3], "stale window or process", "window_changed")
                    row["thread_id"] = scope[-1]
                    seen[wid] = scope
                # Keep watching omitted iconic HWNDs for real disappearance.
                tracked = self._listed.setdefault(app.casefold(), set())
                tracked.difference_update(self._retired)
                tracked.update(seen)
                self.instances.update(seen)
                return rows
        except (ValueError, OSError) as exc:
            if isinstance(exc, TaskError):
                raise
            raise TaskError(_native_error(exc), "exact window enumeration failed") from exc

    def attach_exact(self, record, *, depth=16):
        """Re-enumerate the chosen instance. Metadata is evidence, never a writable handle."""
        self.ready()
        check(type(record) is dict and type(record.get("app")) is str, "expected an exact window record")
        check("restore_id" not in record, "restore-only record", "window_changed")
        rows = self._exact_rows(record["app"], record.get("window_id"))
        return self._bind_exact(record, rows, depth)

    def _bind_exact(self, record, rows, depth):
        """Compare a fresh exact list or inventory selection with the original instance."""
        check("restore_id" not in record, "restore-only record", "window_changed")
        keys = ("window_id", "app", "pid", "thread_id", "process_instance", "title")
        matches = [r for r in rows if all(r[k] == record.get(k) for k in keys)]
        check(len(matches)==1, "exact window changed", "window_changed")
        row, = matches
        check(row["accessible"], "no accessibility evidence", "unavailable")
        if "inventory_class" in record:
            from desktop_inventory import require_candidate
            require_candidate(self, row, record["inventory_class"])
        win = self.window(row["window_id"], row["app"], row["pid"], title=row["title"], depth=depth)
        win._exact = True
        return win

    def window(self, window, app, pid, *, depth=16, title=None):
        self.ready()
        check(type(window) is str and re.fullmatch(r"w-[1-9][0-9]*",window)
              and type(pid) is int and pid>0 and type(app) is str and re.fullmatch(r"[^/\\\x00]+\.exe",app,re.I)
              and type(depth) is int and 1<=depth<=64, "need a window ID, EXE, PID and depth")
        check(title is None or type(title) is str, "invalid document title")
        with self._identity_check(int(window[2:])):
            scope = self._verified_scope(window, app, pid)
            check(window not in self._retired and self.instances.setdefault(window,scope)==scope,
                  "window identity changed","window_changed")
        self._note_windows(((window, pid),))
        key = (scope, depth, title)
        if key not in self._windows:
            self._windows[key] = Window(self,scope,depth,title)
        return self._windows[key]

    def queue(self):
        from desktop_queue import Queue
        self.ready()
        return Queue(self)

    def wait_window(self, app, *, pid, title=None, timeout_ms=5000):
        end = time.monotonic()+_timeout(timeout_ms)/1000
        while True:
            rows = [w for w in self.windows(app) if w["pid"]==pid and (title is None or w["title"]==title)]
            check(len(rows)<=1, "specify the intended window", "ambiguous")
            if rows:
                return self.window(rows[0]["window_id"],rows[0]["app"],pid,title=title)
            _backoff(end, .04, "window did not appear")

    def allow_foreground(self, window, *, actions, scope="window", authorized=False):
        self.ready()
        check(self.write and authorized is True and window.task is self and scope in ("window","app","task")
              and isinstance(actions,(list,tuple,set)) and actions
              and set(actions)<=FOREGROUND|{"activate", "maximize", "hover", "mouse_move"}, "explicit foreground grant required", "permission")
        window.verify()
        for a in actions:
            grant = (scope, window.grant_key(scope), a)
            self.grants.add(grant)
            allowed = self._foreground_limits.get((window.scope[1].casefold(), grant))
            if allowed is not None:
                allowed.add(window.grant_key("window"))

    def _limit_foreground(self, app, keep):
        """Scope old grants to surviving siblings. Other applications are unaffected."""
        for grant in self.grants:
            key = (app.casefold(), grant)
            self._foreground_limits.setdefault(key, set(keep)).intersection_update(keep)

    def _pending_info(self):
        if self._pending_recovery is None:
            return {}
        return dict(previous_delivery="unknown", request_delivery="not_sent", recheck_before_retry=True)

    def _needs_reconciliation(self):
        if self._pointer_pending:
            return True
        active = self._interruption
        return (self._launch_pending or self._placement_pending
                or (active is not None and active.started and active.goal is not None))

    def last_receipt(self):
        """Detached at the return of the last non-read perform, not an ongoing authorization."""
        self.ready()
        return deepcopy(self._last_receipt)

    def inspect_interruption(self):
        """A detached summary, without reading a window or invoking callbacks."""
        self.ready()
        return self._interruption.report() if self._interruption else None

    def _interrupted_action(self, action_id):
        self.ready()
        active = self._interruption
        check(active and type(action_id) is str and action_id==active.action_id,
              "require the current interrupted action in this task", "permission")
        return active

    def reconcile(self, action_id, *, timeout_ms=3000):
        """Re-observe a declared effect without resuming or repeating the action."""
        return self._interrupted_action(action_id).reconcile(timeout_ms, resume=False)

    def resume_verified(self, action_id, *, inspected=False, control_returned=False, timeout_ms=3000):
        """Require a fresh independent observation *and* the operator's explicit hand-back."""
        active = self._interrupted_action(action_id)
        check(inspected is True and control_returned is True,
              "confirm independent inspection and return of control", "permission")
        return active.reconcile(timeout_ms, resume=True)

    def resume(self, *, inspected=False):
        self.ready()
        check(inspected is True, "confirm independent inspection", "permission")
        if self._pending_recovery is not None or self._needs_reconciliation():
            # Journal postconditions and declared action effects have their own barriers.
            return
        # Only post-pause observations can still be live. A local read cannot
        # reinstate an earlier token or prove that a record is still visible.
        self.paused = False
        self._unconfirmed_dispatch = False
        for win in self._windows.values():
            win._editor_sample = None


def _backoff(end, seconds, message):
    remaining = end-time.monotonic()
    check(remaining>0, message, "timeout")
    time.sleep(min(remaining,seconds))


class Window:
    def __init__(self, task, scope, depth, title):
        self.title = title
        self._exact = False
        self.task, self.scope, self.depth = task, scope, depth
        self.hwnd = int(scope[0][2:])
        self.backend = task.backend
        self.generation = 0
        self.latest = None
        self._subroots = {}
        self._editor_sample = None
        self._coverage_context = None

    def placement(self, *, timeout_ms=3000):
        """Query the current physical outer frame of an inventory-bound main window."""
        from desktop_placement import placement
        return placement(self, None, "read", None, None, None, None, timeout_ms)

    def window_op(self, operation, *, mode="read", x=None, y=None, width=None, height=None, timeout_ms=3000):
        """Preview or apply a guarded frame or window state change."""
        from desktop_placement import placement
        check(operation is not None, "missing window operation")
        return placement(self, operation, mode, x, y, width, height, timeout_ms)

    def track_document(self, where, *, expected, field="value", timeout_ms=5000):
        """Arm a one-use relocation check with an independently known document identifier."""
        from desktop_lifecycle import track_document
        return track_document(self, where, expected, field, timeout_ms)

    def wait_editor(self, where, expected, *, timeout_ms=5000):
        """Read-only startup wait for a delayed Chromium plain editor. No write reference."""
        jobs = self.task.queue()
        jobs.wait_editor("ready", self, where, expected, timeout_ms=timeout_ms)
        return jobs.run()["ready"]

    def verify(self):
        self.task.ready()
        with self.task._identity_check(self.hwnd):
            reason = "window or process changed"
            current = self.task._verified_scope(*self.scope[:3], mismatch=reason)
            check(current == self.scope, reason, "window_changed")

    def _dispatch_identity(self):
        """Recheck the bound document outside the DLL's non-reentrant action lease."""
        self.verify()
        if self.title is None:
            return
        try:
            wid, app, pid = self.scope[:3]
            rows = self.task._exact_rows(app, wid) if self._exact else self.task.windows(app)
            match = [r for r in rows if r["window_id"] == wid]
            check(len(match) == 1 and match[0]["pid"] == pid and match[0]["app"] == app
                  and match[0].get("title") == self.title, "document changed", "window_changed")
            if self._exact:
                check(match[0]["accessible"], "lost accessibility evidence", "unavailable")
            self.verify()
        except Exception:
            self.task._invalidate_observations(self.hwnd)
            raise

    def _native_gate(self, view=None):
        """Final veto inside an adapter callback. No adapter calls here."""
        check(not self.task.paused and (view is None or view._current()),
              "preflight superseded", "window_changed")
        if self.hwnd in self.task._inventory_classes:
            self.verify()
        if self.title is not None:
            with self.task._identity_check(self.hwnd):
                check(self.task._read_title(self.hwnd) == self.title, "document changed", "window_changed")

    def process_surfaces(self):
        """Read PID-scoped candidates. This is not proof that a surface belongs to this window."""
        self.verify()
        try:
            with self.task.timed("surfaces"):
                items = self.task._adapter._surfaces(self.scope[2])
        except (ValueError, OSError) as exc:
            raise TaskError(_native_error(exc), "surface enumeration failed") from exc
        self.verify()
        return dict(scope="process", pid=self.scope[2], owner_window=None, items=items)

    def grant_key(self, scope):
        return {"window":(self.scope,self.title), "app":self.scope[1:4], "task":None}[scope]

    def _approved(self, action):
        def permits(scope):
            grant = (scope, self.grant_key(scope), action)
            allowed = self.task._foreground_limits.get((self.scope[1].casefold(), grant))
            return grant in self.task.grants and (allowed is None or self.grant_key("window") in allowed)
        check(self.scope[0] not in self.task._retired and any(permits(s) for s in ("window","app","task")),
              "no current foreground authorization", "permission")

    def _interaction_context(self):
        """Sample both foreground and background observations for read-only reuse."""
        try:
            front = self.backend.front()
            if front:
                tick = self.backend.input_tick()
                if type(tick) is int:
                    return front, tick
        except (AttributeError, OSError, ValueError, C.ArgumentError):
            # The inspection itself remains useful for read-only queries.
            pass
        return None

    def _background_context(self):
        context = self._interaction_context()
        return context if context and context[0] != self.hwnd else None

    def mouse_move(self, x, y, *, space="client", mode="read", timeout_ms=3000):
        """Inspect the coordinate or move once within the authorized foreground client."""
        from desktop_hover import mouse_move
        return mouse_move(self, x, y, space, mode, timeout_ms)

    def hover(self, where, *, point=None, space="screen", mode="read", timeout_ms=3000):
        """Observe the hit or explicitly move to the proven foreground target once."""
        from desktop_hover import hover
        return hover(self, where, point, space, mode, timeout_ms)

    def hit_test(self, where, *, point=None, space="screen", timeout_ms=3000):
        """Compare the physical hit and a unique UIA control twice. No input or grant."""
        from desktop_hit import hit_test
        return hit_test(self, where, point, space, timeout_ms)

    def point(self, x, y, *, space="client", timeout_ms=3000):
        """Convert one physical point and inspect window-level hit evidence, without input."""
        from desktop_points import point
        return point(self, x, y, space, timeout_ms)

    def inspect(self, *, depth=None, subtree=None, timeout_ms=3000):
        self.verify()
        depth = self.depth if depth is None else depth
        check(type(depth) is int and 1<=depth<=64, "depth must be 1..64")
        root = key = None
        observations = self.task._observations
        context = self._interaction_context()
        if subtree is not None:
            check(self.latest is not None and self.latest.root is None, "first observe the full window")
            if self.hwnd in observations and (context is None or
                                              context != self.task._observation_contexts.get(self.hwnd)):
                self.task._invalidate_observations()
                raise TaskError("input_conflict", "refresh the window anchor after handoff")
            View._validate(subtree)
            key = digest(subtree)
            cached = self._subroots.get(key)
            if cached and cached[0] == observations.get(self.hwnd):
                self.task.counts["root_cache_hits"] += 1
                _, root, fingerprint = cached
            else:
                check(self.latest._current(), "refresh the window anchor", "unavailable")
                path = self.latest._one(subtree, full=True)
                check(path not in self.latest._redacted, "protected anchor", "permission")
                root = self.latest._ref(path)
                n = self.latest._values(path)
                fingerprint = (n["id_kind"], n["id"], n["role"], n["name"])
        self._subroots.clear()
        observations.pop(self.hwnd, None)
        # Anchor even read-only previews before the snapshot, so a handoff
        # during the read cannot be mistaken for a fresh observation.
        self.task._observation_contexts.pop(self.hwnd, None)
        with self.task.timed("snapshot"), self.task._identity_check(self.hwnd):
            try:
                data = self.backend.snapshot(self.hwnd, depth, root, _timeout(timeout_ms))
            except TaskError:
                raise
            except (ValueError, OSError) as exc:
                raise TaskError(_native_error(exc), "native observation failed") from exc
        with self.task._identity_check(self.hwnd):
            check(type(data) is dict and type(data.get("window")) is dict,
                  "malformed observation", "unavailable")
            owner = data["window"]
            title = owner.get("title")
            # A positive mismatch is terminal even if the rest of the snapshot
            # is incomplete. Missing evidence by itself only blocks this read.
            complete = not data.get("identity_unproven")
            self.task._check_snapshot_owner(self.scope[0], owner)
            for field, expected in ((data.get("app"), self.scope[1]), (owner.get("id"), self.scope[0])):
                if type(field) is type(expected) and field:
                    check(field == expected, "snapshot owner mismatch", "window_changed")
                else:
                    complete = False
            check(complete and (self.title is None or type(title) is str),
                  "incomplete snapshot identity", "unavailable")
            check(self.title is None or title == self.title,
                  "document title changed", "window_changed")
            check(type(data.get("tree")) is dict and type(data.get("snapshot_id")) is str,
                  "malformed observation", "unavailable")
        self.verify()
        self.generation += 1
        hwnd = self.hwnd
        view = View(data, self.scope, depth, self.generation, key,
                    live=lambda token: observations.get(hwnd) == token)
        observations[hwnd] = view.observation
        self.task._observation_contexts[hwnd] = context
        self.task._observed_titles[hwnd] = self.title
        if view.virtualized:
            self.task._virtualized.add(hwnd)
        elif root is None and not view.partial and view.virtualized is False:
            self.task._virtualized.discard(hwnd)
        # Absence of metadata on a later slice cannot disprove an earlier warning.
        view._limited = hwnd in self.task._virtualized
        if root is None:
            self.latest = view
            view._context = context
            self._coverage_context = context if self.task.write and context and context[0] != hwnd else None
            self.task.counts["full_snapshots"] += 1
        else:
            n = view._values(())
            self.task.counts["local_snapshots"] += 1
            if fingerprint != (n["id_kind"], n["id"], n["role"], n["name"]):
                self.latest = None
                observations.pop(hwnd, None)
                raise TaskError("window_changed", "subtree identity changed")
            if n["ref_id"] and not view.partial:
                self._subroots[key] = (view.observation, n["ref_id"], fingerprint)
        return view

    def _cached_coverage(self):
        view = self.latest
        if (view is None or not view._current() or view.root is not None
                or view.scope != self.scope or view.depth < self.depth or view.partial):
            return None
        # A paused task can still be inspected, including by a batch's final
        # read. Do not reuse that evidence if control has since changed hands.
        if self._coverage_context is None or self._coverage_context != self._background_context():
            self.task._invalidate_observations(self.hwnd)
            return None
        return view

    def _write_view(self, timeout_ms, *, refresh=False):
        """Coverage for native writes without a reference. Never cache a negative by HWND."""
        self.verify()
        view = None if refresh else self._cached_coverage()
        if view is None:
            view = self.inspect(timeout_ms=timeout_ms)
        else:
            self.task.counts["coverage_reused"] += 1
        check(not view.partial, "incomplete window coverage", "unavailable")
        view._require_global()
        return view

    def refresh(self, root, *, depth=4, timeout_ms=3000):
        """One guided local read. Refresh the anchor once on stale read-only refs."""
        end = time.monotonic() + _timeout(timeout_ms)/1000
        check(type(root) is dict and root and set(root) <= {"id","id_kind","name","role"}
              and (root.get("id") or root.get("name")), "use a named or identified subtree root")

        def remaining():
            left = int((end-time.monotonic())*1000)
            check(left > 0, "local read deadline", "timeout")
            return left

        def local():
            v = self.inspect(subtree=root, depth=depth, timeout_ms=remaining())
            check(not v.partial, "incomplete local observation", "unavailable")
            return v

        if self.latest is not None and not self.latest.partial:
            try:
                return local()
            except TaskError as exc:
                if exc.code not in ("missing", "unavailable"):
                    raise
                self.task.counts["relocations"] += 1
        self.inspect(timeout_ms=remaining())
        return local()

    def locate(self, view, where, **projection):
        self.verify()
        check(view.scope==self.scope, "different window", "window_changed")
        with self.task.timed("locate"):
            hits = view.hits
            result = view.query(where, **projection)
            self.task.counts["selector_cache_hits"] += view.hits-hits
            return result

    def explore(self, where, *, depths=(3,6,12,24), timeout_ms=5000, **projection):
        check(depths and list(depths)==sorted(set(depths)), "supply increasing depths")
        end = time.monotonic()+_timeout(timeout_ms)/1000
        for i,depth in enumerate(depths):
            left = int((end-time.monotonic())*1000)
            check(left>0, "exploration deadline", "timeout")
            self.task.counts["relocations"] += int(i>0)
            result = self.locate(self.inspect(depth=depth,timeout_ms=left), where, **projection)
            if result["count"] and not result["partial"]:
                break
        return result

    def wait(self, where, predicate, *, timeout_ms=3000, subtree=None, _global=False):
        """Predicate receives a fresh projected node. No action is ever repeated."""
        View._validate(where)
        end = time.monotonic()+_timeout(timeout_ms)/1000
        delay = .012
        last = "condition not satisfied"
        while True:
            left = int((end-time.monotonic())*1000)
            check(left>0, last, "timeout")
            try:
                view = self.inspect(timeout_ms=left,subtree=subtree)
                if _global:
                    view._require_global()
                node = view.one(where)
                if not view.partial and predicate(node) is True:
                    check(time.monotonic()<=end, "observation deadline", "timeout")
                    return node
            except TaskError as e:
                if e.code not in {"missing","unavailable"}:
                    raise
                last = e.code
            _backoff(end, delay, last)
            delay = min(.20, delay*1.7)
            self.task.counts["relocations"] += 1

    def read_plain(self, where):
        """Exact, background-only field query. No persistent refs or writes."""
        from desktop_series import read_plain
        return read_plain(self, where)

    def read_text(self, where, *, timeout_ms=3000):
        view = self.inspect(timeout_ms=timeout_ms)
        path = view._one(where,full=True)
        node = view._values(path)
        check(not any(_protected(x) for x in [*_ancestors(view._nodes,path),view._nodes[path]]),
              "protected input", "permission")
        check(node["value"] is not None or node["role"] in {"statictext","text","label"},
              "text is unavailable", "unsupported")
        return node["value"] if node["value"] is not None else node["name"]

    def activate(self, *, timeout_ms=3000):
        """One authorized request at most. Success returns a View with a receipt."""
        try:
            with _exclusive():
                return self._activate(time.monotonic() + _timeout(timeout_ms)/1000)
        except TaskError as e:
            if e.code in {"input_conflict", "window_changed"}:
                self.task.paused = True
            raise

    def _activate(self, end):
        task = self.task
        self.verify()
        self._approved("activate")
        check(task.write and not task.paused and not task.counts["save_pending"],
              "task paused, saving or read-only", "permission")
        receipt = dict(requested=False, reported=None, observed=False, polls=0,
                       status="unconfirmed", delivery="not_sent")
        stage = "activation_preflight"

        def remaining():
            left = end - time.monotonic()
            check(left > 0, "activation deadline", "timeout")
            return left

        def sample():
            try:
                tick = self.backend.input_tick()
                front = self.backend.front()
            except Exception as exc:
                raise _conflict("monitor_failed",stage) from exc
            return tick, front

        def current():
            now, front = sample()
            if now != tick:
                raise _conflict("input_changed",stage)
            if front != self.hwnd and (receipt["observed"] or front not in (initial, None, 0)):
                raise _conflict("foreground_changed",stage)
            return front

        try:
            tick, initial = sample()
            if not initial:
                raise _conflict("foreground_unavailable",stage)
            if self.title is not None:
                self.inspect(timeout_ms=max(1, int(remaining()*1000)))
            self._dispatch_identity()
            if current() != initial:
                raise _conflict("foreground_changed",stage)
            remaining()
            if initial != self.hwnd:
                check(task.write and not task.paused, "task no longer writable", "permission")
                self._approved("activate")
                task._invalidate_observations()
                stage = "activation_request"
                receipt.update(requested=True, delivery="unknown")
                receipt["reported"] = bool(self.backend.activate(self.hwnd))
                stage = "activation_wait"
                while True:
                    # Only the original foreground, a transition through NULL,
                    # or the exact target may be seen. Never issue a second request.
                    self._dispatch_identity()
                    receipt["polls"] += 1
                    if current() == self.hwnd:
                        receipt["observed"] = True
                        task.counts["focus_changes"] += 1
                        remaining()
                        check(receipt["reported"], "activation result contradicted by foreground", "unavailable")
                        break
                    if time.monotonic() >= end and not receipt["reported"]:
                        receipt["status"] = "rejected"
                        raise TaskError("unavailable","activation rejected")
                    time.sleep(min(.008, remaining()))
            else:
                receipt["observed"] = True

            stage = "activation_verify"
            # A synchronous final snapshot can outlast a brief foreground handoff.
            with self._watch(True):
                current()
                view = self.inspect(timeout_ms=max(1, int(remaining()*1000)))
                self._dispatch_identity()
                current()
            remaining()
            check(view._current() and not task.paused, "activation observation expired", "window_changed")
            if receipt["requested"]:
                receipt.update(status="delayed" if receipt["polls"] > 1 else "confirmed", delivery="confirmed")
            else:
                receipt["status"] = "already_foreground"
            view.activation = receipt
            return view
        except BaseException as exc:
            if receipt["requested"]:
                task.paused = task._unconfirmed_dispatch = True
            if not isinstance(exc, Exception):
                raise
            error = exc if isinstance(exc, TaskError) else TaskError(_native_error(exc),"activation failed")
            error.info.update(activation=receipt, stage=stage, delivery=receipt["delivery"],
                              recheck_before_retry=receipt["requested"])
            if error is exc:
                raise
            raise error from exc

    @contextmanager
    def _guard(self, headed, receipt=None, *, reviewing=False, exit_probe=None):
        try:
            with _exclusive():
                self.task._guarded = receipt
                try:
                    with self._watch(headed, receipt, reviewing=reviewing, exit_probe=exit_probe) as check_now:
                        yield check_now
                finally:
                    self.task._guarded = None
        except TaskError as exc:
            if exc.code in {"input_conflict", "window_changed"}:
                self.task.paused = True
            raise

    @contextmanager
    def _watch(self, headed, receipt=None, *, reviewing=False, exit_probe=None):
        self.verify()
        monitor_input = headed or reviewing or (receipt is not None and receipt.clearing)
        try:
            tick = self.backend.input_tick() if monitor_input else None
            if monitor_input and type(tick) is not int:
                raise ValueError("missing input monitor")
            start = self.backend.front()
        except Exception as exc:
            raise _conflict("monitor_failed","entry") from exc
        if not start or (start==self.hwnd)!=headed:
            raise _conflict("foreground_mismatch","entry")
        if receipt is not None and not reviewing:
            # A review must compare against the original dispatch foreground.
            receipt.front = start
        conflict = threading.Event()
        done = threading.Event()
        stage = "verify" if reviewing else "preflight"
        first = {}

        def sample():
            try:
                switched = self.backend.front()!=start
                changed = False
                if hasattr(self.backend,"target_thread"):
                    thread = self.backend.target_thread(self.hwnd)
                    if type(thread) is not int or not 0 < thread <= 0xffffffff:
                        raise ValueError("missing target thread")
                    changed = thread != self.scope[-1]
                if changed:
                    # Identity loss is terminal even if another signal was first.
                    first["thread_changed"] = True
                if switched:
                    reason = "foreground_changed"
                elif changed:
                    reason = "target_thread_changed"
                elif monitor_input and self.backend.input_tick()!=tick:
                    reason = "input_changed"
                else:
                    return
            except Exception:
                reason = "monitor_failed"
            # Both samplers can observe the same change. Keep the first evidence.
            event = (reason,stage)
            if first.setdefault("signal", event) is event and receipt is not None and not reviewing:
                receipt.order.append("conflict")
            conflict.set()

        def watch():
            while not done.wait(.008):
                sample()
                if conflict.is_set():
                    return

        def pause():
            # Publish on the owner thread, including when the guarded read
            # raised before the next poll. Do not replace that exception.
            self.task.paused = True
            if first["signal"][0] == "foreground_changed" and not first.get("counted"):
                self.task.counts["focus_changes"] += 1
                first["counted"] = True
            if first.get("thread_changed"):
                self.task._owner_changed(self.hwnd)
            if receipt is not None:
                receipt.note_conflict(first["signal"], reviewing=reviewing,
                                      thread_changed=first.get("thread_changed",False))

        def check_now(next_stage=None, *, final_probe=None):
            nonlocal stage
            if not conflict.is_set():
                sample()
            if not conflict.is_set():
                self.verify()
                # A guarded Win32 probe may block even after verification.
                # Sample the original input context after it, before dispatch.
                if final_probe is not None:
                    final_probe()
                # The watcher has joined for the final verify. Even actions
                # without a Receipt must sample again after this blocking read.
                if (done.is_set() or final_probe is not None or reviewing
                        or (receipt is not None and next_stage == "dispatch")):
                    sample()
            if conflict.is_set():
                pause()
                raise _conflict(*first["signal"])
            check(receipt is None or not receipt.retired, "action window retired", "window_changed")
            if next_stage:
                stage = next_stage

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        try:
            yield check_now
        except BaseException:
            # A callback may fail before the next poll. Preserve its error
            # while still revoking stale views in the owner thread.
            if not conflict.is_set() or reviewing:
                sample()
            raise
        finally:
            done.set()
            watcher.join()
            if conflict.is_set():
                pause()
        # Only a normal exit may confirm a result. The interaction lock
        # and the original foreground/thread/input baseline are still live.
        check_now(final_probe=exit_probe)

    def capabilities(self, requests, *, view=None, timeout_ms=3000):
        """Read-only, one complete observation or no results. Never accepts callbacks."""
        task = self.task
        task.ready()
        # A single GetTickCount64 tick on Windows Python 3.12 can exceed the
        # entire budget. Use one high-resolution monotonic deadline throughout.
        end = time.perf_counter() + _timeout(timeout_ms)/1000

        def remaining():
            left = end - time.perf_counter()
            check(left > 0, "capability batch deadline", "timeout")
            return left

        def deliver(observation, items):
            report = dict(observation=observation, items=items)
            remaining()
            return report

        check(type(requests) in (list,tuple) and 1 <= len(requests) <= 256,
              "supply 1..256 capability requests")
        for req in requests:
            check(type(req) is dict and {"where","verb"} <= req.keys() <=
                  {"where","verb","mode","value","expected","plain"},
                  "provide selectors and action parameters only")
            View._validate(req["where"])
            remaining()
        if task.paused or task._unconfirmed_dispatch or task.counts["save_pending"]:
            # The shared gate returns before attempting a lookup, even for read previews.
            items = []
            for req in requests:
                remaining()
                items.append(self.capability(**req))
            return deliver(None, items)

        def whole(v):
            return (v is not None and v is self.latest and v._current() and v.root is None
                    and v.scope == self.scope and v.depth >= self.depth and not v.partial)

        grants = (task.write, frozenset(task.grants))

        def guard():
            remaining()
            check(not task.paused and not task._unconfirmed_dispatch and not task.counts["save_pending"]
                  and grants == (task.write, task.grants), "task state changed", "permission")
            check(whole(view), "capability observation changed", "window_changed")
            if context is None or context != view._context or context != self._interaction_context():
                task._invalidate_observations()
                raise TaskError("input_conflict","input context changed during capability batch")

        if view is not None:
            check(view is self.latest and view._current(), "expected this window's current view", "window_changed")
            check(whole(view), "need a complete full-depth observation", "unavailable")
        try:
            context = self._interaction_context()
            remaining()
            self._dispatch_identity()
            if view is None:
                if whole(self.latest):
                    view = self.latest
                else:
                    # Only the snapshot API requires whole milliseconds. Keep
                    # the fractional remainder and enforce the original cutoff.
                    ms = min(timeout_ms, math.ceil(remaining()*1000))
                    view = self.inspect(timeout_ms=ms)
                    remaining()
            check(whole(view), "incomplete capability observation", "unavailable")
            items = []
            for req in requests:
                guard()
                remaining()
                items.append(self._capability(**req, batch=view))
            remaining()
            self._dispatch_identity()
            guard()
            return deliver(view.observation, items)
        except TaskError:
            raise
        except (ValueError, OSError, C.ArgumentError) as exc:
            raise TaskError(_native_error(exc),"capability batch could not be verified") from exc

    def capability(self, where, verb, *, mode="background", value=None, expected=None,
                   plain=False, timeout_ms=3000, field_panel=None):
        """Single explicit route. Always take a fresh observation for an eligible probe."""
        return self._capability(where, verb, mode=mode, value=value, expected=expected,
                                plain=plain, timeout_ms=timeout_ms, field_panel=field_panel)

    def _capability(self, where, verb, *, mode="background", value=None, expected=None,
                    plain=False, timeout_ms=3000, field_panel=None, batch=None):
        """Read-only preflight for one explicit route. Never grant, activate, send or switch."""
        def result(status, code, **details):
            return dict(status=status, code=code, mode=mode, probe_delivery="not_sent",
                        delivery="unknown" if status=="unknown" else "not_sent", **details)

        try:
            task = self.task
            task.ready()
            if task._unconfirmed_dispatch:
                return result("unknown", "unknown", recheck_before_retry=True)
            if task.paused or task.counts["save_pending"]:
                return result("insufficient_evidence", "paused" if task.paused else "save_pending",
                              recheck_before_retry=True)
            if mode not in ("read", "background", "foreground"):
                return result("unsupported", "mode")
            if mode != "read" and not task.write:
                return result("permission", "write_required")
            if verb in ("key_down", "key_up", "mouse_down", "mouse_up", "key-down", "key-up",
                        "mouse-down", "mouse-up", "mousedown", "mouseup", "keydown", "keyup"):
                return result("policy_denied", "held_input")
            if type(verb) is not str or verb not in KINDS:
                return result("unsupported", "verb")
            if mode == "foreground":
                self._approved(verb)
                if field_panel is not None:
                    return result("insufficient_evidence", "background_field_required")
            if batch is None:
                end = time.monotonic() + _timeout(timeout_ms)/1000
                self.perform(where, verb, mode="read", value=value, expected=expected, plain=plain,
                             timeout_ms=timeout_ms, field_panel=field_panel)
                view = self.latest
                node = view.one(where)
                self.verify()
                check(time.monotonic() <= end, "preflight deadline", "timeout")
            else:
                # The enclosing batch checks its original deadline around each
                # in-memory row. Do not start a rounded per-item timer here.
                view = batch
                _make_action(verb, value)
                _, node, _ = self._resolve(view, where, verb, value, expected, plain)
            if mode == "read":
                return result("planned", "preview_only")
            if mode == "background" and verb in ("focus", "double_click", "key"):
                return result("unsupported", "foreground_only")
            if mode == "background" and verb == "select" and {"collapsed", "haspopup"} <= set(node["states"]):
                return result("unsupported", "popup")
            if batch is None:
                front = self.backend.front()
                check(time.monotonic() <= end, "preflight deadline", "timeout")
            else:
                front = view._context[0]
            if not front or (front == self.hwnd) != (mode == "foreground"):
                if batch is None:
                    self.task._invalidate_observations()
                return result("policy_denied", "input_conflict")
            _require_hit(mode, verb)
            actions = {"click":"Click", "check":"Toggle", "uncheck":"Toggle", "select":"Select",
                       "set_value":"SetValue", "focus":"SetFocus", "expand":"Expand", "collapse":"Collapse",
                       "right_click":"RightClick", "scroll":"Scroll", "scroll_to":"ScrollTo"}
            if verb in ("check", "uncheck") and (node["role"] not in ("checkbox", "switch")
                    or {"mixed", "indeterminate"}.intersection(node["states"])):
                return result("insufficient_evidence", "toggle_state")
            if verb != "key" and actions[verb] not in node["actions"]:
                return result("insufficient_evidence", "action_not_advertised")
            return result("available", "preflight_only", observation=view.observation,
                          requires_verifier=verb in ("click", "right_click", "scroll", "scroll_to", "key"))
        except (ValueError, OSError, KeyError, TypeError, AttributeError, C.ArgumentError) as exc:
            code = _native_error(exc) if isinstance(exc, (ValueError, OSError)) else "unavailable"
            if batch is not None and code == "window_changed":
                # Match perform(read)'s identity barrier, never return an earlier green row.
                task.paused = True
                raise
            if isinstance(exc, TaskError) and "evidence" in exc.info:
                return result("insufficient_evidence", exc.info["evidence"])
            status = {"permission":"permission", "policy_denied":"policy_denied", "unknown":"unknown",
                      "input_conflict":"policy_denied", "unsupported":"unsupported"}.get(code)
            return result(status or "insufficient_evidence", code, recheck_before_retry=code=="unknown")

    @staticmethod
    def _resolve(view, where, verb, value, expected, plain, *, panel=False):
        """Shared target evidence. A projected node is never a write authorization."""
        path = view._one(where,full=True)
        node = view._values(path)
        chain = [*_ancestors(view._nodes, path), view._nodes[path]]
        check(not any(_protected(n) for n in chain), "protected control", "permission")
        ref = view._ref(path)
        check(node["visible"] and not any(BLOCKED.intersection(n.get("states",())) for n in chain),
              "control not available", "unavailable")
        if not panel:
            view._require_global()
        if verb=="set_value":
            check(plain is True and isinstance(expected,str),
                  "declare plain text and provide the expected value", "unavailable",
                  evidence="plain_precondition")
            check(node["role"], "field role unavailable", "unavailable", evidence="role_unavailable")
            check(node["role"] in {"textfield","text_field","textbox","edit","search_field",
                                   "searchbox","combobox"} and not view._nodes[path].get("children")
                  and "\ufffc" not in value, "plain leaf required", "unsupported")
            check(isinstance(node["value"],str), "no readable text value", "unavailable",
                  evidence="value_unavailable")
            check("\ufffc" not in node["value"], "embedded objects are not plain text", "unsupported")
            check("SetValue" in node["actions"], "SetValue is not advertised", "unavailable",
                  evidence="action_not_advertised")
            check(node["editable"], "field is not editable", "unavailable", evidence="not_editable")
            check(node["value"]==expected, "text changed", "window_changed")
            check("value" not in where, "use a stable selector independent of the old value")
        if verb=="key":
            check(node["focused"], "keys require the exact focused item", "unavailable")
        if verb=="select":
            check(bool(value) and ("Select" in node["actions"] or node["role"] in
                  {"list_item","listitem","combobox","combo_box","list","option","tab"}),
                  "no selection interface", "unsupported")
        return path, node, ref

    def perform(self, where, verb, *, mode="read", value=None, expected=None,
                plain=False, verify=None, observe=None, timeout_ms=3000, before_send=None, local=None,
                field_panel=None, _saving=None, expect=None):
        """A fresh unique match per write. Returns a receipt or raises TaskError."""
        t = self.task
        t.ready()
        was_paused = t.paused
        record = None if mode=="read" else Receipt(self,mode,verb)
        try:
            result = self._perform(where, verb, mode, value, expected, plain, verify, observe, timeout_ms,
                                   before_send, local, field_panel, _saving, expect, record)
        except TaskError as exc:
            if record is not None:
                if t.paused and not was_paused and t._interruption is None:
                    t._interruption = record
                record.interrupted(exc.info)
                exc.info["receipt"] = record.report()
                t._last_receipt = deepcopy(exc.info["receipt"])
            raise
        if record is not None:
            record.delivery = result["delivery"]
            # A DLL that reports AlreadyInState was called, but sent no action.
            record.started = record.started or record.delivery != "not_sent"
            record.effect = result["status"]
            if record.started and record.delivery == "not_sent":
                # A racing change satisfied the goal. Stop dependents even
                # after a fresh readback. This is not an acknowledged write.
                t.paused = True
            t._last_receipt = record.report(continued=_saving is None)
            if expect is not None:
                result["receipt"] = t.last_receipt()
        return result

    def _perform(self, where, verb, mode, value, expected, plain, verify, observe, timeout_ms,
                 before_send, local, field_panel, _saving, expect, record):
        sent = ack = skipped = False
        delivery = {}
        t = self.task
        try:
            check(mode in {"read","background","foreground"}, "choose one operating mode")
            View._validate(where)
            check(mode=="read" or (t.write and not t.paused), "read-only or paused task", "permission")
            if expect is not None:
                check(record is not None and verify is None and before_send is None and local is None
                      and field_panel is None and _saving is None and not t.counts["save_pending"],
                      "declared effects require a standalone write without callbacks or pending saves")
                record.plan(where, observe, expect, value, timeout_ms)
            headed = mode=="foreground"
            if headed:
                self._approved(verb)
            if observe is not None:
                View._validate(observe)
                check(observe and (verb!="set_value" or observe==where), "confirm the edited field")
            check(local is None or type(local) is bool, "explicit local verification option")
            probe = None
            eligible = (expect is None and mode=="background" and verb=="set_value" and verify is None and observe is None
                        and plain is True and getattr(self.backend, "local_fields", False))
            if field_panel is not None:
                from desktop_series import FieldPanel
                check(type(field_panel) is FieldPanel and field_panel.win is self
                      and (mode == "read" or eligible) and verb == "set_value"
                      and getattr(self.backend, "local_fields", False)
                      and local is not False and where.get("role") == "textfield" and where.get("id"),
                      "require an independent panel for this exact background field", "unavailable")
            if local is True:
                check(eligible, "local verification requires an exact background plain edit", "unsupported")
            a = _make_action(verb, value)
            with self._guard(headed, record) if mode!="read" else _readonly_guard(self) as guard:
                if eligible and field_panel is None and self.hwnd in t._virtualized:
                    current = self._cached_coverage()
                    if current is not None:
                        current._require_global()
                if (eligible and getattr(self.backend,"direct_fields",False) and before_send is None
                        and field_panel is None and self.hwnd not in t._virtualized
                        and where.get("id") and (local is True or (local is None
                        and where.get("role")=="textfield"
                        and set(where) - {"within"} == {"id","role","name"}
                        and (not "within" in where or type(where["within"]) is dict
                             and set(where["within"])=={"name"})))):
                    from desktop_series import _direct_edit
                    direct = _direct_edit(self,where,expected,value,guard,timeout_ms,_saving,delivery)
                    if direct is not None:
                        if direct["status"]=="verified":
                            t.counts["background_verified"] += 1
                        return direct
                view = self.inspect(timeout_ms=record.remaining() if expect is not None else timeout_ms)
                with t.timed("locate"):
                    path, node, ref = self._resolve(view, where, verb, value, expected, plain,
                                                    panel=field_panel is not None)
                    if verb=="set_value":
                        if field_panel is not None:
                            from desktop_series import _field_probe, _fields, _confirm
                            probe = _field_probe(where)
                            check(node["id_kind"] == "automation_id" and node["automation_id"] == probe["id"]
                                  and view._one({"id":probe["id"]}, full=True) == path,
                                  "require an unambiguous automation ID", "unavailable")
                            local_before = field_panel._confirm_field(probe, expected)
                            field_panel._check_record(required=view._limited)
                        if value==expected:
                            if expect is not None:
                                record.before(view, where, guard, unchanged=True)
                                guard()
                                record.remaining()
                            return dict(status="already", delivery="not_sent")
                    if headed and verb in POINTER_ACTIONS:
                        check(node["bounds"] is not None and _inside(node["bounds"],view._values(())["bounds"]),
                              "foreground pointer target outside the observed window", "unavailable")
                    if verb in ("focus","double_click","key") and mode=="background":
                        raise TaskError("unsupported","requires explicit foreground mode")
                    if (mode=="background" and verb=="select" and "collapsed" in node["states"]
                            and "haspopup" in node["states"]):
                        raise TaskError("unsupported","collapsed popup may require foreground interaction")
                    _require_hit(mode, verb)
                    if _saving is not None:
                        check(_saving.win is self and node["id"] == _saving.probe["id"]
                              and node["role"]=="textfield" and "SetValue" in node["actions"],
                              "saved editor mismatch", "unsupported")
                        _saving.arm(view)
                    if mode=="read":
                        return dict(status="planned", delivery="not_sent", node={k:node[k] for k in DEFAULT_FIELDS})
                    if expect is not None:
                        record.before(view, where, guard)
                    elif verify is None:
                        check(verb in {"set_value","select","check","uncheck","expand","collapse","focus"},
                              "supply an independent result check")
                    else:
                        check(callable(verify), "verification callback required")
                if probe is not None:
                    check(timeout_ms > 130, "timeout too short to verify a plain edit", "timeout")
                elif local is True or (eligible and local is None and set(where) in (
                        {"id","role","name"},{"id","role","name","within"})
                        and where.get("role")=="textfield" and where.get("id")
                        and len(where["id"].encode())<=512 and set(where.get("within",{}))<={"name"}
                        and node["id_kind"]=="automation_id"):
                    from desktop_series import _field_probe, _fields, _confirm
                    check("\ufffc" not in value, "embedded objects are not plain text", "unsupported")
                    check(timeout_ms > 130, "timeout too short to verify a plain edit", "timeout")
                    probe = _field_probe(where)
                    check(node["role"]=="textfield" and "SetValue" in node["actions"]
                          and node["id"] == probe["id"]
                          and (not node["id"] or node["id_kind"]=="automation_id"),
                          "field identity must match", "unsupported")
                    local_before = _fields(self,[probe])[0]
                    check(local_before["value"]==expected,"text changed before dispatch","window_changed")
                    if _saving is not None:
                        _saving.proof = local_before["proof"]
                guard("before_send")
                if before_send is not None:
                    before_send()
                    guard()
                    if probe is not None:
                        check(_fields(self,[probe])[0] == local_before, "field changed in callback",
                              "window_changed")
                        guard()
                if field_panel is not None:
                    field_panel._check_record(required=view._limited)
                if expect is not None:
                    record._current()
                else:
                    self._dispatch_identity()
                guard("dispatch")
                check(view._current() and not t.paused, "preflight changed", "window_changed")
                check(t.write, "task is no longer writable", "permission")
                with t.timed("action"):
                    if expect is not None:
                        record.remaining(for_dispatch=True)
                    t._observations.pop(self.hwnd, None)
                    t.counts[mode] += 1
                    if probe is not None:
                        self.latest = None
                        self._subroots.clear()
                    sent = record.started = True
                    record.order.append("dispatch")
                    with t._identity_check(self.hwnd):
                        result = self.backend.send(self.scope,ref,a,headed)
                    record.delivery = record.native_delivery(result, value)
                    check(record.delivery != "unknown", "unconfirmed native receipt", "unknown")
                    ack = record.delivery == "acknowledged"
                    skipped = not ack
                    record.order.append("acknowledged" if ack else "skipped")
                guard("verify")
                with t.timed("verify"):
                    def verified(n):
                        if verify is not None and verify(n) is not True:
                            return False
                        if verb=="set_value":
                            return n["value"]==value and n["id"]==node["id"] and n["role"]==node["role"]
                        if observe is not None and observe != where and verify is not None:
                            return True
                        if verb=="select":
                            return n["value"]==value or (n["selected"] and n["name"]==value)
                        if verb in ("check","uncheck"):
                            return (n["role"] in ("checkbox","switch") and "Toggle" in n["actions"]
                                    and ("checked" in n["states"])==(verb=="check") and "mixed" not in n["states"])
                        if verb in ("expand","collapse"):
                            return n["expanded"]==(verb=="expand")
                        if verb=="focus":
                            return n["focused"]
                        return True
                    if expect is not None:
                        record.observe(guard)
                    elif probe is not None:
                        _confirm(self,probe,local_before,value,guard,timeout_ms,result)
                        if field_panel is not None:
                            field_panel._check_record(required=view._limited)
                    else:
                        self.wait(observe or where, verified, timeout_ms=timeout_ms, _global=True)
                    guard()
            if expect is not None:
                record.remaining()
            if skipped:
                return dict(status="already", delivery="not_sent")
            t.counts[mode+"_verified"] += 1
            return dict(status="verified", delivery="confirmed", mode=mode)
        except BaseException as exc:
            sent = sent or delivery.get("sent") is True
            ack = ack or delivery.get("ack")
            if sent:
                t.paused = True
                t._unconfirmed_dispatch = not (ack or skipped)
            if not isinstance(exc, Exception):
                if sent and record is not None:
                    record.started = True
                    record.delivery = "not_sent" if skipped else "acknowledged" if ack else "unknown"
                    record.code = record.cause = "unknown"
                    t._interruption = record
                    t._last_receipt = record.report()
                raise
            if sent:
                code = ("input_conflict" if isinstance(exc,TaskError) and exc.code=="input_conflict"
                        else "verification_failed" if ack or skipped else "unknown")
                details = dict(delivery="not_sent" if skipped else "acknowledged" if ack else "unknown",
                               recheck_before_retry=True,
                               cause=exc.code if isinstance(exc,TaskError) else _native_error(exc))
                if isinstance(exc, TaskError):
                    for key in ("editor_state", "conflict_reason", "stage"):
                        if key in exc.info:
                            details[key] = exc.info[key]
                error = TaskError(code, "inspect state before any further write", **details)
            elif isinstance(exc, TaskError):
                error = exc
            else:
                error = TaskError(_native_error(exc), "native preflight failed")
            # A timeout or even a "not_sent" exception from inside send is
            # already past the point at which a reservation may be canceled.
            error.info["dispatch_started"] = sent
            t.failures[error.code] += 1
            if error.code in {"input_conflict","window_changed"}:
                t.paused = True
            if error is exc:
                raise
            raise error from exc

    def replace_text(self, where, old, new, *, mode="read", timeout_ms=3000, save=None, **hooks):
        """Caller must first verify the field is plain text. No clipboard or simulated typing."""
        if save is not None:
            from desktop_save import SavedEdit
            check(mode in {"background", "read"} and not hooks,
                  "save confirmation needs a plain background edit", "unsupported")
            edit = SavedEdit(self, where, old, new, save, timeout_ms)
            if mode == "background":
                return edit.run()
            hooks["_saving"] = edit
        return self.perform(where, "set_value", expected=old, value=new, plain=True, mode=mode,
                            timeout_ms=timeout_ms, **hooks)

    def patch_text(self, where, old, changes, *, mode="read", timeout_ms=3000, save=None):
        """Replace several non-overlapping unique literals with one guarded SetValue."""
        from desktop_save import replacements
        from desktop_series import _field_probe
        check(mode in {"background","read"}, "plain background editing only")
        _field_probe(where)
        options = {"local":True} if save is None and mode=="background" else {}
        return self.replace_text(where, old, replacements(old, changes), mode=mode,
                                 timeout_ms=timeout_ms, save=save, **options)


@contextmanager
def _readonly_guard(window):
    yield window.verify
