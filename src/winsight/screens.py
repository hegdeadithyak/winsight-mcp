"""The screen graph: an app's screens as nodes, the actions between them as edges.

The learned map (map()) knows single hops ("click Attach -> shows Document, Photos & videos"). This turns
every observed action into a graph edge between two *screens*, so a planner can search for a path:
"from the chat screen, which clicks reach a screen that has Document and Send?"

    node  = a screen of an app: its stable controls (buttons, tabs, menu items, fields, checkboxes),
            never list rows, chat rows or text (they change, and they hold people's content).
            Screens that differ in only a few controls are the same node (Jaccard similarity).
    edge  = an action on a control (click button "Attach") from one screen to another, with how many
            times it was seen and by whom: the person (watched), an agent (Friday, run()), or peek-ahead.

Three sources feed it: observe.py (the person's own clicks, when they opted in), the learner (every
action winsight performs or peeks). Stored locally in %LOCALAPPDATA%\\winsight\\screens.json.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections import deque
from pathlib import Path

from .store import save_json

# Controls that make up a screen's identity. Rows of lists (chats, files, videos) and text are content.
STRUCTURAL = {
    "button",
    "splitbutton",
    "tabitem",
    "menuitem",
    "edit",
    "combobox",
    "checkbox",
    "radiobutton",
    "slider",
    "spinner",
    "hyperlink",
    "headeritem",
    "window",
    "menu",
}
ITEM_ROLES = {"dataitem", "listitem", "treeitem"}  # their names are content: an action on one is generic
SAME_SCREEN = 0.6  # Jaccard similarity at which two observed screens are the same node
NEW_SCREEN_ADDS = 5  # ...unless this many controls appeared: a menu or pane opened over it
MAX_LABELS = 80
MAX_NODES_PER_APP = 400
_LABEL = re.compile(r'^(\w+) "(.*)"$')


NAV_MAX_ITEMS = 30  # a list this short, of plain names, is navigation (a menu, a pane), not content
_FILE_NAME = re.compile(r"\.\w{1,5}$")


def structural(labels) -> list[str]:
    """The labels that identify a screen (role "name"), stable order. Rows of a list are content (chats with
    times, files, videos) and are left out, unless the list is navigation: a few short names with no digits,
    like Calculator's "Scientific / Graphing / Programmer" pane or a settings sidebar."""
    out, items = [], []
    for lab in labels:
        m = _LABEL.match(str(lab).split(" [")[0])
        if not m or not m.group(2):
            continue
        role, name = m.group(1), m.group(2)
        if role in STRUCTURAL:
            safe = recorded_label(
                role, name
            )  # a content link or an address in a label never becomes identity
            if safe != "(content)":
                out.append(f'{role} "{safe}"')
        elif role in ITEM_ROLES:
            items.append((role, name))
    if items and len(items) <= NAV_MAX_ITEMS and all(is_nav_name(n) for _, n in items):
        out += [f'{r} "{n}"' for r, n in items]
    return sorted(set(out))[:MAX_LABELS]


def is_nav_name(name: str) -> bool:
    """A plain navigation label: short, no digits (chat rows carry times, mails dates, videos durations),
    and not a file name (friday.png)."""
    return bool(name) and len(name) <= 40 and not re.search(r"\d", name) and not _FILE_NAME.search(name)


CONTROL_ROLES = {
    "button",
    "splitbutton",
    "tabitem",
    "menuitem",
    "checkbox",
    "radiobutton",
    "combobox",
    "slider",
    "spinner",
    "headeritem",
    "edit",
    "menu",
    "window",
}
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_NUMBER = re.compile(r"\+?\d[\d\s,.:/-]*\d|\d")


def recorded_label(role: str, name: str, nav: bool = False) -> str:
    """The name to store for a control someone used: never content.

    - a row of a list: its name only if the list is navigation (nav), else "(a row)"
    - a control (button, tab, menu item, field...): its label, with numbers and email addresses masked
      ("Contact info +00 00000 00000" -> "Contact info #")
    - a link: only a short plain navigation label ("Home", "Settings"); a link that is content (a mail
      subject, a message) is "(content)"
    - anything else (text, documents, images...): "(content)"
    """
    if role in ITEM_ROLES:
        return name if nav else "(a row)"
    if role in CONTROL_ROLES:
        return _NUMBER.sub("#", _EMAIL.sub("(email)", name)).strip()[:60] or "(content)"
    if role == "hyperlink" and is_nav_name(name):
        return name
    return "(content)"


