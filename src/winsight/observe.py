"""Learn by watching: the person's own clicks and keys teach the screen graph and the learned map.

Only with consent (WINSIGHT_WATCH=1; Friday asks at install and can turn it off). What is recorded is
the *structure* of what the person did, never content:

    recorded   which control was clicked (role + name, e.g. button "Attach"), the screen before and the
               screen or window after; "typed into edit 'Search'" (that typing happened, not what);
               Enter, Escape and shortcuts with Ctrl/Alt (ctrl+c)
    never      the characters typed; anything in a password field; password managers and other apps on
               winsight's deny list (WINSIGHT_DENY); simulated input (Friday's, winsight's, any tool's:
               injected events are skipped); the names of list rows (chats, files, mails): a click on one
               is stored as "a row"

Everything stays on this PC (%LOCALAPPDATA%\\winsight\\screens.json and transitions.json).

How: low-level mouse and keyboard hooks on their own thread only note *where* and *when* (they must
return within milliseconds). A worker thread then asks UI Automation what control is there, which
window it belongs to, and, a moment later, what the window shows now.
"""

from __future__ import annotations

import ctypes
import logging
import os
import queue
import threading
import time
from ctypes import wintypes

log = logging.getLogger("winsight.observe")

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WH_KEYBOARD_LL, WH_MOUSE_LL = 13, 14
WM_KEYDOWN, WM_SYSKEYDOWN = 0x0100, 0x0104
WM_LBUTTONDOWN, WM_RBUTTONDOWN = 0x0201, 0x0204
LLMHF_INJECTED, LLKHF_INJECTED = 0x01, 0x10
VK_RETURN, VK_ESCAPE, VK_CONTROL, VK_MENU = 0x0D, 0x1B, 0x11, 0x12
WM_QUIT = 0x0012
EFFECT_DELAY = 0.7  # seconds after an action before reading what it did
# Tests only: also learn from simulated input (normally skipped, so agents' own clicks aren't "the person").
ACCEPT_INJECTED = os.environ.get("WINSIGHT_WATCH_TEST_INJECTED") == "1"
TYPE_DEBOUNCE = 3.0  # one "typed into X" per field per few seconds
IDLE_REFRESH = 1.5  # with no events for this long, refresh the view of the window in front


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetAncestor.restype = wintypes.HWND
user32.GetForegroundWindow.restype = wintypes.HWND


def _shortcut(vk: int) -> str | None:
    """Enter, Escape, or a Ctrl/Alt shortcut (ctrl+c). Never a plain character."""
    if vk == VK_RETURN:
        return "enter"
    if vk == VK_ESCAPE:
        return "escape"
    ctrl = user32.GetAsyncKeyState(VK_CONTROL) & 0x8000
    alt = user32.GetAsyncKeyState(VK_MENU) & 0x8000
    if (ctrl or alt) and (0x30 <= vk <= 0x5A or 0x70 <= vk <= 0x87):
        name = chr(vk).lower() if vk <= 0x5A else f"f{vk - 0x6F}"
        return ("ctrl+" if ctrl else "") + ("alt+" if alt else "") + name
    return None


