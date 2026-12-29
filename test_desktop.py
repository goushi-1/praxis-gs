import importlib.util
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch
from urllib.error import HTTPError


SCRIPT = Path(__file__).parent / "skills/gs-agent-desktop/scripts/check_desktop.py"
SPEC = importlib.util.spec_from_file_location("check_desktop", SCRIPT)
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class DesktopChecks(unittest.TestCase):
    def test_rate_limit_fallback_requires_official_stable_tag(self):
        limited = HTTPError(check.RELEASE, 403, "Forbidden", {"X-RateLimit-Remaining": "0"}, None)
        with patch.object(check, "fetch", side_effect=limited), patch.object(check, "urlopen") as reader:
            page = reader.return_value.__enter__.return_value
            page.status = 200
            page.geturl.return_value = check.RELEASES_PAGE + "tag/v1.4.1"
            self.assertEqual(check.github_release(), ("1.4.1", "releases/latest"))
            self.assertEqual(reader.call_args.args[0].get_method(), "HEAD")
            for url in ("https://example.org/releases/tag/v1.4.1", check.RELEASES_PAGE + "latest",
                        check.RELEASES_PAGE + "tag/v1.4.1-rc1"):
                page.geturl.return_value = url
                with self.assertRaises(ValueError):
                    check.github_release()

    def test_regular_denial_is_not_a_rate_limit(self):
        denied = HTTPError(check.RELEASE, 403, "Forbidden", {}, None)
        with patch.object(check, "fetch", side_effect=denied), patch.object(check, "urlopen") as reader:
            with self.assertRaises(HTTPError):
                check.github_release()
            reader.assert_not_called()

    def test_release_channels(self):
        pkg = {"name": "agent-desktop", "version": "1.10.0"}
        official = {"tag_name": "v1.10.0", "draft": False, "prerelease": False}
        for local, tag, expected in [
            ("1.9.0", "v1.10.0", "available"),
            ("1.10.0", "v1.10.0", "current"),
            ("2.0.0", "v1.10.0", "ahead"),
            ("1.9.0", "v1.9.0", "sources_disagree"),
        ]:
            with self.subTest(local=local, tag=tag):
                with patch.object(check, "fetch", side_effect=[pkg, dict(official, tag_name=tag)]):
                    self.assertEqual(check.release_check(local)["update"], expected)
        with patch.object(check, "fetch", side_effect=[pkg, dict(official, prerelease=True)]):
            with self.assertRaises(ValueError):
                check.release_check("1.9.0")

    def test_version_and_permission_are_independent(self):
        good = {"version": "2.6", "ok": True, "command": "version", "data": {"version": "1.3.1"}}
        bad = {"ok": False, "error": {"code": "PERM_DENIED", "message": "foreign principal"}}
        replies = [subprocess.CompletedProcess([], i, json.dumps(v)) for i, v in enumerate([good, bad])]
        with patch.object(subprocess, "run", side_effect=replies) as run, \
                patch.object(check, "fetch") as fetch, patch("builtins.print") as output, \
                patch("sys.argv", ["check", "--exe", str(Path.cwd() / "sample.exe"), "--bench", "4"]), \
                patch.object(Path, "is_file", return_value=True):
            self.assertEqual(check.main(), 2)
            report = json.loads(output.call_args.args[0])
            self.assertEqual(report["version"], "1.3.1")
            self.assertIn("AGENT_DESKTOP_HOME", report["errors"]["status"])
            self.assertNotIn("bench", report)
            self.assertEqual(run.call_count, 2)
            fetch.assert_not_called()

    def test_partial_batch_or_wrong_order(self):
        rows = [dict(command=cmd, execution="completed", ok=True, data=i)
                for i, cmd in enumerate(check.QUERIES)]
        data = dict(completed_entries=3, not_started_entries=0, results=rows)
        with patch.object(check, "run", return_value=data):
            self.assertEqual(check.read_batch("exe"), [0, 1, 2])
            for invalid in [dict(results=list(reversed(rows))), dict(not_started_entries=1),
                            dict(results=[rows[0], dict(rows[1], ok=False), rows[2]])]:
                with patch.object(check, "run", return_value={**data, **invalid}):
                    with self.assertRaises(ValueError):
                        check.read_batch("exe")

    def test_changed_data_cannot_win_a_benchmark(self):
        with patch.object(check, "run", return_value=1), \
                patch.object(check, "read_batch", side_effect=[[1, 1, 1], [1, 0, 1]]):
            with self.assertRaisesRegex(ValueError, "observations changed"):
                check.benchmark("exe", 4)
