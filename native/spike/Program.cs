// winsight-spike: does a Native AOT winsight pay off?
//
//   winsight-spike <window title substring> [--all] [--repeat N] [--out file]
//
// Reads the window with the same batched UI Automation request as the Python engine
// (same properties, control view, on-screen filter unless --all), renders it with a
// port of the core renderer rules, and reports timings. Not a server: it measures
// start-up, read and render cost against the Python implementation.
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using Winsight;

var t0 = Stopwatch.GetTimestamp();
string? title = null, outFile = null;
bool onscreen = true;
int repeat = 1;
for (int i = 0; i < args.Length; i++)
{
    switch (args[i])
    {
        case "--all": onscreen = false; break;
        case "--repeat": repeat = int.Parse(args[++i]); break;
        case "--out": outFile = args[++i]; break;
        default: title = args[i]; break;
    }
}
if (title is null)
{
    Console.Error.WriteLine("usage: winsight-spike <window title substring> [--all] [--repeat N] [--out file]");
    return 2;
}

var report = new StringBuilder();
var uia = new Uia(onscreen);
double initMs = Ms(t0);
nint hwnd = Win.Find(title);
if (hwnd == 0)
{
    report.AppendLine($"no window with \"{title}\" in its title");
    Write(report, outFile);
    return 1;
}

var reads = new List<double>();
var renders = new List<double>();
string text = "";
int nodes = 0;
for (int r = 0; r < repeat; r++)
{
    var a = Stopwatch.GetTimestamp();
    var tree = uia.ReadWindow(hwnd);
    reads.Add(Ms(a));
    var b = Stopwatch.GetTimestamp();
    text = new Renderer(150).Render(tree);
    renders.Add(Ms(b));
    nodes = tree.Count();
}
reads.Sort();
renders.Sort();
report.AppendLine(text);
report.AppendLine($"# start→ready {initMs:F1} ms (process start to UIA ready, excludes OS process creation)");
report.AppendLine($"# nodes {nodes} · read median {reads[reads.Count / 2]:F1} ms · render median {renders[renders.Count / 2]:F2} ms · {repeat} runs");
report.AppendLine($"# total {Ms(t0):F0} ms");
Write(report, outFile);
return 0;

static double Ms(long since) => Stopwatch.GetElapsedTime(since).TotalMilliseconds;

static void Write(StringBuilder sb, string? file)
{
    if (file is null) Console.Out.Write(sb.ToString());
    else File.WriteAllText(file, sb.ToString(), new UTF8Encoding(false));
}

static unsafe class Win
{
    [DllImport("user32.dll")] static extern int EnumWindows(delegate* unmanaged<nint, nint, int> cb, nint lp);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowTextW(nint h, char* buf, int max);
    [DllImport("user32.dll")] static extern int IsWindowVisible(nint h);

    static string? _want;
    static nint _found;

    public static nint Find(string titlePart)
    {
        _want = titlePart;
        _found = 0;
        EnumWindows(&Cb, 0);
        return _found;
    }

    [UnmanagedCallersOnly]
    static int Cb(nint h, nint lp)
    {
        if (IsWindowVisible(h) == 0) return 1;
        char* buf = stackalloc char[512];
        int n = GetWindowTextW(h, buf, 512);
        var t = new string(buf, 0, n);
        if (t.Contains(_want!, StringComparison.OrdinalIgnoreCase)) { _found = h; return 0; }
        return 1;
    }
}

/// <summary>Port of the Python renderer's core rules: interactive elements and text get a
/// line, list items fold their text, named containers become headings, wrappers vanish.
/// (The web-compaction rules are not ported in this spike.)</summary>
sealed class Renderer(int max)
{
    static readonly HashSet<string> Leafish = new() {
        "button", "listitem", "menuitem", "tabitem", "treeitem", "hyperlink", "checkbox",
        "radiobutton", "dataitem", "splitbutton", "headeritem" };
    static readonly HashSet<string> Interactive = new(Leafish) { "edit", "combobox", "slider", "spinner", "document" };
    static readonly HashSet<string> Containers = new() {
        "window", "pane", "group", "list", "tree", "menu", "menubar", "toolbar", "tab", "statusbar",
        "table", "datagrid", "header", "appbar", "custom", "semanticzoom", "calendar" };
    static readonly HashSet<string> Skip = new() { "scrollbar", "thumb", "separator", "titlebar", "tooltip" };

    int _count, _next = 1;
    string _last = "";
    readonly List<(int Depth, string Text)> _lines = new();

    public string Render(Node root)
    {
        Emit(root, 0, true);
        var sb = new StringBuilder();
        foreach (var (d, t) in _lines) sb.Append(' ', Math.Min(d, 4)).AppendLine(t);
        return sb.ToString();
    }

