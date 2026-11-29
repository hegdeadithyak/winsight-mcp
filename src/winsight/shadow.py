r"""Shadow desktop: peek at clones of the user's apps on a hidden Windows desktop.

Windows lets a session have several desktops; only one (the user's) is shown.
winsight creates a hidden one ("winsight-shadow"), launches a fresh copy of an
app there, opens its menus and dropdowns with UI Automation from a thread
attached to that desktop, records what they contain in the transition map
(under the same app name), then closes the copy. Nothing appears on the user's
screen, no input is sent, and focus never moves, so it can run while the user
works.

How each kind of app is cloned (decided per app, cached in
%LOCALAPPDATA%\winsight\shadow.json):

* Chromium browsers and Electron apps (VS Code, Slack, Discord, ...): with their
  own throwaway profile folder (--user-data-dir). Their single-instance lock is
  keyed by that folder, so the copy is a separate instance instead of a message to
  the user's running one, and it never reads or writes the user's real profile.
  Packaged (Store) Electron apps are treated the same way.
* File Explorer: a separate Explorer process (/separate) opened on "This PC", so
  it shows none of the user's folders and doesn't go through the user's shell.
* Classic desktop apps: only when the user allows them (winsight-peek --allow).

Never cloned:
* Store (UWP) apps (Calculator, Settings, ...): Windows draws their window in the
  system frame host on the user's desktop; it can't be started on another desktop.
* Other packaged apps (for example the new Notepad): their settings and restored
  session (unsaved tabs) live in one shared package folder, so a copy could
  overwrite the user's state.
* The apps agents run in (Claude, ChatGPT/Codex, Cursor), unless allowed.

A clone is a *new* instance: documents, tabs and sign-ins differ, but menus are the
same. An app that hasn't proven itself is tried only while the user is idle. If a
launch reaches the user's desktop instead (a new window, or the user's window
coming to the front), the clone's processes are ended, the stray window is closed
and the app is marked unclonable.
"""

from __future__ import annotations

import ctypes
import json
import os
import threading
import time
from ctypes import wintypes
from datetime import datetime, timedelta

from .engine import _pid_of, _top_windows, data_dir, process_path, user32
from .store import save_json

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
u32 = ctypes.WinDLL("user32", use_last_error=True)
u32.CreateDesktopW.restype = wintypes.HANDLE
u32.OpenDesktopW.restype = wintypes.HANDLE

DESKTOP = "winsight-shadow"
GENERIC_ALL = 0x10000000
WM_CLOSE = 0x0010
ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

CHROMIUM = {"chrome.exe", "msedge.exe", "brave.exe", "vivaldi.exe", "opera.exe"}
SHELL = {
    "applicationframehost.exe",
    "searchhost.exe",
    "shellexperiencehost.exe",
    "startmenuexperiencehost.exe",
    "windowsterminal.exe",
    "taskmgr.exe",
    "textinputhost.exe",
    "lockapp.exe",
    "systemsettings.exe",
    "python.exe",
    "pythonw.exe",
    "winsight.exe",
}
# Apps that host AI agents. A copy of one could disturb the agent's own session.
AGENT_HOSTS = {"claude.exe", "chatgpt.exe", "codex.exe", "cursor.exe", "windsurf.exe"}
# VS Code family: also keep their extensions apart (the user's extensions could run).
CODE_FAMILY = {"code.exe", "code - insiders.exe", "vscodium.exe"}
THIS_PC = "::{20D04FE0-3AEA-1069-A2D8-08002B30309D}"
RULES_VERSION = 2  # bump when classify() changes, so old rule-based verdicts are re-checked
IDLE_FOR_TRIAL = 120.0  # seconds without input before an unproven app is tried


class _SI(ctypes.Structure):
    _fields_ = (
        [
            ("cb", wintypes.DWORD),
            ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR),
        ]
        + [(n, wintypes.DWORD) for n in ("x", "y", "xs", "ys", "xc", "yc", "fill", "flags")]
        + [
            ("show", wintypes.WORD),
            ("cb2", wintypes.WORD),
            ("r2", ctypes.c_void_p),
            ("i", wintypes.HANDLE),
            ("o", wintypes.HANDLE),
            ("e", wintypes.HANDLE),
        ]
    )


class _PI(ctypes.Structure):
    _fields_ = [
        ("hp", wintypes.HANDLE),
        ("ht", wintypes.HANDLE),
        ("pid", wintypes.DWORD),
        ("tid", wintypes.DWORD),
    ]


