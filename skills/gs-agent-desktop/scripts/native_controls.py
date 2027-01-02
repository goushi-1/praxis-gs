"""Background controls via the bundled Windows x64 agent-desktop 1.4.1 build."""
import ctypes as C
from functools import cache
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import sysconfig
import threading

if __name__ == "__main__":
    # Also work under python -I and when CC Switch links the whole skill.
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from background_controls import CONTROLS, check_background_window, outcome, require, resolve_targets, scoped_nodes, walk


# Only the bundled path gets the GS pin. Explicit DLL paths retain the upstream pin.
BUNDLED_DLL = Path(__file__).resolve().parents[1] / "bin/windows-x64/gs_agent_window.dll"
BUNDLED_SHA256 = "149ba0953dece30d7c8d98e3ecd8c36919841d14dca3184aff6557981069fab2"
DLL_SHA256 = "ffcea7ea9a9a4a4d85802b78ca08af0d437ba09b59d4bd5d3e299927eccba798"
KINDS = {"click": 0, "check": 10, "uncheck": 11}
HEADLESS = 0


class _Action(C.Structure):
    # ABI 7, x64. Only kind is meaningful here. Keep the rest zeroed and 8-byte aligned.
    _fields_ = [("kind", C.c_int32), ("padding", C.c_uint32), ("unused", C.c_uint64 * 11)]


class _App(C.Structure):
    _fields_ = [("name", C.c_char_p), ("pid", C.c_uint32), ("bundle_id", C.c_char_p)]


class _Window(C.Structure):
    _fields_ = [("id", C.c_char_p), ("title", C.c_char_p), ("app", C.c_char_p),
                ("pid", C.c_uint32), ("bounds", C.c_double * 4),
                ("has_bounds", C.c_bool), ("focused", C.c_bool)]


class _ExactWindow(C.Structure):
    # agent_desktop.h v1.4.1, AdExactWindowInfo v2. Borrow list entries. Free single results separately.
    _fields_ = [("version", C.c_uint32), ("size", C.c_uint32), ("window", _Window),
                ("instance", C.c_char_p), ("accessible", C.c_bool)]


def _exact_input(row):
    # Owned ctypes copies. No borrowed pointers survive the native list free.
    record = _Window(row["window_id"].encode(), row["title"].encode(), row["app"].encode(),
                     row["pid"], (C.c_double * 4)(*row["bounds"]), True, row["focused"])
    return _ExactWindow(2, C.sizeof(_ExactWindow), record,
                        row["process_instance"].encode(), True)


class _Display(C.Structure):
    _fields_ = [("version", C.c_uint32), ("size", C.c_uint32), ("id", C.c_char_p),
                ("bounds", C.c_double * 4), ("primary", C.c_bool), ("scale", C.c_double)]


class _Surface(C.Structure):
    _fields_ = [("kind", C.c_char_p), ("title", C.c_char_p), ("item_count", C.c_int64)]


class _ExactSurface(C.Structure):
    _fields_ = [("version", C.c_uint32), ("size", C.c_uint32), ("id", C.c_char_p),
                ("surface", _Surface), ("unclassified", C.c_char_p)]


class _Delivery(C.Structure):
    _fields_ = [("delivery", C.c_int32), ("retry", C.c_int32)]


def _layout():
    # agent_desktop.h at e00ed7a, Windows x64. Validate every accessed field.
    for cls, size, offsets in (
            (_App, 24, (0, 8, 16)),
            (_Window, 72, (0, 8, 16, 24, 32, 64, 65)),
            (_ExactWindow, 96, (0, 4, 8, 80, 88)),
            (_Display, 64, (0, 4, 8, 16, 48, 56)),
            (_Surface, 24, (0, 8, 16)),
            (_ExactSurface, 48, (0, 4, 8, 16, 40)),
            (_Delivery, 8, (0, 4))):
        require(C.sizeof(cls) == size and C.alignment(cls) == (4 if cls is _Delivery else 8)
                and tuple(getattr(cls, k).offset for k,_ in cls._fields_) == offsets,
                "incompatible ABI layout")


class NativeFailure(ValueError):
    """Copy the calling thread's error disposition before any cleanup call."""
    def __init__(self, command, rc, lib):
        self.rc = rc
        state = _Delivery()
        read = _bind(lib, "last_error_delivery_semantics", C.c_int32, C.POINTER(_Delivery))
        self.disposition = (state.delivery, state.retry) if read(C.byref(state)) == 0 else (0, 0)
        code = {-1:"PERM_DENIED", -2:"ELEMENT_NOT_FOUND", -5:"ACTION_NOT_SUPPORTED", -6:"STALE_REF",
                -7:"WINDOW_NOT_FOUND", -8:"PLATFORM_NOT_SUPPORTED", -9:"TIMEOUT",
                -14:"POLICY_DENIED", -15:"AMBIGUOUS_TARGET"}.get(rc, "UNAVAILABLE")
        super().__init__(f"{command} failed: {code} ({rc})")


def _raster_failure(report, exc, entered):
    """Keep the DLL's delivery evidence separate from the unverified canvas effect."""
    report.update(error=str(exc) if isinstance(exc, ValueError) else type(exc).__name__,
                  recheck_before_retry=entered)
    if entered:
        # ABI 7 AdDeliverySemantics, copied by _read before freeing the envelope.
        # A policy error can occur on either side of the first window message.
        # Never infer delivery from the error code or export retry permission.
        disposition = exc.disposition if isinstance(exc, NativeFailure) else None
        report["native_delivery"] = {
            (1, 1): "not_delivered",
            (2, 2): "delivery_uncertain",
            (3, 2): "delivered_unverified",
        }.get(disposition, "unknown")


def _verified(path, digest, suffix):
    path = Path(path)
    require(path.is_absolute(), "expected a trusted absolute path")
    path = path.resolve(strict=True)
    require(path.suffix.lower() == suffix, f"expected a {suffix} file")
    with path.open("rb") as stream:
        require(hashlib.file_digest(stream, "sha256").hexdigest() == digest,
                f"SHA-256 mismatch for the selected Windows x64 1.4.1 {suffix}")
    return path


