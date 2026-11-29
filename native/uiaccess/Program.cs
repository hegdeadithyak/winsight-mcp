// Spike: read and drive an elevated window (Task Manager) from a uiAccess exe.
//   winsight-uiaccess.exe "Task Manager"            read: count elements, list named controls
//   winsight-uiaccess.exe "Task Manager" --act      also select "Performance", then "Processes" again (harmless)
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Windows.Automation;

static class Program
{
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr FindWindow(string? cls, string title);
    [DllImport("advapi32.dll")] static extern bool OpenProcessToken(IntPtr h, uint access, out IntPtr token);
    [DllImport("advapi32.dll")] static extern bool GetTokenInformation(IntPtr t, int cls, out int v, int len, out int ret);
    [DllImport("kernel32.dll")] static extern IntPtr GetCurrentProcess();

    static bool TokenFlag(int infoClass)  // 20 = TokenElevation, 26 = TokenUIAccess
    {
        OpenProcessToken(GetCurrentProcess(), 8, out var t);
        GetTokenInformation(t, infoClass, out var v, 4, out _);
        return v != 0;
    }

    // A uiAccess process is started by Windows' elevation service in its own console, so the caller can't read its
    // stdout, and its TEMP isn't the caller's either: everything also goes to Documents\winsight-uiaccess.log.
    static readonly string LogPath = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments), "winsight-uiaccess.log");
    static void Log(string s) { Console.WriteLine(s); File.AppendAllText(LogPath, s + Environment.NewLine); }

    static int Main(string[] args)
    {
        File.WriteAllText(LogPath, "");
        try { return Run(args); }
        catch (Exception e) { Log("crashed: " + e); return 9; }
    }

    // Task Manager's rows come and go every second: an element can vanish between listing and reading it.
    static T? Safe<T>(Func<T> read) { try { return read(); } catch (ElementNotAvailableException) { return default; } }

    static int Run(string[] args)
    {
        var title = args.Length > 0 ? args[0] : "Task Manager";
        var act = args.Contains("--act");
        Log($"this process: elevated={TokenFlag(20)} uiAccess={TokenFlag(26)}");
        var hwnd = FindWindow(null, title);
        if (hwnd == IntPtr.Zero) { Log($"no window titled '{title}'"); return 2; }

        var sw = Stopwatch.StartNew();
        var root = AutomationElement.FromHandle(hwnd);
        var all = root.FindAll(TreeScope.Descendants, Condition.TrueCondition);
        Log($"'{title}': {all.Count} elements read in {sw.ElapsedMilliseconds} ms");
        var named = new List<AutomationElement>();
        foreach (AutomationElement e in all)
        {
            var name = Safe(() => e.Current.Name);
            var type = Safe(() => e.Current.ControlType);
            if (!string.IsNullOrWhiteSpace(name) && (type == ControlType.ListItem || type == ControlType.Button
                || type == ControlType.TabItem))
                named.Add(e);
        }
        Log("named controls: " + string.Join(", ", named.Take(15).Select(e => $"{Safe(() => e.Current.ControlType.ProgrammaticName.Replace("ControlType.", ""))} \"{Safe(() => e.Current.Name)}\"")));
        if (!act) return all.Count > 0 ? 0 : 1;

        foreach (var target in new[] { "Performance", "Processes" })
        {
            var el = named.FirstOrDefault(e => Safe(() => e.Current.Name) == target);
            if (el is null) { Log($"no control named '{target}'"); return 3; }
            if (el.TryGetCurrentPattern(SelectionItemPattern.Pattern, out var sel)) ((SelectionItemPattern)sel).Select();
            else if (el.TryGetCurrentPattern(InvokePattern.Pattern, out var inv)) ((InvokePattern)inv).Invoke();
            else { Log($"'{target}' has no select/invoke pattern"); return 4; }
            Thread.Sleep(1200);
            var selected = el.TryGetCurrentPattern(SelectionItemPattern.Pattern, out var s2) && ((SelectionItemPattern)s2).Current.IsSelected;
            Log($"selected '{target}' -> {(selected ? "now selected (the action worked)" : "done")}");
        }
        return 0;
    }
}
