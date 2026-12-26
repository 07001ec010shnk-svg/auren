"""Low-level mouse input through Windows user32."""
from __future__ import annotations

import sys
import time

IS_WINDOWS = sys.platform == "win32"


class MouseError(RuntimeError):
    pass


def _user32():
    if not IS_WINDOWS:
        raise MouseError("Mouse input is only supported on Windows.")
    import ctypes

    return ctypes.windll.user32


def screen_size() -> tuple[int, int]:
    user32 = _user32()
    return int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))


def move(x: int, y: int) -> None:
    user32 = _user32()
    width, height = screen_size()
    if not (0 <= int(x) < width and 0 <= int(y) < height):
        raise MouseError("Click position is outside the screen.")
    if not user32.SetCursorPos(int(x), int(y)):
        raise MouseError("Could not move the mouse pointer.")


def click(x: int, y: int, button: str = "left", double: bool = False) -> None:
    user32 = _user32()
    move(x, y)
    time.sleep(0.03)
    flags = {
        "left": (0x0002, 0x0004),
        "right": (0x0008, 0x0010),
        "middle": (0x0020, 0x0040),
    }.get(button, (0x0002, 0x0004))
    clicks = 2 if double else 1
    for _ in range(clicks):
        user32.mouse_event(flags[0], 0, 0, 0, 0)
        time.sleep(0.02)
        user32.mouse_event(flags[1], 0, 0, 0, 0)
        time.sleep(0.06)


def scroll(amount: int, x: int | None = None, y: int | None = None) -> None:
    """Scroll the wheel. Positive = up, negative = down. One step = 120 units."""
    user32 = _user32()
    if x is not None and y is not None:
        move(x, y)
    steps = max(-30, min(30, int(amount)))
    for _ in range(abs(steps)):
        user32.mouse_event(0x0800, 0, 0, 120 if steps > 0 else -120, 0)  # MOUSEEVENTF_WHEEL
        time.sleep(0.03)
