"""Client for winsight-core, the native (C#) half of winsight.

Windows keeps a normal process away from windows of higher integrity: an app run as administrator (Task
Manager, an installer, regedit) reads as an empty tree and drops our keys and clicks. winsight-core is a
small signed program with uiAccess, which Windows lets reach those windows. It never runs as admin.

The engine sends it the windows it can't reach itself (``routes``); everything above reading and acting
(ids, flows, learning) is unchanged. ``WINSIGHT_CORE``: ``auto`` (default: only windows we can't reach,
and only through a uiAccess core), ``always`` (every window, used to compare the two), ``off``.

Security: the pipe accepts only this user's account, the core serves exactly one client (the process id
it was started for) and applies winsight's deny list itself. See native/core/README.md.
"""

from __future__ import annotations

import ctypes
import io
import json
import os
import secrets
import threading
import time
from ctypes import wintypes
from pathlib import Path

from . import execution

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
advapi32 = ctypes.windll.advapi32
shell32 = ctypes.windll.shell32
# These two return pointers into a SID; without the right return types ctypes would cut them to ints.
advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)


class CoreError(Exception):
    """winsight-core is unavailable, or reported that a request failed."""


class CoreGone(CoreError):
    """The core process went away (its pipe broke): the next call starts a new one."""


def setting() -> str:
    """The WINSIGHT_CORE setting: auto (default), always or off."""
    v = os.environ.get("WINSIGHT_CORE", "auto").strip().lower()
    return v if v in ("auto", "always", "off") else "auto"


def _exe() -> Path | None:
    """Where winsight-core is: WINSIGHT_CORE_EXE, the signed Program Files install, or the dev build."""
    env = os.environ.get("WINSIGHT_CORE_EXE")
    candidates = [Path(env)] if env else []
    pf = os.environ.get("PROGRAMFILES", r"C:\Program Files")  # Windows env names ignore case
    candidates.append(Path(pf) / "winsight-core" / "winsight-core.exe")  # the signed uiAccess install
    repo = Path(__file__).resolve().parents[2]
    candidates.append(repo / "native" / "core" / "out-dev" / "winsight-core.exe")  # dev build, no uiAccess
    return next((p for p in candidates if p.is_file()), None)


# ----- integrity levels: which windows we cannot reach ourselves -----------------------------------------

_TOKEN_QUERY = 0x8
_TOKEN_INTEGRITY_LEVEL = 25  # TOKEN_INFORMATION_CLASS: TokenIntegrityLevel
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000  # allowed even on admin processes
_LEVEL_TTL = 60.0  # seconds; process ids are reused, so a cached answer must not live forever


def _integrity(token) -> int:
    """The integrity level of a process token: 0x2000 medium (normal apps), 0x3000 high (run as admin),
    0x4000 system. -1 if it can't be read."""
    # First call: ask how big the answer is. Second call: fetch it.
    size = wintypes.DWORD()
    advapi32.GetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, None, 0, ctypes.byref(size))
    buf = ctypes.create_string_buffer(size.value)
    if not advapi32.GetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, buf, size, ctypes.byref(size)):
        return -1
    # The answer is a TOKEN_MANDATORY_LABEL, whose first field points to a SID like S-1-16-12288.
    # The level is that SID's last sub-authority (12288 = 0x3000 = high).
    sid = ctypes.c_void_p(ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0])
    last = advapi32.GetSidSubAuthorityCount(sid)[0] - 1
    return advapi32.GetSidSubAuthority(sid, last)[0]


def _my_integrity() -> int:
    """This process's own integrity level."""
    token = wintypes.HANDLE()
    advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token))
    try:
        return _integrity(token)
    finally:
        kernel32.CloseHandle(token)


_MINE: int | None = None
_levels: dict[int, tuple[bool, float]] = {}  # pid -> (above us?, when it was checked)