def _load(path, digest=DLL_SHA256):
    require(sys.platform == "win32" and C.sizeof(C.c_void_p) == 8, "requires Windows x64")
    if path == BUNDLED_DLL and digest == BUNDLED_SHA256:
        require(sysconfig.get_platform() == "win-amd64", "requires Windows x64 Python")
        require(BUNDLED_DLL.is_file() and BUNDLED_DLL.resolve() == BUNDLED_DLL,
                "bundled DLL missing or redirected; reinstall the complete gs-agent-desktop skill")
    path = _verified(path, digest, ".dll")
    return C.CDLL(str(path), winmode=0x800)  # Resolve dependencies in System32.


@cache
def _owner_query():
    get_pid = C.WinDLL("user32", winmode=0x800).GetWindowThreadProcessId
    get_pid.argtypes = (C.c_void_p, C.POINTER(C.c_uint32))
    get_pid.restype = C.c_uint32
    return get_pid


class _OwnerMismatch(ValueError):
    """GetWindowThreadProcessId positively reported another window owner."""


def _check_owner(window, expected_pid, *, with_thread=False):
    # Windows w-N IDs are decimal HWNDs. Reject closed windows and wrong owners.
    hwnd = int(window[2:])
    require(type(expected_pid) is int and 0 < expected_pid <= 0xffffffff and hwnd <= 0xffffffff,
            "expected a valid window and process ID")
    owner = C.c_uint32()
    tid = _owner_query()(hwnd, C.byref(owner))
    require(type(tid) is int and 0 < tid <= 0xffffffff and owner.value,
            "window closed or owner unavailable")
    if owner.value != expected_pid:
        raise _OwnerMismatch("window closed or process mismatch")
    return (hwnd, tid) if with_thread else hwnd


@cache
def _dpi_queries():
    user = C.WinDLL("user32", winmode=0x800)
    monitor = user.MonitorFromWindow
    monitor.argtypes = (C.c_void_p, C.c_uint32)
    monitor.restype = C.c_void_p
    dpi = user.GetDpiForWindow
    dpi.argtypes = (C.c_void_p,)
    dpi.restype = C.c_uint32
    scale = C.WinDLL("shcore", winmode=0x800).GetScaleFactorForMonitor
    scale.argtypes = (C.c_void_p, C.POINTER(C.c_int32))
    scale.restype = C.c_int32
    return monitor, dpi, scale


def _check_pixel_dpi(child):
    # PrintWindow samples and WM_LBUTTON coordinates can be virtualized
    # differently. Do not rescale a guessed point or send a trial message.
    monitor, dpi, scale = _dpi_queries()
    h = monitor(child, 0)
    percent = C.c_int32()
    require(h and scale(h, C.byref(percent)) == 0 and percent.value > 0
            and dpi(child) * 100 == percent.value * 96 and monitor(child, 0) == h,
            "POLICY_DENIED: unverified canvas DPI, no pixel input")


def _bind(lib, name, restype, *args):
    fn = getattr(lib, "ad_" + name)
    fn.argtypes = args
    fn.restype = restype
    return fn


def _check_scope():
    require(not any(os.getenv("AGENT_DESKTOP_" + key) for key in ("SESSION", "AGENT_ID", "TRACE")),
            "POLICY_DENIED: scoped sessions and external traces are unavailable")


_SURFACE_OP = {"click": 1, "check": 2, "uncheck": 3, "mixed": 4, "fold": 5,
               "unfold": 6, "scroll": 7, "line-up": 8, "line-down": 9, "cycle": 10, "caret": 11, "advance": 12}
_STATES = ("unchecked", "checked", "mixed")


def _candidate_handles(hwnd, pid, twins, *, manual_only=False, canvas_only=False, raster_list=False):
    # Only enumerate visible descendants of this HWND. Never pick by order.
    user = C.WinDLL("user32", winmode=0x800)
    callback = C.WINFUNCTYPE(C.c_int, C.c_void_p, C.c_ssize_t)
    enum = user.EnumChildWindows
    enum.argtypes = (C.c_void_p, callback, C.c_ssize_t)
    name = user.GetClassNameW
    name.argtypes = (C.c_void_p, C.c_wchar_p, C.c_int)
    visible = user.IsWindowVisible
    visible.argtypes = (C.c_void_p,)
    style = user.GetWindowLongW
    style.argtypes = (C.c_void_p, C.c_int)
    control_id = user.GetDlgCtrlID
    control_id.argtypes = (C.c_void_p,)
    if raster_list:
        child = user.GetWindow
        child.argtypes = (C.c_void_p, C.c_uint)
        child.restype = C.c_void_p
        box = user.GetWindowRect
        box.argtypes = (C.c_void_p, C.POINTER(C.c_int))
    thread = _owner_query()
    items = []
    failed = []

    @callback
    def visit(h, _):
        try:
            owner = C.c_uint32()
            if thread(h, C.byref(owner)) and owner.value == pid and visible(h):
                buf = C.create_unicode_buffer(128)
                if name(h, buf, len(buf)):
                    if raster_list:
                        # No pixel reads during discovery. Geometry alone does not grant eligibility.
                        r = (C.c_int * 4)()
                        if (buf.value.lower() not in ("button", "scintilla", "edit") and not child(h, 5)
                                and box(h, r) and r[2] - r[0] >= 96 and r[3] - r[1] >= 96):
                            items.append(dict(hwnd=h, rect=list(r), **{"class": buf.value}))
                    elif buf.value.lower() == "button":
                        if not canvas_only and (str(control_id(h)) in twins or style(h, -16) & 15 == 5):
                            items.append(h)
                    elif not manual_only and (buf.value == "Scintilla" or style(h, -16) & 0x00200000):
                        items.append(h)
            return len(items) <= 64
        except Exception:
            failed.append(True)
            return False

    enum(hwnd, visit, 0)
    require(not failed and len(items) <= 64, "incomplete native enumeration")
    return items


def _read_model(reader):
    try:
        value = reader()
    except Exception as exc:
        raise ValueError("application model unavailable") from exc
    require(type(value) is str and value in _STATES, "invalid application model response")
    return value