    static bool IsInteractive(Node n) =>
        Interactive.Contains(n.Role) ||
        (!Containers.Contains(n.Role) && n.Role is not ("text" or "image") &&
         (n.Pats & (Pat.Invoke | Pat.Toggle | Pat.Expand | Pat.Select | Pat.Value)) != 0);

    static string Q(string s, int limit)
    {
        s = string.Join(' ', s.Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries));
        if (s.Length > limit) s = s[..limit] + $"…(+{s.Length - limit})";
        return "\"" + s.Replace('"', '\'') + "\"";
    }

    string Line(Node n, List<string>? extra = null)
    {
        var sb = new StringBuilder();
        sb.Append('e').Append(_next++).Append(' ').Append(n.Role);
        if (n.Name.Length > 0) sb.Append(' ').Append(Q(n.Name, n.Role == "text" ? 100 : 70));
        if (n.Password) sb.Append(" = [password hidden]");
        else if (n.Value is { } v && v != n.Name && (v.Length > 0 || n.Role is "edit" or "combobox") && n.Role != "hyperlink")
            sb.Append(" = ").Append(Q(v, 160));
        var flags = new List<string>();
        if (!n.Enabled) flags.Add("disabled");
        if (n.Focused) flags.Add("focused");
        if (n.Toggle == 0) flags.Add("unchecked"); else if (n.Toggle == 1) flags.Add("checked");
        if (n.Expand == 0) flags.Add("collapsed"); else if (n.Expand is 1 or 2) flags.Add("expanded");
        if (n.Selected) flags.Add("selected");
        if (flags.Count > 0) sb.Append(" [").Append(string.Join(' ', flags)).Append(']');
        if (extra is { Count: > 0 }) sb.Append(" · ").Append(string.Join(" · ", extra.Take(4).Select(x => Q(x, 60)[1..^1])));
        return sb.ToString();
    }

    List<(int, string)> Emit(Node n, int depth, bool root = false)
    {
        var none = new List<(int, string)>();
        if (!root && Skip.Contains(n.Role)) return none;
        bool hidden = !root && !n.Visible && !n.Focused;
        if (hidden && (IsInteractive(n) || n.Role == "text")) return none;

        if (!root && IsInteractive(n))
        {
            if (_count >= max) return none;
            _count++;
            var extra = new List<string>();
            var kids = new List<(int, string)>();
            if (Leafish.Contains(n.Role)) Collect(n, extra, kids, depth + 1);
            else foreach (var c in n.Children) kids.AddRange(Emit(c, depth + 1));
            var line = Line(n, extra);
            _last = n.Name;
            var all = new List<(int, string)> { (depth, line) };
            all.AddRange(kids);
            if (depth == 0) _lines.AddRange(all);
            return all;
        }
        if (!root && n.Role == "text")
        {
            if (n.Name.Length == 0 || n.Name == _last) return none;
            if (_count >= max) return none;
            _count++;
            _last = n.Name;
            var t = new List<(int, string)> { (depth, Line(n)) };
            if (depth == 0) _lines.AddRange(t);
            return t;
        }
        bool named = !root && !hidden && Containers.Contains(n.Role) && n.Name.Length > 0;
        int cd = named ? depth + 1 : depth;
        var outl = new List<(int, string)>();
        foreach (var c in n.Children) outl.AddRange(EmitNested(c, cd));
        if (named && outl.Count(l => l.Item1 == cd) >= 2)
        {
            _count++;
            outl.Insert(0, (depth, Line(n)));
        }
        if (root) _lines.AddRange(outl);
        return outl;
    }

    List<(int, string)> EmitNested(Node c, int depth)
    {
        // Emit adds depth-0 lines to the output itself; nested calls collect only.
        var saved = _lines.Count;
        var r = Emit(c, depth + 1);
        _lines.RemoveRange(saved, _lines.Count - saved);
        for (int i = 0; i < r.Count; i++) r[i] = (r[i].Item1 - 1, r[i].Item2);
        return r;
    }

    void Collect(Node n, List<string> extra, List<(int, string)> kids, int depth)
    {
        foreach (var c in n.Children)
        {
            if (!c.Visible) continue;
            bool foldable = c.Role is "text" or "image" || (c.Role == "edit" && c.ReadOnly);
            if (!foldable && IsInteractive(c)) { kids.AddRange(EmitNested(c, depth)); continue; }
            foreach (var txt in new[] { c.Name, c.Role != "hyperlink" ? c.Value : null })
                if (!string.IsNullOrEmpty(txt) && !n.Name.Contains(txt) && !extra.Contains(txt)) extra.Add(txt);
            Collect(c, extra, kids, depth);
        }
    }
}
