"""The winsight engine: windows, compact snapshots, stable element ids, actions.

Design notes
------------
* One batched UI Automation request (a CacheRequest over the whole subtree)
  fetches every property in a single cross-process round trip.
* Element ids (``e12``) are keyed by the UIA RuntimeId, so the same element
  keeps its id across snapshots. That is what makes change reports possible.
  When a web app rebuilds an element, a stale id is re-bound to the unique
  live element with the same role and name, if there is exactly one.
* After an action, winsight waits until the window stops changing (instead of
  a fixed sleep), follows replaced windows, and reports focus moves.
* Everything returned from an application is untrusted data.
"""

from __future__ import annotations

import contextvars
import ctypes
import os
import re
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import comtypes
import uiautomation as auto
from uiautomation import uiautomation as _ua

from . import core, execution, inputs, truth
from .watch import watcher

QUIET = 0.1  # seconds without change events before a settled read
LIVE_MAX_AGE = float(os.environ.get("WINSIGHT_LIVE_MAX_AGE", "8"))  # reuse a quiet window's read this long

# --------------------------------------------------------------------------
# Win32 helpers
# --------------------------------------------------------------------------

try:  # Per-monitor DPI awareness so UIA rectangles match screen pixels.
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:  # pragma: no cover
    pass

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
dwmapi = ctypes.windll.dwmapi

WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
GW_OWNER = 4
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x80
DWMWA_CLOAKED = 14
SW_MINIMIZE, SW_MAXIMIZE, SW_RESTORE = 6, 3, 9
WM_CLOSE = 0x0010

BROWSERS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe", "arc.exe"}
CHROMIUM_CLASSES = {"Chrome_WidgetWin_1", "Chrome_WidgetWin_0"}


def _window_text(hwnd: int) -> str:
    """The window's title bar text ('' if it has none)."""
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _class_name(hwnd: int) -> str:
    """The window's Win32 class name (e.g. 'Chrome_WidgetWin_1')."""
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _pid_of(hwnd: int) -> int:
    """The id of the process that owns a window."""
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


_proc_cache: dict[int, str] = {}


def _process_name(pid: int) -> str:
    """A process's executable name (e.g. 'notepad.exe'), cached per process id; '?' if it can't be opened."""
    if pid in _proc_cache:
        return _proc_cache[pid]
    name = "?"
    h = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if h:
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                name = os.path.basename(buf.value)
        finally:
            kernel32.CloseHandle(h)
    _proc_cache[pid] = name
    return name


def process_path(pid: int) -> str:
    """Full executable path of a process ('' if it can't be read)."""
    h = kernel32.OpenProcess(0x1000, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        return buf.value if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)) else ""
    finally:
        kernel32.CloseHandle(h)


def _proc_of(hwnd: int) -> str:
    """The executable name of the process that owns a window."""
    return _process_name(_pid_of(hwnd))


def _is_cloaked(hwnd: int) -> bool:
    """Is the window hidden by the compositor (a suspended UWP app, or on another virtual desktop)?"""
    val = wintypes.DWORD()
    res = dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(val), ctypes.sizeof(val))
    return res == 0 and val.value != 0


def _top_windows() -> list[int]:
    """Visible, titled, uncloaked top-level windows in z-order (front first)."""
    found: list[int] = []

    def cb(hwnd, _):
        """EnumWindows callback: keep visible, titled, uncloaked windows that are not tool windows."""
        if not user32.IsWindowVisible(hwnd):
            return True
        if user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
            return True
        if not _window_text(hwnd) or _is_cloaked(hwnd):
            return True
        found.append(hwnd)
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return found


def _foreground() -> int:
    """The window that has keyboard focus, or 0 if none does."""
    return user32.GetForegroundWindow() or 0


def process_windows(pid: int) -> dict[int, str]:
    """All visible top-level windows of a process, including untitled popups and tool
    windows (menus, dropdowns and flyouts in Chromium, Office, WPF and WinUI apps)."""
    found: dict[int, str] = {}

    def cb(h, _):
        """EnumWindows callback: keep every visible, uncloaked window of the process."""
        if user32.IsWindowVisible(h) and _pid_of(h) == pid and not _is_cloaked(h):
            found[h] = _window_text(h)
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return found


# --------------------------------------------------------------------------
# Policy and audit
# --------------------------------------------------------------------------

DEFAULT_DENY = {
    "keepass.exe",
    "keepassxc.exe",
    "1password.exe",
    "bitwarden.exe",
    "dashlane.exe",
    "lastpass.exe",
    "credentialuibroker.exe",
    "consent.exe",
}


def _env_set(name: str) -> set[str]:
    """A comma-separated environment variable as a set of lower-case names."""
    raw = os.environ.get(name, "")
    return {x.strip().lower() for x in raw.split(",") if x.strip()}


class WinsightError(Exception):
    """An expected, explainable failure reported back to the agent verbatim."""


class ActionUncertainError(WinsightError):
    """Dispatch started; an exception does not prove the action failed to reach the app."""


# IDEs and terminals: typing or key presses there can run commands, so by default
# winsight only clicks in them (the same rule Claude's computer-use applies).
CLICK_ONLY_DEFAULT = {
    "code.exe",
    "code - insiders.exe",
    "cursor.exe",
    "windsurf.exe",
    "antigravity.exe",
    "devenv.exe",
    "idea64.exe",
    "pycharm64.exe",
    "clion64.exe",
    "goland64.exe",
    "webstorm64.exe",
    "rider64.exe",
    "rustrover64.exe",
    "studio64.exe",
    "windowsterminal.exe",
    "openconsole.exe",
    "conhost.exe",
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "powershell_ise.exe",
    "mintty.exe",
    "wsl.exe",
    "alacritty.exe",
    "wezterm-gui.exe",
    "nvim-qt.exe",
}
TYPING_ACTIONS = {"set_value", "fill", "type", "key", "right_click"}


class Policy:
    def __init__(self) -> None:
        """Read the deny, allow and click-only lists from the defaults and the WINSIGHT_* variables."""
        self.deny = DEFAULT_DENY | _env_set("WINSIGHT_DENY")
        self.allow = _env_set("WINSIGHT_ALLOW")  # empty = every app not denied
        self.click_only = (CLICK_ONLY_DEFAULT | _env_set("WINSIGHT_CLICK_ONLY")) - _env_set(
            "WINSIGHT_FULL_ACCESS"
        )

    def check_input(self, process: str, action: str) -> None:
        """IDEs/terminals are click-only: no typing, keys or right-click (context-menu paste)."""
        if action in TYPING_ACTIONS and process.lower() in self.click_only:
            raise WinsightError(
                f"{process} is an IDE or terminal, where winsight only clicks: {action} could run "
                "commands. Do this step another way (e.g. a shell tool), or ask the user. They can "
                f"allow typing with WINSIGHT_FULL_ACCESS={process.lower()}."
            )

    def blocked(self, process: str) -> bool:
        """Is this process off limits (denied, or not on a non-empty allow list)?"""
        p = process.lower()
        return p in self.deny or bool(self.allow and p not in self.allow)

    def check(self, process: str) -> None:
        """Raise a WinsightError the agent can act on if this process is off limits."""
        if self.blocked(process):
            raise WinsightError(
                f"Access to {process} is blocked by winsight policy (WINSIGHT_DENY / "
                "WINSIGHT_ALLOW). If it is a sign-in or security prompt, ask the user to complete it."
            )


def data_dir() -> Path:
    """winsight's data folder (%LOCALAPPDATA%/winsight), created if missing."""
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    d = Path(base) / "winsight"
    d.mkdir(parents=True, exist_ok=True)
    return d


_log_lock = threading.Lock()


def audit(event: str, **fields) -> None:
    """Append one line to actions.log describing an action (WINSIGHT_AUDIT=0 turns this off)."""
    if os.environ.get("WINSIGHT_AUDIT", "1") == "0":
        return
    parts = " ".join(f"{k}={v!r}" for k, v in fields.items())
    line = f"{datetime.now().isoformat(timespec='seconds')} {event} {parts}\n"
    try:
        with _log_lock, open(data_dir() / "actions.log", "a", encoding="utf-8") as f:
            f.write(line)
    except OSError:
        pass


# --------------------------------------------------------------------------
# UIA access
# --------------------------------------------------------------------------

P = auto.PropertyId
PID = auto.PatternId

_CORE_PROPS = [
    P.RuntimeIdProperty,
    P.BoundingRectangleProperty,
    P.ControlTypeProperty,
    P.NameProperty,
    P.AutomationIdProperty,
    P.HasKeyboardFocusProperty,
    P.IsEnabledProperty,
    P.IsOffscreenProperty,
    P.IsPasswordProperty,
    P.IsInvokePatternAvailableProperty,
    P.IsTogglePatternAvailableProperty,
    P.IsExpandCollapsePatternAvailableProperty,
    P.IsSelectionItemPatternAvailableProperty,
    P.IsValuePatternAvailableProperty,
    P.IsRangeValuePatternAvailableProperty,
    P.IsScrollPatternAvailableProperty,
    P.IsTextPatternAvailableProperty,
]
_STATE_PROPS = [
    P.ValueValueProperty,
    P.ValueIsReadOnlyProperty,
    P.ToggleToggleStateProperty,
    P.ExpandCollapseExpandCollapseStateProperty,
    P.SelectionItemIsSelectedProperty,
    P.RangeValueValueProperty,
    P.LandmarkTypeProperty,
    P.LocalizedLandmarkTypeProperty,
]


def _add_props(cr) -> None:
    """Request every property this Windows version knows. Newer ones (landmarks need
    Windows 10 1703+) are skipped on older builds instead of failing the whole read."""
    for pid in _CORE_PROPS + _STATE_PROPS:
        try:
            cr.AddProperty(pid)
        except comtypes.COMError:
            pass


def _uia():
    """The process-wide IUIAutomation COM object that uiautomation created."""
    return _ua._AutomationClient.instance().IUIAutomation


_tls = threading.local()


def _cache_request(onscreen: bool = False):
    """The batched property request. onscreen=True makes UI Automation itself skip
    off-screen elements (their visible children are still returned). On a long web
    feed that is ~20x fewer nodes, e.g. 244 instead of 5,313 on Instagram, with the
    same visible elements. Menu items are always kept: Chromium marks the items of
    an open menu as off-screen."""
    key = "cr_on" if onscreen else "cr"
    cr = getattr(_tls, key, None)
    if cr is None:
        u = _uia()
        cr = u.CreateCacheRequest()
        _add_props(cr)
        cr.TreeScope = 7  # element + children + descendants
        view = u.ControlViewCondition
        if onscreen:
            keep = u.CreateOrCondition(
                u.CreatePropertyCondition(P.IsOffscreenProperty, False),
                u.CreatePropertyCondition(P.ControlTypeProperty, auto.ControlType.MenuItemControl),
            )
            view = u.CreateAndCondition(view, keep)
        cr.TreeFilter = view
        setattr(_tls, key, cr)
    return cr


_PLAIN = (str, int, float, bool, tuple)


def _cached(el, pid):
    """One property from an element's cached batch, or None if it is missing or not a plain value."""
    try:
        v = el.GetCachedPropertyValue(pid)
    except comtypes.COMError:
        return None
    return v if isinstance(v, _PLAIN) else None


def _role(ct: int | None) -> str:
    """A UIA control type id as winsight's role name ('ButtonControl' -> 'button')."""
    name = auto.ControlTypeNames.get(ct or 0, "UnknownControl")
    return name[:-7].lower() if name.endswith("Control") else name.lower()


class Node:
    """One element of a read. Only what finding a target needs (role, name, position)
    is unpacked up front; the other properties were fetched in the same batched
    request but are converted only when used. A read of a few hundred elements
    otherwise spends about half its time turning COM values into Python ones."""

    __slots__ = ("el", "role", "name", "rect", "offscreen", "children", "parent", "_p", "real", "_context")

    def __init__(self, el, role: str, name: str, rect: tuple[int, int, int, int], offscreen: bool):
        """Keep the fields every read needs; the rest are unpacked on first use (see _props)."""
        self.el = el
        self.role = role
        self.name = name
        self.rect = rect  # left, top, right, bottom
        self.offscreen = offscreen
        self.children: list[Node] = []
        self.parent: Node | None = None
        self._p: dict | None = None
        self.real: str | None = None  # the item's real identity, when a source of truth gave one (truth.py)
        self._context: tuple | None = None

    def _props(self) -> dict:
        """The remaining properties, unpacked from the cached batch the first time one is needed."""
        if self._p is None:
            self._p = _more_props(self.el)
        return self._p

    rid = property(lambda self: self._props()["rid"])

    def rid_only(self):
        """The runtime id without unpacking every other property."""
        return self._p["rid"] if self._p is not None else _cached(self.el, P.RuntimeIdProperty)

    aid = property(lambda self: self._props()["aid"])
    enabled = property(lambda self: self._props()["enabled"])
    focused = property(lambda self: self._props()["focused"])
    password = property(lambda self: self._props()["password"])
    pats = property(lambda self: self._props()["pats"])
    value = property(lambda self: self._props()["value"])
    readonly = property(lambda self: self._props()["readonly"])
    toggle = property(lambda self: self._props()["toggle"])
    expand = property(lambda self: self._props()["expand"])
    selected = property(lambda self: self._props()["selected"])
    landmark = property(lambda self: self._props()["landmark"])

    @property
    def visible(self) -> bool:
        """Is the element drawn on screen (a real rectangle, and not off-screen)?"""
        left, top, right, bottom = self.rect
        if right <= left or bottom <= top:
            return False
        if not self.offscreen:
            return True
        # Chromium/Electron (VS Code, Slack, ...) report the items of an open popup
        # menu as off-screen even though they are drawn. Trust the rectangle there.
        if self.role == "menuitem":
            p = self.parent
            while p is not None:
                if p.role == "menu":
                    return True
                p = p.parent
        return False

    def walk(self):
        """Every node of this subtree, depth first, in document order."""
        stack = [self]
        while stack:
            n = stack.pop()
            yield n
            stack.extend(reversed(n.children))


