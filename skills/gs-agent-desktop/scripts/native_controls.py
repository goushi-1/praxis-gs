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
BUNDLED_SHA256 = "f47e67c6c8b9c1eaee05f16bbf59a5a3a1a309d337c1da169a4cf3c9e8e2e8ca"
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
    parser.add_argument("--app")
    parser.add_argument("--window-id")
    parser.add_argument("--pid", type=int)
    parser.add_argument("--apply", action="store_true", help="Execute the action (default: preview)")
    args = parser.parse_args(argv)
    target = args.controls or args.action
    if args.apply and not args.action:
        parser.error("--apply requires --action")
    if args.self_test and args.app is not None:
        parser.error("--self-test takes no target")
    if not args.self_test and not args.app:
        parser.error("supply --app with the executable name")
    if target and not (args.window_id and args.pid):
        parser.error("supply --window-id and --pid from --list-windows")
    if not target and (args.window_id is not None or args.pid is not None):
        parser.error("only --controls and --action take a window and PID")
    try:
        with NativeControls() as desktop:
            if args.self_test:
                report = dict(ready=True, backend="bundled", sha256=BUNDLED_SHA256, abi=7)
            elif args.list_windows:
                report = dict(windows=desktop.windows(args.app))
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
