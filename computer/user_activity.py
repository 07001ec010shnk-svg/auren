"""Detect real user mouse and keyboard input (not Auren's own input).

Auren uses SendInput for its own actions. Windows marks such input as
"injected". Low-level hooks report that flag, so the monitor can tell the
difference and pause automation when the user takes over.
"""
from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
from ctypes import wintypes
from typing import Callable

log = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_QUIT = 0x0012
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_RBUTTONDOWN = 0x0204
WM_MBUTTONDOWN = 0x0207
LLKHF_INJECTED = 0x10
LLMHF_INJECTED = 0x01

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
else:  # pragma: no cover - tests run on Windows
    KBDLLHOOKSTRUCT = MSLLHOOKSTRUCT = object  # type: ignore[assignment]
    _HOOK_PROC = object  # type: ignore[assignment]


class UserActivityMonitor:
    """Background low-level input watcher with a simple time stamp."""

    def __init__(self, idle_window: float = 0.8) -> None:
        self.idle_window = float(idle_window)
        self._last_event = 0.0
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._ready = threading.Event()
        self._running = False
        self._call_next = None

    # ---- public API -------------------------------------------------------
    def start(self) -> bool:
        if not IS_WINDOWS:
            return False
        if self._running:
            return True
        self._running = True
        self._ready.clear()
        self._call_next = ctypes.windll.user32.CallNextHookEx
        self._thread = threading.Thread(target=self._run, name="AurenUserActivity", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)
        return True

    def stop(self) -> None:
        if not self._running:
            return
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

    def reset(self) -> None:
        with self._lock:
            self._last_event = 0.0

    def last_event(self) -> float:
        with self._lock:
            return self._last_event

    def is_user_active(self) -> bool:
        last = self.last_event()
        return last > 0 and (time.monotonic() - last) <= self.idle_window

    def _note(self) -> None:
        # Keep the hook callback very short: Windows sends every mouse move here.
        now = time.monotonic()
        if now - self._last_event < 0.01:
            return
        self._last_event = now

    def wait_until_idle(self, should_stop: Callable[[], bool], idle_for: float = 1.2, poll: float = 0.1) -> bool:
        """Wait while the user keeps using the mouse or keyboard.

        Returns False when ``should_stop`` becomes true.
        """
        while not should_stop():
            if not self.is_user_active() and (time.monotonic() - self.last_event()) >= idle_for:
                return True
            time.sleep(poll)
        return False

    # ---- hook thread ------------------------------------------------------
    def _run(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = int(kernel32.GetCurrentThreadId())
        keyboard_cb = _HOOK_PROC(self._on_keyboard)
        mouse_cb = _HOOK_PROC(self._on_mouse)
        keyboard_hook = 0
        mouse_hook = 0
        try:
            keyboard_hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, keyboard_cb, None, 0)
            mouse_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, mouse_cb, None, 0)
        except Exception as exc:
            log.warning("User activity hooks failed: %s", exc)
        finally:
            self._ready.set()
        try:
            message = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(message))
                user32.DispatchMessageW(ctypes.byref(message))
        except Exception:
            log.debug("User activity loop stopped", exc_info=True)
        finally:
            try:
                if keyboard_hook:
                    user32.UnhookWindowsHookEx(keyboard_hook)
                if mouse_hook:
                    user32.UnhookWindowsHookEx(mouse_hook)
            except Exception:
                pass
            self._running = False

    def _on_keyboard(self, code: int, wparam: int, lparam: int) -> int:
        try:
            if code >= 0 and wparam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                info = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if not (info.flags & LLKHF_INJECTED):
                    self._note()
        except Exception:
            pass
        return self._call_next(None, code, wparam, lparam)

    def _on_mouse(self, code: int, wparam: int, lparam: int) -> int:
        try:
            if code >= 0 and wparam in (WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN):
                info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                if not (info.flags & LLMHF_INJECTED):
                    self._note()
        except Exception:
            pass
        return self._call_next(None, code, wparam, lparam)
