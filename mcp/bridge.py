"""On-demand stdio client for UE 5.8's local native HTTP MCP. No editor autostart."""
import ctypes as ct
from ctypes import wintypes as wt
from http.client import HTTPConnection
import json, os, socket, struct, sys

PORT = 8000
PROTOCOL = "2025-11-25"
HOST = "127.0.0.1"
NAMES = ("list_toolsets", "describe_toolset", "call_tool")
SUPPORTED = (PROTOCOL, "2025-06-18", "2025-03-26", "2024-11-05")

def tool(name, text, fields=None, required=()):
    return dict(name=name,description=text,inputSchema=dict(type="object",properties=fields or {},
                required=list(required),additionalProperties=False))

string = {"type":"string"}
TOOLS = [
    tool("editor_status","Check native Unreal MCP on localhost and report whether an editor is actually connected. Never starts UE."),
    tool("list_toolsets","List toolsets from the active Unreal Editor on 127.0.0.1:8000. Requires UE native MCP."),
    tool("describe_toolset","Get native tools and argument schemas by toolset name.",{"toolset_name":string},("toolset_name",)),
    tool("call_tool","Invoke a native Unreal tool after checking the target world and schema. Use the short tool name. May modify the editor.",
         {"toolset_name":string,"tool_name":string,"arguments":{"type":"object","additionalProperties":True}},("tool_name",))
]

def listener():
    # Only accept a loopback listener owned by the editor, never another local web app.
    api = ct.WinDLL("iphlpapi")
    size = wt.DWORD()
    query = api.GetExtendedTcpTable
    if query(None,ct.byref(size),False,2,3,0) not in (0,122):
        raise OSError("Could not query the IPv4 listener table")
    buf = ct.create_string_buffer(size.value)
    if query(buf,ct.byref(size),False,2,3,0):
        raise OSError("IPv4 listener table changed, check editor_status again")
    for index in range(struct.unpack_from("<I",buf)[0]):
        _,ip,p,_,_,pid=struct.unpack_from("<6I",buf,4+index*24)
        if socket.ntohs(p & 65535)!=PORT or ip not in (0,0x0100007f):
            continue
        if not ip:
            raise RuntimeError("Expected a loopback-only UE listener. Refusing wildcard bind.")
        kernel=ct.WinDLL("kernel32")
        kernel.OpenProcess.restype=wt.HANDLE
        h=kernel.OpenProcess(0x1000,False,pid)
        if not h: raise OSError("Cannot verify listener process")
        try:
            length=wt.DWORD(32768)
            path=ct.create_unicode_buffer(length.value)
            if not kernel.QueryFullProcessImageNameW(wt.HANDLE(h),0,path,ct.byref(length)):
                raise OSError("Cannot verify listener executable")
            if os.path.basename(path.value).lower() not in ("unrealeditor.exe","unrealeditor-cmd.exe"):
                raise RuntimeError(f"Port {PORT} occupied by another application (PID {pid})")
            return pid
        finally:
            kernel.CloseHandle(wt.HANDLE(h))
    raise ConnectionError("Editor offline. Start the intended UE 5.8 editor with ModelContextProtocol and EditorToolset enabled, -ModelContextProtocolStartServer -ModelContextProtocolPort=8000 -ini:Engine:[HTTPServer.Listeners]:DefaultBindAddress=127.0.0.1. Retry editor_status.")

class Native:
    def __init__(self):
        self.pid=None
        self.key=None
        self.seq=0
    def request(self,method,params=None,notify=False):
        self.seq+=1
        msg=dict(jsonrpc="2.0",method=method,params=params or {})
        if not notify: msg["id"]=self.seq
        headers={"Content-Type":"application/json","Accept":"application/json, text/event-stream"}
        if self.key: headers.update({"Mcp-Session-Id":self.key,"Mcp-Protocol-Version":PROTOCOL})
        conn=HTTPConnection(HOST,PORT,timeout=90 if method=="tools/call" else 5)
        try:
            conn.request("DELETE" if method=="close" else "POST","/mcp",None if method=="close" else json.dumps(msg).encode(),headers)
            r=conn.getresponse()
            data=r.read()
            if r.status not in (200,202,204): raise RuntimeError(f"Unreal MCP HTTP {r.status}")
            if notify or method=="close": return
            answer=json.loads(data)
            if answer.get("id")!=self.seq or "result" not in answer:
                raise RuntimeError(str(answer.get("error","Invalid response ID"))[:480])
            if method=="initialize":
                info=answer["result"]
                key=r.getheader("Mcp-Session-Id")
                if not key or info.get("protocolVersion")!=PROTOCOL or info["serverInfo"]["name"] not in ("unreal-mcp",""):
                    raise RuntimeError("Unexpected UE handshake or protocol version")
                self.key=key
            return answer["result"]
        finally:
            conn.close()
    def close(self):
        try:
            if self.key and self.pid==listener(): self.request("close")
        except Exception: pass
        self.pid=self.key=None
    def dispatch(self,name,args):
        if name not in (*NAMES,"editor_status"): raise ValueError("Unknown tool")
        pid=listener()
        if self.pid!=pid:
            self.key=None
            self.pid=pid
        if not self.key:
            if name=="call_tool": raise RuntimeError("First check editor_status or list_toolsets for this editor process and verify the intended world before calling native tools.")
            self.request("initialize",dict(protocolVersion=PROTOCOL,capabilities={},clientInfo=dict(name="ue-local",version="1.0")))
            self.request("notifications/initialized",notify=True)
        if name=="editor_status" or name=="list_toolsets":
            actual={t["name"] for t in self.request("tools/list")["tools"]}
            if not actual.issuperset(NAMES): raise RuntimeError("UE native tool search unavailable")
        if name=="editor_status":
            return content(f"Connected to Unreal Editor PID {pid} at {HOST}:{PORT}, native MCP {PROTOCOL}. Verify project and world before editing.")
        return self.request("tools/call",dict(name=name,arguments=args))

def content(text,error=False):
    return dict(content=[dict(type="text",text=text)],isError=error)

def serve():
    ue=Native()
    try:
        for line in sys.stdin.buffer:
            out={"jsonrpc":"2.0","id":None}
            try:
                msg=json.loads(line)
                if "id" not in msg: continue
                out["id"]=msg["id"]
                method=msg["method"]
                params=msg.get("params") or {}
                if method=="initialize":
                    v=params.get("protocolVersion")
                    out["result"]=dict(protocolVersion=v if v in SUPPORTED else PROTOCOL,capabilities={"tools":{}},
                        serverInfo=dict(name="unreal-local",version="1.0"),instructions="This connector is on demand. Check editor_status to verify a running editor. It does not start Unreal.")
                elif method=="ping": out["result"]={}
                elif method=="tools/list": out["result"]={"tools":TOOLS}
                elif method=="tools/call":
                    try: out["result"]=ue.dispatch(params["name"],params.get("arguments") or {})
                    except Exception as exc:
                        ue.close()
                        out["result"]=content(f"Unreal MCP: {exc}. No automatic replay. If an operation was interrupted, verify its effect first.",True)
                else: out["error"]=dict(code=-32601,message="Method not found")
            except Exception as exc: out["error"]=dict(code=-32600,message=str(exc)[:240])
            print(json.dumps(out,ensure_ascii=True,separators=(",",":")),flush=True)
    finally:
        ue.close()

if __name__=="__main__": serve()