def _ticket_bytes(item):
    return json.dumps(item, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def _public_target(item):
    fields = ("kind", "hwnd", "parent", "id", "rect", "name", "lines", "first", "range", "state", "size")
    view = {k: item[k] for k in fields if k in item}
    # Scroll position is state. The fresh ticket still binds it at dispatch.
    identity = {k: v for k, v in item.items() if k != "first"}
    view["target"] = hashlib.sha256(_ticket_bytes(identity)).hexdigest()
    return view


def _decode_window(item, app=None, *, exact=True):
    require(item.version == 2 and item.size == C.sizeof(_ExactWindow), "incompatible window record")
    w = item.window
    name = (w.app or b"").decode()
    if app is not None and name.casefold() != app.casefold():
        return None
    row = dict(app=name, window_id=(w.id or b"").decode(), pid=w.pid, title=(w.title or b"").decode())
    if exact:
        require(item.instance and w.pid and re.fullmatch(r"w-[1-9][0-9]*", row["window_id"]),
                "incomplete process instance")
        row.update(process_instance=item.instance.decode(), accessible=item.accessible,
                   focused=w.focused, bounds=list(w.bounds) if w.has_bounds else None)
        require(not w.has_bounds or all(math.isfinite(v) for v in w.bounds), "invalid window bounds")
    return row


class NativeControls:
    """Use as a context manager on one thread. No automatic fallback or action replay."""

    def __init__(self, dll=None, *, window_exe=None):
        require(window_exe is None, "window_exe retired, use the bundled window adapter")
        self.path = BUNDLED_DLL if dll is None else dll
        self._window_digest = BUNDLED_SHA256 if dll is None else None
        self._task_owner = None
        self.handle = None
        self._window_observers = set()

    @classmethod
    def from_window_build(cls, dll, *, sha256):
        """Opt in to a trusted build of window_snapshot.patch. Pin its digest independently."""
        require(dll is not None, "expected an explicit window build")
        require(isinstance(sha256, str) and re.fullmatch(r"[0-9a-fA-F]{64}", sha256)
                and sha256.lower() != DLL_SHA256, "expected a pinned window build SHA-256")
        instance = cls(dll)
        instance._window_digest = sha256.lower()
        return instance

    def __enter__(self):
        _check_scope()
        require(not self.handle, "already open")
        _layout()
        self._home = os.getenv("AGENT_DESKTOP_HOME")
        lib = _load(self.path, self._window_digest or DLL_SHA256)
        p, s, i = C.c_void_p, C.c_char_p, C.c_int32
        out = C.POINTER(p)
        require(_bind(lib, "init", i, C.c_uint32)(7) == 0 and
                _bind(lib, "action_size", C.c_size_t)() == C.sizeof(_Action), "incompatible native ABI")
        self._free = _bind(lib, "free_string", None, p)
        self._observe = _bind(lib, "snapshot", i, p, s, i, C.c_uint8, C.c_bool, C.c_bool, out)
        if self._window_digest:
            self._observe_window = _bind(lib, "gs_snapshot_window_v1", i, p, C.c_uint32, out)
        self._act = _bind(lib, "execute_by_ref", i, p, s, C.POINTER(_Action), i, out)
        # Only this pinned build checks the target and focus policy under the native lease.
        self._control = (_bind(lib, "gs_execute_control_v1", i, p, s, C.POINTER(_Action),
                               C.c_uint32, C.c_uint32, out)
                         if self._window_digest == BUNDLED_SHA256 else None)
        self._mixed = (_bind(lib, "gs_set_mixed_v1", i, p, s, C.c_uint32, C.c_uint32, out)
                       if self._control is not None else None)
        u = C.c_uint32
        self._surface = (_bind(lib, "gs_surface_v1", i, p, u, u, u, s, u, u, s, out)
                         if self._control is not None else None)
        self._marks = {}
        self._samples = {}
        self._destroy = _bind(lib, "adapter_destroy", None, p)
        self._lib = lib
        self.owner = threading.current_thread()
        self.handle = _bind(lib, "adapter_create", p)()
        require(self.handle, "native adapter creation failed")
        return self

    def __exit__(self, *exc):
        require(self.owner is threading.current_thread(), "close on the owning thread")
        if self.handle:
            self._destroy(self.handle)
            self.handle = None

    def _read(self, command, fn, *args):
        self._ready()
        result = C.c_void_p()
        try:
            rc = fn(self.handle, *args, C.byref(result))
            failure = NativeFailure(command, rc, self._lib) if rc else None
            if failure and not result.value:
                raise failure
            require(result.value, f"no native result ({rc})")
            try:
                obj = json.loads(C.string_at(result))
                require(isinstance(obj, dict), "invalid native response")
            except ValueError as exc:
                if failure:
                    raise failure from exc
                raise
            if rc or obj.get("ok") is not True:
                error = obj.get("error")
                code = error.get("code", rc) if isinstance(error, dict) else rc
                if failure:
                    failure.args = (f"{failure}: {code}",)
                    raise failure
                raise ValueError(f"{command} failed: {code}")
            require(obj["command"] == command, "unexpected response command")
            return obj["data"]
        finally:
            if result.value:
                self._free(result)

    def _ready(self):
        _check_scope()
        require(self.handle and self.owner is threading.current_thread(), "use an open adapter on its thread")
        require(self._home == os.getenv("AGENT_DESKTOP_HOME"), "snapshot namespace changed")

    def _checked_window(self, window, pid, *, dispatch=False):
        # Consult the live task even through a method obtained before attachment.
        # Report proof here, before a public operation can convert a failure into a dict.
        if self._task_owner is not None:
            return self._task_owner._control_owner(window, pid, dispatch)
        return _check_owner(window, pid)

    def _control_snapshot(self, window, hwnd):
        snap = self._read("snapshot", self._observe_window, hwnd)
        if self._task_owner is not None:
            self._task_owner._check_snapshot_owner(window, snap.get("window"))
        return snap

    def _list(self, command, fetch, arguments, count, get, free, decode):
        """Convert borrowed list entries while their owning allocation is alive."""
        self._ready()
        result = C.c_void_p()
        try:
            rc = fetch(self.handle, *arguments, C.byref(result))
            if rc:
                raise NativeFailure(command, rc, self._lib)
            require(result.value, "missing native list")
            n = count(result)
            require(0 <= n <= 65536, "invalid list length")
            items = []
            owner = self._task_owner if command == "windows" else None
            evidence = []
            for index in range(n):
                ptr = get(result, index)
                require(ptr, "missing native item")
                item = ptr.contents
                row = decode(item)
                if row is not None:
                    items.append(row)
                    if owner is not None:
                        # Even a four-field public projection came from a v2
                        # record. Copy its optional creation token while owned.
                        # Invalid bytes cannot form a valid ASCII generation.
                        token = item.instance
                        evidence.append(dict(row, process_instance=token.decode("ascii", "replace"))
                                        if token else row)
        finally:
            if result.value:
                free(result)
        # Only successful, fully decoded lists are evidence. Never hold native
        # allocations while notifying the owner of the adapter.
        if owner is not None:
            for row in evidence:
                owner._listed_owner(row)
        return items

    def displays(self):
        self._ready()
        p, n = C.c_void_p, C.c_uint32

        def decode(item):
            require(item.version == 1 and item.size == C.sizeof(_Display), "incompatible display record")
            bounds = list(item.bounds)
            require(item.id and all(math.isfinite(x) for x in bounds) and min(bounds[2:]) > 0
                    and math.isfinite(item.scale) and item.scale > 0, "incomplete display information")
            return dict(id=item.id.decode(), bounds=bounds, scale=item.scale, primary=item.primary)

        rows = self._list("displays",
                          _bind(self._lib, "list_displays", C.c_int32, p, C.POINTER(p)), (),
                          _bind(self._lib, "display_list_count", n, p),
                          _bind(self._lib, "display_list_get", C.POINTER(_Display), p, n),
                          _bind(self._lib, "display_list_free", None, p), decode)
        require(len({r["id"] for r in rows}) == len(rows), "ambiguous display ID")
        return rows

    def _surfaces(self, pid):
        self._ready()
        require(type(pid) is int and 0 < pid <= 0xffffffff, "invalid process")
        p, n = C.c_void_p, C.c_uint32

        def decode(item):
            require(item.version == 2 and item.size == C.sizeof(_ExactSurface), "incompatible surface record")
            s = item.surface
            require(item.id and s.kind, "incomplete surface")
            return dict(surface_id=item.id.decode(), kind=s.kind.decode(), pid=pid,
                        title=s.title.decode() if s.title is not None else None,
                        item_count=s.item_count if s.item_count >= 0 else None,
                        unclassified=item.unclassified.decode().split(",") if item.unclassified else [])

        items = self._list("surfaces",
                           _bind(self._lib, "list_surfaces_exact", C.c_int32, p, n, C.POINTER(p)), (pid,),
                           _bind(self._lib, "exact_surface_list_count", n, p),
                           _bind(self._lib, "exact_surface_list_get", C.POINTER(_ExactSurface), p, n),
                           _bind(self._lib, "exact_surface_list_free", None, p), decode)
        # Decode the entire list and release it before publishing any evidence.
        # A method captured before the ticket was issued still sees the live task.
        if self._task_owner is not None:
            self._task_owner._note_surfaces(pid, items)
        return items

    def apps(self):
        """ABI 7 lists owners of agent-facing windows, not all running processes."""
        self._ready()
        p, n = C.c_void_p, C.c_uint32

        def decode(item):
            require(item.pid and item.name, "incomplete application")
            return dict(app=item.name.decode(), pid=item.pid,
                        bundle_id=item.bundle_id.decode() if item.bundle_id is not None else None)

        rows = self._list("apps", _bind(self._lib, "list_apps", C.c_int32, p, C.POINTER(p)), (),
                          _bind(self._lib, "app_list_count", n, p),
                          _bind(self._lib, "app_list_get", C.POINTER(_App), p, n),
                          _bind(self._lib, "app_list_free", None, p), decode)
        require(len({r["pid"] for r in rows}) == len(rows), "duplicate application PID")
        return rows

    def windows(self, app, *, exact=False):
        """Only an explicit global exact query may omit the EXE filter."""
        self._ready()
        require((app is None and exact is True) or
                (isinstance(app, str) and re.fullmatch(r"[^/\\\x00]+\.exe", app, re.IGNORECASE)),
                "expected EXE name")
        p, n = C.c_void_p, C.c_uint32
        fetch = _bind(self._lib, "list_windows_exact", C.c_int32, p, C.c_char_p, C.c_bool, C.POINTER(p))
        count = _bind(self._lib, "exact_window_list_count", n, p)
        get = _bind(self._lib, "exact_window_list_get", C.POINTER(_ExactWindow), p, n)
        free = _bind(self._lib, "exact_window_list_free", None, p)

        def decode(item):
            return _decode_window(item, app, exact=exact)

        rows = self._list("windows", fetch, (app.encode() if app else None, False), count, get, free, decode)
        # Only publish successfully decoded lists, after releasing borrowed
        # memory and before the caller can filter or modify its copy.
        for observe in tuple(self._window_observers):
            observe((row["window_id"], row["pid"]) for row in rows)
        return rows

    def controls(self, window, app, *, expected_pid):
        """Return button and checkbox labels from a fresh scoped snapshot, never reusable refs."""
        self._ready()
        require(self._window_digest and re.fullmatch(r"w-[1-9][0-9]*", window),
                "expected a window build and window ID")
        hwnd = self._checked_window(window, expected_pid)
        snap = self._control_snapshot(window, hwnd)
        self._checked_window(window, expected_pid)
        return [dict(role=node["role"], name=node["name"], states=node.get("states", []))
                for node in scoped_nodes(snap, window, app)
                if node.get("role") in ("button", "checkbox") and node.get("name")]

    def _snapshot_counts(self, window, app, pid, hwnd):
        snap = self._control_snapshot(window, hwnd)
        self._checked_window(window, pid)
        counts = {}
        for node in scoped_nodes(snap, window, app):
            native = node.get("native_id") or {}
            role, label = node.get("role"), node.get("name")
            if role not in ("button", "checkbox") or not label or native.get("kind") != "automation_id":
                continue
            if {"disabled", "hidden", "offscreen"}.intersection(node.get("states", [])):
                continue
            ability = "Click" if role == "button" else "Toggle"
            if ability not in node.get("available_actions", []):
                continue
            key = role, label, native.get("value")
            counts[key] = counts.get(key, 0) + 1
        return counts

    def _targets(self, window, app, pid, *, canvas_only=False, manual_only=False):
        self._ready()
        require(self._surface is not None and re.fullmatch(r"w-[1-9][0-9]*", window)
                and isinstance(app, str) and re.fullmatch(r"[^/\\\x00]+\.exe", app, re.IGNORECASE),
                "expected bundled library, window ID and EXE name")
        hwnd = self._checked_window(window, pid)
        # Discovery and twins need the full snapshot. For a selected manual
        # control or canvas the DLL re-reads the HWND, UIA and state under lease.
        counts = {} if canvas_only or manual_only else self._snapshot_counts(window, app, pid, hwnd)
        twins = {key[2] for key, count in counts.items() if count >= 2}
        tickets = []
        for child in _candidate_handles(hwnd, pid, twins, manual_only=manual_only, canvas_only=canvas_only):
            require(0 < child <= 0xffffffff, "invalid native child")
            try:
                item = self._read("gs_surface", self._surface, hwnd, pid, child, app.encode(), 0, 0, None)
            except ValueError as error:
                if ((isinstance(error, NativeFailure) and error.rc == -14)
                        or str(error) == "gs_surface failed: POLICY_DENIED"):
                    continue  # Unsupported/invisible panes are not targets.
                raise
            require((item["window"], item["pid"], item["hwnd"], item["app"]) == (hwnd, pid, child, app),
                    "inconsistent child identity")
            if item["kind"] == "manual":
                if manual_only or counts.get(("checkbox", item.get("name"), str(item["id"]))) == 1:
                    tickets.append(item)
            elif item["kind"] in ("scintilla", "vertical") or counts.get(
                    (item["kind"], item.get("name"), str(item["id"])), 0) >= 2:
                tickets.append(item)
        self._checked_window(window, pid)
        return tickets

    def targets(self, window, app, *, expected_pid):
        """Inspect native twins, manual three-state controls and supported canvases."""
        return [_public_target(t) for t in self._targets(window, app, expected_pid)]

    def raster_candidates(self, window, app, *, expected_pid):
        """List large leaf HWNDs for review, without sampling their contents."""
        self._ready()
        require(self._surface is not None and re.fullmatch(r"w-[1-9][0-9]*", window)
                and isinstance(app, str) and re.fullmatch(r"[^/\\\x00]+\.exe", app, re.IGNORECASE),
                "expected a specific window ID and EXE name")
        hwnd = self._checked_window(window, expected_pid)
        self._snapshot_counts(window, app, expected_pid, hwnd)
        items = _candidate_handles(hwnd, expected_pid, set(), raster_list=True)
        self._checked_window(window, expected_pid)
        return items

    def _raster(self, window, app, child, pid, *, mode=1, query=None):
        self._ready()
        require(self._surface is not None and re.fullmatch(r"w-[1-9][0-9]*", window)
                and isinstance(app, str) and re.fullmatch(r"[^/\\\x00]+\.exe", app, re.IGNORECASE)
                and type(child) is int and 0 < child <= 0xffffffff,
                "expected a specific canvas HWND, window ID and EXE name")
        hwnd = self._checked_window(window, pid)
        require(hwnd != child, "select a child canvas only")
        item = self._read("gs_surface", self._surface, hwnd, pid, child, app.encode(), 0, mode,
                          _ticket_bytes(query) if query is not None else None)
        require((item["window"], item["pid"], item["hwnd"], item["app"], item["kind"]) ==
                (hwnd, pid, child, app, "raster") and re.fullmatch(r"[0-9a-f]{16}", item["frame"])
                and len(item["size"]) == 2 and all(type(x) is int and 96 <= x <= 4096 for x in item["size"]),
                "inconsistent canvas identity")
        self._checked_window(window, pid)
        return item

    def raster_target(self, window, app, child, *, expected_pid):
        """Explicitly sample one authorized canvas. No frame data leaves the DLL."""
        return _public_target(self._raster(window, app, child, expected_pid))

    def raster_sample(self, window, app, child, region, *, expected_pid):
        """Observe a single distinctive motif. Colour statistics stay inside the DLL."""
        require(type(region) in (list, tuple) and len(region) == 4 and
                all(type(v) is int and 0 <= v <= 4096 for v in region) and
                all(32 <= v <= 192 for v in region[2:]), "invalid single-sample rectangle")
        item = self._raster(window, app, child, expected_pid, mode=4, query={"region": list(region)})
        key = item["sample"]
        require(type(key) is str and re.fullmatch(r"[0-9a-f]{16}", key) and
                all(region[i] + region[i+2] <= item["size"][i] for i in range(2)), "bad sample")
        self._samples.pop(key, None)
        self._samples[key] = (app, *region[2:])
        if len(self._samples) > 16:
            del self._samples[next(iter(self._samples))]
        return key

    def _find_sample(self, window, app, child, sample, delta, pid):
        self._ready()
        require(type(sample) is str and sample in self._samples and self._samples[sample][0] == app,
                "expected an in-session sample from this application")
        if delta is None:
            delta = (0, 0)
        else:
            require(type(delta) in (list, tuple) and len(delta) == 2 and
                    all(type(v) is int for v in delta) and 8 <= max(map(abs, delta)) <= 512,
                    "expected an explicit bounded drag displacement")
        query = {"sample": sample, "delta": list(delta)}
        item = self._raster(window, app, child, pid, mode=5, query=query)
        region, point, end = item["region"], item["point"], item["end"]
        require(item["gesture"] == query and all(type(v) is list and len(v) == count and
                all(type(n) is int for n in v) for v, count in ((region, 4), (point, 2), (end, 2))),
                "inconsistent visual search")
        for i in range(2):
            left, span = region[i], region[i+2]
            origin = self._samples[sample][i+1]
            require((origin * 75 + 50)//100 <= span <= (origin * 150 + 50)//100 and
                    0 <= left <= item["size"][i] - span and
                    0 <= left + delta[i] <= item["size"][i] - span and
                    point[i] == left + span//2 and end[i] == point[i] + delta[i],
                    "unexpected scale, center or endpoint")
        return item

    def raster_find(self, window, app, child, sample, *, expected_pid, drag_by=None):
        """Read-only search. A displacement binds a future drag to the current view."""
        item = self._find_sample(window, app, child, sample, drag_by, expected_pid)
        return dict(_public_target(item), region=item["region"], point=item["point"], end=item["end"])

    def raster_gesture(self, window, app, child, sample, target, *, expected_pid,
                       drag_by=None, background_safe=False, apply=False):
        """Opt in only for known nonactivating handlers. Never fall back to physical input."""
        report = {"apply": apply is True, "results": []}
        entered = False
        try:
            require(type(apply) is bool and background_safe is True and type(target) is str and
                    re.fullmatch(r"[0-9a-f]{64}", target), "confirm a safe handler and inspected target")
            item = self._find_sample(window, app, child, sample, drag_by, expected_pid)
            require(_public_target(item)["target"] == target, "match, displacement or canvas changed")
            _check_pixel_dpi(child)
            if not apply:
                return dict(apply=False, results=["planned"], point=item["point"], end=item["end"])
            op, status = (16, "local_change") if drag_by is None else (17, "translation_verified")
            encoded = _ticket_bytes(item)
            hwnd = self._checked_window(window, expected_pid, dispatch=True)
            report["results"] = ["unknown"]
            entered = True
            data = self._read("gs_surface", self._surface, hwnd, expected_pid, child, app.encode(), op, 0, encoded)
            require((data["hwnd"], data["op"], data["line"], data["status"]) == (child, op, 0, status)
                    and data["point"] == item["point"] and data["end"] == item["end"],
                    "unconfirmed local gesture")
            report.update(results=[status], point=item["point"], end=item["end"])
        except (OSError, ValueError, TypeError, KeyError, AttributeError, C.ArgumentError) as exc:
            _raster_failure(report, exc, entered)
        return report

    def raster_mark(self, window, app, child, region, *, expected_pid):
        """Sample one authorized client rectangle (x, y, width, height). No pixel export."""
        require(type(region) in (tuple, list) and len(region) == 4 and
                all(type(v) is int and 0 <= v <= 4096 for v in region) and
                all(24 <= v <= 192 for v in region[2:]), "expected a bounded selection sample")
        x, y, width, height = region
        item = self._raster(window, app, child, expected_pid, mode=2, query={"region": list(region)})
        mark = item["mark"]
        require(x + width <= item["size"][0] and y + height <= item["size"][1] and
                type(mark) is str and re.fullmatch(r"[0-9a-f]{16}", mark), "invalid selection sample")
        self._marks.pop(mark, None)
        self._marks[mark] = (app, width, height)
        if len(self._marks) > 16:
            del self._marks[next(iter(self._marks))]
        return mark

    def _selection(self, window, app, child, before, after, pid):
        self._ready()
        require(type(before) is str and type(after) is str and before != after and
                before in self._marks and self._marks.get(after) == self._marks[before] and
                self._marks[before][0] == app, "expected two matching in-session visual samples")
        pair = {"before": before, "after": after}
        item = self._raster(window, app, child, pid, mode=3, query=pair)
        point = item["point"]
        require(item["pair"] == pair and type(point) is list and len(point) == 2 and
                all(type(v) is int and d//2 <= v <= limit - d + d//2
                    for v, d, limit in zip(point, self._marks[before][1:], item["size"])),
                "inconsistent selection match")
        return item

    def raster_locate(self, window, app, child, before, after, *, expected_pid):
        """Find one unchanged visual motif and bind its position and intended appearance."""
        item = self._selection(window, app, child, before, after, expected_pid)
        return dict(_public_target(item), point=item["point"])

    def raster_select(self, window, app, child, before, after, target, *, expected_pid,
                      release_only=False, apply=False):
        """Only for verified release-driven selection handlers. No generic coordinate clicks."""
        report = {"apply": apply is True, "results": []}
        entered = False
        try:
            require(type(apply) is bool and release_only is True and type(target) is str and
                    re.fullmatch(r"[0-9a-f]{64}", target), "confirm release-only behavior and target")
            item = self._selection(window, app, child, before, after, expected_pid)
            require(_public_target(item)["target"] == target, "canvas, match or expected appearance changed")
            _check_pixel_dpi(child)
            if not apply:
                return dict(apply=False, results=["planned"], point=item["point"])
            encoded = _ticket_bytes(item)
            hwnd = self._checked_window(window, expected_pid, dispatch=True)
            report["results"] = ["unknown"]
            entered = True
            data = self._read("gs_surface", self._surface, hwnd, expected_pid, child, app.encode(), 15, 0, encoded)
            require((data["hwnd"], data["op"], data["line"], data["status"]) == (child, 15, 0, "patch_verified")
                    and data["point"] == item["point"], "unconfirmed local selection")
            report.update(results=["patch_verified"], point=data["point"])
        except (OSError, ValueError, TypeError, KeyError, AttributeError, C.ArgumentError) as exc:
            _raster_failure(report, exc, entered)
        return report

    def raster_scroll(self, window, app, child, direction, target, *, expected_pid, apply=False):
        """Request one line. A change alone cannot establish the intended displacement."""
        report = {"apply": apply is True, "results": []}
        entered = False
        try:
            require(type(apply) is bool and direction in ("up", "down") and isinstance(target, str)
                    and re.fullmatch(r"[0-9a-f]{64}", target), "expected direction and inspected raster target")
            item = self._raster(window, app, child, expected_pid)
            require(_public_target(item)["target"] == target, "canvas or visible content changed")
            if not apply:
                return {"apply": False, "results": ["planned"]}
            op = 13 if direction == "up" else 14
            encoded = _ticket_bytes(item)
            hwnd = self._checked_window(window, expected_pid, dispatch=True)
            report["results"] = ["unknown"]
            entered = True
            data = self._read("gs_surface", self._surface, hwnd, expected_pid, child, app.encode(), op, 0, encoded)
            delta = data["shift"]
            require((data["hwnd"], data["op"], data["line"], data["status"]) == (child, op, 0, "shift_verified")
                    and type(delta) is int and 0 < abs(delta) <= min(384, (item["size"][1] - 8) // 3)
                    and (delta < 0) == (direction == "up"), "unconfirmed canvas shift")
            report.update(results=["shift_verified"], shift_pixels=delta)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, C.ArgumentError) as exc:
            _raster_failure(report, exc, entered)
        return report

    def surface(self, window, app, command, target, *, expected_pid, name=None, line=None, apply=False,
                point=None, state=None, read_model=None):
        """Use a fresh typed target. A model reader must observe independent application data."""
        report = {"apply": apply is True, "results": []}
        dispatch = False
        try:
            require(type(apply) is bool and command in _SURFACE_OP and isinstance(target, str)
                    and re.fullmatch(r"[0-9a-f]{64}", target), "expected an inspected target")
            canvas = command in ("fold", "unfold", "scroll")
            step = command in ("line-up", "line-down")
            cycle, caret = command == "cycle", command == "caret"
            advance = command == "advance"
            require(cycle or state is None, "advance accepts no requested state")
            require(cycle or advance or read_model is None, "model reader requires a manual operation")
            if advance:
                require(callable(read_model), "unknown transition requires independent model readback")
            require(caret or point is None, "only caret accepts a client point")
            if caret:
                require(name is None and line is None and isinstance(point, (list, tuple)) and len(point) == 2
                        and all(type(v) is int and 0 <= v <= 32767 for v in point), "invalid client point")
                line = point[0] | (point[1] << 16)
            elif step:
                require(name is None and line is None, "scroll step takes no line or name")
            elif canvas:
                require(name is None and type(line) is int and 0 <= line <= 0x7fffffff, "expected zero-based line")
            else:
                require(line is None and isinstance(name, str) and name.strip(), "expected exact control label")
            if cycle:
                require(state in _STATES and (read_model is None or callable(read_model)), "bad cycle options")
                line = _STATES.index(state)
            items = self._targets(window, app, expected_pid, canvas_only=canvas or step or caret,
                                  manual_only=cycle or advance)
            matches = [t for t in items if _public_target(t)["target"] == target]
            require(len(matches) == 1, "target missing, changed or ambiguous")
            item = matches[0]
            expected = "button" if command == "click" else "checkbox"
            if canvas or step or caret:
                expected = "vertical" if step else "scintilla"
            elif cycle or advance:
                expected = "manual"
            require(item["kind"] == expected and item.get("name") == name, "wrong role or label")
            if canvas:
                require(line < item["lines"], "line beyond document")
            if cycle or advance:
                before = item["state"]
                require(type(before) is int and 0 <= before <= 2 and (advance or line in (before, (before + 1) % 3)),
                        "only the current or next declared cycle state is allowed")
                if read_model is not None:
                    require(_read_model(read_model) == _STATES[before], "model and control disagree before dispatch")
            if not apply:
                return {"apply": False, "results": ["planned"]}
            self._ready()
            encoded = _ticket_bytes(item)
            op = _SURFACE_OP[command]
            hwnd = self._checked_window(window, expected_pid, dispatch=True)
            report["results"] = ["unknown"]
            dispatch = True
            data = self._read("gs_surface", self._surface, hwnd, expected_pid, item["hwnd"],
                              app.encode(), op, line or 0, encoded)
            valid = {"verify_effect"} if command == "click" else {"state_verified", "already_in_state"}
            if cycle or advance:
                valid = {"already_in_state" if cycle and line == before else "notification_verified"}
            if command == "mixed":
                valid.add("control_state_only")
            require((data["hwnd"], data["op"], data["line"]) == (item["hwnd"], op, line or 0)
                    and data["status"] in valid, "unconfirmed surface response")
            if cycle or advance:
                actual = data["state"] if advance else line
                require(type(actual) is int and 0 <= actual <= 2 and (not advance or actual != before),
                        "no confirmed application transition")
                if read_model is not None:
                    require(_read_model(read_model) == _STATES[actual], "model not confirmed after dispatch")
                    report["model_verified"] = True
                if advance:
                    report.update(previous_state=_STATES[before], observed_state=_STATES[actual])
                # Rust rechecked the entire ticket with only state changed.
                report["next_target"] = _public_target(dict(item, state=actual))["target"]
            report["results"] = [data["status"]]
        except (OSError, ValueError, TypeError, KeyError, AttributeError, C.ArgumentError) as exc:
            report.update(error=str(exc) if isinstance(exc, ValueError) else type(exc).__name__,
                          recheck_before_retry=dispatch)
        return report

    def _send_control(self, verb, ref, hwnd, pid):
        """Same pinned, guarded dispatch for single and preflighted group actions."""
        require(self._control is not None and verb in CONTROLS, "bundled control action required")
        action = _Action(kind=KINDS[verb])
        return self._read("execute_by_ref", self._control, ref.encode("ascii"),
                          C.byref(action), hwnd, pid)

    def single(self, window, app, command, name, *, apply=False, expected_pid=None):
        """Explicit window operations require the intended process ID on every call."""
        report = {"apply": apply is True, "results": []}
        dispatch = False
        try:
            self._ready()
            require(type(apply) is bool
                    and ((command in KINDS and command in CONTROLS)
                         or (command == "mixed" and self._mixed is not None))
                    and isinstance(name, str) and name.strip(), "invalid action")
            require(re.fullmatch(r"w-[1-9][0-9]*", window)
                    and re.fullmatch(r"[^/\\\x00]+\.exe", app, re.IGNORECASE), "expected window ID and EXE name")
            actions = [(command, name)]
            if self._window_digest is None:
                require(expected_pid is None, "window_exe retired, use the bundled adapter for explicit windows")
                snap = self._read("snapshot", self._observe, app.encode("utf-8"), 0, 10, True, True)
                jobs, results = resolve_targets(snap, window, app, actions)
            else:
                hwnd = self._checked_window(window, expected_pid)
                snap = self._control_snapshot(window, hwnd)
                jobs, results = resolve_targets(snap, window, app, actions,
                                                native_tristate=self._control is not None)
                if not (apply and jobs):
                    self._checked_window(window, expected_pid, dispatch=apply)
            report["results"] = results
            if apply and jobs:
                _check_scope()
                require(self._home == os.getenv("AGENT_DESKTOP_HOME"), "snapshot namespace changed")
                if self._control is None:
                    check_background_window(window)
                _, verb, ref = jobs[0]
                if self._window_digest is not None:
                    self._checked_window(window, expected_pid, dispatch=True)
                else:
                    require(self._task_owner is None, "task dispatch needs a pinned window adapter")
                results[0] = "unknown"
                dispatch = True
                if verb == "mixed":
                    data = self._read("execute_by_ref", self._mixed, ref.encode("ascii"), hwnd, expected_pid)
                elif self._control is not None:
                    data = self._send_control(verb, ref, hwnd, expected_pid)
                else:
                    action = _Action(kind=KINDS[verb])
                    data = self._read("execute_by_ref", self._act, ref.encode("ascii"), C.byref(action), HEADLESS)
                results[0] = outcome(verb, data)
        except (OSError, ValueError, TypeError, KeyError, AttributeError,
                C.ArgumentError) as exc:
            report["error"] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
            report["recheck_before_retry"] = dispatch
        return report


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--self-test", action="store_true", help="Verify the bundled adapter without sending input")
    mode.add_argument("--list-windows", action="store_true", help="List matching windows of --app")
    mode.add_argument("--controls", action="store_true", help="Read button and checkbox labels")
    mode.add_argument("--action", nargs=2, metavar=("click|check|uncheck|mixed", "EXACT_NAME"))
    mode.add_argument("--targets", action="store_true", help="List native twins and supported canvases")
    mode.add_argument("--canvas", nargs=2, metavar=("fold|unfold|scroll", "ZERO_BASED_LINE"))
    mode.add_argument("--cycle-to", nargs=2, metavar=("unchecked|checked|mixed", "EXACT_NAME"),
                      help="One app-managed step, only for a known unchecked -> checked -> mixed cycle")
    mode.add_argument("--caret", type=int, nargs=2, metavar=("X", "Y"), help="Scintilla client pixels")
    mode.add_argument("--scroll-line", choices=("up", "down"), help="Step a native vertical scroll surface")
    mode.add_argument("--raster-candidates", action="store_true", help="List leaf windows without a pixel read")
    mode.add_argument("--raster-view", type=int, metavar="CHILD_HWND", help="Sample a specific child canvas")
    mode.add_argument("--raster-scroll", nargs=2, metavar=("CHILD_HWND", "up|down"))
    parser.add_argument("--target", help="Exact token from --targets for a duplicate control or canvas")
    parser.add_argument("--app")
    parser.add_argument("--window-id")
    parser.add_argument("--pid", type=int)
    parser.add_argument("--apply", action="store_true", help="Execute the action (default: preview)")
    args = parser.parse_args(argv)
    operation = args.action or args.canvas or args.scroll_line or args.cycle_to or args.caret or args.raster_scroll
    target = args.controls or args.targets or args.raster_candidates or args.raster_view is not None or operation
    if args.raster_scroll and (not args.target or args.raster_scroll[1] not in ("up", "down")
                               or not re.fullmatch(r"[1-9][0-9]{0,9}", args.raster_scroll[0])):
        parser.error("--raster-scroll requires a child HWND, up/down and --target")
    if args.apply and not operation:
        parser.error("--apply requires an action")
    if args.target is not None and not operation:
        parser.error("--target requires an action")
    if (args.scroll_line or args.caret or args.cycle_to) and not args.target:
        parser.error("surface action requires --target")
    if args.cycle_to and args.cycle_to[0] not in _STATES:
        parser.error("invalid cycle state")
    if args.canvas and (not args.target or args.canvas[0] not in ("fold", "unfold", "scroll")
                        or not re.fullmatch("[0-9]{1,10}", args.canvas[1])):
        parser.error("--canvas requires an operation, zero-based line and --target")
    if args.self_test and args.app is not None:
        parser.error("--self-test takes no target")
    if not args.self_test and not args.app:
        parser.error("supply --app with the executable name")
    if target and not (args.window_id and args.pid):
        parser.error("supply --window-id and --pid from --list-windows")
    if not target and (args.window_id is not None or args.pid is not None):
        parser.error("unexpected window or PID")
    try:
        with NativeControls() as desktop:
            if args.self_test:
                report = dict(ready=True, backend="bundled", sha256=BUNDLED_SHA256, abi=7)
            elif args.list_windows:
                report = dict(windows=desktop.windows(args.app))
            elif args.targets:
                report = dict(targets=desktop.targets(args.window_id, args.app, expected_pid=args.pid))
            elif args.raster_candidates:
                report = dict(candidates=desktop.raster_candidates(args.window_id, args.app, expected_pid=args.pid))
            elif args.raster_view is not None:
                report = dict(view=desktop.raster_target(args.window_id, args.app, args.raster_view,
                                                         expected_pid=args.pid))
            elif args.raster_scroll:
                child, direction = args.raster_scroll
                report = desktop.raster_scroll(args.window_id, args.app, int(child), direction, args.target,
                                               expected_pid=args.pid, apply=args.apply)
            elif args.target is not None:
                if args.cycle_to:
                    command, value = "cycle", args.cycle_to[1]
                elif args.caret:
                    command, value = "caret", None
                else:
                    command, value = args.action or args.canvas or ("line-" + args.scroll_line, None)
                report = desktop.surface(args.window_id, args.app, command, args.target,
                                         name=value if args.action or args.cycle_to else None, point=args.caret,
                                         state=args.cycle_to[0] if args.cycle_to else None,
                                         line=int(value) if args.canvas else None,
                                         expected_pid=args.pid, apply=args.apply)
            elif args.controls:
                report = dict(controls=desktop.controls(args.window_id, args.app, expected_pid=args.pid))
            else:
                report = desktop.single(args.window_id, args.app, *args.action,
                                        expected_pid=args.pid, apply=args.apply)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, C.ArgumentError) as exc:
        report = {"error": str(exc), "recheck_before_retry": bool(args.apply)}
    print(json.dumps(report))
    return 2 if "error" in report else 0


if __name__ == "__main__":
    raise SystemExit(main())
