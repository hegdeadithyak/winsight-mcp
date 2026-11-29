"""Selectors, multi-step runs and recipes: doing a whole UI flow in one call.

Why this exists
---------------
Driving an app one click per model turn is slow. Most of the time goes to the
model round trip and to guessed sleeps, not to reading the UI (~0.1-0.3 s per
read). ``run`` takes a list of steps addressed by *selectors* (role + name,
not ids) and executes them on the server. Each step waits until its target
exists and is enabled, so there are no blind sleeps and no stale ids.

An ``extract`` step returns data instead of acting: give it an anchor that every
row has (a comment's "Reply" button, a file row's checkbox) and it returns one line
of text per row. With ``repeat`` the whole step list loops, so "next item, open,
extract" over N items is a single call.

A successful run can be saved as a *recipe*: a named, replayable path through
an app's UI (``"notepad: save as"``). Recipes are the precomputed routes; the
next time the same task costs one call.

Selector syntax
---------------
    e42                      an element id from a snapshot
    button "Log out"         role + name (exact, case-insensitive; falls back to prefix/contains)
    "Log out"                any role
    button ~"Continue as"    name contains
    menuitem ^"Log"          name starts with
    #SearchBox               automation id
    document                 role only (first visible)
    text ~"minutes" [2]      the 2nd visible match, in reading order (for "the first
                             result", "the next video": items with no fixed name)

Recovery and verification
-------------------------
Every step records whether its action was *sent* (a click, key or text reached the
app). A step that fails before sending (the UI tree couldn't be read, the window
was recreated) is retried after re-binding the window, at most twice. A step that
already sent is never repeated automatically. The report says which steps are done,
which one failed and whether it sent, so a caller resuming the flow never sends the
same message twice.

``"expect": selector`` on any step checks its result: after acting, the step waits
(``expect_timeout``, default 5 s) for that element to appear (or, with
``"expect_until": "gone"``, to disappear). A keystroke that "worked" but changed
nothing is reported as *sent, not verified*, which is not success.

How a step stays cheap
----------------------
A page read costs 100-400 ms; re-checking an element already found costs ~1 ms.
So a step reads as little as it can: in browsers only the web page (the tabs,
toolbar and bookmarks are rarely the target), and not at all when the previous
step's read already holds the target and nothing has acted since. The read a step
makes also records the previous action's effect, instead of a second read.
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime

import comtypes

from . import execution
from .engine import (
    BROWSERS,
    PID,
    Engine,
    Node,
    WinsightError,
    _field_text,
    _fold,
    _foreground,
    _is_interactive,
    _pid_of,
    _proc_of,
    _top_windows,
    audit,
    browser_page,
    control,
    data_dir,
    largest_document,
    process_windows,
    read_tree,
    read_window,
    refresh,
    user32,
)
from .store import save_json
from .watch import watcher

_INDEX = re.compile(r"\s*\[(\d+)\]\s*$")
_SEL = re.compile(r'^\s*(?:(?P<role>[a-z]+)\s*)?(?:(?P<op>[~^=]?)"(?P<name>.*)")?\s*$', re.S)

ELEMENT_ACTIONS = {
    "click",
    "double_click",
    "right_click",
    "hover",
    "focus",
    "set_value",
    "type",
    "toggle",
    "select",
    "expand",
    "collapse",
    "scroll",
    "scroll_into_view",
    "mouse_click",
}
OTHER_ACTIONS = {
    "wait",
    "key",
    "type_text",
    "launch",
    "focus_window",
    "pause",
    "extract",
    "click_at",
    "file_to_clipboard",
}
_PARAM = re.compile(r"\$(\w+)|\$\{(\w+)\}")


def fill_params(value, params: dict):
    """Late-bound values: "$file" / "${file}" in any string of a step become params["file"].
    An unknown $name is left as it is (a price like "$5" stays "$5")."""
    if isinstance(value, str):
        return _PARAM.sub(lambda m: str(params.get(m.group(1) or m.group(2), m.group(0))), value)
    if isinstance(value, list):
        return [fill_params(v, params) for v in value]
    if isinstance(value, dict):
        return {k: fill_params(v, params) for k, v in value.items()}
    return value


@dataclass
class Selector:
    raw: str
    eid: str | None = None
    role: str | None = None
    name: str | None = None
    op: str = ""  # "" exact-then-fuzzy, "~" contains, "^" prefix, "=" exact only
    aid: str | None = None
    index: int | None = None  # [N]: the Nth visible match in reading order
    # Ignore elements inside text inputs: what was just typed into a box is not
    # evidence that it was sent or appeared (set for expect and wait checks).
    outside_inputs: bool = False
    within: Selector | None = None
    fresh: bool = False
    min_count: int = 0

    def __str__(self) -> str:
        """The selector as the agent wrote it."""
        return self.raw


def parse_selector(raw: str) -> Selector:
    """Parse a selector string ('button "Save"', '~"Sign"', '#SearchBox', 'e42', '... [2]')."""
    s = (raw or "").strip()
    if not s:
        raise WinsightError("Empty selector.")
    if re.fullmatch(r"e\d+", s):
        return Selector(s, eid=s)
    index = None
    m = _INDEX.search(s)
    if m:
        index, s = int(m.group(1)), s[: m.start()]
        if index < 1:
            raise WinsightError(f"Bad selector {raw!r}: [N] counts from 1.")
    if s.startswith("#"):
        return Selector(raw.strip(), aid=s[1:], index=index)
    m = _SEL.match(s)
    if not m or not (m.group("role") or m.group("name") is not None):
        raise WinsightError(
            f'Bad selector {raw!r}. Examples: button "Save", "Log out", '
            'menuitem ~"Sign", #SearchBox, text ~"min" [1], e42.'
        )
    return Selector(
        raw.strip(), role=m.group("role"), name=m.group("name"), op=m.group("op") or "", index=index
    )


INPUTS = {"edit", "combobox"}


def _in_input(n: Node) -> bool:
    """Is the element inside a text input (an edit or combo box)? Their inner text never matches buttons."""
    p = n.parent
    while p is not None:
        if p.role in INPUTS:
            return True
        p = p.parent
    return False


def checking(sel: Selector) -> Selector:
    """The selector as used to check an outcome. Two rules: text inside inputs doesn't count (a typed
    message isn't a sent one), and a name must match exactly unless the author asked for a looser match
    (an expectation of "item-05.txt" must not be satisfied by "item-05.txt.txt")."""
    return replace(sel, outside_inputs=sel.role not in INPUTS, op=sel.op or "=", fresh=True)


def scoped_selector(raw: str, within: str | None = None) -> Selector:
    """An existing selector, optionally restricted to a named ancestor/container."""
    sel = parse_selector(raw)
    if within is not None:
        if sel.eid:
            raise WinsightError("within needs a role/name target, not an element id.")
        scope = parse_selector(within)
        if scope.eid:
            raise WinsightError("within needs a role/name or automation-id selector, not an element id.")
        sel = replace(sel, within=replace(scope, op=scope.op or "="))
    return sel


def validate_steps(steps: list[dict], timeout: float) -> None:
    """Reject malformed flows before their first effect, including nested handler flows."""
    if not isinstance(steps, list) or not steps:
        raise WinsightError("steps must be a non-empty list.")
    for i, step in enumerate(steps, 1):
        if not isinstance(step, dict):
            raise WinsightError(f"step {i} must be an object.")
        actions = [key for key in step if key in ELEMENT_ACTIONS | OTHER_ACTIONS]
        if len(actions) != 1:
            raise WinsightError(f"step {i} must have exactly one known action.")
        for key, default in (("timeout", timeout), ("expect_timeout", 5.0)):
            try:
                seconds = float(step.get(key, default))
            except (TypeError, ValueError):
                raise WinsightError(f"step {i}: {key} must be a finite non-negative number.") from None
            if not math.isfinite(seconds) or seconds < 0:
                raise WinsightError(f"step {i}: {key} must be a finite non-negative number.")
        action = actions[0]
        if action in ELEMENT_ACTIONS | {"wait", "extract"}:
            scoped_selector(str(step[action]), step.get("within"))
        if "expect" in step:
            sel = scoped_selector(str(step["expect"]), step.get("expect_within"))
            if step.get("expect_new") and (
                sel.eid or sel.index or step.get("expect_until", "visible") != "visible"
            ):
                raise WinsightError("expect_new needs an unindexed selector and expect_until='visible'.")
        elif step.get("expect_new"):
            raise WinsightError("expect_new requires expect.")
        if step.get("until", "visible") not in ("ready", "visible", "enabled", "exists", "gone"):
            raise WinsightError(f"step {i}: invalid until state.")
        if step.get("expect_until", "visible") not in ("ready", "visible", "enabled", "exists", "gone"):
            raise WinsightError(f"step {i}: invalid expect_until state.")


def _name_score(want: str, have: str, op: str) -> float:
    """How well one name fits a wanted one: exact 3, prefix 2, contains 1 (or what the operator allows)."""
    if op == "~":
        return 2.0 if want in have else 0
    if op == "^":
        return 2.0 if have.startswith(want) else 0
    if op == "=":
        return 3.0 if have == want else 0
    return 3.0 if have == want else 2.0 if have.startswith(want) else 1.0 if want in have else 0


def _score(n: Node, sel: Selector) -> float:
    """How well an element fits a selector: 0 = no match, higher = better (exact name over a partial one)."""
    if sel.role and n.role != sel.role:
        return 0
    if sel.outside_inputs and _in_input(n):
        return 0
    if sel.aid is not None:
        return 3 if n.aid == sel.aid else 0
    if sel.name is None:
        base = 1.0
    else:
        want = _fold(sel.name)
        # The display, plus the item's real identity when a source of truth gave one (a file's real name,
        # see truth.py). An exact check is about identity, so it uses the real name when there is one;
        # looser matches, which find things to act on, accept either.
        real = getattr(n, "real", None)
        names = [real] if (sel.op == "=" and real) else [x for x in (n.name, real) if x]
        haves = [h for h in (_fold(x) for x in names) if h]
        if not haves:
            return 0
        base = max(_name_score(want, have, sel.op) for have in haves)
    if not base:
        return 0
    if _is_interactive(n):
        base += 0.5
    if n.visible:
        base += 1.0
    return base


def _inside(n: Node, anc: Node) -> bool:
    """Is n somewhere inside anc?"""
    p = n.parent
    while p is not None:
        if p is anc:
            return True
        p = p.parent
    return False


def match(tree: Node, sel: Selector) -> list[Node]:
    """Every element of a tree that fits the selector, best first (or the n-th in reading order with [n])."""
    containers = None
    if sel.within is not None:
        containers = {id(n) for n in match(tree, sel.within)}
        if not sel.within.index and _score(tree, sel.within):
            containers.add(id(tree))

    def in_scope(node):
        if containers is None:
            return True
        parent = node.parent
        while parent is not None:
            if id(parent) in containers:
                return True
            parent = parent.parent
        return False

    nodes = tree.walk()
    if containers is not None:
        nodes = (n for n in nodes if in_scope(n))
    if sel.index:
        # Reading order, visible only; a link and the text inside it with the same
        # name are one item, not two.
        items: list[Node] = []
        for n in nodes:
            if n is tree or not n.visible or not _score(n, sel):
                continue
            if items and _inside(n, items[-1]) and _fold(n.name) == _fold(items[-1].name):
                continue
            items.append(n)
        return [items[sel.index - 1]] if len(items) >= sel.index else []
    scored = []
    for i, n in enumerate(nodes):
        if n is tree:
            continue
        sc = _score(n, sel)
        if sc:
            scored.append((-sc, i, n))
    scored.sort(key=lambda t: (t[0], t[1]))
    if sel.min_count and sum(n.visible for _, _, n in scored) < sel.min_count:
        return []
    return [n for _, _, n in scored]


def _read_retrying(hwnd: int, attempts: int = 3, onscreen: bool = True) -> Node | None:
    """Read a window, retrying COM errors a page throws while it is mid-navigation.
    Returns None if the window can't be read right now; callers keep polling."""
    for i in range(attempts):
        try:
            return read_window(hwnd, onscreen)
        except (comtypes.COMError, WinsightError):
            if not user32.IsWindow(hwnd) or i == attempts - 1:
                return None
            time.sleep(0.2)
    return None