def _above_me(pid: int) -> bool:
    """Does this process run at a higher integrity level than ours? Windows then blocks our UI Automation
    reads and our input to its windows (User Interface Privilege Isolation)."""
    global _MINE
    cached = _levels.get(pid)
    if cached is not None and time.monotonic() - cached[1] < _LEVEL_TTL:
        return cached[0]
    if _MINE is None:
        _MINE = _my_integrity()
    above = False
    process = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if process:
        token = wintypes.HANDLE()
        try:
            if advapi32.OpenProcessToken(process, _TOKEN_QUERY, ctypes.byref(token)):
                above = _integrity(token) > _MINE
                kernel32.CloseHandle(token)
            else:
                above = True  # an admin process's token is closed to us: that itself says it is above us
        finally:
            kernel32.CloseHandle(process)
    _levels[pid] = (above, time.monotonic())
    return above


def _pid_of(hwnd: int) -> int:
    """The id of the process that owns a window."""
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


# ----- the client --------------------------------------------------------------------------------------


class Client:
    """One running winsight-core and the pipe to it. Requests are serialised: one at a time."""

    def __init__(self, deny: set[str]) -> None:
        """Start winsight-core for this process and connect to its pipe (it only talks to us)."""
        exe = _exe()
        if exe is None:
            raise CoreError("winsight-core is not installed")
        # A random pipe name, so no other program can guess it and set up a fake pipe first.
        name = f"winsight-core-{os.getpid()}-{secrets.token_hex(8)}"
        args = f"--pipe {name} --client-pid {os.getpid()}"
        if deny:
            args += f' --deny "{",".join(sorted(deny))}"'
        # ShellExecute, not CreateProcess: Windows grants uiAccess only to programs started this way.
        # A return value of 32 or less is an error code.
        result = shell32.ShellExecuteW(None, "open", str(exe), args, None, 0)  # 0 = SW_HIDE
        if result <= 32:
            raise CoreError(f"could not start winsight-core (error {result})")
        self._raw = self._connect(rf"\\.\pipe\{name}", timeout=10.0)
        self._in = io.BufferedReader(self._raw, 1 << 16)
        self._lock = threading.Lock()
        self._n = 0
        self.exe = exe
        self.info = self.call("ping")  # uiaccess, elevated, pid

    @staticmethod
    def _connect(path: str, timeout: float):
        """Open the core's pipe, waiting for the core to create it."""
        deadline = time.time() + timeout
        while True:
            try:
                # The pipe stays open for the client's whole life (closed in close()).
                return open(path, "r+b", buffering=0)  # noqa: SIM115
            except OSError:
                if time.time() > deadline:
                    raise CoreError("winsight-core did not open its pipe") from None
                time.sleep(0.03)

    def call(self, op: str, **args) -> dict:
        """Send one request and wait for its reply; raises CoreError if the core reports a failure."""
        with self._lock:
            execution.check()  # client startup / another pipe request may have consumed the deadline
            self._n += 1
            msg = dict(args, op=op, id=self._n)
            try:
                self._raw.write((json.dumps(msg) + "\n").encode("utf-8"))
                line = self._in.readline()
            except OSError as e:
                raise CoreGone(f"winsight-core went away ({e})") from e
            if not line:  # end of stream: the core exited
                raise CoreGone("winsight-core went away")
        reply = json.loads(line)
        if not reply.get("ok"):
            raise CoreError(reply.get("error", "core error"))
        return reply

    def close(self) -> None:
        """Close the pipe; the core exits when its client goes away."""
        try:
            self._raw.close()
        except OSError:
            pass


_client: Client | None = None
_failed_at = 0.0  # when starting the core last failed: don't retry on every call
_lock = threading.Lock()
deny: set[str] = set()  # set by the engine from its policy


def client() -> Client | None:
    """The running core, started on first use. None when it is off or can't start (retried after 60 s)."""
    global _client, _failed_at
    if setting() == "off":
        return None
    with _lock:
        if _client is not None:
            return _client
        if time.time() - _failed_at < 60:
            return None
        try:
            _client = Client(deny)
        except (CoreError, OSError, ValueError):
            _failed_at = time.time()
            return None
        return _client


def reset() -> None:
    """Forget the running core (it went away); the next call starts a new one."""
    global _client
    with _lock:
        if _client is not None:
            _client.close()
        _client = None


