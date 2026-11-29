"""Put files on the clipboard the way File Explorer's Ctrl+C does (CF_HDROP), so attaching a
file to a chat, an email or a document is: click the message box, press Ctrl+V. No file
picker and no Explorer window. Every app that accepts pasted files takes it."""

from __future__ import annotations

import ctypes
import os
import struct
import time
from ctypes import wintypes

from . import execution

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalLock.restype = wintypes.LPVOID
kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
user32.SetClipboardData.restype = wintypes.HANDLE
user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
user32.GetClipboardData.restype = wintypes.HANDLE
user32.GetClipboardData.argtypes = [wintypes.UINT]
user32.OpenClipboard.argtypes = [wintypes.HWND]

CF_HDROP = 15
GMEM_MOVEABLE = 0x0002
DROPEFFECT_COPY = 1


class ClipboardError(Exception):
    pass


def _open() -> None:
    """Open the clipboard, retrying briefly while another app holds it."""
    for _ in range(20):  # another app may hold the clipboard for a moment
        if user32.OpenClipboard(None):
            return
        time.sleep(0.03)
    raise ClipboardError("the clipboard is busy (another app has it open); try again")


def _global(data: bytes) -> int:
    """Copy bytes into movable global memory, the form the clipboard takes ownership of."""
    h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not h:
        raise ClipboardError("out of memory")
    p = kernel32.GlobalLock(h)
    ctypes.memmove(p, data, len(data))
    kernel32.GlobalUnlock(h)
    return h


def drop_files_bytes(paths: list[str]) -> bytes:
    """A DROPFILES header (20 bytes, wide names) followed by the paths, each NUL-ended, and a final NUL."""
    names = "".join(p + "\0" for p in paths) + "\0"
    return struct.pack("<IiiII", 20, 0, 0, 0, 1) + names.encode("utf-16-le")


def files_to_clipboard(paths: list[str]) -> list[str]:
    """Copy files (not their contents) to the clipboard. Returns the full paths copied."""
    execution.check()
    full = [os.path.abspath(os.path.expandvars(os.path.expanduser(p))) for p in paths]
    missing = [p for p in full if not os.path.exists(p)]
    if missing:
        raise ClipboardError(f"no such file: {missing[0]}")
    effect = user32.RegisterClipboardFormatW("Preferred DropEffect")
    _open()
    try:
        execution.check()  # path checks and acquiring the clipboard can block
        user32.EmptyClipboard()
        for fmt, data in ((CF_HDROP, drop_files_bytes(full)), (effect, struct.pack("<I", DROPEFFECT_COPY))):
            h = _global(data)
            if not user32.SetClipboardData(fmt, h):
                kernel32.GlobalFree(h)
                raise ClipboardError(f"could not set clipboard data (error {ctypes.get_last_error()})")
    finally:
        user32.CloseClipboard()
    return full


def clipboard_files() -> list[str]:
    """The files on the clipboard (for checks), or []."""
    shell32 = ctypes.WinDLL("shell32")
    shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
    _open()
    try:
        h = user32.GetClipboardData(CF_HDROP)
        if not h:
            return []
        n = shell32.DragQueryFileW(h, 0xFFFFFFFF, None, 0)
        out = []
        for i in range(n):
            buf = ctypes.create_unicode_buffer(1024)
            shell32.DragQueryFileW(h, i, buf, 1024)
            out.append(buf.value)
        return out
    finally:
        user32.CloseClipboard()