def deduplicate_tree(root: Node) -> Node:
    """Keep one node per UIA runtime id in a read, preserving first-occurrence order.

    WebView hosts can expose the same document through two branches. Merge any
    additional children into the first occurrence so a partial alias loses nothing.
    Labels/positions alone are not identities: equally named controls stay distinct.
    """
    seen: dict[tuple, Node] = {}
    expanded: set[int] = set()
    stack = [(root, None)]
    while stack:
        node, parent = stack.pop()
        if id(node) in expanded:
            continue
        expanded.add(id(node))
        rid = node.rid_only()
        key = ("rid", *rid) if rid else ("object", id(node))
        first = seen.get(key)
        children = node.children
        if first is None:
            first = node
            seen[key] = first
            node.parent = parent
            node._context = None
            node.children = []
            if parent is not None:
                parent.children.append(node)
        stack.extend((child, first) for child in reversed(children))
    return root


_PATTERN_FLAGS = (
    (P.IsInvokePatternAvailableProperty, "invoke"),
    (P.IsTogglePatternAvailableProperty, "toggle"),
    (P.IsExpandCollapsePatternAvailableProperty, "expand"),
    (P.IsSelectionItemPatternAvailableProperty, "select"),
    (P.IsValuePatternAvailableProperty, "value"),
    (P.IsRangeValuePatternAvailableProperty, "range"),
    (P.IsScrollPatternAvailableProperty, "scroll"),
    (P.IsTextPatternAvailableProperty, "text"),
)


# UIA landmark type ids (ARIA landmarks in web pages and Electron apps).
_LANDMARKS = {80001: "form", 80002: "main", 80003: "navigation", 80004: "search"}


def _landmark(el) -> str:
    """'main', 'navigation', 'banner', 'content information', ... or ''."""
    t = _cached(el, P.LandmarkTypeProperty)
    if not t:
        return ""
    return _LANDMARKS.get(t) or str(_cached(el, P.LocalizedLandmarkTypeProperty) or "region").lower()


def _more_props(el) -> dict:
    """Unpack the less used properties of a cached element: ids, state, patterns and the pattern values."""
    pats = frozenset(tag for prop, tag in _PATTERN_FLAGS if _cached(el, prop))
    password = bool(_cached(el, P.IsPasswordProperty))
    d = {
        "rid": _cached(el, P.RuntimeIdProperty),
        "aid": _cached(el, P.AutomationIdProperty) or "",
        "enabled": bool(_cached(el, P.IsEnabledProperty)),
        "focused": bool(_cached(el, P.HasKeyboardFocusProperty)),
        "password": password,
        "pats": pats,
        "value": None,
        "readonly": None,
        "toggle": None,
        "expand": None,
        "selected": None,
        "landmark": _landmark(el),
    }
    if "value" in pats:
        v = _cached(el, P.ValueValueProperty)
        d["value"] = None if v is None or password else str(v)
        d["readonly"] = _cached(el, P.ValueIsReadOnlyProperty)
    elif "range" in pats:
        v = _cached(el, P.RangeValueValueProperty)
        d["value"] = None if v is None else f"{v:g}"
    if "toggle" in pats:
        d["toggle"] = _cached(el, P.ToggleToggleStateProperty)
    if "expand" in pats:
        d["expand"] = _cached(el, P.ExpandCollapseExpandCollapseStateProperty)
    if "select" in pats:
        d["selected"] = _cached(el, P.SelectionItemIsSelectedProperty)
    return d


def _read_node(el) -> Node:
    """One cached element as a Node, with its rectangle turned from (left, top, width, height) into edges."""
    rect = _cached(el, P.BoundingRectangleProperty) or (0, 0, 0, 0)
    left, top, w, h = (int(x) for x in rect) if len(rect) == 4 else (0, 0, 0, 0)
    return Node(
        el,
        _role(_cached(el, P.ControlTypeProperty)),
        (_cached(el, P.NameProperty) or "").strip(),
        (left, top, left + w, top + h),
        bool(_cached(el, P.IsOffscreenProperty)),
    )


def _core_node(d: dict, hwnd: int, parent: Node | None = None) -> Node:
    """A Node from winsight-core's reply: the same fields a UIA read gives, already unpacked."""

    def make(d, parent):
        left, top, right, bottom = d.get("rect") or (0, 0, 0, 0)
        n = Node(
            core.CoreEl(d["h"], hwnd),
            d.get("role", "unknown"),
            d.get("name", ""),
            (left, top, right, bottom),
            bool(d.get("off")),
        )
        pats = frozenset(d.get("pats", ()))
        lm = d.get("lm")
        n._p = {
            "rid": tuple(d["rid"]) if d.get("rid") else None,
            "aid": d.get("aid", ""),
            "enabled": bool(d.get("en")),
            "focused": bool(d.get("foc")),
            "password": bool(d.get("pw")),
            "pats": pats,
            "value": d.get("val"),
            "readonly": d.get("ro"),
            "toggle": d.get("tog"),
            "expand": d.get("exp"),
            "selected": d.get("sel"),
            "landmark": (_LANDMARKS.get(lm) or str(d.get("lmn") or "region").lower()) if lm else "",
        }
        n.parent = parent
        return n

    n = make(d, parent)
    stack = [(n, d)]
    while stack:
        node, dd = stack.pop()
        for kd in dd.get("kids", ()):
            k = make(kd, node)
            node.children.append(k)
            stack.append((k, kd))
    return deduplicate_tree(n) if parent is None else n


def _core_call(fn, *args):
    """Call into winsight-core, turning its errors into WinsightErrors the agent sees."""
    execution.check()
    try:
        return fn(*args)
    except core.CoreError as ex:
        raise WinsightError(f"winsight-core: {ex}") from None


def control(el):
    """An element as a control object (uiautomation's, or the core's stand-in for one)."""
    if isinstance(el, core.CoreEl):
        return core.CoreControl(el)
    return auto.Control.CreateControlFromElement(el)


def read_tree(element, onscreen: bool = False) -> Node:
    """Fetch an element's whole subtree in one batched UIA request. If that request fails
    because one branch errors (WinUI windows hosting WebView2, e.g. the WhatsApp app, fail the
    whole request with E_FAIL), read the tree piece by piece and skip only the broken branch."""
    if isinstance(element, core.CoreEl):
        return _core_node(_core_call(core.read_el, element, onscreen), element.hwnd)
    if _class_of(element) in _PIECEWISE_CLASSES:
        root = _read_piecewise(element, onscreen)
        if root is not None:
            return root
    try:
        return _read_batched(element, onscreen)
    except WinsightError as e:
        _learn_piecewise(element)
        root = _read_piecewise(element, onscreen)
        if root is None:
            raise e
        return root


# Hosting layers whose batched subtree read stalls ~10 s and then fails (WinUI 3 / Windows App
# SDK content islands). Read these piece by piece straight away; their content reads normally.
# Classes seen failing at runtime are added, so each kind of window pays the slow path once.
_PIECEWISE_CLASSES = {
    "WinUIDesktopWin32WindowClass",
    "Microsoft.UI.Content.DesktopChildSiteBridge",
    "InputSiteWindowClass",
}


def _class_of(element) -> str:
    """An element's Win32 class name, or '' if the element is gone."""
    try:
        return element.CurrentClassName or ""
    except comtypes.COMError:
        return ""


def _learn_piecewise(element) -> None:
    """Remember that this kind of window fails batched reads, so later reads go piece by piece at once."""
    cls = _class_of(element)
    if cls and cls not in CHROMIUM_CLASSES:  # never give up on batching whole browser pages
        _PIECEWISE_CLASSES.add(cls)


def _read_piecewise(element, onscreen: bool, depth: int = 0) -> Node | None:
    """Read an element and its children one branch at a time, skipping branches that fail to read."""
    node = refresh(element)
    if node is None:
        return None
    try:
        kids = element.FindAll(2, _uia().ControlViewCondition)  # 2 = direct children
    except comtypes.COMError:
        return node
    for i in range(kids.Length if kids else 0):
        k = kids.GetElement(i)
        if _class_of(k) in _PIECEWISE_CLASSES:
            sub = _read_piecewise(k, onscreen, depth + 1) if depth < 8 else None
        else:
            try:
                sub = _read_batched(k, onscreen)
            except WinsightError:
                _learn_piecewise(k)
                sub = _read_piecewise(k, onscreen, depth + 1) if depth < 8 else None
        if sub is not None:
            sub.parent = node
            node.children.append(sub)
    return deduplicate_tree(node) if depth == 0 else node


def _read_batched(element, onscreen: bool) -> Node:
    """Read an element's whole subtree in one cross-process UIA request and build the Node tree."""
    try:
        cached = element.BuildUpdatedCache(_cache_request(onscreen))
    except comtypes.COMError as e:
        # COMError.args is (hresult, message, details): show the message when there is one.
        raise WinsightError(f"Could not read the UI tree ({e.args[1] if len(e.args) > 1 else e}).") from e
    root = _read_node(cached)
    stack = [(cached, root)]
    while stack:
        el, node = stack.pop()
        try:
            arr = el.GetCachedChildren()
        except comtypes.COMError:
            arr = None
        if not arr:
            continue
        for i in range(arr.Length):
            cel = arr.GetElement(i)
            child = _read_node(cel)
            child.parent = node
            node.children.append(child)
            stack.append((cel, child))
    return deduplicate_tree(root)


def mode() -> str:
    """'normal' (compact, cheap) or 'high' (see as much as possible; more tokens). Env WINSIGHT_MODE."""
    m = os.environ.get("WINSIGHT_MODE", "normal").strip().lower()
    return m if m in ("normal", "high") else "normal"


def high_mode() -> bool:
    """Is winsight in high mode (see more, at the cost of more tokens)?"""
    return mode() == "high"


def read_hwnd(hwnd: int, onscreen: bool = True) -> Node:
    """One read of any window handle (a top-level window, a popup, a tab's render window): through
    winsight-core when it is a window we can't reach ourselves."""
    if core.routes(hwnd):
        return _core_node(_core_call(core.read, hwnd, onscreen), hwnd)
    return read_tree(_uia().ElementFromHandle(hwnd), onscreen)


def post_close(hwnd: int) -> None:
    """WM_CLOSE. Windows drops it on the way to an admin window, so those go through the core."""
    if core.routes(hwnd):
        _core_call(core.window, hwnd, "close")
    else:
        execution.dispatch(user32.PostMessageW, hwnd, WM_CLOSE, 0, 0)


def post_key(hwnd: int, vk: int) -> None:
    """A key posted straight to a window (no SendInput: used on the shadow desktop)."""
    if core.routes(hwnd):
        _core_call(core.post_key, hwnd, vk)
    else:
        user32.PostMessageW(hwnd, 0x0100, vk, 0)  # WM_KEYDOWN
        user32.PostMessageW(hwnd, 0x0101, vk, 0)  # WM_KEYUP


def read_window(hwnd: int, onscreen: bool = True) -> Node:
    """Read a top-level window, on-screen elements only unless onscreen=False.
    Chromium/Electron apps build their accessibility tree lazily on first request,
    so a near-empty first read is retried. High mode retries thin trees of any app
    (WinUI windows hosting a WebView are lazy too) and waits longer. Windows we can't reach ourselves
    (an app run as administrator) are read by winsight-core instead."""

    def once() -> Node:
        """One read of the window, through winsight-core if it is a window we can't reach."""
        return read_hwnd(hwnd, onscreen)

    tree = once()
    if _class_name(hwnd) in CHROMIUM_CLASSES or high_mode():
        for _ in range(8 if high_mode() else 4):
            if sum(1 for _ in tree.walk()) > 12:
                break
            time.sleep(0.3)
            tree = once()
    # Where the app can say what its items really are (a file's real name), attach it (see truth.py).
    truth.annotate(hwnd, tree, _class_name(hwnd), _window_text(hwnd))
    return tree


# --------------------------------------------------------------------------
# Rendering: the compact observation format
# --------------------------------------------------------------------------

LEAFISH = {
    "button",
    "listitem",
    "menuitem",
    "tabitem",
    "treeitem",
    "hyperlink",
    "checkbox",
    "radiobutton",
    "dataitem",
    "splitbutton",
    "headeritem",
}
INTERACTIVE = LEAFISH | {"edit", "combobox", "slider", "spinner", "document"}
CONTAINERS = {
    "window",
    "pane",
    "group",
    "list",
    "tree",
    "menu",
    "menubar",
    "toolbar",
    "tab",
    "statusbar",
    "table",
    "datagrid",
    "header",
    "appbar",
    "custom",
    "semanticzoom",
    "calendar",
}
SKIP = {"scrollbar", "thumb", "separator", "titlebar", "tooltip"}

# Roles whose name is what they are: a button that changes from "OK" to "Close Tab" is another button.
# (A text or an edit changes its name or value as it updates and stays the same element.)
_NAMED_IDENTITY = {
    "button",
    "menuitem",
    "tabitem",
    "listitem",
    "treeitem",
    "hyperlink",
    "checkbox",
    "radiobutton",
}


