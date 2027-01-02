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

import native_controls as nc
from background_controls import background_risk, is_virtualized, omitted_children
from desktop_receipt import Receipt
from desktop_identity import runtime_chain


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


# The Windows adapter projects UIA ListItem as option, and a selectable
# List as listbox. A projected role alone never proves a UIA control type.
_LIST_ROWS = ("option", "listitem", "list_item")


def _list_viewport(view, path, node):
    """Check both the exposed state and the clipping ancestors of a semantic list row."""
    view._require_global()
    check(view.root is None and not view.partial and len(path) >= 2
          and node["role"] in _LIST_ROWS and node["parent_role"] in ("list", "listbox")
          and node["id_kind"] == "automation_id" and node["id"] == node["automation_id"]
          and node["id"] and view._find({"id":node["id"]}) == (path,)
          and "ScrollTo" in node["actions"], "unproven list row", "unavailable")
    chain = [view._nodes[path[:i]] for i in range(len(path)+1)]
    check(path not in view._redacted and not any(_protected(n) for n in chain),
          "protected list item", "permission")
    for index, current in enumerate(chain):
        flags = current.get("states", [])
        check(type(flags) is list and all(type(v) is str for v in flags)
              and not {"disabled","hidden","collapsed","haspopup"}.intersection(flags)
              and (index == len(path) or
                   ("offscreen" not in flags and current.get("visible") is not False)),
              "unusable list or item", "unavailable")
    # ABI 7 omits empty state vectors. Absence cannot prove visibility.
    # A successful write also requires the independent UIA read in Receipt.
    viewport = _box(chain[-2].get("bounds"))
    # An offscreen row still needs a fully observable *list*. Reject any
    # unknown or clipping ancestor before planning, sending or confirming.
    check(all(_inside(viewport, _box(parent.get("bounds"))) for parent in chain[:-2]),
          "missing or clipped list bounds", "unavailable")
    if "offscreen" in node["states"]:
        check(not _inside(node["bounds"], viewport), "contradictory item geometry", "unavailable")
        return False
    return (node["visible"] and chain[-1].get("visible") is not False
            and _inside(node["bounds"], viewport))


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


_ADVERTISED = {"click":"Click", "check":"Toggle", "uncheck":"Toggle", "select":"Select",
               "set_value":"SetValue", "focus":"SetFocus", "expand":"Expand", "collapse":"Collapse",
               "right_click":"RightClick", "scroll":"Scroll", "scroll_to":"ScrollTo"}
_HELD = frozenset(("key_down", "key_up", "mouse_down", "mouse_up", "key-down", "key-up",
                   "mouse-down", "mouse-up", "mousedown", "mouseup", "keydown", "keyup"))


def _route(node, verb, mode, ready, value):
    """One side-effect-free decision for reference probes and actual sends."""
    marker = _ADVERTISED.get(verb)
    advertised = None if marker is None or node["available_actions"] is None else marker in node["actions"]

    def decision(status, code, *, supported=True, allowed=None):
        return dict(status=status, code=code, advertised=advertised, adapter_supported=supported,
                    window_ready=ready, policy_checked=allowed is not None, policy_allowed=allowed,
                    native_check_pending=status=="available")

    if mode == "background" and verb in ("focus", "double_click", "key"):
        return decision("unsupported", "foreground_only", supported=False)
    if not ready:
        return decision("policy_denied", "input_conflict", allowed=False)
    if mode == "foreground" and verb in POINTER_ACTIONS:
        return decision("insufficient_evidence", "physical_hit_unverified")
    if type(node["role"]) is not str or not node["role"].strip():
        return decision("insufficient_evidence", "role_unavailable")
    if mode == "background":
        risk = background_risk(node["role"], node["name"], node["states"], node["actions"], verb)
        if risk:
            return decision("policy_denied", risk, allowed=False)
    if verb in ("check", "uncheck") and (node["role"] not in ("checkbox", "switch")
            or {"mixed", "indeterminate"}.intersection(node["states"])):
        return decision("insufficient_evidence", "toggle_state")
    if marker is not None and not advertised:
        return decision("insufficient_evidence", "action_not_advertised")
    if mode == "background":
        role = node["role"].lower().replace("_", "")
        if verb == "scroll_to" and role == "treeitem":
            # Win32 ScrollIntoView can activate its owner. The normalized
            # role alone cannot distinguish this provider from a WPF item.
            return decision("insufficient_evidence", "scroll_provider_unverified")
        if (verb == "select" and "collapsed" in node["states"]
                and not (role == "treeitem" and node["name"] == value)):
            return decision("insufficient_evidence", "selection_route_unverified")
    return decision("available", "preflight_only", allowed=True)


