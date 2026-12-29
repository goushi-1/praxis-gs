"""Optional in-process single actions for the official agent-desktop 1.4.1 Windows x64 FFI."""
import ctypes as C
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import threading

from background_controls import CONTROLS, outcome, require, resolve_targets


# Verified release archive and header links are in SKILL.md. No download or DLL discovery.
DLL_SHA256 = "ffcea7ea9a9a4a4d85802b78ca08af0d437ba09b59d4bd5d3e299927eccba798"
KINDS = {"click": 0, "check": 10, "uncheck": 11}
HEADLESS = 0


class _Action(C.Structure):
    # ABI 7, x64. Only kind is meaningful here. Keep the rest zeroed and 8-byte aligned.
    _fields_ = [("kind", C.c_int32), ("padding", C.c_uint32), ("unused", C.c_uint64 * 11)]


def _load(path):
    path = Path(path)
    require(sys.platform == "win32" and C.sizeof(C.c_void_p) == 8 and path.is_absolute(),
            "requires Windows x64 and a trusted DLL absolute path")
    path = path.resolve(strict=True)
    with path.open("rb") as stream:
        require(hashlib.file_digest(stream, "sha256").hexdigest() == DLL_SHA256,
                "expected the official Windows x64 1.4.1 DLL")
    return C.CDLL(str(path), winmode=0x800)  # Resolve dependencies in System32.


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

    def __init__(self, dll):
        self.path = dll
        self.handle = None

    def __enter__(self):
        _check_scope()
        require(not self.handle, "already open")
        lib = _load(self.path)
        p, s, i = C.c_void_p, C.c_char_p, C.c_int32
        out = C.POINTER(p)
        require(_bind(lib, "init", i, C.c_uint32)(7) == 0 and
                _bind(lib, "action_size", C.c_size_t)() == C.sizeof(_Action), "incompatible native ABI")
        self._free = _bind(lib, "free_string", None, p)
        self._observe = _bind(lib, "snapshot", i, p, s, i, C.c_uint8, C.c_bool, C.c_bool, out)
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

    def single(self, window, app, command, name, *, apply=False):
        """Only for a known single-window app. Check the observed window before using any ref."""
        report = {"apply": apply is True, "results": []}
        dispatch = False
        try:
            _check_scope()
            require(self.handle and self.owner is threading.current_thread(), "use an open adapter on its thread")
            require(type(apply) is bool and command in KINDS and command in CONTROLS
                    and isinstance(name, str) and name.strip(), "invalid action")
            require(re.fullmatch(r"w-[1-9][0-9]*", window)
                    and re.fullmatch(r"[^/\\\x00]+\.exe", app, re.IGNORECASE), "expected window ID and EXE name")
            # ad_snapshot only takes an app. A wrong window is never an acceptable alternative.
            snap = self._read("snapshot", self._observe, app.encode("utf-8"), 0, 10, True, True)
            jobs, results = resolve_targets(snap, window, app, [(command, name)])
            report["results"] = results
            if apply and jobs:
                _, verb, ref = jobs[0]
                action = _Action(kind=KINDS[verb])
                results[0] = "unknown"
                dispatch = True
                data = self._read("execute_by_ref", self._act, ref.encode("ascii"), C.byref(action), HEADLESS)
                results[0] = outcome(verb, data)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, C.ArgumentError) as exc:
            report["error"] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
            report["recheck_before_retry"] = dispatch
        return report
