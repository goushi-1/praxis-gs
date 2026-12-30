"""Plan or apply independent semantic actions in one known, stable Windows window."""
import ctypes as C
from functools import cache
import json
from pathlib import Path
import re
import subprocess


CONTROLS = {"click": ("button", "Click"), "check": ("checkbox", "Toggle"),
            "uncheck": ("checkbox", "Toggle")}


def require(condition, message):
    if not condition:
        raise ValueError(message)


class _GuiThreadInfo(C.Structure):
    _fields_ = [("size", C.c_uint32), ("flags", C.c_uint32),
                ("active", C.c_void_p), ("focus", C.c_void_p), ("capture", C.c_void_p),
                ("menu", C.c_void_p), ("move", C.c_void_p), ("caret", C.c_void_p),
                ("rect", C.c_int32 * 4)]


@cache
def _window_queries():
    user = C.WinDLL("user32", winmode=0x800)
    thread = user.GetWindowThreadProcessId
    thread.argtypes = (C.c_void_p, C.POINTER(C.c_uint32))
    thread.restype = C.c_uint32
    child = user.GetWindow
    child.argtypes = (C.c_void_p, C.c_uint32)
    child.restype = C.c_void_p
    info = user.GetGUIThreadInfo
    info.argtypes = (C.c_uint32, C.POINTER(_GuiThreadInfo))
    info.restype = C.c_int32
    return thread, child, info


def check_background_window(window):
    # A native child press can activate an inactive top-level window even
    # through a semantic action. Ask the target thread, never move focus.
    hwnd = int(window[2:])
    require(0 < hwnd <= 0xffffffff, "invalid window handle")
    thread, child, info = _window_queries()
    tid = thread(hwnd, None)
    require(tid, "window closed before action")
    if child(hwnd, 5):  # GW_CHILD. Windowless providers keep the normal policy.
        state = _GuiThreadInfo(C.sizeof(_GuiThreadInfo))
        require(info(tid, C.byref(state)), "cannot check target thread activity")
        require(state.active == hwnd, "inactive native window may take focus")


