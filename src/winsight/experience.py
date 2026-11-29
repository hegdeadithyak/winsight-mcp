"""The experience graph: flows that worked, kept as reusable routes, stronger with every success.

Why this exists
---------------
An agent facing a task it has done before ("send a file to a chat in WhatsApp") still explores:
it tries two or three ways and one works. The way that worked was thrown away. Here every
successful ``run`` becomes (or strengthens) a *route*:

    node  = an app, or a kind of web page ("whatsapp.root.exe", "youtube.com/watch"): the same
            keys the learned map (map()) files knowledge under, so the two connect
    edge  = a route: a templated step list that reaches a goal from that app, with its intent
            ("send a file to a chat"), its parameters ($file, $chat, $text), and its record:
            successes, failures, when it last worked, how long it took, the last error

Every success strengthens a route; every failure weakens it and keeps the reason. Asking
``best(query)`` ranks routes by how well they match, how reliable they are and how recently
they worked, so the latest way that works wins. Replaying a route is ONE call instead of a
model exploring step by step.

What is stored is the flow's structure: element ids are rewritten as role + name selectors
(ids don't survive sessions), and free text, file paths and other request-specific values become
$parameters, with the last values kept only as examples, locally on this PC.
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
from pathlib import Path

from .store import save_json

MAX_ROUTES = 500
HALF_LIFE_DAYS = 21.0  # a route unused for 3 weeks counts half as much as a fresh one
_WORD = re.compile(r"[a-z0-9]+")
_PARAM = re.compile(r"\$(\w+)|\$\{(\w+)\}")
_STOP = {
    "a",
    "an",
    "the",
    "to",
    "in",
    "on",
    "of",
    "and",
    "it",
    "my",
    "me",
    "for",
    "with",
    "this",
    "that",
    "please",
    "then",
    "into",
    "from",
    "at",
    "is",
    "be",
    "can",
    "you",
    "i",
}
# Step values that are always request-specific: they become parameters.
_FREE_TEXT = ("type_text", "file_to_clipboard")
_VALUE_ACTIONS = ("set_value", "type", "select")
ACTION_KEYS = (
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
    "wait",
    "key",
    "type_text",
    "launch",
    "focus_window",
    "pause",
    "extract",
    "click_at",
    "file_to_clipboard",
)


def _words(text: str) -> set[str]:
    """The meaningful words of a text (lower case, no stop words), for matching requests to routes."""
    return {w for w in _WORD.findall(str(text).lower()) if w not in _STOP and len(w) > 1}


def _action(step: dict) -> str:
    """The action of a step ('click', 'set_value', ...)."""
    return next((k for k in step if k in ACTION_KEYS), "")


def signature(steps: list[dict]) -> str:
    """What makes two routes the same flow: the actions and their targets, ignoring parameter values."""
    parts = []
    for s in steps:
        a = _action(s)
        target = s.get(a)
        parts.append(f"{a}:{target if a not in _FREE_TEXT else '$'}")
    return "|".join(parts)


def templatize(steps: list[dict], params: dict | None) -> tuple[list[dict], dict]:
    """Turn a concrete step list into a reusable template.

    Values passed as params are put back as $name. Free text (type_text), file paths
    (file_to_clipboard) and typed values (set_value/type) that aren't params yet become new
    parameters ($text, $file, $value, numbered if needed). Returns (template, example values)."""
    params = dict(params or {})
    by_value = {str(v): k for k, v in params.items() if str(v)}
    examples: dict[str, str] = {k: str(v) for k, v in params.items()}
    used = set(params)

    def name_for(base: str) -> str:
        """A parameter name not used yet (name, name2, name3, ...)."""
        if base not in used:
            used.add(base)
            return base
        i = 2
        while f"{base}{i}" in used:
            i += 1
        used.add(f"{base}{i}")
        return f"{base}{i}"

    def put_back(value: str) -> str:
        # Longest values first so "C:\\a\\b.png" is replaced before "b.png".
        """Replace the values that became parameters with their $name placeholders."""
        for v in sorted(by_value, key=len, reverse=True):
            if v and v in value:
                value = value.replace(v, f"${by_value[v]}")
        return value

    out = []
    for s in steps:
        s = dict(s)
        a = _action(s)
        for k, v in list(s.items()):
            if isinstance(v, str):
                s[k] = put_back(v)
        if a in _FREE_TEXT and isinstance(s.get(a), str) and "$" not in s[a]:
            p = name_for("file" if a == "file_to_clipboard" else "text")
            examples[p], s[a] = s[a], f"${p}"
        if (
            a in _VALUE_ACTIONS
            and isinstance(s.get("value"), str)
            and "$" not in s["value"]
            and len(s["value"]) > 2
        ):
            p = name_for("value")
            examples[p], s["value"] = s["value"], f"${p}"
        out.append(s)
    return out, examples


def fill(value, params: dict):
    """Fill $name placeholders in a value (string, list or dict) from params."""
    if isinstance(value, str):
        return _PARAM.sub(lambda m: str(params.get(m.group(1) or m.group(2), m.group(0))), value)
    if isinstance(value, list):
        return [fill(v, params) for v in value]
    if isinstance(value, dict):
        return {k: fill(v, params) for k, v in value.items()}
    return value


def param_names(steps: list[dict]) -> list[str]:
    """The $name placeholders a route's steps use, in order of first use."""
    found = []
    for m in _PARAM.finditer(json.dumps(steps, ensure_ascii=False)):
        n = m.group(1) or m.group(2)
        if n not in found:
            found.append(n)
    return found


