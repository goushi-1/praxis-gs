"""Offline regression tests for Blender lookups and staged updates."""
import io
from pathlib import Path
import posixpath
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

from tools import blender_snapshot as snapshot

SKILL = Path(__file__).resolve().parent / "skills/gs-blender"
LOOKUP = SKILL / "scripts/lookup.py"
api = runpy.run_path(str(LOOKUP))


class ReferenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.info, cls.pages = api["load"]()

    def test_one_entry_and_provenance(self):
        self.assertEqual(list(SKILL.rglob("SKILL.md")), [SKILL / "SKILL.md"])
        sources = (SKILL / "references/sources.md").read_text(encoding="utf-8")
        self.assertRegex(self.info["commit"], r"^[a-f0-9]{40}$")
        self.assertIn(self.info["source"] + "/tree/" + self.info["commit"], sources)
        self.assertIn("Blender " + self.info["blender"], sources)
        self.assertEqual(self.info["examples"], sum(k.endswith(".py") for k in self.pages))
        self.assertIn("Blender " + self.info["blender"], self.pages["blender-version-and-context.md"])

    def test_six_routes(self):
        cases = {
            "关键帧": ("f-curve-keyframe-points.md", "FCurveKeyframePoints"),
            "动作槽": ("create-and-access-action-slots.md", "slot"),
            "面板": ("panel-basic-panel-example.md", "bl_label"),
            "扩展": ("creating-extensions.md", "extension"),
            "bpy.utils.register_class": ("utils-register-class.md", "register_class"),
            "相机焦距": ("camera-lens.md", "millimeters"),
            "链接库": ("link-append.md", "Link"),
            "bpy.ops.wm.append": ("wm-append.md", "filepath"),
            "bpy.types.MaterialSlot.link": ("material-slot.md", "OBJECT"),
            "bpy.ops.object.mode_set": ("object-mode-set.md", "toggle"),
            "修改器": ("object-modifier-add.md", "use_selected_objects"),
            "求值": ("id-evaluated-get.md", "depsgraph"),
        }
        for query, (suffix, evidence) in cases.items():
            with self.subTest(query=query):
                key, _ = api["find"](self.pages, query, 1)[0]
                self.assertEqual(posixpath.basename(key), suffix)
                self.assertIn(evidence, self.pages[key])
        self.assertFalse(api["find"](self.pages, "bpy.ops.gs_unknown.this_does_not_exist"))

    def test_internal_links_are_resolvable(self):
        for key, body in self.pages.items():
            if key.endswith(".md"):
                for link in re.findall(r"\]\(([^)]+)\)", body):
                    if link.startswith(("https://", "http://", "#", "mailto:")):
                        continue
                    target = posixpath.join(posixpath.dirname(key), link.partition("#")[0])
                    self.assertTrue(posixpath.normpath(target) in self.pages, (key, link))

    def test_copied_package_does_not_read_outside_or_run_examples(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "gs-blender"
            shutil.copytree(SKILL, root)
            cli = [sys.executable, "-I", "-B", str(root / "scripts/lookup.py")]

            def call(*args):
                return subprocess.run([*cli, *args], cwd=tmp, encoding="utf-8", capture_output=True)

            self.assertEqual(call("--check").returncode, 0)
            example = next(k for k in self.pages if k.endswith(".py"))
            self.assertIn(self.pages[example].strip(), call("--show", example).stdout)
            outside = Path(tmp) / "secret.txt"
            outside.write_text("DO_NOT_DISPLAY", encoding="utf-8")
            bad = call("--show", "../secret.txt")
            self.assertNotEqual(bad.returncode, 0)
            self.assertNotIn("DO_NOT_DISPLAY", bad.stdout + bad.stderr)
            self.assertNotEqual(call("--show", str(outside)).returncode, 0)
            (root / "references/upstream/NOTICE").write_bytes(b"tampered")
            self.assertNotEqual(call("--check").returncode, 0)

    def test_reject_wrong_revision_unsafe_paths_and_license_drift(self):
        rev = "b" * 40
        for path, match in (("references/../index.md", "member"),
                            ("references/install.py", "type"),
                            ("references/empty.md", "text"),
                            ("references/ok.md", "licensing")):
            with self.subTest(path=path):
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w") as z:
                    z.comment = rev.encode()
                    for k in (*snapshot.NOTICES, "SKILL.md", path):
                        z.writestr("AI-SKILL-blender-main/" + k,
                                   "" if k.endswith("empty.md") else "changed")
                with zipfile.ZipFile(buf) as z:
                    with self.assertRaisesRegex(ValueError, "commit"):
                        snapshot.inspect(z, "a" * 40, "5.1")
                    with self.assertRaisesRegex(ValueError, match):
                        snapshot.inspect(z, rev, "5.1")
