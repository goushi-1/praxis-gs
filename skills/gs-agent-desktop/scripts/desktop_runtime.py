"""Read-only, task-scoped Windows diagnostics. Never access a CLI session store."""
import ctypes as C
import json
import sys

import native_controls as nc
from desktop_task import TaskError, check, _native_error


def _adapter(task):
    task.ready()
    adapter = task.backend.native
    check(isinstance(adapter, nc.NativeControls) and adapter.path == nc.BUNDLED_DLL
          and adapter._window_digest == nc.BUNDLED_SHA256 and task._control_adapter is adapter,
          "diagnostics require the checked task adapter", "unsupported")
    adapter._ready()
    return adapter


def _version(adapter):
    # The version function has no adapter argument. Even an error envelope
    # returned with a nonzero status belongs to the caller.
    version = nc._bind(adapter._lib, "version", C.c_int32, C.POINTER(C.c_void_p))
    result = C.c_void_p()
    try:
        rc = version(C.byref(result))
        if rc:
            raise nc.NativeFailure("version", rc, adapter._lib)
        check(result.value, "missing native version", "unavailable")
        envelope = json.loads(C.string_at(result))
        check(type(envelope) is dict and envelope.get("ok") is True and envelope.get("command") == "version"
              and envelope.get("version") == "2.7" and "error" not in envelope,
              "unexpected version envelope", "unavailable")
        data = envelope.get("data")
        check(type(data) is dict and data.get("target") == "x86_64" and data.get("os") == "windows"
              and data.get("version") == "1.4.1", "unexpected pinned Windows build", "unsupported")
        return dict(version=data["version"], target=data["target"], os=data["os"],
                    protocol=envelope["version"], abi=7, sha256=nc.BUNDLED_SHA256,
                    python=".".join(map(str, sys.version_info[:3])), backend="bundled")
    finally:
        if result.value:
            adapter._free(result)


def _monitors():
    # Mirror the legacy availability check. No screen or window pixels are acquired.
    user = C.WinDLL("user32", winmode=0x800)
    user.GetSystemMetrics.argtypes = [C.c_int]
    return user.GetSystemMetrics(80)  # SM_CMONITORS


def _permissions(adapter):
    # ABI 7 exposes the accessibility decision, not the full permission report.
    probe = nc._bind(adapter._lib, "check_permissions", C.c_int32, C.c_void_p)
    rc = probe(adapter.handle)
    access = {0:"granted", -1:"denied", -12:"unknown"}.get(rc)
    if access is None:
        raise nc.NativeFailure("check_permissions", rc, adapter._lib)
    count = _monitors()
    available = type(count) is int and count > 0
    return dict(accessibility=access, screen_recording="not_required" if available else "unknown",
                automation="not_required", capture_probe="display_present" if available else "inconclusive",
                target_access="not_checked", interaction_authorized=False, request_sent=False)


def diagnose(task, command):
    check(type(command) is str and command in ("version", "permissions", "status"),
          "unknown diagnostic", "unsupported")
    try:
        adapter = _adapter(task)
        if command == "version":
            return _version(adapter)
        if command == "permissions":
            return _permissions(adapter)
        # ad_status also reads a persisted upstream reference store. Only this
        # Python task owns our observations and delivery barriers.
        runtime = _version(adapter)
        access = _permissions(adapter)
        return dict(platform=runtime["os"], version=runtime["version"], runtime=runtime,
                    permissions=access, session_scope="current_task", tracing=False,
                    task=dict(writable=task.write, paused=task.paused,
                              unknown_delivery=bool(task._unconfirmed_dispatch),
                              checkpoint_pending=task._pending_recovery is not None,
                              save_pending=task.counts["save_pending"]),
                    target_access="not_checked", action_permitted=None)
    except TaskError:
        raise
    except (ValueError, OSError, UnicodeError, AttributeError, TypeError, C.ArgumentError) as exc:
        raise TaskError(_native_error(exc), "runtime diagnostic unavailable") from None