class Observer:
    def __init__(self, engine, learner) -> None:
        """The queue between the input hooks and the worker, and what was last seen per window."""
        self.e, self.learner = engine, learner
        self.q: queue.Queue = queue.Queue(maxsize=64)
        self.me = os.getpid()
        self._tid = 0
        self._last_seen: dict[int, tuple] = {}  # top hwnd -> (labels, process windows), after the last event
        self._typed: dict[str, float] = {}  # field key -> when "typed into" was last recorded
        self.counts = {"clicks": 0, "keys": 0, "typed": 0, "recorded": 0, "skipped": 0}
        self.ok = False

    # ----- hook thread: note only where and when --------------------------------------------
    def start(self) -> Observer:
        """Start the hook thread and the worker thread."""
        threading.Thread(target=self._hooks, daemon=True, name="winsight-observe-hooks").start()
        threading.Thread(target=self._work, daemon=True, name="winsight-observe-worker").start()
        return self

    def _put(self, item) -> None:
        """Queue an input event for the worker; dropped when a burst fills the queue."""
        try:
            self.q.put_nowait(item)
        except queue.Full:
            self.counts["skipped"] += 1  # a burst: drop rather than slow the person's input down

    def _hooks(self) -> None:
        """Install the low-level mouse and keyboard hooks and pump messages for them on this thread."""
        self._tid = kernel32.GetCurrentThreadId()

        @HOOKPROC
        def mouse(code, wparam, lparam):
            """Mouse hook: queue the person's left and right clicks (simulated input is ignored)."""
            if code == 0 and wparam in (WM_LBUTTONDOWN, WM_RBUTTONDOWN):
                info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                if ACCEPT_INJECTED or not info.flags & LLMHF_INJECTED:
                    self._put(
                        (
                            "click" if wparam == WM_LBUTTONDOWN else "right_click",
                            info.pt.x,
                            info.pt.y,
                            time.time(),
                        )
                    )
            return user32.CallNextHookEx(None, code, wparam, lparam)

        @HOOKPROC
        def keyboard(code, wparam, lparam):
            """Keyboard hook: queue the person's keys, never the characters typed (modifiers ignored)."""
            if code == 0 and wparam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                info = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if (ACCEPT_INJECTED or not info.flags & LLKHF_INJECTED) and info.vkCode not in (
                    VK_CONTROL,
                    VK_MENU,
                    0xA2,
                    0xA3,
                    0xA4,
                    0xA5,
                ):
                    combo = _shortcut(info.vkCode)
                    # A plain key is only "typing happened": no character is kept, not even here.
                    self._put(
                        ("key", combo, None, time.time()) if combo else ("type", None, None, time.time())
                    )
            return user32.CallNextHookEx(None, code, wparam, lparam)

        self._procs = (mouse, keyboard)  # keep references alive for as long as the hooks are
        hm = user32.SetWindowsHookExW(WH_MOUSE_LL, mouse, None, 0)
        hk = user32.SetWindowsHookExW(WH_KEYBOARD_LL, keyboard, None, 0)
        self.ok = bool(hm and hk)
        if not self.ok:
            log.warning("could not install input hooks (error %s)", ctypes.get_last_error())
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        for h in (hm, hk):
            if h:
                user32.UnhookWindowsHookEx(h)

    def stop(self) -> None:
        """Stop the hook thread (it ends its message loop on WM_QUIT)."""
        if self._tid:
            user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)

    # ----- worker: what was it, and what did it do -----------------------------------------
    def _work(self) -> None:
        """The worker: turn each queued event into a recorded step; refresh the front window while idle."""
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread():
            while True:
                try:
                    kind, a, b, t = self.q.get(timeout=IDLE_REFRESH)
                except queue.Empty:
                    self._remember_foreground()  # so the next first click has a "before" screen
                    continue
                try:
                    self._handle(kind, a, b, t)
                except Exception:
                    log.debug("observe: could not record an event", exc_info=True)

    def _remember_foreground(self) -> None:
        """Keep the screen of the window the person is in, read while nothing happens (from the live
        copy when it hasn't changed, so it costs little)."""
        from .engine import _pid_of, _proc_of, process_windows
        from .learn import labels

        hwnd = user32.GetForegroundWindow()
        if not hwnd or _pid_of(hwnd) == self.me or self.e.policy.blocked(_proc_of(hwnd)):
            return
        try:
            self._last_seen[hwnd] = (labels(self.e.live_tree(hwnd)), process_windows(_pid_of(hwnd)))
        except Exception:
            pass

    def _target(self, kind, a, b):
        """(what was touched, top-level window) for an event, or (None, None). Admin windows are looked
        up through winsight-core: our own UI Automation can't see into them."""
        from . import core

        if kind in ("click", "right_click"):
            hwnd = user32.GetAncestor(user32.WindowFromPoint(wintypes.POINT(a, b)), 2)
        else:
            hwnd = user32.GetForegroundWindow()
        if core.routes(hwnd):
            try:
                d = core.at_point(a, b) if kind in ("click", "right_click") else core.focused()
            except core.CoreError:
                d = None
            return (Touched.of_core(d) if d else None), hwnd
        import uiautomation as auto

        c = auto.ControlFromPoint(a, b) if kind in ("click", "right_click") else auto.GetFocusedControl()
        return (Touched.of_control(c) if c else None), hwnd

    def _allowed(self, c, hwnd) -> bool:
        """May this event be recorded? Never winsight itself, denied apps or password fields."""
        from .engine import _pid_of, _proc_of

        if c is None or not hwnd:
            return False
        if _pid_of(hwnd) == self.me or self.e.policy.blocked(_proc_of(hwnd)):
            return False  # winsight itself, password managers, credential prompts, the deny list
        return not c.password

    @staticmethod
    def _navigation_row(c, name: str) -> bool:
        """A row of a short list of plain names (a menu, a settings sidebar), not content."""
        from .screens import NAV_MAX_ITEMS, is_nav_name

        if not is_nav_name(name):
            return False
        siblings = c.siblings()
        return (
            siblings is not None and len(siblings) <= NAV_MAX_ITEMS and all(is_nav_name(s) for s in siblings)
        )

    def _handle(self, kind, a, b, t) -> None:
        """Record one event: what it touched, and what the window showed after it."""
        from .engine import _pid_of, process_windows, read_window
        from .learn import Pending, app_key, labels
        from .screens import ITEM_ROLES, recorded_label

        c, hwnd = self._target(kind, a, b)
        if not self._allowed(c, hwnd):
            self.counts["skipped"] += 1
            return
        role, name = c.role, c.name
        if kind == "type":
            if role not in ("edit", "document", "combobox") or not name:
                return
            name = recorded_label(role, name)
            field = f"{hwnd}:{name}"
            if time.time() - self._typed.get(field, 0) < TYPE_DEBOUNCE:
                return
            self._typed[field] = time.time()
            action, target_role, target_name = "type", role, name
            self.counts["typed"] += 1
        elif kind == "key":
            action, target_role, target_name = "key", "key", a
            self.counts["keys"] += 1
        else:
            if not role or (not name and role not in ITEM_ROLES):
                return
            action, target_role, target_name = kind, role, name
            self.counts["clicks"] += 1
        if target_role != "key":
            # Never content: rows (unless navigation), text and content links are redacted; labels of
            # controls keep their words but lose numbers and email addresses.
            nav = target_role in ITEM_ROLES and self._navigation_row(c, target_name)
            target_name = recorded_label(target_role, target_name, nav)
        before = self._last_seen.get(hwnd)
        pid = _pid_of(hwnd)
        if before is None:  # the first event in this window: what it showed is unknown, learn its screen now
            before = (labels(read_window(hwnd)), process_windows(pid))
        time.sleep(max(0.0, t + EFFECT_DELAY - time.time()))
        try:
            after_tree = read_window(hwnd) if user32.IsWindow(hwnd) else None
        except Exception:
            after_tree = None
        key = f'{action} {target_role} "{target_name}"'
        p = Pending(app_key(hwnd, after_tree), key, hwnd, before[0], before[1])
        self.learner.complete(p, after_tree=after_tree, source="user")
        self.counts["recorded"] += 1
        if after_tree is not None:
            self._last_seen[hwnd] = (labels(after_tree), process_windows(pid))


