// UI Automation for the core, through the same COM API (IUIAutomation) the Python engine uses, so both see
// the same tree: one batched read per window (same properties, filter and piecewise fallback), handles to
// the elements a read returned, and actions on them.
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text.Json.Nodes;
using Interop.UIAutomationClient;

namespace Winsight.Core;

sealed class Uia
{
    const int MaxHandles = 50_000;  // oldest handles are dropped beyond this (a long session reads a lot)

    readonly IUIAutomation _u = new CUIAutomation8();
    readonly HashSet<string> _deny;  // process names winsight may never touch (password managers, ...)

    // Element handles given to the client: "h" in every node it receives.
    readonly Dictionary<int, IUIAutomationElement> _handles = new();
    readonly Queue<int> _order = new();
    int _next = 1;

    readonly IUIAutomationCondition _controlView;
    readonly IUIAutomationCacheRequest _subtreeAll, _subtreeOnscreen, _elementOnly;
    readonly object _notSupported;  // what UIA returns for a property an element doesn't have

    // Hosting layers whose batched read stalls and then fails (WinUI 3 content islands): read these piece by
    // piece. A class seen failing is added, as in the Python engine. Browsers are never given up on.
    static readonly HashSet<string> Piecewise = new()
        { "WinUIDesktopWin32WindowClass", "Microsoft.UI.Content.DesktopChildSiteBridge", "InputSiteWindowClass" };
    static readonly HashSet<string> Chromium = new() { "Chrome_WidgetWin_1", "Chrome_WidgetWin_0" };

    // What a click on an element can do: one of these patterns makes it "actionable".
    static readonly HashSet<string> ActionPatterns = new() { "invoke", "toggle", "select", "expand", "value" };

    /// <summary>Build the cache requests once: every read reuses them.</summary>
    public Uia(HashSet<string> deny)
    {
        _deny = deny;
        _controlView = _u.ControlViewCondition;
        _notSupported = _u.ReservedNotSupportedValue;
        _subtreeAll = Request(TreeScope.TreeScope_Subtree, _controlView);
        // On-screen elements only, plus menu items: Chromium reports the items of an open menu as off-screen.
        var onscreenOrMenuItem = _u.CreateOrCondition(
            _u.CreatePropertyCondition(Ids.IsOffscreen, false),
            _u.CreatePropertyCondition(Ids.ControlType, Ids.MenuItemControl));
        _subtreeOnscreen = Request(TreeScope.TreeScope_Subtree, _u.CreateAndCondition(_controlView, onscreenOrMenuItem));
        _elementOnly = Request(TreeScope.TreeScope_Element, filter: null);
    }

    /// <summary>A cache request for every property in Ids.Requested over the given scope.</summary>
    IUIAutomationCacheRequest Request(TreeScope scope, IUIAutomationCondition? filter)
    {
        var request = _u.CreateCacheRequest();
        foreach (var property in Ids.Requested)
            try { request.AddProperty(property); }
            catch (COMException) { }  // a property this Windows version doesn't have (landmarks before 1703)
        request.TreeScope = scope;
        if (filter is not null) request.TreeFilter = filter;
        return request;
    }

    // ----- policy: winsight's deny list holds here too ------------------------------------------------

    /// <summary>Throw if the process is on the deny list.</summary>
    void CheckPid(int pid)
    {
        string name;
        try
        {
            using var process = Process.GetProcessById(pid);
            name = process.ProcessName.ToLowerInvariant() + ".exe";
        }
        catch (ArgumentException) { return; }  // already gone: the read or action will fail on its own
        if (_deny.Contains(name)) throw new InvalidOperationException($"Access to {name} is blocked by winsight policy");
    }

    /// <summary>Throw if the window doesn't exist or belongs to a denied process.</summary>
    void CheckWindow(nint hwnd)
    {
        if (!Native.IsWindow(hwnd)) throw new InvalidOperationException("no such window");
        CheckPid(Native.ProcessOf(hwnd));
    }

    // ----- reading ------------------------------------------------------------------------------------

    /// <summary>A window's element tree (on-screen elements only, unless onscreen is false).</summary>
    public JsonObject Read(nint hwnd, bool onscreen)
    {
        CheckWindow(hwnd);
        return ReadTree(_u.ElementFromHandle(hwnd), onscreen);
    }

