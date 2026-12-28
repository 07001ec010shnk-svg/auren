"""Playwright controller. Runs on one dedicated worker thread (see BrowserManager).

All automation code here is fixed, local logic. Gemini never supplies scripts
or selectors that execute directly.
"""
from __future__ import annotations

import io
import json
import logging
import re
from pathlib import Path
from urllib.parse import quote, quote_plus

log = logging.getLogger(__name__)


class BrowserUnavailable(RuntimeError):
    """Playwright or a browser could not be started."""


class BrowserError(RuntimeError):
    """A browser action failed."""


class PlaywrightController:
    def __init__(self, profile_dir: str | Path | None = None, specs: list[dict] | None = None) -> None:
        self._profile_dir = Path(profile_dir) if profile_dir else None
        self._specs = list(specs) if specs is not None else None
        self._pw = None
        self._context = None
        self._page = None

    # ---- lifecycle --------------------------------------------------------
    def start(self) -> None:
        if self._context is not None:
            return
        try:
            from playwright.sync_api import sync_playwright
        except Exception as exc:
            raise BrowserUnavailable("Playwright is not installed.") from exc
        self._pw = sync_playwright().start()
        errors: list[str] = []
        if self._specs is None:
            try:
                from browser.browser_detect import automation_specs

                self._specs = automation_specs()
            except Exception:
                log.debug("Browser detection failed; using the default order", exc_info=True)
                self._specs = [
                    {"label": "Google Chrome", "channel": "chrome"},
                    {"label": "Microsoft Edge", "channel": "msedge"},
                    {"label": "bundled Chromium"},
                ]
        for spec in self._specs:
            label = str(spec.get("label") or spec.get("channel") or "browser")
            try:
                kwargs: dict = {
                    "headless": False,
                    "viewport": {"width": 1366, "height": 900},
                    "locale": "en-US",
                    "args": ["--start-maximized"],
                }
                if spec.get("channel"):
                    kwargs["channel"] = spec["channel"]
                if spec.get("executable_path"):
                    kwargs["executable_path"] = spec["executable_path"]
                if self._profile_dir is not None:
                    self._profile_dir.mkdir(parents=True, exist_ok=True)
                    kwargs["user_data_dir"] = str(self._profile_dir)
                self._context = self._pw.chromium.launch_persistent_context(**kwargs)
                log.info("Auren browser started: %s", label)
                break
            except Exception as exc:
                first_line = (str(exc).splitlines() or [""])[0][:160]
                errors.append(f"{label}: {first_line}")
        if self._context is None:
            try:
                self._pw.stop()
            except Exception:
                pass
            self._pw = None
            raise BrowserUnavailable(
                "Could not start a browser. " + " | ".join(errors)
            )
        pages = self._context.pages
        self._page = pages[0] if pages else self._context.new_page()

    def close(self) -> None:
        try:
            if self._context is not None:
                self._context.close()
        except Exception:
            pass
        try:
            if self._pw is not None:
                self._pw.stop()
        except Exception:
            pass
        self._context = None
        self._page = None
        self._pw = None

    @property
    def page(self):
        if self._page is None:
            self.start()
        return self._page

    # ---- general navigation ----------------------------------------------
    @staticmethod
    def _validate_url(url: str) -> str:
        url = (url or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            raise BrowserError("Only http:// and https:// addresses can be opened in the browser.")
        return url

    @staticmethod
    def _wait_for_page_ready(page, load_timeout: int = 8000, idle_timeout: int = 2500) -> None:
        """Wait for the page to finish loading. Best effort, never fails."""
        for state, timeout in (("load", load_timeout), ("networkidle", idle_timeout)):
            try:
                page.wait_for_load_state(state, timeout=timeout)
            except Exception:
                pass
        try:
            page.wait_for_timeout(400)
        except Exception:
            pass

    def goto(self, url: str) -> dict:
        url = self._validate_url(url)
        page = self.page
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        self._wait_for_page_ready(page)
        return {"url": page.url, "title": page.title()}

    def search(self, query: str) -> dict:
        query = (query or "").strip()
        if not query:
            raise BrowserError("The search query is empty.")
        url = "https://www.google.com/search?q=" + quote_plus(query)
        page = self.page
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        try:
            page.wait_for_selector("#search, #rso, main", timeout=8000)
        except Exception:
            pass
        self._wait_for_page_ready(page)
        page.wait_for_timeout(400)
        text = ""
        try:
            text = page.inner_text("body")
        except Exception:
            pass
        return {"url": page.url, "title": page.title(), "text": text[:7000]}

    def read(self) -> dict:
        page = self.page
        text = ""
        try:
            text = page.inner_text("body")
        except Exception as exc:
            raise BrowserError(f"Could not read the page: {exc}") from exc
        return {"url": page.url, "title": page.title(), "text": text[:9000]}

    def snapshot(self) -> dict:
        return self.read()

    def click(self, text: str | None = None, selector: str | None = None) -> dict:
        page = self.page
        try:
            if selector:
                page.click(selector, timeout=6000)
            elif text:
                locators = (
                    page.get_by_role("button", name=text, exact=False),
                    page.get_by_role("link", name=text, exact=False),
                    page.get_by_text(text, exact=False),
                )
                last_error: Exception | None = None
                clicked = False
                for locator in locators:
                    try:
                        target = locator.first
                        if target.count() > 0:
                            target.click(timeout=4000)
                            clicked = True
                            break
                    except Exception as exc:
                        last_error = exc
                if not clicked:
                    raise BrowserError(f"No clickable element with text '{text}' was found. {last_error or ''}".strip())
            else:
                raise BrowserError("Click needs a text label or a selector.")
        except BrowserError:
            raise
        except Exception as exc:
            raise BrowserError(f"Click failed: {str(exc).splitlines()[0][:200]}") from exc
        page.wait_for_timeout(500)
        return {"ok": True, "url": page.url, "title": page.title()}

    def fill(self, text: str = "", selector: str | None = None, label: str | None = None) -> dict:
        page = self.page
        try:
            if selector:
                page.fill(selector, text, timeout=6000)
            elif label:
                page.get_by_label(label, exact=False).first.fill(text, timeout=6000)
            else:
                raise BrowserError("Fill needs a selector or a field label.")
        except BrowserError:
            raise
        except Exception as exc:
            raise BrowserError(f"Could not fill the field: {str(exc).splitlines()[0][:200]}") from exc
        return {"ok": True, "message": "Field filled."}

    def press(self, key: str) -> dict:
        page = self.page
        page.keyboard.press(key)
        return {"ok": True}

    def screenshot(self):
        from PIL import Image

        page = self.page
        png = page.screenshot(type="png")
        return Image.open(io.BytesIO(png)).convert("RGB")

    # ---- WhatsApp Web -----------------------------------------------------
    def _open_whatsapp_web(self):
        page = self.page
        if "web.whatsapp.com" not in (page.url or ""):
            page.goto("https://web.whatsapp.com", wait_until="domcontentloaded", timeout=60000)
        try:
            page.wait_for_selector("#pane-side", timeout=30000)
        except Exception as exc:
            raise BrowserError(
                "WhatsApp Web is not logged in. Open the Auren browser window and scan the WhatsApp QR code once."
            ) from exc
        page.wait_for_timeout(900)
        return page

    def _whatsapp_search_box(self, page):
        selectors = (
            "#side div[contenteditable='true']",
            "#side [role='textbox']",
            "[aria-label='Search input textbox']",
            "#side [data-testid='chat-list-search']",
        )
        for selector in selectors:
            try:
                locator = page.locator(selector).first
                if locator.count() > 0 and locator.is_visible():
                    return locator
            except Exception:
                continue
        return None

    def _whatsapp_search(self, page, contact: str) -> list[dict]:
        box = self._whatsapp_search_box(page)
        if box is None:
            raise BrowserError("Could not find the WhatsApp search box.")
        box.click(timeout=5000)
        page.keyboard.press("Control+A")
        page.keyboard.type(contact, delay=25)
        page.wait_for_timeout(1800)
        raw = page.evaluate(
            """() => {
                const out = [];
                const seen = new Set();
                const items = document.querySelectorAll('#pane-side [role="listitem"], #pane-side [role="row"], #pane-side [role="button"]');
                for (const el of Array.from(items).slice(0, 15)) {
                    const titleEl = el.querySelector('span[title]');
                    const name = titleEl ? titleEl.getAttribute('title') : (el.innerText || '').split('\\n')[0];
                    if (name && !seen.has(name)) {
                        seen.add(name);
                        out.push({name: name, detail: (el.innerText || '').replace(/\\n/g, ' | ').slice(0, 140)});
                    }
                }
                return out;
            }"""
        )
        return [item for item in raw if item.get("name")]

    def whatsapp_find_contacts(self, contact: str) -> dict:
        contact = (contact or "").strip()
        if not contact:
            return {"ok": False, "error": "No contact name was given."}
        try:
            page = self._open_whatsapp_web()
            return {"ok": True, "contacts": self._whatsapp_search(page, contact), "mode": "web"}
        except BrowserError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:
            return {"ok": False, "error": f"WhatsApp Web search failed: {str(exc).splitlines()[0][:200]}"}

    def _whatsapp_composer(self, page):
        """The message box of the open chat, or None."""
        for selector in (
            "#main footer div[contenteditable='true']",
            "#main footer [role='textbox']",
            "#main div[contenteditable='true']",
        ):
            try:
                locator = page.locator(selector).last
                if locator.count() > 0 and locator.is_visible():
                    return locator
            except Exception:
                continue
        return None

    def _whatsapp_type_and_send(self, page, composer, message: str, recipient: str) -> dict:
        """Type into the open chat, press Enter, then check the sent bubble."""
        composer.click(timeout=5000)
        page.wait_for_timeout(200)
        page.keyboard.insert_text(message)
        page.wait_for_timeout(500)
        try:
            typed = composer.inner_text()
        except Exception:
            typed = ""
        if typed and message.strip()[:30] not in typed:
            # Fallback: type with real key events.
            page.keyboard.press("Control+A")
            page.keyboard.press("Backspace")
            page.keyboard.type(message, delay=8)
            page.wait_for_timeout(400)
        page.keyboard.press("Enter")
        page.wait_for_timeout(1800)

        verified = False
        try:
            leftover = composer.inner_text().strip()
        except Exception:
            leftover = ""
        try:
            bubbles = page.evaluate(
                """() => {
                    const nodes = document.querySelectorAll('#main .message-out, #main [data-testid="msg-out"], #main div[class*="message-out"]');
                    return Array.from(nodes).slice(-3).map(n => (n.innerText || '').trim());
                }"""
            )
        except Exception:
            bubbles = []
        needle = " ".join(message.split())[:40].lower()
        if any(needle and needle in " ".join(b.split()).lower() for b in bubbles):
            verified = True
        elif not leftover and bubbles:
            verified = True
        return {
            "ok": True,
            "verified": verified,
            "recipient": recipient,
            "message": (
                f"WhatsApp message sent to {recipient}."
                if verified
                else f"Message typed and Enter pressed for {recipient}, but the sent bubble could not be confirmed."
            ),
        }

    def whatsapp_send(self, contact: str, message: str) -> dict:
        """Open one exact chat by name, type the message, press Enter, then verify."""
        contact = (contact or "").strip()
        message = str(message or "")
        if not contact or not message.strip():
            return {"ok": False, "error": "Contact and message are required."}
        try:
            page = self._open_whatsapp_web()
            contacts = self._whatsapp_search(page, contact)
            if not contacts:
                return {"ok": False, "error": f"No WhatsApp chat matches '{contact}'."}
            names = [c["name"] for c in contacts]
            exact = [n for n in names if n.strip().lower() == contact.lower()]
            if len(exact) == 1:
                chosen = exact[0]
            else:
                partial = [n for n in names if contact.lower() in n.lower()]
                if len(names) == 1:
                    chosen = names[0]
                elif len(exact) > 1 or len(partial) > 1:
                    return {"ok": False, "error": f"Multiple WhatsApp chats match '{contact}': {', '.join(names[:8])}. Ask the user which contact to use."}
                elif len(partial) == 1:
                    chosen = partial[0]
                else:
                    return {"ok": False, "error": f"No confident match for '{contact}'. Search results: {', '.join(names[:8])}."}

            title_selector = f"#pane-side span[title={json.dumps(chosen)}]"
            try:
                page.locator(title_selector).first.click(timeout=6000)
            except Exception:
                page.get_by_text(chosen, exact=True).first.click(timeout=6000)
            page.wait_for_timeout(1200)

            composer = self._whatsapp_composer(page)
            if composer is None:
                return {"ok": False, "error": "The chat opened but the message box was not found."}
            return self._whatsapp_type_and_send(page, composer, message, chosen)
        except BrowserError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:
            return {"ok": False, "error": f"WhatsApp send failed: {str(exc).splitlines()[0][:200]}"}

    def whatsapp_send_phone(self, phone: str, message: str) -> dict:
        """Open a chat by phone number (country code included) and send the message."""
        digits = re.sub(r"\D", "", str(phone or ""))
        message = str(message or "")
        if not message.strip():
            return {"ok": False, "error": "The message is empty. Nothing was sent."}
        if not (7 <= len(digits) <= 15):
            return {"ok": False, "error": "A phone number with country code is needed (7 to 15 digits). Nothing was sent."}
        try:
            page = self._open_whatsapp_web()
            page.goto(
                f"https://web.whatsapp.com/send?phone={digits}",
                wait_until="domcontentloaded",
                timeout=60000,
            )
            invalid_markers = ("phone number shared via url is invalid", "is not on whatsapp", "couldn't find")
            composer = None
            for _ in range(30):
                try:
                    body_text = page.inner_text("body")[:4000].lower()
                except Exception:
                    body_text = ""
                if any(marker in body_text for marker in invalid_markers):
                    return {
                        "ok": False,
                        "error": (
                            f"WhatsApp says the phone number {digits} is invalid or not on WhatsApp. "
                            "Use the full number with country code. Nothing was sent."
                        ),
                    }
                composer = self._whatsapp_composer(page)
                if composer is not None:
                    break
                page.wait_for_timeout(500)
            if composer is None:
                return {"ok": False, "error": f"The WhatsApp chat for {digits} did not open. Nothing was sent."}
            page.wait_for_timeout(400)
            return self._whatsapp_type_and_send(page, composer, message, digits)
        except BrowserError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:
            return {"ok": False, "error": f"WhatsApp phone send failed: {str(exc).splitlines()[0][:200]}"}

    # ---- Gmail (web) ------------------------------------------------------
    def gmail_send(self, to: str, subject: str, body: str) -> dict:
        to = (to or "").strip()
        if "@" not in to:
            return {"ok": False, "error": "The recipient is not a valid email address."}
        url = (
            "https://mail.google.com/mail/u/0/?view=cm&fs=1"
            f"&to={quote(to)}&su={quote(subject or '')}&body={quote(body or '')}"
        )
        try:
            page = self.page
            before = len(page.context.pages)
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(3000)
            pages = page.context.pages
            if len(pages) > before:
                page = pages[-1]
                self._page = page
            if "accounts.google.com" in page.url:
                return {"ok": False, "error": "Gmail is not logged in in the Auren browser window. Log in once and retry."}
            send_button = None
            for selector in (
                "div[role='button'][data-tooltip*='Send' i]",
                "div[role='button'][aria-label*='Send' i]",
                "button[aria-label*='Send' i]",
                "[data-tooltip='Send ‪(Ctrl-Enter)‬']",
            ):
                try:
                    locator = page.locator(selector).first
                    if locator.count() > 0 and locator.is_visible():
                        send_button = locator
                        break
                except Exception:
                    continue
            if send_button is None:
                return {"ok": False, "error": "The Gmail compose form did not open or its Send button was not found."}
            send_button.click(timeout=6000)
            page.wait_for_timeout(2500)
            body_text = ""
            try:
                body_text = page.inner_text("body")[:4000].lower()
            except Exception:
                pass
            verified = "message sent" in body_text or "sending" in body_text
            return {
                "ok": True,
                "verified": verified,
                "message": (
                    f"Email sent to {to}."
                    if verified
                    else f"Clicked Send for the email to {to}, but Gmail's confirmation was not visible."
                ),
            }
        except Exception as exc:
            return {"ok": False, "error": f"Gmail send failed: {str(exc).splitlines()[0][:200]}"}
