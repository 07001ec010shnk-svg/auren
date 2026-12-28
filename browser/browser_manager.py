"""Thread-safe browser manager with a safe fallback to the default browser."""
from __future__ import annotations

import logging
import os
import queue
import threading
import time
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
        crawler: Any = None,
        default_browser_info: Any = None,
    ) -> None:
        self._profile_dir = Path(profile_dir) if profile_dir else None
        self._factory = controller_factory or (lambda: PlaywrightController(self._profile_dir))
        self._custom_factory = controller_factory is not None
        self._fallback_open = fallback_open or webbrowser.open
        self._crawler = crawler
        self._default_browser_info = default_browser_info
        self._default_browser_checked = default_browser_info is not None
        self._last_url = ""
        self._queue: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._controller: Any = None
        self._init_error: str | None = None
        self._lock = threading.Lock()

    # ---- default browser --------------------------------------------------
    def _default_browser(self) -> Any:
        if not self._default_browser_checked:
            self._default_browser_checked = True
            try:
                from browser.browser_detect import default_browser

                self._default_browser_info = default_browser()
            except Exception:
                self._default_browser_info = None
        return self._default_browser_info

    def _uses_external_default(self) -> bool:
        """True when the Windows default browser cannot run in Chromium mode.

        A non-Chromium default (for example Firefox) is then used by Windows
        itself. Auren does not start another browser such as Chrome instead.
        """
        if self._custom_factory:
            return False
        if os.environ.get("AUREN_BROWSER_EXE", "").strip():
            return False
        info = self._default_browser()
        return bool(info is not None and getattr(info, "family", "") != "chromium")

    def _default_name(self) -> str:
        info = self._default_browser()
        return str(getattr(info, "name", "") or "default browser")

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
    def _crawl_text(self, url: str) -> dict:
        if self._crawler is None:
            return {"ok": False, "url": url, "title": "", "text": ""}
        try:
            data = self._crawler.crawl_page(url, max_chars=7000)
            return {
                "ok": True,
                "url": str(data.get("url") or url),
                "title": str(data.get("title") or ""),
                "text": str(data.get("text") or ""),
            }
        except Exception as exc:
            log.info("Could not read %s with Crawl4AI: %s", url, exc)
            return {"ok": False, "url": url, "title": "", "text": ""}

    def open_url(self, url: str) -> dict:
        url = (url or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            raise BrowserError("Only http:// and https:// addresses can be opened.")
        if self._uses_external_default():
            self._last_url = url
            self._fallback_open(url)
            time.sleep(1.5)
            return {
                "success": True,
                "message": f"Opened {url} in the default browser ({self._default_name()}).",
                "url": url,
                "title": "",
                "fallback": True,
            }
        try:
            info = self.call("goto", url, timeout=60)
            self._last_url = str(info.get("url", url))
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
        if self._uses_external_default():
            url = "https://html.duckduckgo.com/html/?q=" + quote_plus(query)
            self._last_url = url
            self._fallback_open(url)
            time.sleep(1.5)
            page = self._crawl_text(url)
            message = f"Searched the web for '{query}' in the default browser ({self._default_name()})."
            if not page["text"]:
                message += " The result text could not be read; open a result with crawl_page."
            return {
                "success": True,
                "message": message,
                "text": page["text"],
                "url": page["url"],
                "title": page["title"],
                "fallback": True,
            }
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
        if self._uses_external_default():
            if not self._last_url:
                raise BrowserError("No page is open in the default browser yet. Use open_url or crawl_page first.")
            page = self._crawl_text(self._last_url)
            if not page["ok"]:
                raise BrowserError(
                    f"Could not read {self._last_url} with the page reader. The default browser "
                    f"({self._default_name()}) cannot be automated for page text."
                )
            return {
                "success": True,
                "message": "Read the current page with the page reader.",
                "url": page["url"],
                "title": page["title"],
                "text": page["text"],
            }
        info = self.call("read", timeout=30)
        return {"success": True, "message": "Read the current browser page.", **info}

    def _require_chromium(self, action: str) -> None:
        if self._uses_external_default():
            raise BrowserError(
                f"{action} needs Auren's Chromium browser window, but the default browser is "
                f"{self._default_name()}. Use open_app with target '{self._default_name()}' and "
                "GUI actions, or crawl_page for page text."
            )

    def click(self, text: str | None = None, selector: str | None = None) -> dict:
        self._require_chromium("browser_click")
        info = self.call("click", text=text, selector=selector, timeout=30)
        return {"success": True, "message": f"Clicked '{text or selector}' on the page.", **info}

    def fill(self, text: str, selector: str | None = None, label: str | None = None) -> dict:
        self._require_chromium("browser_fill")
        info = self.call("fill", text=text, selector=selector, label=label, timeout=30)
        return {"success": True, **info}

    def press(self, key: str) -> dict:
        self.call("press", key, timeout=15)
        return {"success": True, "message": f"Pressed {key}."}

    def screenshot(self) -> Any:
        return self.call("screenshot", timeout=30)

    def snapshot(self) -> dict:
        return self.call("snapshot", timeout=20)
