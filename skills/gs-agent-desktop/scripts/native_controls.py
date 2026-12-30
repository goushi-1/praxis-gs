"""Background controls via the bundled Windows x64 agent-desktop 1.4.1 build."""
import ctypes as C
from functools import cache
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import sysconfig
import threading

if __name__ == "__main__":
    # Also work under python -I and when CC Switch links the whole skill.
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from background_controls import CONTROLS, check_background_window, outcome, plan, require, resolve_targets, walk


# Only the bundled path gets the GS pin. Explicit DLL paths retain the upstream pin.
BUNDLED_DLL = Path(__file__).resolve().parents[1] / "bin/windows-x64/gs_agent_window.dll"
BUNDLED_SHA256 = "672497b4b02a40661da2e10a82ff2bbf9e6c2d0fb1f525e3edae8ac5836e0398"
DLL_SHA256 = "ffcea7ea9a9a4a4d85802b78ca08af0d437ba09b59d4bd5d3e299927eccba798"
EXE_SHA256 = "48a53a92809ea506985ae67d3961327474670964899307e0657ca65ae811192c"
KINDS = {"click": 0, "check": 10, "uncheck": 11}
HEADLESS = 0


class _Action(C.Structure):
    # ABI 7, x64. Only kind is meaningful here. Keep the rest zeroed and 8-byte aligned.
    _fields_ = [("kind", C.c_int32), ("padding", C.c_uint32), ("unused", C.c_uint64 * 11)]


class _Window(C.Structure):
    _fields_ = [("id", C.c_char_p), ("title", C.c_char_p), ("app", C.c_char_p),
                ("pid", C.c_uint32), ("bounds", C.c_double * 4),
                ("has_bounds", C.c_bool), ("focused", C.c_bool)]


class _ExactWindow(C.Structure):
    # agent_desktop.h v1.4.1, AdExactWindowInfo v2. Fields belong to the list.
    _fields_ = [("version", C.c_uint32), ("size", C.c_uint32), ("window", _Window),
                ("instance", C.c_char_p), ("accessible", C.c_bool)]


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


def _check_owner(window, expected_pid):
    # Windows w-N IDs are decimal HWNDs. Reject closed windows and wrong owners.
    hwnd = int(window[2:])
    require(type(expected_pid) is int and 0 < expected_pid <= 0xffffffff and hwnd <= 0xffffffff,
            "expected a valid window and process ID")
    owner = C.c_uint32()
    require(_owner_query()(hwnd, C.byref(owner)) and owner.value == expected_pid,
            "window closed or process mismatch")
    return hwnd


def _bind(lib, name, restype, *args):
    fn = getattr(lib, "ad_" + name)
    fn.argtypes = args
    fn.restype = restype
    return fn


def _check_scope():
    require(not any(os.getenv("AGENT_DESKTOP_" + key) for key in ("SESSION", "AGENT_ID", "TRACE")),
            "use the CLI for scoped sessions and traces")


_SURFACE_OP = {"click": 1, "check": 2, "uncheck": 3, "mixed": 4, "fold": 5,
               "unfold": 6, "scroll": 7, "line-up": 8, "line-down": 9}


def _candidate_handles(hwnd, pid, twins):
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
    thread = _owner_query()
    items = []
    failed = []

    @callback
    def visit(h, _):
        try:
            owner = C.c_uint32()
            if thread(h, C.byref(owner)) and owner.value == pid and visible(h):
                buf = C.create_unicode_buffer(128)
                if name(h, buf, len(buf)) and (buf.value == "Scintilla" or style(h, -16) & 0x00200000 or
                        (buf.value.lower() == "button" and str(control_id(h)) in twins)):
                    items.append(h)
            return len(items) <= 64
        except Exception:
            failed.append(True)
            return False

    enum(hwnd, visit, 0)
    require(not failed and len(items) <= 64, "incomplete native enumeration")
    return items