_ACTION_PATTERNS = (
    "IsInvokePatternAvailable",
    "IsTogglePatternAvailable",
    "IsSelectionItemPatternAvailable",
    "IsExpandCollapsePatternAvailable",
    "IsValuePatternAvailable",
)


def _actionable(c) -> bool:
    """Does this element do something when clicked (not plain text or an image)?"""
    from .engine import P

    if (c.ControlTypeName or "") in ("TextControl", "ImageControl", ""):
        return False
    for prop in _ACTION_PATTERNS:
        try:
            if c.Element.GetCurrentPropertyValue(getattr(P, prop + "Property")):
                return True
        except Exception:
            pass
    return False


def _acted_on(c):
    """The pointer lands on the deepest element (a row's label text, an icon); what the click acts on is
    the nearest ancestor that does something. Same rule as winsight-core's at_point."""
    pid = c.ProcessId
    cur = c
    for _ in range(4):
        if _actionable(cur):
            return cur
        p = cur.GetParentControl()
        if p is None or p.ProcessId != pid or p.ControlTypeName in ("WindowControl", "PaneControl"):
            break
        cur = p
    return cur if _actionable(cur) else c


class Touched:
    """The element a click or key went to: what recording needs from it, from either reader."""

    def __init__(self, role: str, name: str, password: bool, siblings) -> None:
        """What an event touched: role, name, whether it is a password field, and its siblings' names."""
        self.role, self.name, self.password = role, name, password
        self._siblings = siblings  # a list of names, or a function that returns one (None: unknown)

    def siblings(self) -> list[str] | None:
        """The names of the element's siblings (fetched on first use), or None if they can't be read."""
        s = self._siblings
        if callable(s):
            try:
                s = s()
            except Exception:
                s = None
        return s

    @classmethod
    def of_core(cls, d: dict) -> Touched:
        """What winsight-core reported under a point or in focus."""
        return cls(d.get("role", ""), (d.get("name") or "").strip(), bool(d.get("pw")), d.get("siblings"))

    @classmethod
    def of_control(cls, c) -> Touched:
        """What a uiautomation control is, resolved to the element a click on it acts on."""
        c = _acted_on(c)
        t = c.ControlTypeName or ""
        try:
            pw = bool(c.Element.CurrentIsPassword)
        except Exception:
            pw = False
        return cls(
            t[:-7].lower() if t.endswith("Control") else "",
            (c.Name or "").strip(),
            pw,
            lambda: [s.Name or "" for s in c.GetParentControl().GetChildren()],
        )


_observer: Observer | None = None


def start(engine, learner) -> Observer | None:
    """Start watching if the person opted in (WINSIGHT_WATCH=1)."""
    global _observer
    if os.environ.get("WINSIGHT_WATCH", "0") != "1" or _observer is not None:
        return _observer
    _observer = Observer(engine, learner).start()
    log.info("learning by watching is on")
    return _observer
