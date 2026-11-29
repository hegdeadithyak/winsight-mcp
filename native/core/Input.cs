// Keys, text, clicks and the mouse wheel through SendInput. With uiAccess these reach admin windows too:
// Windows drops a normal process's input on its way to a window of higher integrity.
// Input goes to whichever window is in front, so callers bring the target forward first.
using System.Runtime.InteropServices;

namespace Winsight.Core;

static class Input
{
    // ----- SendInput's structures -------------------------------------------------------------------
    [StructLayout(LayoutKind.Sequential)]
    struct INPUT
    {
        public uint type;
        public InputUnion u;
    }

    // One INPUT is a mouse or a keyboard event: both share the same memory.
    [StructLayout(LayoutKind.Explicit)]
    struct InputUnion
    {
        [FieldOffset(0)] public MOUSEINPUT mi;
        [FieldOffset(0)] public KEYBDINPUT ki;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct MOUSEINPUT
    {
        public int dx, dy;
        public uint mouseData, dwFlags, time;
        public nint dwExtraInfo;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct KEYBDINPUT
    {
        public ushort wVk, wScan;
        public uint dwFlags, time;
        public nint dwExtraInfo;
    }

    [DllImport("user32.dll", SetLastError = true)] static extern uint SendInput(uint count, INPUT[] inputs, int size);
    [DllImport("user32.dll")] static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern short VkKeyScanW(char ch);

    const uint INPUT_MOUSE = 0, INPUT_KEYBOARD = 1;
    const uint KEYEVENTF_EXTENDEDKEY = 0x1, KEYEVENTF_KEYUP = 0x2, KEYEVENTF_UNICODE = 0x4;
    const uint MOUSEEVENTF_LEFTDOWN = 0x2, MOUSEEVENTF_LEFTUP = 0x4, MOUSEEVENTF_RIGHTDOWN = 0x8,
        MOUSEEVENTF_RIGHTUP = 0x10, MOUSEEVENTF_WHEEL = 0x0800;
    const int WHEEL_DELTA = 120;  // one notch of the wheel
    const ushort VK_MENU = 0x12;  // Alt

    // Key names, the same set the Python side understands.
    static readonly Dictionary<string, ushort> Vk = new()
    {
        ["enter"] = 0x0D, ["return"] = 0x0D, ["escape"] = 0x1B, ["esc"] = 0x1B, ["tab"] = 0x09,
        ["backspace"] = 0x08, ["delete"] = 0x2E, ["del"] = 0x2E, ["insert"] = 0x2D, ["space"] = 0x20,
        ["up"] = 0x26, ["down"] = 0x28, ["left"] = 0x25, ["right"] = 0x27,
        ["home"] = 0x24, ["end"] = 0x23, ["pageup"] = 0x21, ["pagedown"] = 0x22,
        ["ctrl"] = 0x11, ["control"] = 0x11, ["alt"] = 0x12, ["shift"] = 0x10, ["win"] = 0x5B, ["windows"] = 0x5B,
        ["apps"] = 0x5D, ["menu"] = 0x5D, ["pause"] = 0x13, ["capslock"] = 0x14, ["printscreen"] = 0x2C,
        ["plus"] = 0xBB, ["minus"] = 0xBD,
        ["volumemute"] = 0xAD, ["mute"] = 0xAD, ["volumedown"] = 0xAE, ["volumeup"] = 0xAF,
        ["nexttrack"] = 0xB0, ["prevtrack"] = 0xB1, ["stopmedia"] = 0xB2, ["playpause"] = 0xB3,
    };

    // Keys that a real keyboard sends with the "extended" flag (arrows, navigation block, Windows, media).
    static readonly HashSet<ushort> Extended = new()
        { 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5D, 0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB2, 0xB3 };

    /// <summary>The virtual key code for a key name: a named key, a letter or digit, F1-F24, or punctuation
    /// on the current keyboard layout.</summary>
    static ushort Code(string key)
    {
        key = key.Trim().ToLowerInvariant();
        if (Vk.TryGetValue(key, out var named)) return named;
        if (key.Length == 1 && char.IsLetterOrDigit(key[0])) return char.ToUpperInvariant(key[0]);
        if (key.StartsWith('f') && int.TryParse(key[1..], out var f) && f is >= 1 and <= 24) return (ushort)(0x6F + f);
        if (key.Length == 1)
        {
            var scan = VkKeyScanW(key[0]);  // low byte: the key; -1: not on this layout
            if (scan != -1) return (ushort)(scan & 0xFF);
        }
        throw new ArgumentException($"unknown key {key}");
    }

    /// <summary>One key going down or up.</summary>
    static INPUT KeyEvent(ushort vk, bool up) => new()
    {
        type = INPUT_KEYBOARD,
        u = new InputUnion
        {
            ki = new KEYBDINPUT
            {
                wVk = vk,
                dwFlags = (up ? KEYEVENTF_KEYUP : 0) | (Extended.Contains(vk) ? KEYEVENTF_EXTENDEDKEY : 0),
            },
        },
    };

    /// <summary>One character going down or up, sent as itself (a UTF-16 unit), not as a key of the layout.</summary>
    static INPUT CharEvent(char ch, bool up) => new()
    {
        type = INPUT_KEYBOARD,
        u = new InputUnion
        {
            ki = new KEYBDINPUT { wScan = ch, dwFlags = KEYEVENTF_UNICODE | (up ? KEYEVENTF_KEYUP : 0) },
        },
    };

    /// <summary>One mouse event (button or wheel) at the cursor's position.</summary>
    static INPUT MouseEvent(uint flags, int wheel = 0) => new()
    {
        type = INPUT_MOUSE,
        u = new InputUnion { mi = new MOUSEINPUT { dwFlags = flags, mouseData = unchecked((uint)wheel) } },
    };

    /// <summary>Press a combination like "ctrl+shift+esc": every key down in order, then up in reverse.</summary>
    public static string Keys(string combo, int repeat)
    {
        var codes = combo.Split('+').Select(Code).ToArray();
        for (int i = 0; i < Math.Max(1, repeat); i++)
        {
            Send(codes.Select(c => KeyEvent(c, up: false))
                .Concat(codes.Reverse().Select(c => KeyEvent(c, up: true)))
                .ToArray());
            Thread.Sleep(30);
        }
        return $"pressed {combo}";
    }

    /// <summary>Type text as Unicode key events: any character, whatever the keyboard layout.</summary>
    public static string Type(string text)
    {
        foreach (var ch in text)
        {
            Send(new[] { CharEvent(ch, up: false), CharEvent(ch, up: true) });
            Thread.Sleep(8);  // some apps drop characters that arrive faster
        }
        return $"typed {text.Length} chars";
    }

    /// <summary>Hold Alt down or let it go. While a key of ours is down, Windows counts us as the one the
    /// person is using, which lets a focus change through (see Uia.Front).</summary>
    public static void Alt(bool down) => Send(new[] { KeyEvent(VK_MENU, up: !down) });

    /// <summary>Move the cursor to a point and click there (left or right, once or twice).</summary>
    public static void Click(int x, int y, string button, bool twice)
    {
        SetCursorPos(x, y);
        Thread.Sleep(30);
        bool right = button == "right";
        uint down = right ? MOUSEEVENTF_RIGHTDOWN : MOUSEEVENTF_LEFTDOWN;
        uint up = right ? MOUSEEVENTF_RIGHTUP : MOUSEEVENTF_LEFTUP;
        for (int i = 0; i < (twice ? 2 : 1); i++)
        {
            Send(new[] { MouseEvent(down), MouseEvent(up) });
            Thread.Sleep(twice ? 40 : 10);  // inside the double-click time, but as two separate clicks
        }
    }

    /// <summary>Click a screen point and say what was done.</summary>
    public static string ClickAt(int x, int y, string button, bool twice)
    {
        Click(x, y, button, twice);
        return $"{(twice ? "double-" : "")}{button} click at {x},{y}";
    }

    /// <summary>Turn the mouse wheel five notches over a point, for things that only scroll that way.</summary>
    public static string Wheel(int x, int y, string direction)
    {
        if (direction is not ("up" or "down")) throw new ArgumentException("the wheel scrolls up or down");
        SetCursorPos(x, y);
        Thread.Sleep(20);
        for (int i = 0; i < 5; i++)
        {
            Send(new[] { MouseEvent(MOUSEEVENTF_WHEEL, direction == "up" ? WHEEL_DELTA : -WHEEL_DELTA) });
            Thread.Sleep(10);
        }
        return $"mouse-wheel {direction}";
    }

    /// <summary>Send events in one call; throws if Windows blocked them (a locked screen, or a window above
    /// our reach).</summary>
    static void Send(INPUT[] events)
    {
        if (SendInput((uint)events.Length, events, Marshal.SizeOf<INPUT>()) != events.Length)
            throw new InvalidOperationException($"SendInput was blocked (error {Marshal.GetLastWin32Error()})");
    }
}