def _empty(rect) -> bool:
    """Has the element no area on screen (hidden, not merely scrolled away)?"""
    return not rect or rect[2] <= rect[0] or rect[3] <= rect[1]


# Landmarks that hold page furniture rather than content. A long one is shortened to
# its first COLLAPSE_KEEP entries; snapshot(root=...) shows it whole.
COLLAPSIBLE = {"navigation", "banner", "content information", "complementary"}
COLLAPSE_OVER = 8
WRAPPERS = {"listitem", "dataitem"}  # items that often only wrap a link or a few cells
COLLAPSE_KEEP = 5
_LINE_NAME = re.compile(r'^\S+ \S+ "([^"]*)"')


def _covered(name: str, parts: list[str]) -> bool:
    """Is name just these parts' text (in any order, with separators between)?"""
    rest = name
    for p in parts:
        if p and p in rest:
            rest = rest.replace(p, "", 1)
        elif len(parts) == 1 and rest and rest in p:
            return True  # "Sponsor" around a button "Sponsor python/cpython"
    return not rest.strip(_SEPARATORS)


_SEPARATORS = " 	|·•-–—/,:;()[]"


def _line_name(text: str) -> str | None:
    """The quoted name of a rendered line, or None if it has none or was truncated."""
    m = _LINE_NAME.match(text)
    return m.group(1) if m and "…(+" not in m.group(1) else None


ACTION_PATTERNS = {"invoke", "toggle", "expand", "select", "value", "range"}

TOGGLE = {0: "unchecked", 1: "checked", 2: "mixed"}
EXPAND = {0: "collapsed", 1: "expanded", 2: "partly-expanded"}

# Framework-generated ids (React useId, GUIDs, counters) carry no meaning.
_GENERATED_AID = re.compile(
    r"^(:?r[0-9a-z]{0,6}:?|_?r_[0-9a-z]+_?|[0-9a-f-]{12,}|\d+|[A-Za-z]{0,3}\d{3,})$", re.I
)
_NO_SPACE_BEFORE = set(",.;:!?)]}'’”")
_NO_SPACE_AFTER = set("([{'‘“")

BASE_CAP = 400  # elements kept for change tracking, independent of what is shown


def _q(s: str, limit: int) -> str:
    """Quote a label for an observation line: spaces collapsed, cut at limit with a count of the rest."""
    s = " ".join(s.split())
    if len(s) > limit:
        s = s[:limit] + f"…(+{len(s) - limit})"
    return '"' + s.replace('"', "'") + '"'


def _norm(s: str | None) -> str:
    """Text with its line endings made uniform, for comparing a typed value with what the app shows."""
    return (s or "").replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")


def _fold(s: str) -> str:
    """Text with whitespace collapsed and case folded, for loose name matching."""
    return " ".join(s.split()).casefold()


_NUMBERISH = re.compile(r"\d[\d,.:]*(?:\s*[kmb]\b)?", re.I)


def template(s: str | None) -> str:
    """A name with its changing parts (counts, times, prices) replaced by '#'.
    'like this video along with 36,621 other people' and the same button on the next
    video ('... 9,610 ...') become one control: what is learned on one page applies
    to every page of that kind."""
    return _NUMBERISH.sub("#", s or "")


def page_route(url: str | None) -> str:
    """Which *kind* of page a URL is, not which page:
    'https://www.youtube.com/watch?v=x' -> 'youtube.com/watch'."""
    if not url:
        return ""
    u = re.sub(r"^[a-z-]+://", "", url).split("?")[0].split("#")[0]
    host, _, path = u.partition("/")
    host = host.removeprefix("www.")
    seg = next((p for p in path.split("/") if p), "")
    if re.search(r"\d", seg) or len(seg) > 24:
        seg = "*"  # an id, not a section
    return host + ("/" + seg if seg else "")


def largest_document(tree: Node) -> Node | None:
    """A browser's web page: the active tab's document. Chromium can also expose a
    background tab's page as visible and the same size (seen with Prime Video behind a
    YouTube tab), so the page whose name matches the window title wins: browsers title
    the window after the active tab. Otherwise the biggest visible document (not simply
    the first: the address bar's suggestion dropdown is a small document of its own)."""
    docs = []
    for n in tree.walk():
        if n.role == "document" and n.visible:
            left, top, right, bottom = n.rect
            docs.append(((right - left) * (bottom - top), n))  # by area
    if not docs:
        return None
    biggest = max(a for a, _ in docs)
    title = (tree.name or "").strip()
    for a, n in sorted(docs, key=lambda x: -x[0]):
        if n.name and a >= biggest * 0.5 and title.startswith(n.name.strip()):
            return n
    return max(docs, key=lambda x: x[0])[1]


CHROMIUM_RENDER_CLASS = "Chrome_RenderWidgetHostHWND"


def _title_matches(title: str, doc: Node) -> bool:
    """Is this document the page the window title names (browsers put the page title first)?"""
    return bool(doc.name and doc.name.strip() and title.strip().startswith(doc.name.strip()))


def _render_children(hwnd: int) -> list[int]:
    """The visible per-tab render windows of a Chromium browser window."""
    found: list[int] = []

    @WNDENUMPROC
    def cb(h, _):
        """EnumChildWindows callback: keep the visible Chromium render windows (one per tab)."""
        if user32.IsWindowVisible(h) and _class_name(h) == CHROMIUM_RENDER_CLASS:
            found.append(h)
        return True

    user32.EnumChildWindows(hwnd, cb, 0)
    return found


def browser_page(hwnd: int, tree: Node, onscreen: bool = True) -> Node | None:
    """The ACTIVE tab's web page. Browsers title their window after the active tab. Chromium can
    expose only a background tab's page in the window's tree (a playing YouTube tab behind a new
    Facebook tab: the Facebook page wasn't in the tree at all), so when no page in the tree matches
    the title, each tab's own render window is read and the page matching the title is used.
    Falls back to the biggest page."""
    title = _window_text(hwnd)
    page = largest_document(tree)
    if page is None or _title_matches(title, page) or not title:
        return page
    for child in _render_children(hwnd):
        try:
            sub = read_hwnd(child, onscreen)
        except (WinsightError, comtypes.COMError):
            continue
        for n in sub.walk():
            if n.role == "document" and _title_matches(title, n):
                return n
    return page


def browser_dialogs(tree: Node, page: Node | None) -> list[Node]:
    """Dialogs the browser draws in its OWN interface, outside the page: saved-password and
    passkey pickers ("Sign in to facebook.com"), permission prompts, download and sign-in bubbles.
    A page-only view would cut them off, so they are shown with it (and reported as BLOCKING)."""
    out = []
    for n in tree.walk():
        if n is tree or n.role not in ("window", "dialog") or not n.visible or not n.name:
            continue
        p, inside_page = n.parent, False
        while p is not None:  # a dialog drawn by the web page itself is already in the page view
            if p.role == "document":
                inside_page = True
                break
            p = p.parent
        if not inside_page and not (page is not None and _contains(n, page)):
            out.append(n)
    return out


def _contains(outer: Node, inner: Node) -> bool:
    """Is inner inside outer's subtree?"""
    p = inner
    while p is not None:
        if p is outer:
            return True
        p = p.parent
    return False


def refresh(el) -> Node | None:
    """Re-read one element's properties (~1 ms, vs ~100-400 ms for a page read).
    Returns None if the element no longer exists."""
    if isinstance(el, core.CoreEl):
        d = core.refresh(el)
        if d is None:
            return None
        n = _core_node({**d, "kids": ()}, el.hwnd)
        n.el = el
        return n
    cr = getattr(_tls, "cr_one", None)
    if cr is None:
        cr = _uia().CreateCacheRequest()
        _add_props(cr)
        cr.TreeScope = 1  # the element only
        _tls.cr_one = cr
    try:
        return _read_node(el.BuildUpdatedCache(cr))
    except comtypes.COMError:
        return None


def _is_interactive(n: Node) -> bool:
    """Can this element be acted on (by its role, or by the patterns it offers)?"""
    if n.role in INTERACTIVE:
        return True
    if n.role in CONTAINERS or n.role in ("text", "image"):
        return False
    return bool(n.pats & ACTION_PATTERNS)


def _useful_aid(aid: str) -> str:
    """An automation id worth showing, or '' for long or generated ones that mean nothing to a reader."""
    return "" if not aid or len(aid) > 40 or _GENERATED_AID.match(aid) else aid


def _short_url(url: str) -> str:
    """A URL without its scheme, query and fragment, cut to 60 characters."""
    u = re.sub(r"^[a-z]+://", "", url)
    return u.split("?")[0].split("#")[0][:60]


@dataclass
class Entry:
    eid: str
    el: object
    rid: tuple | None
    hwnd: int
    role: str
    name: str
    rect: tuple[int, int, int, int]
    pats: frozenset
    password: bool
    enabled: bool = True
    aid: str = ""
    context: tuple = ()


@dataclass
class Line:
    depth: int
    eid: str
    text: str
    plain: str | None = None  # set for plain text lines, which may be merged


