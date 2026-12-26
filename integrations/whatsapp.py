"""WhatsApp integration (WhatsApp Web through the Auren browser, or WhatsApp Desktop).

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


def normalize_phone(contact: str) -> str:
    """Return digits when the contact looks like a phone number, otherwise ''."""
    text = (contact or "").strip()
    if not text or not re.fullmatch(r"\+?[\d\s().-]{7,24}", text):
        return ""
    digits = re.sub(r"\D", "", text)
    return digits if 7 <= len(digits) <= 15 else ""


class WhatsAppIntegration:
    def __init__(self, browser: Any = None, input_controller: Any = None) -> None:
        self.browser = browser
        self.input = input_controller

    # ---- backend detection ------------------------------------------------
    def _desktop_window(self) -> wm.WindowInfo | None:
        try:
            for info in wm.enumerate_windows():
                if info.process_name.lower() in ("whatsapp.exe", "whatsapp beta.exe"):
                    return info
            windows = wm.find_windows(title_contains="WhatsApp")
            return windows[0] if windows else None
        except Exception:
            return None

    def backend(self) -> str:
        if self.browser is not None and getattr(self.browser, "playwright_installed", lambda: False)():
            return "web"
        if self._desktop_window() is not None:
            return "desktop"
        return "none"

    # ---- search -----------------------------------------------------------
    def find_contacts(self, contact: str) -> dict:
        contact = (contact or "").strip()
        if not contact:
            return {"ok": False, "error": "No contact name was given."}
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
        # Fall back to WhatsApp Desktop if it is open.
        window = self._desktop_window()
        if window is not None and self.input is not None:
            try:
                if not wm.focus_window(window.hwnd):
                    return {"ok": False, "error": "Could not focus WhatsApp Desktop."}
                self.input.press_keys("ctrl+f", expected_hwnd=window.hwnd)
                time.sleep(0.3)
                self.input.type_text(contact, expected_hwnd=window.hwnd)
                time.sleep(1.5)
                return {
                    "ok": True,
                    "mode": "desktop",
                    "unverified": True,
                    "contacts": [
                        {
                            "name": contact,
                            "detail": "WhatsApp Desktop shows its search results; the exact match cannot be read automatically. Confirm the contact before sending.",
                        }
                    ],
                }
            except Exception as exc:
                return {"ok": False, "error": f"WhatsApp Desktop search failed: {exc}"}
        return {
            "ok": False,
            "error": (
                "WhatsApp is not available. WhatsApp Web: "
                f"{web_error} WhatsApp Desktop is not open. Open WhatsApp Desktop or log in to WhatsApp Web in the Auren browser."
            ),
        }

    # ---- send -------------------------------------------------------------
    def send(self, contact: str, message: str) -> dict:
        contact = (contact or "").strip()
        message = str(message or "")
        if not contact or not message.strip():
            return {"ok": False, "error": "Contact and message are required."}

        phone = normalize_phone(contact)
        if phone and self.browser is not None:
            try:
                result = self.browser.call("whatsapp_send_phone", phone, message, timeout=150)
                if result.get("ok") or "not logged in" not in str(result.get("error", "")).lower():
                    return result
            except Exception:
                pass  # fall through to the search and desktop paths below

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
            return self._desktop_send(window, contact, message)
        return {
            "ok": False,
            "error": f"Could not send the WhatsApp message. {web_error} WhatsApp Desktop is not open.",
        }

    def _desktop_send(self, window: wm.WindowInfo, contact: str, message: str) -> dict:
        """Keyboard workflow on WhatsApp Desktop. No inverse API or unofficial client."""
        try:
            if not wm.focus_window(window.hwnd):
                return {"ok": False, "error": "Could not focus WhatsApp Desktop. Nothing was sent."}
            ic = self.input
            ic.press_keys("ctrl+f", expected_hwnd=window.hwnd)
            time.sleep(0.4)
            ic.press_keys("ctrl+a", expected_hwnd=window.hwnd)
            ic.type_text(contact, expected_hwnd=window.hwnd)
            time.sleep(1.6)
            ic.press_keys("enter", expected_hwnd=window.hwnd)
            time.sleep(1.2)
            ic.type_text(message, expected_hwnd=window.hwnd)
            time.sleep(0.5)
            ic.press_keys("enter", expected_hwnd=window.hwnd)
            time.sleep(1.0)
            return {
                "ok": True,
                "verified": False,
                "recipient": contact,
                "message": (
                    f"Typed the message for {contact} and pressed Enter in WhatsApp Desktop. "
                    "The sent bubble could not be confirmed automatically - please check the chat."
                ),
            }
        except Exception as exc:
            return {"ok": False, "error": f"WhatsApp Desktop send failed: {exc}"}