class Experience:
    def __init__(self, path: Path | None = None) -> None:
        """The experience graph store (experience.json)."""
        if path is None:
            from .engine import data_dir

            path = data_dir() / "experience.json"
        self.path = path
        self._lock = threading.RLock()
        self.routes: dict[str, dict] = {}
        self._mtime = 0.0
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
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self.routes = {r["id"]: r for r in data.get("routes", []) if isinstance(r, dict) and r.get("id")}
        self._mtime = m

    def _save(self) -> None:
        """Save, keeping only the MAX_ROUTES strongest routes, through a temporary file."""
        if len(self.routes) > MAX_ROUTES:  # forget the weakest
            keep = sorted(self.routes.values(), key=self.strength, reverse=True)[:MAX_ROUTES]
            self.routes = {r["id"]: r for r in keep}
        save_json(self.path, {"version": 1, "routes": list(self.routes.values())})
        self._mtime = self.path.stat().st_mtime

    # ----- learning -----------------------------------------------------------------
    def record(
        self,
        app: str,
        intent: str,
        steps: list[dict],
        params: dict | None = None,
        window: str | None = None,
        secs: float = 0.0,
        route_id: str | None = None,
        ok: bool = True,
        error: str = "",
    ) -> str | None:
        """A run finished. A success creates or strengthens a route; a failure of a known route
        weakens it. Returns the route id (None if nothing was recorded)."""
        with self._lock:
            self._load()
            now = time.time()
            if route_id and route_id in self.routes:
                r = self.routes[route_id]
            elif ok:
                template, examples = templatize(steps, params)
                sig = f"{app}|{signature(template)}"
                r = next((x for x in self.routes.values() if x.get("sig") == sig), None)
                if r is None:
                    rid = f"r{int(now * 1000) % 10**9:x}{len(self.routes)}"
                    r = self.routes[rid] = {
                        "id": rid,
                        "app": app,
                        "intent": "",
                        "sig": sig,
                        "steps": template,
                        "params": param_names(template),
                        "examples": {},
                        "window": window or "",
                        "ok": 0,
                        "fail": 0,
                        "last_ok": 0.0,
                        "last_fail": 0.0,
                        "secs": 0.0,
                        "last_error": "",
                        "created": now,
                    }
                r["examples"] = {k: v[:200] for k, v in examples.items()}
            else:
                return None
            if intent and (not r["intent"] or ok):
                r["intent"] = " ".join(str(intent).split())[:120]
            if window and ok:
                r["window"] = window
            if ok:
                r["ok"] += 1
                r["last_ok"] = now
                r["secs"] = round(secs if not r["secs"] else 0.7 * r["secs"] + 0.3 * secs, 2)
            else:
                r["fail"] += 1
                r["last_fail"] = now
                r["last_error"] = str(error)[:300]
            self._save()
            return r["id"]

    def forget(self, route_id: str) -> bool:
        """Delete a route; False if there was none with that id."""
        with self._lock:
            self._load()
            if self.routes.pop(route_id, None) is None:
                return False
            self._save()
            return True

    # ----- recall -------------------------------------------------------------------
    @staticmethod
    def strength(r: dict) -> float:
        """Reliability (Laplace-smoothed success rate) x confidence (more successes) x recency."""
        ok, fail = r.get("ok", 0), r.get("fail", 0)
        rate = (ok + 1) / (ok + fail + 2)
        confidence = 1 - 1 / (2 + ok)
        last = max(r.get("last_ok", 0.0), r.get("created", 0.0))
        age_days = max(0.0, (time.time() - last) / 86400)
        recency = 0.5 ** (age_days / HALF_LIFE_DAYS)
        failing_now = 0.5 if r.get("last_fail", 0) > r.get("last_ok", 0) else 1.0
        return rate * confidence * recency * failing_now

    def best(self, query: str = "", app: str | None = None, limit: int = 5) -> list[dict]:
        """Routes that fit a request, best first. query: the request or an intent; app: limit to
        an app key (substring match, so "whatsapp" finds "whatsapp.root.exe")."""
        with self._lock:
            self._load()
            q = _words(query)
            scored = []
            for r in self.routes.values():
                if app and app.lower() not in r["app"].lower():
                    continue
                hay = (
                    _words(r["intent"])
                    | _words(r["app"].split(".")[0])
                    | {
                        w
                        for w in _words(" ".join(str(s.get(_action(s), "")) for s in r["steps"]))
                        if len(w) > 3
                    }
                )
                match = len(q & hay) / math.sqrt(len(q) or 1) if q else 0.5
                if q and match == 0:
                    continue
                scored.append((match * (0.3 + self.strength(r)), r))
            scored.sort(key=lambda x: x[0], reverse=True)
            return [r for _, r in scored[:limit]]

    def get(self, route_id: str) -> dict | None:
        """One route by id, or None."""
        with self._lock:
            self._load()
            return self.routes.get(route_id)

    @staticmethod
    def describe(r: dict) -> str:
        """One line for a model: id, what it does, where, its parameters and its record."""
        age = (time.time() - r["last_ok"]) / 86400 if r.get("last_ok") else None
        when = "today" if age is not None and age < 1 else f"{age:.0f}d ago" if age is not None else "never"
        params = ", ".join(f"${p}" for p in r.get("params", [])) or "none"
        tail = f" · last failure: {r['last_error'][:80]}" if r.get("fail") and r.get("last_error") else ""
        return (
            f'{r["id"]} "{r["intent"] or "(no intent)"}" in {r["app"]} · params {params} · '
            f"worked {r['ok']}×, failed {r['fail']}× · last worked {when} · ~{r.get('secs', 0):.0f}s{tail}"
        )
