"""Browser manager, WhatsApp and email integration tests (no real browser needed)."""
from __future__ import annotations

import pytest

from browser.browser_inspector import BrowserInspector
from browser.browser_manager import BrowserManager
from browser.playwright_controller import BrowserError, BrowserUnavailable
from integrations.email import EmailIntegration, valid_email
from integrations.whatsapp import WhatsAppIntegration, normalize_phone


class FakeController:
    def __init__(self):
        self.calls: list[tuple] = []
        self.started = False
        self.closed = False

    def start(self):
        self.started = True

    def goto(self, url):
        self.calls.append(("goto", url))
        return {"url": url, "title": "Example Domain"}

    def search(self, query):
        self.calls.append(("search", query))
        return {"url": "https://www.google.com/search?q=" + query, "title": "Results", "text": "About " + query}

    def read(self):
        self.calls.append(("read",))
        return {"url": "https://example.com/", "title": "Example", "text": "Hello page text"}

    def snapshot(self):
        return {"url": "https://example.com/", "title": "Example", "text": "A" * 5000}

    def click(self, text=None, selector=None):
        self.calls.append(("click", text, selector))
        return {"ok": True, "url": "https://example.com/", "title": "Example"}

    def fill(self, text="", selector=None, label=None):
        self.calls.append(("fill", text, selector, label))
        return {"ok": True, "message": "Field filled."}

    def press(self, key):
        self.calls.append(("press", key))
        return {"ok": True}

    def close(self):
        self.closed = True
        self.calls.append(("close",))


def test_browser_manager_runs_calls_on_worker_thread():
    controller = FakeController()
    manager = BrowserManager(controller_factory=lambda: controller)
    try:
        opened = manager.open_url("https://example.com")
        assert opened["success"] is True
        assert opened["fallback"] is False
        assert opened["url"] == "https://example.com"
        assert controller.started is True

        searched = manager.search("auren test")
        assert searched["success"] is True
        assert "About auren test" in searched["text"]
        assert ("search", "auren test") in controller.calls

        read = manager.read()
        assert read["text"] == "Hello page text"

        clicked = manager.click(text="Next")
        assert clicked["success"] is True
        assert ("click", "Next", None) in controller.calls

        filled = manager.fill(text="hello", label="Search")
        assert filled["ok"] is True
        assert ("fill", "hello", None, "Search") in controller.calls
    finally:
        manager.close()
    assert controller.closed is True


def test_browser_manager_rejects_non_http_urls_and_empty_search():
    manager = BrowserManager(controller_factory=FakeController)
    try:
        with pytest.raises(BrowserError):
            manager.open_url("file:///C:/Windows/System32/calc.exe")
        with pytest.raises(BrowserError):
            manager.search("   ")
    finally:
        manager.close()


def test_browser_manager_falls_back_to_default_browser():
    opened: list[str] = []

    def failing_factory():
        raise BrowserUnavailable("No Chrome, Edge or Chromium found.")

    manager = BrowserManager(controller_factory=failing_factory, fallback_open=opened.append)
    try:
        result = manager.open_url("https://example.com/page")
        assert result["fallback"] is True
        assert result["success"] is True
        assert opened == ["https://example.com/page"]

        search = manager.search("auren test")
        assert search["fallback"] is True
        assert opened[-1].startswith("https://www.google.com/search?q=auren")
        assert "auren" in opened[-1]
        assert search["text"] == ""
    finally:
        manager.close()


def test_browser_manager_propagates_controller_errors():
    class Broken(FakeController):
        def goto(self, url):
            raise BrowserError("navigation failed")

    manager = BrowserManager(controller_factory=Broken)
    try:
        with pytest.raises(BrowserError, match="navigation failed"):
            manager.open_url("https://example.com")
    finally:
        manager.close()


def test_browser_inspector_truncates_snapshot():
    manager = BrowserManager(controller_factory=FakeController)
    try:
        inspector = BrowserInspector(manager)
        snap = inspector.snapshot(max_chars=120)
        assert snap["title"] == "Example"
        assert snap["url"] == "https://example.com/"
        assert len(snap["text"]) == 120
        summary = inspector.summarize(max_chars=50)
        assert "Browser page: Example" in summary
    finally:
        manager.close()


