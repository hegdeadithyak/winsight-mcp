// UI Automation ids: the properties the core reads (the same set as the Python engine, so both describe an
// element the same way), the pattern ids it acts through, and control types as winsight's role names.
namespace Winsight.Core;

static class Ids
{
    // ----- properties ---------------------------------------------------------------------------------
    public const int RuntimeId = 30000;
    public const int BoundingRectangle = 30001;
    public const int ControlType = 30003;
    public const int Name = 30005;
    public const int HasKeyboardFocus = 30008;
    public const int IsEnabled = 30010;
    public const int AutomationId = 30011;
    public const int IsPassword = 30019;
    public const int IsOffscreen = 30022;
    public const int FrameworkId = 30024;
    public const int IsExpandCollapsePatternAvailable = 30028;
    public const int IsInvokePatternAvailable = 30031;
    public const int IsRangeValuePatternAvailable = 30033;
    public const int IsScrollPatternAvailable = 30034;
    public const int IsScrollItemPatternAvailable = 30035;
    public const int IsSelectionItemPatternAvailable = 30036;
    public const int IsTextPatternAvailable = 30040;
    public const int IsTogglePatternAvailable = 30041;
    public const int IsValuePatternAvailable = 30043;
    public const int ValueValue = 30045;
    public const int ValueIsReadOnly = 30046;
    public const int RangeValueValue = 30047;
    public const int ExpandCollapseExpandCollapseState = 30070;
    public const int SelectionItemIsSelected = 30079;
    public const int ToggleToggleState = 30086;
    public const int LandmarkType = 30157;  // Windows 10 1703+
    public const int LocalizedLandmarkType = 30158;

    /// <summary>Every property a read fetches, in one batch per window.</summary>
    public static readonly int[] Requested =
    {
        RuntimeId, BoundingRectangle, ControlType, Name, AutomationId, HasKeyboardFocus, IsEnabled, IsOffscreen,
        IsPassword, FrameworkId,
        IsInvokePatternAvailable, IsTogglePatternAvailable, IsExpandCollapsePatternAvailable,
        IsSelectionItemPatternAvailable, IsValuePatternAvailable, IsRangeValuePatternAvailable,
        IsScrollPatternAvailable, IsTextPatternAvailable, IsScrollItemPatternAvailable,
        ValueValue, ValueIsReadOnly, ToggleToggleState, ExpandCollapseExpandCollapseState, SelectionItemIsSelected,
        RangeValueValue, LandmarkType, LocalizedLandmarkType,
    };

    /// <summary>"Is X pattern available" properties and the tag each one gets in a node's "pats" list.</summary>
    public static readonly (int Property, string Tag)[] Patterns =
    {
        (IsInvokePatternAvailable, "invoke"), (IsTogglePatternAvailable, "toggle"),
        (IsExpandCollapsePatternAvailable, "expand"), (IsSelectionItemPatternAvailable, "select"),
        (IsValuePatternAvailable, "value"), (IsRangeValuePatternAvailable, "range"),
        (IsScrollPatternAvailable, "scroll"), (IsTextPatternAvailable, "text"),
        (IsScrollItemPatternAvailable, "scrollitem"),
    };

    // ----- patterns (what actions go through) ---------------------------------------------------------
    public const int InvokePattern = 10000;
    public const int ValuePattern = 10002;
    public const int ScrollPattern = 10004;
    public const int ExpandCollapsePattern = 10005;
    public const int SelectionItemPattern = 10010;
    public const int TextPattern = 10014;
    public const int TogglePattern = 10015;
    public const int ScrollItemPattern = 10017;

    // ----- control types ------------------------------------------------------------------------------
    public const int MenuItemControl = 50011;

    /// <summary>A control type id as winsight's role name (50000 -> "button").</summary>
    public static string Role(int controlType) => controlType switch
    {
        50000 => "button",
        50001 => "calendar",
        50002 => "checkbox",
        50003 => "combobox",
        50004 => "edit",
        50005 => "hyperlink",
        50006 => "image",
        50007 => "listitem",
        50008 => "list",
        50009 => "menu",
        50010 => "menubar",
        50011 => "menuitem",
        50012 => "progressbar",
        50013 => "radiobutton",
        50014 => "scrollbar",
        50015 => "slider",
        50016 => "spinner",
        50017 => "statusbar",
        50018 => "tab",
        50019 => "tabitem",
        50020 => "text",
        50021 => "toolbar",
        50022 => "tooltip",
        50023 => "tree",
        50024 => "treeitem",
        50025 => "custom",
        50026 => "group",
        50027 => "thumb",
        50028 => "datagrid",
        50029 => "dataitem",
        50030 => "document",
        50031 => "splitbutton",
        50032 => "window",
        50033 => "pane",
        50034 => "header",
        50035 => "headeritem",
        50036 => "table",
        50037 => "titlebar",
        50038 => "separator",
        50039 => "semanticzoom",
        50040 => "appbar",
        _ => "unknown",
    };
}
