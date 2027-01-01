"""One-shot GS desktop read commands. No actions, downloads or fallback executables."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from desktop_guides import GuideError, skills


class _Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kw):
        super().__init__(*args, allow_abbrev=False, **kw)

    def error(self, message):
        # Unexpected arguments can contain private names. Do not echo them.
        raise GuideError("invalid_input")


def _parse(argv):
    parser = _Parser(prog="gs_desktop.py", description="Read GS guides and local runtime diagnostics.")
    parser.add_argument("--json", action="store_true", help="return a JSON envelope")
    group = parser.add_subparsers(dest="command", required=True)
    for name in ("version", "status", "permissions"):
        group.add_parser(name)
    guides = group.add_parser("skills").add_subparsers(dest="query", required=True)
    for name in ("list", "path"):
        guides.add_parser(name)
    get = guides.add_parser("get")
    get.add_argument("name")
    form = get.add_mutually_exclusive_group()
    form.add_argument("--full", action="store_true")
    form.add_argument("--reference", "--ref")
    # Permit the global output switch after a subcommand as well.
    if argv.count("--json") == 1 and "--" not in argv:
        argv = ["--json", *(word for word in argv if word != "--json")]
    return parser.parse_args(argv)


def _diagnose(command):
    import desktop_task as desktop
    try:
        with desktop.DesktopTask() as task:
            return getattr(task, command)()
    except (ValueError, OSError, AttributeError, TypeError) as exc:
        raise GuideError(desktop._native_error(exc)) from None


def main(argv=None):
    try:
        args = _parse(list(sys.argv[1:] if argv is None else argv))
        if args.command == "skills":
            data = (skills("get", args.name, full=args.full, reference=args.reference)
                    if args.query == "get" else skills(args.query))
            if args.query == "get" and not args.json:
                print(data["content"], end="" if data["content"].endswith("\n") else "\n")
                return 0
        else:
            data = _diagnose(args.command)
        print(json.dumps(dict(ok=True, data=data), allow_nan=False))
        return 0
    except GuideError as error:
        print(json.dumps(dict(ok=False, error=dict(code=error.code, delivery="not_sent"))))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