# ---------------------------------------------------------------------------
# WhatsApp
# ---------------------------------------------------------------------------
class FakeMessagingBrowser:
    def __init__(self, contacts, send_result=None):
        self.contacts = contacts
        self.send_result = send_result or {"ok": True, "verified": True, "recipient": "x", "message": "sent"}
        self.calls: list[tuple] = []

    def playwright_installed(self):
        return True

    def call(self, method, *args, timeout=90):
        self.calls.append((method, *args))
        if method == "whatsapp_find_contacts":
            return {"ok": True, "contacts": [{"name": n, "detail": ""} for n in self.contacts], "mode": "web"}
        if method == "whatsapp_send":
            result = dict(self.send_result)
            result["recipient"] = args[0]
            return result
        if method == "whatsapp_send_phone":
            result = dict(self.send_result)
            result["recipient"] = args[0]
            return result
        raise AssertionError(f"unexpected browser call: {method}")


def test_whatsapp_refuses_ambiguous_contact_and_does_not_send():
    browser = FakeMessagingBrowser(["John Smith", "John Doe"])
    result = WhatsAppIntegration(browser).send("John", "Hello")
    assert result["ok"] is False
    assert "ambiguous" in result["error"].lower() or "multiple" in result["error"].lower()
    assert [c[0] for c in browser.calls] == ["whatsapp_find_contacts"]


def test_whatsapp_refuses_when_no_chat_matches():
    browser = FakeMessagingBrowser([])
    result = WhatsAppIntegration(browser).send("Mom", "Hello")
    assert result["ok"] is False
    assert "no whatsapp chat matches" in result["error"].lower()
    assert [c[0] for c in browser.calls] == ["whatsapp_find_contacts"]


def test_whatsapp_sends_to_exact_single_match():
    browser = FakeMessagingBrowser(["Mom", "Mom Office"])
    result = WhatsAppIntegration(browser).send("Mom", "Dinner at 8")
    assert result["ok"] is True
    assert result["recipient"] == "Mom"
    assert [c[0] for c in browser.calls] == ["whatsapp_find_contacts", "whatsapp_send"]
    assert browser.calls[1] == ("whatsapp_send", "Mom", "Dinner at 8")


def test_whatsapp_requires_contact_and_message():
    integration = WhatsAppIntegration(None)
    assert integration.send("", "Hi")["ok"] is False
    assert integration.send("Mom", "   ")["ok"] is False
    assert integration.find_contacts("")["ok"] is False


# ---------------------------------------------------------------------------
# Email
# ---------------------------------------------------------------------------
def test_email_validation():
    assert valid_email("user@example.com") is True
    assert valid_email("a@b.co") is True
    for bad in ("", "user", "user@", "@example.com", "user@example", "a b@example.com"):
        assert valid_email(bad) is False


def test_email_rejects_invalid_input_before_browser():
    browser = FakeMessagingBrowser([])
    integration = EmailIntegration(browser)
    bad = integration.send("not-an-email", "Hi", "Body")
    assert bad["ok"] is False
    assert "not a valid email" in bad["error"]
    empty = integration.send("user@example.com", "  ", "  ")
    assert empty["ok"] is False
    assert "subject or a body" in empty["error"]
    assert browser.calls == []


def test_email_without_browser_reports_error():
    result = EmailIntegration(None).send("user@example.com", "Hi", "Body")
    assert result["ok"] is False
    assert "browser" in result["error"].lower()


def test_email_success_calls_gmail_backend():
    class GmailBrowser:
        def __init__(self):
            self.calls = []

        def call(self, method, *args, timeout=120):
            self.calls.append((method, *args))
            return {"ok": True, "verified": True, "message": f"Email sent to {args[0]}."}

    browser = GmailBrowser()
    result = EmailIntegration(browser).send("user@example.com", "Report", "See attached")
    assert result["ok"] is True
    assert browser.calls == [("gmail_send", "user@example.com", "Report", "See attached")]
    link = EmailIntegration().draft_link("user@example.com", "Hi there", "Body")
    assert link.startswith("https://mail.google.com/mail/?view=cm&fs=1&to=user%40example.com")


