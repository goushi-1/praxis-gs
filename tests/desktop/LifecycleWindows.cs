// Disposable x64 lifecycle scenarios. Only this process changes its own windows.
using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;

class LifecycleWindows {
    const string U = "user32.dll";
    const string ClassName = "GsLifecycleFixture";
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
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode)] static extern IntPtr GetModuleHandle(string name);
    [DllImport(U,CharSet=CharSet.Unicode)] static extern ushort RegisterClass(ref Wc wc);
    [DllImport(U,CharSet=CharSet.Unicode)] static extern IntPtr CreateWindowEx(uint ex,string cls,string title,
        uint style,int x,int y,int width,int height,IntPtr owner,IntPtr menu,IntPtr instance,IntPtr param);
    [DllImport(U,CharSet=CharSet.Unicode)] static extern IntPtr DefWindowProc(IntPtr h,uint m,IntPtr wp,IntPtr lp);
    [DllImport(U,CharSet=CharSet.Unicode)] static extern bool PeekMessage(out Msg m,IntPtr h,uint lo,uint hi,uint remove);
    [DllImport(U,CharSet=CharSet.Unicode)] static extern IntPtr DispatchMessage(ref Msg m);
    [DllImport(U)] static extern bool ShowWindow(IntPtr h, int mode);
    [DllImport(U)] static extern bool DestroyWindow(IntPtr h);

    static IntPtr Handle(IntPtr h,uint m,IntPtr w,IntPtr l) {
        if (m==6 && (w.ToInt64() & 65535)!=0) File.AppendAllText("activation","active\n");
        if (m==273) File.AppendAllText("command","command\n");
        return DefWindowProc(h,m,w,l);
    }

    static IntPtr Window(string doc, bool show) {
        var h=CreateWindowEx(0,ClassName,"Lifecycle fixture",0x00CF0000,70,80,320,125,Z,Z,module,Z);
        if (h==Z) throw new InvalidOperationException();
        if (CreateWindowEx(0,"EDIT",doc,0x50000000,6,6,240,30,h,new IntPtr(171),module,Z)==Z)
            throw new InvalidOperationException();
        if (show) ShowWindow(h,4);  // SW_SHOWNOACTIVATE
        return h;
    }

    static int Main() {
        Directory.SetCurrentDirectory(AppDomain.CurrentDomain.BaseDirectory);
        if (!File.Exists("config")) return 7;
        string[] cfg=File.ReadAllLines("config");
        var parent=Process.GetProcessById(Int32.Parse(cfg[0]));
        string kind=cfg[1], pid=Process.GetCurrentProcess().Id.ToString();
        File.WriteAllText(pid+".started",kind);
        if (kind=="resident" && File.Exists("resident")) {
            // The joining process never presents a window.
            File.WriteAllText("signal.tmp",pid);
            File.Move("signal.tmp","signal");
            return 0;
        }
        var wc=new Wc {proc=callback,module=module,name=ClassName};
        if (RegisterClass(ref wc)==0) return 2;
        var clock=Stopwatch.StartNew();
        IntPtr main=Z, other=Z;
        bool shown=false, rebuilt=false;
        if (kind=="resident") {
            main=Window("doc-001",false);
            File.WriteAllText("resident",pid);
        } else if (kind!="windowless") {
            main=Window("doc-001",true);
            if (kind=="pair") other=Window("doc-002",true);
        }
        File.WriteAllText("ready",pid);
        while (!File.Exists("done") && !parent.HasExited && clock.ElapsedMilliseconds<45000) {
            Msg msg;
            while(PeekMessage(out msg,Z,0,0,1)) DispatchMessage(ref msg);
            if (kind=="resident" && !shown && File.Exists("signal")) {
                try {
                    if (!Process.GetProcessById(Int32.Parse(File.ReadAllText("signal"))).WaitForExit(3000))
                        return 3;
                } catch (ArgumentException) {}
                Thread.Sleep(100);
                DestroyWindow(main);
                main=Window("doc-001",true);
                shown=true;
                File.WriteAllText("received",pid);
            }
            if (!rebuilt && File.Exists("rebuild")) {
                DestroyWindow(main);
                Thread.Sleep(80);
                main=Window(kind=="wrong" ? "doc-002" : "doc-001", true);
                rebuilt=true;
                File.WriteAllText("rebuilt",pid);
            }
            Thread.Sleep(5);
        }
        if (main!=Z) DestroyWindow(main);
        if (other!=Z) DestroyWindow(other);
        File.WriteAllText("closed",pid);
        return 0;
    }
}
