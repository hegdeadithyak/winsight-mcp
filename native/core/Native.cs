// Win32 functions and constants the core uses, in one place with readable names.
using System.Runtime.InteropServices;

namespace Winsight.Core;

static class Native
{
    // ----- windows ------------------------------------------------------------------------------------
    [DllImport("user32.dll")] public static extern bool IsWindow(nint hwnd);
    [DllImport("user32.dll")] public static extern bool IsIconic(nint hwnd);
    [DllImport("user32.dll")] public static extern bool ShowWindow(nint hwnd, int cmd);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(nint hwnd);
    [DllImport("user32.dll")] public static extern nint GetForegroundWindow();
    [DllImport("user32.dll")] public static extern nint GetAncestor(nint hwnd, uint flags);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(nint hwnd, out uint pid);
    [DllImport("user32.dll")] public static extern bool PostMessageW(nint hwnd, uint msg, nint wParam, nint lParam);

    public const uint GA_ROOT = 2;  // GetAncestor: the top-level window
    public const int SW_MAXIMIZE = 3, SW_MINIMIZE = 6, SW_RESTORE = 9;
    public const uint WM_CLOSE = 0x0010, WM_KEYDOWN = 0x0100, WM_KEYUP = 0x0101;

    /// <summary>The top-level window a window belongs to (itself if it is one).</summary>
    public static nint TopLevel(nint hwnd)
    {
        var top = GetAncestor(hwnd, GA_ROOT);
        return top != 0 ? top : hwnd;
    }

    /// <summary>The id of the process that owns a window.</summary>
    public static int ProcessOf(nint hwnd)
    {
        GetWindowThreadProcessId(hwnd, out var pid);
        return (int)pid;
    }

    // ----- the pipe and this process's token -----------------------------------------------------------
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool GetNamedPipeClientProcessId(nint pipe, out uint clientPid);

    [DllImport("kernel32.dll")] static extern nint GetCurrentProcess();
    [DllImport("kernel32.dll")] static extern bool CloseHandle(nint handle);
    [DllImport("advapi32.dll")] static extern bool OpenProcessToken(nint process, uint access, out nint token);
    [DllImport("advapi32.dll")]
    static extern bool GetTokenInformation(nint token, int infoClass, out int value, int length, out int returned);

    const uint TOKEN_QUERY = 0x8;
    public const int TokenElevation = 20, TokenUIAccess = 26;

    /// <summary>A yes/no fact about this process's token: TokenElevation (running as admin?) or
    /// TokenUIAccess (did Windows grant uiAccess?).</summary>
    public static bool TokenFlag(int infoClass)
    {
        if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, out var token)) return false;
        try { return GetTokenInformation(token, infoClass, out var value, sizeof(int), out _) && value != 0; }
        finally { CloseHandle(token); }
    }
}