def action_key(action: str, role: str, name: str, nav: bool = False) -> str:
    """What is stored for an action. A row of a list is content (a chat with someone, a file name), so the
    action is recorded generically: 'click dataitem (a row)'; unless the row is navigation (nav=True)."""
    if role in ITEM_ROLES and not nav:
        return f"{action} {role} (a row)"
    return f'{action} {role} "{name}"'


def _jaccard(a: set, b: set) -> float:
    """Overlap of two label sets (0 = nothing shared, 1 = the same): how alike two screens are."""
    return len(a & b) / len(a | b) if a or b else 1.0


def step_for(key: str) -> dict | None:
    """An action key as a run() step: 'click button "Attach"' -> {"click": 'button "Attach"'}. Templated
    names ('# other people') become a contains-match on their longest fixed part."""
    m = re.match(r'^(\w+) (\w+) "(.*)"$', key)
    if not m:
        return None
    action, role, name = m.groups()
    if "#" in name:
        part = max(name.split("#"), key=len).strip()
        return {action: f'{role} ~"{part}"'} if part else None
    return {action: f'{role} "{name}"'}


class ScreenGraph:
    def __init__(self, path: Path | None = None) -> None:
        """The screen graph store (screens.json): per app, screens and the clicks between them."""
        if path is None:
            from .engine import data_dir

            path = data_dir() / "screens.json"
        self.path = path
        self._lock = threading.RLock()
        self.apps: dict[str, dict] = {}
        self._mtime = 0.0
        self._dirty = 0
        self._load()

    # ----- storage ------------------------------------------------------------------
    def _load(self) -> None:
        """Re-read the store if another process changed it since the last read."""
        try:
            m = self.path.stat().st_mtime
        except OSError:
            return
        if m == self._mtime:
            return
        try:
            self.apps = json.loads(self.path.read_text(encoding="utf-8")).get("apps", {})
            self._mtime = m
        except (OSError, ValueError):
            pass

    def save(self) -> None:
        """Save the graph through a temporary file."""
        with self._lock:
            save_json(self.path, {"version": 1, "apps": self.apps}, indent=None)
            self._mtime = self.path.stat().st_mtime
            self._dirty = 0

    # ----- nodes and edges ----------------------------------------------------------
    def node(self, app: str, labels, create: bool = True) -> str | None:
        """The node id for a screen of this app: the most similar known screen, or a new one."""
        labs = structural(labels)
        if not labs:
            return None
        s = set(labs)
        with self._lock:
            a = self.apps.setdefault(app, {"nodes": {}, "edges": {}})
            best, score = None, 0.0
            for nid, n in a["nodes"].items():
                known = set(n["labels"])
                j = _jaccard(s, known)
                # A menu or pane that opened over a screen adds many controls: that's another screen,
                # however much of the old one still shows.
                if j > score and len(s - known) < NEW_SCREEN_ADDS and len(known - s) < NEW_SCREEN_ADDS * 2:
                    best, score = nid, j
            if best is not None and score >= SAME_SCREEN:
                n = a["nodes"][best]
                n["seen"] += 1
                n["last"] = time.time()
                if score < 0.95:  # learn the screen's small variants, keeping the identity compact
                    n["labels"] = sorted(set(n["labels"]) | s)[:MAX_LABELS]
                return best
            if not create:
                return None
            if len(a["nodes"]) >= MAX_NODES_PER_APP:  # forget the least seen screen
                del a["nodes"][min(a["nodes"], key=lambda k: a["nodes"][k]["seen"])]
            nid = f"s{len(a['nodes'])}_{int(time.time() * 1000) % 10**6:x}"
            a["nodes"][nid] = {"labels": labs, "seen": 1, "last": time.time()}
            return nid

    def record(
        self, app: str, before, key: str, after, source: str = "agent", opened: list | None = None
    ) -> bool:
        """One action: from the screen 'before' (labels) by 'key' to the screen 'after' (or a window it
        opened). source: 'user' (watched), 'agent' or 'peek'. Returns whether an edge was stored."""
        with self._lock:
            self._load()
            src = self.node(app, before)
            target_labels = (opened[0].get("shows") if opened else None) or after
            dst = self.node(app, target_labels)
            if src is None or dst is None:
                return False
            edges = self.apps[app]["edges"]
            e = edges.setdefault(
                f"{src}|{key}", {"from": src, "key": key, "to": dst, "n": 0, "by": {}, "last": 0.0}
            )
            e["to"], e["n"], e["last"] = dst, e["n"] + 1, time.time()
            e["by"][source] = e["by"].get(source, 0) + 1
            self._dirty += 1
            if self._dirty >= 5:
                self.save()
            return True

    # ----- recall: paths ------------------------------------------------------------
    def paths(self, app: str, goal: str, start_labels=None, limit: int = 3, max_depth: int = 6) -> list[dict]:
        """Known click paths in an app toward a screen whose controls match the goal's words.
        start_labels: the screen now (labels); without it, every known screen is a start."""
        with self._lock:
            self._load()
            apps = (
                [k for k in self.apps if app and (app.lower() == k or app.lower() in k)]
                if app
                else list(self.apps)
            )
            words = {w for w in re.findall(r"[a-z0-9]{3,}", goal.lower())}
            results = []
            for k in apps:
                a = self.apps[k]
                nodes, edges = a["nodes"], list(a["edges"].values())
                if not nodes or not words:
                    continue

                def goal_score(nid: str, keys=(), nodes=nodes) -> float:
                    """How much of the goal a path covers (the controls it clicks, the screen it reaches)."""
                    text = (" ".join(nodes[nid]["labels"]) + " " + " ".join(keys)).lower()
                    return sum(1 for w in words if w in text) / len(words)

                starts = [self.node(k, start_labels, create=False)] if start_labels else list(nodes)
                starts = [s for s in starts if s]
                out_edges: dict[str, list] = {}
                for e in edges:
                    out_edges.setdefault(e["from"], []).append(e)
                for s in starts:
                    if goal_score(s) >= 0.99:
                        continue  # already there
                    seen, queue = {s}, deque([(s, [])])
                    while queue:
                        nid, path = queue.popleft()
                        if len(path) >= max_depth:
                            continue
                        for e in sorted(out_edges.get(nid, []), key=lambda x: -x["n"]):
                            if e["to"] in seen:
                                continue
                            seen.add(e["to"])
                            p = path + [e]
                            g = goal_score(e["to"], [x["key"] for x in p])
                            if g > 0:
                                labs = nodes[e["to"]]["labels"]
                                matching = [lab for lab in labs if any(w in lab.lower() for w in words)]
                                results.append(
                                    {
                                        "app": k,
                                        "score": g,
                                        "steps": [x["key"] for x in p],
                                        "evidence": min(x["n"] for x in p),
                                        # the labels that match the goal first, then the rest
                                        "reaches": (matching + [x for x in labs if x not in matching])[:12],
                                    }
                                )
                            queue.append((e["to"], p))
            results.sort(key=lambda r: (-r["score"], len(r["steps"]), -r["evidence"]))
            best, seen_paths = [], set()
            for r in results:
                sig = (r["app"], tuple(r["steps"]))
                if sig not in seen_paths:
                    seen_paths.add(sig)
                    best.append(r)
                if len(best) >= limit:
                    break
            return best

    def stats(self) -> dict:
        """Per app: how many screens and edges, and how many edges each source (agent, person) taught."""
        with self._lock:
            self._load()
            out = {}
            for app, a in self.apps.items():
                by: dict[str, int] = {}
                for e in a["edges"].values():
                    for src, n in e["by"].items():
                        by[src] = by.get(src, 0) + n
                out[app] = {"screens": len(a["nodes"]), "edges": len(a["edges"]), "by": by}
            return out


def describe_paths(found: list[dict]) -> str:
    """Paths found by the graph, in words, each with the run steps that replay it."""
    if not found:
        return "no known path yet"
    lines = []
    for r in found:
        steps = [step_for(k) for k in r["steps"]]
        runnable = all(steps)
        lines.append(
            f"{r['app']}: {' → '.join(r['steps'])}  (reaches {', '.join(r['reaches'][:6])}; "
            f"seen {r['evidence']}×{'; as run steps: ' + json.dumps(steps) if runnable else ''})"
        )
    return "\n".join(lines)
