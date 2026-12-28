"""Computer layer tests: input gates, privacy, capture validation, documents, UIA."""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest
from PIL import Image

from agent.execution_engine import ExecutionEngine
from computer import documents
from computer import window_manager as wm
from computer.application_detector import AppNotFoundError, ApplicationDetector
from computer.documents import DocumentError
from computer.input_controller import InputBlockedError, InputController
from computer.privacy_manager import PrivacyManager, is_sensitive_title
from computer.screen_capture import ScreenCapturer
from computer.window_manager import WindowInfo
from safety.emergency_stop import EMERGENCY_STOP


# ---------------------------------------------------------------------------
# Input gates
# ---------------------------------------------------------------------------
def test_input_refuses_when_emergency_stop_is_active(monkeypatch):
    typed: list[str] = []
    clicked: list[tuple] = []
    monkeypatch.setattr("computer.input_controller.keyboard.type_text", typed.append)
    monkeypatch.setattr("computer.input_controller.mouse.click", lambda *a, **k: clicked.append((a, k)))
    controller = InputController(EMERGENCY_STOP)
    EMERGENCY_STOP.trigger("test")

    with pytest.raises(InputBlockedError):
        controller.type_text("hello")
    with pytest.raises(InputBlockedError):
        controller.press_keys("enter")
    with pytest.raises(InputBlockedError):
        controller.click(10, 10)
    with pytest.raises(InputBlockedError):
        controller.wait(0.2)
    assert typed == []
    assert clicked == []


def _win(hwnd=1, class_name="Notepad", elevated=False):
    return WindowInfo(
        hwnd=hwnd,
        title="Untitled - Notepad",
        class_name=class_name,
        pid=10,
        process_name="notepad.exe",
        left=0,
        top=0,
        right=100,
        bottom=100,
        elevated=elevated,
    )


def test_input_refuses_protected_windows(monkeypatch):
    tray = _win(hwnd=7, class_name="Shell_TrayWnd")
    monkeypatch.setattr("computer.input_controller.wm.get_window_info", lambda hwnd: tray)
    controller = InputController(EMERGENCY_STOP)
    with pytest.raises(InputBlockedError) as excinfo:
        controller.check_window(7)
    assert "protected" in str(excinfo.value).lower()


def test_input_refuses_elevated_windows(monkeypatch):
    admin = _win(hwnd=8, elevated=True)
    monkeypatch.setattr("computer.input_controller.wm.get_window_info", lambda hwnd: admin)
    controller = InputController(EMERGENCY_STOP)
    with pytest.raises(InputBlockedError) as excinfo:
        controller.check_window(8)
    assert "administrator" in str(excinfo.value).lower()


def test_input_stops_when_focus_changed(monkeypatch):
    typed: list[str] = []
    monkeypatch.setattr("computer.input_controller.keyboard.type_text", typed.append)
    monkeypatch.setattr("computer.input_controller.wm.get_active_window", lambda: _win(hwnd=99))
    controller = InputController(EMERGENCY_STOP)

    with pytest.raises(InputBlockedError) as excinfo:
        controller.type_text("secret", expected_hwnd=424242)
    assert "focus changed" in str(excinfo.value).lower()
    assert typed == []


def test_input_sends_text_when_focus_matches(monkeypatch):
    typed: list[str] = []
    target = _win(hwnd=5)
    monkeypatch.setattr("computer.input_controller.keyboard.type_text", typed.append)
    monkeypatch.setattr("computer.input_controller.wm.get_active_window", lambda: target)
    monkeypatch.setattr("computer.input_controller.wm.get_window_info", lambda hwnd: target)
    controller = InputController(EMERGENCY_STOP)

    controller.type_text("hello world", expected_hwnd=5)
    assert typed == ["hello world"]


def _engine_win(hwnd, title, process="demo.exe"):
    return WindowInfo(
        hwnd=hwnd, title=title, class_name="DemoClass", pid=1, process_name=process,
        left=0, top=0, right=800, bottom=600,
    )