def _is_electron(path: str) -> bool:
    """An Electron app keeps its code in resources/app.asar (or an unpacked resources/app),
    next to the executable or in a versioned subfolder (VS Code: <commit>/resources/app).
    CEF apps (Spotify) look similar but don't honour Electron's --user-data-dir."""
    d = os.path.dirname(path)
    if os.path.exists(os.path.join(d, "libcef.dll")):
        return False
    try:
        subdirs = [os.path.join(d, x) for x in os.listdir(d) if os.path.isdir(os.path.join(d, x))]
    except OSError:
        subdirs = []
    for base in [d] + subdirs[:20]:
        res = os.path.join(base, "resources")
        if os.path.exists(os.path.join(res, "app.asar")) or os.path.exists(
            os.path.join(res, "app", "package.json")
        ):
            return True
    return False


class _PE(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("pid", wintypes.DWORD),
        ("heap", ctypes.c_void_p),
        ("mod", wintypes.DWORD),
        ("threads", wintypes.DWORD),
        ("ppid", wintypes.DWORD),
        ("prio", ctypes.c_long),
        ("flags", wintypes.DWORD),
        ("exe", ctypes.c_wchar * 260),
    ]


kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE


def _processes() -> list[tuple[int, int]]:
    """(pid, parent pid) of every running process."""
    snap = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    out: list[tuple[int, int]] = []
    pe = _PE(dwSize=ctypes.sizeof(_PE))
    if kernel32.Process32FirstW(snap, ctypes.byref(pe)):
        while True:
            out.append((pe.pid, pe.ppid))
            if not kernel32.Process32NextW(snap, ctypes.byref(pe)):
                break
    kernel32.CloseHandle(snap)
    return out


def _all_pids() -> set[int]:
    """The ids of every running process."""
    return {pid for pid, _ in _processes()}


def _descendants(roots: set[int]) -> set[int]:
    """The given processes and every process they started, recursively."""
    children: dict[int, list[int]] = {}
    for pid, ppid in _processes():
        children.setdefault(ppid, []).append(pid)
    out: set[int] = set()
    todo = list(roots)
    while todo:
        pid = todo.pop()
        if pid in out:
            continue
        out.add(pid)
        todo += children.get(pid, [])
    return out


def _terminate(pids: set[int]) -> None:
    """End the given processes (only ones winsight started on the hidden desktop)."""
    for pid in pids:
        h = kernel32.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
        if h:
            kernel32.TerminateProcess(h, 0)
            kernel32.CloseHandle(h)


def _wait_built(hwnd: int, max_wait: float = 20.0) -> None:
    """Wait until a freshly launched window has built its UI: Electron apps show their
    window seconds before the workbench and menus exist. Done when the element count
    stops growing (and isn't tiny), or after max_wait."""
    from .engine import read_window

    t0 = time.time()
    prev, still = -1, 0
    while time.time() - t0 < max_wait:
        if not user32.IsWindow(hwnd):
            return  # replaced by another window; the caller looks again
        try:
            n = sum(1 for _ in read_window(hwnd, onscreen=False).walk())
        except Exception:
            n = 0
        still = still + 1 if n == prev and n >= 15 else 0
        if still >= 2:
            return
        prev = n
        time.sleep(0.7)


