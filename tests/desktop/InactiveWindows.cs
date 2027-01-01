// Independent test-only Win32 windows. No files exported, no global input.
using System;
using System.IO;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Collections.Generic;

class InactiveWindows {
  const string U="user32.dll";
  [UnmanagedFunctionPointer(CallingConvention.Winapi)]
  delegate IntPtr Handler(IntPtr h,uint msg,IntPtr w,IntPtr l);
  [StructLayout(LayoutKind.Sequential,CharSet=CharSet.Unicode)]
  struct ClassInfo {
    public uint style; public Handler fn; public int a,b;
    public IntPtr module,icon,cursor,brush;
    public string menu,name;
  }
  [StructLayout(LayoutKind.Sequential)]
  struct Msg {
    public IntPtr hwnd; public uint message; public IntPtr wp,lp;
    public uint time; public int x,y; public uint extra;
  }
  [DllImport("kernel32.dll",CharSet=CharSet.Unicode)] static extern IntPtr GetModuleHandle(string name);
  [DllImport(U,CharSet=CharSet.Unicode)] static extern ushort RegisterClass(ref ClassInfo cls);
  [DllImport(U,CharSet=CharSet.Unicode)] static extern IntPtr CreateWindowEx(uint ex,string cls,string title,uint style,int x,int y,int width,int height,IntPtr parent,IntPtr menu,IntPtr module,IntPtr param);
  [DllImport(U,CharSet=CharSet.Unicode)] static extern IntPtr DefWindowProc(IntPtr h,uint msg,IntPtr wp,IntPtr lp);
  [DllImport(U,CharSet=CharSet.Unicode)] static extern int GetMessage(out Msg m,IntPtr h,uint lo,uint hi);
  [DllImport(U,CharSet=CharSet.Unicode)] static extern IntPtr DispatchMessage(ref Msg m);
  [DllImport(U)] static extern bool ShowWindow(IntPtr h,int how);
  [DllImport(U)] static extern bool DestroyWindow(IntPtr h);
  [DllImport(U)] static extern IntPtr GetWindow(IntPtr h, int cmd);
  [DllImport(U)] static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int w, int hgt, uint flags);
  [DllImport(U)] static extern IntPtr GetDlgItem(IntPtr h, int id);
  [DllImport(U)] static extern int GetWindowTextLengthW(IntPtr h);
  [DllImport(U, EntryPoint="SetWindowLongPtrW")]
  static extern IntPtr SetEditorId(IntPtr h, int index, IntPtr value);
  [DllImport(U,CharSet=CharSet.Unicode)] static extern bool SetWindowText(IntPtr h, string title);
  [DllImport(U)] static extern void PostQuitMessage(int code);
  [DllImport(U)] static extern IntPtr SetTimer(IntPtr h,IntPtr id,uint period,IntPtr fn);
  [DllImport(U)] static extern uint IsDlgButtonChecked(IntPtr h,int id);
  [DllImport(U)] static extern bool CheckDlgButton(IntPtr h, int id, uint state);
  [StructLayout(LayoutKind.Sequential)] struct Rect { public int x, y, r, b; }
  [StructLayout(LayoutKind.Sequential)] struct DrawItem {
    public uint type, id, item, action, state;
    public IntPtr window, dc;
    public Rect rect;
    public UIntPtr data;
  }
  [DllImport(U)] static extern bool DrawFrameControl(IntPtr dc, ref Rect r, uint type, uint state);
  [DllImport(U, CharSet=CharSet.Unicode)] static extern int DrawText(IntPtr dc, string text, int n, ref Rect rect, uint format);
  [DllImport(U)] static extern bool SetScrollRange(IntPtr h, int bar, int min, int max, bool redraw);
  [DllImport(U)] static extern int SetScrollPos(IntPtr h, int bar, int pos, bool redraw);
  [DllImport(U)] static extern int GetScrollPos(IntPtr h, int bar);
  [DllImport(U)] static extern IntPtr GetDC(IntPtr h);
  [DllImport(U)] static extern int ReleaseDC(IntPtr h, IntPtr dc);
  [DllImport(U)] static extern bool InvalidateRect(IntPtr h, IntPtr rect, bool erase);
  static readonly Dictionary<IntPtr,string> surfaces = new Dictionary<IntPtr,string>();
  static readonly Dictionary<IntPtr,string> buttons = new Dictionary<IntPtr,string>();
  const uint WM_DRAWITEM = 43, WM_ACTIVATE = 6, WM_COMMAND = 273, WM_TIMER = 275, WM_DESTROY = 2;
  const uint BS_AUTOCHECKBOX = 3, BS_AUTO3STATE = 6, BS_3STATE = 5, BS_OWNERDRAW = 11;
  const int SW_SHOWNOACTIVATE = 4;
  static readonly Dictionary<IntPtr,uint> model = new Dictionary<IntPtr,uint>();
  static readonly Dictionary<IntPtr,string> sites = new Dictionary<IntPtr,string>();
  static readonly Dictionary<IntPtr,IntPtr> editors = new Dictionary<IntPtr,IntPtr>();
  static IntPtr alternate;
  static readonly Handler handler = ProcessMsg;
  static readonly Stopwatch elapsed = Stopwatch.StartNew();
  static Process parent;

  [DllImport("gdi32.dll")] static extern bool SetPixelV(IntPtr dc, int x, int y, uint rgb);
  [DllImport(U)] static extern int FillRect(IntPtr dc, ref Rect r, IntPtr brush);
  static readonly Dictionary<IntPtr,string> tiles = new Dictionary<IntPtr,string>();
  static readonly Dictionary<IntPtr,bool> chosen = new Dictionary<IntPtr,bool>();

  static IntPtr DrawTile(IntPtr h, string site, uint msg, IntPtr w, IntPtr l) {
    int left = site == "A" ? 20 : 112;
    if (msg == 20 || msg == 791 || msg == 792) { // WM_ERASEBKGND / WM_PRINT / WM_PRINTCLIENT
      var r = new Rect { r = 205, b = 110 };
      FillRect(w, ref r, new IntPtr(6));
      for (int y = 0; y < 64; ++y)
        for (int x = 0; x < 64; ++x)
          SetPixelV(w, left+x, 18+y, chosen[h] && (x < 5 || (x == 21 && y >= 25 && y <= 38)) ? 0x4040d0u : (uint)(x*3 + y*1024));
      return msg == 20 ? new IntPtr(1) : IntPtr.Zero;
    }
    if (msg == 0x201 || msg == 0x202) {
      int x = (int)(l.ToInt64() & 65535);
      int y = (int)(l.ToInt64() >> 16);
      File.AppendAllText(site + ".tile", msg + "/" + x + "/" + y + "\n");
      // B deliberately ignores the release. Delivery alone cannot be success.
      if (site == "A" && msg == 0x202 && w == IntPtr.Zero && x == left+32 && y == 50)
      {
        chosen[h] = !chosen[h];
        InvalidateRect(h, IntPtr.Zero, true);
      }
      return IntPtr.Zero;
    }
    return DefWindowProc(h, msg, w, l);
  }

  static IntPtr ProcessMsg(IntPtr h, uint msg, IntPtr w, IntPtr l) {
    string site;
    if (tiles.TryGetValue(h, out site)) return DrawTile(h, site, msg, w, l);
    if (surfaces.TryGetValue(h, out site)) {
      // Single self-painted client area. No descendant controls.
      if (msg == 15) {
        DefWindowProc(h, msg, w, l);
        IntPtr dc = GetDC(h);
        var rect = new Rect { r = 155, b = 50 };
        DrawText(dc, "Row " + GetScrollPos(h, 1), -1, ref rect, 37);
        ReleaseDC(h, dc);
        return IntPtr.Zero;
      }
      if (msg == 277 && l == IntPtr.Zero && (w == IntPtr.Zero || w.ToInt64() == 1)) {
        int row = GetScrollPos(h, 1) + (w == IntPtr.Zero ? -1 : 1);
        SetScrollPos(h, 1, row, true);
        InvalidateRect(h, IntPtr.Zero, true);
        File.AppendAllText(site + ".events", "scroll/" + GetScrollPos(h, 1) + "\n");
        return IntPtr.Zero;
      }
    }
    if (sites.TryGetValue(h, out site)) {
      // A drop-down may close before the next read. Count the notification itself.
      if (msg == WM_COMMAND && (w.ToInt64() & 65535) == 125 && (w.ToInt64() >> 16) == 7)
        File.AppendAllText(site + ".events", "dropdown\n");
      IntPtr editor;
      if (msg == WM_COMMAND && (w.ToInt64() >> 16) == 0x300 &&
          editors.TryGetValue(h, out editor) && editor == l) {
        // EN_CHANGE from our own EDIT. Do not copy the text to a log.
        File.AppendAllText(site + ".row-edits", File.Exists("row-switched") ? "B\n" : "A\n");
        File.AppendAllText(site + ".edits", GetWindowTextLengthW(editor) + "\n");
      }
      if (msg == WM_COMMAND && (w.ToInt64() >> 16) == 0x300 && l != IntPtr.Zero && l == alternate)
        File.AppendAllText("alternate.edits", "1\n");
      if (msg == WM_TIMER && site == "A" && editors.TryGetValue(h, out editor)) {
        // Both records have the same editor, value and UIA identity.
        if (File.Exists("gate-row") && !File.Exists("row-switched"))
          File.WriteAllText("row-switched", "B");
        if (File.Exists("gate-revise") && !File.Exists("gate-revised") && SetWindowText(editor, "external"))
          File.WriteAllText("gate-revised", "1");
        // Replace only our own control. Preserve the original z-order as well
        // as the nominal ID, text, style and position.
        if (File.Exists("gate-swap") && !File.Exists("gate-swapped")) {
          bool box = File.Exists("gate-check");
          int id = box ? 102 : 101;
          IntPtr old = GetDlgItem(h, id);
          IntPtr after = GetWindow(old, 3);
          if (old != IntPtr.Zero && DestroyWindow(old)) {
            IntPtr child = CreateWindowEx(0, "BUTTON", box ? "Preview" : "Count",
              0x50010000u + (box ? BS_AUTOCHECKBOX : 0u), 10, box ? 41 : 8,
              190, 29, h, new IntPtr(id), GetModuleHandle(null), IntPtr.Zero);
            if (child != IntPtr.Zero && SetWindowPos(child,after,0,0,0,0,19)) {
              buttons[child] = "replacement";
              File.WriteAllText("gate-swapped", old.ToInt64() + "/" + child.ToInt64());
            }
          }
        }
        // Keep the original EDIT alive. Only this fixture changes its own child IDs.
        const int GWLP_ID = -12;
        if (alternate == IntPtr.Zero && File.Exists("exchange")) {
          alternate = CreateWindowEx(0, "EDIT", "", 0x50810080u, 10, 306, 190, 22,
                                     h, new IntPtr(124), GetModuleHandle(null), IntPtr.Zero);
          if (alternate != IntPtr.Zero && SetEditorId(editor, GWLP_ID, new IntPtr(124)).ToInt64() == 122 &&
              SetEditorId(alternate, GWLP_ID, new IntPtr(122)).ToInt64() == 124)
            File.WriteAllText("exchanged", "1");
        }
        if (alternate != IntPtr.Zero && File.Exists("revert") && !File.Exists("reverted")) {
          if (SetEditorId(alternate, GWLP_ID, new IntPtr(124)).ToInt64() == 122 &&
              SetEditorId(editor, GWLP_ID, new IntPtr(122)).ToInt64() == 124)
            File.WriteAllText("reverted", "1");
        }
      }
      if (msg == WM_ACTIVATE && (w.ToInt64() & 65535) != 0)
        // Preserve each WA_ACTIVE / WA_CLICKACTIVE, including transient activation.
        File.AppendAllText(site + ".activated", (w.ToInt64() & 65535) + "\n");
      if (msg == WM_DRAWITEM && w.ToInt64() == 105) {
        var draw = (DrawItem)Marshal.PtrToStructure(l, typeof(DrawItem));
        DrawFrameControl(draw.dc, ref draw.rect, 4, 16);
        DrawText(draw.dc, "Drawn", -1, ref draw.rect, 37);
        File.WriteAllText(site + ".drawn", "1");
        return new IntPtr(1);
      }
      if (msg == WM_COMMAND && (w.ToInt64() >> 16) == 0 && l != IntPtr.Zero) {
        // Deliberately different application policies. Never derive model from BM_GETCHECK.
        if (w.ToInt64() == 109) {
          uint value = model[h];
          model[h] = site == "A" ? (value + 2u) % 3u : 1u - value;
          CheckDlgButton(h, 109, model[h]);
          File.WriteAllText(site + ".model", model[h].ToString());
        }
        if (w.ToInt64() == 106)
          CheckDlgButton(h, 106, IsDlgButtonChecked(h, 106) == 1 ? 0u : 1u);
        // Log both the low word and actual sender, including the two buttons numbered 104.
        string row = w.ToInt64() + "/" + buttons[l] + "/" + IsDlgButtonChecked(h, 102) + "/"
                     + IsDlgButtonChecked(h, 103) + "/" + IsDlgButtonChecked(h, 106);
        File.AppendAllText(site + ".events", row + "\n");
      }
      if (msg == WM_TIMER && site == "A" && File.Exists("rename") && !File.Exists("renamed")) {
        if (SetWindowText(h, "GS second document")) File.WriteAllText("renamed", "1");
      }
      if (msg == WM_TIMER && site == "A" && File.Exists("restore") && !File.Exists("restored")) {
        if (SetWindowText(h, "GS test")) File.WriteAllText("restored", "1");
      }
      if (msg == WM_TIMER && (parent.HasExited || elapsed.Elapsed.TotalSeconds > 90 || File.Exists("done"))) {
        DestroyWindow(h);
        return IntPtr.Zero;
      }
      if (msg == WM_DESTROY) {
        sites.Remove(h);
        if (sites.Count == 0) PostQuitMessage(0);
      }
    }
    return DefWindowProc(h, msg, w, l);
  }

  [DllImport(U)] static extern bool SetProcessDpiAwarenessContext(IntPtr context);
  [STAThread] public static int Main(string[] args) {
    // Fixed-pixel motif test. Keep the default process unaware for the refusal test.
    if (args.Length == 2 && args[1] == "--physical-pixels" &&
        !SetProcessDpiAwarenessContext(new IntPtr(-4))) return 9;
    parent = Process.GetProcessById(Int32.Parse(args[0]));
    IntPtr module = GetModuleHandle(null);
    var c = new ClassInfo { fn = handler, module = module, name = "GsControls", brush = new IntPtr(6) };
    if (RegisterClass(ref c) == 0) return 2;
    c.name = "GsScrollSurface";
    if (RegisterClass(ref c) == 0) return 2;
    c.name = "GsPixelSurface";
    if (RegisterClass(ref c) == 0) return 2;
    string[] names = { "Count", "Preview", "Three states", "Duplicate", "Another", "Drawn", "Manual", "Same", "Same", "Rule" };
    uint[] styles = { 0, BS_AUTOCHECKBOX, BS_AUTO3STATE, 0, 0, BS_OWNERDRAW, BS_3STATE, 0, 0, BS_3STATE };
    int[] ids = { 101, 102, 103, 104, 104, 105, 106, 107, 107, 109 };
    for (int i = 0; i < 2; i++) {
      string site = i == 0 ? "A" : "B";
      IntPtr h = CreateWindowEx(0, "GsControls", "GS test", 0x00c80000, 32+300*i, 50, 275, 575,
                                IntPtr.Zero, IntPtr.Zero, module, IntPtr.Zero);
      if (h == IntPtr.Zero) return 3;
      sites.Add(h, site);
      for (int j = 0; j < names.Length; j++) {
        var ctl = CreateWindowEx(0, "BUTTON", names[j], 0x50010000u + styles[j], 10, 8+33*j,
                                 190, 29, h, new IntPtr(ids[j]), module, IntPtr.Zero);
        if (ctl == IntPtr.Zero) return 4;
        buttons.Add(ctl, site + "-" + names[j] + (ids[j] == 107 ? "-" + j : ""));
      }
      if (Array.IndexOf(args, "--popup") >= 0) {
        IntPtr popup = CreateWindowEx(0, "COMBOBOX", "", 0x50210003u, 10, 524, 190, 96,
                                      h, new IntPtr(125), module, IntPtr.Zero);
        if (popup == IntPtr.Zero) return 16;
      }
      if (Array.IndexOf(args, "--plain-editor") >= 0) {
        IntPtr field = CreateWindowEx(0, "EDIT", "baseline", 0x50810080u, 10, 524, 190, 22,
                                      h, new IntPtr(122), module, IntPtr.Zero);
        if (field == IntPtr.Zero) return 15;
        editors.Add(h, field);
      }
      IntPtr view = CreateWindowEx(0, "GsScrollSurface", "", 0x50200000, 10, 344, 205, 53,
                                   h, new IntPtr(108), module, IntPtr.Zero);
      if (view == IntPtr.Zero || !SetScrollRange(view, 1, 0, 10, true)) return 6;
      surfaces.Add(view, site);
      IntPtr tile = CreateWindowEx(0, "GsPixelSurface", "", 0x50000000, 10, 410, 205, 110,
                                   h, new IntPtr(110), module, IntPtr.Zero);
      if (tile == IntPtr.Zero) return 7;
      tiles.Add(tile, site);
      chosen.Add(tile, i == 1);
      File.WriteAllText(site + ".canvas", tile.ToInt64().ToString());
      model.Add(h, 0u);
      File.WriteAllText(site + ".model", "0");
      CheckDlgButton(h, 103, 2);
      bool nested = Array.IndexOf(args, "--nested-manual") >= 0;
      CheckDlgButton(h, 106, nested ? 0u : 2u);
      if (nested && site == "B") {
        // The compact snapshot ends before the second manual checkbox.
        IntPtr node = h;
        for (int k = 0; k < 12; k++) {
          node = CreateWindowEx(0, "BUTTON", "Nested" + k, 0x50000007u,
                                0, k == 0 ? 525 : 0, 205, 19, node, new IntPtr(601+k), module, IntPtr.Zero);
          if (node == IntPtr.Zero) return 16;
        }
        var other = CreateWindowEx(0, "BUTTON", "Manual", 0x50010000u + BS_3STATE,
                                   0, 0, 180, 18, node, new IntPtr(888), module, IntPtr.Zero);
        if (other == IntPtr.Zero) return 17;
        buttons.Add(other, "B-other");
      }
      ShowWindow(h, SW_SHOWNOACTIVATE);
      if (SetTimer(h, new IntPtr(1), 120, IntPtr.Zero) == IntPtr.Zero) return 5;
      File.WriteAllText(site + ".hwnd", h.ToInt64().ToString());
    }
    File.WriteAllText("ready", "1");
    Msg message;
    while (GetMessage(out message, IntPtr.Zero, 0, 0) > 0) DispatchMessage(ref message);
    return 0;
  }
}
