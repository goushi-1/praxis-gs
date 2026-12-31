"""Explicit upstream-only comparison fixture. Never packaged or imported by GS."""
import argparse
import json
from pathlib import Path
import re
from statistics import median
import subprocess
from time import perf_counter
from urllib.error import HTTPError
from urllib.request import Request
from unittest.mock import Mock


def urlopen(*args, **kwargs):
    raise AssertionError("mock responses only")


NPM = "https://registry.npmjs.org/agent-desktop/latest"
RELEASE = "https://api.github.com/repos/vercel-labs/agent-desktop/releases/latest"
RELEASES_PAGE = "https://github.com/vercel-labs/agent-desktop/releases/"
QUERIES = ("status", "permissions", "list-displays")
BATCH = json.dumps([{"command": cmd, "args": {}} for cmd in QUERIES], separators=(",", ":"))


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def stable(version):
    require(isinstance(version, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version),
            "expected stable x.y.z version")
    return tuple(int(n) for n in version.split("."))


def fetch(url):
    with urlopen(Request(url, headers={"User-Agent": "Praxis-GS-Agent-Desktop"}), timeout=10) as response:
        return json.loads(response.read(2_000_000))


def github_release():
    try:
        release = fetch(RELEASE)
    except HTTPError as exc:
        limited = exc.code == 429 or (exc.code == 403 and
            (exc.headers.get("X-RateLimit-Remaining") == "0" or "rate limit" in str(exc.reason).lower()))
        if not limited:
            raise
        exc.close()
        request = Request(RELEASES_PAGE + "latest", method="HEAD", headers={"User-Agent": "Praxis-GS-Agent-Desktop"})
        with urlopen(request, timeout=10) as response:
            match = re.fullmatch(re.escape(RELEASES_PAGE + "tag/v") + r"([0-9]+\.[0-9]+\.[0-9]+)", response.geturl())
            require(response.status == 200 and match, "unconfirmed GitHub release redirect")
            return match.group(1), "releases/latest"
    require(release["draft"] is False and release["prerelease"] is False, "unexpected release")
    return release["tag_name"].removeprefix("v"), "api"


def release_check(version):
    pkg = fetch(NPM)
    require(pkg["name"] == "agent-desktop", "unexpected package")
    npm = pkg["version"]
    tag, source = github_release()
    result = {"npm": npm, "github": tag, "github_source": source}
    candidate = stable(npm)
    if candidate != stable(tag):
        return {**result, "update": "sources_disagree"}
    current = stable(version)
    update = "available" if current < candidate else "ahead" if current > candidate else "current"
    return {**result, "update": update}


def run(exe, command, *args):
    if not isinstance(subprocess.run, Mock):
        raise AssertionError("mock transport only")
    proc = subprocess.run([exe, command, *args], stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=15)
    result = json.loads(proc.stdout)
    if proc.returncode or result.get("ok") is not True:
        error = result.get("error") or {}
        code = error.get("code", "unknown")
        if code == "PERM_DENIED" and "foreign principal" in error.get("message", ""):
            code += " (check state directory owner and AGENT_DESKTOP_HOME)"
        raise ValueError(f"{command} failed: {code}")
    require(result["command"] == command, "unexpected response command")
    return result["data"]


def read_batch(exe):
    batch = run(exe, "batch", "--stop-on-error", BATCH)
    rows = batch["results"]
    require(batch["not_started_entries"] == 0 and batch["completed_entries"] == len(QUERIES)
            and len(rows) == len(QUERIES), "incomplete batch")
    for command, row in zip(QUERIES, rows):
        require(row["command"] == command and row["ok"] is True
                and row["execution"] == "completed", f"failed batch entry: {command}")
    return [row["data"] for row in rows]


def benchmark(exe, pairs):
    def single():
        return [run(exe, name) for name in QUERIES]

    def batch():
        return read_batch(exe)

    def canonical(data):
        return json.dumps(data, sort_keys=True, allow_nan=False)

    baseline = canonical(single())
    require(canonical(batch()) == baseline, "different warmup responses")
    readings = {"single": [], "batch": []}
    for i in range(pairs):
        for method in ((batch, single) if i % 2 else (single, batch)):
            start = perf_counter()
            result = method()
            ms = 1000 * (perf_counter() - start)
            require(canonical(result) == baseline, "observations changed during benchmark")
            readings[method.__name__].append(round(ms, 3))
    return {"queries": QUERIES, "samples_ms": readings,
            "median_ms": {k: round(median(v), 3) for k, v in readings.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True, help="Trusted native .exe, absolute path")
    parser.add_argument("--online", action="store_true", help="Read public npm and GitHub metadata")
    parser.add_argument("--bench", type=int, metavar="PAIRS", help="4 to 40 pairs of read-only probes")
    args = parser.parse_args()
    exe = args.exe
    if not exe.is_absolute() or exe.suffix.lower() != ".exe" or not exe.is_file():
        parser.error("expected an absolute path to an existing .exe")
    if args.bench is not None and not 4 <= args.bench <= 40:
        parser.error("expected 4 to 40 pairs")

    report = {}
    errors = {}
    caught = (OSError, subprocess.TimeoutExpired, ValueError, TypeError, KeyError, AttributeError)
    try:
        version = run(exe, "version")["version"]
        stable(version)
        report["version"] = version
    except caught as exc:
        errors["version"] = str(exc)
    if "version" in report:
        try:
            state = run(exe, "status")
            require(state["version"] == version, "version changed between calls")
            report["status"] = "ok"
        except caught as exc:
            errors["status"] = str(exc)
        if args.online:
            try:
                report.update(release_check(version))
                if report["update"] == "sources_disagree":
                    errors["online"] = "stable releases disagree"
            except caught as exc:
                errors["online"] = str(exc)
        if args.bench and "status" in report:
            try:
                report["bench"] = benchmark(exe, args.bench)
            except caught as exc:
                errors["bench"] = str(exc)
    print(json.dumps({**report, "errors": errors}, indent=2))
    return 2 if errors else 0
