// Disposable x64 inventory scenarios. Only this process changes its own windows.
using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;

class InventoryWindows {
    const string U = "user32.dll";
    [DllImport(U)] static extern uint MsgWaitForMultipleObjectsEx(
        uint count, IntPtr handles, uint timeout, uint mask, uint flags);
    const string ClassName = "GsInventoryFixture";
    static readonly IntPtr Z = IntPtr.Zero;
    static readonly IntPtr module = GetModuleHandle(null);
    delegate IntPtr Proc(IntPtr h, uint m, IntPtr w, IntPtr l);
    static Proc callback = Handle;
    [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)]
    struct Wc {
        public uint style; public Proc proc; public int a,b;
        public IntPtr module,icon,cursor,brush; public string menu,name;
    }
    [StructLayout(LayoutKind.Sequential)]
    struct Msg {
        public IntPtr hwnd; public uint message; public IntPtr wp,lp;
        public uint time; public int x,y; public uint extra;
    }
    // NOTIFYICONDATAW through szTip (the v1 prefix includes 64 WCHARs).
    [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)]
    struct Icon {
        public uint size; public IntPtr hwnd; public uint id, flags, message;
        public IntPtr image;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst=64)] public string tip;
    }
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode)] static extern IntPtr GetModuleHandle(string name);
    [DllImport(U,CharSet=CharSet.Unicode)] static extern ushort RegisterClass(ref Wc wc);
    [DllImport(U,CharSet=CharSet.Unicode)] static extern IntPtr CreateWindowEx(uint ex,string cls,string title,
        uint style,int x,int y,int width,int height,IntPtr owner,IntPtr menu,IntPtr instance,IntPtr param);
    [DllImport(U,CharSet=CharSet.Unicode)] static extern IntPtr DefWindowProc(IntPtr h,uint m,IntPtr wp,IntPtr lp);
    [DllImport(U,CharSet=CharSet.Unicode)] static extern bool PeekMessage(out Msg m,IntPtr h,uint lo,uint hi,uint remove);
    [DllImport(U,CharSet=CharSet.Unicode)] static extern IntPtr DispatchMessage(ref Msg m);
    [DllImport(U)] static extern bool ShowWindow(IntPtr h, int mode);
    [DllImport(U)] static extern bool DestroyWindow(IntPtr h);
    [DllImport(U,CharSet=CharSet.Unicode)] static extern IntPtr LoadIcon(IntPtr instance,IntPtr name);
    [DllImport("shell32.dll",CharSet=CharSet.Unicode)] static extern bool Shell_NotifyIcon(uint verb, ref Icon data);

    static IntPtr Handle(IntPtr h,uint m,IntPtr w,IntPtr l) {
        if (m==6 && (w.ToInt64() & 65535)!=0) File.AppendAllText("activation","active\n");
        if (m==273) File.AppendAllText("command","command\n");
        return DefWindowProc(h,m,w,l);
    }

    static IntPtr Window(string id, uint ex, int show, IntPtr owner) {
        IntPtr h=CreateWindowEx(ex,ClassName,"Inventory document",0x00CF0000,
            50,80,200,85,owner,Z,module,Z);
        if (h==Z) throw new InvalidOperationException();
        if (show!=0) ShowWindow(h,show);  // 4 and 7 both avoid activation
        File.WriteAllText(id,h.ToInt64().ToString());
        return h;
    }

    static int Main(string[] args) {
        var parent=Process.GetProcessById(Int32.Parse(args[0]));
        var wc=new Wc {proc=callback,module=module,name=ClassName};
        if (RegisterClass(ref wc)==0) return 2;
        string scenario=args[1];
        Icon icon=new Icon();
        bool registered=false;
        IntPtr main=Z;
        try {
            if (scenario=="pair") {
                main=Window("one",0,4,Z);
                Window("two",0,4,Z);
                Window("owned",0,4,main);
            } else if (scenario=="family" || scenario=="family-idle") {
                main=Window("one",0,4,Z);
                var peer=Window("two",0,4,Z);
                var child=Window("owned",0,4,main);
                Window("nested",0,4,child);
                Window("unrelated",0,4,peer);
                var control=CreateWindowEx(0,"STATIC","unused",0x50000000,
                                           1,1,50,24,child,new IntPtr(33),module,Z);
                if (control==Z) return 5;
                File.WriteAllText("control", control.ToInt64().ToString());
            } else if (scenario=="helper") {
                Window("tool",0x80,4,Z);
            } else if (scenario=="hidden" || scenario=="tray") {
                main=Window("hidden",0,0,Z);
                Window("helper",0x80,0,Z);
                if (scenario=="tray") {
                    icon=new Icon {size=(uint)Marshal.SizeOf(typeof(Icon)),hwnd=main,
                        id=47,flags=6,image=LoadIcon(Z,new IntPtr(32512)),tip="GS temporary inventory"};
                    registered=Shell_NotifyIcon(0,ref icon);
                    if (!registered) return 3;
                }
            } else if (scenario=="minimized") {
                Window("iconic",0,7,Z);
            } else if (scenario!="empty") return 4;
            var clock=Stopwatch.StartNew();
            File.WriteAllText("ready",scenario);
            bool hidden=false;
            while (!File.Exists("done") && !parent.HasExited && clock.ElapsedMilliseconds<60000) {
                Msg msg;
                while(PeekMessage(out msg,Z,0,0,1)) DispatchMessage(ref msg);
                if (!hidden && scenario=="pair" && File.Exists("hide")) {
                    ShowWindow(main,0);
                    hidden=true;
                    File.WriteAllText("hidden","yes");
                }
                if (scenario=="family") {
                    // Wake on messages, as a normal interactive window would.
                    // Keep the original polling loop for the family-idle control.
                    if (MsgWaitForMultipleObjectsEx(0,Z,5,0x04FF,4)==0xffffffff) return 9;
                } else Thread.Sleep(5);
            }
        } finally {
            if (registered && !Shell_NotifyIcon(2,ref icon)) File.WriteAllText("remove-failed","icon");
            if (main!=Z) DestroyWindow(main);
        }
        return 0;
    }
}
