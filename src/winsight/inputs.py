"""Low-level keyboard and mouse input through the Win32 SendInput API.

Text is typed as Unicode key events, so any character works regardless of
keyboard layout and nothing touches the clipboard.
"""

from __future__ import annotations

import ctypes
import os
import time
from ctypes import wintypes

from . import execution

user32 = ctypes.WinDLL("user32", use_last_error=True)

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT

VK = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "shift": 0x10,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "pause": 0x13,
    "capslock": 0x14,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "pageup": 0x21,
    "pagedown": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "printscreen": 0x2C,
    "insert": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "win": 0x5B,
    "windows": 0x5B,
    "apps": 0x5D,
    "menu": 0x5D,
}
VK.update({f"f{i}": 0x6F + i for i in range(1, 25)})
# Media and volume keys (they act system-wide, like the keys on a laptop keyboard).
VK.update(
    {
        "volumemute": 0xAD,
        "mute": 0xAD,
        "volumedown": 0xAE,
        "volumeup": 0xAF,
        "nexttrack": 0xB0,
        "prevtrack": 0xB1,
        "stopmedia": 0xB2,
        "playpause": 0xB3,
        "plus": 0xBB,
        "minus": 0xBD,
    }
)

EXTENDED = {
    0x21,
    0x22,
    0x23,
    0x24,
    0x25,
    0x26,
    0x27,
    0x28,
    0x2D,
    0x2E,
    0x5B,
    0x5D,
    0xAD,
    0xAE,
    0xAF,
    0xB0,
    0xB1,
    0xB2,
    0xB3,
}

MODIFIERS = {"shift", "ctrl", "control", "alt", "win", "windows"}


def _send(inputs: list[INPUT]) -> None:
    """Send input events in one SendInput call; raises if Windows blocked them."""
    execution.check()
    if not inputs:
        return
    arr = (INPUT * len(inputs))(*inputs)
    sent = user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
    if sent != len(inputs):
        raise OSError(
            ctypes.get_last_error(),
            "SendInput was blocked (is a higher-privilege window focused, or is the workstation locked?)",
        )


def _vk_event(vk: int, up: bool) -> INPUT:
    """One key event for a virtual key, with the scan code a real keyboard would send."""
    flags = KEYEVENTF_KEYUP if up else 0
    if vk in EXTENDED:
        flags |= KEYEVENTF_EXTENDEDKEY
    # A real keyboard sends a scan code with every key; browsers derive KeyboardEvent.code
    # from it, so without one pages see code "" for keys they check (Space, Enter, ...).
    scan = user32.MapVirtualKeyW(vk, 0)  # MAPVK_VK_TO_VSC
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.u.ki = KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
    return inp


def _char_keys(ch: str) -> list | None:
    """The key presses a real keyboard would make for ch on the current layout (with
    Shift if needed), or None if it isn't on the layout without Ctrl/Alt (AltGr
    characters, emoji, other scripts); those are typed as Unicode packets."""
    r = user32.VkKeyScanW(ord(ch)) if len(ch) == 1 else -1
    if r == -1 or r & 0xFFFF == 0xFFFF:
        return None
    vk, mods = r & 0xFF, (r >> 8) & 0xFF
    if mods & ~1:  # needs Ctrl or Alt (AltGr): could trigger shortcuts
        return None
    shift = bool(mods & 1)
    if ch.isalpha() and user32.GetKeyState(0x14) & 1:  # Caps Lock flips letter case
        shift = not shift
    keys = [_vk_event(vk, False), _vk_event(vk, True)]
    if shift:
        keys = [_vk_event(0x10, False)] + keys + [_vk_event(0x10, True)]
    return keys


def _unicode_event(unit: int, up: bool) -> INPUT:
    """One key event that types a UTF-16 code unit directly (any character, any layout)."""
    flags = KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0)
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.u.ki = KEYBDINPUT(wVk=0, wScan=unit, dwFlags=flags, time=0, dwExtraInfo=0)
    return inp


def _key_vk(name: str) -> int:
    """The virtual key code for a key name ('enter', 'f5', 'a', ';')."""
    name = name.strip().lower()
    if name in VK:
        return VK[name]
    if len(name) == 1 and (name.isalnum()):
        return ord(name.upper())
    punct = {
        ";": 0xBA,
        "=": 0xBB,
        ",": 0xBC,
        "-": 0xBD,
        ".": 0xBE,
        "/": 0xBF,
        "`": 0xC0,
        "[": 0xDB,
        "\\": 0xDC,
        "]": 0xDD,
        "'": 0xDE,
    }
    if name in punct:
        return punct[name]
    raise ValueError(f"Unknown key: {name!r}")


def press(combo: str, repeat: int = 1) -> None:
    """Press a key combination such as "ctrl+s", "enter", "alt+f4", "shift+tab".

    Several combos can be given separated by spaces: "ctrl+a delete".
    """
    for _ in range(max(1, repeat)):
        for chord in combo.split():
            parts = [p for p in chord.split("+") if p]
            vks = [_key_vk(p) for p in parts]
            events = [_vk_event(v, False) for v in vks]
            events += [_vk_event(v, True) for v in reversed(vks)]
            _send(events)
            time.sleep(0.02)


TYPE_DELAY = float(os.environ.get("WINSIGHT_TYPE_DELAY_MS", "5")) / 1000


def type_text(text: str, interval: float | None = None) -> None:
    """Type literal text. Newlines become Enter and tabs become Tab.

    Characters on the keyboard layout are sent as real key presses (with scan codes),
    exactly like a keyboard, so apps that react to keys (games, editors, web pages
    reading KeyboardEvent.code) work. Others are sent as Unicode packets.
    WINSIGHT_TYPE=unicode sends everything as packets (the old behaviour).

    Keys are paced (WINSIGHT_TYPE_DELAY_MS, default 5 ms per character, still ~14x a fast
    typist). Sent as one instant burst, an app that re-renders while keys arrive can
    lose some: a 60 s Monkeytype run lost spaces in bursts (88-92% accuracy) and was
    100% (3,712/0) at 5 ms per character."""
    if interval is None:
        interval = TYPE_DELAY
    real = os.environ.get("WINSIGHT_TYPE", "keys") != "unicode"
    batch: list[INPUT] = []
    for ch in text:
        if ch == "\r":
            continue
        keys = _char_keys(ch) if real and ch not in "\n\t" else None
        if ch == "\n":
            batch += [_vk_event(0x0D, False), _vk_event(0x0D, True)]
        elif ch == "\t":
            batch += [_vk_event(0x09, False), _vk_event(0x09, True)]
        elif keys:
            batch += keys
        else:
            data = ch.encode("utf-16-le")
            for i in range(0, len(data), 2):
                unit = int.from_bytes(data[i : i + 2], "little")
                batch += [_unicode_event(unit, False), _unicode_event(unit, True)]
        if interval or len(batch) >= 200:
            _send(batch)
            batch = []
            if interval:
                time.sleep(interval)
    _send(batch)
