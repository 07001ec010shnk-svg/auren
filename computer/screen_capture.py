"""Window screenshots: capture only one window, validate the result, crop."""
from __future__ import annotations

import logging
from typing import Any

from computer import privacy_manager as privacy
from computer import window_manager as wm

log = logging.getLogger(__name__)


class ScreenCaptureError(RuntimeError):
    pass


class ScreenCapturer:
    def __init__(self, privacy_manager: privacy.PrivacyManager | None = None) -> None:
        self.privacy = privacy_manager or privacy.PrivacyManager()

    def capture_window(self, hwnd: int, mask: bool = True, include_full_screen: bool = False) -> Any:
        """Capture the visible area of one window and return a PIL image."""
        try:
            from PIL import ImageGrab
        except Exception as exc:  # pragma: no cover
            raise ScreenCaptureError(f"Screenshot support is unavailable: {exc}") from exc

        info = wm.get_window_info(hwnd)
        if info is None:
            raise ScreenCaptureError("The window no longer exists.")
        if privacy.is_sensitive_title(info.title):
            raise ScreenCaptureError("This window looks private and will not be captured.")
        if not include_full_screen:
            from computer.window_manager import get_active_window

            active = get_active_window()
            if active is not None and active.hwnd != hwnd and not wm.focus_window(hwnd, 1.0):
                # Capture the visible window region anyway; it may be partly hidden.
                log.debug("Window %s is not foreground; capturing its visible region", hwnd)
            info = wm.get_window_info(hwnd)
        if info is None:
            raise ScreenCaptureError("The window closed before it could be captured.")
        if info.minimized or info.width < 20 or info.height < 20:
            raise ScreenCaptureError("The window is minimized or too small to capture.")
        if info.elevated:
            raise ScreenCaptureError("Elevated windows cannot be captured.")
        bbox = (info.left, info.top, info.right, info.bottom)
        try:
            image = ImageGrab.grab(bbox=bbox, all_screens=True)
        except Exception as exc:
            raise ScreenCaptureError(f"Screen capture failed: {exc}") from exc
        if not self.validate_image(image):
            raise ScreenCaptureError("The captured image is empty.")
        if mask:
            image = self.privacy.mask_for_window(image, hwnd)
        return image

    def capture_preview(self, hwnd: int, max_width: int = 640) -> Any:
        """Live preview for the overlay. Never focuses the window and never prompts."""
        try:
            from PIL import ImageGrab

            info = wm.get_window_info(hwnd)
            if info is None or info.minimized or info.elevated:
                return None
            if info.width < 20 or info.height < 20:
                return None
            if privacy.is_sensitive_title(info.title):
                return None
            image = ImageGrab.grab(bbox=(info.left, info.top, info.right, info.bottom), all_screens=True)
            if not self.validate_image(image):
                return None
            try:
                image = self.privacy.mask_for_window(image, hwnd)
            except Exception:
                pass
            if image.width > max_width:
                ratio = max_width / float(image.width)
                image = image.resize((max_width, max(1, int(image.height * ratio))))
            return image
        except Exception:
            log.debug("Preview capture failed for hwnd %s", hwnd, exc_info=True)
            return None

    @staticmethod
    def validate_image(image: Any) -> bool:
        try:
            if image is None or image.width < 20 or image.height < 20:
                return False
            extrema = image.convert("L").getextrema()
            return extrema[0] != extrema[1]  # not a single flat color
        except Exception:
            return False

    @staticmethod
    def crop(image: Any, left: int, top: int, right: int, bottom: int) -> Any:
        width, height = image.size
        return image.crop((max(0, left), max(0, top), min(width, right), min(height, bottom)))
