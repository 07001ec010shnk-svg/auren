"""Application wiring, logging and the CLI/GUI entry point for Auren."""
from __future__ import annotations

import argparse
import json
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from agent.execution_engine import ExecutionEngine
from agent.orchestrator import Orchestrator
from ai.gemini_client import GeminiClient
from ai.model_manager import ModelManager, check_gemini
from app.config import Config, load_config, validate_required
from browser.browser_manager import BrowserManager
from browser.crawl4ai_tool import Crawl4AITool
from computer.application_detector import ApplicationDetector
from computer.input_controller import InputController
from computer.privacy_manager import PrivacyManager
from computer.screen_capture import ScreenCapturer
from computer.ui_automation import UIAutomation
from computer.user_activity import UserActivityMonitor
from integrations.email import EmailIntegration
from integrations.whatsapp import WhatsAppIntegration
from integrations.wispr_flow import WisprFlowIntegration
from safety.approval_manager import ApprovalManager
from safety.emergency_stop import EMERGENCY_STOP
from safety.policy_engine import PolicyEngine
from storage.artifact_manager import ArtifactManager
from storage.database import Database
from storage.history_manager import HistoryManager
from storage.playbooks import PlaybookStore
from storage.settings_manager import SettingsManager

log = logging.getLogger("auren")


def setup_logging(data_dir: Path, console: bool = True) -> None:
    """Rotating file log in the data folder. Secrets are never logged."""
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not any(getattr(h, "_auren_file", False) for h in root.handlers):
        try:
            data_dir.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                data_dir / "auren.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
            )
            handler.setFormatter(formatter)
            handler._auren_file = True  # type: ignore[attr-defined]
            root.addHandler(handler)
        except Exception:
            pass
    if console and not any(getattr(h, "_auren_console", False) for h in root.handlers):
        stream = logging.StreamHandler(sys.stderr)
        stream.setFormatter(formatter)
        stream.setLevel(logging.WARNING)
        stream._auren_console = True  # type: ignore[attr-defined]
        root.addHandler(stream)


def build_services(config: Config, enable_hotkey: bool = True, enable_takeover: bool = True) -> SimpleNamespace:
    """Create all long-lived Auren services in dependency order."""
    data_dir = Path(config.data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)

    db = Database(data_dir / "auren.db")
    settings = SettingsManager(db)
    retention = int(settings.get("retention_days", config.history_retention_days) or 0)
    history = HistoryManager(db, retention_days=retention)
    artifacts = ArtifactManager(data_dir)
    privacy = PrivacyManager()
    detector = ApplicationDetector()
    input_controller = InputController(EMERGENCY_STOP)
    ui = UIAutomation(input_controller, EMERGENCY_STOP)
    crawler = Crawl4AITool()
    browser = BrowserManager(profile_dir=data_dir / "browser_profile", crawler=crawler)
    whatsapp = WhatsAppIntegration(browser, input_controller, apps=detector, ui=ui)
    email = EmailIntegration(browser)
    playbooks = PlaybookStore(data_dir / "playbooks.json")
    engine = ExecutionEngine(
        input_controller=input_controller,
        apps=detector,
        ui=ui,
        browser=browser,
        crawler=crawler,
        whatsapp=whatsapp,
        email=email,
        playbooks=playbooks,
    )
    approvals = ApprovalManager(ttl_seconds=config.approval_ttl_seconds)
    policy = PolicyEngine(approval_manager=approvals, emergency_stop=EMERGENCY_STOP, settings=settings)
    wispr = WisprFlowIntegration()
    capturer = ScreenCapturer(privacy)
    activity = UserActivityMonitor() if enable_takeover else None
    orchestrator = Orchestrator(
        config=config,
        history=history,
        settings=settings,
        engine=engine,
        policy=policy,
        capturer=capturer,
        emergency_stop=EMERGENCY_STOP,
        activity=activity,
    )
    # The user input watcher starts only while a task runs (see Orchestrator).
    if enable_hotkey:
        EMERGENCY_STOP.start_hotkey_listener()
    return SimpleNamespace(
        config=config,
        db=db,
        history=history,
        settings=settings,
        artifacts=artifacts,
        privacy=privacy,
        detector=detector,
        input=input_controller,
        ui=ui,
        browser=browser,
        crawler=crawler,
        whatsapp=whatsapp,
        email=email,
        engine=engine,
        policy=policy,
        wispr=wispr,
        capturer=capturer,
        playbooks=playbooks,
        activity=activity,
        orchestrator=orchestrator,
        emergency=EMERGENCY_STOP,
    )


# --------------------------------------------------------------------------
# CLI helpers
# --------------------------------------------------------------------------
def _print_model_list(config: Config) -> int:
    client = GeminiClient(
        api_key=config.gemini_api_key,
        model=config.gemini_model,
        fallback_models=config.gemini_fallback_models,
        timeout_seconds=config.timeout_seconds,
        max_retries=config.max_retries,
        max_output_tokens=config.max_output_tokens,
    )
    manager = ModelManager(client, config.gemini_model, config.gemini_fallback_models)
    try:
        models = client.list_models()
    except Exception as exc:
        print(f"Could not list models: {exc}")
        return 1
    usable = [m["name"] for m in models if manager.is_chat_capable(m)]
    configured = [config.gemini_model, *config.gemini_fallback_models]
    print("Configured models:", ", ".join(configured))
    print("Usable models for this key:")
    for name in usable:
        marker = "  (configured)" if name in configured else ""
        print(f"  - {name}{marker}")
    return 0