class Renderer:
    def __init__(
        self, registry: Registry, hwnd: int, max_elements: int, bounds: bool, include_offscreen: bool
    ):
        """Set up one rendering pass of a window into observation lines."""
        self.reg = registry
        self.hwnd = hwnd
        self.max = max_elements
        self.bounds = bounds
        self.offscreen = include_offscreen
        self.count = 0
        self.dropped = 0
        self.notes: list[str] = []  # facts the reader needs to read these lines right (situation line)
        self.last_text = ""
        self.last_was_control = False  # last_text came from a button/link/..., not plain text
        self.wid = registry.wid(hwnd)
        self.seen: dict[tuple, int] = {}  # (role, label) -> occurrences so far in this read
        self.taken: set[str] = set()
        self.live: set | None = None  # runtime ids in this read, collected on the first line
        self.semantic = True  # give re-rendered elements their old ids (whole-window reads only)

    def _live_rids(self, n: Node) -> set:
        """The runtime ids of every element in the tree, so a semantic id is never given to a stale twin."""
        top = n
        while top.parent is not None:
            top = top.parent
        return {tuple(r) for r in (x.rid_only() for x in top.walk()) if r}

    def _sem(self, n: Node) -> tuple | None:
        """Semantic key: window, role, label (automation id or name) and which occurrence of that
        role+label this is. None for unlabeled elements, which have nothing stable to go by."""
        label = n.aid or n.name
        if not label:
            return None
        k = (n.role, label)
        i = self.seen.get(k, 0)
        self.seen[k] = i + 1
        return (self.wid, n.role, label, i)

    def line_for(self, n: Node, extra: list[str] | None = None, landmark: str = "") -> tuple[str, str]:
        """The id and the observation line for one element: role, label, value and state flags."""
        props = n._props()
        value, toggle, expand = props["value"], props["toggle"], props["expand"]
        sem = self._sem(n) if self.semantic else None
        if sem is not None and self.live is None:
            self.live = self._live_rids(n)
        eid = self.reg.assign(n, self.hwnd, sem, self.taken, self.live)
        aid = _useful_aid(props["aid"])
        label = _q(n.name, 100 if n.role == "text" else 70) if n.name else (f"#{aid}" if aid else "")
        parts = [eid, n.role]
        if label:
            parts.append(label)
        if n.real and n.real != n.name:  # the display hides part of the real name (a hidden file extension)
            parts.append("[file " + _q(n.real, 80) + "]")
            if not self.notes:
                self.notes.append(
                    "file extensions are hidden: [file ...] is a file's real name; a rename box shows the "
                    "name without its extension, so type a new name without one"
                )
        if props["password"]:
            parts.append("= [password hidden]")
        elif n.role == "document" and value is not None:
            parts.append(f"[{len(value)} chars; read({eid}) for text]")
        elif n.role == "hyperlink":
            if value and not n.name:
                parts.append("→ " + _short_url(value))
        elif value is not None and value != n.name and (value or n.role in ("edit", "combobox")):
            parts.append("= " + _q(value, 160))
        flags = [landmark] if landmark else []
        if not props["enabled"]:
            flags.append("disabled")
        if props["focused"]:
            flags.append("focused")
        if toggle in TOGGLE:
            flags.append(TOGGLE[toggle])
        if expand in EXPAND:
            flags.append(EXPAND[expand])
        if props["selected"]:
            flags.append("selected")
        if props["readonly"] and n.role in ("edit", "combobox"):
            flags.append("readonly")
        if "scroll" in props["pats"] and n.role in CONTAINERS:
            flags.append("scrollable")
        if n.offscreen:
            flags.append("offscreen")
        if flags:
            parts.append("[" + " ".join(flags) + "]")
        if extra:
            parts.append("· " + " · ".join(_q(x, 60)[1:-1] for x in extra[:4]))
        if self.bounds or (not label and _is_interactive(n)):
            left, top, right, bottom = n.rect
            parts.append(f"@{(left + right) // 2},{(top + bottom) // 2}")  # the click point
        return eid, " ".join(parts)

    def _take(self) -> bool:
        """Count one more line against the cap; False (and counted as dropped) once the cap is reached."""
        if self.count >= self.max:
            self.dropped += 1
            return False
        self.count += 1
        return True

    def emit(self, n: Node, depth: int, is_root: bool = False) -> list[Line]:
        """Render an element and its children as lines, skipping hidden and decorative elements."""
        if n.role in SKIP and not is_root:
            return []
        hidden = not is_root and not self.offscreen and not n.visible and not n.focused
        if hidden and (_is_interactive(n) or n.role == "text"):
            return []
        # A hidden *container* is still searched: web apps (e.g. Instagram's comment
        # panel) put visible items inside wrappers that report themselves off-screen.
        # Its hidden descendants are filtered one by one, so nothing invisible leaks in.

        if not is_root and _is_interactive(n):
            if not self._take():
                return []
            extra: list[str] = []
            kids: list[Line] = []
            if n.role in LEAFISH:
                self._collect_texts(n, extra, kids, depth + 1)
            else:
                for c in n.children:
                    kids += self.emit(c, depth + 1)
            if self._wrapper_only(n, extra, kids, depth):
                # A list item that only wraps its link/button ("Donate" around a link
                # "Donate"): show the link alone, in the item's place.
                self.count -= 1
                for ln in kids:
                    ln.depth -= 1
                return kids
            eid, text = self.line_for(n, extra)
            self.last_text = n.name
            self.last_was_control = True
            return [Line(depth, eid, text)] + kids

        if not is_root and n.role == "text":
            # A control's label repeated as text right after it adds nothing; two text
            # elements in a row are content, even when equal (the letters of "tell").
            repeat = n.name == self.last_text and self.last_was_control
            if (
                not n.name.strip(_SEPARATORS)
                or repeat
                or (n.parent and n.parent.name == n.name and _is_interactive(n.parent))
            ):
                return []
            if not self._take():
                return []
            eid, text = self.line_for(n)
            self.last_text = n.name
            self.last_was_control = False
            plain = n.name if not (n.offscreen or self.bounds) else None
            return [Line(depth, eid, text, plain)]

        out: list[Line] = []
        mark = n.landmark if not is_root and not hidden and n.role in CONTAINERS else ""
        named_container = not is_root and not hidden and n.role in CONTAINERS and bool(n.name or mark)
        scroll_container = not is_root and not hidden and "scroll" in n.pats and n.role in CONTAINERS
        child_depth = depth + 1 if (named_container or scroll_container) else depth
        for c in n.children:
            out += self.emit(c, child_depth)
        if (
            named_container
            and not mark
            and len(n.name) > 20
            and _covered(n.name, [nm for nm in map(_line_name, (ln.text for ln in out)) if nm])
        ):
            # A row named after its own contents ("Hacker Newsnew | past | ..."): the
            # name repeats the lines below it, so it is a plain wrapper.
            named_container = False
            if not scroll_container:
                for ln in out:
                    ln.depth -= 1
                return out
        if named_container or scroll_container:
            direct = sum(1 for ln in out if ln.depth == child_depth)
            if direct >= 2 and (named_container or len(out) > 3):
                eid, text = self.line_for(n, landmark=mark)
                self.count += 1
                if mark in COLLAPSIBLE and not self.offscreen:
                    out = self._collapse(out, child_depth, eid)
                out = [Line(depth, eid, text)] + out
            else:  # a wrapper around one thing adds nothing; drop it and un-indent
                for ln in out:
                    ln.depth -= 1
        return out

    @staticmethod
    def _wrapper_only(n: Node, extra: list[str], kids: list[Line], depth: int) -> bool:
        """Is n a list item or table cell that adds nothing to what's inside it? It must do
        nothing itself (no pattern, not selected or focused), fold no text of its own,
        and its name must be made of its children's names."""
        if n.role not in WRAPPERS or extra or n.focused or n.selected:
            return False
        if not kids:  # an empty layout cell
            return not n.name and not (n.pats & ACTION_PATTERNS)
        direct = [ln for ln in kids if ln.depth == depth + 1]
        names = [_line_name(ln.text) for ln in direct]
        if not direct or any(nm is None for nm in names):
            return False
        acts = n.pats & ACTION_PATTERNS
        # An item that is itself clickable may go only if clicking it is clicking its link.
        if acts and (
            acts != {"invoke"}
            or any(ln.text.split(" ", 2)[1] not in ("hyperlink", "button") for ln in direct)
        ):
            return False
        return _covered(n.name, names)

    def _collapse(self, out: list[Line], child_depth: int, eid: str) -> list[Line]:
        """Shorten a long navigation/banner/footer/sidebar block to its first entries.
        Kept whole if it holds the focused or selected item."""
        direct = [i for i, ln in enumerate(out) if ln.depth == child_depth]
        if high_mode():  # high mode shows everything; tokens are spent to see the whole window
            return out
        if len(direct) <= COLLAPSE_OVER or any("focused" in ln.text or "selected" in ln.text for ln in out):
            return out
        cut = direct[COLLAPSE_KEEP]
        hidden = len(direct) - COLLAPSE_KEEP
        self.count -= len(out) - cut
        more = Line(child_depth, f"{eid}+more", f"… +{hidden} more: snapshot(root={eid})")
        return out[:cut] + [more]

    def _collect_texts(self, n: Node, extra: list[str], kids: list, depth: int) -> None:
        """Fold a list item's / button's plain text descendants into its own line."""
        for c in n.children:
            if not self.offscreen and not c.visible:
                continue
            foldable = c.role in ("text", "image") or (c.role == "edit" and c.readonly is not False)
            if not foldable and _is_interactive(c):
                kids += self.emit(c, depth)
                continue
            for txt in (c.name, c.value if c.role != "hyperlink" else None):
                if txt and txt not in n.name and txt not in extra:
                    extra.append(txt)
            self._collect_texts(c, extra, kids, depth)


def merge_text(lines: list[Line]) -> list[Line]:
    """Join runs of plain text fragments (web pages split inline code, links...)."""
    out: list[Line] = []
    for ln in lines:
        prev = out[-1] if out else None
        if (
            ln.plain is not None
            and prev is not None
            and prev.plain is not None
            and prev.depth == ln.depth
            and len(prev.plain) + len(ln.plain) < 300
        ):
            a, b = prev.plain, ln.plain
            sep = "" if (b[:1] in _NO_SPACE_BEFORE or a[-1:] in _NO_SPACE_AFTER) else " "
            prev.plain = a + sep + b
            prev.text = f"{prev.eid} text {_q(prev.plain, 160)}"
            continue
        out.append(ln)
    return out


class Registry:
    """Maps UIA elements to short ids that stay stable while the element lives."""

    def __init__(self) -> None:
        """Empty id tables: element keys and semantic keys to ids, ids to entries, and window ids."""
        self.by_key: dict[tuple, str] = {}
        # Semantic keys (window id, role, label, occurrence) -> id. Web apps and WinUI rebuild
        # elements on every re-render, which gives them new UIA runtime ids; the semantic key
        # hands the re-rendered element its old id back, so ids stay the same across reads.
        self.by_sem: dict[tuple, str] = {}
        self.entries: dict[str, Entry] = {}
        self.next = 1
        self.windows: dict[int, str] = {}
        self.window_ids: dict[str, int] = {}
        self.window_meta: dict[int, tuple[str, str, str]] = {}  # hwnd -> (process, class, title)
        self.next_w = 1
        self.lock = threading.RLock()

    @staticmethod
    def _key(n: Node, hwnd: int) -> tuple:
        """An element's identity: its UIA runtime id, or (window, role, name, rectangle) when it has none."""
        rid = n.rid
        return (
            ("rid", hwnd) + tuple(rid)
            if rid
            else ("pos", hwnd, n.role, n.name, n.rect, n.aid, Registry.context(n))
        )

    @staticmethod
    def context(n: Node) -> tuple:
        """Nearest named ancestors disambiguate a stale control from a same-named control elsewhere."""
        if n._context is not None:
            return n._context
        path = []
        current = n
        while current is not None and current._context is None:
            path.append(current)
            current = current.parent
        context = current._context if current is not None else ()
        for child in reversed(path):
            parent = child.parent
            label = (parent.aid or parent.name) if parent is not None else ""
            context = (((parent.role, label),) + context)[:4] if label else context
            child._context = context
        return n._context

    def _entry(self, eid: str, n: Node, hwnd: int) -> Entry:
        """The Entry an id resolves to: the live element plus what actions and checks need from it."""
        props = n._props()
        return Entry(
            eid,
            n.el,
            props["rid"],
            hwnd,
            n.role,
            n.name,
            n.rect,
            props["pats"],
            props["password"],
            props["enabled"],
            props["aid"],
            self.context(n),
        )

    def assign(
        self, n: Node, hwnd: int, sem: tuple | None = None, taken: set | None = None, live: set | None = None
    ) -> str:
        """The element's id. sem: its semantic key, from the renderer; taken: ids already given out
        in the same read; live: runtime ids present in the read. A semantic match only inherits an
        id whose element is gone: an id never moves away from an element that is still there."""
        key = self._key(n, hwnd)
        with self.lock:
            eid = self.by_key.get(key)
            if eid is None and sem is not None:
                old = self.by_sem.get(sem)
                prev = self.entries.get(old) if old else None
                gone = prev is not None and not (prev.rid and live is not None and tuple(prev.rid) in live)
                same_context = prev is not None and prev.aid == n.aid and prev.context == self.context(n)
                if old is not None and gone and same_context and (taken is None or old not in taken):
                    eid = old
                    self.by_key[key] = eid
            if eid is None:
                eid = f"e{self.next}"
                self.next += 1
                self.by_key[key] = eid
            if sem is not None:
                self.by_sem[sem] = eid
            if taken is not None:
                taken.add(eid)
            self.entries[eid] = self._entry(eid, n, hwnd)
            return eid

    def rebind(self, eid: str, n: Node, hwnd: int) -> Entry:
        """Point an existing id at a re-rendered copy of its element (same role and name, new runtime id)."""
        with self.lock:
            self.by_key[self._key(n, hwnd)] = eid
            e = self._entry(eid, n, hwnd)
            self.entries[eid] = e
            return e

    def wid(self, hwnd: int) -> str:
        """A window's short id (w1, w2, ...): a closed window's id is reused by its replacement."""
        with self.lock:
            w = self.windows.get(hwnd)
            if w is None:
                meta = (_proc_of(hwnd).lower(), _class_name(hwnd), _window_text(hwnd))
                w = self._adoptable(meta)
                if w is None:
                    w = f"w{self.next_w}"
                    self.next_w += 1
                self.windows[hwnd] = w
                self.window_ids[w] = hwnd
                self.window_meta[hwnd] = meta
            return w

    def _adoptable(self, meta: tuple[str, str, str]) -> str | None:
        """An app that closed its window and opened a new one (WhatsApp does after a dialog) keeps
        the window id: the id of a dead window of the same app and class, if exactly one fits
        (preferring the same title)."""
        dead = [
            (h, w)
            for w, h in self.window_ids.items()
            if not user32.IsWindow(h) and self.window_meta.get(h, ("",))[:2] == meta[:2]
        ]
        same_title = [p for p in dead if self.window_meta[p[0]][2] == meta[2]]
        if len(same_title) == 1:
            return same_title[0][1]
        # A different title is only the same window if the app has no other window of this kind
        # open (two File Explorer windows must not swap ids).
        alive = [
            h
            for h in self.window_ids.values()
            if user32.IsWindow(h) and self.window_meta.get(h, ("",))[:2] == meta[:2]
        ]
        return dead[0][1] if len(dead) == 1 and not alive else None

    def hwnd(self, wid: str) -> int:
        """The window handle behind a window id."""
        wid = wid.strip()
        if wid in self.window_ids:
            return self.window_ids[wid]
        raise WinsightError(f"Unknown window id {wid!r}. Call list_windows first.")

    def entry(self, eid: str) -> Entry:
        """The entry behind an element id."""
        e = self.entries.get(eid.strip())
        if e is None:
            raise WinsightError(f"Unknown element id {eid!r}. Take a snapshot first.")
        return e


# --------------------------------------------------------------------------
# The engine
# --------------------------------------------------------------------------


@dataclass
class WindowState:
    revision: int = 0
    lines: dict[str, str] = field(default_factory=dict)  # eid -> text


@dataclass
class View:
    """One rendered observation of a window."""

    hwnd: int
    lines: list[Line]
    dropped: int
    address: str | None = None
    notes: list[str] = field(default_factory=list)


def _mouse(hwnd: int, x: int, y: int, button: str = "left", double: bool = False) -> None:
    """Click at a screen point: through winsight-core for windows we can't reach, else with our own input."""
    execution.check()
    if core.routes(hwnd):
        _core_call(core.click, hwnd, x, y, button, double)
    elif button == "right":
        execution.dispatch(auto.RightClick, x, y, waitTime=0.05)
    elif double:
        execution.dispatch(auto.Click, x, y, waitTime=0.01)
        execution.dispatch(auto.Click, x, y, waitTime=0.05)
    else:
        execution.dispatch(auto.Click, x, y, waitTime=0.05)


def _press(hwnd: int, keys: str, repeat: int = 1) -> None:
    """Press keys: through winsight-core for windows we can't reach, else with our own SendInput."""
    execution.check()
    if core.routes(hwnd):
        _core_call(core.keys, hwnd, keys, repeat)
    else:
        inputs.press(keys, repeat=repeat)


def _type(hwnd: int, text: str) -> None:
    """Type text: through winsight-core for windows we can't reach, else with our own SendInput."""
    execution.check()
    if core.routes(hwnd):
        _core_call(core.type_text, hwnd, text)
    else:
        inputs.type_text(text)


def _norm_text(s: str) -> str:
    """Line endings made uniform, so text from an app compares with what was typed."""
    return s.replace("\r\n", "\n").replace("\r", "\n")


def typed_ok(expected: str, shown: str) -> bool:
    """Did the field show what was typed? The typed text must appear in the field's text."""
    return _norm_text(expected) in _norm_text(shown)


