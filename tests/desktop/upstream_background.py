"""Isolated legacy protocol tests only. Used with a mocked subprocess. No executable entrypoint."""
import json
from pathlib import Path
import re
import subprocess
from unittest.mock import Mock

from background_controls import CONTROLS, check_background_window, outcome, require, resolve_targets


def run(exe, command, *args):
    # Pipe the CLI's JSON directly. On Windows, avoid starting a hidden console
    # for each snapshot and action. The native interaction policy is unchanged.
    if not isinstance(subprocess.run, Mock):
        raise AssertionError("mock transport only")
    proc = subprocess.run([exe, command, *args], stdin=subprocess.DEVNULL, capture_output=True,
                          timeout=70 if command == "batch" else 15,
                          creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
    result = json.loads(proc.stdout)
    if proc.returncode or result.get("ok") is not True:
        code = (result.get("error") or {}).get("code", "unknown")
        raise ValueError(f"{command} failed: {code}")
    require(result["command"] == command, "wrong response command")
    return result["data"]


def plan(exe, window, app, actions, independent):
    require(re.fullmatch(r"w-[1-9][0-9]*", window) and app.strip(), "specify one window and app")
    require(len(actions) == 1 or independent, "confirm independent actions with --independent")
    require(all(cmd in CONTROLS and isinstance(name, str) and name.strip() for cmd, name in actions),
            "invalid action or name")
    snap = run(exe, "snapshot", "--window-id", window, "-i", "--compact")
    return resolve_targets(snap, window, app, actions)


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
