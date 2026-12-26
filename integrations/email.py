"""Email integration. Sending uses the Gmail web compose form in the Auren
browser (the user must be logged in once). Always gated by RED approval."""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def valid_email(address: str) -> bool:
    return bool(_EMAIL_RE.match((address or "").strip()))


class EmailIntegration:
    def __init__(self, browser: Any = None, fallback_open: Any = None) -> None:
        self.browser = browser
        self.fallback_open = fallback_open

    def send(self, to: str, subject: str, body: str) -> dict:
        to = (to or "").strip()
        if not valid_email(to):
            return {"ok": False, "error": f"'{to}' is not a valid email address."}
        if not (subject or "").strip() and not (body or "").strip():
            return {"ok": False, "error": "An email needs a subject or a body."}
        if self.browser is None:
            return {"ok": False, "error": "Email sending needs the built-in browser (Playwright)."}
        try:
            return self.browser.call("gmail_send", to, subject or "", body or "", timeout=120)
        except Exception as exc:
            return {
                "ok": False,
                "error": f"Gmail sending is unavailable: {exc}",
            }

    def draft_link(self, to: str, subject: str, body: str) -> str:
        return (
            "https://mail.google.com/mail/?view=cm&fs=1"
            f"&to={quote(to or '')}&su={quote(subject or '')}&body={quote(body or '')}"
        )