def _still_in_front(hwnd: int, done: int, total: int) -> None:
    """Typing goes to whatever window is in front. If the user (or an app) moved focus away mid-way,
    stop before the next keystroke lands somewhere else, and say how much was typed."""
    if core.routes(hwnd) or Engine.in_front(hwnd):
        return
    fg = _foreground()
    now = f"{_proc_of(fg)} {_q(_window_text(fg), 40)}" if fg else "no window"
    raise WinsightError(
        f"focus moved to {now} while typing: {done} of {total} characters were typed, the rest were "
        "not sent. Check the field, then type the rest."
    )


def _type_lines(hwnd: int, text: str) -> None:
    """Type text, sending each newline as an Enter key press. A newline inside a text burst is not
    reliably turned into Enter by the target app, so it is sent as the key it stands for. Focus is
    checked before each part, so text never continues into a window that took focus meanwhile."""
    parts = text.split("\n")
    done = 0
    for i, part in enumerate(parts):
        if part:
            _still_in_front(hwnd, done, len(text))
            _type(hwnd, part)
            done += len(part)
        if i < len(parts) - 1:
            _still_in_front(hwnd, done, len(text))
            _press(hwnd, "enter")
            done += 1


def _field_text(c) -> str | None:
    """What a field shows: its value, else its whole text. None when it shows neither (not a text field)."""
    try:
        vp = c.GetPattern(PID.ValuePattern)
        if vp is not None:
            return vp.Value
    except Exception:  # noqa: BLE001 - a control that can't answer simply isn't checkable
        pass
    try:
        tp = c.GetPattern(PID.TextPattern)
        if tp is not None:
            return tp.DocumentRange.GetText(-1)
    except Exception:  # noqa: BLE001
        pass
    return None


def _take_focus(c) -> None:
    """Give a control keyboard focus and confirm it has it. Typing into a control that did not take
    focus would type into whatever does, so this refuses instead (nothing is sent)."""
    for _ in range(4):
        execution.dispatch(c.SetFocus)
        time.sleep(0.05)
        if c.HasKeyboardFocus:
            return
    raise WinsightError("the element did not take keyboard focus, so nothing was typed. Click it first.")