def routes(hwnd: int) -> bool:
    """Should this window be read and driven through the core? In auto mode: only windows we can't reach
    ourselves, and only when the core really has uiAccess (a dev build can't reach them either)."""
    s = setting()
    if s == "off" or not hwnd:
        return False
    if s == "always":
        return client() is not None
    if not _above_me(_pid_of(hwnd)):
        return False
    c = client()
    return c is not None and bool(c.info.get("uiaccess"))


def call(op: str, **args) -> dict:
    """One request to the core, started on first use; a dead core is dropped so the next call restarts it."""
    execution.check()
    c = client()
    if c is None:
        raise CoreError("winsight-core is not available")
    try:
        return c.call(op, **args)
    except CoreGone:
        reset()
        raise


# ----- elements that live in the core -------------------------------------------------------------------


class CoreEl:
    """Stands in for a UIA element that the core holds. ``h`` is the core's handle for it."""

    __slots__ = ("h", "hwnd")

    def __init__(self, h: int, hwnd: int) -> None:
        """h: the core's handle for the element; hwnd: the window it was read from."""
        self.h = h
        self.hwnd = hwnd

    def __repr__(self) -> str:
        """Show the handle, for debugging."""
        return f"CoreEl({self.h})"


class _Rect:
    def __init__(self, r) -> None:
        """Edges of a rectangle: left, top, right, bottom."""
        self.left, self.top, self.right, self.bottom = r

    def width(self) -> int:
        """Width in pixels."""
        return self.right - self.left

    def height(self) -> int:
        """Height in pixels."""
        return self.bottom - self.top

    def xcenter(self) -> int:
        """The horizontal middle."""
        return (self.left + self.right) // 2

    def ycenter(self) -> int:
        """The vertical middle."""
        return (self.top + self.bottom) // 2


class _Pattern:
    """The pattern calls the engine makes, forwarded to the core."""

    def __init__(self, ctl: CoreControl) -> None:
        """Pattern calls on one element, made through the core."""
        self._c = ctl

    def _act(self, action: str, value: str | None = None) -> str:
        """Ask the core to do one action on the element; returns how it was done."""
        return call("act", h=self._c.el.h, action=action, value=value)["how"]

    def Invoke(self, waitTime=0):  # noqa: N802 - the uiautomation names the engine calls
        """Press the element (a button, a menu item)."""
        self._act("invoke")

    def Toggle(self, waitTime=0):  # noqa: N802
        """Flip a checkbox or toggle button."""
        self._act("toggle")

    def Select(self, waitTime=0):  # noqa: N802
        """Select a list item, tab or radio button."""
        self._act("select")

    def Expand(self, waitTime=0):  # noqa: N802
        """Open a menu, tree node or drop-down."""
        self._act("expand")

    def Collapse(self, waitTime=0):  # noqa: N802
        """Close a menu, tree node or drop-down."""
        self._act("collapse")

    def SetValue(self, value, waitTime=0):  # noqa: N802
        """Replace the text of an input."""
        self._act("set_value", value)

    def ScrollIntoView(self, waitTime=0):  # noqa: N802
        """Scroll the element's container until the element is on screen."""
        self._act("scroll_into_view")

    def Scroll(self, horizontal, vertical, waitTime=0):  # noqa: N802
        """Scroll one page; the amounts are UIA ScrollAmount values (0 = back, 3 = forward)."""
        d = {0: "left", 3: "right"}.get(horizontal) or {0: "up", 3: "down"}.get(vertical, "down")
        self._act("scroll", d)

    @property
    def ExpandCollapseState(self):  # noqa: N802
        """0 collapsed, 1 expanded, 2 partly, 3 leaf (read fresh from the core)."""
        return self._c._fresh().get("exp")

    @property
    def Value(self):  # noqa: N802
        """The element's current value (read fresh from the core)."""
        return self._c._fresh().get("val")

    @property
    def IsReadOnly(self):  # noqa: N802
        """Can the value be changed?"""
        return bool(self._c._fresh().get("ro"))

    @property
    def DocumentRange(self):  # noqa: N802
        """The whole text of the element (GetText reads it)."""
        return self

    def GetText(self, max_chars: int):  # noqa: N802
        """Up to max_chars of the element's text."""
        return self._act("text", str(max_chars))


