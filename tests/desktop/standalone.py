"""Run with python -I -B on Windows x64. Audit a private copy, never edit the supplied skill."""
import ast
import ctypes as C
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import struct
import subprocess
import sys
import tempfile
from unittest.mock import patch


REQUESTED = set("""ad_mouse_event ad_mouse_event_with_modifiers ad_mouse_wheel ad_drag ad_screenshot
    ad_screenshot_window_exact ad_list_displays ad_list_surfaces_exact ad_launch_app_exact
    ad_close_app ad_list_apps ad_get_clipboard ad_set_clipboard ad_find_exact
    ad_execute_action_with_policy""".split())


@contextmanager
def process_count():
    """Count even short-lived descendants created below Python's audit layer."""
    class Accounting(C.Structure):
        _fields_ = [("times", C.c_int64 * 4), ("faults", C.c_uint32), ("total", C.c_uint32),
                    ("active", C.c_uint32), ("terminated", C.c_uint32)]

    k = C.WinDLL("kernel32", use_last_error=True, winmode=0x800)
    ptr = C.c_void_p
    k.CreateJobObjectW.argtypes = (ptr, C.c_wchar_p)
    k.CreateJobObjectW.restype = k.GetCurrentProcess.restype = ptr
    k.AssignProcessToJobObject.argtypes = (ptr, ptr)
    k.QueryInformationJobObject.argtypes = (ptr, C.c_int32, ptr, C.c_uint32, ptr)
    k.CloseHandle.argtypes = (ptr,)
    job = k.CreateJobObjectW(None, None)
    if not job:
        raise C.WinError(C.get_last_error())
    try:
        if not k.AssignProcessToJobObject(job, k.GetCurrentProcess()):
            raise C.WinError(C.get_last_error())
        def total():
            data = Accounting()
            if not k.QueryInformationJobObject(job, 1, C.byref(data), C.sizeof(data), None):
                raise C.WinError(C.get_last_error())
            return data.total
        assert total() == 1
        yield total
    finally:
        k.CloseHandle(job)


def named_exports(data):
    """Read PE32+ export name table without loading the library."""
    def number(p):
        return struct.unpack_from("<I", data, p)[0]

    pe = number(60)
    assert data[pe:pe+4] == b"PE\0\0"
    machine, n = struct.unpack_from("<HH", data, pe+4)
    assert machine == 0x8664 and struct.unpack_from("<H", data, pe+24)[0] == 0x20b
    first = pe + 24 + struct.unpack_from("<H",data,pe+20)[0]

    def offset(addr):
        for i in range(n):
            section = first + i*40
            delta = addr - number(section+12)
            if 0 <= delta < number(section+16):
                return number(section+20) + delta
        raise ValueError("no section for RVA")

    directory = offset(number(pe+24+112))
    table = offset(number(directory+32))
    names = set()
    for i in range(number(directory+24)):
        start = offset(number(table+i*4))
        names.add(data[start:data.index(b"\0",start)].decode("ascii"))
    return names


def analyze(skill):
    data = (skill / "bin/windows-x64/gs_agent_window.dll").read_bytes()
    exports = named_exports(data)
    assert len(exports)==95 and REQUESTED <= exports
    bindings = set()
    for file in skill.rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                modules = [node.module] if isinstance(node, ast.ImportFrom) else [a.name for a in node.names]
                assert all(m.split(".")[0] not in ("subprocess","socket","requests","urllib") for m in modules)
            if isinstance(node, ast.Call):
                func = ast.unparse(node.func)
                assert func not in {"os.system","os.startfile","os.popen","os.execv","os.spawnv"}
                if func in ("_bind", "nc._bind"):
                    bindings.add("ad_" + ast.literal_eval(node.args[1]))
    assert bindings <= exports, bindings - exports
    assert bindings & REQUESTED == {"ad_list_displays", "ad_list_surfaces_exact", "ad_list_apps",
                                    "ad_launch_app_exact"}
    assert "ad_release_exact_window_fields" in bindings
    assert {"ad_app_list_count", "ad_app_list_get", "ad_app_list_free"} <= bindings
    return dict(sha256=hashlib.sha256(data).hexdigest(), bytes=len(data), exports=len(exports),
                requested=len(REQUESTED), bound=sorted(bindings), newly_bound=sorted(REQUESTED & bindings))


