"""Privacy helpers: sensitive-region masking and text redaction."""
from __future__ import annotations

import re
from typing import Iterable

# Window title fragments that are always treated as private.
SENSITIVE_TITLE_HINTS = (
    "password", "passwords", "incognito", "inprivate", "private browsing",
    "sign in", "log in", "login", "credential", "bank", "net banking",
    "authenticator", "2fa", "otp", "recovery code", "security key",
    "windows security", "user account control", "task manager",
)

_SECRET_TEXT_PATTERNS = (
    re.compile(r"(?i)\b(?:password|passwd|pwd|pin|otp|cvv|cvc)\s*[:=]\s*\S+"),
    re.compile(r"(?i)\b\d{13,19}\b"),  # card-like digit runs
    re.compile(r"(?:AIza|AQ\.)[A-Za-z0-9_\-\.]{12,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b"),
)


def is_sensitive_title(title: str) -> bool:
    lowered = (title or "").lower()
    return any(hint in lowered for hint in SENSITIVE_TITLE_HINTS)


class PrivacyManager:
    def __init__(self, extra_sensitive_hints: Iterable[str] = ()) -> None:
        self.extra_hints = tuple(h.lower() for h in extra_sensitive_hints)
        self.custom_regions: dict[int, list[tuple[int, int, int, int]]] = {}

    def is_sensitive_title(self, title: str) -> bool:
        lowered = (title or "").lower()
        if any(hint in lowered for hint in SENSITIVE_TITLE_HINTS):
            return True
        return any(hint in lowered for hint in self.extra_hints)

    def add_mask_region(self, hwnd: int, box: tuple[int, int, int, int]) -> None:
        self.custom_regions.setdefault(hwnd, []).append(box)

    def mask_regions(self, image, regions: Iterable[tuple[int, int, int, int]]):
        """Black out rectangles (coordinates relative to the image)."""
        from PIL import ImageDraw

        out = image.copy()
        draw = ImageDraw.Draw(out)
        width, height = out.size
        for left, top, right, bottom in regions:
            box = (
                max(0, int(left)),
                max(0, int(top)),
                min(width, int(right)),
                min(height, int(bottom)),
            )
            if box[2] > box[0] and box[3] > box[1]:
                draw.rectangle(box, fill=(0, 0, 0))
        return out

    def mask_for_window(self, image, hwnd: int | None = None, regions: Iterable[tuple[int, int, int, int]] = ()):
        all_regions = list(regions)
        if hwnd is not None:
            all_regions.extend(self.custom_regions.get(hwnd, []))
        clipped = [(l, t, r, b) for (l, t, r, b) in all_regions if r > 0 and b > 0 and l < image.width and t < image.height]
        return self.mask_regions(image, clipped) if clipped else image

    @staticmethod
    def redact_text(text: str) -> str:
        out = str(text or "")
        for pattern in _SECRET_TEXT_PATTERNS:
            out = pattern.sub("[redacted]", out)
        return out
