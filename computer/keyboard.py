"""Low-level keyboard input through Windows SendInput (no shell, no pyautogui)."""
from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes

IS_WINDOWS = sys.platform == "win32"

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
INPUT_KEYBOARD = 1

VK = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D, "shift": 0x10,
    "ctrl": 0x11, "control": 0x11, "alt": 0x12, "menu": 0x12, "pause": 0x13,
    "capslock": 0x14, "esc": 0x1B, "escape": 0x1B, "space": 0x20, "pageup": 0x21,
    "pagedown": 0x22, "end": 0x23, "home": 0x24, "left": 0x25, "up": 0x26,
    "right": 0x27, "down": 0x28, "printscreen": 0x2C, "insert": 0x2D, "delete": 0x2E,
    "del": 0x2E, "win": 0x5B, "lwin": 0x5B, "rwin": 0x5C,
    "numlock": 0x90, "scrolllock": 0x91,
    "volumemute": 0xAD, "volumedown": 0xAE, "volumeup": 0xAF,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
    "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
    ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0,
    "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
}


if IS_WINDOWS:
    ULONG_PTR = ctypes.c_size_t

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("union", _INPUTUNION)]


class KeyboardError(RuntimeError):
    pass


def _send(inputs: list) -> None:
    if not IS_WINDOWS:
        raise KeyboardError("Keyboard input is only supported on Windows.")
    count = len(inputs)
    array = (INPUT * count)(*inputs)
    sent = ctypes.windll.user32.SendInput(count, array, ctypes.sizeof(INPUT))
    if sent != count:
        raise KeyboardError("Windows rejected the keyboard input (SendInput failed).")


def _key_input(vk: int = 0, scan: int = 0, flags: int = 0) -> "INPUT":
    item = INPUT()
    item.type = INPUT_KEYBOARD
    item.union.ki = KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
    return item


def _vk_for(token: str) -> int:
    token = token.strip().lower()
    if token in VK:
        return VK[token]
    if len(token) == 1:
        return ord(token.upper())
    raise KeyboardError(f"Unknown key: {token[:40]}")


def parse_combo(combo: str) -> list[int]:
    """Validate a key combination such as 'ctrl+s' or 'enter' and return virtual keys."""
    tokens = [t for t in str(combo).replace(" ", "").split("+") if t]
    if not tokens:
        raise KeyboardError("No keys given.")
    if len(tokens) > 4:
        raise KeyboardError(f"Too many keys in one combination: {combo[:40]}")
    return [_vk_for(t) for t in tokens]


def type_text(text: str, interval: float = 0.0) -> None:
    """Type Unicode text, one character at a time."""
    if not IS_WINDOWS:
        raise KeyboardError("Keyboard input is only supported on Windows.")
    for char in str(text):
        if char == "\n":
            press_keys("enter")
            continue
        if char == "\t":
            press_keys("tab")
            continue
        code = ord(char)
        if code > 0xFFFF:
            # Surrogate pair for characters outside the BMP.
            code -= 0x10000
            units = [0xD800 + (code >> 10), 0xDC00 + (code & 0x3FF)]
        else:
            units = [code]
        inputs = []
        for unit in units:
            inputs.append(_key_input(scan=unit, flags=KEYEVENTF_UNICODE))
        for unit in reversed(units):
            inputs.append(_key_input(scan=unit, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
        _send(inputs)
        if interval > 0:
            time.sleep(interval)


def press_keys(combo: str, count: int = 1) -> None:
    """Press a key combination such as 'ctrl+s', 'alt+tab' or 'enter'."""
    vks = parse_combo(combo)
    for _ in range(max(1, min(20, count))):
        downs = [_key_input(vk=vk) for vk in vks]
        ups = [_key_input(vk=vk, flags=KEYEVENTF_KEYUP) for vk in reversed(vks)]
        _send(downs + ups)
        time.sleep(0.01)