# ---------------------------------------------------------------------------
# WhatsApp by phone number
# ---------------------------------------------------------------------------
def test_normalize_phone():
    assert normalize_phone("8179870723") == "8179870723"
    assert normalize_phone("+91 81798-70723") == "918179870723"
    assert normalize_phone("(91) 81798 70723") == "918179870723"
    assert normalize_phone("Mom") == ""
    assert normalize_phone("12345") == ""
    assert normalize_phone("") == ""
    assert normalize_phone("12345678901234567890") == ""


def test_whatsapp_phone_number_sends_directly_without_chat_search():
    browser = FakeMessagingBrowser([])
    result = WhatsAppIntegration(browser).send("+91 81798 70723", "hi")
    assert result["ok"] is True
    assert result["recipient"] == "918179870723"
    assert browser.calls == [("whatsapp_send_phone", "918179870723", "hi")]


def test_whatsapp_find_contacts_accepts_phone_number():
    browser = FakeMessagingBrowser([])
    result = WhatsAppIntegration(browser).find_contacts("8179870723")
    assert result["ok"] is True
    assert [c["name"] for c in result["contacts"]] == ["8179870723"]
    assert browser.calls == []


class _FakeLocator:
    def __init__(self, page, selector):
        self.page = page
        self.selector = selector

    @property
    def first(self):
        return self

    @property
    def last(self):
        return self

    def count(self):
        return 1 if self.page.composer_visible and self.selector.startswith("#main") else 0

    def is_visible(self):
        return self.page.composer_visible

    def click(self, timeout=None):
        self.page.clicks.append(self.selector)

    def inner_text(self):
        return self.page.composer_text


class _FakeKeyboard:
    def __init__(self, page):
        self.page = page

    def insert_text(self, text):
        self.page.composer_text = text

    def type(self, text, delay=0):
        self.page.composer_text += text

    def press(self, key):
        self.page.keys.append(key)
        if key == "Enter" and self.page.composer_text:
            self.page.sent.append(self.page.composer_text)
            self.page.composer_text = ""


class _FakeWhatsAppPage:
    def __init__(self, body="", composer_visible=True):
        self.url = "https://web.whatsapp.com/"
        self.body = body
        self.composer_visible = composer_visible
        self.composer_text = ""
        self.gotos: list[str] = []
        self.keys: list[str] = []
        self.clicks: list[str] = []
        self.sent: list[str] = []
        self.keyboard = _FakeKeyboard(self)

    def goto(self, url, **kwargs):
        self.gotos.append(url)
        self.url = url

    def wait_for_selector(self, selector, timeout=None):
        return object()

    def wait_for_timeout(self, ms):
        pass

    def locator(self, selector):
        return _FakeLocator(self, selector)

    def inner_text(self, selector):
        return self.body

    def evaluate(self, script):
        return list(self.sent[-3:])


def test_controller_whatsapp_send_phone_opens_number_and_verifies():
    from browser.playwright_controller import PlaywrightController

    page = _FakeWhatsAppPage()
    controller = PlaywrightController()
    controller._page = page
    result = controller.whatsapp_send_phone("+91 81798 70723", "hi")
    assert result["ok"] is True
    assert result["verified"] is True
    assert result["recipient"] == "918179870723"
    assert page.gotos[-1] == "https://web.whatsapp.com/send?phone=918179870723"
    assert page.sent == ["hi"]
    assert "Enter" in page.keys


def test_controller_whatsapp_send_phone_reports_invalid_number_without_sending():
    from browser.playwright_controller import PlaywrightController

    page = _FakeWhatsAppPage(body="Phone number shared via url is invalid.", composer_visible=False)
    controller = PlaywrightController()
    controller._page = page
    result = controller.whatsapp_send_phone("8179870723", "hi")
    assert result["ok"] is False
    assert "invalid" in result["error"].lower()
    assert page.sent == []
    assert "Enter" not in page.keys


