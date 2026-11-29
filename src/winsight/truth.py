"""Sources of truth: what an item really is, when an app's display shows less of it.

UI Automation reports what an app displays. Usually that is the item's identity, but not always: File
Explorer hides known file extensions by default, so the file "item-03.txt.txt" is listed as "item-03.txt"
and a check against the display passes for the wrong file. A provider asks the app's own source of truth
for the real identity of the items a window lists; the engine attaches it to the nodes (Node.real).
Observations show it when it differs from the display, and exact checks compare against it.

A provider answers two questions: does it apply to this window, and what are the real names behind the
displayed ones. Providers must be cheap and must never break a read: any failure means "no truth here".
File Explorer is the first provider; others (a browser tab's URL, a mail client's message id) fit the
same shape.
"""

from __future__ import annotations

import os
import time
import winreg
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname

EXPLORER_CLASS = "CabinetWClass"  # File Explorer's top-level window class
_TTL = 2.0  # seconds a looked-up folder or setting is reused

_hidden_cache: tuple[float, bool] = (0.0, True)
_folder_cache: dict[tuple[int, str], tuple[float, Path | None]] = {}


def extensions_hidden() -> bool:
    """Does File Explorer hide known file extensions (HideFileExt; on by default in Windows)?"""
    global _hidden_cache
    at, value = _hidden_cache
    if time.monotonic() - at < _TTL:
        return value
    try:
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced"
        )
        value = bool(winreg.QueryValueEx(key, "HideFileExt")[0])
    except OSError:
        value = True  # the value is absent: Windows' default is to hide
    _hidden_cache = (time.monotonic(), value)
    return value


def real_name(display: str, names: Iterable[str], hidden: bool) -> str | None:
    """The real file name behind a displayed one, or None when it can't be told for certain.

    With extensions hidden, Explorer shows a known file type without its last extension: "report" for
    "report.txt", and "report.txt" for "report.txt.txt". So the real name is the display plus exactly one
    extension, when exactly one file fits. Two fits ("a" could be a.txt or a.log) is ambiguous: no answer
    rather than a guess. Folders and files with no extension are shown as they are."""
    names = list(names)
    if hidden:
        # the display plus one extension: "<display>.<ext>" where <ext> has no dot of its own
        with_ext = [
            r
            for r in names
            if r.startswith(display + ".") and r[len(display) + 1 :] and "." not in r[len(display) + 1 :]
        ]
        if len(with_ext) == 1:
            return with_ext[0]
        if len(with_ext) > 1:
            return None
    return display if display in names else None


def explorer_folder(hwnd: int, title: str) -> Path | None:
    """The folder a File Explorer window shows, asked of the Windows shell. None for places that aren't
    folders on disk (This PC, Network, a search). A window with several tabs has one shell entry per tab,
    all with the same handle: the tab shown is the one the window's title names."""
    key = (hwnd, title)
    cached = _folder_cache.get(key)
    if cached is not None and time.monotonic() - cached[0] < _TTL:
        return cached[1]
    import comtypes.client

    found: list[Path] = []
    windows = comtypes.client.CreateObject("Shell.Application").Windows()
    for i in range(windows.Count):
        try:
            w = windows.Item(i)
            if w is None or int(w.HWND) != hwnd:
                continue
            # LocationURL is file:///C:/... for a folder on disk, and something else (or empty) for virtual
            # places. Document.Folder.Self.Path says the same, but isn't reachable through late binding.
            url = str(w.LocationURL or "")
            if url.lower().startswith("file:"):
                found.append(Path(url2pathname(urlparse(url).path)))
        except Exception:  # noqa: BLE001 - a tab that can't answer is skipped
            continue
    folder = None
    if len(found) == 1:
        folder = found[0]
    elif found:  # tabs: the active one is the one the title starts with
        named = [p for p in found if p.name and title.startswith(p.name)]
        folder = named[0] if len(named) == 1 else None
    if folder is not None and not folder.is_dir():
        folder = None
    _folder_cache[key] = (time.monotonic(), folder)
    return folder


def annotate(hwnd: int, tree, class_name: str, title: str) -> int:
    """Attach real names to the items of a window whose app can tell them. Returns how many items have a
    real name that differs from their display. Never raises: no truth is a normal answer."""
    if class_name != EXPLORER_CLASS:
        return 0
    try:
        folder = explorer_folder(hwnd, title)
        if folder is None:
            return 0
        names = os.listdir(folder)
    except Exception:  # noqa: BLE001
        return 0
    hidden = extensions_hidden()
    differ = 0
    for n in tree.walk():
        if n.role == "listitem" and n.name:
            real = real_name(n.name, names, hidden)
            if real is not None:
                n.real = real
                differ += real != n.name
    return differ
