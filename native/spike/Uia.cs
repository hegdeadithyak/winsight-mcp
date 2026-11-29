// Minimal UI Automation client for Native AOT.
//
// Native AOT has no built-in COM interop, so this calls the UIA interfaces through
// their vtables. Slot numbers come from the UIAutomationClient type library (the
// same one comtypes generates for the Python engine):
//   IUIAutomation:              6 ElementFromHandle, 18 get_ControlViewCondition,
//                               20 CreateCacheRequest, 23 CreatePropertyCondition,
//                               25 CreateAndCondition, 28 CreateOrCondition
//   IUIAutomationElement:       9 BuildUpdatedCache, 12 GetCachedPropertyValue,
//                               19 GetCachedChildren
//   IUIAutomationCacheRequest:  3 AddProperty, 7 put_TreeScope, 9 put_TreeFilter
//   IUIAutomationElementArray:  3 get_Length, 4 GetElement
using System.Runtime.InteropServices;

namespace Winsight;

[StructLayout(LayoutKind.Explicit, Size = 24)]
struct Variant
{
    [FieldOffset(0)] public ushort Vt;
    [FieldOffset(8)] public int I4;
    [FieldOffset(8)] public short Bool;
    [FieldOffset(8)] public double R8;
    [FieldOffset(8)] public nint Ptr;

    public const ushort VT_I4 = 3, VT_R8 = 5, VT_BSTR = 8, VT_BOOL = 11, VT_ARRAY = 0x2000;

    public static Variant FromBool(bool b) => new() { Vt = VT_BOOL, Bool = (short)(b ? -1 : 0) };
    public static Variant FromInt(int i) => new() { Vt = VT_I4, I4 = i };
}

static unsafe class Com
{
    [DllImport("ole32.dll")] public static extern int CoInitializeEx(nint reserved, int coinit);
    [DllImport("ole32.dll")]
    public static extern int CoCreateInstance(in Guid clsid, nint outer, int ctx, in Guid iid, out nint ppv);
    [DllImport("oleaut32.dll")] public static extern int VariantClear(ref Variant v);
    [DllImport("oleaut32.dll")] public static extern int SafeArrayGetUBound(nint psa, uint dim, out int ub);
    [DllImport("oleaut32.dll")] public static extern int SafeArrayAccessData(nint psa, out nint data);
    [DllImport("oleaut32.dll")] public static extern int SafeArrayUnaccessData(nint psa);

    public static nint Slot(nint obj, int i) => (*(nint**)obj)[i];

    public static void Release(nint obj)
    {
        if (obj != 0) ((delegate* unmanaged[Stdcall]<nint, uint>)Slot(obj, 2))(obj);
    }

    public static void Check(int hr, string what)
    {
        if (hr < 0) throw new COMException($"{what} failed (0x{hr:X8})", hr);
    }
}

sealed unsafe class Uia
{
    static readonly Guid CLSID_CUIAutomation = new("ff48dba4-60ef-4201-aa87-54103eef594e");
    static readonly Guid IID_IUIAutomation = new("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee");
    readonly nint _uia;
    readonly nint _cache;

    public Uia(bool onscreen)
    {
        Com.CoInitializeEx(0, 0); // multithreaded
        Com.Check(Com.CoCreateInstance(CLSID_CUIAutomation, 0, 1, IID_IUIAutomation, out _uia), "CoCreateInstance");
        _cache = CreateCacheRequest(onscreen);
    }

    nint CreateCacheRequest(bool onscreen)
    {
        nint cr;
        Com.Check(((delegate* unmanaged[Stdcall]<nint, nint*, int>)Com.Slot(_uia, 20))(_uia, &cr), "CreateCacheRequest");
        var add = (delegate* unmanaged[Stdcall]<nint, int, int>)Com.Slot(cr, 3);
        foreach (int id in Ids.Requested) add(cr, id);
        ((delegate* unmanaged[Stdcall]<nint, int, int>)Com.Slot(cr, 7))(cr, 7); // element+children+descendants
        nint view;
        Com.Check(((delegate* unmanaged[Stdcall]<nint, nint*, int>)Com.Slot(_uia, 18))(_uia, &view), "ControlViewCondition");
        if (onscreen)
        {
            // Same filter as the Python engine: on-screen elements, plus menu items
            // (Chromium marks the items of an open menu as off-screen).
            nint notOff = PropertyCondition(Ids.IsOffscreen, Variant.FromBool(false));
            nint menu = PropertyCondition(Ids.ControlType, Variant.FromInt(50011));
            nint keep, both;
            Com.Check(((delegate* unmanaged[Stdcall]<nint, nint, nint, nint*, int>)Com.Slot(_uia, 28))(_uia, notOff, menu, &keep), "CreateOrCondition");
            Com.Check(((delegate* unmanaged[Stdcall]<nint, nint, nint, nint*, int>)Com.Slot(_uia, 25))(_uia, view, keep, &both), "CreateAndCondition");
            Com.Release(notOff); Com.Release(menu); Com.Release(keep); Com.Release(view);
            view = both;
        }
        ((delegate* unmanaged[Stdcall]<nint, nint, int>)Com.Slot(cr, 9))(cr, view);
        Com.Release(view);
        return cr;
    }

    nint PropertyCondition(int id, Variant v)
    {
        nint cond;
        Com.Check(((delegate* unmanaged[Stdcall]<nint, int, Variant, nint*, int>)Com.Slot(_uia, 23))(_uia, id, v, &cond), "CreatePropertyCondition");
        return cond;
    }

