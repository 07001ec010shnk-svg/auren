"""Global hotkeys for Auren: open the window and start voice input.

Uses the same Win32 RegisterHotKey approach as the emergency stop hotkey.
"""
from __future__ import annotations

import ctypes
import logging
import sys
import threading
from typing import Callable

from safety.emergency_stop import MOD_NOREPEAT, _parse_hotkey

log = logging.getLogger(__name__)

OPEN_HOTKEY = "ctrl+alt+space"
TALK_HOTKEY = "ctrl+alt+v"
_OPEN_ID = 0xA101
_TALK_ID = 0xA102


class GlobalHotkeys:
    """Registers the open and talk hotkeys in one Win32 message loop thread."""

    def __init__(self, on_open: Callable[[], None], on_talk: Callable[[], None]) -> None:
        self._on_open = on_open
        self._on_talk = on_talk
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._active = False
        self.registered: list[str] = []

    def start(self) -> bool:
        if sys.platform != "win32":
            return False
        if self._active:
            return True
        bindings: dict[int, str] = {_OPEN_ID: OPEN_HOTKEY, _TALK_ID: TALK_HOTKEY}
        parsed = []
        for hotkey_id, combo in bindings.items():
            try:
                mods, vk = _parse_hotkey(combo)
            except ValueError as exc:
                log.warning("Invalid hotkey '%s': %s", combo, exc)
                continue
            parsed.append((hotkey_id, combo, mods | MOD_NOREPEAT, vk))
        if not parsed:
            return False
        ready = threading.Event()
        result: dict[str, object] = {"ok": False, "registered": []}

        def _loop() -> None:
            import ctypes.wintypes  # noqa: F401  (loads MSG)

            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            self._thread_id = kernel32.GetCurrentThreadId()
            registered: list[str] = []
            for hotkey_id, combo, mods, vk in parsed:
                if user32.RegisterHotKey(None, hotkey_id, mods, vk):
                    registered.append(combo)
                else:
                    log.warning("Could not register global hotkey %s (already in use?)", combo)
            result["registered"] = registered
            result["ok"] = bool(registered)
            ready.set()
            if not registered:
                return
            msg = ctypes.wintypes.MSG()
            try:
                while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                    if msg.message == 0x0312 and msg.wParam in bindings:  # WM_HOTKEY
                        try:
                            if msg.wParam == _OPEN_ID:
                                self._on_open()
                            elif msg.wParam == _TALK_ID:
                                self._on_talk()
                        except Exception:
                            log.exception("Global hotkey callback failed")
            finally:
                for hotkey_id, *_ in parsed:
                    user32.UnregisterHotKey(None, hotkey_id)

        thread = threading.Thread(target=_loop, name="AurenHotkeys", daemon=True)
        thread.start()
        ready.wait(3.0)
        self.registered = list(result["registered"] or [])
        if result["ok"]:
            self._thread = thread
            self._active = True
        return self._active

    def stop(self) -> None:
        if not self._active:
            return
        try:
            ctypes.windll.user32.PostThreadMessageW(self._thread_id or 0, 0x0012, 0, 0)  # WM_QUIT
        except Exception:
            pass
        self._active = False
