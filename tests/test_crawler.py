"""Crawl4AI read-only web reader tests (no real browser or network needed)."""
from __future__ import annotations

import pytest

from agent.execution_engine import ExecutionEngine
from agent.orchestrator import Orchestrator
from browser import crawl4ai_tool as c4
from browser.crawl4ai_tool import (
    MAX_CHARS_LIMIT,
    MAX_PAGES_LIMIT,
    Crawl4AITool,
    CrawlError,
    validate_public_url,
)
from models.actions import ActionType
from models.approvals import RiskLevel
from safety.action_classifier import ActionClassifier
from tests.conftest import (
    FakeInterpreter,
    FakePlanner,
    action,
    collect_events,
    make_orchestrator,
)

PUBLIC_IP = "93.184.216.34"


class FakeBackend:
    def __init__(self, *, page=None, site=None, available=True):
        self.available_flag = available
        self.page = page
        self.site = site if site is not None else {"pages": [], "errors": []}
        self.calls: list[tuple] = []

    def available(self) -> bool:
        return self.available_flag

    def fetch_page(self, url, max_chars):
        self.calls.append(("page", url, max_chars))
        if isinstance(self.page, Exception):
            raise self.page
        if self.page is not None:
            return dict(self.page)
        return {
            "success": True,
            "url": url,
            "title": "Example Domain",
            "text": "# Example\n\nThis domain is for examples.",
            "links": [],
            "error": "",
        }

    def fetch_site(self, url, max_pages, max_depth):
        self.calls.append(("site", url, max_pages, max_depth))
        return self.site


@pytest.fixture(autouse=True)
def _public_dns(monkeypatch):
    monkeypatch.setattr(c4, "_resolve_host", lambda host: [PUBLIC_IP])


# ---------------------------------------------------------------------------
# URL safety
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "url",
    [
        "",
        "example.com/page",
        "ftp://example.com/file",
        "file:///C:/Windows/win.ini",
        "http://localhost:8000/",
        "http://127.0.0.1/",
        "http://10.1.2.3/",
        "http://192.168.1.10/",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/",
        "http://printer.local/",
        "https://user:pass@example.com/",
    ],
)
def test_validate_public_url_rejects_unsafe_addresses(url):
    with pytest.raises(CrawlError):
        validate_public_url(url)


def test_validate_public_url_rejects_hosts_that_resolve_to_private_ips(monkeypatch):
    monkeypatch.setattr(c4, "_resolve_host", lambda host: ["10.0.0.5"])
    with pytest.raises(CrawlError):
        validate_public_url("https://internal.example.com/")


def test_validate_public_url_accepts_public_site_and_removes_fragment():
    assert validate_public_url("https://example.com/page#part") == "https://example.com/page"


# ---------------------------------------------------------------------------
# Tool
# ---------------------------------------------------------------------------
def test_crawl_page_returns_clean_text_and_clamps_limit():
    backend = FakeBackend(
        page={
            "success": True,
            "url": "https://example.com/",
            "title": "Example",
            "text": "A" * 2000,
            "links": [],
        }
    )
    tool = Crawl4AITool(backend=backend)

    result = tool.crawl_page("https://example.com", max_chars=500)

    assert result["success"] is True
    assert result["title"] == "Example"
    assert len(result["text"]) == 500
    assert result["truncated"] is True

    # Very small numbers are raised to the 500 minimum; huge ones are capped.
    tool.crawl_page("https://example.com", max_chars=10)
    assert backend.calls[-1][2] == 500
    tool.crawl_page("https://example.com", max_chars=999999)
    assert backend.calls[-1][2] == MAX_CHARS_LIMIT


def test_crawl_page_reports_page_error():
    backend = FakeBackend(
        page={"success": False, "url": "https://example.com/", "title": "", "text": "", "error": "404 Not Found"}
    )
    with pytest.raises(CrawlError, match="404 Not Found"):
        Crawl4AITool(backend=backend).crawl_page("https://example.com")


def test_crawl_page_does_not_call_backend_for_local_url():
    backend = FakeBackend()
    with pytest.raises(CrawlError):
        Crawl4AITool(backend=backend).crawl_page("http://127.0.0.1/admin")
    assert backend.calls == []


def test_crawl_tool_reports_when_package_is_missing():
    backend = FakeBackend(available=False)
    with pytest.raises(CrawlError, match="not installed"):
        Crawl4AITool(backend=backend).crawl_page("https://example.com")


def test_crawl_site_clamps_limits_and_returns_pages():
    backend = FakeBackend(
        site={
            "pages": [
                {"url": "https://example.com/", "title": "Home", "text": "H" * 900, "depth": 0},
                {"url": "https://example.com/about", "title": "About", "text": "A" * 900, "depth": 1},
            ],
            "errors": ["https://example.com/broken: timeout"],
        }
    )
    tool = Crawl4AITool(backend=backend)

    result = tool.crawl_site("https://example.com", max_pages=50, max_depth=9, max_chars=500)

    assert backend.calls[-1] == ("site", "https://example.com", MAX_PAGES_LIMIT, 2)
    assert result["count"] == 2
    assert [p["title"] for p in result["pages"]] == ["Home", "About"]
    assert all(len(p["text"]) <= 500 for p in result["pages"])
    assert all(p["truncated"] for p in result["pages"])
    assert result["errors"] == ["https://example.com/broken: timeout"]

    tool.crawl_site("https://example.com", max_pages=0, max_depth=-3)
    assert backend.calls[-1] == ("site", "https://example.com", 1, 0)