def main():
    if not (__debug__ and sys.flags.isolated and sys.dont_write_bytecode and sys.platform=="win32"):
        raise SystemExit("use Windows x64 python -I -B")
    src = (Path(sys.argv[1]) if len(sys.argv)>1 else
           Path(__file__).resolve().parents[2] / "skills/gs-agent-desktop").resolve(strict=True)
    # The OS retains mapped DLLs until process exit. The harness owns one Python
    # worker and cleans the disposable directory after its interpreter exits.
    if len(sys.argv) < 3:
        with tempfile.TemporaryDirectory() as folder:
            subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", __file__, str(src), folder],
                           check=True, cwd=folder, timeout=60)
        return
    folder = sys.argv[2]
    work = Path(folder).resolve(strict=True)
    if work != Path.cwd() or any(work.iterdir()):
        raise ValueError("expected an empty private worker directory")
    root = shutil.copytree(src, work / src.name)
    scripts = root / "scripts"
    dll = root / "bin/windows-x64/gs_agent_window.dll"
    for name in tuple(os.environ):
        if name.startswith(("AGENT_DESKTOP_", "NPM_", "NODE_")):
            del os.environ[name]
    os.environ.update(PATH=str(Path(os.environ["WINDIR"])/"System32"), HOME=folder, USERPROFILE=folder,
                      APPDATA=str(work/"roaming"), LOCALAPPDATA=str(work/"local"),
                      AGENT_DESKTOP_HOME=str(work/"state"))
    assert not any(shutil.which(name) for name in ("agent-desktop","agent-desktop.exe","npm","node"))
    with process_count() as total:
        exercise(root, scripts, dll, total)