_PATTERN_TAGS = {
    10000: "invoke",
    10015: "toggle",
    10010: "select",
    10005: "expand",
    10002: "value",
    10004: "scroll",
    10014: "text",
    10017: "scrollitem",
}


class CoreControl:
    """What the engine does with ``auto.Control`` objects, for an element in the core."""

    def __init__(self, el: CoreEl) -> None:
        """A control-like object for an element the core holds."""
        self.el = el
        self.Element = el

    def _fresh(self) -> dict:
        """The element's current properties from the core; raises if it no longer exists."""
        n = call("refresh", h=self.el.h).get("node")
        if n is None:
            raise CoreError("that element no longer exists")
        return n

    def GetPattern(self, pattern_id: int):  # noqa: N802
        """A pattern object if the element supports that pattern, else None (like uiautomation)."""
        tag = _PATTERN_TAGS.get(pattern_id)
        if tag is None:
            return None
        if tag == "scroll":  # the core looks for a scrollable ancestor itself
            return _Pattern(self)
        return _Pattern(self) if tag in self._fresh().get("pats", []) else None

    def GetParentControl(self):  # noqa: N802
        """Not tracked for core elements: the core walks up to parents itself where needed."""
        return None

    def SetFocus(self):  # noqa: N802
        """Give the element keyboard focus."""
        call("act", h=self.el.h, action="focus")

    @property
    def BoundingRectangle(self):  # noqa: N802
        """Where the element is on screen now."""
        return _Rect(self._fresh()["rect"])

    @property
    def IsOffscreen(self):  # noqa: N802
        """Is the element scrolled or hidden out of view?"""
        return bool(self._fresh().get("off"))

    @property
    def FrameworkId(self):  # noqa: N802
        """The UI framework that draws it ('Chrome' means web content)."""
        return self._fresh().get("fw", "")

    @property
    def HasKeyboardFocus(self):  # noqa: N802
        """Does this element have keyboard focus right now (read fresh from the core)?"""
        return bool(self._fresh().get("foc"))


def read(hwnd: int, onscreen: bool) -> dict:
    """A window's element tree from the core."""
    return call("read", hwnd=hwnd, onscreen=onscreen)["tree"]


def read_el(el: CoreEl, onscreen: bool) -> dict:
    """The subtree under an element the core handed out."""
    return call("read", h=el.h, onscreen=onscreen)["tree"]


def refresh(el: CoreEl) -> dict | None:
    """An element's current properties, or None if it is gone."""
    try:
        return call("refresh", h=el.h).get("node")
    except CoreError:
        return None


def window(hwnd: int, action: str) -> None:
    """Minimize, maximize, restore or close a window (our own WM_CLOSE to an admin window is dropped)."""
    call("window", hwnd=hwnd, action=action)


def post_key(hwnd: int, vk: int) -> None:
    """Post a key press straight to a window's message queue (no SendInput)."""
    call("post_key", hwnd=hwnd, vk=vk)


def wheel(hwnd: int, x: int, y: int, direction: str) -> None:
    """Turn the mouse wheel over a point, five notches."""
    call("wheel", hwnd=hwnd, x=x, y=y, direction=direction)


def at_point(x: int, y: int) -> dict | None:
    """The element under a screen point: role, name, pw, siblings (names), pid. None for denied apps."""
    return call("at_point", x=x, y=y).get("node")


def focused() -> dict | None:
    """The element that has keyboard focus, described the same way as at_point."""
    return call("focused").get("node")


def front(hwnd: int) -> None:
    """Bring a window forward. A uiAccess process may do that for admin windows; we may not."""
    call("front", hwnd=hwnd)


def keys(hwnd: int, combo: str, repeat: int = 1) -> None:
    """Press a key combination ('ctrl+f', 'enter') in a window, repeat times."""
    call("keys", hwnd=hwnd, keys=combo, repeat=repeat)


def type_text(hwnd: int, text: str) -> None:
    """Type text into a window's focused element."""
    call("type", hwnd=hwnd, text=text)


def click(hwnd: int, x: int, y: int, button: str = "left", double: bool = False) -> None:
    """Click a screen point in a window."""
    call("click_at", hwnd=hwnd, x=x, y=y, button=button, double=double)