    /// <summary>The subtree under an element handed out before.</summary>
    public JsonObject ReadElement(int h, bool onscreen)
    {
        var element = Live(h);
        CheckPid(element.CurrentProcessId);
        return ReadTree(element, onscreen);
    }

    /// <summary>One batched read of a subtree; piece by piece if that fails (or is known to fail) for it.</summary>
    JsonObject ReadTree(IUIAutomationElement element, bool onscreen)
    {
        if (Piecewise.Contains(ClassOf(element)) && ReadPiecewise(element, onscreen, depth: 0) is { } tree) return tree;
        try { return ReadBatched(element, onscreen); }
        catch (COMException)
        {
            RememberPiecewise(element);
            return ReadPiecewise(element, onscreen, depth: 0)
                ?? throw new InvalidOperationException("Could not read the UI tree");
        }
    }

    /// <summary>An element's Win32 class name, or "" if it is gone.</summary>
    static string ClassOf(IUIAutomationElement element)
    {
        try { return element.CurrentClassName ?? ""; }
        catch (COMException) { return ""; }
    }

    /// <summary>Remember that this kind of element fails batched reads.</summary>
    static void RememberPiecewise(IUIAutomationElement element)
    {
        var cls = ClassOf(element);
        if (cls != "" && !Chromium.Contains(cls)) Piecewise.Add(cls);
    }

    /// <summary>The whole subtree in one cross-process request, then turned into nodes.</summary>
    JsonObject ReadBatched(IUIAutomationElement element, bool onscreen)
    {
        var cached = element.BuildUpdatedCache(onscreen ? _subtreeOnscreen : _subtreeAll);
        var root = Node(cached);
        // Walk the cached tree without recursion: web pages nest deeply.
        var stack = new Stack<(IUIAutomationElement Element, JsonObject Node)>();
        stack.Push((cached, root));
        while (stack.Count > 0)
        {
            var (el, node) = stack.Pop();
            var kids = new JsonArray();
            node["kids"] = kids;
            IUIAutomationElementArray? children = null;
            try { children = el.GetCachedChildren(); } catch (COMException) { }
            for (int i = 0; i < (children?.Length ?? 0); i++)
            {
                var child = children!.GetElement(i);
                var childNode = Node(child);
                kids.Add(childNode);
                stack.Push((child, childNode));
            }
        }
        return root;
    }

    /// <summary>Read an element, then each child branch on its own, so one broken branch loses only itself.</summary>
    JsonObject? ReadPiecewise(IUIAutomationElement element, bool onscreen, int depth)
    {
        JsonObject node;
        try { node = Node(element.BuildUpdatedCache(_elementOnly)); }
        catch (COMException) { return null; }
        var kids = new JsonArray();
        node["kids"] = kids;
        IUIAutomationElementArray? children;
        try { children = element.FindAll(TreeScope.TreeScope_Children, _controlView); }
        catch (COMException) { return node; }
        for (int i = 0; i < (children?.Length ?? 0); i++)
        {
            var child = children!.GetElement(i);
            JsonObject? sub = null;
            if (Piecewise.Contains(ClassOf(child)))
            {
                if (depth < 8) sub = ReadPiecewise(child, onscreen, depth + 1);
            }
            else
            {
                try { sub = ReadBatched(child, onscreen); }
                catch (COMException)
                {
                    RememberPiecewise(child);
                    if (depth < 8) sub = ReadPiecewise(child, onscreen, depth + 1);
                }
            }
            if (sub is not null) kids.Add(sub);
        }
        return node;
    }

    /// <summary>An element's current properties (no children), or null if it no longer exists.</summary>
    public JsonObject? Refresh(int h)
    {
        if (!_handles.TryGetValue(h, out var element)) return null;
        try { return Node(element.BuildUpdatedCache(_elementOnly), reuse: h); }
        catch (COMException) { return null; }
    }

    /// <summary>Keep an element and give it a handle the client can use later.</summary>
    int Keep(IUIAutomationElement element)
    {
        int h = _next++;
        _handles[h] = element;
        _order.Enqueue(h);
        while (_order.Count > MaxHandles) _handles.Remove(_order.Dequeue());
        return h;
    }

    /// <summary>Drop every handle (the client's reads are all stale).</summary>
    public int Forget()
    {
        _handles.Clear();
        _order.Clear();
        return 0;
    }

    /// <summary>The element behind a handle; throws if the handle is unknown or was dropped.</summary>
    IUIAutomationElement Live(int h) =>
        _handles.TryGetValue(h, out var element)
            ? element
            : throw new InvalidOperationException("stale element (not in the core's handles)");

