"""Thread-safe browser manager with a safe fallback to the default browser."""
from __future__ import annotations

import logging
import queue
import threading
import webbrowser
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote_plus

from browser.playwright_controller import BrowserError, BrowserUnavailable, PlaywrightController

log = logging.getLogger(__name__)


class BrowserManager:
    def __init__(
        self,
        profile_dir: str | Path | None = None,
        controller_factory: Callable[[], Any] | None = None,
        fallback_open: Callable[[str], Any] | None = None,
    ) -> None:
        self._profile_dir = Path(profile_dir) if profile_dir else None
        self._factory = controller_factory or (lambda: PlaywrightController(self._profile_dir))
        self._custom_factory = controller_factory is not None
        self._fallback_open = fallback_open or webbrowser.open
        self._queue: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._controller: Any = None
        self._init_error: str | None = None
        self._lock = threading.Lock()

    # ---- worker -----------------------------------------------------------
    def playwright_installed(self) -> bool:
        try:
            import playwright.sync_api  # noqa: F401

            return True
        except Exception:
            return False

    def _worker(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                break
            method, args, kwargs, reply = item
            try:
                if self._controller is None:
                    if self._init_error:
                        raise BrowserUnavailable(self._init_error)
                    try:
                        self._controller = self._factory()
                        self._controller.start()
                    except BrowserUnavailable as exc:
                        self._init_error = str(exc)
                        raise
                    except Exception as exc:
                        self._init_error = f"Browser start failed: {str(exc).splitlines()[0][:200]}"
                        raise BrowserUnavailable(self._init_error) from exc
                reply["result"] = getattr(self._controller, method)(*args, **kwargs)
            except Exception as exc:  # passed back to the caller thread
                reply["error"] = exc
            finally:
                reply["event"].set()
            if method == "close":
                self._controller = None

    def _ensure_thread(self) -> None:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._init_error = None
                self._controller = None
                self._thread = threading.Thread(target=self._worker, name="AurenBrowser", daemon=True)
                self._thread.start()

    def call(self, method: str, *args: Any, timeout: float = 90.0, **kwargs: Any) -> Any:
        if not self._custom_factory and not self.playwright_installed():
            raise BrowserUnavailable("Playwright is not installed.")
        self._ensure_thread()
        reply: dict[str, Any] = {"event": threading.Event()}
        self._queue.put((method, args, kwargs, reply))
        if not reply["event"].wait(timeout):
            raise BrowserError(f"Browser action '{method}' timed out after {int(timeout)} seconds.")
        if "error" in reply:
            raise reply["error"]
        return reply.get("result")

    def status(self) -> dict:
        return {
            "playwright_installed": self.playwright_installed(),
            "started": self._controller is not None,
            "init_error": self._init_error,
        }

    def reset(self) -> None:
        """Forget a failed start so the next call tries again."""
        with self._lock:
            self._init_error = None

    def close(self) -> None:
        thread = self._thread
        if thread is not None and thread.is_alive():
            if self._controller is not None:
                try:
                    self.call("close", timeout=10)
                except Exception:
                    log.debug("Closing the browser controller failed", exc_info=True)
            self._queue.put(None)
            thread.join(timeout=5)
        self._thread = None
        self._controller = None

    # ---- high level actions ----------------------------------------------
    def open_url(self, url: str) -> dict:
        url = (url or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            raise BrowserError("Only http:// and https:// addresses can be opened.")
        try:
            info = self.call("goto", url, timeout=60)
            return {
                "success": True,
                "message": f"Opened {url} in the Auren browser window.",
                "url": info.get("url", url),
                "title": info.get("title", ""),
                "fallback": False,
            }
        except BrowserUnavailable as exc:
            self._fallback_open(url)
            return {
                "success": True,
                "message": f"Browser automation is unavailable ({exc}). Opened {url} in the default browser instead.",
                "url": url,
                "title": "",
                "fallback": True,
            }

    def search(self, query: str) -> dict:
        query = (query or "").strip()
        if not query:
            raise BrowserError("The search query is empty.")
        try:
            info = self.call("search", query, timeout=90)
            return {
                "success": True,
                "message": f"Searched the web for '{query}'.",
                "text": info.get("text", ""),
                "url": info.get("url", ""),
                "title": info.get("title", ""),
                "fallback": False,
            }
        except BrowserUnavailable as exc:
            url = "https://www.google.com/search?q=" + quote_plus(query)
            self._fallback_open(url)
            return {
                "success": True,
                "message": (
                    f"Browser automation is unavailable ({exc}). Opened search results for '{query}' in the default browser. "
                    "Page text cannot be read in fallback mode."
                ),
                "text": "",
                "url": url,
                "title": "",
                "fallback": True,
            }

    def navigate(self, url: str) -> dict:
        return self.open_url(url)

    def read(self) -> dict:
        info = self.call("read", timeout=30)
        return {"success": True, "message": "Read the current browser page.", **info}

    def click(self, text: str | None = None, selector: str | None = None) -> dict:
        info = self.call("click", text=text, selector=selector, timeout=30)
        return {"success": True, "message": f"Clicked '{text or selector}' on the page.", **info}

    def fill(self, text: str, selector: str | None = None, label: str | None = None) -> dict:
        info = self.call("fill", text=text, selector=selector, label=label, timeout=30)
        return {"success": True, **info}

    def press(self, key: str) -> dict:
        self.call("press", key, timeout=15)
        return {"success": True, "message": f"Pressed {key}."}

    def screenshot(self) -> Any:
        return self.call("screenshot", timeout=30)

    def snapshot(self) -> dict:
        return self.call("snapshot", timeout=20)
