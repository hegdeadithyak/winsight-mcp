"""Setup helpers: `winsight --check` and `winsight --config <client>`.

--check   tells whether this Windows, Python and session can run winsight, and why not.
--config  prints the exact settings for an MCP client, with this install's real path
          filled in (no hand-editing of paths or JSON backslashes).
"""

from __future__ import annotations

import ctypes
import json
import os
import platform
import struct
import sys
from pathlib import Path


def server_exe() -> str:
    """The winsight.exe next to this Python (the venv's Scripts folder)."""
    scripts = Path(sys.executable).parent
    for cand in (scripts / "winsight.exe", scripts / "Scripts" / "winsight.exe"):
        if cand.exists():
            return str(cand)
    return str(scripts / "winsight.exe")


def _json(obj) -> str:
    """Pretty JSON for a config snippet."""
    return json.dumps(obj, indent=2)


def _clients(exe: str) -> dict[str, tuple[str, str]]:
    """client -> (where it goes, what to put there)."""
    fwd = exe.replace("\\", "/")
    std = _json({"mcpServers": {"winsight": {"command": exe, "args": []}}})
    return {
        "claude-code": (
            "Run in PowerShell:",
            f'claude mcp add --transport stdio --scope user winsight -- "{fwd}"',
        ),
        "claude-desktop": (
            r"%APPDATA%\Claude\claude_desktop_config.json (merge into mcpServers), "
            "then quit Claude Desktop from the tray and reopen it:",
            std,
        ),
        "codex": (
            r"Append to ~\.codex\config.toml (back it up first), then restart Codex:",
            f"[mcp_servers.winsight]\ncommand = '{exe}'\nstartup_timeout_sec = 30\n"
            "tool_timeout_sec = 900\n"
            "# lets Codex call winsight without asking each time; remove to approve calls yourself\n"
            'default_tools_approval_mode = "approve"',
        ),
        "cursor": (r"~\.cursor\mcp.json (all projects) or .cursor\mcp.json (one project):", std),
        "vscode": (
            r".vscode\mcp.json in the workspace (or run 'MCP: Add Server'):",
            _json({"servers": {"winsight": {"type": "stdio", "command": exe, "args": []}}}),
        ),
        "copilot-cli": (
            r"~\.copilot\mcp-config.json (GitHub Copilot CLI):",
            _json({"mcpServers": {"winsight": {"type": "stdio", "command": exe, "args": []}}}),
        ),
        "gemini": (
            "Run in PowerShell (writes ~\\.gemini\\settings.json), then 'gemini trust' in your folder:",
            f'gemini mcp add -s user winsight "{fwd}"',
        ),
        "grok": ("Run in PowerShell:", f'grok mcp add winsight -- "{fwd}"'),
        "cline": ("Cline: MCP Servers > Configure > Configure MCP Servers, merge into mcpServers:", std),
        "windsurf": (
            "Windsurf / Devin Desktop: its MCP config (Cascade > MCP > View raw config), "
            "merge into mcpServers:",
            std,
        ),
        "zed": (
            "Zed settings (zed: open settings file), merge into context_servers:",
            _json({"context_servers": {"winsight": {"command": exe, "args": []}}}),
        ),
        "continue": (
            r".continue\mcpServers\winsight.yaml in the workspace (agent mode only):",
            "name: winsight\nversion: 0.0.1\nschema: v1\nmcpServers:\n"
            f"  - name: winsight\n    type: stdio\n    command: '{exe}'\n",
        ),
        "lmstudio": ("LM Studio: Program > Install > Edit mcp.json, merge into mcpServers:", std),
        "json": ("Any client with an mcpServers JSON file:", std),
        "http": (
            "Clients that only speak HTTP: start this, then connect to http://127.0.0.1:8765/mcp",
            f'& "{exe}" --http 8765',
        ),
    }


def config(client: str | None) -> str:
    """The MCP config to paste into a client (Claude Desktop, Cursor, ...), and where it goes."""
    exe = server_exe()
    clients = _clients(exe)
    if not client or client not in clients:
        names = ", ".join(clients)
        head = f"unknown client {client!r}. " if client else ""
        return f"{head}Usage: winsight --config <client>\nClients: {names}"
    where, what = clients[client]
    return f"{where}\n\n{what}\n"


def _ok(flag: bool) -> str:
    """A check's status word."""
    return "ok  " if flag else "FAIL"


def check() -> tuple[str, bool]:
    """winsight --check: is everything winsight needs present and working?"""
    lines: list[str] = []
    good = True

    def row(flag: bool | None, what: str, detail: str = "") -> None:
        """Add one result line (ok, FAIL or warn); a FAIL makes the whole check fail."""
        nonlocal good
        mark = "warn" if flag is None else _ok(flag)
        if flag is False:
            good = False
        lines.append(f"[{mark}] {what}" + (f": {detail}" if detail else ""))

    win = sys.platform == "win32"
    if not win:
        row(False, "Windows", f"this is {sys.platform}; winsight needs Windows")
        return "\n".join(lines), False
    build = sys.getwindowsversion().build
    name = "Windows 11" if build >= 22000 else "Windows 10" if build >= 10240 else "Windows (older than 10)"
    row(True, "Windows", f"{name} ({platform.win32_edition() or 'unknown edition'}), {platform.machine()}")
    row(build >= 10240, "Windows 10 or newer", f"build {build}")
    if build < 15063:
        row(None, "Web landmarks", "need Windows 10 1703 (build 15063); everything else works")
    row(
        sys.version_info >= (3, 10),
        "Python 3.10+",
        f"{platform.python_version()} {struct.calcsize('P') * 8}-bit {platform.machine()}",
    )
    try:
        import importlib.metadata as md

        row(
            True,
            "Packages",
            f"mcp {md.version('mcp')}, uiautomation {md.version('uiautomation')}, "
            f"comtypes {md.version('comtypes')}",
        )
    except Exception as e:
        row(False, "Packages", str(e))
    try:
        elevated = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        elevated = False
    row(
        None if elevated else True,
        "Not elevated",
        "running as administrator: works, but don't run agents elevated" if elevated else "",
    )
    session = ctypes.c_ulong()
    ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session))
    row(
        session.value != 0,
        "Interactive session",
        f"session {session.value}"
        + (" (a service session has no desktop to read)" if session.value == 0 else ""),
    )
    try:
        from .engine import Engine

        out = Engine().list_windows()
        n = sum(1 for ln in out.splitlines() if ln.startswith("w"))
        row(n > 0, "UI Automation", f"{n} windows visible")
    except Exception as e:
        row(False, "UI Automation", f"{type(e).__name__}: {e}")
    try:
        from .watch import watcher

        row(
            watcher() is not None or None,
            "Change events (WinEvent hook)",
            "" if watcher() is not None else "off; waits will poll",
        )
    except Exception as e:
        row(None, "Change events", str(e))
    try:
        from .background import shadow_enabled

        if shadow_enabled():
            from .shadow import Shadow

            Shadow()
            row(True, "Shadow desktop", "can be created (WINSIGHT_SHADOW=0 turns it off)")
        else:
            row(None, "Shadow desktop", "turned off by WINSIGHT_SHADOW=0")
    except Exception as e:
        row(None, "Shadow desktop", f"unavailable ({e}); everything else works")
    row(Path(server_exe()).exists(), "Server command", server_exe())
    lines.append("")
    lines.append(
        "Next: winsight --config <client> prints the settings for your agent "
        "(claude-code, codex, cursor, vscode, gemini, ...)."
    )
    return "\n".join(lines), good