    /// <summary>One cached property, or null if the element doesn't have it.</summary>
    object? Get(IUIAutomationElement element, int property)
    {
        object value;
        try { value = element.GetCachedPropertyValue(property); }
        catch (COMException) { return null; }
        return ReferenceEquals(value, _notSupported) ? null : value;
    }

    /// <summary>A cached element as a node: the same fields, names and rounding as the Python engine's Node.</summary>
    JsonObject Node(IUIAutomationElement element, int reuse = 0)
    {
        bool Flag(int property) => Get(element, property) is true;

        var rect = new JsonArray(0, 0, 0, 0);
        if (Get(element, Ids.BoundingRectangle) is double[] { Length: 4 } r)  // left, top, width, height
        {
            int left = (int)r[0], top = (int)r[1];
            rect = new JsonArray(left, top, left + (int)r[2], top + (int)r[3]);
        }
        var password = Flag(Ids.IsPassword);
        var node = new JsonObject
        {
            ["h"] = reuse != 0 ? reuse : Keep(element),
            ["role"] = Ids.Role(Get(element, Ids.ControlType) is int ct ? ct : 0),
            ["name"] = (Get(element, Ids.Name) as string ?? "").Trim(),
            ["aid"] = Get(element, Ids.AutomationId) as string ?? "",
            ["rect"] = rect,
            ["off"] = Flag(Ids.IsOffscreen),
            ["en"] = Flag(Ids.IsEnabled),
            ["foc"] = Flag(Ids.HasKeyboardFocus),
            ["pw"] = password,
            ["fw"] = Get(element, Ids.FrameworkId) as string ?? "",
        };
        if (Get(element, Ids.RuntimeId) is int[] rid) node["rid"] = new JsonArray(rid.Select(x => (JsonNode)x).ToArray());
        if (Get(element, Ids.LandmarkType) is int landmark && landmark != 0)
        {
            node["lm"] = landmark;
            if (Get(element, Ids.LocalizedLandmarkType) is string landmarkName) node["lmn"] = landmarkName;
        }

        var patterns = new JsonArray();
        foreach (var (property, tag) in Ids.Patterns)
            if (Flag(property)) patterns.Add(tag);
        node["pats"] = patterns;

        // Pattern state, only for elements that have the pattern. A password's value is never read.
        if (Flag(Ids.IsValuePatternAvailable))
        {
            if (!password && Get(element, Ids.ValueValue) is string value) node["val"] = value;
            node["ro"] = Flag(Ids.ValueIsReadOnly);
        }
        else if (Flag(Ids.IsRangeValuePatternAvailable) && Get(element, Ids.RangeValueValue) is double number)
            node["val"] = number.ToString("G");
        if (Flag(Ids.IsTogglePatternAvailable) && Get(element, Ids.ToggleToggleState) is int toggle) node["tog"] = toggle;
        if (Flag(Ids.IsExpandCollapsePatternAvailable) && Get(element, Ids.ExpandCollapseExpandCollapseState) is int expand)
            node["exp"] = expand;
        if (Flag(Ids.IsSelectionItemPatternAvailable)) node["sel"] = Flag(Ids.SelectionItemIsSelected);
        return node;
    }

    // ----- what the person is pointing at (learning by watching) ----------------------------------------

    /// <summary>The element a click at this point acts on, with its siblings' names; null for denied apps.</summary>
    public JsonObject? AtPoint(int x, int y) => Described(_u.ElementFromPoint(new tagPOINT { x = x, y = y }));

    /// <summary>The element that has keyboard focus, described like AtPoint.</summary>
    public JsonObject? Focused() => Described(_u.GetFocusedElement());

