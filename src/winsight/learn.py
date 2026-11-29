"""Transition log and speculative read-ahead.

Transition log
--------------
Every action winsight performs (act, or a run step) records what it did to the
UI: which controls appeared or disappeared, and which windows or popups opened.
The log is a per-app map stored in %LOCALAPPDATA%\\winsight\\transitions.json:

    notepad.exe
      click menuitem "File" -> shows menuitem "New tab", menuitem "Save as", ...
      click menuitem "Save as" -> opens window "Save as"

``map(app)`` shows it, so an agent can plan a whole ``run`` before touching
anything. Nothing app-specific is coded: the map is learned from real use.
Set WINSIGHT_LEARN=0 to disable it.

Keys are *templates*, so knowledge transfers between pages of the same kind:
numbers in names become '#' ("like this video along with # other people"), and
web pages are filed by their kind of page ("youtube.com/watch"), not by browser
or by URL. One video page teaches winsight about every video page.

Speculative read-ahead (peek / explore)
---------------------------------------
Read-ahead only touches controls that *reveal* something and change nothing:
menus, dropdowns, expanders (UIA ExpandCollapse, currently collapsed). It opens
one, records what appeared (including popup windows), and closes it again with
Collapse/Escape. It never invokes buttons, toggles, selects or types, and
``explore`` stops as soon as the user touches the mouse or keyboard.

A peek reads the window once before (``explore`` shares that read across every
menu, since each one is closed again), then reads only what the menu revealed: its
own subtree and any popup window. The whole window is read again only when neither
shows anything new (menus drawn elsewhere in the window).
"""

from __future__ import annotations

import ctypes
import json
import msvcrt
import os
import re
import threading
import time
from contextlib import contextmanager
from ctypes import wintypes
from datetime import datetime, timedelta

import comtypes

from .engine import (
    BROWSERS,
    LEAFISH,
    PID,
    Engine,
    Entry,
    Node,
    WinsightError,
    _foreground,
    _pid_of,
    _proc_of,
    _q,
    _window_text,
    audit,
    browser_page,
    control,
    data_dir,
    page_route,
    post_close,
    post_key,
    process_windows,
    read_hwnd,
    read_tree,
    read_window,
    template,
    user32,
)
from .store import save_json

LABEL_ROLES = LEAFISH | {"edit", "combobox", "slider", "spinner", "window", "menu"}
MAX_ITEMS = 30


def labels(tree: Node) -> dict[str, bool]:
    """Visible, named controls of a tree: 'role "name"' -> enabled (names templated)."""
    out: dict[str, bool] = {}
    for n in tree.walk():
        if n.role in LABEL_ROLES and n.name and n.visible and not n.password:
            out[f"{n.role} {_q(template(n.name), 60)}"] = n.enabled
    return out


def app_key(hwnd: int, tree: Node | None = None) -> str:
    """What the map files knowledge under: the process, or for a web page its kind
    of page ('youtube.com/watch'), so it is shared by every browser and every URL."""
    proc = _proc_of(hwnd).lower()
    if proc == "applicationframehost.exe":
        # Store apps (Calculator, Settings, Photos...) all run in this one host process: file each under
        # its own name, from the window title ("friday.png - Photos" -> "photos").
        title = _window_text(hwnd).rsplit(" - ", 1)[-1].strip().lower()
        return title or proc
    if proc in BROWSERS and tree is not None:
        # The ACTIVE tab's page (see browser_page): with a playing YouTube tab behind a Facebook tab, the
        # biggest page in the tree is YouTube's, and what was done on Facebook would be filed under YouTube.
        doc = tree if tree.role == "document" else browser_page(hwnd, tree)
        route = page_route(doc.value) if doc is not None else ""
        if route:
            return route
    return proc


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def last_input_tick() -> int:
    """When the person last pressed a key or moved the mouse (milliseconds since boot)."""
    lii = LASTINPUTINFO(cbSize=ctypes.sizeof(LASTINPUTINFO))
    user32.GetLastInputInfo(ctypes.byref(lii))
    return lii.dwTime


def idle_seconds() -> float:
    """Seconds since the person's last input: background exploring waits for them to pause."""
    return (ctypes.windll.kernel32.GetTickCount() - last_input_tick()) / 1000.0