def _require_route(node, verb, mode, value):
    # _watch already checked the current foreground, and continues to do so.
    route = _route(node, verb, mode, True, value)
    if route["status"] != "available":
        code = route["status"]
        raise TaskError("unavailable" if code=="insufficient_evidence" else code,
                        "reference route refused before dispatch", evidence=route["code"], route=route)


_NAVIGATION = {"pageup", "pagedown", *(f"f{i}" for i in range(1,13) if i != 2)}


def _navigation(verb, value):
    return (verb == "key" and type(value) is str
            and value.lower().rsplit("+",1)[-1] in _NAVIGATION)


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
        check(not (key == "escape" and {"ctrl", "shift"}.issubset(mods))
              and not (key == "f4" and {"alt","ctrl"}.intersection(mods)),
              "system shortcut", "policy_denied", evidence="blocked_shortcut")
        check(len(mods)==len(set(mods)) and set(mods) <= {"ctrl","shift","alt"}
              and (key in _NAVIGATION or
                   re.fullmatch(r"[a-z0-9]|enter|escape|space|tab|up|down|left|right|home|end|f2", key))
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
            self.user.GetWindowTextW.argtypes = [p, C.c_wchar_p, C.c_int]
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

    def keyboard_focus(self, scope):
        """Check this foreground GUI thread, not an arbitrary global input target."""
        from background_controls import _GuiThreadInfo
        hwnd = int(scope[0][2:])
        state = _GuiThreadInfo(C.sizeof(_GuiThreadInfo))
        query = self.user.GetGUIThreadInfo
        query.argtypes = (C.c_uint32, C.POINTER(_GuiThreadInfo))
        key = self.user.GetAsyncKeyState
        key.argtypes, key.restype = (C.c_int,), C.c_int16
        owner = self.user.GetAncestor
        owner.argtypes, owner.restype = (C.c_void_p, C.c_uint32), C.c_void_p
        check(query(scope[-1], C.byref(state)) and state.focus, "keyboard focus unavailable", "unavailable")
        check(state.active == hwnd and owner(state.focus, 2) == hwnd
              and not (state.flags & 0x1e or state.menu or state.capture or state.move)
              and not any(key(vk) & 0x8000 for vk in (1,2,4,5,6,16,17,18,91,92)),
              "keyboard interaction in progress", "input_conflict", conflict_reason="keyboard_busy")
        pid = C.c_uint32()
        tid = nc._owner_query()(state.focus, C.byref(pid))
        check((pid.value,tid) == (scope[2],scope[-1]), "foreign keyboard focus", "unavailable")
        return state.focus

    def activate(self, hwnd):
        return bool(self.user.SetForegroundWindow(hwnd))

    def snapshot(self, hwnd, depth, root, ms):
        return self.native._read("snapshot", self.observe, hwnd, depth, root.encode() if root else None, ms)

    def list_identity(self, view, path, remaining):
        item = view._values(path)
        return runtime_chain(int(view.scope[0][2:]), view.scope[2], item["automation_id"],
                             item["name"], remaining, list_offscreen="offscreen" in item["states"])

    def control_identity(self, view, path, remaining):
        node = view._values(path)
        key = node["automation_id"]
        selector = {"id": key} if key else {"name": node["name"]}
        check((key or node["name"]) and view._find(selector) == (path,),
              "no unique control key for a callback", "unavailable")
        return runtime_chain(int(view.scope[0][2:]), view.scope[2], key, node["name"], remaining)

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
        self._retired = set()
        self._listed = {}
        self._windows = {}
        self._observations = {}
        self._observed_titles = {}
        self._virtualized = set()
        self._pending_recovery = None
        self._pending_steps = None
        self.grants = set()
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
        else:
            self._observations.pop(hwnd, None)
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
        self.open = True
        return self

    def __exit__(self, *args):
        self.open = False
        self._interruption = None
        self._last_receipt = None
        self.grants.clear()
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
            return self._window_rows(app)

    def _window_rows(self, app, *, exact=False):
        # Only a successful list is evidence of disappearance. Include direct
        # bindings that have never been through exact_windows().
        watched = set(self._listed.get(app.casefold(), ()))
        for receipt in (self._interruption, self._guarded):
            if receipt and receipt.identity[0][1].casefold() == app.casefold():
                watched.add(receipt.identity[0][0])
        try:
            rows = self.backend.native.windows(app, exact=True) if exact else self.backend.native.windows(app)
            listed = {r["window_id"] for r in rows}
            check(len(listed) == len(rows), "duplicate exact window", "ambiguous")
        except (ValueError, OSError):
            for wid in watched:
                self._invalidate_observations(int(wid[2:]))
            raise
        for wid in watched - listed:
            self._retired.add(wid)
            self._retire_action(int(wid[2:]))
        for row in rows:
            wid = row["window_id"]
            hwnd = int(wid[2:])
            self._note_title(hwnd, row.get("title"))
            bound = self.instances.get(wid)
            if bound and (row["pid"] != bound[2] or row["app"].casefold() != bound[1].casefold()):
                self._retire_action(hwnd)
        return rows

    def _note_title(self, hwnd, observed):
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
        self.ready()
        try:
            with self.timed("lookup"):
                rows = self._window_rows(app, exact=True)
                seen = {}
                for row in rows:
                    wid = row["window_id"]
                    with self._identity_check(int(wid[2:])):
                        check(wid not in self._retired, "window reappeared", "window_changed")
                        scope = self.backend.identity(wid, row["app"], row["pid"])
                        token = row.get("process_instance")
                        stamp = type(token) is str and re.fullmatch(r"windows-proc-v1:([0-9]{1,13}):([0-9]{1,7})", token)
                        check(scope[-1] and self.instances.get(wid, scope) == scope,
                              "stale window or process", "window_changed")
                        check(stamp, "incomplete process identity", "unavailable")
                        check(int(stamp[1])*10000000 + int(stamp[2]) == scope[3],
                              "stale window or process", "window_changed")
                    row["thread_id"] = scope[-1]
                    seen[wid] = scope
                self._listed[app.casefold()] = set(seen)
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
        keys = ("window_id", "app", "pid", "thread_id", "process_instance", "title")
        matches = [r for r in self.exact_windows(record["app"]) if all(r[k] == record.get(k) for k in keys)]
        check(len(matches)==1, "exact window changed", "window_changed")
        row, = matches
        check(row["accessible"], "no accessibility evidence", "unavailable")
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
            scope = self.backend.identity(window, app, pid)
            check(window not in self._retired and self.instances.setdefault(window,scope)==scope,
                  "window identity changed","window_changed")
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

    def _pending_info(self):
        if self._pending_recovery is None:
            return {}
        return dict(previous_delivery="unknown", request_delivery="not_sent", recheck_before_retry=True)

    def _needs_reconciliation(self):
        active = self._interruption
        return active is not None and active.started and active.goal is not None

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

    def wait_editor(self, where, expected, *, timeout_ms=5000):
        """Read-only startup wait for a delayed Chromium plain editor. No write reference."""
        jobs = self.task.queue()
        jobs.wait_editor("ready", self, where, expected, timeout_ms=timeout_ms)
        return jobs.run()["ready"]

    def verify(self):
        self.task.ready()
        with self.task._identity_check(self.hwnd):
            check(self.scope[0] not in self.task._retired and self.backend.identity(*self.scope[:3])==self.scope,
                  "window or process changed", "window_changed")

    def _dispatch_identity(self):
        """Recheck the bound document outside the DLL's non-reentrant action lease."""
        self.verify()
        if self.title is None:
            return
        try:
            wid, app, pid = self.scope[:3]
            rows = self.task.exact_windows(app) if self._exact else self.task.windows(app)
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
        if self.title is not None:
            with self.task._identity_check(self.hwnd):
                check(self.backend.window_title(self.hwnd) == self.title, "document changed", "window_changed")

    def process_surfaces(self):
        """Read PID-scoped candidates. This is not proof that a surface belongs to this window."""
        self.verify()
        try:
            with self.task.timed("surfaces"):
                items = self.backend.native._surfaces(self.scope[2])
        except (ValueError, OSError) as exc:
            raise TaskError(_native_error(exc), "surface enumeration failed") from exc
        self.verify()
        return dict(scope="process", pid=self.scope[2], owner_window=None, items=items)

    def grant_key(self, scope):
        return {"window":(self.scope,self.title), "app":self.scope[1:4], "task":None}[scope]

    def _approved(self, action):
        check(any((s,self.grant_key(s),action) in self.task.grants for s in ("window","app","task")),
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

    def inspect(self, *, depth=None, subtree=None, timeout_ms=3000):
        self.verify()
        depth = self.depth if depth is None else depth
        check(type(depth) is int and 1<=depth<=64, "depth must be 1..64")
        root = key = None
        observations = self.task._observations
        if subtree is not None:
            check(self.latest is not None and self.latest.root is None, "first observe the full window")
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
        context = self._interaction_context() if root is None else None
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
            if type(title) is str:
                self.task._note_title(self.hwnd, title)
            # A positive mismatch is terminal even if the rest of the snapshot
            # is incomplete. Missing evidence by itself only blocks this read.
            complete = not data.get("identity_unproven")
            for field, expected in ((data.get("app"), self.scope[1]), (owner.get("id"), self.scope[0]),
                                    (owner.get("pid", self.scope[2]), self.scope[2]),
                                    (owner.get("thread_id", self.scope[-1]), self.scope[-1])):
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
    def _guard(self, headed, receipt=None, *, reviewing=False):
        try:
            with _exclusive():
                self.task._guarded = receipt
                try:
                    with self._watch(headed, receipt, reviewing=reviewing) as check_now:
                        yield check_now
                finally:
                    self.task._guarded = None
        except TaskError as exc:
            if exc.code in {"input_conflict", "window_changed"}:
                self.task.paused = True
            raise

    @contextmanager
    def _watch(self, headed, receipt=None, *, reviewing=False):
        self.verify()
        monitor_input = headed or reviewing or (receipt is not None and (
            receipt.clearing or receipt.toggle is not None or receipt.verb == "scroll_to"))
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
                changed = (hasattr(self.backend,"target_thread")
                           and self.backend.target_thread(self.hwnd)!=self.scope[-1])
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
                if first["signal"][0]=="foreground_changed":
                    self.task.counts["focus_changes"] += 1
        check_now()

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

    def scroll_to(self, where, *, mode="read", timeout_ms=3000):
        """Bring one uniquely identified list item into view without activating its window."""
        return self.perform(where, "scroll_to", mode=mode, timeout_ms=timeout_ms)

    def _revealable(self, where):
        return bool(self.title and set(where) in ({"id", "role"}, {"id", "role", "name"})
                    and where["id"] and where["role"] in _LIST_ROWS
                    and callable(getattr(self.backend, "list_identity", None)))

    def _key_target(self, where):
        View._validate(where)
        check(self.title and set(where) in ({"id","role"}, {"id","role","name"})
              and where["id"] and where["role"], "bind the document and focused control",
              "unavailable", evidence="keyboard_target")
        check(callable(getattr(self.backend,"keyboard_focus",None))
              and callable(getattr(self.backend,"window_title",None))
              and callable(getattr(self.backend,"control_identity",None)),
              "need independent focus evidence", "unavailable", evidence="keyboard_focus")

    def _key_proof(self, view, path, record, guard):
        guard()
        record.remaining(for_dispatch=True)
        chain = self._callback_identity(view, path, record.remaining)
        focus = self.backend.keyboard_focus(self.scope)
        check(type(focus) is int and focus > 0 and view._current(),
              "missing target identity", "unavailable")
        guard()
        record.remaining(for_dispatch=True)
        return chain,focus

    def _clear_request(self, where, mode, value, expected, plain, panel):
        """The same exact target and policy for individual, batched and actual clears."""
        check(mode in ("read","background") and panel is None and value is None,
              "clear is a standalone background action without a replacement value",
              "policy_denied", evidence="clear_route")
        View._validate(where)
        check(self.title and set(where) in ({"id","role"},{"id","role","name"})
              and where["id"] and where["role"], "bind the document, ID and role",
              "unavailable", evidence="clear_target")
        check(plain is True and type(expected) is str,
              "declare plain text and provide the expected value", "unavailable",
              evidence="plain_precondition")

    def capability(self, where, verb, *, mode="background", value=None, expected=None,
                   plain=False, timeout_ms=3000, field_panel=None):
        """Single explicit route. Always take a fresh observation for an eligible probe."""
        return self._capability(where, verb, mode=mode, value=value, expected=expected,
                                plain=plain, timeout_ms=timeout_ms, field_panel=field_panel)

    def _capability(self, where, verb, *, mode="background", value=None, expected=None,
                    plain=False, timeout_ms=3000, field_panel=None, batch=None):
        """Read-only preflight for one explicit route. Never grant, activate, send or switch."""
        def result(status, code, **details):
            facts = dict(advertised=None, adapter_supported=None, policy_checked=False,
                         policy_allowed=None, window_ready=None, native_check_pending=False)
            facts.update(details)
            return dict(status=status, code=code, mode=mode, probe_delivery="not_sent",
                        delivery="unknown" if status=="unknown" else "not_sent", **facts)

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
            if type(verb) is str and verb in _HELD:
                return result("policy_denied", "held_input", policy_checked=True, policy_allowed=False)
            flipping = type(verb) is str and verb == "toggle"
            if flipping:
                from desktop_series import _Toggle
                _Toggle.request(self, where, mode, value, expected, plain, field_panel)
                verb = _Toggle.wire(expected)
            clearing = type(verb) is str and verb == "clear"
            if clearing:
                self._clear_request(where, mode, value, expected, plain, field_panel)
                verb, value = "set_value", ""
            if type(verb) is not str or verb not in KINDS:
                return result("unsupported", "verb", adapter_supported=False)
            if _navigation(verb, value):
                _make_action(verb, value)
                self._key_target(where)
            if mode == "foreground":
                self._approved(verb)
                if field_panel is not None:
                    return result("insufficient_evidence", "background_field_required")
            if batch is None:
                end = time.monotonic() + _timeout(timeout_ms)/1000
                self.perform(where, "clear" if clearing else "toggle" if flipping else verb, mode="read",
                             value=None if clearing else value, expected=expected, plain=plain,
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
                _, node, _ = self._resolve(view, where, verb, value, expected, plain,
                                           clearing=clearing, flipping=flipping, reveal=True)
            if mode == "read":
                return result("planned", "preview_only")
            if batch is None:
                front = self.backend.front()
                check(time.monotonic() <= end, "preflight deadline", "timeout")
            else:
                front = view._context[0]
            ready = bool(front) and (front == self.hwnd) == (mode == "foreground")
            semantic_scroll = verb == "scroll_to" and self._revealable(where)
            if semantic_scroll and (mode != "background" or plain or expected is not None):
                return result("policy_denied", "background_list_target_required",
                              policy_checked=True, policy_allowed=False)
            route = _route(node, verb, mode, ready, value)
            if not ready and batch is None:
                task._invalidate_observations()
            if route["status"] == "available":
                route.update(observation=view.observation,
                             requires_verifier=verb in ("click", "right_click", "scroll", "key")
                             or (verb == "scroll_to" and not semantic_scroll))
            return result(**route)
        except (ValueError, OSError, KeyError, TypeError, AttributeError, C.ArgumentError) as exc:
            code = _native_error(exc) if isinstance(exc, (ValueError, OSError)) else "unavailable"
            if batch is not None and code == "window_changed":
                # Match perform(read)'s identity barrier, never return an earlier green row.
                task.paused = True
                raise
            if isinstance(exc, TaskError) and "evidence" in exc.info:
                if code == "policy_denied":
                    return result(code, exc.info["evidence"], policy_checked=True, policy_allowed=False)
                return result("insufficient_evidence", exc.info["evidence"])
            status = {"permission":"permission", "policy_denied":"policy_denied", "unknown":"unknown",
                      "input_conflict":"policy_denied", "unsupported":"unsupported"}.get(code)
            return result(status or "insufficient_evidence", code, recheck_before_retry=code=="unknown")

    def _resolve(self, view, where, verb, value, expected, plain, *,
                 panel=False, clearing=False, flipping=False, reveal=False):
        """Shared target evidence. A projected node is never a write authorization."""
        path = view._one(where,full=True)
        node = view._values(path)
        chain = [*_ancestors(view._nodes, path), view._nodes[path]]
        check(not any(_protected(n) for n in chain), "protected control", "permission")
        ref = view._ref(path)
        if verb == "scroll_to" and reveal and self._revealable(where):
            # A bound semantic list item can be outside its viewport. No other
            # action, legacy callback or hidden ancestor inherits this exception.
            check(_list_viewport(view, path, node) is node["visible"],
                  "inconsistent list item visibility", "unavailable")
        else:
            check(node["visible"] and not any(BLOCKED.intersection(n.get("states",())) for n in chain),
                  "control not available", "unavailable")
        if not panel:
            view._require_global()
        if flipping:
            from desktop_series import _Toggle
            check(_Toggle.projected(view, path, node) is expected, "checkbox changed", "window_changed")
        if clearing:
            check(node["id_kind"] and view._one({"id":where["id"]}, full=True) == path,
                  "need one independent field ID", "unavailable", evidence="clear_target")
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
            if _navigation(verb, value):
                check(node["id_kind"] and view._one({"id":node["id"]}, full=True)==path
                      and view._find({"focused":True}) == (path,),
                      "require one stable focus ID", "unavailable")
        if verb=="select":
            check(bool(value) and ("Select" in node["actions"] or node["role"] in
                  {"list_item","listitem","combobox","combo_box","list","option","tab"}),
                  "no selection interface", "unsupported")
        return path, node, ref

    def _callback_identity(self, view, path, remaining, *, list_item=False):
        """A qualified ref or matching projection alone cannot survive a journal hook."""
        read = getattr(self.backend, "list_identity" if list_item else "control_identity", None)
        check(callable(read), "no runtime control identity", "unavailable")
        chain = read(view, path, remaining)
        check(type(chain) is tuple and len(path)+1 <= len(chain) <= 65
              and all(type(key) is tuple and 1 <= len(key) <= 128
                      and all(type(n) is int for n in key) for key in chain)
              and len(set(chain)) == len(chain), "unverified runtime ancestry", "unavailable")
        return chain

    def perform(self, where, verb, *, mode="read", value=None, expected=None,
                plain=False, verify=None, observe=None, timeout_ms=3000, before_send=None, local=None,
                field_panel=None, _saving=None, expect=None):
        """A fresh unique match per write. Returns a receipt or raises TaskError."""
        t = self.task
        t.ready()
        was_paused = t.paused
        # The bundled Windows implementation of Clear is precisely SetValue("").
        # Keep the wire verb on the receipt so a different native action cannot count.
        action = "set_value" if type(verb) is str and verb == "clear" else verb
        if type(verb) is str and verb == "toggle":
            from desktop_series import _Toggle
            action = _Toggle.wire(expected)
        record = None if mode=="read" else Receipt(self,mode,action)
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
            # A built-in action can declare its own goal inside _perform.
            if record.goal is not None:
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
            check(not (type(verb) is str and verb in _HELD), "held input is forbidden",
                  "policy_denied", evidence="held_input")
            flipping = type(verb) is str and verb == "toggle"
            if flipping:
                from desktop_series import _Toggle
                _Toggle.request(self, where, mode, value, expected, plain, field_panel)
                verb = _Toggle.wire(expected)
            clearing = type(verb) is str and verb == "clear"
            if clearing:
                self._clear_request(where, mode, value, expected, plain, field_panel)
                check(all(option is None for option in (verify, observe, before_send, local, _saving, expect)),
                      "clear supplies its own exact postcondition", "policy_denied")
                verb, value = "set_value", ""
                if mode != "read":
                    expect = {"value":""}
            if flipping:
                check(all(option is None for option in (verify, observe, before_send, local, _saving, expect)),
                      "toggle supplies its own exact postcondition", "policy_denied")
                if mode != "read":
                    expect = {}  # Internal goal only. User predicates still require positive evidence.
            revealing = (verb == "scroll_to" and self._revealable(where)
                         and verify is None and before_send is None and observe is None)
            if revealing and mode != "read":
                check(mode == "background" and not plain and expected is None
                      and (expect is None or type(expect) is dict and set(expect) == {"visible"}
                           and expect["visible"] is True),
                      "only semantic background reveal is supported", "policy_denied")
                expect = {"visible":True}
            if expect is not None:
                check(record is not None and verify is None and before_send is None and local is None
                      and field_panel is None and _saving is None and not t.counts["save_pending"],
                      "declared effects require a standalone write without callbacks or pending saves")
                if flipping:
                    record.plan_toggle(where, expected, timeout_ms)
                else:
                    record.plan(where, observe, expect, value, timeout_ms)
            navigation = _navigation(verb, value)
            if navigation:
                _make_action(verb, value)
                self._key_target(where)
                check(mode!="background", "foreground only", "unsupported")
                check(mode=="read" or expect is not None,
                      "declare the keyboard effect", "policy_denied")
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
            refresh = before_send is not None and mode != "read"
            cutoff = time.perf_counter() + _timeout(timeout_ms)/1000 if refresh else None

            def remaining():
                if cutoff is None:
                    return timeout_ms
                left = math.ceil((cutoff - time.perf_counter()) * 1000)
                check(left > 0, "callback deadline", "timeout")
                return min(timeout_ms, left)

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
                view = self.inspect(timeout_ms=record.remaining() if expect is not None else remaining())
                with t.timed("locate"):
                    path, node, ref = self._resolve(view, where, verb, value, expected, plain,
                                                    panel=field_panel is not None, clearing=clearing, flipping=flipping,
                                                    reveal=revealing)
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
                    if mode != "read":
                        _require_route(node, verb, mode, value)
                    if headed and verb in POINTER_ACTIONS:
                        check(node["bounds"] is not None and _inside(node["bounds"],view._values(())["bounds"]),
                              "foreground pointer target outside the observed window", "unavailable")
                    if _saving is not None:
                        check(_saving.win is self and node["id"] == _saving.probe["id"]
                              and node["role"]=="textfield" and "SetValue" in node["actions"],
                              "saved editor mismatch", "unsupported")
                        _saving.arm(view)
                    if mode=="read":
                        return dict(status="planned", delivery="not_sent", node={k:node[k] for k in DEFAULT_FIELDS})
                    if expect is not None:
                        if revealing and node["visible"]:
                            record.before(view, where, guard, unchanged=True)
                            guard()
                            record.remaining()
                            return dict(status="already", delivery="not_sent")
                        record.before(view, where, guard)
                        if navigation:
                            key_proof = self._key_proof(view, path, record, guard)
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
                # Bind runtime evidence before yielding. A full-text edit with a
                # custom verifier still needs an independent pre-send field probe.
                proof_row = probe
                if refresh:
                    remaining()
                    if (proof_row is None and verb == "set_value" and node["role"] == "textfield"
                            and getattr(self.backend, "local_fields", False) and node["automation_id"]):
                        from desktop_series import _field_probe, _fields
                        proof_row = _field_probe(dict(id=node["automation_id"], name=node["name"],
                                                       role=node["role"]))
                        local_before = _fields(self, [proof_row], before_read=remaining)[0]
                        check(local_before["value"] == expected, "text changed before hook", "window_changed")
                    if proof_row is None:
                        original = self._callback_identity(view, path, remaining)
                    remaining()
                dispatch_probe = None
                guard("before_send")
                if refresh:
                    before_send()
                    guard()
                    if field_panel is not None:
                        field_panel._check_record(required=view._limited)
                    # Never re-use a pre-hook ref. Re-evaluate *all* target,
                    # ancestor, plain-text and policy preconditions before send.
                    check(view._current() and not t.paused, "preflight changed", "window_changed")
                    fresh = self.inspect(timeout_ms=remaining())
                    guard()
                    new_path, current, ref = self._resolve(
                        fresh, where, verb, value, expected, plain, panel=field_panel is not None)
                    _require_route(current, verb, mode, value)
                    check(new_path == path and all(
                        view._values(path[:i], EXPECT_FIELDS) == fresh._values(path[:i], EXPECT_FIELDS)
                        for i in range(len(path)+1)), "target changed in callback", "window_changed")
                    view = fresh
                    if field_panel is not None and view._limited:
                        check(field_panel._record is not None, "missing record identity", "unavailable")
                    if proof_row is None:
                        check(self._callback_identity(view, path, remaining) == original,
                              "control or ancestor replaced", "window_changed")
                    else:
                        check(_fields(self, [proof_row], before_read=remaining)[0] == local_before,
                              "field changed in callback", "window_changed")
                    guard()
                if navigation or revealing:
                    # Focus or a list binding can change without a foreground
                    # switch. Re-read it and the unsatisfied effect using a
                    # new qualified reference under the original deadline.
                    guard()
                    fresh = self.inspect(timeout_ms=record.remaining(for_dispatch=True))
                    new_path, current, ref = self._resolve(
                        fresh, where, verb, value, expected, plain, reveal=revealing)
                    _require_route(current, verb, mode, value)
                    check(new_path == path and all(
                        view._values(path[:i], EXPECT_FIELDS) == fresh._values(path[:i], EXPECT_FIELDS)
                        for i in range(len(path)+1)), "effect target changed", "window_changed")
                    record.before(fresh, where, guard)
                    view = fresh
                if expect is not None:
                    record._current()
                    if navigation:
                        check(key_proof == self._key_proof(view, path, record, guard),
                              "keyboard focus or ancestor changed", "window_changed")
                        # Runtime ancestry and GUI focus queries may block.
                        # Bind the result back to the original document.
                        record._current()

                        def final_focus():
                            # The document enumeration can outlive the focus
                            # proof. Close on the original GUI child, then its
                            # document by HWND, without another enumeration.
                            record.remaining(for_dispatch=True)
                            focus = self.backend.keyboard_focus(self.scope)
                            check(type(focus) is int and focus == key_proof[1],
                                  "keyboard focus changed", "window_changed")
                            self._native_gate(view)
                        dispatch_probe = final_focus
                else:
                    self._dispatch_identity()
                # An identical editor slot can switch records during the new
                # snapshot, field probe or exact-window enumeration. Keep the
                # early veto and close the interval on the dispatch side too.
                if expect is not None and record.clearing:
                    def final_text():
                        nonlocal view, ref
                        view, ref = record.confirm_old_text(view, path, ref, where, expected, guard)

                    dispatch_probe = final_text
                if field_panel is not None:
                    field_panel._check_record(required=view._limited)
                guard("dispatch", final_probe=dispatch_probe)
                if expect is not None:
                    t.ready()
                    check(not t.counts["save_pending"] and t._pending_recovery is None
                          and not t._unconfirmed_dispatch and not t._needs_reconciliation(),
                          "pending operation", "permission")
                check(view._current() and not t.paused, "preflight changed", "window_changed")
                check(t.write, "task is no longer writable", "permission")
                if headed:
                    self._approved(verb)
                remaining()
                with t.timed("action"):
                    if expect is not None:
                        record.remaining(for_dispatch=True)
                    if flipping:
                        try:
                            record.toggle.send(record, view, guard)
                        finally:
                            sent = record.started
                        ack = True
                        record.order.append("acknowledged")
                    else:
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
                        _confirm(self,probe,local_before,value,guard,remaining(),result)
                        if field_panel is not None:
                            field_panel._check_record(required=view._limited)
                    else:
                        self.wait(observe or where, verified, timeout_ms=remaining(), _global=True)
                    guard()
                    remaining()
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

    def press(self, where, combo, *, mode="read", observe=None, expect=None, timeout_ms=3000):
        """Press one named application shortcut. A write needs a positive postcondition."""
        check(mode == "read" or expect is not None, "declare the keyboard effect", "policy_denied")
        return self.perform(where, "key", mode=mode, value=combo, observe=observe, expect=expect,
                            timeout_ms=timeout_ms)

    def toggle(self, where, *, expected, mode="read", timeout_ms=3000):
        """Invert one proven native binary checkbox. Never infer off from a missing state."""
        return self.perform(where, "toggle", expected=expected, mode=mode, timeout_ms=timeout_ms)

    def clear(self, where, *, expected, plain, mode="read", timeout_ms=3000):
        """Clear one known plain field with exact, stable readback. No keys or clipboard."""
        return self.perform(where, "clear", expected=expected, plain=plain, mode=mode,
                            timeout_ms=timeout_ms)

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