def _run_headless(config: Config, text: str) -> int:
    setup_logging(config.data_dir)
    services = build_services(config, enable_hotkey=False, enable_takeover=False)

    def _on_event(ev: dict[str, Any]) -> None:
        kind = ev.get("kind")
        if kind == "plan":
            for step in (ev.get("plan") or {}).get("steps", []):
                print(f"  plan: {step.get('id')}. {step.get('description')}")
        elif kind == "action_selected":
            print(f"  next: {ev.get('description')}")
        elif kind == "action_result":
            mark = "OK" if ev.get("success") else "FAIL"
            print(f"    [{mark}] {ev.get('summary', '')[:300]}")
        elif kind == "approval_required":
            request = ev.get("request", {})
            answer = input(
                f"\nAPPROVAL NEEDED: {request.get('title')}\n{request.get('content', '')[:600]}\n"
                "Approve? [y/N]: "
            ).strip().lower()
            services.orchestrator.submit_approval(request.get("id", ""), answer in ("y", "yes"))
        elif kind == "question":
            answer = input(f"\nAuren asks: {ev.get('question')}\nYour answer: ")
            services.orchestrator.submit_user_reply(answer)
        elif kind == "blocked":
            print("BLOCKED:", ev.get("message") or ev.get("reason"))
        elif kind == "screenshot_consent_required":
            services.orchestrator.submit_screenshot_consent(ev.get("request_id", ""), False)
        elif kind == "finished":
            print(f"\n[{ev.get('status', '').upper()}] {ev.get('summary', '')}")

    services.orchestrator.subscribe(_on_event)
    try:
        result = services.orchestrator.run_task(text)
    finally:
        try:
            services.browser.close()
        except Exception:
            pass
        try:
            services.db.close()
        except Exception:
            pass
    return 0 if result.get("status") == "completed" else 1


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(prog="Auren", description="Auren — universal AI computer operator for Windows")
    parser.add_argument("--check", action="store_true", help="Validate configuration and test the Gemini connection")
    parser.add_argument("--list-models", action="store_true", help="List Gemini models usable with your key")
    parser.add_argument("--task", metavar="TEXT", help="Run one task without the window (asks in the console)")
    args = parser.parse_args(argv)

    config = load_config()
    setup_logging(Path(config.data_dir))
    errors = validate_required(config)

    if args.check:
        if errors:
            for error in errors:
                print("CONFIG ERROR:", error)
            return 2
        from ai.provider_factory import check_ai

        report = check_ai(config)
        safe_report = {
            k: report.get(k)
            for k in ("ok", "provider", "model", "available_count", "warnings", "fallbacks", "error")
        }
        safe_report["gemini_ok"] = bool((report.get("gemini") or {}).get("ok"))
        safe_report["gemini_error"] = (report.get("gemini") or {}).get("error")
        try:
            from browser.crawl4ai_tool import Crawl4AITool

            crawler_ok = Crawl4AITool().available()
            crawler_error = "" if crawler_ok else "Crawl4AI is not installed."
        except Exception as exc:
            crawler_ok = False
            crawler_error = f"{type(exc).__name__}: {exc}"[:200]
        safe_report["crawler_ok"] = crawler_ok
        if crawler_error:
            safe_report["crawler_error"] = crawler_error
        print(json.dumps(safe_report, indent=2, ensure_ascii=False))
        if report.get("ok"):
            print(f"AI connection OK ({report.get('provider')}: {report.get('model')}).")
        return 0 if report.get("ok") else 1

    if args.list_models:
        if errors:
            for error in errors:
                print("CONFIG ERROR:", error)
            return 2
        return _print_model_list(config)

    if args.task:
        from agent.quick_commands import match_quick_command

        quick_ok = match_quick_command(args.task) is not None
        blocking = [
            e for e in errors
            if not (quick_ok and e.startswith("Gemini API key is missing"))
        ]
        if blocking:
            for error in blocking:
                print("CONFIG ERROR:", error)
            return 2
        return _run_headless(config, args.task)

    # GUI
    import time

    started = time.monotonic()

    def _mark(step: str) -> None:
        log.info("Startup: %s at %.1f s", step, time.monotonic() - started)

    from PySide6.QtWidgets import QApplication

    from app.main_window import MainWindow
    from app.theme import apply_theme

    _mark("imports done")
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Auren")
    app.setOrganizationName("Auren")
    apply_theme(app)
    _mark("Qt ready")

    services = build_services(config, enable_hotkey=True)
    try:
        services.history.close_stale_tasks()
    except Exception:
        pass
    _mark("services ready")
    window = MainWindow(services, config_errors=errors)
    _mark("window built")
    window.showMaximized()
    _mark("window shown")
    try:
        return app.exec()
    finally:
        try:
            services.browser.close()
        except Exception:
            pass
        try:
            services.db.close()
        except Exception:
            pass
        EMERGENCY_STOP.stop_hotkey_listener()


if __name__ == "__main__":
    raise SystemExit(main())
