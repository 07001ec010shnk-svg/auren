"""WhatsApp integration (WhatsApp Desktop app first, WhatsApp Web as a fallback).

Auren uses the local WhatsApp Desktop app when it is open or installed, and
starts it when needed. WhatsApp Web in the Auren browser is used only when the
desktop app is not available.

Sending never happens here without an approval: the orchestrator's policy
engine blocks WHATSAPP_SEND until the user approves the exact recipient and
message. This module only carries out an already-approved send and reports
the real outcome.
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any

from computer import window_manager as wm

log = logging.getLogger(__name__)

_DESKTOP_PROCESSES = ("whatsapp.exe", "whatsapp.root.exe", "whatsapp beta.exe")
_LOADING_WORDS = ("loading your chats", "loading messages")
_OTHER_APPS = (
    "chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe",
    "auren.exe", "python.exe", "pythonw.exe",
)
_SEARCH_BOX_NAMES = ("Search or start a new chat", "Search")
_SEARCH_BOX_IDS = ("_r_u_",)


def normalize_phone(contact: str) -> str:
    """Return digits when the contact looks like a phone number, otherwise ''."""
    text = (contact or "").strip()
    if not text or not re.fullmatch(r"\+?[\d\s().-]{7,24}", text):
        return ""
    digits = re.sub(r"\D", "", text)
    return digits if 7 <= len(digits) <= 15 else ""


class WhatsAppIntegration:
    def __init__(
        self,
        browser: Any = None,
        input_controller: Any = None,
        apps: Any = None,
        ui: Any = None,
        prefer_desktop: bool = True,
    ) -> None:
        self.browser = browser
        self.input = input_controller
        self.apps = apps
        self.ui = ui
        self.prefer_desktop = prefer_desktop
        self._launched_by_auren = False

    # ---- desktop detection and start --------------------------------------
    def _desktop_window(self) -> wm.WindowInfo | None:
        try:
            for info in wm.enumerate_windows():
                if info.process_name.lower() in _DESKTOP_PROCESSES:
                    return info
            for info in wm.find_windows(title_contains="WhatsApp"):
                if info.process_name.lower() not in _OTHER_APPS:
                    return info
            return None
        except Exception:
            return None

    def _ensure_desktop(self) -> wm.WindowInfo | None:
        """Return the WhatsApp Desktop window, starting the app when needed."""
        window = self._desktop_window()
        if window is not None:
            return window
        if not self.prefer_desktop or self.apps is None or self.input is None:
            return None
        try:
            if not self.apps.is_installed("WhatsApp"):
                return None
            self.apps.launch("WhatsApp")
            self._launched_by_auren = True
        except Exception as exc:
            log.info("Could not start WhatsApp Desktop: %s", exc)
            return None
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            try:
                self.input._check_emergency()
            except Exception:
                return None
            window = self._desktop_window()
            if window is not None:
                return window
            time.sleep(0.5)
        return None

    def _wait_desktop_ready(self, window: wm.WindowInfo, timeout: float = 120.0) -> bool:
        """Wait until WhatsApp Desktop finishes loading chats before any input."""
        if self.ui is not None:
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                try:
                    self.input._check_emergency()
                except Exception:
                    return False
                try:
                    text = self.ui.read_window_text(window.hwnd, limit=1500).lower()
                except Exception:
                    text = ""
                if text and not any(word in text for word in _LOADING_WORDS):
                    time.sleep(0.8)
                    return True
                time.sleep(1.5)
            return False
        # No accessibility check available: give the app a short settle time.
        time.sleep(3.0)
        return True

    def _prepare_desktop(self, window: wm.WindowInfo) -> str | None:
        """Focus the app and wait for loading. Returns an error text or None."""
        if not wm.focus_window(window.hwnd):
            return "Could not focus WhatsApp Desktop."
        if not self._wait_desktop_ready(window):
            return "WhatsApp Desktop is still loading. Nothing was sent. Try again in a moment."
        if not wm.focus_window(window.hwnd):
            return "Could not focus WhatsApp Desktop."
        return None

    def _desktop_search_text(self, window: wm.WindowInfo, contact: str) -> None:
        """Type the contact into the WhatsApp Desktop search box."""
        typed = False
        if self.ui is not None:
            for name in _SEARCH_BOX_NAMES:
                try:
                    self.ui.set_text(window.hwnd, contact, name=name, control_type="Edit")
                    typed = True
                    break
                except Exception:
                    continue
            if not typed:
                try:
                    self.ui.set_text(window.hwnd, contact, control_type="Edit")
                    typed = True
                except Exception:
                    typed = False
        if not typed:
            ic = self.input
            ic.press_keys("ctrl+f", expected_hwnd=window.hwnd)
            time.sleep(0.4)
            ic.press_keys("ctrl+a", expected_hwnd=window.hwnd)
            ic.type_text(contact, expected_hwnd=window.hwnd)

    def backend(self) -> str:
        if self.prefer_desktop and (self._desktop_window() is not None or (
            self.apps is not None and self.apps.is_installed("WhatsApp")
        )):
            return "desktop"
        if self.browser is not None and getattr(self.browser, "playwright_installed", lambda: False)():
            return "web"
        return "none"

    # ---- search -----------------------------------------------------------
    def find_contacts(self, contact: str) -> dict:
        contact = (contact or "").strip()
        if not contact:
            return {"ok": False, "error": "No contact name was given."}
        desktop_error = ""
        if self.prefer_desktop and self.input is not None:
            window = self._ensure_desktop()
            if window is not None:
                problem = self._prepare_desktop(window)
                if problem:
                    desktop_error = problem
                else:
                    try:
                        self._desktop_search_text(window, contact)
                        time.sleep(1.6)
                        return {
                            "ok": True,
                            "mode": "desktop",
                            "unverified": True,
                            "contacts": [
                                {
                                    "name": contact,
                                    "detail": (
                                        "WhatsApp Desktop shows its search results; the exact match cannot be "
                                        "read automatically. Confirm the contact before sending."
                                    ),
                                }
                            ],
                        }
                    except Exception as exc:
                        desktop_error = f"WhatsApp Desktop search failed: {exc}"
        phone = normalize_phone(contact)
        if phone and self.browser is not None:
            return {
                "ok": True,
                "mode": "web",
                "contacts": [
                    {
                        "name": phone,
                        "detail": "Phone number chat: WhatsApp Web opens this number directly. Use the full number with country code.",
                    }
                ],
            }
        if self.browser is not None:
            try:
                result = self.browser.call("whatsapp_find_contacts", contact, timeout=90)
                if result.get("ok") or "not logged in" not in str(result.get("error", "")).lower():
                    return result
                web_error = result.get("error", "")
            except Exception as exc:
                web_error = str(exc)
        else:
            web_error = "Browser automation is not installed."
        return {
            "ok": False,
            "error": (
                "WhatsApp is not available. "
                + (f"Desktop: {desktop_error} " if desktop_error else "")
                + f"Web: {web_error} Open WhatsApp Desktop or log in to WhatsApp Web in the Auren browser."
            ),
        }

    # ---- send -------------------------------------------------------------
    def send(self, contact: str, message: str) -> dict:
        contact = (contact or "").strip()
        message = str(message or "")
        if not contact or not message.strip():
            return {"ok": False, "error": "Contact and message are required."}

        desktop_error = ""
        if self.prefer_desktop and self.input is not None:
            window = self._ensure_desktop()
            if window is not None:
                result = self._desktop_send(window, contact, message)
                if result.get("ok") or not result.get("fallback", False):
                    return {k: v for k, v in result.items() if k != "fallback"}
                desktop_error = str(result.get("error", ""))

        phone = normalize_phone(contact)
        if phone and self.browser is not None:
            try:
                result = self.browser.call("whatsapp_send_phone", phone, message, timeout=150)
                if result.get("ok") or "not logged in" not in str(result.get("error", "")).lower():
                    return result
            except Exception:
                pass  # fall through to the search path below

        if self.browser is not None:
            try:
                # Resolve ambiguity before sending through the web backend.
                found = self.browser.call("whatsapp_find_contacts", contact, timeout=90)
                if found.get("ok"):
                    contacts = [c["name"] for c in found.get("contacts", [])]
                    if not contacts:
                        return {"ok": False, "error": f"No WhatsApp chat matches '{contact}'. Nothing was sent."}
                    exact = [n for n in contacts if n.strip().lower() == contact.lower()]
                    if len(exact) > 1:
                        return {"ok": False, "error": f"Multiple WhatsApp contacts match '{contact}': {', '.join(contacts[:8])}. Nothing was sent. Ask the user which contact to use."}
                    if not exact:
                        partial = [n for n in contacts if contact.lower() in n.lower()]
                        if len(contacts) > 1:
                            return {"ok": False, "error": f"Ambiguous recipient '{contact}'. WhatsApp shows: {', '.join(contacts[:8])}. Nothing was sent. Ask the user which contact to use."}
                        if len(partial) != 1:
                            return {"ok": False, "error": f"Could not confirm the recipient '{contact}'. Nothing was sent."}
                    result = self.browser.call("whatsapp_send", contact, message, timeout=120)
                    return result
                web_error = found.get("error", "WhatsApp Web is not available.")
            except Exception as exc:
                web_error = str(exc)
        else:
            web_error = "Browser automation is not installed."

        window = self._desktop_window()
        if window is not None and self.input is not None:
            result = self._desktop_send(window, contact, message)
            return {k: v for k, v in result.items() if k != "fallback"}
        return {
            "ok": False,
            "error": (
                f"Could not send the WhatsApp message. "
                + (f"Desktop: {desktop_error} " if desktop_error else "")
                + f"{web_error} WhatsApp Desktop is not available."
            ),
        }

    def _desktop_send(self, window: wm.WindowInfo, contact: str, message: str) -> dict:
        """Keyboard workflow on WhatsApp Desktop. No inverse API or unofficial client."""
        try:
            problem = self._prepare_desktop(window)
            if problem:
                return {"ok": False, "error": problem, "fallback": False}
            ic = self.input
            self._desktop_search_text(window, contact)
            time.sleep(1.8)
            ic.press_keys("enter", expected_hwnd=window.hwnd)
            # Wait for the chat to open and show its message box.
            time.sleep(1.8)
            ic.type_text(message, expected_hwnd=window.hwnd)
            time.sleep(0.6)
            ic.press_keys("enter", expected_hwnd=window.hwnd)
            time.sleep(1.2)
            return {
                "ok": True,
                "verified": False,
                "mode": "desktop",
                "recipient": contact,
                "message": (
                    f"Typed the message for {contact} and pressed Enter in WhatsApp Desktop. "
                    "The sent bubble could not be confirmed automatically - please check the chat."
                ),
            }
        except Exception as exc:
            return {"ok": False, "error": f"WhatsApp Desktop send failed: {exc}", "fallback": False}
