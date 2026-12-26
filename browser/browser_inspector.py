"""Read-only inspection helpers for the active browser page."""
from __future__ import annotations

from browser.browser_manager import BrowserManager


class BrowserInspector:
    def __init__(self, browser: BrowserManager) -> None:
        self.browser = browser

    def snapshot(self, max_chars: int = 4000) -> dict:
        info = self.browser.snapshot()
        return {
            "url": info.get("url", ""),
            "title": info.get("title", ""),
            "text": (info.get("text", "") or "")[:max_chars],
        }

    def summarize(self, max_chars: int = 2500) -> str:
        snap = self.snapshot(max_chars=max_chars)
        return f"Browser page: {snap['title']} ({snap['url']})\n{snap['text']}"
