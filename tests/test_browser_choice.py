"""Browser detection and browser-choice prompt tests."""
from __future__ import annotations

import sys

import pytest

from browser import browser_detect as bd
from browser.browser_detect import (
    BrowserInfo,
    automation_specs,
    exe_from_command,
    family_for,
    is_browser_exe,
)


def test_exe_from_command_and_family():
    assert exe_from_command('"C:\\Program Files\\X\\browser.exe" -- "%1"') == "C:\\Program Files\\X\\browser.exe"
    assert exe_from_command("C:\\x\\b.exe %1") == "C:\\x\\b.exe"
    assert family_for("Comet", "comet.exe") == "chromium"
    assert family_for("Mozilla Firefox", "firefox.exe") == "firefox"
    assert family_for("OmniRush.ai", "OmniRush.ai.exe") == "other"
    assert is_browser_exe("firefox.exe") is True
    assert is_browser_exe("brave.exe") is True
    assert is_browser_exe("notepad.exe") is False


def test_automation_specs_default_chromium_comes_first():
    installed = [
        BrowserInfo("Brave", r"C:\B\brave.exe", "chromium", True),
        BrowserInfo("Comet", r"C:\C\comet.exe", "chromium"),
        BrowserInfo("Google Chrome", r"C:\G\chrome.exe", "chromium"),
        BrowserInfo("Microsoft Edge", r"C:\E\msedge.exe", "chromium"),
    ]
    specs = automation_specs(installed=installed, default_exe=r"C:\B\brave.exe", env_exe="")
    assert specs[0] == {"label": "Brave", "executable_path": r"C:\B\brave.exe"}
    labels = [spec["label"] for spec in specs]
    assert labels.index("Comet") < labels.index("Google Chrome")
    assert labels.index("Google Chrome") < labels.index("Microsoft Edge")
    assert labels.index("Microsoft Edge") < labels.index("bundled Chromium")
    assert {"label": "Google Chrome", "channel": "chrome"} in specs
    assert {"label": "Microsoft Edge", "channel": "msedge"} in specs


def test_automation_specs_with_firefox_default_uses_other_chromium_before_chrome():
    installed = [
        BrowserInfo("Mozilla Firefox", r"C:\F\firefox.exe", "firefox", True),
        BrowserInfo("AI Browser", r"C:\A\ai-browser.exe", "chromium"),
        BrowserInfo("Google Chrome", r"C:\G\chrome.exe", "chromium"),
    ]
    specs = automation_specs(installed=installed, default_exe=r"C:\F\firefox.exe", env_exe="")
    assert specs[0]["executable_path"] == r"C:\A\ai-browser.exe"
    assert specs[-1] == {"label": "bundled Chromium"}
    assert all(spec.get("label") != "Mozilla Firefox" for spec in specs)


def test_automation_specs_env_override(tmp_path):
    exe = tmp_path / "browser.exe"
    exe.write_text("x")
    installed = [BrowserInfo("Google Chrome", r"C:\G\chrome.exe", "chromium")]
    specs = automation_specs(installed=installed, default_exe="", env_exe=str(exe))
    assert specs[0]["executable_path"] == str(exe)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows registry only")
def test_default_browser_follows_windows_progid(monkeypatch):
    monkeypatch.setattr(bd, "_default_progid", lambda: "CustomHTML")
    monkeypatch.setattr(
        bd, "_installed_raw", lambda: [BrowserInfo("AI Browser", sys.executable, "chromium")]
    )
    monkeypatch.setattr(bd, "_reg_value", lambda *a, **k: f'"{sys.executable}" -- "%1"')
    found = bd.default_browser()
    assert found is not None
    assert found.is_default is True
    assert found.exe == sys.executable
    assert found.family == "chromium"


def test_application_detector_default_browser_alias(monkeypatch):
    from computer import application_detector as ad

    monkeypatch.setattr(
        ad.browser_detect,
        "default_browser",
        lambda: BrowserInfo("Mozilla Firefox", r"C:\F\firefox.exe", "firefox", True),
    )
    detector = ad.ApplicationDetector()
    info = detector.resolve("Default browser")
    assert info.kind == "exe"
    assert info.target.lower().endswith("firefox.exe")
    assert detector.exe_name("default browser") == "firefox.exe"


class _Model:
    @classmethod
    def model_json_schema(cls):
        return {"type": "object"}


def test_non_chromium_default_browser_opens_pages_without_starting_chrome():
    from browser.browser_manager import BrowserManager
    from browser.playwright_controller import BrowserError

    opened: list[str] = []

    class FakeCrawler:
        def __init__(self):
            self.urls: list[str] = []

        def crawl_page(self, url, max_chars=7000):
            self.urls.append(url)
            return {"url": url, "title": "Example", "text": "Duck result text"}

    crawler = FakeCrawler()
    manager = BrowserManager(
        fallback_open=opened.append,
        crawler=crawler,
        default_browser_info=BrowserInfo("Mozilla Firefox", r"C:\F\firefox.exe", "firefox", True),
    )
    try:
        result = manager.open_url("https://example.com/page")
        assert result["fallback"] is True
        assert result["success"] is True
        assert opened == ["https://example.com/page"]
        assert "Mozilla Firefox" in result["message"]

        searched = manager.search("auren test")
        assert searched["fallback"] is True
        assert "Duck result text" in searched["text"]
        assert "duckduckgo.com" in opened[-1]

        read = manager.read()
        assert read["text"] == "Duck result text"

        with pytest.raises(BrowserError):
            manager.click(text="Next")
    finally:
        manager.close()


def test_prompts_use_default_browser_unless_user_names_one():
    from ai.prompt_manager import PromptManager

    manager = PromptManager()
    planner = manager.planner_system(_Model).lower()
    next_action = manager.next_action_system().lower()
    for text in (planner, next_action):
        assert "browser choice" in text
        assert "default browser" in text
        assert "unless the user names a browser" in text
