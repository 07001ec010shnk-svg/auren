"""Global emergency stop (Ctrl + Alt + Shift + S).

When triggered, Auren refuses all new keyboard, mouse and computer actions,
cancels pending approvals, and stays locked until the user deliberately clears
the stop.
"""
from __future__ import annotations

import ctypes
import logging
import sys
import threading
from typing import Callable

log = logging.getLogger(__name__)

HOTKEY_NAME = "ctrl+alt+shift+s"
HOTKEY_ID = 0xA0A0
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000

_VK_NAMES = {"s": 0x53, "space": 0x20}


class EmergencyStopActive(RuntimeError):
    """Raised when input is attempted while the emergency stop is active."""


class EmergencyStop:
    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._listeners: list[Callable[[str], None]] = []
        self._hotkey_thread: threading.Thread | None = None
        self._hotkey_thread_id: int | None = None
        self._hotkey_active = False
        self._reason = ""

    # ---- state ------------------------------------------------------------
    def trigger(self, reason: str = "Emergency stop") -> None:
        with self._lock:
            if self._event.is_set():
                return
            self._reason = reason
            self._event.set()
            listeners = list(self._listeners)
        log.warning("Emergency stop triggered: %s", reason)
        for callback in listeners:
            try:
                callback(reason)
            except Exception:
                log.exception("Emergency stop listener failed")

    def clear(self) -> None:
        """Deliberate user action to release the stop."""
        with self._lock:
            self._reason = ""
            self._event.clear()

    def is_stopped(self) -> bool:
        return self._event.is_set()

    @property
    def input_locked(self) -> bool:
        return self._event.is_set()

    @property
    def reason(self) -> str:
        return self._reason

    def wait(self, timeout: float | None = None) -> bool:
        return self._event.wait(timeout)

    def subscribe(self, callback: Callable[[str], None]) -> None:
        with self._lock:
            self._listeners.append(callback)

    # ---- global hotkey ----------------------------------------------------
    def start_hotkey_listener(self, hotkey: str = HOTKEY_NAME) -> bool:
        if sys.platform != "win32":
            return False
        if self._hotkey_active:
            return True
        try:
            mods, vk = _parse_hotkey(hotkey)
        except ValueError as exc:
            log.warning("Invalid emergency hotkey: %s", exc)
            return False
        ready = threading.Event()
        result = {"ok": False}

        def _loop() -> None:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            self._hotkey_thread_id = kernel32.GetCurrentThreadId()
            ok = bool(user32.RegisterHotKey(None, HOTKEY_ID, mods | MOD_NOREPEAT, vk))
            result["ok"] = ok
            ready.set()
            if not ok:
                return
            msg = ctypes.wintypes.MSG()
            try:
                while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                    if msg.message == 0x0312 and msg.wParam == HOTKEY_ID:  # WM_HOTKEY
                        self.trigger("Emergency hotkey pressed")
            finally:
                user32.UnregisterHotKey(None, HOTKEY_ID)

        import ctypes.wintypes  # noqa: F401  (loads MSG)

        thread = threading.Thread(target=_loop, name="AurenHotkey", daemon=True)
        thread.start()
        ready.wait(3.0)
        if result["ok"]:
            self._hotkey_thread = thread
            self._hotkey_active = True
        else:
            log.warning("Could not register the global emergency hotkey (already in use?)")
        return self._hotkey_active

    def stop_hotkey_listener(self) -> None:
        if not self._hotkey_active:
            return
        try:
            ctypes.windll.user32.PostThreadMessageW(self._hotkey_thread_id or 0, 0x0012, 0, 0)  # WM_QUIT
        except Exception:
            pass
        self._hotkey_active = False


def _parse_hotkey(hotkey: str) -> tuple[int, int]:
    parts = [p.strip().lower() for p in hotkey.split("+") if p.strip()]
    if not parts:
        raise ValueError("empty hotkey")
    mods = 0
    vk = 0
    for part in parts:
        if part in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif part == "alt":
            mods |= MOD_ALT
        elif part == "shift":
            mods |= MOD_SHIFT
        elif part in _VK_NAMES:
            vk = _VK_NAMES[part]
        elif len(part) == 1 and part.isalnum():
            vk = ord(part.upper())
        else:
            raise ValueError(f"unknown key '{part}'")
    if vk == 0:
        raise ValueError("hotkey needs a key")
    return mods, vk


# Process-wide singleton.
EMERGENCY_STOP = EmergencyStop()