class Engine:
    def __init__(self) -> None:
        """Id registry, policy, per-window state, settle timing and the cache of live window reads."""
        self.reg = Registry()
        self.policy = Policy()
        core.deny = set(self.policy.deny)
        self.state: dict[int, WindowState] = {}
        self.max_settle = float(os.environ.get("WINSIGHT_SETTLE", "2.5"))
        self.stats = {"settle_event": 0, "settle_poll": 0}
        self.learner = None  # set by the server; records each action's effect
        self._known: dict[int, tuple[str, str]] = {}  # hwnd -> (process, title), for re-binding
        self._trees: dict[
            tuple[int, bool], tuple
        ] = {}  # live copy: (hwnd, onscreen) -> (tree, pids, token, time)

    # ----- windows --------------------------------------------------------

    def describe_window(self, hwnd: int, fg: int | None = None) -> str:
        """One line for a window: id, title, process and flags (focused, minimized, owner)."""
        if user32.IsWindow(hwnd):
            self._known[hwnd] = (_proc_of(hwnd).lower(), _window_text(hwnd))
        fg = _foreground() if fg is None else fg
        flags = []
        if hwnd == fg:
            flags.append("focused")
        if user32.IsIconic(hwnd):
            flags.append("minimized")
        owner = user32.GetWindow(hwnd, GW_OWNER)
        if owner and owner in self.reg.windows:
            flags.append(f"dialog of {self.reg.windows[owner]}")
        f = f" [{' '.join(flags)}]" if flags else ""
        return f"{self.reg.wid(hwnd)} {_q(_window_text(hwnd), 100)} {_proc_of(hwnd)}{f}"

    def list_windows(self) -> str:
        """Every top-level window, one line each, front to back."""
        fg = _foreground()
        rows = [self.describe_window(h, fg) for h in _top_windows()]
        return "\n".join(rows) if rows else "(no windows)"

    def resolve_window(self, spec: str | None) -> int:
        """A window id (w3), a process name (chrome, ChatGPT.exe) or part of a title.
        None means the focused window."""
        if spec is not None and not str(spec).strip():
            raise WinsightError("Empty window argument. Pass a window id from list_windows, or omit it.")
        if not spec:
            hwnd = _foreground()
            if not hwnd:
                raise WinsightError("No window is focused. Pass a window id from list_windows.")
            return hwnd
        spec = spec.strip()
        if re.fullmatch(r"w\d+", spec):
            hwnd = self.reg.hwnd(spec)
            if not user32.IsWindow(hwnd):
                new = self._replacement(hwnd)
                if new is None:
                    raise WinsightError(f"Window {spec} no longer exists. Call list_windows.")
                with self.reg.lock:  # the app recreated its window: keep the id pointing at it
                    self.reg.window_ids[spec] = new
                    self.reg.windows[new] = spec
                return new
            return hwnd
        s = spec.lower()
        wins = _top_windows()
        for test in (
            lambda h: _proc_of(h).lower() in (s, s + ".exe"),
            lambda h: s in _window_text(h).lower(),
        ):
            for h in wins:
                if test(h):
                    return h
        raise WinsightError(f"No open window matches {spec!r}. Call list_windows.")

    def _replacement(self, dead: int) -> int | None:
        """A window that replaced a closed one: the same app with the same title, or the
        app's only window. None if there is no unambiguous replacement."""
        old = self._known.get(dead)
        if not old:
            return None
        proc, title = old
        same_app = [h for h in _top_windows() if _proc_of(h).lower() == proc]
        exact = [h for h in same_app if _window_text(h) == title]
        if len(exact) == 1:
            return exact[0]
        return same_app[0] if len(same_app) == 1 else None

    def _check(self, hwnd: int) -> str:
        """Raise if the window's process is off limits; return the process name."""
        proc = _proc_of(hwnd)
        self.policy.check(proc)
        return proc

    # ----- observation ----------------------------------------------------

    def _content_pids(self, hwnd: int) -> list[int]:
        """The processes that draw this window: its own, plus hosted content (WhatsApp's chat is
        drawn by a WebView2 process, whose changes are announced under that process's id)."""
        pids = {_pid_of(hwnd)}
        found = []

        @WNDENUMPROC
        def cb(h, _):
            """EnumChildWindows callback: collect the process of every child window."""
            found.append(_pid_of(h))
            return True

        user32.EnumChildWindows(hwnd, cb, 0)
        pids.update(found)
        return sorted(pids)

    def forget_live(self, hwnd: int) -> None:
        """Drop the cached reads of a window, so the next look reads it again."""
        for k in [k for k in self._trees if k[0] == hwnd]:
            del self._trees[k]

    def live_tree(self, hwnd: int, onscreen: bool = True) -> Node:
        """The window's element tree, re-read only when it may have changed. The WinEvent watcher
        counts change events per process; while every process drawing the window has announced
        changes before (so silence means "no change") and none has since the last read, the last
        read is still the screen and is reused: a look then costs microseconds instead of a full
        UIA read. A safety re-read happens after LIVE_MAX_AGE seconds. WINSIGHT_LIVE=0 turns it off."""
        w = watcher()
        if w is None or os.environ.get("WINSIGHT_LIVE", "1") == "0":
            return read_window(hwnd, onscreen)
        key = (hwnd, onscreen)
        cached = self._trees.get(key)
        now = time.monotonic()
        if cached is not None:
            tree, pids, token, at = cached
            # One announcing process is enough (Chrome's content window belongs to a helper process
            # that never raises events itself). Reads after an action never come from here: settle()
            # drops the copy first, so an effect is always seen even if an app forgets to announce it.
            if (
                now - at < LIVE_MAX_AGE
                and any(w.trusted(p) for p in pids)
                and not w.changed(pids, token)
                and user32.IsWindow(hwnd)
            ):
                self.stats["live_hits"] = self.stats.get("live_hits", 0) + 1
                return tree
        pids = self._content_pids(hwnd)
        token = w.mark(pids)  # before the read: a change during the read forces the next re-read
        tree = read_window(hwnd, onscreen)
        self._trees[key] = (tree, pids, token, now)
        self.stats["live_misses"] = self.stats.get("live_misses", 0) + 1
        return tree

    def view(
        self,
        hwnd: int,
        root_node: Node | None = None,
        *,
        cap: int = BASE_CAP,
        bounds: bool = False,
        include_offscreen: bool = False,
        browser_ui: bool = False,
        tree: Node | None = None,
    ) -> View:
        """Read a window (or one element's subtree) and render it into observation lines."""
        address = None
        dialogs: list[Node] = []
        if root_node is None:
            tree = tree or self.live_tree(hwnd, onscreen=not include_offscreen)
            root_node = tree
            if not browser_ui and _proc_of(hwnd).lower() in BROWSERS:
                doc = browser_page(hwnd, tree, onscreen=not include_offscreen)
                if doc is not None:
                    root_node = doc
                    address = doc.value  # a web page's document carries its URL
                    dialogs = browser_dialogs(tree, doc)  # the browser's own dialogs, shown with the page
                if not address:
                    address = next(
                        (
                            n.value or ""
                            for n in tree.walk()
                            if n.role == "edit" and "address" in n.name.lower()
                        ),
                        None,
                    )
        r = Renderer(self.reg, hwnd, cap, bounds, include_offscreen)
        if tree is None:
            r.semantic = False  # a separately read subtree can't see which owners are still alive
        single = (
            root_node is not tree
            and (_is_interactive(root_node) or root_node.role == "text")
            and root_node.role != "document"
        )
        lines: list[Line] = []
        for d in dialogs:  # first: a dialog over the page is what matters most
            got = r.emit(d, 0)
            if got and not self._DIALOG_LINE.match(got[0].text.strip()):
                eid, text = r.line_for(d)  # keep its title line, so it reads (and blocks) as a dialog
                got = [Line(0, eid, text)] + [Line(ln.depth + 1, ln.eid, ln.text, ln.plain) for ln in got]
            lines += got
        lines += r.emit(root_node, 0, is_root=not single)
        if single and not lines:  # the root itself must always be shown
            eid, text = r.line_for(root_node)
            lines = [Line(0, eid, text)]
        return View(hwnd, merge_text(lines), r.dropped, address, r.notes)

    _DIALOG_LINE = re.compile(r'^(e\d+) (window|dialog) "([^"]*)"')
    _BUTTON_LINE = re.compile(r'^(e\d+) button "([^"]{1,30})"')

    def _showing(self, eid: str) -> bool:
        """Is this element on screen right now, with an area? Unknown counts as showing, so a real
        dialog is never hidden from the agent by a failed check."""
        e = self.reg.entries.get(eid)
        if e is None:
            return True
        try:
            now = refresh(e.el)
        except Exception:  # noqa: BLE001
            return True
        return now is not None and now.visible and not _empty(now.rect)

    def blockers(self, v: View) -> list[str]:
        """What stands between the agent and the window: dialogs and pop-up windows it owns, and
        dialogs drawn inside it (web apps' "Discard selection?"). Each with its buttons."""
        out = []
        hwnd = v.hwnd
        # Windows this one owns: dialogs and bubbles ("Translate this page?"). Owned popups aren't in the
        # top-level window list, so look among the process's own windows.
        owned = process_windows(_pid_of(hwnd)) if user32.IsWindow(hwnd) else {}
        for h, title in owned.items():
            if h != hwnd and title and user32.GetWindow(h, GW_OWNER) == hwnd and user32.IsWindowVisible(h):
                out.append(f"window {self.reg.wid(h)} {_q(title, 50)} (snapshot {self.reg.wid(h)})")
        title = _window_text(hwnd) if user32.IsWindow(hwnd) else ""
        for i, ln in enumerate(v.lines):
            m = self._DIALOG_LINE.match(ln.text.strip())
            if not m or ln.depth == 0 and i == 0 and m.group(3) == title:
                continue
            if m.group(2) == "window" and m.group(3) == title:
                # The app's own content window, named like the app (Settings, Calculator: an inner window
                # inside the ApplicationFrameHost frame). A dialog has its own title.
                continue
            if not self._showing(m.group(1)):
                continue  # a dialog that closed but whose element the app keeps around, hidden
            buttons = []
            for later in v.lines[i + 1 : i + 25]:
                if later.depth <= ln.depth:
                    break
                b = self._BUTTON_LINE.match(later.text.strip())
                if b:
                    buttons.append(f"[{b.group(1)} {b.group(2)}]")
            out.append(f"dialog {m.group(1)} {_q(m.group(3), 50)} " + " ".join(buttons[:4]))
        if not out and user32.IsWindow(hwnd) and not user32.IsWindowEnabled(hwnd):
            out.append("the window is disabled: a modal dialog of this app is open (list_windows)")
        return [s.strip() for s in out]

    def situation(self, v: View) -> str:
        """One line on top of every look: what has the keyboard, and what blocks the window."""
        parts = []
        focus = next(
            (
                ln.text.strip()
                for ln in v.lines
                if "focused" in ln.text.rsplit("[", 1)[-1]
                and ln.text.split(" ", 2)[1:2]
                and ln.text.split(" ", 2)[1] in INTERACTIVE - {"document"}
            ),
            "",
        )
        if focus:
            parts.append("focus " + re.sub(r"\s*\[[^\]]*\]$", "", focus)[:80])
        parts += ["BLOCKING " + b for b in self.blockers(v)]
        parts += v.notes
        return ("situation: " + " · ".join(parts)) if parts else ""

    def _format(self, v: View, rev: int, shown: int, scope: str = "") -> str:
        """The text of an observation: window header, situation line, address bar, then the element lines."""
        head = self.describe_window(v.hwnd)
        lines = v.lines[:shown]
        hidden = len(v.lines) - len(lines) + v.dropped
        out = [f"{head}{scope} rev {rev} · {len(lines)} elements"]
        sit = self.situation(v)
        if sit:
            out.append(sit)
        if v.address is not None:
            out.append(
                f"address: {v.address[:120]} (browser toolbar hidden; snapshot(browser_ui=true) to show)"
            )
        out += [" " * min(ln.depth, 4) + ln.text for ln in lines]
        if not lines:
            out.append(
                "(no accessible elements. The app may draw its own UI, or it is still loading. "
                "Retry once, then use screenshot.)"
            )
        if hidden:
            out.append(
                f"… {hidden} more elements not shown. Use find(query), snapshot(root=<container id>), "
                "or raise max_elements."
            )
        return "\n".join(out)

    def _remember(self, v: View) -> int:
        """Keep this observation's lines so the next one can report what changed; returns its revision."""
        st = self.state.setdefault(v.hwnd, WindowState())
        st.revision += 1
        st.lines = {ln.eid: ln.text for ln in v.lines}
        return st.revision

    def snapshot(
        self,
        window: str | None = None,
        root: str | None = None,
        max_elements: int | None = None,
        bounds: bool = False,
        include_offscreen: bool = False,
        browser_ui: bool = False,
    ) -> str:
        """The snapshot tool: an observation of a window, or of one element's subtree (root)."""
        if max_elements is None:
            max_elements = 600 if high_mode() else 150
        if root is not None:
            if not root.strip():
                raise WinsightError("Empty root argument. Pass an element id, or omit root.")
            entry = self._live(root)
            if window and entry.hwnd != self.resolve_window(window):
                raise WinsightError(f"{root} belongs to another window; take a snapshot of {window}.")
            self._check(entry.hwnd)
            node = read_tree(entry.el)
            v = self.view(entry.hwnd, node, bounds=bounds, include_offscreen=include_offscreen)
            st = self.state.get(entry.hwnd)
            return self._format(v, st.revision if st else 0, max_elements, f" subtree {root}")
        hwnd = self.resolve_window(window)
        self._check(hwnd)
        try:
            v = self.view(hwnd, bounds=bounds, include_offscreen=include_offscreen, browser_ui=browser_ui)
        except WinsightError as e:
            if not high_mode():
                raise
            # High mode: the element tree is unreadable, but the screen still shows text.
            return f"{self.describe_window(hwnd)}\n(element list unavailable: {e})\n" + self._ocr_section(
                hwnd
            )
        rev = self._remember(v)
        out = self._format(v, rev, max_elements)
        if high_mode() and self._thin(v):
            out += "\n" + self._ocr_section(hwnd)
        return out

    @staticmethod
    def _thin(v: View) -> bool:
        """Too few usable elements to work with: the app likely draws its own UI."""
        usable = sum(1 for ln in v.lines if ln.text.split(" ", 2)[1:2] not in (["pane"], ["group"], ["text"]))
        return usable < 8

    def _ocr_section(self, hwnd: int, query: str | None = None, limit: int = 120) -> str:
        """Text read from the window's pixels (Windows OCR), one line each with a click position."""
        from . import ocr

        try:
            lines = ocr.window_text(hwnd)
        except Exception as e:
            return f"(text on screen unavailable: {e})"
        if query:
            q = _fold(query)
            lines = [ln for ln in lines if q in _fold(ln[0])]
        if not lines:
            return "text on screen (OCR): nothing" + (f" matching {query!r}" if query else "")
        rows = [f"ocr {_q(t, 80)} @{x},{y}" for t, x, y in lines[:limit]]
        more = f"\n… {len(lines) - limit} more lines" if len(lines) > limit else ""
        return (
            "text on screen (OCR, read from pixels; click one with click_at x,y):\n" + "\n".join(rows) + more
        )

    def ocr(self, window: str | None = None, query: str | None = None) -> str:
        """The text a person can see in a window, with click positions. Works for apps whose
        controls are invisible to UI Automation."""
        hwnd = self.resolve_window(window)
        self._check(hwnd)
        return f"{self.describe_window(hwnd)}\n" + self._ocr_section(hwnd, query)

    def click_at(
        self, x: int, y: int, window: str | None = None, button: str = "left", double: bool = False
    ) -> str:
        """Click a screen position (from ocr or bounds), with the same safety as element clicks:
        the window is brought forward first, and a point outside it is refused."""
        hwnd = self.resolve_window(window)
        proc = self._check(hwnd)
        if button == "right":
            self.policy.check_input(proc, "right_click")
        top = self.top_hwnd(hwnd)
        before, before_fg = self._windows_near(hwnd), _foreground()
        self.activate(top)
        deadline = time.time() + 0.3
        while not self._point_in(top, x, y) and time.time() < deadline:
            time.sleep(0.03)
        if not self._point_in(top, x, y):
            raise WinsightError(
                f"{x},{y} is not inside window {self.reg.wid(hwnd)} on screen, so it was not "
                "clicked. Take a fresh ocr or snapshot: the window may have moved."
            )
        _mouse(top, x, y, button, double)
        audit("click_at", window=self.reg.wid(hwnd), x=x, y=y, button=button)
        return self.observe_after(
            hwnd, before, before_fg, f"ok: {'double-' if double else ''}{button} click at {x},{y}"
        )

    def find(
        self, query: str, window: str | None = None, role: str | None = None, max_results: int | None = None
    ) -> str:
        """The find tool: elements anywhere in a window (scrolled-out too) whose name, id or value matches."""
        if max_results is None:
            max_results = 60 if high_mode() else 25
        hwnd = self.resolve_window(window)
        self._check(hwnd)
        tree = read_window(hwnd, onscreen=False)  # find also searches scrolled-out parts
        q = _fold(query or "")
        if not q and not role:
            raise WinsightError("find needs a query, a role, or both.")
        r = Renderer(self.reg, hwnd, 10**6, False, True)
        hits: list[tuple[int, int, str]] = []
        for i, n in enumerate(tree.walk()):
            if n is tree or n.role in SKIP:
                continue
            if role and n.role != role.lower():
                continue
            hay = _fold(" ".join(x for x in (n.name, n.aid, "" if n.password else (n.value or "")) if x))
            if q and q not in hay:
                continue
            rank = (0 if n.visible else 2) + (0 if _is_interactive(n) else 1)
            _, text = r.line_for(n)
            ctx = n.parent
            while ctx is not None and not ctx.name:
                ctx = ctx.parent
            where = f"  (in {ctx.role} {_q(ctx.name, 50)})" if ctx is not None and ctx is not tree else ""
            hits.append((rank, i, text + where))
        hits.sort()
        head = self.describe_window(hwnd)
        if not hits:
            miss = f"{head}\nno elements match {query!r}" + (f" with role {role}" if role else "")
            if high_mode() and query and not role:  # the text may be drawn, not exposed as an element
                miss += "\n" + self._ocr_section(hwnd, query, limit=20)
            return miss
        more = f"\n… {len(hits) - max_results} more matches" if len(hits) > max_results else ""
        return f"{head}\n" + "\n".join(h[2] for h in hits[:max_results]) + more

    def read(self, eid: str, max_chars: int = 4000) -> str:
        """The read tool: an element's full text (its value, its text pattern, or the names inside it)."""
        e = self._live(eid)
        self._check(e.hwnd)
        if e.password:
            raise WinsightError("That is a password field; its contents are never read.")
        c = control(e.el)
        text = None
        if "value" in e.pats:
            text = c.GetPattern(PID.ValuePattern).Value
        if not text and "text" in e.pats:
            try:
                text = c.GetPattern(PID.TextPattern).DocumentRange.GetText(max_chars + 1)
            except Exception:
                text = None
        if not text:
            parts: list[str] = []
            for n in read_tree(e.el).walk():
                if n.name and (not parts or parts[-1] != n.name):
                    parts.append(n.name)
            text = "\n".join(parts)
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        more = f"\n…(truncated, {len(text) - max_chars} more chars)" if len(text) > max_chars else ""
        return f"{eid} {e.role} {_q(e.name, 80)}:\n{text[:max_chars]}{more}"

    # ----- waiting and change reporting ----------------------------------

    def _view_unless_gone(self, hwnd: int) -> View | None:
        """A window can close between the IsWindow check and the read: that is 'gone', not an error."""
        try:
            return self.view(hwnd)
        except (
            WinsightError,
            comtypes.COMError,
        ):  # UI Automation raises COMError for a window that just closed
            if user32.IsWindow(hwnd):
                raise
            return None

    def settle(self, hwnd: int, max_wait: float | None = None) -> View | None:
        """Wait until the window's rendering stops changing (or max_wait passes)."""
        max_wait = self.max_settle if max_wait is None else max_wait
        self.forget_live(hwnd)  # after an action: always a real read
        time.sleep(0.12)
        t0 = time.time()
        prev = None
        v = None
        w = watcher()
        pid = _pid_of(hwnd)
        if w is not None and w.trusted(pid):
            # The app announces its changes: read once it has been quiet for a moment,
            # and read again only if it changed during that read.
            while True:
                if not user32.IsWindow(hwnd):
                    return None
                while w.quiet_for(pid) < QUIET and time.time() - t0 < max_wait:
                    time.sleep(0.02)
                token = w.mark([pid])
                v = self._view_unless_gone(hwnd)
                if v is None:
                    return None
                if not w.changed([pid], token) or time.time() - t0 > max_wait:
                    self.stats["settle_event"] += 1
                    return v
        self.stats["settle_poll"] += 1
        while True:
            if not user32.IsWindow(hwnd):
                return None
            v = self._view_unless_gone(hwnd)
            if v is None:
                return None
            fp = tuple(ln.text for ln in v.lines)
            if fp == prev or time.time() - t0 > max_wait:
                return v
            prev = fp
            time.sleep(0.15)

    def _diff(self, v: View, limit: int = 40) -> str:
        """What changed since the last observation of this window: added and removed lines, or a full view."""
        st = self.state.get(v.hwnd)
        wid = self.reg.wid(v.hwnd)
        if st is None or not st.lines:
            rev = self._remember(v)
            return self._format(v, rev, limit)
        new = {ln.eid: ln.text for ln in v.lines}
        old = st.lines
        added = [new[e] for e in new if e not in old]
        removed = [old[e] for e in old if e not in new]
        changed = [new[e] for e in new if e in old and old[e] != new[e]]
        rev = self._remember(v)
        total = len(added) + len(removed) + len(changed)
        if total > max(15, 0.6 * len(new)):
            return "(most of the window changed)\n" + self._format(v, rev, min(60, limit + 20))
        head = f"{wid} rev {rev} · "
        blocking = ["BLOCKING " + b for b in self.blockers(v)]
        if total == 0:
            return "\n".join([head + "no visible change"] + blocking)
        lines = [head + f"{total} change(s):"] + blocking
        lines += ["~ " + t for t in changed[:limit]]
        lines += ["+ " + t for t in added[:limit]]
        lines += ["- " + t.split(" [")[0] for t in removed[: limit // 2]]
        cut = max(0, len(changed) - limit) + max(0, len(added) - limit) + max(0, len(removed) - limit // 2)
        if cut:
            lines.append(f"… {cut} more changes; snapshot for the full view")
        return "\n".join(lines)

    def observe_after(self, hwnd: int, before: list[int], before_fg: int, note: str) -> str:
        """The report after an action: what changed in the window, which windows opened, where focus went."""
        out = [note]
        v = self.settle(hwnd)
        after = self._windows_near(hwnd)
        fg = _foreground()
        new = [h for h in after if h not in before]
        for h in new:  # windows that open minimized or behind are brought forward
            if user32.IsIconic(h):
                execution.dispatch(user32.ShowWindow, h, SW_RESTORE)
        proc = _proc_of(hwnd) if user32.IsWindow(hwnd) else None
        for h in new[:2]:
            if self.policy.blocked(_proc_of(h)):
                out.append(
                    f"new window {self.describe_window(h, fg)}: blocked by policy "
                    "(e.g. a passkey/Windows Security prompt). Ask the user to complete it."
                )
                continue
            nv = self.settle(h, 1.5)
            if nv:
                out.append("new window:\n" + self._format(nv, self._remember(nv), 50))
        if v is None:
            same = [h for h in new if proc is None or _proc_of(h) == proc]
            msg = f"window {self.reg.windows.get(hwnd, '?')} closed."
            if not same:
                msg += f" Focused now: {self.describe_window(fg, fg) if fg else 'nothing'}"
            else:
                msg += f" It was replaced by {self.reg.wid(same[0])} (shown above)."
            out.append(msg)
            return "\n".join(out)
        if fg and fg != hwnd and fg != before_fg and fg not in new:
            fv = self.settle(fg, 1.5)
            if fv and not self.policy.blocked(_proc_of(fg)):
                out.append("focus moved to an existing window:\n" + self._diff(fv))
        out.append(self._diff(v))
        return "\n".join(out)

    # ----- element resolution ---------------------------------------------

    def _live(self, eid: str) -> Entry:
        """The entry behind an element id, re-bound to its re-rendered copy if the original is gone."""
        if not eid or not eid.strip():
            raise WinsightError("Empty element id.")
        e = self.reg.entry(eid)
        live = refresh(e.el)
        # Some frameworks (WinUI) recycle an element object for different controls: a dialog's "OK"
        # becomes a tab's "Close Tab" under the same runtime id. A named element whose name changed
        # is therefore a different control, never the one the id was given for.
        renamed = (
            live is not None
            and bool(e.rid)
            and tuple(live.rid or ()) == tuple(e.rid)
            and bool(e.name)
            and live.name != e.name
            and e.role in _NAMED_IDENTITY
        )
        # A tabbed app keeps each tab's editor alive but hidden (no size): the visible tab's twin is
        # the one meant. A scrolled-out element keeps its size, so it is not mistaken for one.
        hidden = live is not None and not live.visible and _empty(live.rect)
        if (
            live is not None
            and not renamed
            and not hidden
            and live.role == e.role
            and (tuple(live.rid or ()) == tuple(e.rid or ()) if e.rid else live.name == e.name)
        ):
            # Re-read values when using the id; never trust a recycled native handle's mere existence.
            live.parent = None
            updated = self.reg.rebind(eid, live, e.hwnd)
            updated.context = e.context
            return updated
        # Web apps rebuild elements on re-render; re-bind if exactly one twin is live.
        if user32.IsWindow(e.hwnd) and e.name:
            twins = [
                n
                for n in read_window(e.hwnd).walk()
                if n.role == e.role
                and n.name == e.name
                and n.visible
                and (not e.aid or n.aid == e.aid)
                and (not e.context or self.reg.context(n) == e.context)
            ]
            if len(twins) == 1:
                return self.reg.rebind(eid, twins[0], e.hwnd)
        if renamed:
            raise WinsightError(
                f"{eid} was {e.role} {_q(e.name, 40)}, but that element is now {live.role} "
                f"{_q(live.name, 40)}: the app reused it for another control, so nothing was done. "
                "Take a new snapshot."
            )
        if hidden:
            raise WinsightError(
                f"{eid} is hidden now (another tab or page is showing), so nothing was done. Take a new "
                "snapshot for the element that is showing."
            )
        raise WinsightError(
            f"{eid} is stale (that element no longer exists). Take a new snapshot, "
            "or use run() with a role/name selector, which survives re-renders."
        )

    # ----- actions -------------------------------------------------------

    @staticmethod
    def in_front(hwnd: int) -> bool:
        """Is this window (or a dialog/popup it owns) the one that receives keyboard input?"""
        fg = _foreground()
        if not fg:
            return False
        root = lambda h: user32.GetAncestor(h, 3) or h  # GA_ROOTOWNER
        return fg == hwnd or root(fg) == root(hwnd)

    def activate(self, hwnd: int, wait: float = 1.0) -> bool:
        """Bring a window to the front and confirm it got there. Windows' focus-stealing
        protection can silently refuse SetForegroundWindow, so this retries by attaching
        to the foreground thread's input (allowed) and checks the result."""
        execution.check()
        if user32.IsIconic(hwnd):
            execution.dispatch(user32.ShowWindow, hwnd, SW_RESTORE)
        if self.in_front(hwnd):
            return True
        if core.routes(hwnd):
            try:
                core.front(hwnd)
            except core.CoreError:
                pass
            deadline = time.time() + wait
            while time.time() < deadline and not self.in_front(hwnd):
                time.sleep(0.03)
            return self.in_front(hwnd)
        try:
            execution.dispatch(auto.ControlFromHandle(hwnd).SetActive, waitTime=0.05)
        except Exception:
            execution.dispatch(user32.SetForegroundWindow, hwnd)
        deadline = time.time() + wait
        attached = False
        while time.time() < deadline:
            if self.in_front(hwnd):
                return True
            if not attached:
                attached = True
                me = kernel32.GetCurrentThreadId()
                fg_thread = user32.GetWindowThreadProcessId(_foreground(), None)
                if fg_thread and fg_thread != me and user32.AttachThreadInput(me, fg_thread, True):
                    try:
                        user32.BringWindowToTop(hwnd)
                        execution.dispatch(user32.SetForegroundWindow, hwnd)
                        execution.dispatch(user32.SetFocus, hwnd)
                    finally:
                        user32.AttachThreadInput(me, fg_thread, False)
            time.sleep(0.05)
        return self.in_front(hwnd)

    def require_front(self, hwnd: int) -> None:
        """Keys and typed text go to whichever window is in front, so never send them
        unless the target is that window."""
        if not self.activate(hwnd):
            fg = _foreground()
            now = self.describe_window(fg) if fg else "no window"
            raise WinsightError(
                f"{self.reg.wid(hwnd)} could not be brought to the front (Windows refused the focus "
                f"change; {now} is in front), so nothing was typed. Click the window, or ask the user "
                "to bring it forward, then retry."
            )

    @staticmethod
    def top_hwnd(hwnd: int) -> int:
        """The top-level window a window belongs to."""
        return user32.GetAncestor(hwnd, 2) or hwnd  # GA_ROOT

    @staticmethod
    def _point_in(top: int, x: int, y: int) -> bool:
        """Does a click at (x, y) reach this top-level window (not another one above it,
        or whatever is behind it)?"""
        rc = wintypes.RECT()
        user32.GetWindowRect(top, ctypes.byref(rc))
        if not (rc.left <= x < rc.right and rc.top <= y < rc.bottom):
            return False
        hit = user32.WindowFromPoint(wintypes.POINT(x, y))
        return bool(hit) and (user32.GetAncestor(hit, 2) or hit) == top

    def _physical_click(self, e: Entry, button: str = "left", double: bool = False) -> None:
        """Click an element with the mouse: bring it into view, wait until it stops moving, and check that
        nothing covers it."""
        c = control(e.el)
        rect = c.BoundingRectangle
        if rect.width() <= 0 or rect.height() <= 0 or c.IsOffscreen:
            sip = c.GetPattern(PID.ScrollItemPattern)
            if sip:
                execution.dispatch(sip.ScrollIntoView, waitTime=0)
                time.sleep(0.15)
                rect = c.BoundingRectangle
        if rect.width() <= 0 or rect.height() <= 0:
            raise WinsightError(f"{e.eid} has no on-screen position to click.")
        # A page may still be moving (smooth scrolling, a layout settling in). Clicking
        # where the target *was* hits something else, so wait until it stops moving.
        # Two unchanged samples in a row: one can fall between animation frames.
        deadline = time.time() + 1.0
        still = 0
        while time.time() < deadline and still < 2:
            time.sleep(0.04)
            now = c.BoundingRectangle
            same = (now.left, now.top, now.right, now.bottom) == (
                rect.left,
                rect.top,
                rect.right,
                rect.bottom,
            )
            still = still + 1 if same else 0
            rect = now
        top = self.top_hwnd(e.hwnd)
        # Bring the window forward *before* hit-testing: a background window covered by
        # another one is fine to click once it is in front.
        self.activate(top)
        x, y = rect.xcenter(), rect.ycenter()
        deadline = time.time() + 0.3  # raising a window takes a frame or two
        while not self._point_in(top, x, y) and time.time() < deadline:
            time.sleep(0.03)
        if not self._point_in(top, x, y):
            # Scrolled out of its window, or still covered (e.g. Windows refused to bring
            # it forward): a click there would land on some other window. Bring the
            # target into view once; otherwise refuse.
            sip = c.GetPattern(PID.ScrollItemPattern)
            if sip:
                execution.dispatch(sip.ScrollIntoView, waitTime=0)
                time.sleep(0.25)
                rect = c.BoundingRectangle
                x, y = rect.xcenter(), rect.ycenter()
            if not self._point_in(top, x, y):
                raise WinsightError(
                    f"{e.eid} is not inside its window on screen (scrolled away or "
                    "covered), so it was not clicked. Scroll it into view first."
                )
        _mouse(top, x, y, button, double)

    @staticmethod
    def _invoke_nonblocking(c) -> None:
        """Invoke can block until a modal dialog it opens is closed; don't wait for that."""
        if isinstance(c, core.CoreControl):  # the core bounds its own Invoke
            try:
                execution.dispatch(c.GetPattern(PID.InvokePattern).Invoke)
            except core.CoreError as ex:
                raise ActionUncertainError(
                    f"Invoke completion is uncertain: {ex}. Input may already have been sent; "
                    "no click fallback was issued. Check before resending."
                ) from None
            return
        err: list[BaseException] = []
        dispatched = threading.Event()
        context = contextvars.copy_context()

        def run():
            """Invoke on its own thread with its own COM apartment, so a modal dialog can't block winsight."""
            try:
                with auto.UIAutomationInitializerInThread():
                    pattern = c.GetPattern(PID.InvokePattern)
                    execution.check()
                    dispatched.set()
                    pattern.Invoke(waitTime=0)
            except BaseException as ex:  # noqa: BLE001
                err.append(ex)

        t = threading.Thread(target=lambda: context.run(run), daemon=True)
        t.start()
        t.join(1.5)
        if err:
            if dispatched.is_set():
                raise ActionUncertainError(
                    f"Invoke completion is uncertain: {err[0]}. Input may already have been sent; "
                    "no click fallback was issued. Check before resending."
                )
            raise WinsightError(f"Invoke failed: {err[0]}")

    @staticmethod
    def _in_combo(c, e: Entry | None = None) -> bool:
        """Is this field (or its parent) a combo box? Decided from winsight's own tree where it can be:
        the element's role and its nearest named ancestor work the same through UI Automation and the
        native core (whose controls don't offer UI Automation's parent walk)."""
        if e is not None:
            if e.role == "combobox":
                return True
            ctx = getattr(e, "context", None) or ()
            if ctx and ctx[0][0] == "combobox":
                return True
        try:
            if c.ControlTypeName == "ComboBoxControl":
                return True
            parent = c.GetParentControl()
            return parent is not None and parent.ControlTypeName == "ComboBoxControl"
        except Exception:  # noqa: BLE001 - unknown means "not known to be one"
            return False

    @staticmethod
    def _revealed(hwnd: int) -> int:
        """How many menu/list/tree items are showing: used to tell whether something opened."""
        try:
            tree = read_window(hwnd)
        except WinsightError:
            return -1
        return sum(1 for n in tree.walk() if n.role in ("menuitem", "listitem", "treeitem") and n.visible)

    def perform(self, e: Entry, action: str, value: str | None = None) -> str:
        """Execute one action on a resolved element. Returns how it was done."""
        execution.check()
        action = action.lower().strip()
        proc = self._check(e.hwnd)
        self.policy.check_input(proc, action)
        top = self.top_hwnd(e.hwnd)
        c = control(e.el)
        audit(
            "act",
            element=e.eid,
            role=e.role,
            name=e.name,
            action=action,
            value="[hidden]" if e.password else value,
            process=proc,
        )
        how = action
        if action == "click":
            try:
                web = (c.FrameworkId or "").lower() == "chrome"
            except Exception:
                web = False
            item = (
                e.role in ("listitem", "treeitem", "dataitem") and "select" in e.pats and "invoke" in e.pats
            )
            if item and not web:
                # An item's Invoke is its default action, which is often what a double click does: File
                # Explorer opens the file. A click must do what a real single click does there (select and
                # focus in Explorer, launch in a Start-menu result), so it is a real click. If the item
                # can't be clicked on screen, it is selected and focused, never opened.
                try:
                    self._physical_click(e)
                    how = "mouse-clicked (an item's Invoke would open it)"
                except WinsightError:
                    execution.dispatch(c.GetPattern(PID.SelectionItemPattern).Select, waitTime=0)
                    try:
                        execution.dispatch(c.SetFocus)
                    except comtypes.COMError:
                        pass  # selection is what was asked; focus helps the keys that follow
                    how = "selected (not on screen to click)"
            elif "invoke" in e.pats:
                try:
                    self._invoke_nonblocking(c)
                    how = "invoked"
                except ActionUncertainError:
                    raise  # an error after dispatch is not permission to click Send a second time
                except (WinsightError, comtypes.COMError) as ex:
                    # Fallback chain. Invoke on a dialog's button often errors *because it worked*:
                    # the dialog closed under it (COMError 0x80040201). Only an element that is
                    # still there, on screen and enabled gets a physical click: never click twice.
                    time.sleep(0.15)
                    now = refresh(e.el) if user32.IsWindow(e.hwnd) else None
                    if now is None or not now.visible or not now.enabled:
                        how = "invoked (its window or element closed: the action took effect)"
                    else:
                        self._physical_click(e)
                        how = f"mouse-clicked (Invoke failed: {str(ex)[:60]})"
            elif web:
                # Web pages act on real mouse events: UIA Select/Toggle on a web row or checkbox only
                # changes accessibility state, so the page's click handler (opening a chat) never runs.
                self._physical_click(e)
                how = "mouse-clicked (web content)"
            elif "toggle" in e.pats:
                execution.dispatch(c.GetPattern(PID.TogglePattern).Toggle, waitTime=0)
                how = "toggled"
            elif "select" in e.pats and e.role in (
                "listitem",
                "tabitem",
                "treeitem",
                "radiobutton",
                "dataitem",
            ):
                execution.dispatch(c.GetPattern(PID.SelectionItemPattern).Select, waitTime=0)
                how = "selected"
            elif "expand" in e.pats:
                p = c.GetPattern(PID.ExpandCollapsePattern)
                was = p.ExpandCollapseState
                pid = _pid_of(e.hwnd)
                verify = was != 1 and e.role != "splitbutton"
                before_w = set(process_windows(pid))
                before_items = self._revealed(top) if verify else 0
                execution.dispatch(p.Collapse if was == 1 else p.Expand, waitTime=0)
                how = "collapsed" if was == 1 else "expanded"
                if verify:
                    # Some apps report ExpandCollapse but ignore it. Verify by what is on
                    # screen (new popup window, or more menu/list items), never by the
                    # reported state alone: a menu that did open must not be clicked shut.
                    time.sleep(0.3)
                    try:
                        same_state = p.ExpandCollapseState == was
                    except Exception:
                        same_state = True
                    if (
                        same_state
                        and set(process_windows(pid)) == before_w
                        and self._revealed(top) <= before_items
                    ):
                        self._physical_click(e)
                        how = "mouse-clicked (Expand was ignored)"
            else:
                self._physical_click(e)
                how = "mouse-clicked"
        elif action in ("mouse_click", "physical_click"):
            self._physical_click(e)
        elif action == "double_click":
            self._physical_click(e, double=True)
        elif action == "right_click":
            self._physical_click(e, button="right")
        elif action == "hover":
            r = c.BoundingRectangle
            execution.dispatch(user32.SetCursorPos, r.xcenter(), r.ycenter())
            time.sleep(0.05)
        elif action == "focus":
            # Verify, never assume: browsers ignore focus requests for a background
            # window, and pages can move focus elsewhere right away.
            self.require_front(top)
            focused = False
            for _ in range(4):
                execution.dispatch(c.SetFocus)
                time.sleep(0.05)
                now = refresh(e.el)
                if now is not None and now.focused:
                    focused = True
                    break
            if not focused:
                if isinstance(e.el, core.CoreEl):
                    f = core.focused()
                    where = f"{f['role']} {_q(f.get('name'), 40)}" if f else "nothing"
                else:
                    f = auto.GetFocusedControl()
                    where = f"{f.ControlTypeName[:-7].lower()} {_q(f.Name, 40)}" if f else "nothing"
                raise WinsightError(
                    f"{e.eid} did not take keyboard focus (focus is on {where}). Try clicking it instead."
                )
            how = "focused, verified"
        elif action in ("set_value", "fill"):
            if value is None:
                raise WinsightError("set_value needs a value.")
            p = c.GetPattern(PID.ValuePattern) if "value" in e.pats else None
            verified = False
            # Web content (browsers, Electron, WebView2 apps): a programmatic value never reaches the
            # page's own state (React and similar), which quietly puts the old text back. Type real keys.
            try:
                web = (c.FrameworkId or "").lower() == "chrome"
            except Exception:
                web = False
            # A field inside a combo box (a Save or Open dialog's file name) tells its owner about edits only
            # when they are typed: a programmatic value shows in the box and reads back as set, and the
            # dialog then acts on its old name. Such a field is typed, like web content.
            if p is not None and not p.IsReadOnly and not web and not self._in_combo(c, e):
                execution.dispatch(p.SetValue, value, waitTime=0)
                time.sleep(0.05)
                verified = _norm(p.Value) == _norm(value) or e.password
                how = "set via ValuePattern, verified" if verified else how
            if not verified:
                self.require_front(top)
                _take_focus(c)
                _press(top, "ctrl+a")
                _type_lines(top, value)
                shown = None if e.password else _field_text(c)
                if shown is not None and _norm(shown) != _norm(value):
                    raise WinsightError(
                        f"typed into {e.eid}, but the field shows {_q(shown, 80)}, not the value. Check it "
                        "before retrying."
                    )
                how = "typed (select-all + type)" + (", verified" if shown is not None else "")
        elif action == "type":
            if value is None:
                raise WinsightError("type needs a value.")
            self.activate(top)
            _take_focus(c)
            _type_lines(top, value)
            shown = _field_text(c)
            if shown is not None and not typed_ok(value, shown):
                raise WinsightError(
                    f"typed into {e.eid}, but the field shows {_q(shown, 80)}, not the text. The text is "
                    "not in the field: check it before retrying."
                )
            how = how if shown is not None else "typed (the field exposes no text to check)"
        elif action == "toggle":
            execution.dispatch(c.GetPattern(PID.TogglePattern).Toggle, waitTime=0)
        elif action == "select":
            if value and e.role == "combobox":
                how = self._select_option(c, value)
            elif "select" in e.pats:
                execution.dispatch(c.GetPattern(PID.SelectionItemPattern).Select, waitTime=0)
            else:
                raise WinsightError(f"{e.eid} ({e.role}) cannot be selected.")
        elif action in ("expand", "collapse"):
            p = c.GetPattern(PID.ExpandCollapsePattern)
            if not p:
                raise WinsightError(f"{e.eid} ({e.role}) cannot expand or collapse.")
            execution.dispatch(p.Expand if action == "expand" else p.Collapse, waitTime=0)
        elif action == "scroll":
            how = self._scroll(c, (value or "down").lower())
        elif action == "scroll_into_view":
            p = c.GetPattern(PID.ScrollItemPattern)
            if not p:
                raise WinsightError(f"{e.eid} does not support scroll_into_view.")
            execution.dispatch(p.ScrollIntoView, waitTime=0)
        else:
            raise WinsightError(
                f"Unknown action {action!r}. Use click, double_click, right_click, hover, focus, "
                "set_value, type, toggle, select, expand, collapse, scroll, scroll_into_view."
            )
        return how

    def act(self, eid: str, action: str, value: str | None = None) -> str:
        """The act tool: do one action on an element and report what it changed."""
        e = self._live(eid)
        before, before_fg = self._windows_near(e.hwnd), _foreground()
        pending = self.learner.begin(action, e, None) if self.learner else None
        how = self.perform(e, action, value)
        out = self.observe_after(e.hwnd, before, before_fg, f"ok: {action} {eid} ({how})")
        if pending is not None:
            try:
                self.learner.complete(pending)
            except Exception:
                pass
        return out

    @staticmethod
    def _windows_near(hwnd: int) -> list[int]:
        """Top-level windows plus the popups of hwnd's process (menus, flyouts)."""
        wins = _top_windows()
        if user32.IsWindow(hwnd):
            wins += [h for h in process_windows(_pid_of(hwnd)) if h not in wins]
        return wins

    def _select_option(self, c, value: str) -> str:
        """Pick an option of a combo box by its text: open the list, select the best match, close it."""
        ec = c.GetPattern(PID.ExpandCollapsePattern)
        if ec:
            execution.dispatch(ec.Expand, waitTime=0)
            time.sleep(0.2)
        target = _fold(value)
        best = None
        for n in read_tree(c.Element).walk():
            if n.role == "listitem" and _fold(n.name) == target:
                best = n
                break
            if best is None and n.role == "listitem" and target in _fold(n.name):
                best = n
        if best is None:
            if ec:
                execution.dispatch(ec.Collapse, waitTime=0)
            raise WinsightError(f"No option matching {value!r}.")
        execution.dispatch(control(best.el).GetPattern(PID.SelectionItemPattern).Select, waitTime=0)
        if ec:
            try:
                execution.dispatch(ec.Collapse, waitTime=0)
            except Exception:
                pass
        return f"selected option {best.name!r}"

    def _scroll(self, c, direction: str) -> str:
        # ScrollAmount: 0 LargeDecrement, 2 NoAmount, 3 LargeIncrement -> (horizontal, vertical)
        """Scroll the element (or its nearest scrollable ancestor) a page; mouse wheel if none scrolls."""
        amount = {"up": (2, 0), "down": (2, 3), "left": (0, 2), "right": (3, 2)}
        if direction not in amount:
            raise WinsightError("scroll value must be up, down, left or right.")
        if isinstance(c, core.CoreControl):
            try:
                return core.call("act", h=c.el.h, action="scroll", value=direction)["how"]
            except core.CoreError:
                if direction not in ("up", "down"):
                    raise WinsightError("This element cannot scroll horizontally.") from None
                r = c.BoundingRectangle
                _core_call(core.wheel, c.el.hwnd, r.xcenter(), r.ycenter(), direction)
                return f"mouse-wheel {direction}"
        node = c
        for _ in range(8):
            p = node.GetPattern(PID.ScrollPattern)
            if p:
                execution.dispatch(p.Scroll, *amount[direction], waitTime=0)
                return f"scrolled {direction} one page"
            node = node.GetParentControl()
            if node is None:
                break
        r = c.BoundingRectangle
        execution.dispatch(user32.SetCursorPos, r.xcenter(), r.ycenter())  # jump; MoveTo glides (~0.6 s)
        if direction == "up":
            auto.WheelUp(5, interval=0.01, waitTime=0.05)
        elif direction == "down":
            auto.WheelDown(5, interval=0.01, waitTime=0.05)
        else:
            raise WinsightError("This element cannot scroll horizontally.")
        return f"mouse-wheel {direction}"

    def press_keys(self, hwnd: int, keys: str, repeat: int = 1) -> None:
        """Press keys in a window after the policy checks, with the window brought to the front first."""
        proc = self._check(hwnd)
        self.policy.check_input(proc, "key")
        audit("key", window=self.reg.wid(hwnd), keys=keys, process=proc)
        self.require_front(hwnd)
        _press(hwnd, keys, repeat)

    def type_into(self, hwnd: int, text: str) -> None:
        """Type text into a window's focused element after the policy checks."""
        proc = self._check(hwnd)
        self.policy.check_input(proc, "type")
        audit("type", window=self.reg.wid(hwnd), chars=len(text), process=proc)
        self.require_front(hwnd)
        _type_lines(hwnd, text)
        focused = auto.GetFocusedControl()
        shown = _field_text(focused) if focused is not None else None
        if shown is not None and not typed_ok(text, shown):
            raise WinsightError(
                f"typed {len(text)} chars, but the focused field shows {_q(shown, 80)}. The text is not in "
                "the field: check it before retrying."
            )

    def key(self, keys: str, window: str | None = None, repeat: int = 1) -> str:
        """The key tool: press keys in a window and report what changed."""
        hwnd = self.resolve_window(window)
        before, before_fg = self._windows_near(hwnd), _foreground()
        self.press_keys(hwnd, keys, repeat)
        return self.observe_after(
            hwnd, before, before_fg, f"ok: pressed {keys}" + (f" ×{repeat}" if repeat > 1 else "")
        )

    def type(self, text: str, window: str | None = None) -> str:
        """The type_text tool: type into the focused element and report what changed."""
        hwnd = self.resolve_window(window)
        before, before_fg = self._windows_near(hwnd), _foreground()
        self.type_into(hwnd, text)
        return self.observe_after(
            hwnd, before, before_fg, f"ok: typed {len(text)} chars into the focused element"
        )

    def window(self, window: str, action: str) -> str:
        """The window tool: focus, minimize, maximize, restore or close a window."""
        execution.check()
        hwnd = self.resolve_window(window)
        proc = self._check(hwnd)
        audit("window", window=window, action=action, process=proc)
        action = action.lower()
        before, before_fg = _top_windows(), _foreground()
        if action in ("minimize", "maximize", "restore", "close") and core.routes(hwnd):
            _core_call(core.window, hwnd, action)
            if action == "minimize":
                return f"ok: minimize {window}"
        elif action == "focus":
            self.activate(hwnd)
        elif action == "minimize":
            execution.dispatch(user32.ShowWindow, hwnd, SW_MINIMIZE)
            return f"ok: minimize {window}"
        elif action == "maximize":
            execution.dispatch(user32.ShowWindow, hwnd, SW_MAXIMIZE)
        elif action == "restore":
            execution.dispatch(user32.ShowWindow, hwnd, SW_RESTORE)
        elif action == "close":
            execution.dispatch(user32.PostMessageW, hwnd, WM_CLOSE, 0, 0)
        else:
            raise WinsightError("window action must be focus, minimize, maximize, restore or close.")
        return self.observe_after(hwnd, before, before_fg, f"ok: {action} {window}")

    def launch_raw(self, target: str, wait: float = 8.0) -> int | None:
        """Start a program, file, folder or URI; the handle of the new window it opened, or None."""
        execution.check()
        audit("launch", target=target)
        before = set(_top_windows())
        try:
            execution.check()
            os.startfile(target)  # notepad, ms-settings:, a folder, a file, a URL
        except OSError as ex:
            raise WinsightError(
                f"Could not launch {target!r}: {ex}. launch() only knows programs on PATH, files, "
                "folders and URIs. For Store/Start-menu apps, check list_windows for an open window, "
                "or use Start search (key 'win', type_text the name, read the results, then click the app)."
            ) from ex
        deadline = time.time() + wait
        while time.time() < deadline:
            time.sleep(0.25)
            new = [h for h in _top_windows() if h not in before]
            if new:
                return new[0]
        return None

    def launch(self, target: str, wait: float = 8.0) -> str:
        """The launch tool: start something and show the window it opened."""
        h = self.launch_raw(target, wait)
        if h is None:
            fg = _foreground()
            return (
                f"launched {target!r}, but no new window appeared within {wait:g}s "
                f"(it may have reused an existing window). Focused: "
                f"{self.describe_window(fg, fg) if fg else 'none'}"
            )
        try:
            self._check(h)
        except WinsightError as ex:
            return f"launched {target!r} as {self.reg.wid(h)}: {ex}"
        v = self.settle(h, 3.0)
        if v is None:
            return f"launched {target!r}, but its window closed immediately."
        return f"launched {target!r}\n" + self._format(v, self._remember(v), 150)

    def screenshot_png(self, window: str | None = None, max_width: int = 1280) -> bytes:
        """A PNG of a window, scaled down to max_width."""
        from io import BytesIO

        from PIL import ImageGrab

        hwnd = self.resolve_window(window)
        self._check(hwnd)
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        img = ImageGrab.grab(bbox=(rect.left, rect.top, rect.right, rect.bottom), all_screens=True)
        if img.width > max_width:
            img = img.resize((max_width, round(img.height * max_width / img.width)))
        buf = BytesIO()
        img.save(buf, format="PNG", optimize=True)
        audit("screenshot", window=self.reg.wid(hwnd))
        return buf.getvalue()