def test_engine_never_types_into_its_own_window_and_reuses_last_app_window(monkeypatch):
    from models.actions import Action, ActionType

    auren = _engine_win(1, "Auren — Universal AI Computer Operator", "python.exe")
    app = _engine_win(2, "Inbox — Mozilla Firefox", "firefox.exe")
    typed: list[str] = []
    focused: list[int] = []
    active = {"value": auren}
    monkeypatch.setattr(wm, "get_active_window", lambda: active["value"])
    monkeypatch.setattr(wm, "get_window_info", lambda hwnd: {1: auren, 2: app}.get(hwnd))
    monkeypatch.setattr(wm, "find_windows", lambda **k: [app])

    def fake_focus(hwnd, wait_seconds=2.0):
        focused.append(hwnd)
        active["value"] = app
        return True

    monkeypatch.setattr(wm, "focus_window", fake_focus)
    monkeypatch.setattr("computer.keyboard.type_text", typed.append)

    engine = ExecutionEngine()
    res = engine.execute(Action(type=ActionType.FOCUS_WINDOW, target="Firefox"))
    assert res.success, res.error

    # The user clicked Allow in Auren, so Auren's own window is now in front.
    active["value"] = auren
    res = engine.execute(Action(type=ActionType.TYPE_TEXT, target="", params={"text": "hello"}))
    assert res.success, res.error
    assert "Inbox" in res.message
    assert "Auren" not in res.message
    assert 2 in focused
    assert typed == ["hello"]


def test_engine_refuses_input_when_only_its_own_window_is_open(monkeypatch):
    from models.actions import Action, ActionType

    auren = _engine_win(1, "Auren — Universal AI Computer Operator", "python.exe")
    typed: list[str] = []
    monkeypatch.setattr(wm, "get_active_window", lambda: auren)
    monkeypatch.setattr(wm, "get_window_info", lambda hwnd: auren if hwnd == 1 else None)
    monkeypatch.setattr(
        wm,
        "find_windows",
        lambda title_contains=None, **k: [auren] if title_contains and "auren" in title_contains.lower() else [],
    )
    monkeypatch.setattr(wm, "focus_window", lambda hwnd, wait_seconds=2.0: True)
    monkeypatch.setattr("computer.keyboard.type_text", typed.append)

    engine = ExecutionEngine()
    res = engine.execute(Action(type=ActionType.TYPE_TEXT, target="", params={"text": "secret"}))
    assert not res.success
    assert "own window" in (res.error or "").lower()
    assert typed == []

    res = engine.execute(Action(type=ActionType.PRESS_KEYS, target="Auren", params={"keys": "enter"}))
    assert not res.success
    assert "own window" in (res.error or "").lower()


def test_press_keys_rejects_text_and_urls(monkeypatch):
    from models.actions import Action, ActionType

    engine = ExecutionEngine()
    res = engine.execute(
        Action(type=ActionType.PRESS_KEYS, target="Firefox", params={"keys": "https://mail.google.com/mail/u/0/#inbox,enter"})
    )
    assert not res.success
    assert "key names only" in (res.error or "")
    assert "type_text" in (res.error or "")


def test_click_outside_window_bounds_is_refused(monkeypatch):
    clicked: list[tuple] = []
    target = _win(hwnd=5)  # bounds 0,0,100,100
    monkeypatch.setattr("computer.input_controller.mouse.click", lambda *a, **k: clicked.append((a, k)))
    monkeypatch.setattr("computer.input_controller.wm.get_active_window", lambda: target)
    monkeypatch.setattr("computer.input_controller.wm.get_window_info", lambda hwnd: target)
    controller = InputController(EMERGENCY_STOP)

    with pytest.raises(InputBlockedError) as excinfo:
        controller.click(500, 500, expected_hwnd=5)
    assert "outside" in str(excinfo.value).lower()
    assert clicked == []

    controller.click(50, 50, expected_hwnd=5)
    assert len(clicked) == 1


# ---------------------------------------------------------------------------
# Privacy and capture validation
# ---------------------------------------------------------------------------
def test_privacy_sensitive_titles():
    assert is_sensitive_title("Bank - Net Banking") is True
    assert is_sensitive_title("Chrome - Incognito") is True
    assert is_sensitive_title("Sign in to your account") is True
    assert is_sensitive_title("Untitled - Notepad") is False
    manager = PrivacyManager()
    assert manager.is_sensitive_title("MyBank - Net Banking") is True
    assert manager.is_sensitive_title("Quarterly report - Excel") is False


def test_privacy_redacts_secrets_and_masks_regions():
    text = "password: hunter2 card 4111111111111111 key AIzaSyAAAAAAAAAAAAAAAAAAAAAAAA"
    redacted = PrivacyManager.redact_text(text)
    assert "hunter2" not in redacted
    assert "4111111111111111" not in redacted
    assert "AIzaSy" not in redacted
    assert "[redacted]" in redacted

    image = Image.new("RGB", (100, 100), (255, 255, 255))
    masked = PrivacyManager().mask_for_window(image, hwnd=1, regions=[(10, 10, 40, 40)])
    assert masked.getpixel((20, 20)) == (0, 0, 0)
    assert masked.getpixel((80, 80)) == (255, 255, 255)