    /// <summary>A node for what an event touched: the element itself, or (when it is only a label or icon)
    /// its nearest actionable ancestor. Adds the siblings' names, which tell a menu row from page content.</summary>
    JsonObject? Described(IUIAutomationElement? element)
    {
        if (element is null) return null;
        try
        {
            var pid = element.CurrentProcessId;
            try { CheckPid(pid); }
            catch (InvalidOperationException) { return null; }
            var node = Node(element.BuildUpdatedCache(_elementOnly));

            // The pointer lands on the deepest element (a row's label text, an icon). Walk up at most four
            // levels, within the same app and below the window's panes, to what the click really acts on.
            var (current, currentNode) = (element, node);
            for (int up = 0; up < 4 && !Actionable(currentNode); up++)
            {
                var parent = _u.ControlViewWalker.GetParentElement(current);
                if (parent is null || parent.CurrentProcessId != pid) break;
                var parentNode = Node(parent.BuildUpdatedCache(_elementOnly));
                if ((string?)parentNode["role"] is "window" or "pane") break;
                (current, currentNode) = (parent, parentNode);
            }
            if (Actionable(currentNode)) (element, node) = (current, currentNode);  // else: what the pointer is on

            var names = new JsonArray();
            var siblings = _u.ControlViewWalker.GetParentElement(element)?.FindAll(TreeScope.TreeScope_Children, _controlView);
            for (int i = 0; i < Math.Min(siblings?.Length ?? 0, 41); i++)  // 41: enough to tell a long list
                try { names.Add(siblings!.GetElement(i).CurrentName ?? ""); }
                catch (COMException) { }
            node["siblings"] = names;
            node["pid"] = pid;
            return node;
        }
        catch (COMException) { return null; }  // the element went away while being described
    }

    /// <summary>Does a click on this element do something (it is not plain text or an image)?</summary>
    static bool Actionable(JsonObject node) =>
        (string?)node["role"] is not ("text" or "image" or "unknown")
        && node["pats"] is JsonArray patterns
        && patterns.Any(p => ActionPatterns.Contains((string?)p ?? ""));

    // ----- windows: Windows drops our messages to admin windows, but not the core's --------------------

    /// <summary>Minimize, maximize, restore or close a window.</summary>
    public string Window(nint hwnd, string action)
    {
        CheckWindow(hwnd);
        switch (action)
        {
            case "minimize": Native.ShowWindow(hwnd, Native.SW_MINIMIZE); break;
            case "maximize": Native.ShowWindow(hwnd, Native.SW_MAXIMIZE); break;
            case "restore": Native.ShowWindow(hwnd, Native.SW_RESTORE); break;
            case "close": Native.PostMessageW(hwnd, Native.WM_CLOSE, 0, 0); break;
            default: throw new InvalidOperationException($"unsupported window action {action}");
        }
        return action;
    }

    /// <summary>Post a key press straight into a window's message queue (no SendInput, no focus change).</summary>
    public string PostKey(nint hwnd, int vk)
    {
        CheckWindow(hwnd);
        Native.PostMessageW(hwnd, Native.WM_KEYDOWN, vk, 0);
        Native.PostMessageW(hwnd, Native.WM_KEYUP, vk, 0);
        return $"posted key {vk}";
    }

    /// <summary>Bring a window's top-level window to the front (restoring it if minimized); returns it.</summary>
    public nint Front(nint hwnd)
    {
        CheckWindow(hwnd);
        var top = Native.TopLevel(hwnd);
        if (Native.IsIconic(top)) Native.ShowWindow(top, Native.SW_RESTORE);
        if (Native.GetForegroundWindow() != top && !Native.SetForegroundWindow(top))
        {
            // Windows refuses focus changes from a process the person isn't using. A key event of ours counts
            // as use, so the switch goes through while Alt is held (only across the call: no menu opens).
            Input.Alt(down: true);
            Native.SetForegroundWindow(top);
            Input.Alt(down: false);
        }
        Thread.Sleep(60);  // let the window take focus before input is sent to it
        return top;
    }

    // ----- acting -------------------------------------------------------------------------------------

    /// <summary>The element's pattern of the given type; throws if it doesn't support it.</summary>
    static T Pattern<T>(IUIAutomationElement element, int patternId, string what) where T : class =>
        element.GetCurrentPattern(patternId) as T
            ?? throw new InvalidOperationException($"this element has no {what} pattern");

