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
from contextlib import contextmanager
from pathlib import Path

import native_controls as nc


RECOVERY = {
    "missing": "Refresh or explore more deeply. Check the window and parent.",
    "ambiguous": "Inspect the candidates. Add a parent, child, ID, state or bounds.",
    "unavailable": "Wait for a complete, visible, enabled item.",
    "unsupported": "Use a documented application adapter or a separately approved foreground action.",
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
    check(_WRITER.acquire(blocking=False), "another task is writing", "input_conflict")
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
            check(result == 0, "writer busy or abandoned, inspect current state", "input_conflict")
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
    message = str(exc).upper()
    for fragment, code in (("PERMISSION", "permission"), ("ACCESS_DENIED", "permission"),
                           ("AMBIGUOUS", "ambiguous"), ("TIMEOUT", "timeout"),
                           ("STALE", "window_changed"), ("UNSUPPORTED", "unsupported"),
                           ("NOT_SUPPORTED", "unsupported"), ("POLICY_DENIED", "unsupported")):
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
          "visible", "focused", "selected", "expanded", "editable", "truncated")
DEFAULT_FIELDS = ("role", "name", "id", "bounds", "path", "states", "actions")


class View:
    """One immutable-in-time observation. Its refs are never accepted as write arguments."""
    def __init__(self, snap, scope, depth, generation, root=None):
        self.scope, self.depth, self.generation, self.root = scope, depth, generation, root
        self.sid = snap["snapshot_id"]
        self.complete = snap.get("complete") is True and not snap.get("truncated")
        self._nodes = {}
        self._projections = {}
        self._queries = {}
        self._index = {"id": {}, "role": {}}
        self.hits = self.visits = 0
        self._end = {}
        self._start = {}

        def visit(node, path):
            self._start[path] = len(self._nodes)
            self._nodes[path] = node
            for k, v in (("role", node.get("role")), ("id", _node_id(node))):
                if type(v) is str:
                    self._index[k].setdefault(v, []).append(path)
            for i, child in enumerate(node.get("children", ())):
                visit(child, path+(i,))
            self._end[path] = len(self._nodes)

        visit(snap["tree"], ())
        self._paths = list(self._nodes)
        self.partial = not self.complete or any(n.get("subtree_truncated") for n in self._nodes.values())

    def _values(self, path):
        # Callers can mutate projections, never our cached states, actions or path.
        return {k: list(x) if type(x) is list else x for k, x in self._project(path).items()}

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
        secret = any(_protected(p) for p in [*parents, n])
        return dict(role=n.get("role"), name="" if secret else _label(n), id=_node_id(n),
                    id_kind=(n.get("native_id") or {}).get("kind"), states=list(states), actions=list(actions),
                    bounds=_box(n.get("bounds")), path=[_label(p) for p in parents],
                    group=next((_label(p) for p in reversed(parents)
                                if p.get("role") in {"group", "grouping", "region"} and _label(p)), None),
                    value=None if secret else n.get("value"), visible=not hidden,
                    focused="focused" in states, selected="selected" in states, expanded="expanded" in states,
                    editable=not secret and not {"disabled", "readonly", "read_only"}.intersection(states)
                    and ("SetValue" in actions or "editable" in states),
                    truncated=bool(n.get("subtree_truncated")))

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
            elif key in ("states", "actions"):
                if not set(want).issubset(v[key]):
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
    def _validate(q, depth=0):
        check(type(q) is dict and depth <= 6, "bad selector or excessive nesting")
        for k, v in q.items():
            check(k in (*FIELDS, "within", "parent", "has", "region", "relative"), "unknown selector field")
            if k in ("parent", "within", "has"):
                View._validate(v, depth+1)
            elif k in ("states", "actions", "path"):
                check(type(v) is list and all(type(z) is str for z in v), "expected a list of strings")
            elif k in ("region", "relative", "bounds"):
                check(_box(v) is not None, "invalid rectangle")
                if k == "relative":
                    check(_inside(_box(v), (0, 0, 1, 1)), "relative bounds exceed parent")
            elif k in ("visible", "focused", "selected", "expanded", "editable", "truncated"):
                check(type(v) is bool, "expected a boolean")
            else:
                check(type(v) is str, "expected an exact string")

    def _find(self, q):
        self._validate(q)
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
        check(type(limit) is int and 1 <= limit <= 200 and type(fields) in (list, tuple)
              and fields and set(fields) <= set(FIELDS), "bad output projection")
        paths = self._find(where)
        items = []
        differences = set()
        first = None
        for p in paths:
            v = self._values(p)
            if first is not None:
                differences.update(k for k in fields if v[k] != first[k])
            else:
                first = v
            if len(items) < limit:
                items.append({k: v[k] for k in fields})
        return dict(count=len(paths), items=items, differences=sorted(differences),
                    partial=self.partial, clipped=len(items) < len(paths), depth=self.depth,
                    status="missing" if not paths else "ambiguous" if len(paths)>1 else "candidate")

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

    def _ref(self, path):
        ref = self._nodes[path].get("ref_id", "")
        check(re.fullmatch(r"s[a-z0-9]+", self.sid) and re.fullmatch(rf"@{self.sid}:e[0-9]+", ref),
              "no qualified reference for this node", "unsupported")
        return ref

    def diff(self, newer, where, *, fields=("name", "states", "bounds"), limit=24):
        check(self.scope == newer.scope and self.root == newer.root and self.depth == newer.depth,
              "compare the same scope and depth", "window_changed")
        check(set(fields) <= set(FIELDS) and type(limit) is int and 1 <= limit <= 200, "bad projection")

        def indexed(view):
            matches = view._find(where)
            freq = Counter((_node_id(view._nodes[p]), view._nodes[p].get("role")) for p in matches)
            result = {}
            for p in matches:
                v = view._values(p)
                k = v["id"], v["role"]
                key = ("id", *k) if k[0] and freq[k] == 1 else ("position", *p)
                result[key] = {f: v[f] for f in fields}
            return result
        a, b = indexed(self), indexed(newer)
        changes = [dict(key=k, before=a.get(k), after=b.get(k)) for k in dict.fromkeys([*a, *b])
                   if a.get(k) != b.get(k)]
        return dict(count=len(changes), items=changes[:limit], partial=self.partial or newer.partial)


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
            self.user.GetLastInputInfo.argtypes = [C.POINTER(_LastInput)]
            self.kernel = k = C.WinDLL("kernel32", winmode=0x800)
            k.OpenProcess.argtypes = [u, C.c_int, u]
            k.OpenProcess.restype = p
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
        try:
            hwnd = nc._check_owner(window, pid)
        except (ValueError, OSError) as exc:
            raise TaskError("window_changed", "closed window or wrong PID") from exc
        handle = self.kernel.OpenProcess(0x1000, 0, pid)
        check(handle, "cannot inspect process", "permission")
        try:
            buf = C.create_unicode_buffer(32768)
            size = C.c_uint32(len(buf))
            check(self.kernel.QueryFullProcessImageNameW(handle, 0, buf, C.byref(size)),
                  "cannot verify executable", "permission")
            check(Path(buf.value).name.casefold()==app.casefold(), "executable changed", "window_changed")
            times = [C.c_uint64() for _ in range(4)]
            check(self.kernel.GetProcessTimes(handle, *(C.byref(t) for t in times)),
                  "cannot verify process instance", "permission")
            return (window, app, pid, times[0].value, nc._owner_query()(hwnd, None))
        finally:
            self.kernel.CloseHandle(handle)

    def front(self):
        return self.user.GetForegroundWindow()

    def target_thread(self, hwnd):
        return nc._owner_query()(hwnd, None)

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
        self._windows = {}
        self.grants = set()
        self.paused = False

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
        self.open = True
        return self

    def __exit__(self, *args):
        self.open = False
        self.grants.clear()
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
        return self.backend.native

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

    def windows(self, app):
        self.ready()
        with self.timed("lookup"):
            return self.backend.native.windows(app)

    def window(self, window, app, pid, *, depth=16, title=None):
        self.ready()
        check(type(window) is str and re.fullmatch(r"w-[1-9][0-9]*",window)
              and type(pid) is int and pid>0 and type(app) is str and re.fullmatch(r"[^/\\\x00]+\.exe",app,re.I)
              and type(depth) is int and 1<=depth<=64, "need a window ID, EXE, PID and depth")
        check(title is None or type(title) is str, "invalid document title")
        scope = self.backend.identity(window, app, pid)
        check(self.instances.setdefault(window,scope)==scope,"window identity changed","window_changed")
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
              and set(actions)<=FOREGROUND|{"activate"}, "explicit foreground grant required", "permission")
        window.verify()
        for a in actions:
            self.grants.add((scope, window.grant_key(scope), a))

    def resume(self, *, inspected=False):
        self.ready()
        check(inspected is True, "confirm independent inspection", "permission")
        self.paused = False
        for win in self._windows.values():
            win._editor_sample = None


