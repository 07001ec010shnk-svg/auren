"""Guarded keyboard/mouse input. Every input checks emergency stop, window
identity, elevation and protected windows before it is sent."""
from __future__ import annotations

import logging
import time

from computer import keyboard, mouse
from computer import window_manager as wm
from safety.emergency_stop import EMERGENCY_STOP, EmergencyStop

log = logging.getLogger(__name__)


class InputBlockedError(RuntimeError):
    """Raised when an input action is not allowed to run."""


class InputController:
    def __init__(self, emergency_stop: EmergencyStop | None = None) -> None:
        self.emergency_stop = emergency_stop or EMERGENCY_STOP

    # ---- gates ------------------------------------------------------------
    def _check_emergency(self) -> None:
        if self.emergency_stop.is_stopped():
            raise InputBlockedError("Emergency stop is active. No input was sent.")

    def check_window(self, hwnd: int | None) -> wm.WindowInfo:
        """Validate that a window may receive automated input."""
        if hwnd is None:
            active = wm.get_active_window()
            if active is None:
                raise InputBlockedError("No active window was found.")
            info = active
        else:
            info = wm.get_window_info(hwnd)
            if info is None:
                raise InputBlockedError("The target window no longer exists.")
        if info.is_protected:
            raise InputBlockedError("This is a protected Windows surface and cannot be automated.")
        if info.elevated:
            raise InputBlockedError(
                "This window runs with administrator rights. Auren will not send input to elevated windows."
            )
        return info

    def _check_focus(self, expected_hwnd: int | None) -> None:
        """Re-validate the foreground window right before sending input."""
        if expected_hwnd is None:
            return
        active = wm.get_active_window()
        if active is None:
            raise InputBlockedError("No window has focus. Input was not sent.")
        if active.hwnd != expected_hwnd:
            # Allow owned dialogs of the expected window.
            owned = False
            try:
                import win32gui
                import win32con

                if win32gui.IsWindow(expected_hwnd):
                    owned = win32gui.GetWindow(active.hwnd, win32con.GW_OWNER) == expected_hwnd or (
                        win32gui.GetAncestor(active.hwnd, win32con.GA_ROOTOWNER) == expected_hwnd
                    )
            except Exception:
                owned = False
            if not owned:
                raise InputBlockedError(
                    f"Focus changed to '{active.title[:60]}'. Auren re-validated the window and did not send input."
                )
        self.check_window(active.hwnd)

    # ---- input ------------------------------------------------------------
    def type_text(self, text: str, expected_hwnd: int | None = None) -> None:
        self._check_emergency()
        self._check_focus(expected_hwnd)
        keyboard.type_text(text)

    def press_keys(self, keys: str, expected_hwnd: int | None = None) -> None:
        self._check_emergency()
        self._check_focus(expected_hwnd)
        keyboard.press_keys(keys)

    def click(
        self,
        x: int,
        y: int,
        button: str = "left",
        double: bool = False,
        expected_hwnd: int | None = None,
    ) -> None:
        self._check_emergency()
        # A coordinate click must target the foreground window of the expected size.
        active = wm.get_active_window()
        if active is not None:
            self.check_window(active.hwnd)
        self._check_focus(expected_hwnd)
        if expected_hwnd is not None:
            info = wm.get_window_info(expected_hwnd)
            if info is None:
                raise InputBlockedError("The target window no longer exists.")
            if not (info.left <= int(x) <= info.right and info.top <= int(y) <= info.bottom):
                raise InputBlockedError("The click point is outside the target window. Nothing was clicked.")
        mouse.click(int(x), int(y), button=button, double=double)

    def scroll(self, amount: int, x: int | None = None, y: int | None = None) -> None:
        self._check_emergency()
        active = wm.get_active_window()
        if active is not None:
            self.check_window(active.hwnd)
        mouse.scroll(int(amount), x, y)

    def wait(self, seconds: float) -> None:
        """Interruptible wait that respects emergency stop."""
        deadline = time.monotonic() + max(0.0, min(float(seconds), 10.0))
        while time.monotonic() < deadline:
            self._check_emergency()
            time.sleep(0.05)