def test_controller_whatsapp_send_phone_rejects_bad_number():
    from browser.playwright_controller import PlaywrightController

    controller = PlaywrightController()
    result = controller.whatsapp_send_phone("12", "hi")
    assert result["ok"] is False
    assert "country code" in result["error"].lower()


# ---------------------------------------------------------------------------
# WhatsApp Desktop preference and loading wait
# ---------------------------------------------------------------------------
class _DesktopInput:
    def __init__(self):
        self.keys: list[str] = []
        self.typed: list[str] = []

    def _check_emergency(self):
        pass

    def press_keys(self, keys, expected_hwnd=None):
        self.keys.append(keys)

    def type_text(self, text, expected_hwnd=None):
        self.typed.append(text)


class _DesktopUI:
    def __init__(self, texts):
        self.texts = list(texts)
        self.calls: list[tuple] = []

    def read_window_text(self, hwnd, limit=0):
        self.calls.append(("read",))
        if len(self.texts) > 1:
            return self.texts.pop(0)
        return self.texts[0]

    def set_text(self, hwnd, text, name=None, control_type=None):
        self.calls.append(("set_text", text))
        return "Entered text."


class _DesktopApps:
    def __init__(self):
        self.launched: list[str] = []

    def is_installed(self, name):
        return True

    def launch(self, name):
        self.launched.append(name)


def _desktop_window():
    from computer.window_manager import WindowInfo

    return WindowInfo(
        hwnd=77, title="WhatsApp", class_name="WinUIDesktopWin32WindowClass", pid=5,
        process_name="WhatsApp.Root.exe", left=0, top=0, right=1200, bottom=800,
    )


def test_whatsapp_prefers_desktop_app_and_waits_for_loading(monkeypatch):
    import integrations.whatsapp as wa
    from computer import window_manager as wm

    window = _desktop_window()
    ui = _DesktopUI(["Loading your chats [40%]", "WhatsApp Search or start a new chat"])
    ic = _DesktopInput()
    browser = FakeMessagingBrowser(["Mom"])
    monkeypatch.setattr(wm, "enumerate_windows", lambda: [window])
    monkeypatch.setattr(wm, "focus_window", lambda hwnd, wait_seconds=2.0: True)
    monkeypatch.setattr(wa.time, "sleep", lambda seconds: None)
    integration = wa.WhatsAppIntegration(browser, ic, ui=ui)
    result = integration.send("Mom", "hi")
    assert result["ok"] is True
    assert result["mode"] == "desktop"
    assert browser.calls == []
    # It read the window until loading finished, then typed in the search box.
    assert ui.calls.count(("read",)) == 2
    assert ("set_text", "Mom") in ui.calls
    assert "hi" in ic.typed
    assert "enter" in ic.keys


def test_whatsapp_starts_installed_desktop_app_when_not_open(monkeypatch):
    import integrations.whatsapp as wa
    from computer import window_manager as wm

    window = _desktop_window()
    ui = _DesktopUI(["WhatsApp ready"])
    ic = _DesktopInput()
    apps = _DesktopApps()
    calls = {"windows": 0}

    def windows():
        calls["windows"] += 1
        return [] if calls["windows"] == 1 else [window]

    monkeypatch.setattr(wm, "enumerate_windows", windows)
    monkeypatch.setattr(wm, "find_windows", lambda *a, **k: [])
    monkeypatch.setattr(wm, "focus_window", lambda hwnd, wait_seconds=2.0: True)
    monkeypatch.setattr(wa.time, "sleep", lambda seconds: None)
    integration = wa.WhatsAppIntegration(None, ic, apps=apps, ui=ui)
    result = integration.send("Mom", "hi")
    assert result["ok"] is True
    assert result["mode"] == "desktop"
    assert apps.launched == ["WhatsApp"]