ROW_MAX_NODES = 150  # a "row" bigger than this is a page section, not a row


def _segment_rows(tree: Node, anchors: list[Node]) -> list[list[Node]]:
    """Split the UI into one node sequence per anchor (anchors themselves excluded).

    Nested layouts (each row has its own container): a row is the largest ancestor
    of its anchor that holds no other anchor and stays under ROW_MAX_NODES.
    Flat layouts (all rows' parts are siblings, e.g. Instagram comments): the
    anchors' common container is cut at each anchor, and leading header items
    before the first row are trimmed to the typical row length."""
    ids = {id(a) for a in anchors}
    sizes: dict[int, int] = {}

    def size(n: Node) -> int:
        """Number of elements under a node (memoised: rows are measured many times)."""
        if id(n) not in sizes:
            sizes[id(n)] = sum(1 for _ in n.walk())
        return sizes[id(n)]

    def anchors_in(n: Node) -> int:
        """How many of the anchor elements are inside a node."""
        return sum(1 for x in n.walk() if id(x) in ids)

    nested: list[list[Node]] = []
    for a in anchors:
        row = a
        while (
            row.parent is not None
            and row.parent is not tree
            and anchors_in(row.parent) == 1
            and size(row.parent) <= ROW_MAX_NODES
        ):
            row = row.parent
        if row is a:
            break  # the anchor's parent already holds other anchors: a flat layout
        nested.append([x for x in row.walk() if x is not a])
    else:
        return nested

    lca = anchors[0].parent
    while lca is not None and anchors_in(lca) < len(anchors):
        lca = lca.parent
    segs: list[list[Node]] = []
    cur: list[Node] = []
    trailing = False  # action buttons right after an anchor still belong to its row
    for x in (lca or tree).walk():
        if x is lca:
            continue
        if id(x) in ids:
            segs.append(cur)
            cur, trailing = [], True
            continue
        if trailing:
            in_button = x.role == "button" or (x.parent is not None and x.parent.role == "button")
            if in_button or not x.name:
                segs[-1].append(x)
                continue
            trailing = False
        cur.append(x)
    if len(segs) >= 2:
        typical = sorted(len(s) for s in segs[1:])[(len(segs) - 1) // 2]
        segs[0] = segs[0][-typical:]
    elif segs:
        segs[0] = segs[0][-12:]  # a single flat row: keep what is nearest its anchor
    return segs


def page_doc(tree: Node, hwnd: int | None = None) -> Node | None:
    """The web page inside a browser window's tree: the ACTIVE tab's (see browser_page)."""
    if tree.role == "document":
        return tree
    return browser_page(hwnd, tree) if hwnd else largest_document(tree)


def _equal_matches(
    tree: Node, sel: Selector, first: Node, until: str = "visible", candidates: list[Node] | None = None
) -> int:
    """How many visible elements match as well as the one picked (a link and the text
    inside it with the same name count once)."""
    top = _score(first, sel)
    items: list[Node] = []
    for n in match(tree, sel) if candidates is None else candidates:
        if not n.visible or _score(n, sel) < top or (until in ("ready", "enabled") and not n.enabled):
            continue
        if items and _inside(n, items[-1]) and _fold(n.name) == _fold(items[-1].name):
            continue
        items.append(n)
    return len(items)


def _transient(ex: Exception) -> bool:
    """Failures worth one more try after re-binding: the tree couldn't be read, or the
    window or element was recreated. 'Not found' after a full wait is not transient."""
    if isinstance(ex, comtypes.COMError):
        return True
    msg = str(ex)
    return any(
        k in msg for k in ("Could not read the UI tree", "no longer exists", "is stale", "Unknown window id")
    )


def _span(nums: list[int]) -> str:
    """[1, 2, 3, 5] -> '1-3, 5'"""
    out, i = [], 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        out.append(str(nums[i]) if i == j else f"{nums[i]}-{nums[j]}")
        i = j + 1
    return ", ".join(out)


class _NotVerified(WinsightError):
    """The action was delivered but its expected effect never showed up."""


def _closest(tree: Node, sel: Selector, k: int = 5) -> list[str]:
    """Names of similar elements, to explain a failed step in one go."""
    want = _fold(sel.name or "")
    out = []
    for n in tree.walk():
        if n.visible and n.name and (not sel.role or n.role == sel.role or _is_interactive(n)):
            words = set(want.split())
            if not words or words & set(_fold(n.name).split()):
                real = getattr(n, "real", None)
                if real and sel.op == "=" and _fold(n.name) == want:
                    # The display matches, but an exact check compares identities: say which one it has.
                    out.insert(0, f'{n.role} "{n.name[:60]}" is the file "{real}": check for that name')
                    continue
                out.append(f'{n.role} "{n.name[:60]}"' + ("" if n.enabled else " [disabled]"))
        if len(out) >= k:
            break
    return out


EVENT_SAFETY = 0.3  # longest wait for a change event before re-reading anyway


class Flows:
    def __init__(self, engine: Engine, learner=None) -> None:
        """The flow runner: the engine it acts through, the learner, and its cheap-read caches."""
        self.e = engine
        self.learner = learner
        self.abort = threading.Event()  # set when a run's caller gave up on it (time budget): it stops acting
        self._recipes_lock = threading.Lock()
        self._seen: dict[int, Node] = {}
        self._pending = None
        self._extracted: list[tuple[str, str, list[str]]] = []
        # Cheap-read state (see "How a step stays cheap" above).
        self._docs: dict[int, object] = {}  # browser hwnd -> its web page element
        self._in_ui: set[tuple[str, str]] = set()  # (process, selector) found outside the page
        self._fresh: tuple[int, Node, int] | None = None  # (hwnd, last read, action count)
        self._gen = 0  # bumps on every action
        self._stats = {"page": 0, "window": 0, "reused": 0, "scrolled": 0, "woken": 0}
        # Recipe repair: the steps of a failed run that did succeed, per save_as name.
        self._drafts: dict[str, list[dict]] = {}
        self._last_sig: tuple | None = None
        self._sig_runs = 0
        # Per-step bookkeeping for recovery and the report.
        self._sending = False  # an action is being delivered right now
        self._sent = False  # the current step's action reached the app
        self._note = ""  # extra detail for the current step's report line

    # ----- reading, as cheaply as possible ------------------------------------

    def _read(self, hwnd: int, page: bool = True, onscreen: bool = True) -> Node | None:
        """Read a window. For browsers with page=True only the web page is read and
        returned (a third fewer nodes); its element is kept and checked in ~1 ms
        before reuse, so a tab switch or navigation falls back to a full read."""
        browser = _proc_of(hwnd).lower() in BROWSERS
        if browser and page:
            doc = self._docs.get(hwnd)
            if doc is not None:
                d = refresh(doc)
                if d is not None and d.role == "document" and d.visible:
                    try:
                        tree = read_tree(doc, onscreen)
                        self._stats["page"] += 1
                        return tree
                    except (WinsightError, comtypes.COMError):
                        pass
                self._docs.pop(hwnd, None)
        tree = _read_retrying(hwnd, onscreen=onscreen)
        if tree is None:
            return None
        self._stats["window"] += 1
        if browser:
            doc = page_doc(tree, hwnd)
            if doc is not None:
                self._docs[hwnd] = doc.el
                if page:
                    return doc
        return tree

    def _after_read(self, hwnd: int, tree: Node) -> None:
        """Every read also completes the previous action's transition record and
        becomes the reusable 'fresh' read for the next step."""
        page = page_doc(tree, hwnd) if _proc_of(hwnd).lower() in BROWSERS else None
        self._seen[hwnd] = page or tree
        if self._pending is not None and self._pending.hwnd == hwnd:
            self._flush_pending(after=self._seen[hwnd])
        self._fresh = (hwnd, tree, self._gen)

    def _acted(self) -> None:
        """Note that an action happened: cached reads are stale now and something may have been sent."""
        self._gen += 1
        self._sent = True

    # ----- navigation: a click that loads another page ------------------------

    def _url(self, hwnd: int) -> str | None:
        """The page's URL from its document element (~1 ms), browsers only."""
        doc = self._docs.get(hwnd)
        if doc is None:
            return None
        d = refresh(doc)
        return d.value if d is not None else ""

    def _navigated(self, hwnd: int, before: str, wait: float = 0.4) -> bool:
        """Did the action load another page? Single-page apps change the URL within a
        few frames; a document replaced by a full load shows up as a changed one."""
        deadline = time.time() + wait
        while True:
            if self._url(hwnd) != before:
                return True
            if time.time() >= deadline:
                return False
            time.sleep(0.03)

    def _settle_page(self, hwnd: int, max_wait: float = 4.0) -> float:
        """After a navigation, wait until the page stops changing, so the next step
        doesn't act on the old page's leftovers (a sidebar about to be replaced, a
        button that is about to move)."""
        t0 = time.time()
        prev = None
        still = 0
        while time.time() - t0 < max_wait:
            tree = self._read(hwnd)
            if tree is not None:
                self._after_read(hwnd, tree)
                sig = tuple(
                    sorted(
                        (n.role, n.name)
                        for n in tree.walk()
                        if n.visible and n.name and n.role in ("hyperlink", "button", "text")
                    )
                )
                still = still + 1 if sig == prev else 0
                if still >= 2:
                    break
                prev = sig
            time.sleep(0.1)
        return time.time() - t0

    # ----- resolution with auto-wait ----------------------------------------

    def _scopes(self, wspec: str | None) -> list[int]:
        """Where to look for a target: the step's window, then whatever is focused
        (flows hop between apps, e.g. an app opening a browser to sign in).

        When the step names a window, the focused window joins only if it belongs to the same app or
        opened during this run. A window the user happens to be using (a video, a chat) is never
        searched, so a step can't find, or act on, a look-alike element in someone else's window."""
        hw: list[int] = []
        named = None
        try:
            named = self.e.resolve_window(wspec)
            hw.append(named)
        except WinsightError:
            if wspec and not re.fullmatch(r"w\d+", wspec.strip()):
                pass  # not open yet; keep waiting for this named app
            elif wspec:
                raise
        fg = _foreground()
        if wspec and named is None:
            return []  # an unopened named app never means "act on the foreground app instead"
        if fg and fg not in hw and self._may_hop(fg, named):
            hw.append(fg)
        ordered: list[int] = []
        for base in hw:
            popups = [
                h
                for h, title in process_windows(_pid_of(base)).items()
                if h not in hw and h not in ordered and not title
            ][:4]
            ordered += popups + [base]
        return [h for h in ordered if not self.e.policy.blocked(_proc_of(h))]

    def _may_hop(self, fg: int, named: int | None) -> bool:
        """May a step aimed at `named` look in the focused window `fg`? Yes with no named window, for
        the same app's windows, and for windows that opened while this run was going."""
        if named is None:
            return True
        if _pid_of(fg) == _pid_of(named):
            return True
        return fg not in getattr(self, "_windows_at_start", set())

    @staticmethod
    def _state_ok(n: Node, until: str) -> bool:
        """Is the element in the state a step waits for (ready, visible, enabled, or merely existing)?"""
        return {
            "ready": n.visible and n.enabled,
            "visible": n.visible,
            "enabled": n.enabled,
            "exists": True,
        }.get(until, n.visible and n.enabled)

    def _reuse(self, sel: Selector, until: str, wspec: str | None = None):
        """The target from the previous read, if nothing has acted since: re-check
        just that element (~1 ms) instead of reading the page again."""
        if self._fresh is None or self._fresh[2] != self._gen or until == "gone" or sel.fresh or sel.within:
            return None
        hwnd, tree, _ = self._fresh
        if hwnd not in self._scopes(wspec):
            return None
        hits = match(tree, sel)
        if not hits:
            return None
        n = refresh(hits[0].el)
        if n is None:
            return None
        if hits[0].rid and tuple(n.rid or ()) != tuple(hits[0].rid):
            return None  # the helper handle was recycled; re-read the actual tree before selecting
        n.parent = hits[0].parent
        if not _score(n, sel) or not self._state_ok(n, until):
            return None
        self._stats["reused"] += 1
        return hwnd, n

    def _scroll_to(self, hwnd: int, sel: Selector) -> bool:
        """The target exists but is scrolled out of view: bring it into view."""
        tree = self._read(hwnd, onscreen=False)
        if tree is None:
            return False
        hits = [n for n in match(tree, sel) if not n.visible]
        if not hits:
            return False
        try:
            c = control(hits[0].el)
            sip = c.GetPattern(PID.ScrollItemPattern)
            if not sip:
                return False
            execution.dispatch(sip.ScrollIntoView, waitTime=0)
        except Exception:
            return False
        self._stats["scrolled"] += 1
        self._acted()
        return True

    def locate(
        self,
        sel: Selector,
        wspec: str | None,
        until: str,
        timeout: float,
        offscreen: bool = False,
        autoscroll: bool = False,
    ):
        """Wait until the selector resolves to an element in the wanted state.

        until: "ready" (visible and enabled), "visible", "enabled", "exists", "gone".
        offscreen: also match elements scrolled out of view (for scroll_into_view).
        autoscroll: if the target exists only off-screen, scroll it into view.
        Returns (hwnd, node) or (None, None) for "gone"."""
        if sel.eid:
            entry = self.e._live(sel.eid)
            if wspec and entry.hwnd != self.e.resolve_window(wspec):
                raise WinsightError(f"{sel.eid} belongs to another window; take a snapshot of {wspec}.")
            return entry.hwnd, None
        hit = None if offscreen else self._reuse(sel, until, wspec)
        if hit:
            return hit
        deadline = time.time() + timeout
        last_tree = None
        last_hwnd = None
        attempt = 0
        quiet = False  # the last wait saw no change at all (the page isn't loading)
        w = watcher()
        while True:
            execution.check()
            found = None
            scopes = self._scopes(wspec)
            pids = sorted({_pid_of(h) for h in scopes})
            token = w.mark(pids) if w is not None else None
            for hwnd in scopes:
                key = (_proc_of(hwnd).lower(), sel.raw)
                # Browser toolbar/tab targets live outside the page: remembered once found
                # there; otherwise every 4th poll also reads the whole window.
                whole = key in self._in_ui or attempt % 4 == 3
                tree = self._read(hwnd, page=not whole, onscreen=not offscreen)
                if tree is None:
                    continue
                self._after_read(hwnd, tree)
                last_tree, last_hwnd = tree, hwnd
                hits = match(tree, sel)
                if hits:
                    # Prefer a ready control among equally good matches; never jump from an exact
                    # disabled target to an unrelated fuzzy match. [N] remains an explicit choice.
                    best = hits[0]
                    if not sel.index and until != "gone":
                        score = _score(best, sel)
                        best = next(
                            (n for n in hits if _score(n, sel) == score and self._state_ok(n, until)), best
                        )
                    found = (hwnd, best)
                    if whole and _proc_of(hwnd).lower() in BROWSERS:
                        doc = page_doc(tree, hwnd)
                        if doc is None or not _inside(best, doc):
                            self._in_ui.add(key)
                    break
            if until == "gone":
                if not found or not found[1].visible:
                    return None, None
            elif found and self._state_ok(found[1], until):
                if not sel.index and last_tree is not None:
                    n = _equal_matches(last_tree, sel, found[1], until, hits)
                    if n > 1:
                        self._note = (
                            f"{n} equal matches, used the first in reading order; add [N] to pick another"
                        )
                return found
            if autoscroll and not found and last_hwnd and (quiet or attempt % 5 == 2):
                self._scroll_to(last_hwnd, sel)
                quiet = False
            if time.time() >= deadline:
                if until == "gone":
                    raise WinsightError(f"{sel} is still there after {timeout:g}s.")
                if found:
                    n = found[1]
                    state = "disabled" if not n.enabled else "not visible"
                    raise WinsightError(f"{sel} exists but stayed {state} for {timeout:g}s.")
                # Name the window the step aimed at, not whichever window happened to be searched last.
                try:
                    aimed = self.e.resolve_window(wspec) if wspec else None
                except WinsightError:
                    aimed = None
                if aimed and aimed != last_hwnd:
                    tree = self._read(aimed)
                    if tree is not None:
                        last_tree, last_hwnd = tree, aimed
                near = _closest(last_tree, sel) if last_tree is not None else []
                where = self.e.describe_window(last_hwnd) if last_hwnd else "no window"
                hint = ("; similar: " + ", ".join(near)) if near else ""
                shot = (
                    (
                        " If the control isn't in the list (custom-drawn UI), screenshot("
                        f'window="{self.e.reg.wid(last_hwnd)}") shows it.'
                    )
                    if last_hwnd
                    else ""
                )
                raise WinsightError(f"{sel} not found within {timeout:g}s in {where}{hint}.{shot}")
            attempt += 1
            if w is not None and pids and all(w.trusted(p) for p in pids):
                # Re-read only when one of these apps (or a new window) changed. The
                # timeout is a safety net for a change an app doesn't announce.
                changed = w.wait(pids, token, min(EVENT_SAFETY, max(0.0, deadline - time.time())))
                quiet = not changed
                if changed:
                    self._stats["woken"] += 1
            else:
                time.sleep(0.06)

    def _recover(self, wspec: str | None) -> str:
        """Drop everything cached about windows and pages and re-bind the window, so the
        next try starts from a fresh read."""
        self._docs.clear()
        self._seen.clear()
        self._fresh = None
        self._pending = None
        if wspec:
            try:
                hwnd = self.e.resolve_window(wspec)  # re-binds a recreated window's id
                return f"re-bound {wspec} to {self.e.describe_window(hwnd)}"
            except WinsightError as ex:
                return f"could not re-bind {wspec}: {ex}"
        return "refreshed"

    # ----- run ------------------------------------------------------------

    MAX_RETRIES = 2

    MAX_HANDLED = 4  # "on" handlers fired per run, so a dialog that keeps coming back can't loop

    def run(
        self,
        steps: list[dict],
        window: str | None = None,
        timeout: float = 10.0,
        save_as: str | None = None,
        repeat: int = 1,
        params: dict | None = None,
        on: dict | None = None,
        intent: str | None = None,
        route: str | None = None,
    ) -> str:
        """intent: what this flow achieves, in general words ("send a file to a chat"); a run that
        works is kept in the experience graph under it. route: the id of a route being replayed,
        so its success or failure is scored."""
        if not isinstance(steps, list) or not steps:
            raise WinsightError("steps must be a non-empty list.")
        template_steps = steps
        if params:
            steps, on = fill_params(steps, params), fill_params(on, params)
        validate_steps(steps, timeout)
        for _, handler in self._parse_on(on):
            validate_steps(handler, timeout)
        out = self._run(steps, window, timeout, save_as, repeat, on)
        self._last_route = None
        try:
            self._learn_route(template_steps, params, window, intent, route, out)
        except Exception:  # learning must never break the run's report
            pass
        if self._last_route and not route and "status: FAILED" not in out:
            out += f"\nlearned: this flow is route {self._last_route} (replay it with run_route next time)"
        return out

    # ----- the experience graph -----------------------------------------------------

    def routes(
        self, query: str | None = None, app: str | None = None, id: str | None = None, limit: int = 5
    ) -> str:
        """Proven routes for a request, best first; or one route in full (id)."""
        from .experience import Experience

        self.experience = getattr(self, "experience", None) or Experience()
        if id:
            r = self.experience.get(id)
            if r is None:
                raise WinsightError(f"No route {id!r}. routes(query) lists them.")
            return json.dumps(
                {
                    k: r[k]
                    for k in ("id", "app", "intent", "steps", "params", "window", "ok", "fail", "last_error")
                },
                ensure_ascii=False,
            )
        found = self.experience.best(query or "", app, max(1, min(int(limit or 5), 20)))
        if not found:
            return "no proven routes" + (f" for {query!r}" if query else "") + " yet"
        return "\n".join(self.experience.describe(r) for r in found)

    def remember_route(
        self,
        steps: list[dict],
        intent: str = "",
        params: dict | None = None,
        window: str | None = None,
        route: str | None = None,
        ok: bool = True,
        error: str = "",
        secs: float = 0.0,
    ) -> str:
        """Record a flow's outcome without running it: for a caller that ran the flow in parts (an
        app that types, checks, asks the person, then sends) and verified the whole result itself."""
        from .experience import Experience

        self.experience = getattr(self, "experience", None) or Experience()
        hwnd = self._route_window(window)
        app = self._app_key(hwnd) if hwnd else (window or "unknown")
        wname = window if window and not re.fullmatch(r"w\d+", str(window).strip()) else app.split(".")[0]
        rid = self.experience.record(
            app,
            intent,
            [self._stable_step(s) for s in steps if isinstance(s, dict)],
            params,
            wname,
            secs,
            route_id=route,
            ok=ok,
            error=error,
        )
        return f"recorded as route {rid}" if rid else "not recorded"

    def run_route(
        self, id: str, params: dict | None = None, window: str | None = None, timeout: float = 10.0
    ) -> str:
        """Replay a proven route with this request's values. Every $parameter must be given: an
        old value (last time's message, last time's file) is never reused by itself."""
        from .experience import Experience

        self.experience = getattr(self, "experience", None) or Experience()
        r = self.experience.get(id)
        if r is None:
            raise WinsightError(f"No route {id!r}. routes(query) lists them.")
        params = {k: v for k, v in (params or {}).items() if v is not None}
        missing = [p for p in r.get("params", []) if p not in params]
        if missing:
            raise WinsightError(
                f"route {id} needs {', '.join('$' + m for m in missing)} "
                f"(e.g. {json.dumps({m: r.get('examples', {}).get(m, '...') for m in missing})[:200]})"
            )
        return self.run(
            r["steps"],
            window or r.get("window") or None,
            timeout,
            params=params,
            intent=r.get("intent"),
            route=id,
        )

    def _learn_route(
        self,
        steps: list[dict],
        params: dict | None,
        window: str | None,
        intent: str | None,
        route: str | None,
        out: str,
    ) -> None:
        """Keep a flow that worked in the experience graph (or score the route it replayed)."""
        from .experience import Experience

        failed = "status: FAILED" in out or out.lower().startswith("error")
        acting = any(
            isinstance(s, dict)
            and next((k for k in s if k in ELEMENT_ACTIONS | OTHER_ACTIONS), "")
            not in ("wait", "extract", "pause", "")
            for s in steps
        )
        if not acting or not (intent or route):
            return  # only flows with a stated purpose (or replays) become routes: never fragments
        if failed and not route:
            return
        exp = self.experience if getattr(self, "experience", None) is not None else Experience()
        self.experience = exp
        touches_ui = any(
            isinstance(s, dict) and next((k for k in s if k in ELEMENT_ACTIONS), None) for s in steps
        )
        hwnd = self._route_window(window) if (window or touches_ui) else None
        # A flow that never touches a window (file_to_clipboard, a shortcut key) belongs to Windows
        # itself, not to whatever app happened to be in front.
        app = self._app_key(hwnd) if hwnd else (window or "windows")
        stable = [self._stable_step(s) for s in steps]
        err = next((ln for ln in out.splitlines() if "✗" in ln), "")[:300]
        secs = float(m.group(1)) if (m := re.search(r"in ([\d.]+)s", out)) else 0.0
        wname = (
            window
            if window and not re.fullmatch(r"w\d+", window.strip())
            else (app.split(".")[0] if hwnd else "")
        )
        rid = exp.record(
            app, intent or "", stable, params, wname, secs, route_id=route, ok=not failed, error=err
        )
        if rid:
            self._last_route = rid

    def _route_window(self, window: str | None) -> int | None:
        """The window a route runs in: the named one, else the one in front; None if it is gone."""
        try:
            return self.e.resolve_window(window) if window else _foreground()
        except WinsightError:
            return None

    def _app_key(self, hwnd: int) -> str:
        """The key the experience graph files a window under (the app, and the site for a browser)."""
        from .learn import app_key

        try:
            return app_key(hwnd, self.e.live_tree(hwnd))
        except Exception:
            return _proc_of(hwnd).lower()

    def _stable_step(self, step: dict) -> dict:
        """Element ids only live for a session: store role + name selectors instead. Long names
        (chat rows carry their last message) keep only their stable start, as a contains-match."""
        s = dict(step)
        for k, v in step.items():
            # An element id (e12) won't exist next time: save the step with a role/name selector instead.
            is_target = k in ELEMENT_ACTIONS or k in ("wait", "expect")
            if is_target and isinstance(v, str) and re.fullmatch(r"\s*e\d+\s*", v):
                entry = self.e.reg.entries.get(v.strip())
                if entry is not None and entry.name:
                    name = entry.name.replace('"', "'")
                    if len(name) <= 40:
                        s[k] = f'{entry.role} "{name}"'
                    else:
                        short = name[:40].rsplit(" ", 1)[0]
                        s[k] = f'{entry.role} ~"{short}"'
        return s

    def _run(
        self, steps: list[dict], window: str | None, timeout: float, save_as: str | None, repeat: int, on
    ) -> str:
        """Run the steps (repeat times), with on-handlers for dialogs that pop up, and build the report."""
        self._on = self._parse_on(on)
        self._handled = 0
        repeat = max(1, min(int(repeat or 1), 50))
        t_start = time.time()
        log: list[str] = []
        self._extracted = []
        self._stats = dict.fromkeys(self._stats, 0)
        self._fresh = None
        self._ledger: list[dict] = []
        before_all = _top_windows()
        self._windows_at_start = set(before_all)
        self._report_hwnd = self._route_window(window) if window else None
        self._baseline(window)
        for rnd in range(1, repeat + 1):
            failed_at = self._run_once(steps, window, timeout, log, f"{rnd}." if repeat > 1 else "")
            if failed_at:
                if save_as and repeat == 1:
                    # Keep what worked; a follow-up run that finishes the flow is saved
                    # as one recipe, so the next replay doesn't hit the same failure.
                    self._drafts[save_as] = self._drafts.get(save_as, []) + steps[: failed_at - 1]
                    log.append(
                        f"recipe {save_as!r} not saved yet: steps 1-{failed_at - 1} are kept. "
                        "Fix the failing step and run the rest with the same save_as; "
                        "the recipe is saved as one flow."
                    )
                return self._finish(log, t_start, failed=True, total=len(steps), rounds=repeat)
        if save_as:
            draft = self._drafts.pop(save_as, []) if repeat == 1 else []
            log.append(
                self.save_recipe(save_as, draft + steps, window, time.time() - t_start, repeat)
                + (f" (joined with {len(draft)} step(s) from the run that failed)" if draft else "")
            )
        hint = self._loop_hint(steps, repeat)
        if hint:
            log.append(hint)
        return self._finish(log, t_start, failed=False, before=before_all, total=len(steps), rounds=repeat)

    def _baseline(self, window: str | None) -> None:
        """Remember the target window as it is now, so the report can list what changed
        instead of repeating the whole window."""
        try:
            hwnd = self.e.resolve_window(window) if window else _foreground()
            if hwnd and not self.e.policy.blocked(_proc_of(hwnd)):
                self.e._remember(self.e.view(hwnd))
        except Exception:
            pass

    @staticmethod
    def _parse_on(on) -> list[tuple[Selector, list[dict]]]:
        """on: {selector: [steps]}: expected surprises and how to handle them, e.g.
        {"button \\"Discard\\"": [{"click": "button \\"Cancel\\""}]}. Checked before each step and
        when a step fails without sending anything; the step then runs (again)."""
        if not on:
            return []
        if isinstance(on, str):
            on = json.loads(on)
        if not isinstance(on, dict):
            raise WinsightError('on must be an object: {"selector that appears": [steps to handle it]}.')
        out = []
        for raw, handler in on.items():
            handler = handler if isinstance(handler, list) else [handler]
            if not all(isinstance(s, dict) for s in handler):
                raise WinsightError(f"on[{raw!r}] must be a list of steps.")
            out.append((checking(parse_selector(raw)), handler))
        return out

    def _handle_surprises(self, wspec: str | None, timeout: float, log: list[str], prefix: str) -> bool:
        """If an "on" trigger is showing, run its handler steps. Returns whether one ran."""
        if not self._on or self._handled >= self.MAX_HANDLED:
            return False
        for sel, handler in self._on:
            try:
                self.locate(sel, wspec, "visible", 0.0)  # one pass: the window, what's in front, popups
            except WinsightError:
                continue
            self._handled += 1
            self._last_handler = handler
            log.append(f"{prefix}! {sel} appeared: handling it ({len(handler)} step(s))")
            saved_on, self._on = self._on, []  # a handler's own steps don't trigger handlers
            try:
                failed = self._run_once(handler, wspec, timeout, log, f"{prefix}!")
            finally:
                self._on = saved_on
            if failed:
                raise WinsightError(f"the handler for {sel} failed at its step {failed}")
            return True
        return False

    def _run_once(
        self, steps: list[dict], window: str | None, timeout: float, log: list[str], prefix: str
    ) -> int:
        """Run the step list once. Returns the failing step's number, or 0."""
        for i, step in enumerate(steps, 1):
            execution.check()
            baseline = (
                self._expect_baseline(step, step.get("window", window)) if isinstance(step, dict) else None
            )
            handled_current = False
            abort = getattr(self, "abort", None)
            if (
                abort is not None and abort.is_set()
            ):  # the caller gave up on this run (timeout): act no further
                raise WinsightError("run aborted: it took longer than its time budget; nothing more was done")
            if isinstance(step, dict) and self._on:
                self._last_handler = None
                if self._handle_surprises(step.get("window", window), timeout, log, prefix) and any(
                    self._same_step(step, h) for h in self._last_handler or []
                ):
                    # The handler just did this very step (the step was there to handle the same dialog):
                    # doing it again would act on whatever replaced the dialog.
                    handled_current = True
            if not isinstance(step, dict):
                raise WinsightError(f'step {i} must be an object like {{"click": "button \'Save\'"}}.')
            action = next((k for k in step if k in ELEMENT_ACTIONS | OTHER_ACTIONS), None)
            if action is None:
                raise WinsightError(
                    f"step {i} has no known action. Use one of: "
                    f"{', '.join(sorted(ELEMENT_ACTIONS | OTHER_ACTIONS))}."
                )
            wspec = step.get("window", window)
            if wspec:
                try:
                    self._report_hwnd = self.e.resolve_window(wspec)
                except WinsightError:
                    pass
            t_out = float(step.get("timeout", timeout))
            optional = bool(step.get("optional", False))
            t0 = time.time()
            rec = {
                "n": i,
                "round": prefix,
                "action": action,
                "status": "done",
                "sent": False,
                "verified": None,
                "retries": 0,
            }
            self._ledger.append(rec)
            for attempt in range(self.MAX_RETRIES + 1):
                self._sending = self._sent = False
                self._note = ""
                try:
                    execution.check()
                    self._expect_count = baseline
                    if handled_current:
                        self._sent = True
                        desc = (self._step_text(step) + " (done by the on-handler)", None)
                    else:
                        desc = self._step(action, step, wspec, t_out)
                    if desc[1] is not None:
                        self._report_hwnd = desc[1]
                    rec["sent"] = self._sent
                    verified = self._verify(step, wspec)
                    rec["verified"] = verified
                    extra = [
                        x
                        for x in (
                            self._note,
                            f"verified: {step['expect']}" if verified else "",
                            f"recovered after {attempt} retr{'y' if attempt == 1 else 'ies'}"
                            if attempt
                            else "",
                        )
                        if x
                    ]
                    log.append(
                        f"{prefix}{i} ✓ {desc[0]} ({time.time() - t0:.1f}s)"
                        + (" · " + " · ".join(extra) if extra else "")
                    )
                    break
                except (WinsightError, comtypes.COMError) as ex:
                    rec["sent"] = self._sent or self._sending
                    if (
                        not rec["sent"]
                        and attempt < self.MAX_RETRIES
                        and self._on
                        and self._handle_surprises(wspec, t_out, log, prefix)
                    ):
                        rec["retries"] += 1
                        log.append(
                            f"{prefix}{i} ↻ {action}: {ex}; nothing was sent, retrying after the handler"
                        )
                        continue
                    if not rec["sent"] and attempt < self.MAX_RETRIES and _transient(ex):
                        rec["retries"] += 1
                        how = self._recover(wspec)
                        log.append(f"{prefix}{i} ↻ {action}: {ex}; nothing was sent, so retrying ({how})")
                        time.sleep(0.2)
                        continue
                    if optional and not rec["sent"]:
                        rec["status"] = "skipped"
                        log.append(f"{prefix}{i} – skipped {action} {step.get(action)!s}: {ex}")
                        break
                    rec["status"] = "failed"
                    if isinstance(ex, _NotVerified):
                        rec["verified"] = False
                    sent = (
                        "its action WAS sent"
                        if self._sent
                        else "its action may have been sent"
                        if self._sending
                        else "nothing was sent"
                    )
                    log.append(f"{prefix}{i} ✗ {action} {step.get(action)!s}: {ex} ({sent})")
                    return i
        return 0

    @staticmethod
    def _step_text(step: dict) -> str:
        action = next((k for k in step if k in ELEMENT_ACTIONS | OTHER_ACTIONS), "?")
        return f"{action} {step.get(action, '')}".strip()

    @staticmethod
    def _same_step(a: dict, b: dict) -> bool:
        """Do two steps do the same thing to the same target (ignoring options like window or timeout)?"""
        acts = ELEMENT_ACTIONS | OTHER_ACTIONS
        ka = next((k for k in a if k in acts), None)
        kb = next((k for k in b if k in acts), None)
        if ka is None or ka != kb or ka not in ELEMENT_ACTIONS:
            return False
        # A handler step with no window of its own runs in the window of the step it interrupted.
        same_window = b.get("window") in (None, a.get("window"))
        return (
            str(parse_selector(str(a[ka]))) == str(parse_selector(str(b[kb])))
            and same_window
            and all(a.get(k) == b.get(k) for k in ("value", "within"))
        )

    def _expect_baseline(self, step: dict, wspec: str | None) -> int | None:
        """For expect_new, require an increase in matching visible results, not an old result or draft."""
        if not step.get("expect_new"):
            return None
        if "expect" not in step or step.get("expect_until", "visible") != "visible":
            raise WinsightError("expect_new requires expect with expect_until='visible'.")
        sel = checking(scoped_selector(str(step["expect"]), step.get("expect_within")))
        if sel.eid or sel.index:
            raise WinsightError("expect_new needs an unindexed role/name selector, not an element id.")
        count = 0
        for hwnd in self._scopes(wspec):
            tree = self._read(hwnd)
            if tree is None:
                raise WinsightError("Could not read the expectation baseline; nothing was sent.")
            count = max(count, sum(n.visible for n in match(tree, sel)))
        self._fresh = None
        return count

    def _verify(self, step: dict, wspec: str | None) -> bool | None:
        """The step's "expect" check: did the action have the effect it was meant to?"""
        if "expect" not in step:
            return None
        sel = checking(scoped_selector(str(step["expect"]), step.get("expect_within")))
        if step.get("expect_new"):
            baseline = getattr(self, "_expect_count", None)
            if baseline is None:
                raise _NotVerified("expect_new has no pre-action baseline; check before resending")
            sel = replace(sel, min_count=baseline + 1)
        until = str(step.get("expect_until", "visible"))
        try:
            self.locate(sel, wspec, until, float(step.get("expect_timeout", 5.0)))
        except WinsightError as ex:
            raise _NotVerified(f"sent, but not verified: expected {sel} to be {until} ({ex})") from None
        return True

    def _loop_hint(self, steps: list[dict], repeat: int) -> str | None:
        """Two runs in a row with the same shape (same actions and roles, different
        names) are one loop done by hand: say how to make it one call."""
        sig = []
        for st in steps:
            action = next((k for k in st if k in ELEMENT_ACTIONS | OTHER_ACTIONS), "")
            target = str(st.get(action, ""))
            role = _SEL.match(target)
            sig.append(
                (action, role.group("role") if role and action not in ("key", "type_text") else target)
            )
        sig = tuple(sig)
        if repeat > 1:
            self._last_sig, self._sig_runs = sig, 0
            return None
        self._sig_runs = self._sig_runs + 1 if sig == self._last_sig else 1
        self._last_sig = sig
        if self._sig_runs >= 2:
            return (
                "hint: this run has the same shape as the previous one with different names. "
                'Make the changing target positional (e.g. text ~"minutes" [1]) and do the '
                "rest in one call with repeat=N."
            )
        return None

    def _step(self, action: str, step: dict, wspec: str | None, t_out: float) -> tuple[str, int | None]:
        """Do one step: find its target, act on it, and check its expectation."""
        e = self.e
        if action in ELEMENT_ACTIONS:
            sel = scoped_selector(str(step[action]), step.get("within"))
            into_view = action == "scroll_into_view"
            hwnd, node = self.locate(
                sel,
                wspec,
                "exists" if into_view else "ready",
                t_out,
                offscreen=into_view,
                autoscroll=not into_view,
            )
            entry = e._live(sel.eid) if sel.eid else e.reg.rebind(e.reg.assign(node, hwnd), node, hwnd)
            if (
                into_view
                and node is not None
                and node.visible
                and e._point_in(
                    e.top_hwnd(hwnd), (node.rect[0] + node.rect[2]) // 2, (node.rect[1] + node.rect[3]) // 2
                )
            ):
                return f'scroll_into_view {entry.role} "{entry.name[:50]}" [already in view]', hwnd
            value = step.get("value")
            if value is not None:
                value = str(value)
            self._flush_pending()
            pending = None
            if self.learner:
                before = self._seen.get(hwnd)
                if before is None:
                    before = self._read(hwnd)
                pending = self.learner.begin(action, entry, before)
            url = self._url(hwnd)
            execution.check()
            self._sending = True
            how = e.perform(entry, action, value)
            self._acted()
            self._pending = pending
            if url is not None and self._navigated(hwnd, url):
                how += f", page changed, settled in {self._settle_page(hwnd):.1f}s"
            return f'{action} {entry.role} "{entry.name[:50]}" [{how}]', hwnd
        if action == "wait":
            sel = checking(scoped_selector(str(step["wait"]), step.get("within")))
            until = str(step.get("until", "visible"))
            hwnd, node = self.locate(sel, wspec, until, t_out)
            return f"wait {sel} → {until}", hwnd
        if action == "extract":
            sel = scoped_selector(str(step["extract"]), step.get("within"))
            limit = max(1, min(int(step.get("limit", 10)), 100))
            label = str(step.get("as") or sel)
            hwnd, where, rows = self.extract_rows(sel, wspec, limit, t_out)
            self._extracted.append((label, where, rows))
            return f"extract {sel} → {len(rows)} row(s)", hwnd
        self._flush_pending()
        if action == "key":
            hwnd = e.resolve_window(wspec)
            execution.check()
            self._sending = True
            e.press_keys(hwnd, str(step["key"]), int(step.get("repeat", 1)))
            self._acted()
            return f"key {step['key']}", hwnd
        if action == "type_text":
            hwnd = e.resolve_window(wspec)
            execution.check()
            self._sending = True
            e.type_into(hwnd, str(step["type_text"]))
            self._acted()
            return f"type_text ({len(str(step['type_text']))} chars)", hwnd
        if action == "launch":
            execution.check()
            self._sending = True
            h = e.launch_raw(str(step["launch"]), wait=t_out)
            self._acted()
            return f"launch {step['launch']} → {e.reg.wid(h) if h else 'no new window'}", h
        if action == "focus_window":
            deadline = time.time() + t_out
            while True:
                try:
                    hwnd = e.resolve_window(str(step["focus_window"]))
                    break
                except WinsightError:
                    if time.time() > deadline:
                        raise
                    time.sleep(0.2)
            e._check(hwnd)
            e.require_front(hwnd)  # fails loudly instead of reporting a focus that didn't happen
            self._acted()
            return f"focus_window {e.describe_window(hwnd)}", hwnd
        if action == "click_at":
            # A screen position from ocr / bounds: "412,318". For drawn UIs with no elements.
            try:
                x, y = (int(float(v)) for v in str(step["click_at"]).replace(" ", "").lstrip("@").split(","))
            except ValueError:
                raise WinsightError(
                    'click_at needs "x,y" screen coordinates, e.g. {"click_at": "412,318"}.'
                ) from None
            hwnd = e.resolve_window(wspec)
            execution.check()
            self._sending = True
            e.click_at(x, y, e.reg.wid(hwnd), double=bool(step.get("double")))
            self._acted()
            return f"click_at {x},{y}", hwnd
        if action == "file_to_clipboard":
            # The file itself (as Explorer's Ctrl+C), ready to paste into a chat, mail or document.
            from .clip import ClipboardError, files_to_clipboard

            raw = step["file_to_clipboard"]
            try:
                execution.check()
                self._sending = True
                paths = files_to_clipboard(raw if isinstance(raw, list) else [str(raw)])
            except ClipboardError as ex:
                raise WinsightError(f"file_to_clipboard: {ex}") from None
            audit("file_to_clipboard", files=len(paths))
            self._acted()
            return f"file_to_clipboard {', '.join(p.rsplit(chr(92), 1)[-1] for p in paths)}", None
        if action == "pause":
            secs = min(float(step["pause"]), 10.0)
            time.sleep(secs)
            self._gen += 1
            return f"pause {secs:g}s", None
        raise WinsightError(f"Unsupported action {action}.")

    def extract_rows(self, sel: Selector, wspec: str | None, limit: int, timeout: float):
        """Rows of text around each visible anchor, in on-screen order.

        A row is the largest ancestor of an anchor that contains no other anchor.
        Waits until `limit` anchors are visible or their count stops changing.
        If none appear before the timeout, it returns zero rows rather than an
        error, so one empty page doesn't stop a repeated run."""
        deadline = time.time() + timeout
        prev, best = -1, None
        while True:
            best = None
            for hwnd in self._scopes(wspec):
                tree = self._read(hwnd)
                if tree is None:
                    continue
                self._after_read(hwnd, tree)
                anchors = [n for n in tree.walk() if n is not tree and n.visible and _score(n, sel)]
                if anchors:
                    best = (hwnd, tree, anchors)
                    break
            count = len(best[2]) if best else 0
            if best and (count >= limit or count == prev):
                break
            prev = count
            if time.time() >= deadline:
                break
            time.sleep(0.25)
        if best is None:
            hwnd = self.e.resolve_window(wspec) if wspec else _foreground()
            tree = self._read(hwnd) if hwnd else None
            return hwnd, self._where(hwnd, tree), []
        hwnd, tree, anchors = best
        if all(n.role in ("document", "edit") for n in anchors):
            # A text field's content is its text, not the names inside it (a document's name is just
            # "Text editor"): give the text itself, one row per field.
            rows = []
            for n in anchors[:limit]:
                text = "" if n.password else (_field_text(control(n.el)) or "")
                rows.append(text.replace("\r\n", "\n").replace("\r", "\n")[:2000])
            return hwnd, self._where(hwnd, tree), rows
        raw = [self._row_texts(seq) for seq in _segment_rows(tree, anchors)][:limit]
        # Labels present in every row ("Like", "Reply", "Edit") carry no information.
        if len(raw) >= 3:
            common = set(raw[0]).intersection(*raw[1:])
            raw = [[p for p in r if p not in common] for r in raw]
        rows = [" · ".join(" ".join(p.split())[:200] for p in r) for r in raw]
        return hwnd, self._where(hwnd, tree), rows

    @staticmethod
    def _row_texts(seq: list[Node]) -> list[str]:
        """The readable texts of one row (names, links, buttons), without duplicates or picture labels."""
        parts: list[str] = []
        for x in seq:
            name = (x.name or "").strip()
            if not name or x.password or not x.visible:
                continue
            if x.role not in ("text", "hyperlink", "button", "edit", "listitem", "dataitem", "menuitem"):
                continue
            if name.endswith("profile picture") or name in parts:
                continue
            parts.append(name)
        return parts

    def _where(self, hwnd: int, tree: Node | None) -> str:
        """Where a window is: a browser's URL, else the window title."""
        if not hwnd:
            return "no window"
        if tree is not None and _proc_of(hwnd).lower() in BROWSERS:
            doc = page_doc(tree, hwnd)
            if doc is not None and doc.value:
                return doc.value  # a web page's document carries its URL
            for n in tree.walk():
                if n.role == "edit" and "address" in n.name.lower() and n.value:
                    return n.value
        return self.e.describe_window(hwnd)

    def _flush_pending(self, after: Node | None = None) -> None:
        """Record the last action's effect. Uses the given read, or one cheap read."""
        p, self._pending = self._pending, None
        if p is None or not self.learner:
            return
        try:
            if after is None and user32.IsWindow(p.hwnd):
                after = self._read(p.hwnd)
            self.learner.complete(p, after_tree=after)
        except Exception:
            pass

    def _summary(self, failed: bool, total: int, rounds: int, secs: float) -> list[str]:
        """The structured part of the report: status, step ledger, what to do next."""
        led = self._ledger
        st = self._stats
        done = [
            r["n"] for r in led if r["status"] == "done" and r["round"] == (led[-1]["round"] if led else "")
        ]
        verified = sum(1 for r in led if r["verified"])
        retries = sum(r["retries"] for r in led)
        reads = f"reads {st['page']} page/{st['window']} window/{st['reused']} reused"
        if st["scrolled"]:
            reads += f"/{st['scrolled']} auto-scrolled"
        if not failed:
            head = (
                f"status: done in {secs:.1f}s · {total} step(s)"
                + (f" × {rounds}" if rounds > 1 else "")
                + f" · verified {verified} · retries {retries} · {reads}"
            )
            return [head]
        bad = led[-1]
        rnd = bad["round"]
        head = (
            f"status: FAILED at step {rnd}{bad['n']} of {total} after {secs:.1f}s · verified {verified}"
            f" · retries {retries} · {reads}"
        )
        out = [head]
        not_run = list(range(bad["n"] + 1, total + 1))
        sent = (
            "its action WAS sent, so check its effect before sending it again"
            if bad["sent"]
            else "nothing was sent, so it is safe to retry it"
        )
        if bad["verified"] is False:
            sent = "its action WAS sent but the expected result did not appear; check before resending"
        out.append(
            f"resume: steps {_span(done) or 'none'} done (do not send again); step {bad['n']} failed, "
            f"{sent}" + (f"; steps {_span(not_run)} not run" if not_run else "")
        )
        return out

    def _finish(
        self,
        log: list[str],
        t_start: float,
        failed: bool,
        before: list[int] | None = None,
        total: int = 0,
        rounds: int = 1,
    ) -> str:
        """The run's report: status line, what happened at each step, and the screen it stopped on."""
        self._flush_pending()
        self._seen.clear()
        self._fresh = None
        fg = _foreground()
        if fg and user32.IsIconic(fg):
            execution.dispatch(user32.ShowWindow, fg, 9)
        out = self._summary(failed, total, rounds, time.time() - t_start) + log
        if self._extracted:
            out.append("extracted:")
            for n, (label, where, rows) in enumerate(self._extracted, 1):
                out.append(f"#{n} {where}  ({label}, {len(rows)} row(s))")
                out += [f"  {k}. {r}" for k, r in enumerate(rows, 1)] or ["  (nothing found)"]
            self._extracted = []
            if not failed:  # the data is the answer; skip the screen
                if fg:
                    out.append("focused: " + self.e.describe_window(fg))
                return "\n".join(out)
        target = getattr(self, "_report_hwnd", None) or fg
        if target and not self.e.policy.blocked(_proc_of(target)):
            v = self.e.settle(target, 2.0)
            if v is not None:
                if failed:
                    out.append("where it stopped:")
                    out.append(self.e._format(v, self.e._remember(v), 40))
                else:  # only what changed since the run started
                    out.append("changes: " + self.e._diff(v, limit=20))
            if fg and fg != target:
                out.append("focused: " + self.e.describe_window(fg))
        elif fg:
            out.append(
                f"focused: {self.e.describe_window(fg)}: blocked by policy "
                "(a security/sign-in prompt?). Ask the user to complete it."
            )
        return "\n".join(out)

    # ----- recipes ----------------------------------------------------------

    @staticmethod
    def _path():
        """The file recipes are stored in."""
        return data_dir() / "recipes.json"

    def _load(self) -> dict:
        """All saved recipes ({} if there are none yet or the file is unreadable)."""
        try:
            return json.loads(self._path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _store(self, data: dict) -> None:
        """Save all recipes, through a temporary file so a crash can't leave half a file."""
        save_json(self._path(), data, indent=2)

    def save_recipe(
        self, name: str, steps: list[dict], window: str | None, secs: float, repeat: int = 1
    ) -> str:
        """Save a flow under a name for run_recipe (refused if it uses element ids, gone by then)."""
        for st in steps:
            for k, v in st.items():
                if isinstance(v, str) and re.fullmatch(r"\s*e\d+\s*", v):
                    return (
                        f"not saved as recipe {name!r}: step uses element id {v.strip()}, which won't "
                        "exist next time. Use role/name selectors."
                    )
                if k == "window" and isinstance(v, str) and re.fullmatch(r"\s*w\d+\s*", v):
                    return (
                        f"not saved as recipe {name!r}: window id {v.strip()} won't exist next time. "
                        'Use a process name like "notepad" or "chrome".'
                    )
        if window and re.fullmatch(r"\s*w\d+\s*", window):
            return f"not saved as recipe {name!r}: use a process name instead of window id {window}."
        with self._recipes_lock:
            data = self._load()
            prev = data.get(name, {})
            data[name] = {
                "steps": steps,
                "window": window,
                "repeat": repeat,
                "saved": datetime.now().isoformat(timespec="seconds"),
                "runs": prev.get("runs", 0) + 1,
                "last_secs": round(secs, 1),
            }
            self._store(data)
        audit("recipe_saved", name=name, steps=len(steps))
        return f"saved recipe {name!r} ({len(steps)} steps)"

    def list_recipes(self, query: str | None = None) -> str:
        """The saved recipes, one line each with the variables they take."""
        data = self._load()
        q = _fold(query or "")
        rows = []
        for name, r in sorted(data.items()):
            if q and q not in _fold(name):
                continue
            vars_ = sorted(set(re.findall(r"\{(\w+)\}", json.dumps(r["steps"]))))
            v = f" · vars: {', '.join(vars_)}" if vars_ else ""
            rows.append(
                f'"{name}" · {len(r["steps"])} steps · window {r.get("window") or "focused"} '
                f"· last {r.get('last_secs', '?')}s{v}"
            )
        return "\n".join(rows) if rows else "(no recipes yet; run(steps, save_as=...) creates one)"

    def show_recipe(self, name: str) -> dict:
        """One saved recipe in full."""
        data = self._load()
        if name not in data:
            raise WinsightError(f"No recipe named {name!r}. Call recipes() to list them.")
        return data[name]

    def run_recipe(
        self, name: str, variables: dict | None = None, window: str | None = None, repeat: int | None = None
    ) -> str:
        """Run a saved recipe with its {variables} filled in."""
        r = self.show_recipe(name)
        steps = json.loads(json.dumps(r["steps"]))
        variables = {k: str(v) for k, v in (variables or {}).items()}

        def fill(v):
            """One step value with its {variables} filled in; raises if any is left unfilled."""
            if isinstance(v, str):
                for k, val in variables.items():
                    v = v.replace("{" + k + "}", val)
                missing = re.findall(r"\{(\w+)\}", v)
                if missing:
                    raise WinsightError(f"recipe {name!r} needs variable(s): {', '.join(missing)}")
            return v

        steps = [{k: fill(v) for k, v in st.items()} for st in steps]
        out = self.run(steps, window or r.get("window"), repeat=repeat or r.get("repeat", 1))
        if out.startswith(("done", "status: done")):
            with self._recipes_lock:
                data = self._load()
                if name in data:
                    data[name]["runs"] = data[name].get("runs", 0) + 1
                    self._store(data)
        return f"recipe {name!r}: " + out

    def delete_recipe(self, name: str) -> str:
        """Delete a saved recipe."""
        with self._recipes_lock:
            data = self._load()
            if data.pop(name, None) is None:
                raise WinsightError(f"No recipe named {name!r}.")
            self._store(data)
        return f"deleted recipe {name!r}"
