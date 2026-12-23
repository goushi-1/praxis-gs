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
import worldcraft as wc

class Checks(unittest.TestCase):
    def test_links(self):
        root=wc.ROOT/"skills/worldcraft"
        for doc in root.rglob("*.md"):
            for rel in re.findall(r"\]\(([^)]+)\)",doc.read_text(encoding="utf-8")):
                if rel.startswith(("https://","http://","#")):
                    continue
                p=(doc.parent/rel.split("#")[0]).resolve()
                self.assertTrue(p.is_relative_to(root.resolve()) and p.is_file(),(doc,rel))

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
            env=dict(os.environ,CODEX_HOME=str(home))
            cmd=[sys.executable,"-B",str(wc.ROOT/"worldcraft.py"),"skill-only"]
            for _ in range(2):
                subprocess.run(cmd,env=env,check=True,capture_output=True)
            self.assertFalse((home/"config.toml").exists())
            f=home/"skills/worldcraft/SKILL.md"
            f.write_bytes(b"local changes")
            self.assertNotEqual(subprocess.run(cmd,env=env,capture_output=True).returncode,0)
            self.assertEqual(f.read_bytes(),b"local changes")

    def test_skill_only_payload(self):
        with tempfile.TemporaryDirectory() as folder:
            home=Path(folder).resolve()
            config=home/"config.toml"
            existing=b'[mcp_servers.example]\nenabled = false\n'
            config.write_bytes(existing)
            subprocess.run([sys.executable,"-B",str(wc.ROOT/"worldcraft.py"),"skill-only"],
                           env=dict(os.environ,CODEX_HOME=str(home)),check=True,capture_output=True)
            self.assertEqual(config.read_bytes(),existing)
            self.assertFalse((home/"mcp").exists())
            for rel in ("SKILL.md","agents/openai.yaml","references/threejs.md",
                        "references/shaders.md","references/live.md"):
                path=Path("skills/worldcraft")/rel
                self.assertEqual((home/path).read_bytes(),(wc.ROOT/path).read_bytes())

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
