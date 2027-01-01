"""Installed guide catalogue and one-shot diagnostic boundary. No desktop is needed."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_desktop_task import d

with patch.object(sys, "path", [str(Path(d.__file__).parent), *sys.path]):
    import desktop_guides as guides
    import gs_desktop as cli


class Guides(unittest.TestCase):
    def invoke(self, *args, expected=0):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(args)
        self.assertEqual(code, expected)
        return buf.getvalue()

    def test_guide_queries_never_open_a_desktop(self):
        with patch.object(d, "DesktopTask", side_effect=AssertionError):
            for args in (("list",), ("path",), ("get", "desktop"), ("get", "platform", "--full")):
                reply = json.loads(self.invoke("skills", *args, "--json"))
                self.assertTrue(reply["ok"])

    def test_list_matches_path_and_is_detached(self):
        first = guides.skills()["skills"]
        self.assertEqual(guides.skills("path")["available"], [g["name"] for g in first])
        first[0]["aliases"].clear()
        self.assertIn("desktop", guides.skills()["skills"][0]["aliases"])
        self.assertEqual(guides.skills("path")["location"], "skill")

    def test_case_insensitive_aliases(self):
        for row in guides.skills()["skills"]:
            for alias in row["aliases"]:
                content = guides.skills("get", " "+alias.upper()+" ")
                self.assertEqual(content["skill"], row["name"])
                self.assertFalse(content["full"])

    def test_text_and_json_outputs(self):
        text = self.invoke("skills", "get", "windows")
        result = json.loads(self.invoke("--json", "skills", "get", "platform"))
        self.assertEqual(text.strip(), result["data"]["content"].strip())
        self.assertIn("Windows x64", text)
        self.assertNotIn("macOS", text)
        self.assertIn("gs-agent-desktop", self.invoke("skills","get","desktop"))

    def test_reference_names_and_full_coverage(self):
        for g in guides.skills()["skills"]:
            bundle = guides.skills("get", g["name"], full=True)
            self.assertTrue(bundle["full"])
            for rel in g["references"]:
                ref = guides.skills("get", g["name"], reference=rel)
                self.assertEqual(ref["reference"], rel)
                self.assertIn(ref["content"].strip(), bundle["content"])
                for alias in (Path(rel).name, Path(rel).stem.upper()):
                    self.assertEqual(guides.skills("get", g["name"], reference=alias), ref)

    def test_ref_cli(self):
        result = json.loads(self.invoke("skills","get","windows","--ref","runtime","--json"))
        self.assertEqual(result["data"]["reference"], "references/runtime.md")

    def test_no_user_paths_or_names_in_errors(self):
        for arg in (r"..\private\windows.md", "private.md", "PRIVATE", "references/../SKILL.md",
                    r"\\host\private", "runtime.md:private", "runtime\x00", "runtіme"):
            with patch.object(guides, "_read", side_effect=AssertionError):
                raw = self.invoke("skills", "get", "windows", "--reference", arg, expected=2)
            self.assertNotIn(arg, raw)
            self.assertEqual(json.loads(raw), {"ok":False, "error":{"code":"invalid_input","delivery":"not_sent"}})

    def test_reject_mixed_or_unknown_inputs(self):
        for args in ((), ("skills",), ("skills", "get", "linux"), ("skills","get","windows","--r","runtime"),
                     ("skills","get","windows","--ref","runtime","--full"), ("skills","list","--full"),
                     ("launch","sensitive"), ("version","--exe","sensitive"), ("status","--apply")):
            raw = self.invoke(*args, expected=2)
            self.assertNotIn("sensitive", raw)
            self.assertEqual(json.loads(raw)["error"]["code"], "invalid_input")

    def test_invalid_python_requests(self):
        for fn in (lambda:guides.skills("path","desktop"), lambda:guides.skills("get","windows",full=1),
                   lambda:guides.skills("get","windows",reference=True), lambda:guides.skills("get",None)):
            with self.assertRaises(guides.GuideError):
                fn()

    def test_missing_or_invalid_doc_never_exposes_partial_output(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(guides, "_ROOT", Path(folder)):
            marker = Path(folder)/"SKILL.md"
            for raw in (None, b"", b"\xff", b"private\0", b"x"*1_048_577, b"private"):
                if raw is not None:
                    marker.write_bytes(raw)
                result = self.invoke("skills","get","desktop","--full",expected=2)
                self.assertNotIn("private", result)
                self.assertEqual(json.loads(result)["error"]["code"], "guide_unavailable")

    def test_denied_path(self):
        with patch.object(Path, "lstat", side_effect=PermissionError("private")):
            with self.assertRaisesRegex(guides.GuideError,"guide_unavailable"):
                guides.skills("get","platform")

    def test_diagnostics_are_read_only(self):
        with patch.object(d, "DesktopTask", autospec=True) as constructor:
            task = constructor.return_value.__enter__.return_value
            for cmd in ("version", "status", "permissions"):
                getattr(task, cmd).return_value = {"kind":cmd}
                message = json.loads(self.invoke(cmd, "--json"))
                self.assertEqual(message, {"ok":True, "data":{"kind":cmd}})
                constructor.assert_called_with()
                getattr(task, cmd).assert_called_once_with()

    def test_diagnostic_failure(self):
        with patch.object(d, "DesktopTask", side_effect=PermissionError("private path")):
            reply = self.invoke("permissions",expected=2)
            self.assertNotIn("private", reply)
            self.assertEqual(json.loads(reply)["error"], {"delivery":"not_sent","code":"permission"})