def test_crawl_site_raises_when_no_page_works():
    backend = FakeBackend(site={"pages": [], "errors": ["https://example.com: robots.txt disallows this page"]})
    with pytest.raises(CrawlError, match="robots.txt"):
        Crawl4AITool(backend=backend).crawl_site("https://example.com")


# ---------------------------------------------------------------------------
# Classifier, execution engine, orchestrator
# ---------------------------------------------------------------------------
def test_crawl_actions_are_green_and_need_no_approval():
    classifier = ActionClassifier()
    for act in (
        action("crawl_page", url="https://example.com"),
        action("crawl_site", url="https://example.com", max_pages=3),
    ):
        decision = classifier.classify(act)
        assert decision.risk == RiskLevel.GREEN
        assert decision.allowed is True
        assert decision.requires_approval is False


def test_execution_engine_crawl_page_fences_page_text_and_needs_no_crawler_window():
    backend = FakeBackend()
    engine = ExecutionEngine(crawler=Crawl4AITool(backend=backend))

    result = engine.execute(action("crawl_page", url="https://example.com"))

    assert result.success is True
    assert "Example Domain" in result.observation
    assert '<untrusted source="crawl4ai_page">' in result.observation
    assert result.data["url"] == "https://example.com"
    assert backend.calls[0][0] == "page"


def test_execution_engine_crawl_site_lists_pages_and_limits_text():
    backend = FakeBackend(
        site={
            "pages": [
                {"url": "https://example.com/", "title": "Home", "text": "X" * 9000, "depth": 0},
                {"url": "https://example.com/b", "title": "Second", "text": "Y" * 9000, "depth": 1},
            ],
            "errors": [],
        }
    )
    engine = ExecutionEngine(crawler=Crawl4AITool(backend=backend))

    result = engine.execute(action("crawl_site", url="https://example.com", max_pages=2, max_depth=1))

    assert result.success is True
    assert result.data["count"] == 2
    assert '[1] Home - https://example.com/' in result.observation
    assert '[2] Second - https://example.com/b' in result.observation
    assert len(result.observation) < 12000


def test_execution_engine_reports_crawl_error_without_crashing():
    engine = ExecutionEngine(crawler=Crawl4AITool(backend=FakeBackend(available=False)))

    result = engine.execute(action("crawl_page", url="https://example.com"))

    assert result.success is False
    assert "not installed" in result.error


def test_execution_engine_reports_missing_crawler_session():
    result = ExecutionEngine().execute(action("crawl_page", url="https://example.com"))
    assert result.success is False
    assert "not available" in result.error


def test_orchestrator_runs_crawl_task_without_screenshot_request(env):
    backend = FakeBackend(
        site={
            "pages": [
                {"url": "https://example.com/", "title": "Home", "text": "Job one: Python developer", "depth": 0}
            ],
            "errors": [],
        }
    )
    planner = FakePlanner(
        [
            action("crawl_site", url="https://example.com", max_pages=3),
            action("finish", summary="Read the job page."),
        ]
    )
    interpreter = FakeInterpreter(goal="Read job posts on example.com", category="browser", involves_ui=False)
    engine = ExecutionEngine(crawler=Crawl4AITool(backend=backend))
    consent_requests: list[dict] = []
    orch = make_orchestrator(
        env,
        planner=planner,
        interpreter=interpreter,
        engine=engine,
        consent_handler=lambda request: consent_requests.append(request) or False,
    )
    events = collect_events(orch)

    result = orch.run_task("Read the job posts on https://example.com")

    assert result["status"] == "completed"
    assert consent_requests == []
    assert all(shot is None for shot in planner.screenshots)
    assert any(
        e["kind"] == "action_result" and e.get("success") and "Job one: Python developer" in e.get("observation", "")
        for e in events
    )
    task = env.history.get_task(result["task_id"])
    assert [s["action_type"] for s in task["steps"]] == ["crawl_site"]
    assert task["steps"][0]["success"] == 1 and task["steps"][0]["verified"] == 1


def test_firefox_task_blocks_crawl_actions():
    assert Orchestrator._browser_mismatch(action("crawl_page", url="https://example.com"), True)
    assert Orchestrator._browser_mismatch(action("crawl_site", url="https://example.com"), True)
    assert Orchestrator._browser_mismatch(action("crawl_page", url="https://example.com"), False) == ""


def test_action_types_and_prompt_catalog_include_crawler():
    from ai.prompt_manager import PromptManager

    assert ActionType.CRAWL_PAGE.value == "crawl_page"
    assert ActionType.CRAWL_SITE.value == "crawl_site"
    system = PromptManager().next_action_system()
    assert "crawl_page" in system and "crawl_site" in system
    assert "robots.txt" in system
