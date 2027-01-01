"""Local GS diagnostics. No executables, updates, clipboard or physical input."""
import argparse
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import desktop_task as desktop


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    for name in ("version", "permissions", "status"):
        mode.add_argument("--"+name, dest="query", action="store_const", const=name)
    mode.add_argument("--list-displays", action="store_true")
    mode.add_argument("--exact-windows", metavar="APP.EXE")
    mode.add_argument("--list-apps", action="store_true", help="processes in the current Windows session")
    mode.add_argument("--list-windows", action="store_true", help="top-level windows including hidden helpers")
    mode.add_argument("--diagnose-app", metavar="APP.EXE", help="process and window evidence together")
    parser.add_argument("--app", metavar="APP.EXE", help="exact executable basename for either list")
    parser.add_argument("--pid", type=int)
    parser.add_argument("--titles", action="store_true", help="include titles in an unfiltered window list")
    parser.add_argument("--tray-window", metavar="w-N")
    parser.add_argument("--icon-id", type=int)
    parser.add_argument("--timeout-ms", type=int)
    args = parser.parse_args(argv)
    inventory = args.list_apps or args.list_windows or args.diagnose_app is not None
    if args.app is not None and not (args.list_apps or args.list_windows):
        parser.error("--app requires --list-apps or --list-windows")
    if not inventory and (args.pid is not None or args.timeout_ms is not None):
        parser.error("--pid and --timeout-ms require an inventory request")
    if args.titles and not args.list_windows:
        parser.error("--titles requires --list-windows")
    tray = None
    if args.tray_window is not None or args.icon_id is not None:
        if not (args.diagnose_app and args.pid and args.tray_window and args.icon_id is not None):
            parser.error("supply --diagnose-app, --pid, --tray-window and --icon-id together")
        tray = (args.tray_window, args.icon_id)
    report = dict(backend="bundled", upstream="1.4.1", input=False, delivery="not_sent",
                  expected_sha256=desktop.nc.BUNDLED_SHA256, ready=False)
    try:
        with desktop.DesktopTask() as task:
            report.update(abi=7, sha256=desktop.nc.BUNDLED_SHA256)
            if args.query:
                report.update(command=args.query, data=getattr(task, args.query)())
            elif inventory:
                data = task.inventory(args.app if args.diagnose_app is None else args.diagnose_app,
                                      pid=args.pid, tray=tray, titles=args.titles,
                                      timeout_ms=5000 if args.timeout_ms is None else args.timeout_ms)
                if args.list_apps:
                    del data["windows"]
                elif args.list_windows:
                    del data["apps"]
                report.update(data)
            elif args.exact_windows is not None:
                report["windows"] = task.exact_windows(args.exact_windows)
            else:
                displays = task.displays()
                if args.list_displays:
                    report["displays"] = displays
                report["display_count"] = len(displays)
        report["ready"] = True
    except (ValueError, OSError, AttributeError, TypeError) as exc:
        report["error"] = dict(code=desktop._native_error(exc), stage="observe" if "abi" in report else "load",
                               detail=str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
    print(json.dumps(report, allow_nan=False))
    return 0 if report["ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
