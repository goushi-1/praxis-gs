"""Praxis GS Skill library and optional Windows MCP setup. Python 3.11+, standard library."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.request
import urllib.error

ROOT = Path(__file__).resolve().parent
HOME = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
UPSTREAM = "newo-ether/blender-mcp"
CONFIG = HOME / "config.toml"
DEFAULT_SKILL = "gs-artifex"
SKILL = HOME / "skills" / DEFAULT_SKILL
# Guard earlier package names, including the preview desktop package.
PREVIOUS_NAMES = {
    DEFAULT_SKILL: ("artifex", "worldcraft"),
    "gs-code-to-video": ("code-to-video",),
    "gs-lean-code": ("lean-code",),
    "gs-scroll-story": ("scroll-story",),
    "gs-technique-study": ("technique-study",),
    "gs-agent-desktop": ("gs-desktop",),
}
BRIDGE = HOME / "mcp/unreal-local/bridge.py"
STATE = HOME / "artifex-managed.json"
# Keep track of previously managed MCP files after the rename.
if not STATE.exists() and (HOME / "worldcraft-managed.json").is_file():
    STATE = HOME / "worldcraft-managed.json"
OFFICIAL = "https://github.com/goushi-1/praxis-gs.git"
FLAGS = ["-EnablePlugins=ModelContextProtocol,EditorToolset", "-ModelContextProtocolStartServer",
         "-ModelContextProtocolPort=8000", "-ini:Engine:[HTTPServer.Listeners]:DefaultBindAddress=127.0.0.1"]

def read(p):
    return p.read_bytes() if p.is_file() else b""

def settings():
    return tomllib.loads(read(CONFIG).decode("utf-8-sig")).get("mcp_servers", {})

def sha(data):
    return hashlib.sha256(data).hexdigest()

def save(p, new, expected):
    if read(p) != expected or p.is_symlink() or not p.resolve().is_relative_to(HOME):
        raise ValueError(f"Changed or redirected path, stopped: {p}")
    if new == expected:
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=p.parent, delete=False) as f:
        f.write(new)
    if read(p) != expected:
        raise ValueError(f"Concurrent edit: {p}")
    os.replace(f.name, p)

def backup():
    if CONFIG.exists():
        target = HOME / ("config.toml.artifex-" + str(time.time_ns()))
        shutil.copy2(CONFIG, target)
        print("Local Codex configuration backup:", target)

def engine(path):
    root = Path(path).resolve()
    exe = root / "Engine/Binaries/Win64/UnrealEditor.exe"
    for f in [exe,root / "Engine/Plugins/Experimental/ModelContextProtocol/ModelContextProtocol.uplugin",
              root / "Engine/Plugins/Experimental/Toolsets/EditorToolset/EditorToolset.uplugin"]:
        if not f.is_file():
            raise FileNotFoundError(f"UE component missing: {f}. Check this engine installation in Epic Launcher.")
    v = json.loads((root / "Engine/Build/Build.version").read_bytes())
    print("UE installed components:", ".".join(str(v[k+"Version"]) for k in ("Major","Minor","Patch")))
    if (v["MajorVersion"],v["MinorVersion"]) != (5,8):
        print("Warning: only UE 5.8 has been tested. Check live tool schemas before editing.")
    return exe

def native_config(original):
    obj = tomllib.loads(original.decode("utf-8-sig"))
    old = obj.setdefault("mcp_servers",{}).get("unreal-mcp")
    args = ["-I","-B",str(BRIDGE)]
    target = dict(command=sys.executable,args=args,tool_timeout_sec=120,enabled=True)
    if old == target:
        return original
    nl = "\r\n" if b"\r\n" in original else "\n"
    values = nl.join(k+" = "+json.dumps(v,ensure_ascii=False) for k,v in target.items())+nl
    if old is None:
        out = original + (nl+"[mcp_servers.unreal-mcp]"+nl+values).encode()
    elif old in ({"url":"http://127.0.0.1:8000/mcp","enabled":True},{"url":"http://127.0.0.1:8000/mcp"}):
        text=original.decode()
        out=re.sub(r"(?ms)^\[mcp_servers\.unreal-mcp\][^\n]*\n.*?(?=^\[|\Z)",
                   lambda _: "[mcp_servers.unreal-mcp]"+nl+values+nl,text,count=1).encode()
    else:
        raise ValueError("Custom or disabled unreal-mcp entry preserved. Resolve the conflict before installing.")
    obj["mcp_servers"]["unreal-mcp"]=target
    if tomllib.loads(out.decode("utf-8-sig")) != obj:
        raise ValueError("Unexpected config change, stopped")
    return out

def skill_source(name):
    """Select an exact local package, never a path passed by the caller."""
    if (not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*",name) or len(name)>63
            or name in {"con","prn","aux","nul"} or re.fullmatch(r"(?:com|lpt)[0-9]",name)):
        raise ValueError(f"Invalid Skill name: {name}")
    folder=ROOT/"skills"/name
    if not folder.is_dir() or folder.resolve()!=folder or folder.is_symlink():
        raise ValueError(f"Unknown or redirected Skill: {name}")
    return folder

def skill_description(source):
    entry=source/"SKILL.md"
    if not entry.is_file() or entry.resolve()!=entry:
        raise ValueError(f"Missing or redirected entry: {entry}")
    lines=entry.read_text(encoding="utf-8-sig").splitlines()
    if not lines or lines[0]!="---" or "---" not in lines[1:]:
        raise ValueError(f"Missing metadata in {entry}")
    fields=lines[1:lines.index("---",1)]
    def value(key):
        vals=[x.split(":",1)[1].strip().strip("\"'") for x in fields if x.startswith(key+":")]
        if len(vals)!=1 or not vals[0]:
            raise ValueError(f"Missing or duplicate {key} in {entry}")
        return vals[0]
    if value("name")!=source.name:
        raise ValueError(f"Skill name must match the directory: {entry}")
    return value("description")

def catalog():
    for path in sorted((ROOT/"skills").iterdir()):
        if path.is_dir() and not path.name.startswith("."):
            source=skill_source(path.name)
            yield source,skill_description(source)

def skill_roots(name=DEFAULT_SKILL):
    user=Path.home()
    return [user/".cc-switch/skills"/name, user/".agents/skills"/name]

def require_standalone(name=DEFAULT_SKILL):
    target=SKILL.with_name(name)
    managed=skill_roots(name)
    for old_name in PREVIOUS_NAMES.get(name, ()):
        for d in [*managed, target]:
            previous = d.with_name(old_name)
            if os.path.lexists(previous):
                raise ValueError(f"Previous Skill preserved at {previous}. "
                                 f"Migrate to {name} through CC Switch or back up and retire the old Skill first.")
    for p in [*managed, target.parent, target]:
        try:
            p.lstat()
        except FileNotFoundError:
            continue
        if p in managed or p.resolve()!=p or p.is_symlink():
            raise ValueError(f"Shared or redirected Skill detected at {p}. "
                             "Use CC Switch for Skills and mcp-only for connectors.")

def manifest(directory):
    """Read one Skill; allow a linked root, reject nested redirects."""
    base=directory.resolve(strict=True)
    if not base.is_dir():
        raise ValueError(f"Not a Skill directory: {directory}")
    result={}
    def walk(folder):
        for f in folder.iterdir():
            if f.is_symlink() or f.resolve(strict=True)!=f:
                raise ValueError(f"Nested redirect: {f}")
            if f.is_dir():
                walk(f)
            elif f.is_file():
                result[f.relative_to(base).as_posix()]=sha(f.read_bytes())
            else:
                raise ValueError(f"Unexpected file type: {f}")
    walk(base)
    if "SKILL.md" not in result:
        raise ValueError(f"Missing SKILL.md in {directory}")
    return result

def github_manifest(skill=DEFAULT_SKILL):
    """Pin the remote revision before reading its files. Do not run remote code."""
    import io
    import zipfile
    row=subprocess.check_output(["git","ls-remote","--exit-code",OFFICIAL,"refs/heads/main"],
                                text=True,timeout=35).split()
    if len(row)!=2 or row[1]!="refs/heads/main" or not re.fullmatch("[a-f0-9]{40}",row[0]):
        raise ValueError("Cannot verify GitHub main")
    revision=row[0]
    from http.client import HTTPException
    url="https://codeload.github.com/goushi-1/praxis-gs/zip/"+revision
    for attempt in range(2):
        try:
            with urllib.request.urlopen(url,timeout=35) as r:
                payload=r.read(8_000_001)
            if len(payload)>8_000_000:
                raise ValueError("Repository archive too large")
            if not zipfile.is_zipfile(io.BytesIO(payload)):
                raise OSError("Invalid repository archive")
            break
        except (HTTPException, OSError) as exc:
            if attempt:
                raise ValueError(f"Cannot verify GitHub archive: {exc}") from exc
            print("Incomplete GitHub download. Retrying the same revision.")
    prefix=f"praxis-gs-{revision}/skills/{skill}/"
    result={}
    with zipfile.ZipFile(io.BytesIO(payload)) as z:
        if sum(f.file_size for f in z.infolist())>32_000_000:
            raise ValueError("Repository archive too large")
        for f in z.infolist():
            if f.filename.startswith(prefix) and not f.is_dir():
                key=f.filename[len(prefix):]
                if key in result:
                    raise ValueError("Duplicate archive path")
                result[key]=sha(z.read(f))
    if "SKILL.md" not in result:
        raise ValueError("Skill missing from GitHub archive")
    print("GitHub main:", revision)
    return result

def audit(online=False, cc_root=None, agents=(), *, skill=DEFAULT_SKILL):
    source=skill_source(skill)
    expected=github_manifest(skill) if online else manifest(source)
    print("Reference:", "GitHub main" if online else "local checkout (GitHub not checked)")
    targets=[source]
    if cc_root:
        targets.append(cc_root)
    else:
        targets.extend(p for p in skill_roots(skill) if os.path.lexists(p))
        if len(targets)==1:
            print("No standard CC Switch copy found. Use --cc-root for a custom location.")
    known=[".claude",".gemini",".gemini/config",".config/opencode",".grok",".hermes",
           ".pi/agent",".omp/agent",".mcode",".kimi",".dsh",".copilot",".workbuddy",
           ".workbuddy-ai",".codebuddy",".zcode",".qoder",".qoder-cn"]
    targets.append(SKILL.with_name(skill))
    for name in known:
        d=Path.home()/name/"skills"/skill
        if os.path.lexists(d):
            targets.append(d)
    targets.extend(agents)
    bad=[]
    for d in dict.fromkeys(targets):
        try:
            actual=manifest(d)
        except (ValueError,OSError,RuntimeError) as exc:
            print("UNVERIFIED",d,exc)
            bad.append(d)
            continue
        diff=sorted(k for k in actual.keys()|expected.keys() if actual.get(k)!=expected.get(k))
        print("DIFF" if diff else "OK",d,len(actual),"files",", ".join(diff))
        if diff:
            bad.append(d)
    if bad:
        raise ValueError(f"{len(bad)} Skill copies differ or cannot be verified. Preserve local edits before syncing.")

def deploy(skill_only=False, *, mcp_only=False, skill=DEFAULT_SKILL):
    if skill_only and mcp_only:
        raise ValueError("Conflicting installation modes")
    files={}
    if not mcp_only:
        source=skill_source(skill)
        skill_description(source)
        require_standalone(skill)
        target=SKILL.with_name(skill)
        for rel in manifest(source):
            if any(part.startswith(".") or part=="__pycache__" for part in Path(rel).parts):
                raise ValueError(f"Unexpected private or generated file in Skill: {rel}")
            files[target/rel]=(source/rel).read_bytes()
    if not skill_only:
        files[BRIDGE]=(ROOT/"mcp/bridge.py").read_bytes()
    state=read(STATE)
    owned=json.loads(state or b"{}")
    pending=[]
    for p,b in files.items():
        actual=read(p)
        key=p.relative_to(HOME).as_posix()
        if p.exists() and actual!=b and owned.get(key)!=sha(actual):
            raise ValueError(f"Local edits or unmanaged copy, preserved: {p}")
        if p.is_symlink() or not p.resolve().is_relative_to(HOME):
            raise ValueError(f"Redirected path: {p}")
        pending.append((p,b,actual))
        owned[key]=sha(b)
    before=read(CONFIG)
    after=before if skill_only else native_config(before)
    if after!=before:
        backup()
    for p,b,actual in pending:
        save(p,b,actual)
    if after!=before:
        save(CONFIG,after,before)
    save(STATE,(json.dumps(owned,sort_keys=True,indent=2)+"\n").encode(),state)
    if not mcp_only:
        print("Skill installed:",target)
    else:
        print("Skill files untouched. Manage them through your distributor.")
    if not skill_only:
        print("UE connector registered. Restart MCP or open a fresh Codex session to reload.")

def blender_version():
    cfg=settings().get("blender_mcp",{})
    path=Path(cfg.get("command",""))
    if cfg.get("enabled",True) is False or not path.is_file():
        return None
    matches=list((path.parent.parent/"Lib/site-packages").glob("blender_mcp-*.dist-info/METADATA"))
    if len(matches)==1:
        metadata=matches[0].read_text(encoding="utf-8")
        if "github.com/"+UPSTREAM in metadata:
            return re.search(r"(?m)^Version: (\S+)",metadata)[1]
    return "custom"

def latest():
    url="https://api.github.com/repos/"+UPSTREAM+"/releases/latest"
    try:
        with urllib.request.urlopen(url,timeout=20) as r:
            tag=json.load(r)["tag_name"]
    except urllib.error.HTTPError as e:
        if e.code not in (403,429):
            raise
        print("GitHub API rate limited. Checking GitHub Releases directly.")
        base="https://github.com/"+UPSTREAM+"/releases/"
        with urllib.request.urlopen(base+"latest",timeout=25) as r:
            if not r.url.startswith(base+"tag/"):
                raise ValueError("No official stable release redirect")
            tag=r.url[len(base+"tag/"):]
    if not re.fullmatch(r"v\d+\.\d+\.\d+",tag):
        raise ValueError("Unexpected upstream release tag")
    return tag

def install_blender(exe, tag):
    exe=Path(exe).resolve()
    if not exe.is_file() or exe.name.lower()!="blender.exe":
        raise ValueError("Select a Blender executable using --blender")
    if not re.fullmatch(r"v\d+\.\d+\.\d+",tag):
        raise ValueError("Expected a stable release tag, e.g. v1.16.1")
    cfg=settings().get("blender_mcp")
    if cfg is not None and blender_version() in (None,"custom"):
        raise ValueError("Disabled, broken or custom blender_mcp entry preserved. Check config.toml.")
    if os.environ.get("CODEX_HOME") and HOME!=(Path.home()/".codex").resolve():
        raise ValueError("Non-default CODEX_HOME: install Blender MCP separately to protect the default profile.")
    ps=shutil.which("pwsh.exe") or shutil.which("powershell.exe")
    if not ps:
        raise FileNotFoundError("PowerShell required for Blender MCP")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo=Path(tmp)/"source"
        subprocess.run(["git","clone","--depth","1","--branch",tag,"https://github.com/"+UPSTREAM+".git",str(repo)],check=True)
        print("Blender MCP source:",tag,subprocess.check_output(["git","-C",str(repo),"rev-parse","HEAD"],text=True).strip())
        backup()
        subprocess.run([ps,"-NoProfile","-File",str(repo/"install.ps1"),"-ReleaseTag",tag,"-NonInteractive",
                        "-BlenderPath",str(exe),"-PythonPath",sys.executable,"-UseRelease","-SkipClaudeCodeRegistration",
                        "-SkipClaudeDesktop","-SkipSkillInstallation"],check=True)
    if blender_version()!=tag[1:]:
        raise RuntimeError("Blender MCP version not confirmed. Check the installer output and Codex configuration.")
    print("Blender MCP server registered. Confirm the extension in the intended Blender instance.")

def check(ue=None,online=False):
    print("Skill:", "installed" if (SKILL/"SKILL.md").is_file() else "missing")
    print("Blender MCP:",blender_version() or "missing, disabled or inaccessible")
    app=Path(os.environ.get("APPDATA", Path.home()/"AppData/Roaming"))
    addons=list((app/"Blender Foundation/Blender").glob("*/extensions/*/blender_mcp/blender_manifest.toml"))
    print("Blender extensions on disk:",[(p.parents[3].name,tomllib.loads(p.read_text(encoding="utf-8-sig")).get("version")) for p in addons] or "not found at standard paths")
    if ue:
        engine(ue)
    else:
        print("Engine components unverified. Pass --ue with your UE installation root.")
    cfg=settings().get("unreal-mcp",{})
    if (cfg.get("args")==["-I","-B",str(BRIDGE)] and cfg.get("enabled",True)
        and BRIDGE.is_file() and cfg.get("command")==sys.executable and read(BRIDGE)==read(ROOT/"mcp/bridge.py")):
        lines=[{"jsonrpc":"2.0","method":m,"id":i,"params":p} for i,(m,p) in enumerate([
            ("initialize",{"protocolVersion":"2025-11-25"}),("tools/list",{}),("tools/call",{"name":"editor_status"})],1)]
        res=subprocess.run([sys.executable,*cfg["args"]],input="".join(json.dumps(x)+"\n" for x in lines),
                           capture_output=True,text=True,check=True,timeout=22)
        results=[json.loads(s)["result"] for s in res.stdout.splitlines()]
        print("UE connector:",[t["name"] for t in results[1]["tools"]])
        print(results[2]["content"][0]["text"])
    else:
        print("UE connector differs, disabled or missing. No custom program was executed.")
    if online:
        print("Blender MCP latest stable:",latest())
        subprocess.run(["git","ls-remote",OFFICIAL,"refs/heads/main"],check=True)
        print("Native Unreal MCP ships with the engine. Check Epic Launcher for engine updates.")

def update():
    def git(*args):
        return subprocess.check_output(["git","-C",str(ROOT),*args],text=True,timeout=60).strip()
    if git("remote","get-url","origin").removesuffix(".git") != OFFICIAL.removesuffix(".git"):
        raise ValueError("Update requires the official HTTPS origin")
    if git("branch","--show-current")!="main" or git("status","--porcelain"):
        raise ValueError("Update requires a clean main branch. Preserve local work first.")
    print(git("pull","--ff-only","origin","main"))
    command=[sys.executable,"-B",str(ROOT/"artifex.py"),"install",*sys.argv[2:]]
    if sys.argv[1]!="update":
        raise ValueError("Use update as the first argument")
    subprocess.run(command,check=True)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=["list","install","check","launch","skill-only","update","mcp-only","audit"])
    parser.add_argument("--skill",help=f"skill-only or audit: select one Skill by name (default {DEFAULT_SKILL})")
    parser.add_argument("--ue",type=Path)
    parser.add_argument("--project",type=Path)
    parser.add_argument("--blender",type=Path,help="Install Blender MCP for this blender.exe if absent")
    parser.add_argument("--blender-tag",help="Explicitly install/update this Blender MCP vX.Y.Z or latest")
    parser.add_argument("--online",action="store_true")
    parser.add_argument("--cc-switch",action="store_true",help="Skip Skill deployment for install/update")
    parser.add_argument("--cc-root",type=Path,help="audit: CC Switch directory of the selected Skill")
    parser.add_argument("--agent-dir",type=Path,action="append",default=[],help="audit: extra client copy of the selected Skill")
    a=parser.parse_args()
    if a.skill is not None and a.action not in ("skill-only","audit"):
        parser.error("--skill applies to skill-only and audit")
    skill=a.skill if a.skill is not None else DEFAULT_SKILL
    if a.cc_switch and a.action not in ("install","update","mcp-only"):
        parser.error("--cc-switch applies to install or update")
    if a.action=="audit":
        audit(a.online,a.cc_root,a.agent_dir,skill=skill)
        return
    if a.cc_root or a.agent_dir:
        parser.error("--cc-root and --agent-dir are for audit only")
    if a.action=="list":
        for source,description in catalog():
            print(f"{source.name}  {description}")
        return
    mcp_only=a.cc_switch or a.action=="mcp-only"
    if not mcp_only and a.action in ("install","update"):
        require_standalone()
    if a.action=="skill-only":
        deploy(True,skill=skill)
        return
    if sys.platform!="win32":
        parser.error("The MCP bundle targets Windows. Use skill-only elsewhere.")
    if a.action=="update":
        update()
        return
    if a.action=="launch":
        if not a.ue or not a.project or a.project.suffix.lower()!=".uproject" or not a.project.is_file():
            parser.error("Specify --ue and a valid --project")
        import socket
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
            s.bind(("127.0.0.1",8000))
        exe=engine(a.ue)
        print("Starting UE with MCP enabled for this run only.")
        subprocess.Popen([str(exe),str(a.project.resolve()),*FLAGS],cwd=exe.parent)
        return
    if a.action in ("install","mcp-only"):
        if a.ue: engine(a.ue)
        if a.blender_tag and not a.blender:
            parser.error("--blender-tag requires --blender")
        native_config(read(CONFIG))
        if a.blender and (a.blender_tag or not blender_version()):
            tag=a.blender_tag or "v1.16.1"
            tag=latest() if tag=="latest" else tag
            if tag!="v"+str(blender_version()):
                install_blender(a.blender,tag)
            else:
                print("Blender MCP server already at",tag,". Verify selected extension in Blender.")
        deploy(mcp_only=mcp_only)
    check(a.ue,a.online)

if __name__=="__main__":
    try:
        main()
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as exc:
        sys.exit(f"Artifex: {exc}")