def _ticket_bytes(item):
    return json.dumps(item, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def _public_target(item):
    fields = ("kind", "hwnd", "parent", "id", "rect", "name", "lines", "first", "range")
    view = {k: item[k] for k in fields if k in item}
    # Scroll position is state. The fresh ticket still binds it at dispatch.
    identity = {k: v for k, v in item.items() if k != "first"}
    view["target"] = hashlib.sha256(_ticket_bytes(identity)).hexdigest()
    return view


class NativeControls:
    """Use as a context manager on one thread. No automatic fallback or action replay."""

    def __init__(self, dll=None, *, window_exe=None):
        require(dll is not None or window_exe is None, "window_exe requires the official DLL")
        self.path = BUNDLED_DLL if dll is None else dll
        self._window_exe = window_exe
        self._window_digest = BUNDLED_SHA256 if dll is None else None
        self.handle = None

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
        result = C.c_void_p()
        try:
            rc = fn(self.handle, *args, C.byref(result))
            require(result.value, f"no native result ({rc})")
            obj = json.loads(C.string_at(result))
            if rc or obj.get("ok") is not True:
                code = (obj.get("error") or {}).get("code", rc)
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

    def windows(self, app):
        """List only this executable's windows. Do not guess a target from a title."""
        self._ready()
        require(re.fullmatch(r"[^/\\\x00]+\.exe", app, re.IGNORECASE), "expected EXE name")
        p, n = C.c_void_p, C.c_uint32
        fetch = _bind(self._lib, "list_windows_exact", C.c_int32, p, C.c_char_p, C.c_bool, C.POINTER(p))
        count = _bind(self._lib, "exact_window_list_count", n, p)
        get = _bind(self._lib, "exact_window_list_get", C.POINTER(_ExactWindow), p, n)
        free = _bind(self._lib, "exact_window_list_free", None, p)
        result, items = p(), []
        try:
            require(fetch(self.handle, app.encode(), False, C.byref(result)) == 0 and result.value,
                    "window enumeration failed")
            for i in range(count(result)):
                ptr = get(result, i)
                require(ptr and ptr.contents.version == 2 and ptr.contents.size == C.sizeof(_ExactWindow),
                        "incompatible window record")
                w = ptr.contents.window
                name = (w.app or b"").decode()
                if name.casefold() == app.casefold():
                    items.append(dict(app=name, window_id=(w.id or b"").decode(), pid=w.pid,
                                      title=(w.title or b"").decode()))
            return items
        finally:
            if result.value:
                free(result)

    def controls(self, window, app, *, expected_pid):
        """Return button and checkbox labels from a fresh scoped snapshot, never reusable refs."""
        self._ready()
        require(self._window_digest and re.fullmatch(r"w-[1-9][0-9]*", window),
                "expected a window build and window ID")
        hwnd = _check_owner(window, expected_pid)
        snap = self._read("snapshot", self._observe_window, hwnd)
        _check_owner(window, expected_pid)
        require(snap["complete"] is True and snap["window"]["id"] == window and snap["app"] == app,
                "incomplete snapshot or wrong window/app")
        return [dict(role=node["role"], name=node["name"], states=node.get("states", []))
                for node in walk(snap["tree"]) if node.get("role") in ("button", "checkbox") and node.get("name")]

    def _snapshot_counts(self, window, app, pid, hwnd):
        snap = self._read("snapshot", self._observe_window, hwnd)
        _check_owner(window, pid)
        require(snap["complete"] is True and snap["window"]["id"] == window and snap["app"] == app,
                "incomplete snapshot or wrong window/app")
        counts = {}
        for node in walk(snap["tree"]):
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

    def _targets(self, window, app, pid, *, canvas_only=False):
        self._ready()
        require(self._surface is not None and re.fullmatch(r"w-[1-9][0-9]*", window)
                and isinstance(app, str) and re.fullmatch(r"[^/\\\x00]+\.exe", app, re.IGNORECASE),
                "expected bundled library, window ID and EXE name")
        hwnd = _check_owner(window, pid)
        # Discovery and twins need the whole UIA tree. A selected canvas uses
        # fresh HWND, UIA, document and scroll snapshots before and under lease.
        counts = {} if canvas_only else self._snapshot_counts(window, app, pid, hwnd)
        twins = {key[2] for key, count in counts.items() if count >= 2}
        tickets = []
        for child in _candidate_handles(hwnd, pid, twins):
            require(0 < child <= 0xffffffff, "invalid native child")
            try:
                item = self._read("gs_surface", self._surface, hwnd, pid, child, app.encode(), 0, 0, None)
            except ValueError as error:
                if str(error) == "gs_surface failed: POLICY_DENIED":
                    continue  # Unsupported/invisible panes are not targets.
                raise
            require((item["window"], item["pid"], item["hwnd"], item["app"]) == (hwnd, pid, child, app),
                    "inconsistent child identity")
            if item["kind"] in ("scintilla", "vertical") or counts.get(
                    (item["kind"], item.get("name"), str(item["id"])), 0) >= 2:
                tickets.append(item)
        _check_owner(window, pid)
        return tickets

    def targets(self, window, app, *, expected_pid):
        """Inspect identical native controls, Scintilla editors and vertical scroll surfaces."""
        return [_public_target(t) for t in self._targets(window, app, expected_pid)]

    def surface(self, window, app, command, target, *, expected_pid, name=None, line=None, apply=False):
        """Use one explicit identity, never an ordinal, coordinate, or stored ref."""
        report = {"apply": apply is True, "results": []}
        dispatch = False
        try:
            require(type(apply) is bool and command in _SURFACE_OP and isinstance(target, str)
                    and re.fullmatch(r"[0-9a-f]{64}", target), "expected an inspected target")
            canvas = command in ("fold", "unfold", "scroll")
            step = command in ("line-up", "line-down")
            if step:
                require(name is None and line is None, "scroll step takes no line or name")
            elif canvas:
                require(name is None and type(line) is int and 0 <= line <= 0x7fffffff, "expected zero-based line")
            else:
                require(line is None and isinstance(name, str) and name.strip(), "expected exact control label")
            items = self._targets(window, app, expected_pid, canvas_only=canvas or step)
            matches = [t for t in items if _public_target(t)["target"] == target]
            require(len(matches) == 1, "target missing, changed or ambiguous")
            item = matches[0]
            expected = "button" if command == "click" else "checkbox"
            if canvas or step:
                expected = "scintilla" if canvas else "vertical"
            require(item["kind"] == expected and item.get("name") == name, "wrong role or label")
            if canvas:
                require(line < item["lines"], "line beyond document")
            if not apply:
                return {"apply": False, "results": ["planned"]}
            self._ready()
            hwnd = _check_owner(window, expected_pid)
            encoded = _ticket_bytes(item)
            op = _SURFACE_OP[command]
            report["results"] = ["unknown"]
            dispatch = True
            data = self._read("gs_surface", self._surface, hwnd, expected_pid, item["hwnd"],
                              app.encode(), op, line or 0, encoded)
            valid = {"verify_effect"} if command == "click" else {"state_verified", "already_in_state"}
            if command == "mixed":
                valid.add("control_state_only")
            require((data["hwnd"], data["op"], data["line"]) == (item["hwnd"], op, line or 0)
                    and data["status"] in valid, "unconfirmed surface response")
            report["results"] = [data["status"]]
        except (OSError, ValueError, TypeError, KeyError, AttributeError, C.ArgumentError) as exc:
            report.update(error=str(exc) if isinstance(exc, ValueError) else type(exc).__name__,
                          recheck_before_retry=dispatch)
        return report

    def single(self, window, app, command, name, *, apply=False, expected_pid=None):
        """Both explicit window modes require the intended process ID on every call."""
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
            if self._window_exe is None and self._window_digest is None:
                require(expected_pid is None, "use window_exe or from_window_build for explicit windows")
                snap = self._read("snapshot", self._observe, app.encode("utf-8"), 0, 10, True, True)
                jobs, results = resolve_targets(snap, window, app, actions)
            else:
                hwnd = _check_owner(window, expected_pid)
                if self._window_digest:
                    snap = self._read("snapshot", self._observe_window, hwnd)
                    jobs, results = resolve_targets(snap, window, app, actions,
                                                    native_tristate=self._control is not None)
                else:
                    # The upstream DLL needs one scoped CLI observation to obtain qualified refs.
                    exe = _verified(self._window_exe, EXE_SHA256, ".exe")
                    jobs, results = plan(exe, window, app, actions, independent=False)
                _check_owner(window, expected_pid)
            report["results"] = results
            if apply and jobs:
                _check_scope()
                require(self._home == os.getenv("AGENT_DESKTOP_HOME"), "snapshot namespace changed")
                if self._control is None:
                    check_background_window(window)
                _, verb, ref = jobs[0]
                results[0] = "unknown"
                dispatch = True
                if verb == "mixed":
                    data = self._read("execute_by_ref", self._mixed, ref.encode("ascii"), hwnd, expected_pid)
                elif self._control is not None:
                    action = _Action(kind=KINDS[verb])
                    data = self._read("execute_by_ref", self._control, ref.encode("ascii"),
                                      C.byref(action), hwnd, expected_pid)
                else:
                    action = _Action(kind=KINDS[verb])
                    data = self._read("execute_by_ref", self._act, ref.encode("ascii"), C.byref(action), HEADLESS)
                results[0] = outcome(verb, data)
        except (OSError, subprocess.TimeoutExpired, ValueError, TypeError, KeyError, AttributeError,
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
    mode.add_argument("--scroll-line", choices=("up", "down"), help="Step a native vertical scroll surface")
    parser.add_argument("--target", help="Exact token from --targets for a duplicate control or canvas")
    parser.add_argument("--app")
    parser.add_argument("--window-id")
    parser.add_argument("--pid", type=int)
    parser.add_argument("--apply", action="store_true", help="Execute the action (default: preview)")
    args = parser.parse_args(argv)
    target = args.controls or args.targets or args.action or args.canvas or args.scroll_line
    if args.apply and not (args.action or args.canvas or args.scroll_line):
        parser.error("--apply requires an action")
    if args.target is not None and not (args.canvas or args.action or args.scroll_line):
        parser.error("--target requires an action")
    if args.scroll_line and not args.target:
        parser.error("--scroll-line requires --target")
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
            elif args.target is not None:
                command, value = args.action or args.canvas or ("line-" + args.scroll_line, None)
                report = desktop.surface(args.window_id, args.app, command, args.target,
                                         name=value if args.action else None,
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