def test_capture_validation_rejects_flat_and_small_images():
    assert ScreenCapturer.validate_image(None) is False
    assert ScreenCapturer.validate_image(Image.new("RGB", (5, 5), (255, 255, 255))) is False
    assert ScreenCapturer.validate_image(Image.new("RGB", (50, 50), (10, 10, 10))) is False

    varied = Image.new("RGB", (50, 50), (10, 10, 10))
    for x in range(25):
        varied.putpixel((x, 0), (250, 250, 250))
    assert ScreenCapturer.validate_image(varied) is True


# ---------------------------------------------------------------------------
# Documents and files
# ---------------------------------------------------------------------------
def test_documents_resolve_and_protect_system_paths():
    assert documents.resolve_path("Desktop") == documents.desktop_dir().resolve()
    with pytest.raises(DocumentError):
        documents.assert_writable_path(Path("C:/Windows/System32/auren-test.txt"))
    with pytest.raises(DocumentError):
        documents.resolve_path("")


def test_documents_text_roundtrip_and_find(tmp_path):
    folder = documents.create_folder(tmp_path / "notes")
    assert folder.is_dir()

    target = documents.write_text_file(folder / "shopping.txt", "milk\neggs")
    assert target.read_text(encoding="utf-8") == "milk\neggs"
    assert documents.read_document(target) == "milk\neggs"

    found = documents.find_files(query="shopping", directory=tmp_path, extensions=["txt"])
    assert [f["name"] for f in found] == ["shopping.txt"]
    assert found[0]["path"] == str(target.resolve())

    listing = documents.list_dir(tmp_path)
    assert any(e["name"] == "notes" and e["type"] == "folder" for e in listing)


def test_documents_word_and_excel_roundtrip(tmp_path):
    docx_path = documents.create_document(tmp_path / "letter", "# Hello\n- first item\nBody text.")
    assert docx_path.suffix == ".docx" and docx_path.is_file()
    text = documents.read_document(docx_path)
    assert "Hello" in text and "first item" in text and "Body text." in text

    xlsx_path = documents.create_spreadsheet(
        tmp_path / "budget",
        [{"name": "Month", "rows": [["Item", "Cost"], ["Rent", 1200], ["=SUM(A1)", 5]]}],
    )
    assert xlsx_path.suffix == ".xlsx" and xlsx_path.is_file()
    sheet_text = documents.read_document(xlsx_path)
    assert "Item" in sheet_text and "Rent" in sheet_text and "1200" in sheet_text

    import openpyxl

    wb = openpyxl.load_workbook(str(xlsx_path))
    try:
        ws = wb["Month"]
        assert ws["A1"].value == "Item"
        # Text that looks like a formula is stored as plain text, not a formula.
        assert ws["A3"].value == "'=SUM(A1)"
    finally:
        wb.close()


def test_documents_move_rename_delete(tmp_path):
    original = tmp_path / "draft.txt"
    original.write_text("draft", encoding="utf-8")

    moved = documents.move_file(original, tmp_path / "archive.txt")
    assert moved.name == "archive.txt" and moved.is_file() and not original.exists()

    renamed = documents.rename_file(moved, "final.txt")
    assert renamed.name == "final.txt" and renamed.is_file() and not moved.exists()

    with pytest.raises(DocumentError):
        documents.rename_file(renamed, "bad/name.txt")

    documents.delete_file(renamed)
    assert not renamed.exists()
    with pytest.raises(DocumentError):
        documents.delete_file(renamed)


def test_application_detector_resolves_notepad_and_rejects_unknown():
    detector = ApplicationDetector()
    info = detector.resolve("Notepad")
    assert info.target.lower().endswith("notepad.exe")

    with pytest.raises(AppNotFoundError):
        detector.resolve("This App Does Not Exist 12345")
    with pytest.raises(AppNotFoundError):
        detector.resolve("notepad.exe && calc.exe")


def test_application_detector_knows_firefox(monkeypatch):
    from computer import application_detector as ad

    assert "Firefox" in ad.KNOWN_APPS
    firefox = r"C:\Program Files\Mozilla Firefox\firefox.exe"
    monkeypatch.setattr(
        ad, "_expand", lambda pattern: [Path(firefox)] if "firefox" in pattern.lower() else []
    )
    monkeypatch.setattr(
        ad.shutil, "which", lambda name: firefox if name.lower() == "firefox.exe" else None
    )
    detector = ad.ApplicationDetector()
    for name in ("Firefox", "firefox", "Mozilla Firefox"):
        info = detector.resolve(name)
        assert info.kind == "exe"
        assert info.target.lower().endswith("firefox.exe")