def exercise(root, scripts, dll, total):
    events, cases = [], {}
    def audit(event, args):
        if event.startswith(("subprocess.", "os.system", "os.startfile", "os.spawn", "os.exec",
                             "socket.connect", "socket.getaddrinfo", "_winapi.CreateProcess")):
            events.append(event)
            raise AssertionError(event)
    sys.addaudithook(audit)
    result = analyze(root)
    sys.path.insert(0, str(scripts))
    import desktop_task as d
    assert d.nc.BUNDLED_DLL == dll

    def invoke(case, script, args, status, *, no_json=False):
        buf = io.StringIO()
        with patch.object(sys, "argv", [script, *args]), redirect_stdout(buf), redirect_stderr(io.StringIO()):
            try:
                runpy.run_path(str(scripts / (script+".py")), run_name="__main__")
            except SystemExit as stop:
                assert stop.code == status, (case, stop.code, buf.getvalue())
            else:
                raise AssertionError("no exit code")
        cases[case] = status
        return {} if no_json else json.loads(buf.getvalue())

    app = f"AbsentGS{os.getpid()}.exe"
    group = ["--app",app,"--window-id","w-1","--pid","1","--action","click","never"]
    invoke("old_flag","check_desktop",["--exe","not-a-program.exe"],2,no_json=True)
    # Exercise both failures before the DLL can be loaded or cached.
    blob = dll.read_bytes()
    dll.unlink()
    for case in ("missing", "tamper"):
        if case=="tamper":
            dll.write_bytes(blob[:-1]+bytes([blob[-1]^1]))
        lookup = invoke(case+"_offline_guide","gs_desktop",["--json","skills","get","platform"],0)
        assert lookup["ok"] and "Windows x64" in lookup["data"]["content"]
        assert not invoke(case+"_cli_status","gs_desktop",["status"],2)["ok"]
        check = invoke(case,"check_desktop",[],2)
        for name in ("version","status","permissions"):
            failed = invoke(case+"_"+name,"check_desktop",["--"+name],2)
            assert not failed["ready"] and failed["error"]["stage"]=="load" and "data" not in failed
        assert not check["ready"] and check["error"]["stage"]=="load"
        assert "error" in invoke(case+"_native","native_controls",["--self-test"],2)
        assert not invoke(case+"_group","background_controls",group,2)["recheck_before_retry"]
    dll.write_bytes(blob)
    for cmd in ("status","version","permissions"):
        assert invoke("cli_"+cmd,"gs_desktop",[cmd,"--json"],0)["ok"]
    for cmd in ("list","path"):
        assert invoke("skills_"+cmd,"gs_desktop",["skills",cmd],0)["ok"]
    for cmd, key in (("list-apps","apps"),("list-windows","windows")):
        assert invoke("cli_"+cmd,"gs_desktop",[cmd,"--app",app],0)["data"][key] == []
    with patch.object(sys, "stdin", io.StringIO('{"pid":5,"pid":8}')):
        blocked = invoke("duplicate_record","gs_desktop",["snapshot","--target-stdin"],2)
        assert blocked == {"ok":False,"error":{"code":"invalid_input","delivery":"not_sent"}}
    reply = invoke("skills_full","gs_desktop",["--json","skills","get","desktop","--full"],0)
    assert "references/task-flow.md" in reply["data"]["content"]
    assert not invoke("skills_bad","gs_desktop",["skills","get","platform","--ref","../SKILL.md"],2)["ok"]
    with patch.dict(os.environ,AGENT_DESKTOP_TRACE="1"):
        assert invoke("policy","check_desktop",[],2)["error"]["code"]=="policy_denied"
    with patch.object(d.Windows, "__enter__", side_effect=TimeoutError()):
        assert invoke("timeout","check_desktop",[],2)["error"]["code"]=="timeout"
    assert invoke("self_test","native_controls",["--self-test"],0)["sha256"]==result["sha256"]
    summary = invoke("summary","check_desktop",[],0)
    assert summary["ready"] and summary["abi"]==7 and summary["delivery"]=="not_sent"
    for name in ("version","status","permissions"):
        runtime = invoke(name,"check_desktop",["--"+name],0)
        assert runtime["command"] == name and runtime["ready"] and runtime["delivery"] == "not_sent"
        data = runtime["data"]
        if name == "version":
            assert (data["version"],data["protocol"],data["target"]) == ("1.4.1","2.7","x86_64")
        elif name == "permissions":
            assert data["accessibility"] in ("granted","denied","unknown") and not data["request_sent"]
        else:
            assert data["session_scope"] == "current_task" and not data["task"]["writable"]
            assert data["action_permitted"] is None and data["runtime"]["sha256"] == result["sha256"]
    assert invoke("displays","check_desktop",["--list-displays"],0)["displays"]
    assert invoke("absent","check_desktop",["--exact-windows",app],0)["windows"]==[]
    assert invoke("apps","check_desktop",["--list-apps","--app",app],0)["apps"] == []
    assert invoke("windows","check_desktop",["--list-windows","--app",app],0)["windows"] == []
    diagnosis = invoke("diagnosis","check_desktop",["--diagnose-app",app],0)
    assert diagnosis["status"] == "not_running" and diagnosis["delivery"] == "not_sent"
    invalid = invoke("invalid_scope","check_desktop",["--diagnose-app","*.exe"],2)
    assert not invalid["ready"] and invalid["delivery"] == "not_sent"
    invoke("incomplete_icon","check_desktop",["--diagnose-app",app,"--icon-id","1"],2,no_json=True)
    assert not invoke("wrong_owner","background_controls",group,2)["recheck_before_retry"]
    # Public Python endpoints must not need a launcher to diagnose an absent
    # file or to enforce task scope. No command is ever authorized here.
    with d.DesktopTask() as task:
        for key, fn in (("absent_exe", task.attach_running), ("read_only", task.launch)):
            try:
                fn(root / "absent.exe", title="standalone")
            except d.TaskError as error:
                assert error.info["delivery"] == "not_sent"
                if key == "read_only":
                    assert error.code == "permission"
                cases[key] = error.code
            else:
                raise AssertionError(key)
        assert task.last_launch() is None and not task.counts["launch_calls"]
    assert not events and total() == 1, (events, total())
    print(json.dumps(dict(result, python=sys.version.split()[0], cli_found=False, child_processes=total()-1,
                          subprocess_or_network_events=events, cases=cases)))


if __name__ == "__main__":
    main()