def _backoff(end, seconds, message):
    remaining = end-time.monotonic()
    check(remaining>0, message, "timeout")
    time.sleep(min(remaining,seconds))


class Window:
    def __init__(self, task, scope, depth, title):
        self.title = title
        self.task, self.scope, self.depth = task, scope, depth
        self.hwnd = int(scope[0][2:])
        self.backend = task.backend
        self.generation = 0
        self.latest = None
        self._subroots = {}
        self._editor_sample = None

    def wait_editor(self, where, expected, *, timeout_ms=5000):
        """Read-only startup wait for a delayed Chromium plain editor. No write reference."""
        jobs = self.task.queue()
        jobs.wait_editor("ready", self, where, expected, timeout_ms=timeout_ms)
        return jobs.run()["ready"]

    def verify(self):
        self.task.ready()
        check(self.backend.identity(*self.scope[:3])==self.scope, "window or process changed", "window_changed")

    def grant_key(self, scope):
        return {"window":(self.scope,self.title), "app":self.scope[1:4], "task":None}[scope]

    def _approved(self, action):
        check(any((s,self.grant_key(s),action) in self.task.grants for s in ("window","app","task")),
              "no current foreground authorization", "permission")

    def inspect(self, *, depth=None, subtree=None, timeout_ms=3000):
        self.verify()
        depth = self.depth if depth is None else depth
        check(type(depth) is int and 1<=depth<=64, "depth must be 1..64")
        root = key = None
        if subtree is not None:
            check(self.latest is not None and self.latest.root is None, "first observe the full window")
            View._validate(subtree)
            key = digest(subtree)
            if key in self._subroots:
                self.task.counts["root_cache_hits"] += 1
                root, fingerprint = self._subroots[key]
            else:
                path = self.latest._one(subtree, full=True)
                root = self.latest._ref(path)
                n = self.latest._values(path)
                fingerprint = (n["id_kind"], n["id"], n["role"], n["name"])
                if len(self._subroots) >= 64:
                    self._subroots.pop(next(iter(self._subroots)))
                self._subroots[key] = (root, fingerprint)
        with self.task.timed("snapshot"):
            try:
                data = self.backend.snapshot(self.hwnd, depth, root, _timeout(timeout_ms))
            except TaskError:
                raise
            except (ValueError, OSError) as exc:
                raise TaskError(_native_error(exc), "native observation failed") from exc
        self.verify()
        check(data.get("app")==self.scope[1] and (data.get("window") or {}).get("id")==self.scope[0]
              and not data.get("identity_unproven"), "snapshot owner mismatch", "window_changed")
        check(self.title is None or data["window"].get("title")==self.title,
              "document title changed", "window_changed")
        self.generation += 1
        view = View(data, self.scope, depth, self.generation, key)
        if root is None:
            self._subroots.clear()
            self.latest = view
            self.task.counts["full_snapshots"] += 1
        else:
            n = view._values(())
            self.task.counts["local_snapshots"] += 1
            if fingerprint != (n["id_kind"], n["id"], n["role"], n["name"]):
                self.latest = None
                self._subroots.clear()
                raise TaskError("window_changed", "subtree identity changed")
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

    def wait(self, where, predicate, *, timeout_ms=3000, subtree=None):
        """Predicate receives a fresh projected node. No action is ever repeated."""
        end = time.monotonic()+_timeout(timeout_ms)/1000
        delay = .012
        last = "condition not satisfied"
        while True:
            left = int((end-time.monotonic())*1000)
            check(left>0, last, "timeout")
            try:
                view = self.inspect(timeout_ms=left,subtree=subtree)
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

    def activate(self):
        """Explicit handoff only. No focus forcing, retry or automatic switch back."""
        try:
            with _exclusive():
                return self._activate()
        except TaskError as e:
            if e.code in {"input_conflict", "window_changed"}:
                self.task.paused = True
            raise

    def _activate(self):
        self.verify()
        self._approved("activate")
        check(self.task.write and not self.task.paused, "task paused or read-only", "permission")
        if self.title is not None:
            self.inspect()
        if self.backend.front()!=self.hwnd:
            tick = self.backend.input_tick()
            check(self.backend.activate(self.hwnd) and self.backend.front()==self.hwnd,
                  "activation not confirmed", "unavailable")
            self.task.counts["focus_changes"] += 1
            self.verify()
            if tick!=self.backend.input_tick():
                self.task.paused = True
                raise TaskError("input_conflict", "input during activation", delivery="unknown")
        return self.inspect()

    @contextmanager
    def _guard(self, headed):
        try:
            with _exclusive(), self._watch(headed) as check_now:
                yield check_now
        except TaskError as exc:
            if exc.code in {"input_conflict", "window_changed"}:
                self.task.paused = True
            raise

    @contextmanager
    def _watch(self, headed):
        self.verify()
        start = self.backend.front()
        check(start and (start==self.hwnd)==headed, "check current foreground window", "input_conflict")
        tick = self.backend.input_tick() if headed else None
        conflict = threading.Event()
        done = threading.Event()

        def sample():
            try:
                if self.backend.front()!=start:
                    conflict.set()
                    self.task.counts["focus_changes"] += 1
                elif hasattr(self.backend,"target_thread") and self.backend.target_thread(self.hwnd)!=self.scope[-1]:
                    conflict.set()
                elif headed and self.backend.input_tick()!=tick:
                    conflict.set()
            except Exception:
                conflict.set()

        def watch():
            while not done.wait(.008):
                sample()
                if conflict.is_set():
                    return

        def check_now():
            if not conflict.is_set():
                sample()
            if conflict.is_set():
                self.task.paused = True
                raise TaskError("input_conflict", "foreground or input changed")
            self.verify()

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        try:
            yield check_now
            check_now()
        finally:
            done.set()
            watcher.join()
            if conflict.is_set():
                self.task.paused = True

    def perform(self, where, verb, *, mode="read", value=None, expected=None,
                plain=False, verify=None, observe=None, timeout_ms=3000, before_send=None, local=None,
                _saving=None):
        """A fresh unique match per write. Returns a receipt or raises TaskError."""
        sent = ack = False
        delivery = {}
        t = self.task
        try:
            check(mode in {"read","background","foreground"}, "choose one operating mode")
            check(mode=="read" or (t.write and not t.paused), "read-only or paused task", "permission")
            headed = mode=="foreground"
            if headed:
                self._approved(verb)
            if observe is not None:
                View._validate(observe)
                check(observe and (verb!="set_value" or observe==where), "confirm the edited field")
            check(local is None or type(local) is bool, "explicit local verification option")
            probe = None
            eligible = (mode=="background" and verb=="set_value" and verify is None and observe is None
                        and plain is True and getattr(self.backend, "local_fields", False))
            if local is True:
                check(eligible, "local verification requires an exact background plain edit", "unsupported")
            a = _make_action(verb, value)
            with self._guard(headed) if mode!="read" else _readonly_guard(self) as guard:
                if (eligible and getattr(self.backend,"direct_fields",False) and before_send is None
                        and (local is True or (local is None and type(where) is dict
                        and where.get("id") and where.get("role")=="textfield"
                        and set(where) - {"within"} == {"id","role","name"}
                        and (not "within" in where or type(where["within"]) is dict
                             and set(where["within"])=={"name"})))):
                    from desktop_series import _direct_edit
                    direct = _direct_edit(self,where,expected,value,guard,timeout_ms,_saving,delivery)
                    if direct is not None:
                        if direct["status"]=="verified":
                            t.counts["background_verified"] += 1
                        return direct
                view = self.inspect(timeout_ms=timeout_ms)
                with t.timed("locate"):
                    path = view._one(where,full=True)
                    node = view._values(path)
                    ref = view._ref(path)
                    chain = [*_ancestors(view._nodes, path), view._nodes[path]]
                    check(not any(_protected(n) for n in chain), "protected control", "permission")
                    check(node["visible"] and not any(BLOCKED.intersection(n.get("states",())) for n in chain),
                          "control not available", "unavailable")
                    if verb=="set_value":
                        check(plain is True and isinstance(expected,str) and isinstance(node["value"],str)
                              and node["editable"] and node["role"] in {"textfield","text_field","textbox","edit",
                                                                       "search_field","searchbox","combobox"}
                              and not view._nodes[path].get("children") and "\ufffc" not in node["value"]
                              and "\ufffc" not in value,
                              "plain leaf and readable old value required", "unsupported")
                        check(node["value"]==expected, "text changed", "window_changed")
                        check("value" not in where, "use a stable selector independent of the old value")
                        if value==expected:
                            return dict(status="already", delivery="not_sent")
                    if headed and verb in ("click","double_click","right_click","scroll"):
                        check(node["bounds"] is not None and _inside(node["bounds"],view._values(())["bounds"]),
                              "foreground pointer target outside the observed window", "unavailable")
                    if verb=="key":
                        check(node["focused"], "keys require the exact focused item", "unavailable")
                    if verb in ("focus","double_click","key") and mode=="background":
                        raise TaskError("unsupported","requires explicit foreground mode")
                    if verb=="select":
                        check(bool(value) and ("Select" in node["actions"] or node["role"] in
                              {"list_item","listitem","combobox","combo_box","list","option","tab"}),
                              "no selection interface", "unsupported")
                    if (mode=="background" and verb=="select" and "collapsed" in node["states"]
                            and "haspopup" in node["states"]):
                        raise TaskError("unsupported","collapsed popup may require foreground interaction")
                    if _saving is not None:
                        check(_saving.win is self and node["id"] == _saving.probe["id"]
                              and node["role"]=="textfield" and "SetValue" in node["actions"],
                              "saved editor mismatch", "unsupported")
                        _saving.arm(view)
                    if mode=="read":
                        return dict(status="planned", delivery="not_sent", node={k:node[k] for k in DEFAULT_FIELDS})
                    if verify is None:
                        check(verb in {"set_value","select","check","uncheck","expand","collapse","focus"},
                              "supply an independent result check")
                    else:
                        check(callable(verify), "verification callback required")
                if local is True or (eligible and local is None and set(where) in (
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
                guard()
                if before_send is not None:
                    before_send()
                    guard()
                    if probe is not None:
                        check(_fields(self,[probe])[0] == local_before, "field changed in callback",
                              "window_changed")
                        guard()
                with t.timed("action"):
                    t.counts[mode] += 1
                    sent = True
                    if probe is not None:
                        self.latest = None
                        self._subroots.clear()
                    result = self.backend.send(self.scope,ref,a,headed)
                    check(isinstance(result,dict), "missing native receipt", "unknown")
                    ack = True
                guard()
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
                    if probe is not None:
                        _confirm(self,probe,local_before,value,guard,timeout_ms,result)
                    else:
                        self.wait(observe or where, verified, timeout_ms=timeout_ms)
                    guard()
            t.counts[mode+"_verified"] += 1
            return dict(status="verified", delivery="confirmed", mode=mode)
        except Exception as exc:
            sent = sent or delivery.get("sent")
            ack = ack or delivery.get("ack")
            if sent:
                t.paused = True
                code = ("input_conflict" if isinstance(exc,TaskError) and exc.code=="input_conflict"
                        else "verification_failed" if ack else "unknown")
                details = dict(delivery="acknowledged" if ack else "unknown", recheck_before_retry=True,
                               cause=exc.code if isinstance(exc,TaskError) else _native_error(exc))
                if isinstance(exc, TaskError) and "editor_state" in exc.info:
                    details["editor_state"] = exc.info["editor_state"]
                error = TaskError(code, "inspect state before any further write", **details)
            elif isinstance(exc, TaskError):
                error = exc
            else:
                error = TaskError(_native_error(exc), "native preflight failed")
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