    /// <summary>Do one action on an element; returns how it was done.</summary>
    public string Act(int h, string action, string? value)
    {
        var element = Live(h);
        try { CheckPid(element.CurrentProcessId); }
        catch (COMException) { throw new InvalidOperationException("stale element"); }
        switch (action)
        {
            case "invoke":
                var invoke = Pattern<IUIAutomationInvokePattern>(element, Ids.InvokePattern, "Invoke");
                RunBounded(invoke.Invoke);  // Invoke can block until a dialog it opened is closed
                return "invoked";
            case "toggle":
                Pattern<IUIAutomationTogglePattern>(element, Ids.TogglePattern, "Toggle").Toggle();
                return "toggled";
            case "select":
                Pattern<IUIAutomationSelectionItemPattern>(element, Ids.SelectionItemPattern, "SelectionItem").Select();
                return "selected";
            case "expand":
                Pattern<IUIAutomationExpandCollapsePattern>(element, Ids.ExpandCollapsePattern, "ExpandCollapse").Expand();
                return "expanded";
            case "collapse":
                Pattern<IUIAutomationExpandCollapsePattern>(element, Ids.ExpandCollapsePattern, "ExpandCollapse").Collapse();
                return "collapsed";
            case "set_value":
                Pattern<IUIAutomationValuePattern>(element, Ids.ValuePattern, "Value").SetValue(value ?? "");
                return "set via ValuePattern";
            case "scroll_into_view":
                Pattern<IUIAutomationScrollItemPattern>(element, Ids.ScrollItemPattern, "ScrollItem").ScrollIntoView();
                return "scrolled into view";
            case "focus":
                element.SetFocus();
                return "focused";
            case "text":
                var max = int.TryParse(value, out var m) ? m : 100_000;
                return Pattern<IUIAutomationTextPattern>(element, Ids.TextPattern, "Text").DocumentRange.GetText(max);
            case "scroll":
                return Scroll(element, value ?? "down");
            case "click":
            case "double_click":
            case "right_click":
                return MouseClick(element, action);
            default:
                throw new InvalidOperationException($"unsupported action {action}");
        }
    }

    /// <summary>Click the middle of an element with the mouse, its window brought to the front first.</summary>
    string MouseClick(IUIAutomationElement element, string action)
    {
        var top = TopLevelOf(element);
        if (top != 0) Front(top);
        var r = element.CurrentBoundingRectangle;
        if (r.right <= r.left || r.bottom <= r.top) throw new InvalidOperationException("element has no on-screen position");
        Input.Click((r.left + r.right) / 2, (r.top + r.bottom) / 2,
            action == "right_click" ? "right" : "left", twice: action == "double_click");
        return "mouse-clicked";
    }

    /// <summary>Scroll one page: the element, or the nearest of its ancestors (up to 8 up) that scrolls.</summary>
    string Scroll(IUIAutomationElement element, string direction)
    {
        var (horizontal, vertical) = direction switch
        {
            "up" => (ScrollAmount.ScrollAmount_NoAmount, ScrollAmount.ScrollAmount_LargeDecrement),
            "down" => (ScrollAmount.ScrollAmount_NoAmount, ScrollAmount.ScrollAmount_LargeIncrement),
            "left" => (ScrollAmount.ScrollAmount_LargeDecrement, ScrollAmount.ScrollAmount_NoAmount),
            "right" => (ScrollAmount.ScrollAmount_LargeIncrement, ScrollAmount.ScrollAmount_NoAmount),
            _ => throw new InvalidOperationException("scroll value must be up, down, left or right"),
        };
        IUIAutomationElement? current = element;
        for (int i = 0; i < 8 && current is not null; i++)
        {
            if (current.GetCurrentPattern(Ids.ScrollPattern) is IUIAutomationScrollPattern scroll)
            {
                scroll.Scroll(horizontal, vertical);
                return $"scrolled {direction} one page";
            }
            current = _u.ControlViewWalker.GetParentElement(current);
        }
        throw new InvalidOperationException("nothing here scrolls");
    }

    /// <summary>The top-level window an element is in: the first ancestor with a window handle, then its root.</summary>
    nint TopLevelOf(IUIAutomationElement element)
    {
        IUIAutomationElement? current = element;
        for (int i = 0; i < 64 && current is not null; i++)  // 64: deeper than any real UI
        {
            nint hwnd;
            try { hwnd = current.CurrentNativeWindowHandle; }
            catch (COMException) { break; }
            if (hwnd != 0) return Native.TopLevel(hwnd);
            current = _u.ControlViewWalker.GetParentElement(current);
        }
        return 0;
    }

    /// <summary>Run an action on its own thread and wait at most 1.5 s: Invoke on a button that opens a modal
    /// dialog doesn't return until the dialog closes, and the core must keep answering meanwhile.</summary>
    static void RunBounded(Action action)
    {
        Exception? error = null;
        var thread = new Thread(() =>
        {
            try { action(); }
            catch (Exception e) { error = e; }
        }) { IsBackground = true };
        thread.Start();
        thread.Join(1500);
        if (error is not null) throw error;
    }
}