class Pending:
    """An action whose effect is recorded once its window has been read again."""

    def __init__(self, proc: str, key: str, hwnd: int, before: dict[str, bool], windows: dict[int, str]):
        """An action whose effect is not known yet: what the screen and the app's windows were before it."""
        self.proc, self.key, self.hwnd, self.before, self.windows = proc, key, hwnd, before, windows
        self.t = time.time()


class Learner:
    def __init__(self) -> None:
        """The transition map store (transitions.json); WINSIGHT_LEARN=0 turns learning off."""
        self.enabled = os.environ.get("WINSIGHT_LEARN", "1") != "0"
        self.lock = threading.Lock()
        self.path = data_dir() / "transitions.json"
        self._data: dict | None = None

    # ----- storage ----------------------------------------------------------

    @contextmanager
    def _file_lock(self):
        """Cross-process lock: the MCP server and the background job share the map."""
        f = open(self.path.with_suffix(".lock"), "a+b")  # noqa: SIM115 - closed in the finally below
        try:
            for _ in range(50):
                try:
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.1)
            yield
        finally:
            try:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            f.close()

    def _load(self, fresh: bool = False) -> dict:
        """The transition map, re-read from disk when fresh (another winsight process may have written it)."""
        if self._data is None or fresh:
            try:
                self._data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._data = {}
        return self._data

    def _save(self) -> None:
        """Write the transition map through a temporary file, so a crash can't leave half a file."""
        save_json(self.path, self._data)

    # ----- recording ----------------------------------------------------------

    @staticmethod
    def key_for(action: str, role: str, name: str) -> str:
        """The map key for an action on an element, with numbers and dates in its name templated out."""
        return f"{action} {role} {_q(template(name), 60)}"

    def begin(self, action: str, entry: Entry, before_tree: Node | None) -> Pending | None:
        """Start recording an action: what the window showed before it (None if not worth learning)."""
        if not self.enabled or action in ("hover", "focus", "scroll", "scroll_into_view") or not entry.name:
            return None
        if before_tree is None:
            try:
                before_tree = read_window(entry.hwnd)
            except WinsightError:
                return None
        pid = _pid_of(entry.hwnd)
        return Pending(
            app_key(entry.hwnd, before_tree),
            self.key_for(action, entry.role, entry.name),
            entry.hwnd,
            labels(before_tree),
            process_windows(pid),
        )

    @staticmethod
    def opened_since(p: Pending) -> list[dict]:
        """Windows the process opened since the action, each read once."""
        opened = []
        pid_now = process_windows(_pid_of(p.hwnd)) if user32.IsWindow(p.hwnd) else {}
        for h, title in pid_now.items():
            if h not in p.windows:
                pop = {}
                try:
                    pop = labels(read_hwnd(h))
                except Exception:
                    pass
                opened.append({"title": title or "(popup)", "shows": list(pop)[:MAX_ITEMS]})
        return opened

    def complete(
        self,
        p: Pending | None,
        after_tree: Node | None = None,
        peeked: bool = False,
        after_labels: dict[str, bool] | None = None,
        partial: bool = False,
        opened: list[dict] | None = None,
        source: str | None = None,
    ) -> dict | None:
        """Record what an action changed. after_labels/opened let a caller that already
        read the result pass it in; partial=True means after_labels covers only part
        of the window (a menu's subtree), so nothing is recorded as hidden."""
        if p is None:
            return None
        if after_labels is None:
            if after_tree is None and user32.IsWindow(p.hwnd):
                try:
                    after_tree = read_window(p.hwnd)
                except WinsightError:
                    after_tree = None
            after_labels = labels(after_tree) if after_tree is not None else None
        after = after_labels or {}
        shows = [f"{k}{'' if en else ' [disabled]'}" for k, en in after.items() if k not in p.before]
        hides = [] if partial or after_labels is None else [k for k in p.before if k not in after]
        if opened is None:
            opened = self.opened_since(p)
        in_popups = {x for w in opened for x in w["shows"]}
        shows = [x for x in shows if x.split(" [")[0] not in in_popups]
        effect = {
            "shows": shows[:MAX_ITEMS],
            "hides": hides[:15],
            "opens": opened[:3],
            "closes_window": not user32.IsWindow(p.hwnd),
        }
        self._record(p.proc, p.key, effect, peeked)
        self._graph_edge(p, after, opened, source or ("peek" if peeked else "agent"))
        return effect

    def _graph_edge(self, p: Pending, after: dict, opened: list[dict], source: str) -> None:
        """The same action as an edge between two screens in the screen graph."""
        try:
            from .screens import ScreenGraph, action_key, is_nav_name

            if getattr(self, "graph", None) is None:
                self.graph = ScreenGraph()
            m = re.match(r'^(\w+) (\w+) "(.*)"$', p.key)
            key = action_key(m.group(1), m.group(2), m.group(3), nav=is_nav_name(m.group(3))) if m else p.key
            self.graph.record(p.proc, list(p.before), key, list(after), source, opened)
        except Exception:  # the graph is a bonus; never break the action's report
            pass

    def _record(self, proc: str, key: str, effect: dict, peeked: bool) -> None:
        """Store an action's effect under its app and key, counting how often it was seen."""
        if not (effect["shows"] or effect["hides"] or effect["opens"] or effect["closes_window"]):
            effect = dict(effect, nothing=True)
        with self.lock, self._file_lock():
            app = self._load(fresh=True).setdefault(proc, {})
            prev = app.get(key, {})
            rec = {
                **effect,
                "count": prev.get("count", 0) + 1,
                "last": datetime.now().isoformat(timespec="seconds"),
                "peeked": peeked or prev.get("peeked", False),
            }
            app[key] = rec
            try:
                self._save()
            except OSError:
                pass

    # ----- reading ------------------------------------------------------------

    def describe(self, effect: dict) -> str:
        """An effect in words: what opens, what appears, what disappears."""
        parts = []
        for w in effect.get("opens", []):
            inner = f": {', '.join(w['shows'][:12])}" if w.get("shows") else ""
            parts.append(f"opens {_q(w['title'], 50)}{inner}")
        if effect.get("shows"):
            more = "" if len(effect["shows"]) <= 12 else f" (+{len(effect['shows']) - 12})"
            parts.append("shows " + ", ".join(effect["shows"][:12]) + more)
        if effect.get("hides"):
            parts.append("hides " + ", ".join(effect["hides"][:6]))
        if effect.get("closes_window"):
            parts.append("closes the window")
        if effect.get("nothing"):
            parts.append("no visible effect")
        return "; ".join(parts)

    def map(self, app: str | None = None, query: str | None = None, limit: int = 40) -> str:
        """The map tool: the apps learned so far, or what each known action in one app does."""
        data = self._load(fresh=True)
        if not data:
            return "(the transition map is empty; it fills in as actions are performed or peeked)"
        if not app:
            return "\n".join(f"{a} · {len(v)} known actions" for a, v in sorted(data.items()))
        a = app.lower()
        apps = [k for k in data if k in (a, a + ".exe") or a in k]
        if not apps:
            return f"nothing learned for {app!r} yet. Known: {', '.join(sorted(data))}"
        out = []
        q = (query or "").casefold()
        for k in apps:
            rows = sorted(data[k].items(), key=lambda kv: kv[1].get("last", ""), reverse=True)
            rows = [r for r in rows if not q or q in r[0].casefold() or q in json.dumps(r[1]).casefold()]
            out.append(f"{k} · {len(rows)} known actions" + (f" matching {query!r}" if q else ""))
            for key, eff in rows[:limit]:
                tag = " (peeked)" if eff.get("peeked") else f" (seen {eff.get('count', 1)}×)"
                out.append(f"{key} → {self.describe(eff)}{tag}")
        return "\n".join(out)

    def forget(self, app: str) -> str:
        """Forget everything learned for one app."""
        with self.lock, self._file_lock():
            data = self._load(fresh=True)
            a = app.lower()
            keys = [k for k in data if k in (a, a + ".exe")]
            for k in keys:
                del data[k]
            self._save()
        return f"forgot {', '.join(keys)}" if keys else f"nothing stored for {app!r}"


