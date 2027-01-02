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
    _queries(group)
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


def _queries(group):
    group.add_parser("list-displays")
    surfaces = group.add_parser("list-surfaces", help="process-wide candidates, no window attribution")
    surfaces.add_argument("--target-stdin", action="store_true", required=True,
                          help="read a single exact inventory record from stdin")
    surfaces.add_argument("--titles", action="store_true", help="include titles from this process")
    surfaces.add_argument("--timeout-ms", type=int, default=3000)
    for key in ("list-apps", "list-windows"):
        part = group.add_parser(key)
        part.add_argument("--app")
        part.add_argument("--pid", type=int)
        part.add_argument("--timeout-ms", type=int, default=5000)
        if key == "list-windows":
            part.add_argument("--titles", action="store_true")
    for key in ("snapshot", "find", "get", "is"):
        part = group.add_parser(key)
        part.add_argument("--target-stdin", action="store_true", required=True,
                          help="read one inventory exact record as JSON from stdin")
        part.add_argument("--depth", type=int, default=16)
        part.add_argument("--timeout-ms", type=int, default=3000)
        for prop in ("id", "role", "name"):
            part.add_argument("--"+prop)
        if key in ("snapshot", "find"):
            part.add_argument("--limit", type=int, default=50)
            part.add_argument("--fields", help="comma separated, observation-local references excluded")
        else:
            part.add_argument("property")


def _target():
    def unique(pairs):
        data = dict(pairs)
        if len(data) != len(pairs):
            raise GuideError("invalid_input")
        return data
    def reject(_):
        raise GuideError("invalid_input")
    try:
        raw = sys.stdin.read(65537)
        if len(raw) > 65536:
            raise GuideError("invalid_input")
        data = json.loads(raw, object_pairs_hook=unique, parse_constant=reject)
        if type(data) is not dict:
            raise GuideError("invalid_input")
        return data
    except (OSError, ValueError, RecursionError, AttributeError):
        raise GuideError("invalid_input") from None


def _read(args):
    import desktop_task as desktop
    from desktop_queries import observe
    command = args.command
    target = _target() if getattr(args, "target_stdin", False) else None
    try:
        with desktop.DesktopTask() as task:
            if command in ("status", "permissions", "version"):
                return getattr(task, command)()
            if command == "list-surfaces":
                from desktop_queries import list_surfaces
                return list_surfaces(task, target, titles=args.titles, timeout_ms=args.timeout_ms)
            if command == "list-displays":
                return {"displays":task.displays()}
            if command in ("list-apps","list-windows"):
                data = task.inventory(args.app, pid=args.pid, timeout_ms=args.timeout_ms,
                                      titles=getattr(args, "titles", False))
                del data["apps" if command == "list-windows" else "windows"]
                return data
            selector = {k:getattr(args, k) for k in ("id","name","role") if getattr(args, k) is not None}
            fields = desktop.DEFAULT_FIELDS if getattr(args, "fields", None) is None else args.fields.split(",")
            return observe(task, command, target, where=selector, key=getattr(args, "property", None),
                           limit=getattr(args, "limit", 50), fields=fields, depth=args.depth,
                           timeout_ms=args.timeout_ms)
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
            data = _read(args)
        try:
            print(json.dumps(dict(ok=True, data=data), allow_nan=False))
        except (TypeError, ValueError, RecursionError):
            raise GuideError("unavailable") from None
        return 0
    except GuideError as error:
        print(json.dumps(dict(ok=False, error=dict(code=error.code, delivery="not_sent"))))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