def test_application_detector_knows_freebuff(monkeypatch):
    from computer import application_detector as ad

    assert "FreeBuff" in ad.KNOWN_APPS
    exe = r"C:\Users\me\AppData\Local\Programs\@codebufffreebuff-desktop\Freebuff.exe"
    monkeypatch.setattr(
        ad, "_expand", lambda pattern: [Path(exe)] if "freebuff" in pattern.lower() else []
    )
    monkeypatch.setattr(ad.shutil, "which", lambda name: None)
    detector = ad.ApplicationDetector()
    for name in ("FreeBuff", "Freebuff", "freebuff.exe", "FreeBuff Desktop"):
        info = detector.resolve(name)
        assert info.kind == "exe"
        assert info.target.lower().endswith("freebuff.exe")
    assert detector.title_hint("FreeBuff") == "Freebuff"
    assert detector.exe_name("FreeBuff").lower() == "freebuff.exe"


def test_application_detector_unknown_app_via_start_menu_shortcut(monkeypatch):
    from computer import application_detector as ad

    shortcut = Path(r"C:\Users\me\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\OmniRush Box.lnk")
    monkeypatch.setattr(ad.shutil, "which", lambda name: None)
    monkeypatch.setattr(
        ad, "_start_menu_shortcut", lambda name: shortcut if name.strip().lower() == "omnirush box" else None
    )
    detector = ad.ApplicationDetector()
    info = detector.resolve("OmniRush Box")
    assert info.kind == "shortcut"
    assert info.target == str(shortcut)
    info = detector.resolve("omnirush box.exe")
    assert info.kind == "shortcut"
    with pytest.raises(ad.AppNotFoundError):
        detector.resolve("This App Does Not Exist 12345")
    with pytest.raises(ad.AppNotFoundError):
        detector.resolve("..\\evil")


# ---------------------------------------------------------------------------
# Real UI Automation test against a PySide6 helper window
# ---------------------------------------------------------------------------
@pytest.mark.skipif(sys.platform != "win32", reason="Windows UI Automation only")
def test_ui_automation_drives_real_qt_window():
    helper = Path(__file__).parent / "helpers" / "qt_target.py"
    proc = subprocess.Popen([sys.executable, str(helper)], cwd=str(Path(__file__).parent))
    try:
        target = None
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            matches = wm.find_windows(title_contains="Auren Test Target")
            if matches and not matches[0].elevated:
                target = matches[0]
                break
            time.sleep(0.25)
        if target is None:
            pytest.skip("The PySide6 helper window did not appear in time")
        hwnd = target.hwnd

        engine = ExecutionEngine()
        if not engine.ui.available():
            pytest.skip("UI Automation is not available on this machine")

        from models.actions import Action, ActionType

        focused = engine.execute(Action(type=ActionType.FOCUS_WINDOW, target="Auren Test Target"))
        assert focused.success, focused.error or focused.message

        list_deadline = time.monotonic() + 5.0
        controls: list[dict] = []
        while time.monotonic() < list_deadline:
            controls = engine.ui.list_controls(hwnd)
            if any(c.get("automation_id") == "nameEdit" for c in controls):
                break
            time.sleep(0.2)
        # Qt prefixes automation ids with the class path (e.g. QApplication.QWidget.nameEdit).
        auto_ids = {str(c.get("automation_id", "")) for c in controls}
        assert any(aid.endswith("nameEdit") for aid in auto_ids), controls

        engine.ui.set_text(hwnd, "Buffy", name="Your name", control_type="edit")
        engine.ui.click_control(hwnd, name="Greet", control_type="button")

        result_text = ""
        result_deadline = time.monotonic() + 5.0
        while time.monotonic() < result_deadline:
            result_text = engine.ui.read_window_text(hwnd)
            if "Hello, Buffy!" in result_text:
                break
            time.sleep(0.2)
        assert "Hello, Buffy!" in result_text, result_text
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


def test_store_whatsapp_resolves_to_appx_and_launches_through_shell(monkeypatch):
    from computer import application_detector as ad

    monkeypatch.setattr(ad, "_expand", lambda pattern: [])
    monkeypatch.setattr(ad.shutil, "which", lambda name: None)
    monkeypatch.setattr(ad, "_app_paths_registry", lambda name: None)
    monkeypatch.setattr(ad, "_start_menu_shortcut", lambda name: None)
    monkeypatch.setattr(ad, "_store_app_id", lambda name: "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App")
    detector = ad.ApplicationDetector()
    info = detector.resolve("WhatsApp")
    assert info.kind == "appx"
    assert info.target.endswith("!App")
    popen_calls = []
    monkeypatch.setattr(ad.subprocess, "Popen", lambda args, **kwargs: popen_calls.append(args))
    detector.launch("WhatsApp")
    assert popen_calls[0][0] == "explorer.exe"
    assert popen_calls[0][1].startswith("shell:AppsFolder\\")
