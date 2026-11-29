// winsight-core: serves one client (the winsight process that started it) over a named pipe, one JSON
// request per line and one JSON reply per line. README.md describes the protocol and the security model.
//
//   winsight-core.exe --pipe <name> --client-pid <pid> [--deny a.exe,b.exe]
using System.Diagnostics;
using System.IO;
using System.IO.Pipes;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using System.Text.Json.Nodes;

namespace Winsight.Core;

static class Program
{
    // Exit codes, for whoever starts the core by hand.
    const int BadArguments = 2, NoClient = 3, WrongClient = 4, ClientGone = 5;

    /// <summary>Open the pipe, wait for the one client allowed to connect, then answer its requests until
    /// it disconnects.</summary>
    [MTAThread]  // UIA objects are used from more than one thread (the bounded Invoke runs on its own)
    static int Main(string[] args)
    {
        var pipeName = Arg(args, "--pipe");
        if (pipeName is null || !int.TryParse(Arg(args, "--client-pid"), out var clientPid)) return BadArguments;
        var deny = (Arg(args, "--deny") ?? "")
            .Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries)
            .Select(s => s.ToLowerInvariant())
            .ToHashSet();

        // Only this user's account may open the pipe at all, and only one connection is ever accepted.
        var security = new PipeSecurity();
        security.AddAccessRule(new PipeAccessRule(WindowsIdentity.GetCurrent().User!,
            PipeAccessRights.ReadWrite | PipeAccessRights.CreateNewInstance, AccessControlType.Allow));
        using var pipe = NamedPipeServerStreamAcl.Create(pipeName, PipeDirection.InOut, maxNumberOfServerInstances: 1,
            PipeTransmissionMode.Byte, PipeOptions.None, inBufferSize: 1 << 16, outBufferSize: 1 << 16, security);

        if (!pipe.WaitForConnectionAsync().Wait(TimeSpan.FromSeconds(30))) return NoClient;
        // The connection must come from the process that started us: anyone else is refused without a word.
        if (!Native.GetNamedPipeClientProcessId(pipe.SafePipeHandle.DangerousGetHandle(), out var pid)
            || pid != clientPid)
            return WrongClient;
        if (!ProcessExists(clientPid)) return ClientGone;

        var uia = new Uia(deny);
        var utf8 = new UTF8Encoding(encoderShouldEmitUTF8Identifier: false);
        using var reader = new StreamReader(pipe, utf8);
        using var writer = new StreamWriter(pipe, utf8) { AutoFlush = true, NewLine = "\n" };
        string? line;
        while ((line = reader.ReadLine()) is not null)  // null: the client closed the pipe
            writer.WriteLine(Answer(uia, line).ToJsonString());
        return 0;
    }

    /// <summary>The value after a command-line flag, or null if the flag is missing.</summary>
    static string? Arg(string[] args, string name)
    {
        int i = Array.IndexOf(args, name);
        return i >= 0 && i + 1 < args.Length ? args[i + 1] : null;
    }

    /// <summary>Is a process with this id running?</summary>
    static bool ProcessExists(int pid)
    {
        try { using var _ = Process.GetProcessById(pid); return true; }
        catch (ArgumentException) { return false; }
    }

    /// <summary>The reply to one request line: its result, or ok=false with the error. The request's id is
    /// echoed back so the client can pair them up.</summary>
    static JsonObject Answer(Uia uia, string line)
    {
        JsonObject reply;
        JsonNode? id = null;
        try
        {
            var request = JsonNode.Parse(line)!.AsObject();
            id = request["id"]?.DeepClone();
            reply = Dispatch(uia, request);
            reply["ok"] = true;
        }
        catch (Exception e)
        {
            reply = new JsonObject { ["ok"] = false, ["error"] = $"{e.GetType().Name}: {e.Message}" };
        }
        if (id is not null) reply["id"] = id;
        return reply;
    }

    /// <summary>Run one request. Input ops (keys, type, clicks, wheel) bring their window to the front first:
    /// input goes to whichever window is in front.</summary>
    static JsonObject Dispatch(Uia uia, JsonObject r)
    {
        nint Hwnd() => (nint)(long)r["hwnd"]!;
        int H() => (int)r["h"]!;
        int Int(string key) => (int)r[key]!;
        string Str(string key) => (string)r[key]!;
        nint Front() => uia.Front(Hwnd());
        // Input: bring the window forward, then send the input, and report how it went.
        JsonObject InputTo(Func<string> send)
        {
            Front();
            return new() { ["how"] = send() };
        }

        return (string?)r["op"] switch
        {
            "ping" => new()
            {
                ["uiaccess"] = Native.TokenFlag(Native.TokenUIAccess),
                ["elevated"] = Native.TokenFlag(Native.TokenElevation),
                ["pid"] = Environment.ProcessId,
            },
            // A window by its handle, or the subtree under an element read before (h).
            "read" => new()
            {
                ["tree"] = r["h"] is not null
                    ? uia.ReadElement(H(), (bool?)r["onscreen"] ?? false)
                    : uia.Read(Hwnd(), (bool?)r["onscreen"] ?? true),
            },
            "refresh" => new() { ["node"] = uia.Refresh(H()) },
            "act" => new() { ["how"] = uia.Act(H(), Str("action"), (string?)r["value"]) },
            "at_point" => new() { ["node"] = uia.AtPoint(Int("x"), Int("y")) },
            "focused" => new() { ["node"] = uia.Focused() },
            "front" => new() { ["top"] = (long)Front() },
            "window" => new() { ["how"] = uia.Window(Hwnd(), Str("action")) },
            "post_key" => new() { ["how"] = uia.PostKey(Hwnd(), Int("vk")) },
            "keys" => InputTo(() => Input.Keys(Str("keys"), (int?)r["repeat"] ?? 1)),
            "type" => InputTo(() => Input.Type(Str("text"))),
            "click_at" => InputTo(() => Input.ClickAt(Int("x"), Int("y"),
                (string?)r["button"] ?? "left", (bool?)r["double"] ?? false)),
            "wheel" => InputTo(() => Input.Wheel(Int("x"), Int("y"), Str("direction"))),
            "forget" => new() { ["kept"] = uia.Forget() },
            var op => throw new InvalidOperationException($"unknown op {op}"),
        };
    }
}
