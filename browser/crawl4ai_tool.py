"""Optional read-only web reader built on Crawl4AI.

Crawl4AI (https://github.com/unclecode/crawl4ai, Apache-2.0) turns public web
pages into clean Markdown. Auren uses it only as a plain reader:

- public http/https pages only (no local or private network addresses),
- no cookies, logins, proxies, stealth mode or CAPTCHA handling,
- hard limits for pages, link depth, text size and run time,
- robots.txt is respected.

All page text returned here is untrusted data. The orchestrator fences it
before it is given to the AI model, the same as browser page text.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import socket
import threading
from typing import Any, Callable
from urllib.parse import urldefrag, urljoin, urlparse

log = logging.getLogger(__name__)

# Hard safety limits. Callers can ask for less, never for more.
MAX_PAGES_LIMIT = 10
MAX_DEPTH_LIMIT = 2
MAX_CHARS_LIMIT = 30000
DEFAULT_MAX_CHARS = 12000
DEFAULT_MAX_PAGES = 5
DEFAULT_MAX_DEPTH = 1
PAGE_TIMEOUT_MS = 30000
RUN_TIMEOUT_SECONDS = 150.0


class CrawlError(RuntimeError):
    """A crawl could not be validated or completed."""


def _resolve_host(host: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError as exc:
        raise CrawlError(f"Could not resolve the website host '{host}'.") from exc
    return [str(info[4][0]) for info in infos]


def validate_public_url(url: str, resolver: Callable[[str], list[str]] | None = None) -> str:
    """Allow only public http/https URLs. Blocks local and private addresses."""
    resolve = resolver or _resolve_host
    text = (url or "").strip()
    if not text:
        raise CrawlError("crawl_page and crawl_site need a URL.")
    if not text.lower().startswith(("http://", "https://")):
        raise CrawlError("Only http:// and https:// addresses can be crawled.")
    parsed = urlparse(text)
    host = (parsed.hostname or "").strip().lower()
    if not host or parsed.username or parsed.password:
        raise CrawlError("The URL is not valid.")
    if host == "localhost" or host.endswith((".local", ".internal", ".localhost")):
        raise CrawlError("Local and private network addresses cannot be crawled.")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    addresses = [str(literal)] if literal is not None else resolve(host)
    for value in addresses:
        try:
            ip = ipaddress.ip_address(value)
        except ValueError as exc:
            raise CrawlError(f"The host '{host}' did not resolve to a valid address.") from exc
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            raise CrawlError("Local and private network addresses cannot be crawled.")
    return urldefrag(text)[0]


def _markdown_text(result: Any) -> str:
    """Read the Markdown text from a Crawl4AI result across library versions."""
    md = getattr(result, "markdown", None)
    if md is None:
        return ""
    if isinstance(md, str):
        fit = getattr(md, "fit_markdown", None)
        return str(fit or md)
    fit = getattr(md, "fit_markdown", None)
    if fit:
        return str(fit)
    raw = getattr(md, "raw_markdown", None)
    return str(raw or md)


def _html_title(html: str) -> str:
    match = re.search(r"<title[^>]*>(.*?)</title>", html or "", re.IGNORECASE | re.DOTALL)
    if not match:
        return ""
    return re.sub(r"\s+", " ", match.group(1)).strip()[:200]


def _internal_links(result: Any) -> list[str]:
    raw = getattr(result, "links", None) or {}
    if not isinstance(raw, dict):
        return []
    links: list[str] = []
    for item in raw.get("internal") or []:
        if isinstance(item, dict):
            href = item.get("href") or item.get("url") or ""
        else:
            href = str(item or "")
        if href:
            links.append(str(href))
    return links


def _page_from_result(result: Any, fallback_url: str) -> dict[str, Any]:
    success = bool(getattr(result, "success", False))
    final_url = str(getattr(result, "url", "") or fallback_url)
    if not success:
        error = str(getattr(result, "error_message", "") or "The page could not be read.")
        return {
            "success": False,
            "url": final_url,
            "title": "",
            "text": "",
            "links": [],
            "error": error[:300],
        }
    metadata = getattr(result, "metadata", None) or {}
    title = str(metadata.get("title") or "") if isinstance(metadata, dict) else ""
    if not title:
        title = _html_title(str(getattr(result, "html", "") or ""))
    return {
        "success": True,
        "url": final_url,
        "title": title[:200],
        "text": _markdown_text(result).strip(),
        "links": _internal_links(result),
        "error": "",
    }


def _run_async(coro: Any, timeout: float = RUN_TIMEOUT_SECONDS) -> Any:
    """Run an async crawl on its own thread so the app and Playwright stay safe."""
    box: dict[str, Any] = {}

    def runner() -> None:
        try:
            box["value"] = asyncio.run(coro)
        except Exception as exc:  # passed back to the caller thread
            box["error"] = exc

    thread = threading.Thread(target=runner, name="AurenCrawl", daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise CrawlError(f"Web crawling timed out after {int(timeout)} seconds.")
    if "error" in box:
        exc = box["error"]
        if isinstance(exc, CrawlError):
            raise exc
        raise CrawlError(f"{type(exc).__name__}: {exc}") from exc
    return box.get("value")


class _BrowserStartError(CrawlError):
    """Crawl4AI could not start a browser channel; the next channel may work."""


def _looks_like_browser_start_error(text: str) -> bool:
    lowered = (text or "").lower()
    return any(
        key in lowered
        for key in (
            "executable doesn't exist",
            "browsertype.launch",
            "looks like playwright",
            "playwright install",
            "failed to launch",
        )
    )


class Crawl4AIBackend:
    """Default backend that calls the installed Crawl4AI library."""

    # Use the browsers Auren already needs. Try Chrome, then Edge, then the
    # Playwright bundled Chromium when it is installed.
    CHANNELS: tuple[str | None, ...] = ("chrome", "msedge", None)

    def available(self) -> bool:
        try:
            # Hide Crawl4AI's cloud advert banner in logs and the console.
            os.environ.setdefault("CRAWL4AI_NO_CLOUD_NOTICE", "1")
            import crawl4ai  # noqa: F401

            return True
        except Exception:
            return False

    @staticmethod
    def _configs(channel: str | None) -> tuple[Any, Any]:
        from crawl4ai import BrowserConfig, CacheMode, CrawlerRunConfig

        # Deliberately no stealth, proxy, cookies or storage_state.
        browser_kwargs: dict[str, Any] = {
            "headless": True,
            "verbose": False,
            "enable_stealth": False,
        }
        if channel:
            # crawl4ai reads chrome_channel for the launch channel.
            browser_kwargs["channel"] = channel
            browser_kwargs["chrome_channel"] = channel
        browser = BrowserConfig(**browser_kwargs)
        run = CrawlerRunConfig(
            cache_mode=CacheMode.BYPASS,
            page_timeout=PAGE_TIMEOUT_MS,
            wait_until="domcontentloaded",
            check_robots_txt=True,
            exclude_external_links=True,
            verbose=False,
        )
        return browser, run

    async def _crawl_one(self, url: str) -> dict[str, Any]:
        from crawl4ai import AsyncWebCrawler

        last_error = "No browser was found."
        for channel in self.CHANNELS:
            browser_config, run_config = self._configs(channel)
            try:
                async with AsyncWebCrawler(config=browser_config) as crawler:
                    result = await crawler.arun(url=url, config=run_config)
                data = _page_from_result(result, url)
            except Exception as exc:
                message = (str(exc).splitlines() or [""])[0][:240]
                if _looks_like_browser_start_error(message) or isinstance(exc, FileNotFoundError):
                    last_error = message
                    log.info("Crawl4AI could not start channel %s: %s", channel, message)
                    continue
                raise CrawlError(message, ) from exc
            if not data["success"] and _looks_like_browser_start_error(data.get("error", "")):
                last_error = data["error"]
                log.info("Crawl4AI could not start channel %s: %s", channel, last_error)
                continue
            # A redirect can leave the checked host. Validate the final URL too.
            if data["success"]:
                try:
                    data["url"] = validate_public_url(data["url"])
                except CrawlError as exc:
                    return {
                        "success": False,
                        "url": data["url"],
                        "title": "",
                        "text": "",
                        "links": [],
                        "error": f"The page redirected to a blocked address: {exc}",
                    }
            return data
        raise _BrowserStartError(
            f"Could not start Chrome, Edge or bundled Chromium for Crawl4AI. {last_error}"
        )

    def fetch_page(self, url: str, max_chars: int) -> dict[str, Any]:
        return _run_async(self._crawl_one(url))

    async def _crawl_site_with(
        self, start_url: str, max_pages: int, max_depth: int, channel: str | None
    ) -> dict[str, Any]:
        from crawl4ai import AsyncWebCrawler

        browser_config, run_config = self._configs(channel)
        start_host = (urlparse(start_url).hostname or "").lower()
        queue: list[tuple[str, int]] = [(start_url, 0)]
        seen = {start_url}
        pages: list[dict[str, Any]] = []
        errors: list[str] = []

        async with AsyncWebCrawler(config=browser_config) as crawler:
            while queue and len(pages) < max_pages:
                current, depth = queue.pop(0)
                try:
                    result = await crawler.arun(url=current, config=run_config)
                except Exception as exc:
                    message = (str(exc).splitlines() or [""])[0][:200]
                    if not pages and _looks_like_browser_start_error(message):
                        raise _BrowserStartError(message) from exc
                    errors.append(f"{current}: {message[:160]}")
                    continue
                page = _page_from_result(result, current)
                if not page["success"]:
                    if not pages and _looks_like_browser_start_error(page.get("error", "")):
                        raise _BrowserStartError(page["error"])
                    errors.append(f"{current}: {page['error']}")
                    continue
                try:
                    page["url"] = validate_public_url(page["url"])
                except CrawlError as exc:
                    errors.append(f"{current}: {exc}")
                    continue
                links = page.pop("links", [])
                page["depth"] = depth
                pages.append(page)
                if depth >= max_depth:
                    continue
                for href in links:
                    candidate = urldefrag(urljoin(page["url"], href))[0]
                    parsed = urlparse(candidate)
                    if parsed.scheme not in ("http", "https"):
                        continue
                    if (parsed.hostname or "").lower() != start_host:
                        continue
                    if candidate in seen:
                        continue
                    seen.add(candidate)
                    if len(seen) >= max_pages * 4:
                        break
                    queue.append((candidate, depth + 1))
        return {"pages": pages, "errors": errors}

    async def _crawl_site(
        self, start_url: str, max_pages: int, max_depth: int
    ) -> dict[str, Any]:
        last_error = "No browser was found."
        for channel in self.CHANNELS:
            try:
                return await self._crawl_site_with(start_url, max_pages, max_depth, channel)
            except _BrowserStartError as exc:
                last_error = str(exc)
                log.info("Crawl4AI could not start channel %s: %s", channel, last_error)
                continue
        raise _BrowserStartError(
            f"Could not start Chrome, Edge or bundled Chromium for Crawl4AI. {last_error}"
        )

    def fetch_site(self, url: str, max_pages: int, max_depth: int) -> dict[str, Any]:
        return _run_async(self._crawl_site(url, max_pages, max_depth))


def _clamp_int(value: Any, low: int, high: int, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


class Crawl4AITool:
    """Small synchronous facade used by the execution engine."""

    def __init__(self, backend: Any = None) -> None:
        self._backend = backend or Crawl4AIBackend()

    def available(self) -> bool:
        check = getattr(self._backend, "available", None)
        return bool(check()) if callable(check) else True

    def _require_backend(self) -> Any:
        if not self.available():
            raise CrawlError(
                "Crawl4AI is not installed. Install it with: python -m pip install crawl4ai"
            )
        return self._backend

    def crawl_page(self, url: str, max_chars: Any = DEFAULT_MAX_CHARS) -> dict[str, Any]:
        backend = self._require_backend()
        safe_url = validate_public_url(url)
        limit = _clamp_int(max_chars, 500, MAX_CHARS_LIMIT, DEFAULT_MAX_CHARS)
        page = backend.fetch_page(safe_url, limit)
        if not page.get("success", False):
            raise CrawlError(str(page.get("error") or "The page could not be read."))
        final_url = str(page.get("url") or safe_url)
        title = str(page.get("title") or "")
        text = str(page.get("text") or "")[:limit]
        return {
            "success": True,
            "message": f"Read the web page '{title or final_url}' with Crawl4AI.",
            "url": final_url,
            "title": title,
            "text": text,
            "truncated": len(str(page.get("text") or "")) > limit,
        }

    def crawl_site(
        self,
        url: str,
        max_pages: Any = DEFAULT_MAX_PAGES,
        max_depth: Any = DEFAULT_MAX_DEPTH,
        max_chars: Any = DEFAULT_MAX_CHARS,
    ) -> dict[str, Any]:
        backend = self._require_backend()
        safe_url = validate_public_url(url)
        pages_limit = _clamp_int(max_pages, 1, MAX_PAGES_LIMIT, DEFAULT_MAX_PAGES)
        depth_limit = _clamp_int(max_depth, 0, MAX_DEPTH_LIMIT, DEFAULT_MAX_DEPTH)
        chars_limit = _clamp_int(max_chars, 500, MAX_CHARS_LIMIT, DEFAULT_MAX_CHARS)
        raw = backend.fetch_site(safe_url, pages_limit, depth_limit) or {}
        pages: list[dict[str, Any]] = []
        errors = [str(e) for e in (raw.get("errors") or [])]
        for item in raw.get("pages") or []:
            raw_text = str(item.get("text") or "")
            pages.append(
                {
                    "url": str(item.get("url") or ""),
                    "title": str(item.get("title") or ""),
                    "text": raw_text[:chars_limit],
                    "depth": int(item.get("depth", 0) or 0),
                    "truncated": len(raw_text) > chars_limit,
                }
            )
        if not pages:
            detail = errors[0] if errors else "No pages could be read."
            raise CrawlError(detail)
        return {
            "success": True,
            "message": f"Read {len(pages)} page(s) from {urlparse(safe_url).hostname} with Crawl4AI.",
            "start_url": safe_url,
            "pages": pages,
            "errors": errors[:10],
            "count": len(pages),
        }
