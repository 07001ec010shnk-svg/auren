"""Teach mode recorder: capture the user's clicks and keys as playbook steps.

Events from Auren's own window are ignored. Injected (automation) input is
ignored too, so Auren can never record itself into a playbook.
"""
from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
from ctypes import wintypes
from typing import Any

from computer import keyboard

log = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_QUIT = 0x0012
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_LBUTTONDOWN = 0x0201
WM_RBUTTONDOWN = 0x0204
WM_MBUTTONDOWN = 0x0207
LLKHF_INJECTED = 0x10
LLMHF_INJECTED = 0x01

_MODIFIER_VKS = {
    0x10: "shift", 0xA0: "shift", 0xA1: "shift",
    0x11: "ctrl", 0xA2: "ctrl", 0xA3: "ctrl",
    0x12: "alt", 0xA4: "alt", 0xA5: "alt",
    0x5B: "win", 0x5C: "win",
}

if IS_WINDOWS:
    class KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("vkCode", wintypes.DWORD),
            ("scanCode", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class MSLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("pt", wintypes.POINT),
            ("mouseData", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    _HOOK_PROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, ctypes.c_size_t, ctypes.c_void_p)
else:  # pragma: no cover
    KBDLLHOOKSTRUCT = MSLLHOOKSTRUCT = object  # type: ignore[assignment]
    _HOOK_PROC = object  # type: ignore[assignment]


def _vk_name(vk: int) -> str:
    preferred = {
        0x0D: "enter", 0x09: "tab", 0x1B: "esc", 0x08: "backspace", 0x20: "space",
        0x25: "left", 0x26: "up", 0x27: "right", 0x28: "down", 0x2E: "delete",
        0x24: "home", 0x23: "end", 0x21: "pageup", 0x22: "pagedown",
    }
    if vk in preferred:
        return preferred[vk]
    if 0x70 <= vk <= 0x7B:
        return f"f{vk - 0x6F}"
    for name, code in keyboard.VK.items():
        if code == vk and name.isalnum():
            return name
    return ""


class StepBuilder:
    """Turns raw events into ordered playbook steps. Pure and testable."""

    def __init__(self) -> None:
        self.steps: list[dict[str, Any]] = []
        self._text = ""

    def flush_text(self) -> None:
        if self._text:
            self.steps.append({"kind": "text", "text": self._text})
            self._text = ""

    def add_text(self, text: str) -> None:
        self._text += text

    def add_keys(self, combo: str) -> None:
        combo = combo.strip()
        if not combo:
            return
        self.flush_text()
        self.steps.append({"kind": "keys", "keys": combo})

    def add_click(self, window: str, x: int, y: int, button: str = "left") -> None:
        self.flush_text()
        self.steps.append(
            {"kind": "click", "window": window[:80], "x": int(x), "y": int(y), "button": button}
        )

    def result(self) -> list[dict[str, Any]]:
        self.flush_text()
        return list(self.steps[:200])


class TeachRecorder:
    """Records the user's real mouse clicks, typed text and key shortcuts."""

    def __init__(self) -> None:
        self._builder = StepBuilder()
        self._lock = threading.Lock()
        self._running = False
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._ready = threading.Event()
        self._mods = {"shift": False, "ctrl": False, "alt": False, "win": False}

    @property
    def running(self) -> bool:
        return self._running

    def count(self) -> int:
        with self._lock:
            return len(self._builder.steps)

    def start(self) -> bool:
        if not IS_WINDOWS or self._running:
            return False
        with self._lock:
            self._builder = StepBuilder()
        self._mods = {k: False for k in self._mods}
        self._running = True
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name="AurenTeachRecorder", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)
        return self._running

    def stop(self) -> list[dict[str, Any]]:
        if not self._running:
            with self._lock:
                return self._builder.result()
        self._running = False
        try:
            if IS_WINDOWS and self._thread_id:
                ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        except Exception:
            pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self._thread = None
        self._thread_id = 0
        with self._lock:
            return self._builder.result()

    # ---- helpers ----------------------------------------------------------
    @staticmethod
    def _own_window() -> bool:
        try:
            import win32gui
            import win32process

            hwnd = win32gui.GetForegroundWindow()
            if not hwnd:
                return False
            title = win32gui.GetWindowText(hwnd) or ""
            if not title.startswith("Auren"):
                return False
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            exe = ""
            try:
                import psutil

                exe = psutil.Process(pid).name().lower()
            except Exception:
                pass
            return exe in {"auren.exe", "python.exe", "pythonw.exe"}
        except Exception:
            return False

    @staticmethod
    def _vk_to_char(vk: int, scan: int, shift: bool) -> str:
        try:
            user32 = ctypes.windll.user32
            state = (ctypes.c_ubyte * 256)()
            state[0x10] = 0x80 if shift else 0
            buf = ctypes.create_unicode_buffer(8)
            layout = user32.GetKeyboardLayout(0)
            count = user32.ToUnicodeEx(vk, scan, state, buf, 8, 0, layout)
            if count == 1 and buf.value and buf.value.isprintable():
                return buf.value
        except Exception:
            pass
        return ""

    def _on_keyboard_event(self, vk: int, scan: int, down: bool) -> None:
        if self._own_window():
            return
        modifier = _MODIFIER_VKS.get(vk)
        if modifier:
            self._mods[modifier] = down
            return
        if not down:
            return
        ctrl, alt, shift, win = (self._mods[k] for k in ("ctrl", "alt", "shift", "win"))
        name = _vk_name(vk)
        if ctrl or alt or win:
            key = name or (chr(vk).lower() if 0x30 <= vk <= 0x5A else "")
            if not key:
                return
            parts = [m for m, on in (("ctrl", ctrl), ("alt", alt), ("shift", shift), ("win", win)) if on]
            combo = "+".join([*parts, key])
            with self._lock:
                self._builder.add_keys(combo)
            return
        char = self._vk_to_char(vk, scan, shift)
        if char:
            with self._lock:
                self._builder.add_text(char)
            return
        if name:
            with self._lock:
                self._builder.add_keys(name)

    def _on_click(self, x: int, y: int, button: str) -> None:
        if self._own_window():
            return
        try:
            import win32gui

            hwnd = win32gui.GetForegroundWindow()
            if not hwnd:
                return
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            if not title:
                return
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            rel_x, rel_y = int(x) - int(left), int(y) - int(top)
            if rel_x < 0 or rel_y < 0 or rel_x > (right - left) or rel_y > (bottom - top):
                return
            with self._lock:
                self._builder.add_click(title, rel_x, rel_y, button)
        except Exception:
            log.debug("Teach click capture failed", exc_info=True)

    # ---- hook thread ------------------------------------------------------
    def _run(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = int(kernel32.GetCurrentThreadId())
        keyboard_cb = _HOOK_PROC(self._on_keyboard_hook)
        mouse_cb = _HOOK_PROC(self._on_mouse_hook)
        keyboard_hook = 0
        mouse_hook = 0
        try:
            keyboard_hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, keyboard_cb, None, 0)
            mouse_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, mouse_cb, None, 0)
        except Exception as exc:
            log.warning("Teach mode hooks failed: %s", exc)
        finally:
            self._ready.set()
        try:
            message = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(message))
                user32.DispatchMessageW(ctypes.byref(message))
        finally:
            try:
                if keyboard_hook:
                    user32.UnhookWindowsHookEx(keyboard_hook)
                if mouse_hook:
                    user32.UnhookWindowsHookEx(mouse_hook)
            except Exception:
                pass

    def _on_keyboard_hook(self, code: int, wparam: int, lparam: int) -> int:
        try:
            if code >= 0 and wparam in (WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP):
                info = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if not (info.flags & LLKHF_INJECTED):
                    self._on_keyboard_event(int(info.vkCode), int(info.scanCode), wparam in (WM_KEYDOWN, WM_SYSKEYDOWN))
        except Exception:
            log.debug("Teach key capture failed", exc_info=True)
        return ctypes.windll.user32.CallNextHookEx(None, code, wparam, lparam)

    def _on_mouse_hook(self, code: int, wparam: int, lparam: int) -> int:
        try:
            if code >= 0 and wparam in (WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN):
                info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                if not (info.flags & LLMHF_INJECTED):
                    button = {WM_LBUTTONDOWN: "left", WM_RBUTTONDOWN: "right", WM_MBUTTONDOWN: "middle"}[wparam]
                    self._on_click(int(info.pt.x), int(info.pt.y), button)
        except Exception:
            log.debug("Teach click capture failed", exc_info=True)
        return ctypes.windll.user32.CallNextHookEx(None, code, wparam, lparam)