    /// <summary>One batched request for the window's whole (filtered) subtree.</summary>
    public Node ReadWindow(nint hwnd)
    {
        nint el, cached;
        Com.Check(((delegate* unmanaged[Stdcall]<nint, nint, nint*, int>)Com.Slot(_uia, 6))(_uia, hwnd, &el), "ElementFromHandle");
        try
        {
            Com.Check(((delegate* unmanaged[Stdcall]<nint, nint, nint*, int>)Com.Slot(el, 9))(el, _cache, &cached), "BuildUpdatedCache");
        }
        finally { Com.Release(el); }
        try { return Build(cached, null); }
        finally { Com.Release(cached); }
    }

    static Node Build(nint el, Node? parent)
    {
        var n = new Node
        {
            Parent = parent,
            Role = Ids.Role(GetInt(el, Ids.ControlType)),
            Name = GetString(el, Ids.Name),
            Aid = GetString(el, Ids.AutomationId),
            Rect = GetRect(el),
            Offscreen = GetBool(el, Ids.IsOffscreen),
            Enabled = GetBool(el, Ids.IsEnabled),
            Focused = GetBool(el, Ids.HasKeyboardFocus),
            Password = GetBool(el, Ids.IsPassword),
            Landmark = GetInt(el, Ids.LandmarkType),
        };
        if (GetBool(el, Ids.IsInvokePatternAvailable)) n.Pats |= Pat.Invoke;
        if (GetBool(el, Ids.IsTogglePatternAvailable)) { n.Pats |= Pat.Toggle; n.Toggle = GetInt(el, Ids.ToggleToggleState, -1); }
        if (GetBool(el, Ids.IsExpandCollapsePatternAvailable)) { n.Pats |= Pat.Expand; n.Expand = GetInt(el, Ids.ExpandCollapseExpandCollapseState, -1); }
        if (GetBool(el, Ids.IsSelectionItemPatternAvailable)) { n.Pats |= Pat.Select; n.Selected = GetBool(el, Ids.SelectionItemIsSelected); }
        if (GetBool(el, Ids.IsValuePatternAvailable))
        {
            n.Pats |= Pat.Value;
            if (!n.Password) n.Value = GetString(el, Ids.ValueValue, null);
            n.ReadOnly = GetBool(el, Ids.ValueIsReadOnly);
        }
        if (GetBool(el, Ids.IsScrollPatternAvailable)) n.Pats |= Pat.Scroll;

        nint arr;
        if (((delegate* unmanaged[Stdcall]<nint, nint*, int>)Com.Slot(el, 19))(el, &arr) >= 0 && arr != 0)
        {
            int len;
            ((delegate* unmanaged[Stdcall]<nint, int*, int>)Com.Slot(arr, 3))(arr, &len);
            for (int i = 0; i < len; i++)
            {
                nint child;
                if (((delegate* unmanaged[Stdcall]<nint, int, nint*, int>)Com.Slot(arr, 4))(arr, i, &child) < 0) continue;
                try { n.Children.Add(Build(child, n)); }
                finally { Com.Release(child); }
            }
            Com.Release(arr);
        }
        return n;
    }

    static Variant Get(nint el, int id)
    {
        Variant v;
        if (((delegate* unmanaged[Stdcall]<nint, int, Variant*, int>)Com.Slot(el, 12))(el, id, &v) < 0) v = default;
        return v;
    }

    static int GetInt(nint el, int id, int dflt = 0)
    {
        var v = Get(el, id);
        int r = v.Vt == Variant.VT_I4 ? v.I4 : dflt;
        Com.VariantClear(ref v);
        return r;
    }

    static bool GetBool(nint el, int id)
    {
        var v = Get(el, id);
        bool r = v.Vt == Variant.VT_BOOL && v.Bool != 0;
        Com.VariantClear(ref v);
        return r;
    }

    static string GetString(nint el, int id) => GetString(el, id, "")!;

    static string? GetString(nint el, int id, string? dflt)
    {
        var v = Get(el, id);
        string? r = v.Vt == Variant.VT_BSTR && v.Ptr != 0 ? Marshal.PtrToStringBSTR(v.Ptr) : dflt;
        Com.VariantClear(ref v);
        return r;
    }

    static (int L, int T, int R, int B) GetRect(nint el)
    {
        var v = Get(el, Ids.BoundingRectangle);
        (int, int, int, int) r = default;
        if (v.Vt == (Variant.VT_ARRAY | Variant.VT_R8) && v.Ptr != 0 &&
            Com.SafeArrayGetUBound(v.Ptr, 1, out int ub) >= 0 && ub >= 3 &&
            Com.SafeArrayAccessData(v.Ptr, out nint data) >= 0)
        {
            var d = (double*)data;
            r = ((int)d[0], (int)d[1], (int)(d[0] + d[2]), (int)(d[1] + d[3]));
            Com.SafeArrayUnaccessData(v.Ptr);
        }
        Com.VariantClear(ref v);
        return r;
    }
}

[Flags]
enum Pat { None = 0, Invoke = 1, Toggle = 2, Expand = 4, Select = 8, Value = 16, Scroll = 32 }

sealed class Node
{
    public Node? Parent;
    public List<Node> Children = new();
    public string Role = "", Name = "", Aid = "";
    public string? Value;
    public (int L, int T, int R, int B) Rect;
    public bool Offscreen, Enabled, Focused, Password, ReadOnly, Selected;
    public int Toggle = -1, Expand = -1, Landmark;
    public Pat Pats;

    public bool Visible => Rect.R > Rect.L && Rect.B > Rect.T && !Offscreen;

    public int Count()
    {
        int c = 1;
        foreach (var k in Children) c += k.Count();
        return c;
    }
}
