"""Change signals from WinEvents, so waits re-read only when something changed.

UI Automation's own structure-change events are not raised by Chromium (Chrome,
Edge, Electron apps), but the older WinEvents are: once a UIA client has read a
page, every DOM change raises SHOW / HIDE / REORDER / NAMECHANGE / VALUECHANGE /
STATECHANGE for the window's process. A quiet page raises almost none (3 in 4 s
in tests). Win32, WPF and WinUI controls raise them too.

One out-of-context hook per desktop (a hook only sees its own desktop) counts the
events per process. Waits then work like this:

* locate: re-read when the scoped processes (or a new top-level window) raised an
  event, with a slow safety read in case an app changes without saying so.
* settle: one read once the process has been quiet for a moment, instead of
  re-reading until two reads match.

Processes that have never raised a content event are not trusted: for them the
callers keep polling as before.
"""

from __future__ import annotations

import ctypes
import os
import threading
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32.SetWinEventHook.restype = wintypes.HANDLE
user32.GetThreadDesktop.restype = wintypes.HANDLE
user32.GetAncestor.restype = wintypes.HWND

EVENT_MIN, EVENT_MAX = 0x8000, 0x80FF  # object events
EVENT_OBJECT_CREATE, EVENT_OBJECT_SHOW = 0x8000, 0x8002
EVENT_OBJECT_LOCATIONCHANGE = 0x800B
OBJID_WINDOW, OBJID_CARET, OBJID_CURSOR = 0, -8, -9
WINEVENT_OUTOFCONTEXT, WINEVENT_SKIPOWNPROCESS = 0x0, 0x2
PM_REMOVE = 1
WM_QUIT = 0x0012

_PROC = ctypes.WINFUNCTYPE(
    None,
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.HWND,
    wintypes.LONG,
    wintypes.LONG,
    wintypes.DWORD,
    wintypes.DWORD,
)


class Watcher:
    """Per-process change counters for one desktop."""

    def __init__(self, hdesk: int | None) -> None:
        """Start the thread that counts UI change events per process."""
        self._cv = threading.Condition()
        self.gen: dict[int, int] = {}  # pid -> number of content events
        self.last: dict[int, float] = {}  # pid -> time of the last content event
        self.windows = 0  # new top-level windows shown or created
        self.ok = False
        self._ready = threading.Event()
        self._tid = 0
        self._t = threading.Thread(target=self._run, args=(hdesk,), daemon=True, name="winsight-watch")
        self._t.start()
        self._ready.wait(2.0)

    # ----- hook thread ---------------------------------------------------------

    def _run(self, hdesk) -> None:
        """Hook WinEvents (out of context) and pump messages so they arrive on this thread."""
        if hdesk:
            user32.SetThreadDesktop(hdesk)
        self._tid = kernel32.GetCurrentThreadId()
        me = os.getpid()
        pid = wintypes.DWORD()

        def cb(_hook, ev, hwnd, obj, _child, _tid, _ms):
            """WinEvent callback: count a content change for its process (not ours, not caret moves)."""
            if not hwnd or obj in (OBJID_CARET, OBJID_CURSOR):
                return
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            p = pid.value
            if p == me:
                return
            now = time.monotonic()
            with self._cv:
                if (
                    obj == OBJID_WINDOW
                    and ev in (EVENT_OBJECT_CREATE, EVENT_OBJECT_SHOW)
                    and user32.GetAncestor(hwnd, 2) == hwnd
                ):  # GA_ROOT: a top-level window
                    self.windows += 1
                if ev != EVENT_OBJECT_LOCATIONCHANGE or obj != OBJID_WINDOW:
                    self.gen[p] = self.gen.get(p, 0) + 1
                    self.last[p] = now
                self._cv.notify_all()

        self._cb = _PROC(cb)  # keep a reference: the hook calls it for as long as it lives
        hook = user32.SetWinEventHook(
            EVENT_MIN, EVENT_MAX, None, self._cb, 0, 0, WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS
        )
        self.ok = bool(hook)
        self._ready.set()
        if not hook:
            return
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        user32.UnhookWinEvent(hook)

    # ----- queries ---------------------------------------------------------------

    def trusted(self, pid: int) -> bool:
        """Has this process ever announced a change? Only then can silence mean 'no change'."""
        return self.ok and self.gen.get(pid, 0) > 0

    def mark(self, pids) -> tuple:
        """A token for 'now', to wait for changes after it."""
        with self._cv:
            return tuple(self.gen.get(p, 0) for p in pids), self.windows

    def changed(self, pids, token) -> bool:
        """Has anything changed since the token was taken (an event from these processes, or a new window)?"""
        gens, wins = token
        return self.windows != wins or any(self.gen.get(p, 0) != g for p, g in zip(pids, gens, strict=False))

    def wait(self, pids, token, timeout: float) -> bool:
        """Block until one of pids raised an event (or a top-level window appeared) after
        token, or timeout passes. Returns whether something changed."""
        end = time.monotonic() + timeout
        with self._cv:
            while not self.changed(pids, token):
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self._cv.wait(left)
            return True

    def quiet_for(self, pid: int) -> float:
        """Seconds since this process last raised a content event."""
        t = self.last.get(pid)
        return float("inf") if t is None else time.monotonic() - t

    def close(self) -> None:
        """Stop the watcher thread."""
        if self._tid:
            user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)


_watchers: dict[int, Watcher] = {}
_lock = threading.Lock()


def watcher() -> Watcher | None:
    """The watcher for the calling thread's desktop (started on first use), or None if
    events are turned off (WINSIGHT_EVENTS=0) or the hook could not be installed."""
    if os.environ.get("WINSIGHT_EVENTS", "1") == "0":
        return None
    hdesk = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
    name = ctypes.create_unicode_buffer(256)
    user32.GetUserObjectInformationW(hdesk, 2, name, ctypes.sizeof(name), None)  # UOI_NAME
    key = hash(name.value)
    with _lock:
        w = _watchers.get(key)
        if w is None:
            w = _watchers[key] = Watcher(hdesk)
    return w if w.ok else None