def run(exe, command, *args):
    # Pipe the CLI's JSON directly. On Windows, avoid starting a hidden console
    # for each snapshot and action. The native interaction policy is unchanged.
    proc = subprocess.run([exe, command, *args], stdin=subprocess.DEVNULL, capture_output=True,
                          timeout=70 if command == "batch" else 15,
                          creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
    result = json.loads(proc.stdout)
    if proc.returncode or result.get("ok") is not True:
        code = (result.get("error") or {}).get("code", "unknown")
        raise ValueError(f"{command} failed: {code}")
    require(result["command"] == command, "wrong response command")
    return result["data"]


def walk(node):
    yield node
    for child in node.get("children", []):
        yield from walk(child)


def plan(exe, window, app, actions, independent):
    require(re.fullmatch(r"w-[1-9][0-9]*", window) and app.strip(), "specify one window and app")
    require(len(actions) == 1 or independent, "confirm independent actions with --independent")
    require(all(cmd in CONTROLS and isinstance(name, str) and name.strip() for cmd, name in actions),
            "invalid action or name")
    snap = run(exe, "snapshot", "--window-id", window, "-i", "--compact")
    return resolve_targets(snap, window, app, actions)


def resolve_targets(snap, window, app, actions, *, native_tristate=False):
    """Validate the whole observation before preparing any action."""
    require(snap["complete"] is True and snap["window"]["id"] == window and snap["app"] == app,
            "incomplete snapshot or wrong window/app")
    sid = snap["snapshot_id"]
    require(re.fullmatch(r"s[a-z0-9]+", sid), "invalid snapshot id")
    kinds = {**CONTROLS, "mixed": ("checkbox", "Toggle")} if native_tristate else CONTROLS
    targets = {(kinds[cmd][0], name): [] for cmd, name in actions}
    for node in walk(snap["tree"]):
        key = (node.get("role"), node.get("name"))
        if key in targets:
            targets[key].append(node)
    seen, jobs, results = set(), [], []
    for i, (cmd, name) in enumerate(actions):
        role, capability = kinds[cmd]
        matches = targets[role, name]
        require(len(matches) == 1, f"target {i}: missing or ambiguous")
        node = matches[0]
        ref = node.get("ref_id", "")
        require(re.fullmatch(rf"@{sid}:e[0-9]+", ref) and ref not in seen,
                f"target {i}: missing, stale or repeated ref")
        seen.add(ref)
        states = node.get("states", [])
        available = node.get("available_actions", [])
        require(isinstance(available, list) and capability in available and isinstance(states, list)
                and not {"disabled", "offscreen", "hidden"}.intersection(states)
                and (not {"mixed", "indeterminate"}.intersection(states)
                     or (native_tristate and role == "checkbox" and "checked" not in states)),
                f"target {i}: unavailable or indeterminate")
        # An absent state list alone does not prove that a checkbox is clear.
        if cmd == "check" and "checked" in states:
            results.append("observed_checked")
        else:
            jobs.append((i, cmd, ref))
            results.append("planned")
    return jobs, results


def outcome(cmd, data):
    require(data["action"] == ("toggle" if cmd == "mixed" else cmd), "wrong action")
    delivery = data["disposition"]["delivery"]
    if cmd == "click":
        require(delivery in ("delivered_verified", "delivered_unverified"), "uncertain click")
        return "verify_effect"
    post = data["post_state"]
    states = post.get("states", [])
    already = delivery == "not_delivered" and any(
        step.get("label") == "AlreadyInState" and step.get("outcome") == "skipped"
        and step.get("verified") is True for step in data.get("steps", []))
    require((delivery == "delivered_verified" or already) and post["role"] == "checkbox"
            and post["enabled"] is True and post["offscreen"] is False and isinstance(states, list)
            and bool({"mixed", "indeterminate"}.intersection(states)) == (cmd == "mixed")
            and ("checked" in states) == (cmd == "check"), "unconfirmed checkbox state")
    if cmd == "mixed" and not already and any(
            step.get("label") == "Win32.ManualMixedControlOnly" for step in data.get("steps", [])):
        return "control_state_only"
    return "already_in_state" if already else "state_verified"


def execute(exe, jobs, results):
    if len(jobs) == 1:
        i, cmd, ref = jobs[0]
        results[i] = outcome(cmd, run(exe, cmd, ref))
        return
    entries = [{"command": cmd, "args": {"ref_id": ref}} for _, cmd, ref in jobs]
    batch = run(exe, "batch", "--stop-on-error", json.dumps(entries, separators=(",", ":")))
    rows = batch["results"]
    require(batch["total_entries"] == len(jobs) == len(rows), "unexpected batch size")
    for j, ((i, cmd, _), row) in enumerate(zip(jobs, rows)):
        require(row["index"] == j and row["command"] == cmd and row["execution"] == "completed"
                and row["ok"] is True, f"target {i}: failed or not completed")
        results[i] = outcome(cmd, row["data"])
    require(batch["completed_entries"] == len(jobs) and batch["not_started_entries"] == 0
            and not batch.get("stopped"), "incomplete batch")


def perform(exe, window, app, actions, *, apply=False, independent=False):
    """Run one group in the caller's Python process. Never retain a snapshot between calls.

    Pass a list of (command, exact name) pairs. Check 'error' and verify click effects
    in the application before issuing another group.
    """
    report = {"apply": apply is True, "results": []}
    dispatch = False
    try:
        require(type(apply) is bool and type(independent) is bool, "flags must be booleans")
        exe = Path(exe)
        require(exe.is_absolute() and exe.suffix.lower() == ".exe" and exe.is_file(),
                "expected an absolute path to an existing .exe")
        require(isinstance(actions, (tuple, list)) and 1 <= len(actions) <= 8
                and all(isinstance(pair, (tuple, list)) and len(pair) == 2 for pair in actions),
                "expected 1 to 8 action pairs")
        actions = tuple((cmd, name) for cmd, name in actions)
        jobs, results = plan(exe, window, app, actions, independent)
        report["results"] = results
        if apply and jobs:
            check_background_window(window)
            dispatch = True
            for i, _, _ in jobs:
                results[i] = "unknown"
            execute(exe, jobs, results)
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError, KeyError, AttributeError) as exc:
        report["error"] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        report["recheck_before_retry"] = dispatch
    return report


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--exe", type=Path, required=True, help="Trusted native EXE, absolute path")
    parser.add_argument("--window-id", required=True)
    parser.add_argument("--app", required=True, help="Exact app field in the window snapshot")
    parser.add_argument("--action", action="append", nargs=2, required=True,
                        metavar=("click|check|uncheck", "EXACT_NAME"))
    parser.add_argument("--independent", action="store_true", help="No step depends on earlier effects")
    parser.add_argument("--apply", action="store_true", help="Send actions (default: only inspect)")
    args = parser.parse_args()
    report = perform(args.exe, args.window_id, args.app, args.action,
                     apply=args.apply, independent=args.independent)
    print(json.dumps(report))
    return 2 if "error" in report else 0


if __name__ == "__main__":
    raise SystemExit(main())
