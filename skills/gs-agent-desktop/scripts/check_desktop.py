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
    mode.add_argument("--list-displays", action="store_true")
    mode.add_argument("--exact-windows", metavar="APP.EXE")
    args = parser.parse_args(argv)
    report = dict(backend="bundled", upstream="1.4.1", input=False, delivery="not_sent",
                  expected_sha256=desktop.nc.BUNDLED_SHA256, ready=False)
    try:
        with desktop.DesktopTask() as task:
            report.update(abi=7, sha256=desktop.nc.BUNDLED_SHA256)
            if args.exact_windows is not None:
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