class Explorer:
    """Safe speculative read-ahead over menus and dropdowns."""

    def __init__(self, engine: Engine, learner: Learner, shadow: bool = False) -> None:
        """Peeks at menus and drop-downs to learn what they hold (shadow=True: on the hidden desktop)."""
        self.e = engine
        self.learn = learner
        # shadow=True: running on winsight's hidden desktop against cloned apps.
        # Nothing may reach the user's desktop: no SendInput, no focus changes.
        self.shadow = shadow

    @staticmethod
    def peekable(n: Node) -> bool:
        """Can this element be opened to see inside it without changing anything (a closed menu or list)?"""
        if not ("expand" in n.pats and n.visible and n.enabled and n.name):
            return False
        if n.expand == 0:  # collapsed
            return True
        # Electron menu bars (VS Code, ...) report their top-level menus as "leaf" (3)
        # although Expand opens them. A menu-bar header only ever opens its menu.
        return n.expand == 3 and n.role == "menuitem" and n.parent is not None and n.parent.role == "menubar"

    @staticmethod
    def _wait_popup(pid: int, before: dict, max_wait: float) -> set:
        """Poll (cheap window enumeration) until a new popup appears."""
        t0 = time.time()
        while True:
            new = set(process_windows(pid)) - set(before)
            if new or time.time() - t0 >= max_wait:
                return new
            time.sleep(0.04)

    def _close(self, entry: Entry, popups: set) -> None:
        """Close what a peek opened: collapse it, else close its popup or press Escape."""
        c = control(entry.el)
        try:
            p = c.GetPattern(PID.ExpandCollapsePattern)
            if p and p.ExpandCollapseState == 1:
                p.Collapse(waitTime=0)
        except Exception:
            pass
        if self.shadow:
            # Never SendInput from the shadow desktop: it would reach the user. Popup
            # windows get WM_CLOSE; a menu drawn inside the window gets an Escape key
            # message posted straight to that window.
            time.sleep(0.15)
            for h in popups:
                if user32.IsWindowVisible(h):
                    post_close(h)
            if not popups:
                top = self.e.top_hwnd(entry.hwnd)
                post_key(top, 0x1B)  # Escape
                time.sleep(0.15)
            return
        if popups:
            t0 = time.time()
            while time.time() - t0 < 0.3:  # Collapse usually closes it; Escape only if not
                if not any(user32.IsWindowVisible(h) for h in popups):
                    return
                time.sleep(0.04)
            from .engine import _press

            _press(self.e.top_hwnd(entry.hwnd), "esc")
            time.sleep(0.1)

    def peek_entry(
        self,
        entry: Entry,
        node: Node | None = None,
        allow_click: bool = False,
        before: dict[str, bool] | None = None,
        app: str | None = None,
    ) -> str:
        """Open, read and close one menu/dropdown.

        Only the UIA Expand/Collapse pattern is used. A real mouse click is never
        used speculatively: some controls advertise "expand" but perform an action
        when clicked (e.g. browser extension buttons granting site access).
        allow_click=True only for an explicit, user-directed peek of a known menu.
        before/app: the window's labels and map key from a read the caller already did."""
        self.e._check(entry.hwnd)
        if node is not None and not self.peekable(node):
            raise WinsightError(
                f'{entry.role} "{entry.name}" is not a collapsed menu/dropdown. peek never presses action '
                "buttons; use act or run if the user wants it pressed."
            )
        if before is None or app is None:
            before_tree = read_window(entry.hwnd)
            before, app = labels(before_tree), app_key(entry.hwnd, before_tree)
        pid = _pid_of(entry.hwnd)
        before_windows = process_windows(pid)
        pending = Pending(
            app, Learner.key_for("click", entry.role, entry.name), entry.hwnd, before, before_windows
        )
        audit("peek", element=entry.eid, role=entry.role, name=entry.name)
        c = control(entry.el)
        p = c.GetPattern(PID.ExpandCollapsePattern)
        if p is None:
            raise WinsightError(f"{entry.eid} cannot expand.")
        p.Expand(waitTime=0)
        how = "expand"
        popup, inside = self._revealed(entry, pid, before_windows, before, 0.3)
        if not popup and not inside and allow_click and entry.role in ("menuitem", "combobox"):
            # Some apps report Expand but ignore it: open it the way a user would.
            self.e._physical_click(entry)
            how = "click (Expand was ignored)"
            popup, inside = self._revealed(entry, pid, before_windows, before, 0.5)
        if popup or inside:
            effect = self.learn.complete(pending, peeked=True, after_labels=inside, partial=True) or {}
        else:  # drawn somewhere else in the window: one whole-window read
            effect = self.learn.complete(pending, peeked=True) or {}
        changed = bool(effect.get("shows") or effect.get("opens"))
        self._close(entry, popup)
        still = set(process_windows(pid)) - set(before_windows)
        closed = "closed again" if not still else "WARNING: a popup is still open"
        if not changed and not allow_click:
            return (
                f'peek {entry.role} "{entry.name}": Expand did nothing; not clicked '
                "(speculative peeks never click)"
            )
        return (
            f'peek {entry.role} "{entry.name}" ({how}, {closed}) → '
            f"{self.learn.describe(effect) or 'nothing appeared'}"
        )

    @staticmethod
    def _revealed(
        entry: Entry, pid: int, before_windows: dict, before: dict[str, bool], max_wait: float
    ) -> tuple[set, dict[str, bool]]:
        """Wait (polling cheap things only) until the menu shows something: a new popup
        window, or new items in the control's own subtree. Returns (popups, new labels)."""
        t0 = time.time()
        while True:
            popup = set(process_windows(pid)) - set(before_windows)
            if popup:
                return popup, {}
            try:
                sub = labels(read_tree(entry.el))
            except WinsightError:
                sub = {}
            new = {k: v for k, v in sub.items() if k not in before}
            if new or time.time() - t0 >= max_wait:
                return set(), new
            time.sleep(0.03)

    def explore(
        self,
        window: str | None = None,
        max_items: int = 8,
        refresh: bool = False,
        stale_days: float = 7.0,
        require_idle: float = 1.5,
    ) -> str:
        """The explore tool: peek at the closed menus of a window while the person is idle."""
        t_start = time.time()
        hwnd = self.e.resolve_window(window)
        self.e._check(hwnd)
        for attempt in range(3):  # one read, shared by every peek below
            try:
                tree = read_window(hwnd)
                break
            except (WinsightError, comtypes.COMError):
                if attempt == 2:
                    raise
                time.sleep(0.5)  # apps throw transient COM errors while they are busy
        base, app = labels(tree), app_key(hwnd, tree)
        known = self.learn._load(fresh=True).get(app, {})
        cutoff = (datetime.now() - timedelta(days=stale_days)).isoformat(timespec="seconds")

        def fresh_enough(key: str) -> bool:
            """Was this menu peeked at recently enough to skip it?"""
            rec = known.get(key, {})
            return bool(rec.get("peeked")) and rec.get("last", "") >= cutoff

        targets = [n for n in tree.walk() if self.peekable(n)]
        lines = []
        done = 0
        if not self.shadow and idle_seconds() < require_idle:
            return "not exploring: the user is using the mouse/keyboard right now. Try again when idle."
        baseline = last_input_tick()
        fg_before = _foreground()
        for n in targets:
            if done >= max_items:
                break
            key = Learner.key_for("click", n.role, n.name)
            if not refresh and fresh_enough(key):
                continue
            if not self.shadow and last_input_tick() != baseline:  # input since our own last peek = the user
                lines.append("stopped: the user started using the mouse/keyboard")
                break
            eid = self.e.reg.assign(n, hwnd)
            try:
                line = self.peek_entry(self.e.reg.entries[eid], n, before=base, app=app)
                lines.append(line)
                if "still open" in line:  # the window no longer matches the shared read
                    base = labels(read_window(hwnd))
            except (WinsightError, comtypes.COMError) as ex:  # skip this menu, keep going
                lines.append(f'skip {n.role} "{n.name}": {ex}')
            done += 1
            baseline = last_input_tick()
        if not self.shadow and fg_before and _foreground() != fg_before and user32.IsWindow(fg_before):
            self.e.activate(fg_before)  # put focus back where the user left it
        skipped = sum(
            1 for n in targets if not refresh and fresh_enough(Learner.key_for("click", n.role, n.name))
        )
        head = (
            f"explored {done} of {len(targets)} menus/dropdowns in {self.e.describe_window(hwnd)}"
            f" in {time.time() - t_start:.1f}s"
            + (f" ({skipped} already mapped; refresh=true to re-peek)" if skipped else "")
        )
        return "\n".join([head] + lines)