class Shadow:
    def __init__(self) -> None:
        """Open (or create) the hidden desktop and load what was learned on it before."""
        self.hdesk = u32.OpenDesktopW(DESKTOP, 0, False, GENERIC_ALL) or u32.CreateDesktopW(
            DESKTOP, None, None, 0, GENERIC_ALL, None
        )
        if not self.hdesk:
            raise OSError(ctypes.get_last_error(), "could not create the shadow desktop")
        self.state_path = data_dir() / "shadow.json"
        try:
            self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.state = {}
        self._launched: set[int] = set()
        if self.state.get("_rules") != RULES_VERSION:
            # Verdicts from older blanket rules are re-checked under the new ones; verdicts
            # from something actually observed (a leak, no window) are kept.
            observed = ("single-instance", "no window appeared")
            for k, v in self.state.items():
                if (
                    not k.startswith("_")
                    and isinstance(v, dict)
                    and v.get("cloneable") is False
                    and not str(v.get("reason", "")).startswith(observed)
                ):
                    v.pop("cloneable", None)
            self.state["_rules"] = RULES_VERSION
            self._save()

    def _save(self) -> None:
        """Save the shadow state through a temporary file."""
        save_json(self.state_path, self.state)

    # ----- what can be cloned -----------------------------------------------

    def classify(self, path: str) -> tuple[list[str] | None, str]:
        """Return (command line to launch a clone, reason). None means: don't clone."""
        name = os.path.basename(path).lower()
        low = path.lower()
        allowed = name in self.allowed()
        cached = self.state.get(low, {})
        if cached.get("cloneable") is False and not allowed:
            return None, cached.get("reason", "marked unclonable")
        if name in AGENT_HOSTS and not allowed:
            return None, (
                "an app AI agents run in: a copy could disturb the agent's session. "
                "Allow it with: winsight-peek --allow " + name
            )
        if name == "explorer.exe":
            return [path, f"/separate,{THIS_PC}"], "File Explorer in a separate process, opened on This PC"
        if name in SHELL:
            return None, "Windows shell/system component"
        profile = data_dir() / "shadow-profiles" / name.replace(".exe", "").replace(" ", "-")
        if name in CHROMIUM:
            return [
                path,
                f"--user-data-dir={profile}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-sync",
                "--new-window",
                "about:blank",
            ], "Chromium with a throwaway profile"
        packaged = "\\windowsapps\\" in low
        if _is_electron(path):
            argv = [path, f"--user-data-dir={profile / 'data'}"]
            if name in CODE_FAMILY:
                argv += [
                    f"--extensions-dir={profile / 'ext'}",
                    "--new-window",
                    "--skip-welcome",
                    "--disable-workspace-trust",
                ]
            kind = "packaged Electron app" if packaged else "Electron app"
            return argv, f"{kind} with a throwaway profile"
        if packaged:
            return None, (
                "packaged app: its settings and restored session live in one shared package "
                "folder, so a copy could overwrite the user's state"
            )
        if allowed:
            return [path], "allowed by the user"
        return None, (
            "not cloned by default: a second launch may surface the user's window or have "
            "side effects. Allow it with: winsight-peek --allow " + name
        )

    def allowed(self) -> set[str]:
        """Apps the person allowed to be cloned onto the hidden desktop."""
        env = {x.strip().lower() for x in os.environ.get("WINSIGHT_SHADOW_ALLOW", "").split(",") if x.strip()}
        return env | {x.lower() for x in self.state.get("_allow", [])}

    def allow(self, name: str) -> str:
        """Allow an app to be cloned onto the hidden desktop (and let it be tried again)."""
        name = os.path.basename(name).lower()
        if not name.endswith(".exe"):
            name += ".exe"
        allow = set(self.state.get("_allow", [])) | {name}
        self.state["_allow"] = sorted(allow)
        for k, v in list(self.state.items()):  # let it be tried again
            if not k.startswith("_") and os.path.basename(k) == name and isinstance(v, dict):
                v.pop("cloneable", None)
        self._save()
        return f"{name} will be cloned onto the shadow desktop (tried once; skipped again if it misbehaves)"

    def windows(self) -> list[int]:
        """The visible windows on the hidden desktop."""
        found: list[int] = []

        def cb(h, _):
            """EnumDesktopWindows callback: keep visible windows."""
            if u32.IsWindowVisible(h):
                found.append(h)
            return True

        u32.EnumDesktopWindows(self.hdesk, ENUMPROC(cb), 0)
        return found

    def launch(self, argv: list[str]) -> int:
        # Every process that exists now is the user's (or the system's): nothing in it may
        # ever be ended by close_all, whatever window it turns out to own.
        """Start a program on the hidden desktop; remembers every process that existed before it."""
        self._preexisting = getattr(self, "_preexisting", set()) | _all_pids()
        cmd = " ".join(f'"{a}"' if " " in a else a for a in argv)
        si = _SI(cb=ctypes.sizeof(_SI), lpDesktop=DESKTOP)
        pi = _PI()
        if not kernel32.CreateProcessW(
            None,
            ctypes.create_unicode_buffer(cmd),
            None,
            None,
            False,
            0,
            None,
            None,
            ctypes.byref(si),
            ctypes.byref(pi),
        ):
            raise OSError(ctypes.get_last_error(), f"could not launch {argv[0]}")
        kernel32.CloseHandle(pi.hp)
        kernel32.CloseHandle(pi.ht)
        self._launched.add(pi.pid)
        return pi.pid

    def close_all(self) -> None:
        """Close every window on the shadow desktop, then end the processes behind them.

        Only processes created after a launch are ever ended. Some apps hand the launch to
        a process the system starts (Explorer's /separate goes through COM), so the
        processes that own shadow windows are collected too, but a process that existed
        before winsight launched anything (the user's shell, the user's apps) is never
        ended, even if it owns a window here."""
        keep = getattr(self, "_preexisting", set())
        owners = {_pid_of(h) for h in self.windows()}
        for h in self.windows():
            u32.PostMessageW(h, WM_CLOSE, 0, 0)
        deadline = time.time() + 4
        while self.windows() and time.time() < deadline:
            time.sleep(0.2)
        owners |= {_pid_of(h) for h in self.windows()}
        roots = (self._launched | owners) - keep  # never start from one of the user's processes
        _terminate(_descendants(roots) - keep - {0})
        self._launched.clear()
        self._preexisting = set()

    # ----- one app ------------------------------------------------------------

    def due(self, path: str, stale_days: float) -> bool:
        """Is it time to explore this app again (not explored within stale_days)?"""
        last = self.state.get(path.lower(), {}).get("explored", "")
        return last < (datetime.now() - timedelta(days=stale_days)).isoformat(timespec="seconds")

    def explore_app(self, path: str, per_window: int, log, idle: float | None = None) -> int:
        """idle: seconds since the user's last input. An app that hasn't proven it stays
        on the shadow desktop is only tried when this is at least IDLE_FOR_TRIAL."""
        argv, reason = self.classify(path)
        key = path.lower()
        name = os.path.basename(path)
        proven = self.state.get(key, {}).get("cloneable") is True
        if argv is not None and not proven and idle is not None and idle < IDLE_FOR_TRIAL:
            log(f"  {name}: not tried yet ({reason}); waiting until the user is idle")
            return 0
        if argv is None:
            self.state.setdefault(key, {}).update(cloneable=False, reason=reason)
            self._save()
            log(f"  {name}: skipped ({reason})")
            return 0
        user_before = set(_top_windows())
        shadow_before = set(self.windows())
        fg_before = user32.GetForegroundWindow()
        try:
            pid = self.launch(argv)
        except OSError as e:
            self.state.setdefault(key, {}).update(cloneable=False, reason=str(e))
            self._save()
            log(f"  {name}: {e}")
            return 0
        new_shadow: list[int] = []
        deadline = time.time() + 10
        while time.time() < deadline:
            time.sleep(0.25)
            new_shadow = [
                h for h in self.windows() if h not in shadow_before and user32.GetWindowTextLengthW(h)
            ]
            stray = [
                h for h in _top_windows() if h not in user_before and process_path(_pid_of(h)).lower() == key
            ]
            fg = user32.GetForegroundWindow()
            raised = bool(fg) and fg != fg_before and process_path(_pid_of(fg)).lower() == key
            if stray or raised:  # our launch reached the user's desktop
                _terminate(_descendants({pid}) - getattr(self, "_preexisting", set()))
                self._launched.discard(pid)
                for h in stray:
                    if user32.IsWindow(h):
                        user32.PostMessageW(h, WM_CLOSE, 0, 0)
                what = "opened a window" if stray else "brought the user's window to the front"
                self.state.setdefault(key, {}).update(
                    cloneable=False, reason=f"single-instance: a second launch {what} on the user's desktop"
                )
                self._save()
                log(
                    f"  {name}: a launch reached the user's desktop ({what}); "
                    "ended it and marked it unclonable"
                )
                return 0
            if new_shadow:
                time.sleep(1.0)  # let it finish building its UI
                break
        if not new_shadow:
            self.close_all()
            self.state.setdefault(key, {}).update(
                cloneable=False, reason="no window appeared on the shadow desktop"
            )
            self._save()
            log(f"  {name}: no window appeared on the shadow desktop; marked unclonable")
            return 0

        result: dict = {}

        def worker():
            # This thread lives on the shadow desktop; UI Automation must be created here.
            """The exploring thread: attach to the hidden desktop and create UI Automation there."""
            u32.SetThreadDesktop(self.hdesk)
            import comtypes

            comtypes.CoInitializeEx()
            from uiautomation import uiautomation as _ua

            _ua._AutomationClient._instance = None
            from .engine import Engine
            from .learn import Explorer, Learner

            eng = Engine()
            learner = Learner()
            eng.learner = learner
            ex = Explorer(eng, learner, shadow=True)
            outs = []
            for h in new_shadow[:2]:
                _wait_built(h)
            # Some apps replace their first window (a splash or loading shell) with the real
            # one, so take the windows that exist now.
            live = [h for h in self.windows() if h not in shadow_before and user32.GetWindowTextLengthW(h)]
            for h in (live or new_shadow)[:2]:
                _wait_built(h)
                try:
                    outs.append(ex.explore(eng.reg.wid(h), per_window, refresh=True))
                except Exception as e:  # report, never crash the job
                    outs.append(f"error: {e}")
            result["out"] = "\n".join(outs)

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        t.join(90)
        self.close_all()
        out = result.get("out", "timed out")
        n = sum(
            1 for line in out.splitlines() if line.startswith("peek ") and "Expand did nothing" not in line
        )
        if not n:
            log("    " + "\n    ".join(out.splitlines()[:4]))
        self.state.setdefault(key, {}).update(
            cloneable=True, reason=reason, explored=datetime.now().isoformat(timespec="seconds"), peeks=n
        )
        self._save()
        log(f"  {name}: {n} menus peeked on the shadow desktop ({reason})")
        return n
