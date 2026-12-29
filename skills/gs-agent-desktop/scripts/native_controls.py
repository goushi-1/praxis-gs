"""Background actions via agent-desktop 1.4.1 Windows x64 with optional window selection."""
import ctypes as C
from functools import cache
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading

from background_controls import CONTROLS, check_background_window, outcome, plan, require, resolve_targets


# Verified release archive and header links are in SKILL.md. No download or DLL discovery.
DLL_SHA256 = "ffcea7ea9a9a4a4d85802b78ca08af0d437ba09b59d4bd5d3e299927eccba798"
EXE_SHA256 = "48a53a92809ea506985ae67d3961327474670964899307e0657ca65ae811192c"
KINDS = {"click": 0, "check": 10, "uncheck": 11}
HEADLESS = 0


class _Action(C.Structure):
    # ABI 7, x64. Only kind is meaningful here. Keep the rest zeroed and 8-byte aligned.
    _fields_ = [("kind", C.c_int32), ("padding", C.c_uint32), ("unused", C.c_uint64 * 11)]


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

    def __init__(self, dll, *, window_exe=None):
        self.path = dll
        self._window_exe = window_exe
        self._window_digest = None
        self.handle = None

    @classmethod
    def from_window_build(cls, dll, *, sha256):
        """Opt in to a trusted build of window_snapshot.patch. Pin its digest independently."""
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
        self._destroy = _bind(lib, "adapter_destroy", None, p)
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

    def single(self, window, app, command, name, *, apply=False, expected_pid=None):
        """Both explicit window modes require the intended process ID on every call."""
        report = {"apply": apply is True, "results": []}
        dispatch = False
        try:
            _check_scope()
            require(self.handle and self.owner is threading.current_thread(), "use an open adapter on its thread")
            require(self._home == os.getenv("AGENT_DESKTOP_HOME"), "snapshot namespace changed")
            require(type(apply) is bool and command in KINDS and command in CONTROLS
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
                    jobs, results = resolve_targets(snap, window, app, actions)
                else:
                    # The upstream DLL needs one scoped CLI observation to obtain qualified refs.
                    exe = _verified(self._window_exe, EXE_SHA256, ".exe")
                    jobs, results = plan(exe, window, app, actions, independent=False)
                _check_owner(window, expected_pid)
            report["results"] = results
            if apply and jobs:
                _check_scope()
                require(self._home == os.getenv("AGENT_DESKTOP_HOME"), "snapshot namespace changed")
                check_background_window(window)
                _, verb, ref = jobs[0]
                action = _Action(kind=KINDS[verb])
                results[0] = "unknown"
                dispatch = True
                data = self._read("execute_by_ref", self._act, ref.encode("ascii"), C.byref(action), HEADLESS)
                results[0] = outcome(verb, data)
        except (OSError, subprocess.TimeoutExpired, ValueError, TypeError, KeyError, AttributeError,
                C.ArgumentError) as exc:
            report["error"] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
            report["recheck_before_retry"] = dispatch
        return report
