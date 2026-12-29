import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch
import artifex as wc

class Checks(unittest.TestCase):
    def test_skill_names_and_prompts(self):
        readme=(wc.ROOT/"README.md").read_text(encoding="utf-8")
        for root,_ in wc.catalog():
            with self.subTest(skill=root.name):
                self.assertTrue(root.name.startswith("gs-"))
                ui=(root/"agents/openai.yaml").read_text(encoding="utf-8")
                self.assertRegex(ui, r"""(?m)^ +display_name: *["']?gs-""")
                self.assertRegex(ui, rf"(?m)^ +default_prompt:.*\${re.escape(root.name)}(?![a-z0-9-])")
                self.assertIn(f"(skills/{root.name}/SKILL.md)",readme)
                self.assertIn(f"`${root.name}`",readme)

    def test_links(self):
        packages=list(wc.catalog())
        self.assertIn("gs-artifex",[root.name for root,_ in packages])
        for root,_ in packages:
            with self.subTest(skill=root.name):
                self.check_links(root)

    def check_links(self,root):
        for doc in root.rglob("*.md"):
            for rel in re.findall(r"\]\(([^)]+)\)",doc.read_text(encoding="utf-8")):
                if rel.startswith(("https://","http://","#")):
                    continue
                p=(doc.parent/rel.split("#")[0]).resolve()
                self.assertTrue(p.is_relative_to(root.resolve()) and p.is_file(),(doc,rel))

    def test_library_isolation(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder).resolve()
            home=root/"home"
            script=root/"artifex.py"
            script.write_bytes((wc.ROOT/"artifex.py").read_bytes())
            env=dict(os.environ,CODEX_HOME=str(home),USERPROFILE=str(home),HOME=str(home))
            def run(*args, ok=True):
                proc=subprocess.run([sys.executable,"-B",str(script),*args],
                                    env=env,capture_output=True,text=True)
                self.assertEqual(proc.returncode==0,ok,(proc.stdout,proc.stderr))
                return proc.stdout
            for name in ["gs-artifex","gs-demo-two"]:
                src=root/"skills"/name
                (src/"references").mkdir(parents=True)
                (src/"SKILL.md").write_text(f"---\nname: {name}\ndescription: Test\n---\n")
                (src/"references/example.txt").write_bytes(name.encode())
            self.assertEqual([line.split()[0] for line in run("list").splitlines()],
                             ["gs-artifex","gs-demo-two"])
            self.assertFalse(home.exists())
            run("skill-only","--skill","gs-demo-two")
            target=home/"skills/gs-demo-two"
            self.assertEqual(wc.manifest(src),wc.manifest(target))
            self.assertFalse((home/"skills/gs-artifex").exists())
            run("skill-only")
            original=wc.manifest(home/"skills/gs-artifex")
            (src/"references/example.txt").write_bytes(b"revision")
            run("audit","--skill","gs-demo-two",ok=False)
            run("skill-only","--skill","gs-demo-two")
            run("audit","--skill","gs-demo-two")
            self.assertEqual(original,wc.manifest(home/"skills/gs-artifex"))
            self.assertFalse((home/"config.toml").exists())
            self.assertFalse((home/"mcp").exists())
            for invalid in ("../gs-artifex","unknown","GS-DEMO-TWO","con",""):
                run("skill-only","--skill",invalid,ok=False)
            (home/".cc-switch/skills/gs-demo-two").mkdir(parents=True)
            run("skill-only","--skill","gs-demo-two",ok=False)
            (src/"SKILL.md").write_text("---\nname: other\ndescription: Test\n---\n")
            run("list",ok=False)

    def test_archive_separates_skills(self):
        import io, zipfile
        rev="c"*40
        data=io.BytesIO()
        with zipfile.ZipFile(data,"w") as z:
            for name in ["gs-artifex","gs-demo","gs-demo-two"]:
                z.writestr(f"praxis-gs-{rev}/skills/{name}/SKILL.md",name.encode())
        data.seek(0)
        with patch("subprocess.check_output",return_value=rev+"\trefs/heads/main"), \
             patch("urllib.request.urlopen",return_value=data):
            self.assertEqual(wc.github_manifest("gs-demo"),{"SKILL.md":wc.sha(b"gs-demo")})

    def test_existing(self):
        source=b'[mcp_servers.unreal-mcp]\r\nurl = "http://127.0.0.1:8000/mcp"\r\nenabled = true\r\n[mcp_servers.other]\r\ncommand = "abc"\r\n'
        out=wc.native_config(source)
        self.assertEqual(wc.native_config(out),out)
        self.assertEqual(tomllib.loads(out.decode())["mcp_servers"]["other"],{"command":"abc"})
        with self.assertRaises(ValueError): wc.native_config(source.replace(b"8000",b"8001"))
        with self.assertRaises(ValueError): wc.native_config(source.replace(b"true",b"false"))

    def test_install_and_edits(self):
        with tempfile.TemporaryDirectory() as folder:
            home=Path(folder).resolve()
            env=dict(os.environ,CODEX_HOME=str(home),USERPROFILE=str(home),HOME=str(home))
            cmd=[sys.executable,"-B",str(wc.ROOT/"artifex.py"),"skill-only"]
            for _ in range(2):
                subprocess.run(cmd,env=env,check=True,capture_output=True)
            self.assertFalse((home/"config.toml").exists())
            f=home/"skills/gs-artifex/SKILL.md"
            f.write_bytes(b"local changes")
            self.assertNotEqual(subprocess.run(cmd,env=env,capture_output=True).returncode,0)
            self.assertEqual(f.read_bytes(),b"local changes")

    def test_skill_only_payload(self):
        with tempfile.TemporaryDirectory() as folder:
            home=Path(folder).resolve()
            config=home/"config.toml"
            existing=b'[mcp_servers.example]\nenabled = false\n'
            config.write_bytes(existing)
            subprocess.run([sys.executable,"-B",str(wc.ROOT/"artifex.py"),"skill-only"],
                           env=dict(os.environ,CODEX_HOME=str(home),USERPROFILE=str(home),HOME=str(home)),check=True,capture_output=True)
            self.assertEqual(config.read_bytes(),existing)
            self.assertFalse((home/"mcp").exists())
            for rel in ("SKILL.md","agents/openai.yaml","references/threejs.md",
                        "references/shaders.md","references/live.md"):
                path=Path("skills/gs-artifex")/rel
                self.assertEqual((home/path).read_bytes(),(wc.ROOT/path).read_bytes())

    def test_managed_skill_protected(self):
        with tempfile.TemporaryDirectory() as folder:
            base=Path(folder)
            for location in [".cc-switch",".agents"]:
                managed=base/location/"skills/gs-artifex"
                managed.mkdir(parents=True)
                with patch.object(wc,"skill_roots",return_value=[managed]):
                    with self.assertRaisesRegex(ValueError,"CC Switch"):
                        wc.deploy(skill_only=True)
                    with patch.object(wc,"update") as update, patch.object(sys,"argv",["artifex.py","update"]):
                        with self.assertRaisesRegex(ValueError,"CC Switch"):
                            wc.main()
                        update.assert_not_called()

    def test_legacy_install_preserved(self):
        for old in ("worldcraft","artifex","code-to-video","lean-code","scroll-story","technique-study","gs-desktop"):
            renamed={"worldcraft":"gs-artifex","gs-desktop":"gs-agent-desktop"}
            name=renamed.get(old,"gs-"+old)
            for location in (".cc-switch",".agents",".codex"):
                with self.subTest(old=old,location=location), tempfile.TemporaryDirectory() as folder:
                    home=Path(folder).resolve()
                    legacy=home/location/"skills"/old/"SKILL.md"
                    legacy.parent.mkdir(parents=True)
                    legacy.write_bytes(b"custom")
                    target=home/".codex/skills"/name
                    with patch.object(Path,"home",return_value=home), patch.object(wc,"SKILL",target):
                        with self.assertRaisesRegex(ValueError,"Previous Skill") as exc:
                            wc.require_standalone(name)
                        self.assertIn(str(legacy.parent),str(exc.exception))
                        self.assertEqual(legacy.read_bytes(),b"custom")
                        self.assertFalse(target.exists())

    def test_mcp_only_preserves_skill(self):
        with tempfile.TemporaryDirectory() as folder:
            home=Path(folder).resolve()
            skill=home/"skills/gs-artifex"
            skill.mkdir(parents=True)
            (skill/"SKILL.md").write_bytes(b"owned by CC Switch")
            before=wc.manifest(skill)
            with patch.multiple(wc, HOME=home,SKILL=skill,BRIDGE=home/"mcp/unreal-local/bridge.py",
                                CONFIG=home/"config.toml",STATE=home/"artifex-managed.json"), \
                 patch.object(wc,"check"), patch.object(sys,"platform","win32"):
                for args in (["mcp-only"],["install","--cc-switch"]):
                    with patch.object(sys,"argv",["artifex.py",*args]):
                        wc.main()
                    self.assertEqual(before,wc.manifest(skill))
                    self.assertEqual(wc.BRIDGE.read_bytes(),(wc.ROOT/"mcp/bridge.py").read_bytes())
                    self.assertIn("unreal-mcp",wc.settings())
                    self.assertNotIn("skills/",wc.STATE.read_text())

    def test_audit_detects_drift(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            master=root/"gs-artifex"
            master.mkdir()
            f=master/"SKILL.md"
            f.write_bytes(b"one")
            with patch.object(wc,"ROOT",root),patch.object(wc,"SKILL",master), \
                 patch.object(Path,"home",return_value=root):
                source=root/"skills/gs-artifex"
                source.mkdir(parents=True)
                (source/"SKILL.md").write_bytes(b"one")
                wc.audit(cc_root=master)
                f.write_bytes(b"two")
                with self.assertRaises(ValueError):
                    wc.audit(cc_root=master)
                self.assertEqual(f.read_bytes(),b"two")
                with self.assertRaises(ValueError):
                    wc.audit(cc_root=source,agents=[root/"missing"])

    def test_pinned_remote(self):
        import io, zipfile
        from http.client import IncompleteRead
        rev="b"*40
        data=io.BytesIO()
        with zipfile.ZipFile(data,"w") as z:
            z.writestr("praxis-gs-"+rev+"/skills/gs-artifex/SKILL.md",b"example")
            z.writestr("praxis-gs-"+rev+"/README.md",b"other")
        data.seek(0)
        with patch("subprocess.check_output",return_value=rev+"\trefs/heads/main"), \
             patch("urllib.request.urlopen",side_effect=[IncompleteRead(b"partial"),data]):
            self.assertEqual(wc.github_manifest(),{"SKILL.md":wc.sha(b"example")})

    def test_release_fallback(self):
        from urllib.error import HTTPError
        from unittest.mock import MagicMock
        page=MagicMock()
        page.__enter__.return_value.url="https://github.com/newo-ether/blender-mcp/releases/tag/v1.16.1"
        def limit(): return HTTPError("https://api.github.com",403,"limit",{},None)
        with patch("urllib.request.urlopen",side_effect=[limit(),page]):
            self.assertEqual(wc.latest(),"v1.16.1")
        page.__enter__.return_value.url="https://example.org/tag/v9.9.9"
        with patch("urllib.request.urlopen",side_effect=[limit(),page]):
            with self.assertRaises(ValueError): wc.latest()

    def test_client(self):
        packets=[{"jsonrpc":"2.0","id":i,"method":name,"params":params} for i,(name,params) in enumerate([
            ("initialize",{"protocolVersion":"2025-06-18"}),("tools/list",{}),("tools/call",{"name":"invalid"}),("ping",{})])]
        res=subprocess.run([sys.executable,"-I","-B",str(wc.ROOT/"mcp/bridge.py")],
            input="".join(json.dumps(p)+"\n" for p in packets),text=True,capture_output=True,check=True,timeout=8)
        x=[json.loads(line) for line in res.stdout.splitlines()]
        self.assertEqual([p["id"] for p in x],list(range(4)))
        self.assertEqual(x[0]["result"]["protocolVersion"],"2025-06-18")
        self.assertEqual({t["name"] for t in x[1]["result"]["tools"]},{"editor_status","call_tool","describe_toolset","list_toolsets"})
        self.assertTrue(x[2]["result"]["isError"])
        self.assertEqual(x[3]["result"],{})

    def test_blender_target(self):
        with self.assertRaises(ValueError): wc.install_blender("not-a-blender-target","latest")
        with tempfile.TemporaryDirectory() as d:
            f=Path(d)/"blender.exe"
            f.touch()
            with self.assertRaises(ValueError): wc.install_blender(f,"main")
            with patch.object(wc,"settings",return_value={"blender_mcp":{"enabled":False}}):
                with self.assertRaises(ValueError): wc.install_blender(f,"v1.16.1")

if __name__=="__main__": unittest.main()
