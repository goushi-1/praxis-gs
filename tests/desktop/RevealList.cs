// Disposable, non-activating WPF lists. The parent never injects user input.
using System;
using System.Diagnostics;
using System.IO;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Threading;

class RevealList {
    static int activations;
    static long[] offsets = { 0, 0 };

    static void Open(int n) {
        var win = new Window {
            Title = "GS viewport", Width = 280, Height = 185, Left = 30 + 315 * n, Top = 50,
            ShowActivated = false, WindowStartupLocation = WindowStartupLocation.Manual
        };
        var rows = new ListBox();
        AutomationProperties.SetAutomationId(rows, "items");
        VirtualizingStackPanel.SetIsVirtualizing(rows, false);
        ScrollViewer.SetCanContentScroll(rows, false);
        for (int i = 0; i < 25; ++i) {
            var child = new ListBoxItem { Content = "Example " + i, Height = 26 };
            AutomationProperties.SetName(child, "Example " + i);
            AutomationProperties.SetAutomationId(child, "row" + i);
            rows.Items.Add(child);
        }
        win.Content = rows;
        rows.AddHandler(ScrollViewer.ScrollChangedEvent, new ScrollChangedEventHandler((s, e) => {
            if (e.VerticalChange != 0) {
                offsets[n] = (long)e.VerticalOffset;
                File.AppendAllText(n + ".scrolled", offsets[n] + "\n");
            }
        }));
        win.Activated += (s, e) => ++activations;
        win.Show();
        win.UpdateLayout();
        File.WriteAllText(n + ".id", new WindowInteropHelper(win).Handle.ToInt64().ToString());
    }

    [STAThread]
    static int Main(string[] args) {
        var owner = Process.GetProcessById(int.Parse(args[0]));
        var stop = Stopwatch.StartNew();
        var app = new Application();
        Open(0);
        Open(1);
        var check = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(50) };
        check.Tick += (s, e) => {
            if (owner.HasExited || File.Exists("stop") || stop.Elapsed.TotalSeconds > 30) {
                File.WriteAllText("final", activations + " " + offsets[0] + " " + offsets[1]);
                app.Shutdown();
                return;
            }
            if (!File.Exists("ready")) File.WriteAllText("ready", "1");
        };
        check.Start();
        return app.Run();
    }
}
