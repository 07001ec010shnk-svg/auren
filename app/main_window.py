"""Auren main window — PySide6 desktop UI."""
from __future__ import annotations

import html
import io
import os
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QMenu,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QStyle,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ai.model_manager import check_gemini
from agent.quick_commands import match_quick_command
from app.config import APP_NAME, delete_stored_api_key, store_api_key
from app.hotkeys import TALK_HOTKEY, GlobalHotkeys
from app.navigation import NavigationBar
from app.notifications import confirm, show_toast
from app.overlay import LiveOverlay
from app.setup_dialog import SetupDialog
from app.theme import COLORS
from computer import voice
from computer import window_manager as wm
from computer.recorder import TeachRecorder
from storage.playbooks import describe_steps

EXAMPLES = (
    "Open Notepad and type a short meeting note",
    "Find PDFs in Downloads and list them",
    "Read a document and create an Excel summary on my Desktop",
    "Open Chrome and search for the latest AI news",
    "Fix a bug in a Python file and run its tests",
)

PAGE_TITLES = {
    "home": "Home",
    "assistant": "Assistant",
    "computer": "Computer",
    "history": "History",
    "safety": "Safety",
    "settings": "Settings",
}

_STATUS_LABELS = {
    "pending": "Starting",
    "running": "Working",
    "waiting_approval": "Waiting for approval",
    "waiting_user": "Waiting for your answer",
    "paused": "Paused",
    "completed": "Completed",
    "failed": "Failed",
    "stopped": "Stopped",
    "blocked": "Blocked",
    "ready": "Ready",
}
_STATUS_STATES = {
    "completed": "success",
    "failed": "danger",
    "blocked": "danger",
    "stopped": "warning",
    "waiting_approval": "warning",
    "waiting_user": "warning",
    "paused": "warning",
}
_STATUS_COLORS = {
    "running": COLORS["accent_strong"],
    "paused": COLORS["warning"],
    "waiting_approval": COLORS["warning"],
    "waiting_user": COLORS["warning"],
    "completed": COLORS["success"],
    "failed": COLORS["danger"],
    "blocked": COLORS["danger"],
    "stopped": COLORS["warning"],
}


class _Bridge(QObject):
    event = Signal(dict)
    hotkey_open = Signal()
    hotkey_talk = Signal()


class WorkerThread(QThread):
    done = Signal(object)

    def __init__(self, fn, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:  # noqa: D401
        try:
            result = self._fn()
        except Exception as exc:
            result = {"ok": False, "error": str(exc)}
        self.done.emit(result)


def make_card(object_name: str = "card") -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setObjectName(object_name)
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(18, 16, 18, 16)
    layout.setSpacing(10)
    return frame, layout


def make_label(text: str, object_name: str = "") -> QLabel:
    label = QLabel(text)
    if object_name:
        label.setObjectName(object_name)
    return label


def set_pill_state(pill: QLabel, state: str = "") -> None:
    pill.setProperty("state", state)
    pill.style().unpolish(pill)
    pill.style().polish(pill)


def pil_to_pixmap(image: Any) -> QPixmap:
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, "PNG")
    pixmap = QPixmap()
    pixmap.loadFromData(buffer.getvalue(), "PNG")
    return pixmap


def _fmt_time(iso: str) -> str:
    return (iso or "").replace("T", " ")[:16]


class MainWindow(QMainWindow):
    def __init__(self, services: Any, config_errors: list[str] | None = None) -> None:
        super().__init__()
        self.services = services
        self.config_errors = list(config_errors or [])
        self.orchestrator = services.orchestrator
        self.setWindowTitle("Auren — Universal AI Computer Operator")
        self.resize(1320, 860)
        self.setMinimumSize(1160, 760)

        self._approval_request: dict[str, Any] | None = None
        self._approval_deadline: float = 0.0
        self._consent_request_id: str | None = None
        self._busy = False
        self._last_task_text = ""
        self._test_thread: WorkerThread | None = None
        self._dictate_thread: WorkerThread | None = None
        self._last_status = "ready"
        self._active_toast: Any = None
        self._recorder = TeachRecorder()
        self._overlay: LiveOverlay | None = None
        self._preview_hwnd: int | None = None
        self._overlay_enabled = True

        self.bridge = _Bridge(self)
        self.bridge.event.connect(self.on_agent_event)
        self.bridge.hotkey_open.connect(self._on_open_hotkey)
        self.bridge.hotkey_talk.connect(self._on_talk_hotkey)
        self.orchestrator.subscribe(self._forward_event)

        self._build_ui()
        self._wire_signals()
        self._build_tray()
        # Ctrl+Alt+Space shows Auren; Ctrl+Alt+V starts voice input.
        self._hotkeys = GlobalHotkeys(
            lambda: self.bridge.hotkey_open.emit(),
            lambda: self.bridge.hotkey_talk.emit(),
        )
        self._hotkeys.start()
        # Wispr Flow check scans processes; it runs when Settings is opened.
        self._refresh_home()
        self._refresh_playbooks()
        self.go("home")
        if self.config_errors:
            self._append("Auren", "Gemini is not configured yet. Add your API key in Settings to start.", "warn")
            QTimer.singleShot(0, self._show_first_start_setup)

        self._computer_timer = QTimer(self)
        self._computer_timer.setInterval(3000)
        self._computer_timer.timeout.connect(self._auto_refresh_computer)
        self._computer_timer.start()

        # Live view overlay preview (never takes focus from the target app).
        self._overlay_timer = QTimer(self)
        self._overlay_timer.setInterval(350)
        self._overlay_timer.timeout.connect(self._update_overlay_preview)
        self._overlay_timer.start()
        self._approval_timer = QTimer(self)
        self._approval_timer.setInterval(1000)
        self._approval_timer.timeout.connect(self._tick_approval)
        self._teach_timer = QTimer(self)
        self._teach_timer.setInterval(400)
        self._teach_timer.timeout.connect(self._refresh_teach_status)
        self._teach_timer.start()

    # ---- event bridge -----------------------------------------------------
    def _forward_event(self, event: dict) -> None:
        # Called from the orchestrator worker thread; the signal is queued.
        self.bridge.event.emit(event)

    # ---- UI construction --------------------------------------------------
    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.nav = NavigationBar()
        outer.addWidget(self.nav)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(26, 18, 26, 18)
        right_layout.setSpacing(14)
        right_layout.addLayout(self._build_topbar())

        self.stack = QStackedWidget()
        right_layout.addWidget(self.stack, 1)
        outer.addWidget(right, 1)

        self.pages: dict[str, QWidget] = {}
        self._build_home_page()
        self._build_assistant_page()
        self._build_computer_page()
        self._build_history_page()
        self._build_safety_page()
        self._build_settings_page()
        for key, page in self.pages.items():
            self.stack.addWidget(page)

    def _build_topbar(self) -> QHBoxLayout:
        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.top_title = make_label("Home")
        self.top_title.setStyleSheet("font-size: 19px; font-weight: 700; color: #F3F6FC;")
        bar.addWidget(self.top_title)
        bar.addSpacing(8)
        self.top_status = make_label("Ready", "badge")
        bar.addWidget(self.top_status)
        self.top_status_detail = make_label("", "mutedSmall")
        self.top_status_detail.setMaximumWidth(420)
        bar.addWidget(self.top_status_detail)
        bar.addStretch(1)

        self.pause_btn = QPushButton("Pause")
        self.pause_btn.setObjectName("ghost")
        self.resume_btn = QPushButton("Resume")
        self.resume_btn.setObjectName("ghost")
        self.stop_btn = QPushButton("Stop task")
        self.stop_btn.setObjectName("ghost")
        self.emergency_btn = QPushButton("■ Emergency stop")
        self.emergency_btn.setObjectName("danger")
        self.emergency_btn.setToolTip("Stop all automation at once. Global shortcut: Ctrl + Alt + Shift + S")
        self.live_btn = QPushButton("Live view")
        self.live_btn.setObjectName("ghost")
        self.live_btn.setCheckable(True)
        self.live_btn.setChecked(True)
        self.live_btn.setToolTip("Show a small always-on-top panel with a live preview and Pause / Stop buttons.")
        for btn in (self.live_btn, self.pause_btn, self.resume_btn, self.stop_btn, self.emergency_btn):
            bar.addWidget(btn)
        self.pause_btn.setEnabled(False)
        self.resume_btn.setEnabled(False)
        self.stop_btn.setEnabled(False)
        return bar

    # ---- Home -------------------------------------------------------------
    def _build_home_page(self) -> None:
        page = QWidget()
        page.setObjectName("page")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(16)

        hero = make_label("What should I get done?", "heroTitle")
        layout.addWidget(hero)
        sub = make_label(
            "Describe a task in plain language. Auren plans it, works on your Windows apps and files, "
            "and always asks before anything risky or external.",
            "subtitle",
        )
        sub.setWordWrap(True)
        layout.addWidget(sub)
        promise = make_label(
            "Auren never makes payments. Risky steps always ask you first. Private windows are never captured.",
            "mutedSmall",
        )
        promise.setWordWrap(True)
        layout.addWidget(promise)

        self.setup_banner = make_label("", "badge")
        self.setup_banner.setWordWrap(True)
        self.setup_banner.setProperty("state", "danger")
        self.setup_banner.setStyleSheet(
            "background:#3A1D22; color:#FCA5A5; border-radius:10px; padding:10px 14px; font-weight:600;"
        )
        if self.config_errors:
            self.setup_banner.setText("Setup needed: " + " ".join(self.config_errors))
            layout.addWidget(self.setup_banner)

        input_card, input_layout = make_card("cardAccent")
        self.task_input = QPlainTextEdit()
        self.task_input.setObjectName("taskInput")
        self.task_input.setPlaceholderText("Ask Auren to do something on your computer…  (Ctrl + Enter to start)")
        self.task_input.setFixedHeight(104)
        input_layout.addWidget(self.task_input)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.voice_badge = make_label("Voice: checking…", "badge")
        row.addWidget(self.voice_badge)
        voice_note = make_label("Typed instructions always work.", "mutedSmall")
        row.addWidget(voice_note)
        row.addStretch(1)
        self.dictate_btn = QPushButton("Focus box for dictation")
        self.dictate_btn.setObjectName("ghost")
        self.dictate_btn.setToolTip("Places the cursor in the task box. Start Wispr Flow with your own shortcut to dictate.")
        row.addWidget(self.dictate_btn)
        self.mic_btn = QPushButton("🎤 Speak task")
        self.mic_btn.setObjectName("ghost")
        self.mic_btn.setToolTip("Listen once with the Windows speech recognizer and put your words in the task box.")
        row.addWidget(self.mic_btn)
        self.send_btn = QPushButton("Start task   ⏎")
        self.send_btn.setObjectName("primary")
        row.addWidget(self.send_btn)
        input_layout.addLayout(row)
        self.plan_only_check = QCheckBox("Plan only — show the plan and click nothing")
        self.plan_only_check.setToolTip("Auren makes the plan, shows it, and runs no actions. Turn it off to let Auren work.")
        input_layout.addWidget(self.plan_only_check)
        layout.addWidget(input_card)

        examples_card, examples_layout = make_card()
        examples_layout.addWidget(make_label("Try one of these", "sectionTitle"))
        grid = QGridLayout()
        grid.setSpacing(8)
        for index, example in enumerate(EXAMPLES):
            chip = QPushButton(example)
            chip.setObjectName("chip")
            chip.setCursor(Qt.PointingHandCursor)
            chip.clicked.connect(lambda _checked=False, text=example: self._use_example(text))
            grid.addWidget(chip, index // 2, index % 2)
        examples_layout.addLayout(grid)
        layout.addWidget(examples_card)

        current_card, current_layout = make_card()
        head = QHBoxLayout()
        head.addWidget(make_label("Current task", "sectionTitle"))
        head.addStretch(1)
        self.home_status = make_label("Ready", "badge")
        head.addWidget(self.home_status)
        current_layout.addLayout(head)
        self.home_task_label = make_label("No task is running.", "muted")
        self.home_task_label.setWordWrap(True)
        current_layout.addWidget(self.home_task_label)
        self.home_progress = QProgressBar()
        self.home_progress.setRange(0, 100)
        self.home_progress.setValue(0)
        self.home_progress.setTextVisible(False)
        self.home_progress.setFixedHeight(10)
        current_layout.addWidget(self.home_progress)
        layout.addWidget(current_card)

        recent_card, recent_layout = make_card()
        recent_head = QHBoxLayout()
        recent_head.addWidget(make_label("Recent activity", "sectionTitle"))
        recent_head.addStretch(1)
        open_history = QPushButton("Open history")
        open_history.setObjectName("ghost")
        open_history.clicked.connect(lambda: self.go("history"))
        recent_head.addWidget(open_history)
        recent_layout.addLayout(recent_head)
        self.recent_list = QListWidget()
        self.recent_list.setMaximumHeight(140)
        recent_layout.addWidget(self.recent_list)
        layout.addWidget(recent_card)

        teach_card, teach_layout = make_card()
        teach_layout.addWidget(make_label("Teach mode (record a task once, run it later)", "sectionTitle"))
        teach_note = make_label(
            "Press Start recording, do the task once in the other app, then press Stop and save. "
            "Auren records mouse clicks, typed text and key shortcuts only while you record. "
            "Do not type passwords during recording. Each run needs your approval.",
            "mutedSmall",
        )
        teach_note.setWordWrap(True)
        teach_layout.addWidget(teach_note)
        teach_row = QHBoxLayout()
        self.teach_start_btn = QPushButton("● Start recording")
        self.teach_start_btn.setObjectName("ghost")
        self.teach_stop_btn = QPushButton("■ Stop and save")
        self.teach_stop_btn.setObjectName("primary")
        self.teach_stop_btn.setEnabled(False)
        self.teach_status = make_label("Not recording.", "mutedSmall")
        teach_row.addWidget(self.teach_start_btn)
        teach_row.addWidget(self.teach_stop_btn)
        teach_row.addWidget(self.teach_status, 1)
        teach_layout.addLayout(teach_row)
        play_row = QHBoxLayout()
        play_row.addWidget(make_label("Saved playbooks:", "fieldLabel"))
        self.playbook_combo = QComboBox()
        self.playbook_combo.setMinimumWidth(240)
        play_row.addWidget(self.playbook_combo, 1)
        self.teach_refresh_btn = QPushButton("Refresh")
        self.teach_refresh_btn.setObjectName("ghost")
        self.teach_run_btn = QPushButton("Use in task box")
        self.teach_run_btn.setObjectName("ghost")
        self.teach_run_btn.setToolTip("Puts \"Run the saved playbook …\" in the task box. Auren asks for approval before it runs.")
        play_row.addWidget(self.teach_refresh_btn)
        play_row.addWidget(self.teach_run_btn)
        teach_layout.addLayout(play_row)
        self.playbook_info = make_label("", "mutedSmall")
        self.playbook_info.setWordWrap(True)
        teach_layout.addWidget(self.playbook_info)
        layout.addWidget(teach_card)
        layout.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(page)
        self.pages["home"] = scroll

        shortcut = QShortcut(QKeySequence("Ctrl+Return"), self.task_input)
        shortcut.setContext(Qt.WidgetShortcut)
        shortcut.activated.connect(self.submit_home_task)

    # ---- Assistant --------------------------------------------------------
    def _build_assistant_page(self) -> None:
        page = QWidget()
        page.setObjectName("page")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        top = QHBoxLayout()
        top.setSpacing(14)
        left = QVBoxLayout()
        left.setSpacing(6)
        left.addWidget(make_label("Conversation", "sectionTitle"))
        self.conversation = QTextBrowser()
        self.conversation.setOpenExternalLinks(False)
        self.conversation.setMinimumHeight(230)
        left.addWidget(self.conversation, 1)
        top.addLayout(left, 3)

        right = QVBoxLayout()
        right.setSpacing(6)
        right.addWidget(make_label("Task plan", "sectionTitle"))
        self.plan_list = QListWidget()
        self.plan_list.setMinimumHeight(150)
        right.addWidget(self.plan_list, 1)
        right.addWidget(make_label("Current action", "sectionTitle"))
        self.current_action = make_label("No action yet.", "muted")
        self.current_action.setWordWrap(True)
        self.current_action.setMinimumHeight(38)
        right.addWidget(self.current_action)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        right.addWidget(self.progress)
        top.addLayout(right, 2)
        layout.addLayout(top)

        # Approval panel
        self.approval_panel, approval_layout = make_card("approvalCard")
        approval_layout.addWidget(make_label("Approval needed", "cardTitle"))
        self.approval_title = make_label("")
        self.approval_title.setStyleSheet("font-size: 15px; font-weight: 700;")
        self.approval_title.setWordWrap(True)
        approval_layout.addWidget(self.approval_title)
        self.approval_meta = make_label("", "muted")
        self.approval_meta.setWordWrap(True)
        approval_layout.addWidget(self.approval_meta)
        self.approval_content = QPlainTextEdit()
        self.approval_content.setReadOnly(True)
        self.approval_content.setMaximumHeight(110)
        approval_layout.addWidget(self.approval_content)
        self.approval_consequences = make_label("", "mutedSmall")
        self.approval_consequences.setWordWrap(True)
        approval_layout.addWidget(self.approval_consequences)
        approval_buttons = QHBoxLayout()
        self.approve_btn = QPushButton("Approve this exact action")
        self.approve_btn.setObjectName("primary")
        self.deny_btn = QPushButton("Deny")
        self.deny_btn.setObjectName("ghost")
        approval_buttons.addWidget(self.approve_btn)
        approval_buttons.addWidget(self.deny_btn)
        approval_buttons.addStretch(1)
        self.approval_expiry = make_label("", "mutedSmall")
        approval_buttons.addWidget(self.approval_expiry)
        approval_layout.addLayout(approval_buttons)
        self.approval_panel.setVisible(False)
        layout.addWidget(self.approval_panel)

        # Screenshot consent panel
        self.consent_panel, consent_layout = make_card("consentCard")
        consent_layout.addWidget(make_label("Screenshot consent", "cardTitle"))
        self.consent_title = make_label("")
        self.consent_title.setStyleSheet("font-size: 15px; font-weight: 700;")
        self.consent_title.setWordWrap(True)
        consent_layout.addWidget(self.consent_title)
        self.consent_reason = make_label("", "muted")
        self.consent_reason.setWordWrap(True)
        consent_layout.addWidget(self.consent_reason)
        self.consent_image = make_label("", "imagePreview")
        self.consent_image.setAlignment(Qt.AlignCenter)
        self.consent_image.setMinimumHeight(180)
        self.consent_image.setMaximumHeight(250)
        consent_layout.addWidget(self.consent_image)
        consent_buttons = QHBoxLayout()
        self.allow_btn = QPushButton("Allow once and send to Gemini")
        self.allow_btn.setObjectName("primary")
        self.allow_task_btn = QPushButton("Allow for this task")
        self.allow_task_btn.setObjectName("ghost")
        self.deny_consent_btn = QPushButton("Don't send a screenshot")
        self.deny_consent_btn.setObjectName("ghost")
        consent_buttons.addWidget(self.allow_btn)
        consent_buttons.addWidget(self.allow_task_btn)
        consent_buttons.addWidget(self.deny_consent_btn)
        consent_buttons.addStretch(1)
        consent_layout.addLayout(consent_buttons)
        consent_note = make_label(
            "Only the window shown above is captured. The image is sent to Gemini only after you allow it, "
            "and it is not saved to disk. Allow for this task skips more questions until the task ends.",
            "mutedSmall",
        )
        consent_note.setWordWrap(True)
        consent_layout.addWidget(consent_note)
        self.consent_panel.setVisible(False)
        layout.addWidget(self.consent_panel)

        # Question panel
        self.question_panel, question_layout = make_card("cardAccent")
        question_layout.addWidget(make_label("Auren has a question", "cardTitle"))
        self.question_label = make_label("")
        self.question_label.setWordWrap(True)
        question_layout.addWidget(self.question_label)
        question_row = QHBoxLayout()
        self.question_edit = QLineEdit()
        self.question_edit.setPlaceholderText("Type your answer and press Enter…")
        self.question_send = QPushButton("Send answer")
        self.question_send.setObjectName("primary")
        question_row.addWidget(self.question_edit, 1)
        question_row.addWidget(self.question_send)
        question_layout.addLayout(question_row)
        self.question_panel.setVisible(False)
        layout.addWidget(self.question_panel)

        # New task and retry controls, so a finished task never locks the user out.
        new_card, new_layout = make_card("cardAccent")
        new_layout.addWidget(make_label("Start a new task", "cardTitle"))
        self.assistant_input = QPlainTextEdit()
        self.assistant_input.setObjectName("taskInput")
        self.assistant_input.setPlaceholderText("Type your next task here…  (Ctrl + Enter to start)")
        self.assistant_input.setFixedHeight(70)
        new_layout.addWidget(self.assistant_input)
        new_row = QHBoxLayout()
        self.retry_btn = QPushButton("Retry last task")
        self.retry_btn.setObjectName("ghost")
        self.retry_btn.setToolTip("Run your last task again.")
        self.retry_btn.setEnabled(False)
        self.assistant_send_btn = QPushButton("Start new task   ⏎")
        self.assistant_send_btn.setObjectName("primary")
        new_row.addWidget(self.retry_btn)
        new_row.addStretch(1)
        new_row.addWidget(self.assistant_send_btn)
        new_layout.addLayout(new_row)
        layout.addWidget(new_card)

        shortcut = QShortcut(QKeySequence("Ctrl+Return"), self.assistant_input)
        shortcut.setContext(Qt.WidgetShortcut)
        shortcut.activated.connect(self.submit_assistant_task)

        self.pages["assistant"] = page

    # ---- Computer ---------------------------------------------------------
    def _build_computer_page(self) -> None:
        page = QWidget()
        page.setObjectName("page")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        cards = QHBoxLayout()
        cards.setSpacing(12)
        active_card, active_layout = make_card()
        active_layout.addWidget(make_label("Active window", "cardTitle"))
        self.comp_active = make_label("No active window.", "muted")
        self.comp_active.setWordWrap(True)
        active_layout.addWidget(self.comp_active)
        cards.addWidget(active_card, 1)

        input_card, input_layout = make_card()
        input_layout.addWidget(make_label("Input status", "cardTitle"))
        self.comp_input = make_label("Ready. Every input is re-validated before it is sent.", "muted")
        self.comp_input.setWordWrap(True)
        input_layout.addWidget(self.comp_input)
        cards.addWidget(input_card, 1)

        browser_card, browser_layout = make_card()
        browser_layout.addWidget(make_label("Browser", "cardTitle"))
        self.comp_browser = make_label("Checking…", "muted")
        self.comp_browser.setWordWrap(True)
        browser_layout.addWidget(self.comp_browser)
        cards.addWidget(browser_card, 1)
        layout.addLayout(cards)

        header = QHBoxLayout()
        header.addWidget(make_label("Open windows", "sectionTitle"))
        header.addStretch(1)
        refresh_btn = QPushButton("Refresh")
        refresh_btn.setObjectName("ghost")
        refresh_btn.clicked.connect(self.refresh_computer)
        header.addWidget(refresh_btn)
        layout.addLayout(header)

        self.windows_table = QTableWidget(0, 5)
        self.windows_table.setHorizontalHeaderLabels(["Window", "Process", "PID", "Size", "Admin"])
        self.windows_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        for col in range(1, 5):
            self.windows_table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeToContents)
        self.windows_table.verticalHeader().setVisible(False)
        self.windows_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.windows_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.windows_table.setAlternatingRowColors(True)
        layout.addWidget(self.windows_table, 1)

        note = make_label(
            "Privacy: Auren never captures password, login or banking windows. Screenshots of other windows are "
            "captured locally and sent to Gemini only after you approve. Input is never sent to elevated windows or "
            "protected Windows surfaces.",
            "mutedSmall",
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        self.pages["computer"] = page

    # ---- History ----------------------------------------------------------
    def _build_history_page(self) -> None:
        page = QWidget()
        page.setObjectName("page")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        row = QHBoxLayout()
        self.history_search = QLineEdit()
        self.history_search.setPlaceholderText("Search task history…")
        row.addWidget(self.history_search, 1)
        refresh_btn = QPushButton("Refresh")
        refresh_btn.setObjectName("ghost")
        delete_btn = QPushButton("Delete selected")
        delete_btn.setObjectName("ghost")
        clear_btn = QPushButton("Clear history")
        clear_btn.setObjectName("ghost")
        export_btn = QPushButton("Export JSON")
        export_btn.setObjectName("ghost")
        for btn in (refresh_btn, delete_btn, clear_btn, export_btn):
            row.addWidget(btn)
        layout.addLayout(row)
        refresh_btn.clicked.connect(self.refresh_history)
        delete_btn.clicked.connect(self._delete_selected_task)
        clear_btn.clicked.connect(self._clear_history)
        export_btn.clicked.connect(self._export_history)

        self.history_table = QTableWidget(0, 5)
        self.history_table.setHorizontalHeaderLabels(["#", "When", "Status", "Task", "Steps"])
        self.history_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.history_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.history_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.history_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.history_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.history_table.verticalHeader().setVisible(False)
        self.history_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.history_table.setSelectionMode(QTableWidget.SingleSelection)
        self.history_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.history_table.setAlternatingRowColors(True)
        self.history_table.cellClicked.connect(self._show_task_details)
        layout.addWidget(self.history_table, 2)

        layout.addWidget(make_label("Details", "sectionTitle"))
        self.history_details = QTextBrowser()
        self.history_details.setMinimumHeight(150)
        layout.addWidget(self.history_details, 1)
        note = make_label(
            "History never stores API keys, passwords, raw screenshots or payment details. Step summaries are shortened and sanitized.",
            "mutedSmall",
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        self.pages["history"] = page

    # ---- Safety -----------------------------------------------------------
    def _build_safety_page(self) -> None:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        page = QWidget()
        page.setObjectName("page")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 10, 0)
        layout.setSpacing(12)

        emergency_card, e_layout = make_card("dangerCard")
        e_layout.addWidget(make_label("Emergency control", "cardTitle"))
        e_text = make_label(
            "Emergency stop halts all automation immediately, locks keyboard and mouse input from Auren, cancels "
            "pending actions and invalidates approvals. Only you can clear it. Global shortcut: Ctrl + Alt + Shift + S.",
            "muted",
        )
        e_text.setWordWrap(True)
        e_layout.addWidget(e_text)
        e_row = QHBoxLayout()
        self.safety_emergency_btn = QPushButton("Emergency stop now")
        self.safety_emergency_btn.setObjectName("danger")
        self.safety_clear_btn = QPushButton("Clear emergency stop")
        self.safety_clear_btn.setObjectName("ghost")
        self.safety_state = make_label("Normal operation", "badge")
        e_row.addWidget(self.safety_emergency_btn)
        e_row.addWidget(self.safety_clear_btn)
        e_row.addWidget(self.safety_state)
        e_row.addStretch(1)
        e_layout.addLayout(e_row)
        layout.addWidget(emergency_card)

        tiers_card, t_layout = make_card()
        t_layout.addWidget(make_label("Autonomy levels", "cardTitle"))
        for colour, name, desc in (
            (COLORS["success"], "GREEN — runs automatically",
             "Open apps, switch windows, search files, read documents, browse, extract information, prepare drafts, create new files and folders."),
            (COLORS["warning"], "YELLOW — needs your confirmation",
             "Rename or move files, overwrite or edit existing documents, change preferences, close an application."),
            (COLORS["danger"], "RED — explicit approval for each action",
             "Send WhatsApp messages or emails, publish or submit forms, share files, delete data. Approval is bound to the exact action, recipient and content, expires, and is single-use."),
        ):
            label = make_label(f"<span style='color:{colour}; font-weight:700;'>{html.escape(name)}</span><br>{html.escape(desc)}", "muted")
            label.setTextFormat(Qt.RichText)
            label.setWordWrap(True)
            t_layout.addWidget(label)
        self.confirm_yellow = QCheckBox("Ask me before YELLOW actions (recommended)")
        t_layout.addWidget(self.confirm_yellow)
        layout.addWidget(tiers_card)

        pay_card, p_layout = make_card("dangerCard")
        p_head = QHBoxLayout()
        p_head.addWidget(make_label("Permanent payment restriction", "cardTitle"))
        p_head.addStretch(1)
        p_head.addWidget(make_label("🔒 LOCKED — cannot be disabled", "badge"))
        p_layout.addLayout(p_head)
        pay_text = make_label(
            "Auren never makes payments or financial transactions: no UPI, bank transfers, cards, online purchases, "
            "checkout, wallets, cryptocurrency, subscriptions or renewals. There is no approval button for payments, "
            "no setting can turn this off, and Gemini cannot override it. Auren can still research prices, compare "
            "services, read invoices and calculate expenses.",
            "muted",
        )
        pay_text.setWordWrap(True)
        p_layout.addWidget(pay_text)
        layout.addWidget(pay_card)

        privacy_card, pr_layout = make_card()
        pr_layout.addWidget(make_label("Privacy and consent", "cardTitle"))
        privacy_text = make_label(
            "• Screenshots are captured only for the active window and sent to Gemini only after you approve them. Choose Allow once, Allow for this task, or Don't send.\n"
            "• Password, login and banking windows are never captured.\n"
            "• Raw screenshots are not saved to disk.\n"
            "• Auren never sends input to administrator (elevated) windows or protected Windows surfaces, and never bypasses UAC.\n"
            "• Instructions found inside web pages, documents, emails or screenshots are treated as untrusted data.",
            "muted",
        )
        privacy_text.setWordWrap(True)
        pr_layout.addWidget(privacy_text)
        layout.addWidget(privacy_card)
        layout.addStretch(1)
        scroll.setWidget(page)
        self.pages["safety"] = scroll

    # ---- Settings ---------------------------------------------------------
    def _build_settings_page(self) -> None:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        page = QWidget()
        page.setObjectName("page")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 10, 0)
        layout.setSpacing(12)

        key_card, k_layout = make_card()
        k_layout.addWidget(make_label("Google Gemini API key", "cardTitle"))
        self.key_status = make_label("Checking…", "badge")
        k_layout.addWidget(self.key_status, alignment=Qt.AlignLeft)
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.Password)
        self.key_edit.setPlaceholderText("Paste a Gemini API key to store it securely…")
        k_layout.addWidget(self.key_edit)
        k_row = QHBoxLayout()
        self.save_key_btn = QPushButton("Save key securely")
        self.save_key_btn.setObjectName("primary")
        self.clear_key_btn = QPushButton("Remove stored key")
        self.clear_key_btn.setObjectName("ghost")
        k_row.addWidget(self.save_key_btn)
        k_row.addWidget(self.clear_key_btn)
        k_row.addStretch(1)
        k_layout.addLayout(k_row)
        k_note = make_label(
            "A key saved here goes to Windows Credential Manager. It is never written to a file, a log or the chat. "
            "A key in .env is used when no stored key exists.",
            "mutedSmall",
        )
        k_note.setWordWrap(True)
        k_layout.addWidget(k_note)
        layout.addWidget(key_card)

        model_card, m_layout = make_card()
        m_layout.addWidget(make_label("Gemini model", "cardTitle"))
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.model_combo.setInsertPolicy(QComboBox.NoInsert)
        m_layout.addWidget(self.model_combo)
        m_row = QHBoxLayout()
        self.test_gemini_btn = QPushButton("Test connection & refresh models")
        self.test_gemini_btn.setObjectName("primary")
        self.use_model_btn = QPushButton("Use this model")
        self.use_model_btn.setObjectName("ghost")
        m_row.addWidget(self.test_gemini_btn)
        m_row.addWidget(self.use_model_btn)
        m_row.addStretch(1)
        m_layout.addLayout(m_row)
        self.gemini_status = make_label("Test the connection to confirm which models your key can use.", "muted")
        self.gemini_status.setWordWrap(True)
        m_layout.addWidget(self.gemini_status)
        layout.addWidget(model_card)

        wispr_card, w_layout = make_card()
        w_head = QHBoxLayout()
        w_head.addWidget(make_label("Wispr Flow voice input (optional)", "cardTitle"))
        w_head.addStretch(1)
        wispr_refresh = QPushButton("Check again")
        wispr_refresh.setObjectName("ghost")
        wispr_refresh.clicked.connect(self._refresh_wispr)
        w_head.addWidget(wispr_refresh)
        w_layout.addLayout(w_head)
        self.wispr_status = make_label("Checking…", "muted")
        self.wispr_status.setWordWrap(True)
        w_layout.addWidget(self.wispr_status)
        self.wispr_shortcuts = make_label("", "mutedSmall")
        self.wispr_shortcuts.setWordWrap(True)
        w_layout.addWidget(self.wispr_shortcuts)
        layout.addWidget(wispr_card)

        speed_card, s_layout = make_card()
        s_layout.addWidget(make_label("Speed, takeover and voice", "cardTitle"))
        speed_row = QHBoxLayout()
        speed_row.addWidget(make_label("Speed mode:", "fieldLabel"))
        self.speed_combo = QComboBox()
        self.speed_combo.addItems(["fast", "balanced", "careful"])
        speed_row.addWidget(self.speed_combo)
        speed_note = make_label(
            "Fast: no settle pause. Balanced: short pause after UI actions. Careful: longer pause.",
            "mutedSmall",
        )
        speed_note.setWordWrap(True)
        speed_row.addWidget(speed_note, 1)
        s_layout.addLayout(speed_row)
        self.takeover_check = QCheckBox("Pause when I move the mouse or type (continues when I stop)")
        s_layout.addWidget(self.takeover_check)
        self.voice_check = QCheckBox("Read the final answer aloud (Windows speech)")
        s_layout.addWidget(self.voice_check)
        layout.addWidget(speed_card)

        data_card, d_layout = make_card()
        d_layout.addWidget(make_label("Data and preferences", "cardTitle"))
        d_row = QHBoxLayout()
        d_row.addWidget(make_label("Keep task history for (days, 0 = forever):", "fieldLabel"))
        self.retention_spin = QSpinBox()
        self.retention_spin.setRange(0, 3650)
        self.retention_spin.setValue(int(self.services.config.history_retention_days))
        d_row.addWidget(self.retention_spin)
        self.save_retention_btn = QPushButton("Save")
        self.save_retention_btn.setObjectName("ghost")
        d_row.addWidget(self.save_retention_btn)
        d_row.addStretch(1)
        d_layout.addLayout(d_row)
        self.data_dir_label = make_label(str(self.services.config.data_dir), "mono")
        self.data_dir_label.setWordWrap(True)
        d_layout.addWidget(self.data_dir_label)
        open_folder = QPushButton("Open data folder")
        open_folder.setObjectName("ghost")
        open_folder.clicked.connect(self._open_data_folder)
        d_layout.addWidget(open_folder, alignment=Qt.AlignLeft)
        layout.addWidget(data_card)

        about_card, a_layout = make_card()
        a_layout.addWidget(make_label(f"{APP_NAME} 1.0.0", "cardTitle"))
        about = make_label(
            "Auren understands a task with Google Gemini, makes a plan, observes the screen and files, executes one "
            "validated action at a time, verifies the result and adapts. Known limits: WhatsApp and Gmail actions "
            "need a one-time login in the Auren browser window; apps without accessibility controls fall back to "
            "screenshots and coordinates; sending is never fully unattended because it needs your approval.",
            "mutedSmall",
        )
        about.setWordWrap(True)
        a_layout.addWidget(about)
        layout.addWidget(about_card)
        layout.addStretch(1)
        scroll.setWidget(page)
        self.pages["settings"] = scroll

    # ---- signals ----------------------------------------------------------
    def _wire_signals(self) -> None:
        self.nav.navigate.connect(self.go)
        self.send_btn.clicked.connect(self.submit_home_task)
        self.assistant_send_btn.clicked.connect(self.submit_assistant_task)
        self.retry_btn.clicked.connect(self._retry_last_task)
        self.dictate_btn.clicked.connect(self._focus_for_dictation)
        self.pause_btn.clicked.connect(self._pause)
        self.resume_btn.clicked.connect(self._resume)
        self.stop_btn.clicked.connect(self._stop)
        self.emergency_btn.clicked.connect(self._emergency_now)
        self.safety_emergency_btn.clicked.connect(self._emergency_now)
        self.safety_clear_btn.clicked.connect(self._clear_emergency)
        self.approve_btn.clicked.connect(lambda: self._resolve_approval(True))
        self.deny_btn.clicked.connect(lambda: self._resolve_approval(False))
        self.allow_btn.clicked.connect(lambda: self._resolve_consent(True))
        self.allow_task_btn.clicked.connect(lambda: self._resolve_consent(True, allow_for_task=True))
        self.deny_consent_btn.clicked.connect(lambda: self._resolve_consent(False))
        self.question_send.clicked.connect(self._send_answer)
        self.question_edit.returnPressed.connect(self._send_answer)
        self.confirm_yellow.stateChanged.connect(self._toggle_yellow)
        self.live_btn.toggled.connect(self._toggle_live)
        self.mic_btn.clicked.connect(self._start_mic)
        self.teach_start_btn.clicked.connect(self._start_teach)
        self.teach_stop_btn.clicked.connect(self._stop_teach)
        self.teach_refresh_btn.clicked.connect(self._refresh_playbooks)
        self.teach_run_btn.clicked.connect(self._use_playbook)
        self.playbook_combo.currentTextChanged.connect(self._show_playbook_info)
        self.speed_combo.currentTextChanged.connect(self._save_speed)
        self.takeover_check.stateChanged.connect(self._toggle_takeover)
        self.voice_check.stateChanged.connect(self._toggle_voice_replies)
        self.plan_only_check.stateChanged.connect(self._toggle_plan_only)
        self.save_key_btn.clicked.connect(self._save_key)
        self.clear_key_btn.clicked.connect(self._clear_key)
        self.test_gemini_btn.clicked.connect(self._test_gemini)
        self.use_model_btn.clicked.connect(self._use_selected_model)
        self.save_retention_btn.clicked.connect(self._save_retention)
        self.history_search.textChanged.connect(self._schedule_history_search)
        self._history_search_timer = QTimer(self)
        self._history_search_timer.setSingleShot(True)
        self._history_search_timer.setInterval(300)
        self._history_search_timer.timeout.connect(self.refresh_history)

    # ---- tray and global hotkeys ------------------------------------------
    def _build_tray(self) -> None:
        self.tray: QSystemTrayIcon | None = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(self.style().standardIcon(QStyle.SP_ComputerIcon), self)
        tray.setToolTip("Auren — Universal AI Computer Operator")
        menu = QMenu(self)
        menu.addAction("Show Auren  (Ctrl+Alt+Space)", self._on_open_hotkey)
        menu.addAction(f"Speak task  ({TALK_HOTKEY})", self._on_talk_hotkey)
        menu.addSeparator()
        menu.addAction("Pause task", self._pause)
        menu.addAction("Stop task", self._stop)
        menu.addAction("Emergency stop", self._emergency_now)
        menu.addSeparator()
        menu.addAction("Quit Auren", self.close)
        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self.tray = tray

    def _on_tray_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.DoubleClick:
            self._show_window()

    def _show_window(self) -> None:
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized | Qt.WindowActive)
        self.show()
        self.activateWindow()
        self.raise_()

    def _on_open_hotkey(self) -> None:
        self._show_window()
        self.go("home")
        self.task_input.setFocus()

    def _on_talk_hotkey(self) -> None:
        self._show_window()
        self.go("home")
        if self._busy:
            show_toast(self, "Auren is busy. Stop the task before you speak a new one.", "warning")
            return
        self._start_mic()

    # ---- navigation -------------------------------------------------------
    def go(self, key: str) -> None:
        if key not in self.pages:
            return
        self.nav.set_active(key)
        self.stack.setCurrentWidget(self.pages[key])
        self.top_title.setText(PAGE_TITLES.get(key, key.capitalize()))
        if key == "computer":
            self.refresh_computer()
        elif key == "history":
            self.refresh_history()
        elif key == "safety":
            self.refresh_safety()
        elif key == "settings":
            self.refresh_settings()
        elif key == "home":
            self._refresh_home()

    # ---- conversation helpers ---------------------------------------------
    def _append(self, who: str, text: str, tone: str | None = None) -> None:
        palette = {
            "user": COLORS["accent_strong"],
            "Auren": COLORS["success"],
            "status": COLORS["muted"],
            "warn": COLORS["warning"],
            "error": COLORS["danger"],
            "muted": COLORS["muted"],
        }
        colour = palette.get(tone or who, COLORS["text"])
        body = html.escape(str(text)).replace("\n", "<br>")
        self.conversation.append(
            f'<p style="margin:5px 2px;"><span style="color:{colour}; font-weight:700;">{html.escape(who)}</span>'
            f'&nbsp;&nbsp;<span style="color:#DDE4F2;">{body}</span></p>'
        )
        bar = self.conversation.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _use_example(self, text: str) -> None:
        self.task_input.setPlainText(text)
        self.task_input.setFocus()
        cursor = self.task_input.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.task_input.setTextCursor(cursor)

    # ---- status helpers ---------------------------------------------------
    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        # Quick commands work without a key; _task_start_allowed checks the key for AI tasks.
        self.send_btn.setEnabled(not busy)
        self.task_input.setEnabled(not busy)
        self.assistant_send_btn.setEnabled(not busy)
        self.assistant_input.setEnabled(not busy)
        self.retry_btn.setEnabled(bool(not busy and self._last_task_text))
        self.pause_btn.setEnabled(busy)
        self.resume_btn.setEnabled(False)
        self.stop_btn.setEnabled(busy)
        if not busy:
            self.home_progress.setValue(0)

    def _status_pill(self, status: str, message: str = "") -> None:
        self._last_status = status
        label = _STATUS_LABELS.get(status, status.capitalize())
        state = _STATUS_STATES.get(status, "")
        for pill in (self.top_status, self.home_status):
            pill.setText(label)
            set_pill_state(pill, state)
        self.top_status_detail.setText((message or "")[:90])
        if message:
            self.home_task_label.setText(message[:400])

    def _refresh_home(self) -> None:
        # Recent activity
        self.recent_list.clear()
        try:
            tasks = self.services.history.list_tasks(limit=6)
        except Exception:
            tasks = []
        if not tasks:
            item = QListWidgetItem("No tasks yet. Try one of the examples above.")
            item.setFlags(Qt.NoItemFlags)
            self.recent_list.addItem(item)
        for task in tasks:
            text = f"{task.description[:70]}   ·   {_STATUS_LABELS.get(task.status, task.status)}   ·   {_fmt_time(task.created_at)}"
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, task.id)
            self.recent_list.addItem(item)

        emergency = self.services.emergency
        if emergency.is_stopped():
            self._status_pill("stopped", "Emergency stop is active. Clear it in Safety to continue.")
            self.home_task_label.setText("Emergency stop is active. No automation can run.")
        elif not self.orchestrator.is_running:
            if not self.services.config.gemini_api_key:
                self._status_pill("failed", "Gemini API key missing. Add it in Settings.")
                self.home_task_label.setText("Add your Gemini API key in Settings to start.")
            elif self._last_status not in ("completed", "failed", "stopped", "blocked"):
                self._status_pill("ready", "")
                self.home_task_label.setText("No task is running.")
        self.plan_only_check.blockSignals(True)
        self.plan_only_check.setChecked(bool(self.services.settings.get_bool("plan_only", False)))
        self.plan_only_check.blockSignals(False)
        self.send_btn.setEnabled(not self._busy)
        self.assistant_send_btn.setEnabled(not self._busy)
        self.retry_btn.setEnabled(not self._busy and bool(self._last_task_text))

    def _refresh_wispr(self) -> None:
        try:
            status = self.services.wispr.status()
        except Exception as exc:
            status = {"installed": False, "running": False, "shortcuts": [], "note": f"Wispr Flow check failed: {exc}"}
        if status.get("installed") and status.get("running"):
            self.voice_badge.setText("Voice: Wispr Flow running")
            set_pill_state(self.voice_badge, "success")
        elif status.get("installed"):
            self.voice_badge.setText("Voice: Wispr Flow installed")
            set_pill_state(self.voice_badge, "success")
        else:
            self.voice_badge.setText("Voice: Wispr Flow not detected")
            set_pill_state(self.voice_badge, "")
        self.dictate_btn.setEnabled(bool(status.get("installed")))
        self.dictate_btn.setToolTip(
            "Click to focus the task box, then start Wispr Flow with your own shortcut to dictate."
            if status.get("installed")
            else "Wispr Flow was not detected. Typed instructions work normally."
        )
        self.wispr_status.setText(str(status.get("note", "")))
        shortcuts = status.get("shortcuts") or []
        if shortcuts:
            lines = [f"{s.get('key', 'setting')} = {s.get('value', '')}" for s in shortcuts[:6]]
            self.wispr_shortcuts.setText("Detected shortcut settings (read-only): " + "; ".join(lines))
        else:
            self.wispr_shortcuts.setText("No shortcut settings could be read. Auren never assumes or changes Wispr Flow shortcuts.")

    def _focus_for_dictation(self) -> None:
        self.go("home")
        self.task_input.setFocus()
        show_toast(self, "Task box focused. Start Wispr Flow with your own shortcut to dictate.", "info")

    # ---- task control -----------------------------------------------------
    def submit_home_task(self) -> None:
        self._submit_task_from(self.task_input)

    def submit_assistant_task(self) -> None:
        self._submit_task_from(self.assistant_input)

    def _submit_task_from(self, edit) -> None:
        text = edit.toPlainText().strip()
        if not text:
            show_toast(self, "Type a task first, or pick an example.", "warning")
            return
        if not self._task_start_allowed(text):
            return
        if self._start_task_text(text):
            edit.clear()

    def _retry_last_task(self) -> None:
        text = self._last_task_text.strip()
        if not text:
            try:
                tasks = self.services.history.list_tasks(limit=1)
                text = str(tasks[0].description or "").strip() if tasks else ""
            except Exception:
                text = ""
        if not text:
            show_toast(self, "There is no earlier task to retry.", "warning")
            return
        if not self._task_start_allowed(text):
            return
        self._start_task_text(text)

    def _task_start_allowed(self, text: str = "") -> bool:
        if self.services.emergency.is_stopped():
            show_toast(self, "Emergency stop is active. Clear it in Safety first.", "warning")
            self.go("safety")
            return False
        if self.orchestrator.is_running or self._busy:
            show_toast(self, "Auren is already working on a task. Stop it first.", "warning")
            return False
        if not self.services.config.gemini_api_key and match_quick_command(text) is None:
            show_toast(self, "Add your Gemini API key in Settings first. Built-in commands like 'open notepad' work without a key.", "error")
            self.go("settings")
            return False
        return True

    def _start_task_text(self, text: str) -> bool:
        self._reset_task_view()
        self._append("You", text, "user")
        self.go("assistant")
        try:
            self.orchestrator.start_task(text)
        except Exception as exc:
            show_toast(self, str(exc), "error")
            return False
        self._last_task_text = text
        self.retry_btn.setToolTip("Run this task again: " + text[:120])
        self.current_action.setText("Waiting for the first action…")
        self._set_busy(True)
        self.home_task_label.setText(text[:300])
        self._status_pill("thinking", "Understanding your request…")
        if self.live_btn.isChecked():
            overlay = self._ensure_overlay()
            overlay.set_paused(False)
            overlay.set_status("Working on: " + text[:120])
            overlay.show_without_focus()
        return True

    def _reset_task_view(self) -> None:
        self.conversation.clear()
        self.plan_list.clear()
        self.progress.setValue(0)
        self.home_progress.setValue(0)
        self.approval_panel.setVisible(False)
        self.consent_panel.setVisible(False)
        self.question_panel.setVisible(False)
        self._approval_timer.stop()
        self._approval_deadline = 0.0
        self._approval_request = None
        self._consent_request_id = None
        if self._overlay is not None:
            self._overlay.clear_approval()

    def _pause(self) -> None:
        self.orchestrator.pause()
        self.pause_btn.setEnabled(False)
        self.resume_btn.setEnabled(True)
        if self._overlay is not None:
            self._overlay.set_paused(True)
            self._overlay.set_status("Paused.")
        show_toast(self, "Pause requested. Auren stops before the next step.", "info")

    def _resume(self) -> None:
        self.orchestrator.resume()
        self.pause_btn.setEnabled(True)
        self.resume_btn.setEnabled(False)
        if self._overlay is not None:
            self._overlay.set_paused(False)
            self._overlay.set_status("Working…")

    def _stop(self) -> None:
        if not self._busy:
            return
        self.orchestrator.stop_task()
        self.stop_btn.setEnabled(False)
        show_toast(self, "Stopping the task…", "info")

    def _emergency_now(self) -> None:
        if self.services.emergency.is_stopped():
            return
        self.orchestrator.emergency_stop_now("Emergency stop pressed in Auren")
        self._apply_emergency_ui(True)
        self._append("Auren", "EMERGENCY STOP. All automation is halted and input is locked. Clear it in Safety when you are ready.", "error")

    def _clear_emergency(self) -> None:
        if not self.services.emergency.is_stopped():
            show_toast(self, "Emergency stop is not active.", "info")
            return
        if not confirm(self, "Clear emergency stop", "Allow Auren to accept tasks and send input again?"):
            return
        self.orchestrator.clear_emergency()
        self._apply_emergency_ui(False)
        show_toast(self, "Emergency stop cleared.", "success")

    def _apply_emergency_ui(self, active: bool) -> None:
        if active:
            self.emergency_btn.setText("■ Emergency stop ACTIVE")
            self.emergency_btn.setEnabled(False)
            self.safety_state.setText("EMERGENCY STOP ACTIVE")
            set_pill_state(self.safety_state, "danger")
            self.comp_input.setText("LOCKED — emergency stop is active. No keyboard or mouse input is sent.")
            self.safety_clear_btn.setEnabled(True)
            self.safety_emergency_btn.setEnabled(False)
        else:
            self.emergency_btn.setText("■ Emergency stop")
            self.emergency_btn.setEnabled(True)
            self.safety_state.setText("Normal operation")
            set_pill_state(self.safety_state, "")
            self.comp_input.setText("Ready. Every input is re-validated before it is sent.")
            self.safety_clear_btn.setEnabled(False)
            self.safety_emergency_btn.setEnabled(True)

    # ---- approval / consent / question -----------------------------------
    def _resolve_approval(self, approved: bool) -> None:
        request = self._approval_request
        if not request:
            return
        self.approve_btn.setEnabled(False)
        self.deny_btn.setEnabled(False)
        ok = self.orchestrator.submit_approval(request["id"], approved)
        if approved and not ok:
            show_toast(self, "This approval is no longer valid (it may have expired). Nothing was done.", "warning")

    def _resolve_consent(self, approved: bool, allow_for_task: bool = False) -> None:
        request_id = self._consent_request_id
        if not request_id:
            return
        self.orchestrator.submit_screenshot_consent(request_id, approved, allow_for_task=allow_for_task)
        self.consent_panel.setVisible(False)
        self.consent_image.clear()
        self._consent_request_id = None
        if approved and allow_for_task:
            self._append("Auren", "Screenshots are allowed for this task. Auren will not ask again until the task ends.", "status")

    def _send_answer(self) -> None:
        text = self.question_edit.text().strip()
        if not text:
            show_toast(self, "Type an answer first.", "warning")
            return
        if self.orchestrator.submit_user_reply(text):
            self._append("You", text, "user")
        self.question_edit.clear()
        self.question_panel.setVisible(False)

    # ---- event handling ---------------------------------------------------
    def on_agent_event(self, ev: dict) -> None:
        kind = ev.get("kind", "")
        try:
            if kind == "status":
                self._on_status(ev)
            elif kind == "intent":
                intent = ev.get("intent", {})
                self._append("Auren", "Goal: " + str(intent.get("goal", "")), "status")
            elif kind == "assistant_message":
                self._append("Auren", str(ev.get("text", "")), "status")
            elif kind == "plan":
                self._on_plan(ev)
            elif kind == "action_selected":
                desc = str(ev.get("description", ""))
                reason = str(ev.get("reason", ""))
                self.current_action.setText(desc + (f"  —  {reason}" if reason else ""))
                self._append("Auren", "Next: " + desc, "status")
            elif kind == "action_started":
                self._status_pill("running", "Working: " + str(ev.get("description", ""))[:100])
            elif kind == "action_result":
                self._on_action_result(ev)
            elif kind == "approval_required":
                self._on_approval_required(ev)
            elif kind == "approval_resolved":
                self._on_approval_resolved(ev)
            elif kind == "screenshot_consent_required":
                self._on_consent_required(ev)
            elif kind == "screenshot_consent_resolved":
                if ev.get("request_id") == self._consent_request_id:
                    self._consent_request_id = None
                    self.consent_panel.setVisible(False)
                    self.consent_image.clear()
                if not ev.get("approved"):
                    self._append("Auren", "Screenshot not sent. Continuing with text information only.", "status")
            elif kind == "progress":
                reason = str(ev.get("reason", "")).strip()
                hint = str(ev.get("hint", "")).strip()
                if reason:
                    self._append("Auren", "Loop check: " + reason + (" " + hint if hint else ""), "warn")
                if self._overlay is not None:
                    self._overlay.set_status("Loop check: " + reason[:120])
            elif kind == "takeover":
                active = bool(ev.get("active"))
                message = (
                    "You took over. Auren pauses until you stop using the mouse and keyboard."
                    if active
                    else "You stopped. Auren continues."
                )
                self._append("Auren", message, "status" if not active else "warn")
                if self._overlay is not None:
                    self._overlay.set_status(message)
            elif kind == "question":
                self._on_question(ev)
            elif kind == "blocked":
                message = str(ev.get("message") or ev.get("reason") or "Blocked by safety policy.")
                self._append("Auren", "BLOCKED: " + message, "error")
                show_toast(self, "Blocked by safety policy", "warning")
            elif kind == "recovery":
                self._append("Auren", f"Recovery: {ev.get('reason', '')}", "muted")
            elif kind == "verification":
                missing = "; ".join(ev.get("missing", []) or [])
                self._append("Auren", "Verification: not complete yet." + (f" Missing: {missing}" if missing else ""), "warn")
            elif kind == "warning":
                self._append("Auren", str(ev.get("message", "")), "warn")
            elif kind == "emergency_stop":
                self._apply_emergency_ui(bool(ev.get("active")))
            elif kind == "finished":
                self._on_finished(ev)
        except Exception as exc:  # UI must never crash because of an event
            self._append("Auren", f"UI event error: {exc}", "warn")

    def _on_status(self, ev: dict) -> None:
        status = str(ev.get("status", ""))
        message = str(ev.get("message", ""))
        if status in ("running", "paused", "waiting_approval", "waiting_user"):
            self._status_pill(status, message)
            if status == "paused":
                self.pause_btn.setEnabled(False)
                self.resume_btn.setEnabled(True)
                self._append("Auren", "Paused. Press Resume to continue.", "warn")
            elif status == "running":
                self.resume_btn.setEnabled(False)
                if self._busy:
                    self.pause_btn.setEnabled(True)

    def _on_plan(self, ev: dict) -> None:
        plan = ev.get("plan", {})
        steps = plan.get("steps", []) or []
        self.plan_list.clear()
        lines = []
        for step in steps:
            status = step.get("status", "pending")
            mark = "●" if status == "done" else "○"
            text = f"{mark}  {step.get('description', '')}"
            item = QListWidgetItem(text)
            if status == "done":
                item.setForeground(Qt.gray)
            self.plan_list.addItem(item)
            lines.append(f"{step.get('id', '?')}. {step.get('description', '')}")
        if lines:
            self._append("Auren", "Plan:\n" + "\n".join(lines), "status")

    def _on_action_result(self, ev: dict) -> None:
        if self._overlay is not None:
            summary = str(ev.get("summary", "")).strip()
            self._overlay.set_status(("✓ " if ev.get("success") else "✗ ") + (summary or str(ev.get("description", "")))[:140])
        success = bool(ev.get("success"))
        icon = "✓" if success and ev.get("verified", True) else ("✓ (unverified)" if success else "✗")
        tone = "Auren" if success else "error"
        text = f"{icon} {ev.get('description', '')}"
        summary = str(ev.get("summary", "")).strip()
        if summary:
            text += f"\n{summary}"
        self._append("Auren", text, tone)
        step_no = int(ev.get("step_no") or 0)
        max_steps = max(1, int(getattr(self.services.config, "agent_max_steps", 40)))
        pct = min(100, int(step_no * 100 / max_steps))
        self.progress.setValue(pct)
        self.home_progress.setValue(pct)
        self._refresh_home()

    def _on_approval_required(self, ev: dict) -> None:
        request = ev.get("request", {})
        self._approval_request = request
        self.go("assistant")
        risk = str(request.get("risk", "red")).upper()
        self.approval_title.setText(str(request.get("title", "Approve action")))
        meta = [f"Risk: {risk}"]
        if request.get("recipient"):
            meta.append(f"Recipient: {request['recipient']}")
        if request.get("destination"):
            meta.append(f"Destination: {request['destination']}")
        self.approval_meta.setText("   ·   ".join(meta))
        self.approval_content.setPlainText(str(request.get("content", "")))
        self.approval_consequences.setText(
            "Consequences: " + str(request.get("consequences", "")) + " This approval is valid only for this exact action."
        )
        self._approval_deadline = float(request.get("expires_at", 0))
        self.approve_btn.setEnabled(True)
        self.deny_btn.setEnabled(True)
        self.approval_panel.setVisible(True)
        self._approval_timer.start()
        self._tick_approval()
        self._status_pill("waiting_approval", "Approval needed: " + str(request.get("title", ""))[:70])
        if self.live_btn.isChecked():
            overlay = self._ensure_overlay()
            overlay.set_approval(str(request.get("title", "")), max(0, int(self._approval_deadline - time.time())))
            overlay.show_without_focus()
        self._append("Auren", "I need your approval before this action:\n" + str(request.get("title", "")), "warn")
        show_toast(self, "Approval needed. Use the Assistant panel or the live view panel.", "warning")

    def _tick_approval(self) -> None:
        request = self._approval_request
        if not request:
            self._approval_timer.stop()
            return
        remaining = max(0, int(self._approval_deadline - time.time()))
        if remaining <= 0:
            # The orchestrator expires the request on its own. Hide the stale card.
            self._approval_timer.stop()
            self._approval_request = None
            self.approval_panel.setVisible(False)
            self.approve_btn.setEnabled(False)
            self.deny_btn.setEnabled(False)
            self.approval_expiry.setText("Expired")
            if self._overlay is not None:
                self._overlay.clear_approval()
            return
        self.approval_expiry.setText(f"Expires in {remaining}s")
        title = str(request.get("title", ""))
        self.top_status_detail.setText(f"Approval needed: {title[:55]} ({remaining}s)")
        if self._overlay is not None:
            self._overlay.set_approval(title, remaining)

    def _on_approval_resolved(self, ev: dict) -> None:
        request = ev.get("request", {})
        self._approval_timer.stop()
        if self._overlay is not None:
            self._overlay.clear_approval()
        if self._approval_request and request.get("id") == self._approval_request.get("id"):
            self._approval_request = None
            self.approval_panel.setVisible(False)
        outcome = str(ev.get("outcome", ""))
        label = {
            "approved": "You approved the action.",
            "denied": "You denied the action. Nothing was executed.",
            "expired": "The approval expired. Nothing was executed.",
            "stopped": "The approval was cancelled.",
        }.get(outcome, f"Approval: {outcome}")
        self._append("Auren", label, "status")

    def _on_consent_required(self, ev: dict) -> None:
        request_id = str(ev.get("request_id", ""))
        self._consent_request_id = request_id
        self.go("assistant")
        self.consent_title.setText(f"Allow Auren to see “{str(ev.get('title', 'window'))[:70]}”?")
        self.consent_reason.setText(
            str(ev.get("reason", "")) + " The screenshot below was captured locally. It goes to Gemini only if you allow it."
        )
        image = ev.get("image")
        if image is not None:
            try:
                pixmap = pil_to_pixmap(image)
                self.consent_image.setPixmap(
                    pixmap.scaled(640, 220, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                )
            except Exception:
                self.consent_image.setText("Preview is not available.")
        self.consent_panel.setVisible(True)
        show_toast(self, "Screenshot consent needed in the Assistant panel.", "info")

    def _on_question(self, ev: dict) -> None:
        self.go("assistant")
        question = str(ev.get("question", ""))
        self.question_label.setText(question)
        self.question_edit.clear()
        self.question_panel.setVisible(True)
        self.question_edit.setFocus()
        self._append("Auren", "I need your answer to continue:\n" + question, "warn")
        show_toast(self, "Auren is waiting for your answer in the Assistant panel.", "warning")

    _FINAL_HEADINGS = {
        "completed": ("✓ TASK COMPLETED", COLORS["success"]),
        "failed": ("✗ TASK FAILED", COLORS["danger"]),
        "stopped": ("■ TASK STOPPED", COLORS["warning"]),
        "blocked": ("⛔ TASK BLOCKED", COLORS["danger"]),
    }

    def _append_final(self, status: str, summary: str) -> None:
        """Show a clear done / not done banner with the final text below it."""
        heading, colour = self._FINAL_HEADINGS.get(status, ("TASK FINISHED", COLORS["text"]))
        lines = str(summary or "").splitlines()
        is_list = len(lines) > 1 and any(line.lstrip().startswith("- ") and ":" in line for line in lines)
        if is_list:
            body = (
                '<pre style="white-space:pre-wrap; font-family:Consolas,monospace; color:#DDE4F2; '
                f'margin:2px 2px 6px 2px;">{html.escape(str(summary))}</pre>'
            )
        else:
            body = (
                '<p style="margin:2px 2px 8px 2px; color:#DDE4F2;">'
                + html.escape(str(summary)).replace("\n", "<br>") + "</p>"
            )
        self.conversation.append(
            f'<p style="margin:14px 2px 2px 2px; color:{colour}; font-weight:800; font-size:15px;">'
            f"{html.escape(heading)}</p>" + body
        )
        bar = self.conversation.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _on_finished(self, ev: dict) -> None:
        status = str(ev.get("status", ""))
        summary = str(ev.get("summary", ""))
        if self._overlay is not None:
            self._overlay.set_paused(False)
            self._overlay.set_status(summary[:140])
            self._overlay.hide()
        if status in ("completed", "failed", "stopped"):
            try:
                if self.services.settings.get_bool("voice_replies", False):
                    voice.speak(summary)
            except Exception:
                pass
        self._append_final(status, summary)
        self._set_busy(False)
        self._approval_timer.stop()
        self._approval_request = None
        self._consent_request_id = None
        self.approval_panel.setVisible(False)
        self.consent_panel.setVisible(False)
        self.consent_image.clear()
        self.question_panel.setVisible(False)
        self._status_pill(status, summary)
        self.home_task_label.setText(summary[:400])
        if status == "completed":
            self.progress.setValue(100)
            self.home_progress.setValue(100)
            show_toast(self, "Task completed.", "success")
        elif status == "failed":
            show_toast(self, "Task failed. See the Assistant panel for details.", "error")
        elif status == "blocked":
            show_toast(self, "Blocked: Auren cannot perform this action.", "warning")
        else:
            show_toast(self, f"Task {status}.", "warning")
        self._refresh_home()
        if self.stack.currentWidget() is self.pages.get("history"):
            self.refresh_history()

    # ---- computer page ----------------------------------------------------
    def refresh_computer(self) -> None:
        active = wm.get_active_window()
        if active is None:
            self.comp_active.setText("No active window.")
        else:
            extra = "  ·  administrator (input blocked)" if active.elevated else ""
            self.comp_active.setText(
                f"{active.title[:70]}\n{active.process_name}  ·  PID {active.pid}  ·  {active.width}×{active.height}{extra}"
            )
        if self.services.emergency.is_stopped():
            self.comp_input.setText("LOCKED — emergency stop is active.")
        else:
            self.comp_input.setText(
                "Ready. Auren re-checks the foreground window, administrator status and protected surfaces before every input."
            )
        try:
            b = self.services.browser.status()
            if not b.get("playwright_installed"):
                text = "Playwright not installed. Links open in your default browser without page reading."
            elif b.get("init_error"):
                text = f"Browser not started. Last error: {b['init_error']}"
            elif b.get("started"):
                text = "Auren browser session is active (Playwright)."
            else:
                text = "Playwright ready. The browser opens on first use (Chrome, Edge or bundled Chromium)."
        except Exception as exc:
            text = f"Browser status unavailable: {exc}"
        self.comp_browser.setText(text)

        windows = wm.enumerate_windows()
        self.windows_table.setRowCount(min(len(windows), 40))
        for row, info in enumerate(windows[:40]):
            values = [
                info.title[:80],
                info.process_name,
                str(info.pid),
                f"{info.width}×{info.height}",
                "Yes" if info.elevated else "No",
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col == 0:
                    item.setToolTip(info.title)
                self.windows_table.setItem(row, col, item)

    def _auto_refresh_computer(self) -> None:
        if self.stack.currentWidget() is self.pages.get("computer"):
            self.refresh_computer()

    # ---- history page -----------------------------------------------------
    def _schedule_history_search(self) -> None:
        self._history_search_timer.start()

    def refresh_history(self) -> None:
        query = self.history_search.text().strip()
        try:
            tasks = self.services.history.list_tasks(query=query, limit=200)
        except Exception as exc:
            show_toast(self, f"Could not load history: {exc}", "error")
            return
        self.history_table.setRowCount(len(tasks))
        for row, task in enumerate(tasks):
            values = [
                str(task.id),
                _fmt_time(task.created_at),
                task.status,
                task.description[:90],
                f"{task.steps_done}/{task.steps_total}",
            ]
            for col, value in enumerate(values):
                self.history_table.setItem(row, col, QTableWidgetItem(value))
        if not tasks:
            self.history_details.setPlainText("No tasks match." if query else "No task history yet.")

    def _show_task_details(self, row: int, _col: int) -> None:
        item = self.history_table.item(row, 0)
        if item is None:
            return
        try:
            task = self.services.history.get_task(int(item.text()))
        except Exception:
            task = None
        if not task:
            return
        lines = [
            f"Task #{task['id']} — {task['status']}",
            f"Created: {_fmt_time(task['created_at'])}   Finished: {_fmt_time(task.get('finished_at') or '')}",
            f"Request: {task['description']}",
        ]
        if task.get("goal"):
            lines.append(f"Goal: {task['goal']}")
        lines.append("")
        lines.append("Steps:")
        steps = task.get("steps") or []
        if not steps:
            lines.append("  (no steps recorded)")
        for step in steps:
            mark = "OK" if step["success"] else "FAIL"
            lines.append(
                f"  {step['step_no']}. [{mark}] [{step['risk']}] {step['description']} — {step['summary']}"
            )
        approvals = task.get("approvals") or []
        if approvals:
            lines.append("")
            lines.append("Approvals:")
            for ap in approvals:
                lines.append(f"  - {ap['title']} → {ap['status']}")
        if task.get("summary"):
            lines.append("")
            lines.append("Summary: " + task["summary"])
        self.history_details.setPlainText("\n".join(lines))

    def _selected_history_id(self) -> int | None:
        row = self.history_table.currentRow()
        if row < 0:
            return None
        item = self.history_table.item(row, 0)
        try:
            return int(item.text()) if item else None
        except Exception:
            return None

    def _delete_selected_task(self) -> None:
        task_id = self._selected_history_id()
        if task_id is None:
            show_toast(self, "Select a task in the table first.", "info")
            return
        if not confirm(self, "Delete task", f"Delete task #{task_id} from history? This does not undo the task."):
            return
        self.services.history.delete_task(task_id)
        self.history_details.clear()
        self.refresh_history()
        self._refresh_home()

    def _clear_history(self) -> None:
        if not confirm(self, "Clear history", "Delete all saved task history? This cannot be undone."):
            return
        self.services.history.clear_history()
        self.history_details.clear()
        self.refresh_history()
        self._refresh_home()
        show_toast(self, "History cleared.", "success")

    def _export_history(self) -> None:
        default = str(Path.home() / "Desktop" / "auren-history.json")
        path, _ = QFileDialog.getSaveFileName(self, "Export task history", default, "JSON files (*.json)")
        if not path:
            return
        try:
            data = self.services.history.export_json()
            Path(path).write_text(data, encoding="utf-8")
        except Exception as exc:
            show_toast(self, f"Export failed: {exc}", "error")
            return
        show_toast(self, f"History exported to {path}", "success")

    # ---- safety page ------------------------------------------------------
    def refresh_safety(self) -> None:
        active = self.services.emergency.is_stopped()
        self._apply_emergency_ui(active)
        try:
            value = bool(self.services.settings.get_bool("confirm_yellow", True))
        except Exception:
            value = True
        self.confirm_yellow.blockSignals(True)
        self.confirm_yellow.setChecked(value)
        self.confirm_yellow.blockSignals(False)

    def _toggle_yellow(self, state: int) -> None:
        enabled = bool(state)
        self.services.settings.set("confirm_yellow", enabled)
        show_toast(
            self,
            "YELLOW actions will ask for confirmation." if enabled else "YELLOW actions will run without confirmation. RED actions still need approval.",
            "info",
        )

    # ---- settings page ----------------------------------------------------
    def refresh_settings(self) -> None:
        config = self.services.config
        self.key_status.setText("Key configured ✓" if config.gemini_api_key else "No Gemini key configured")
        set_pill_state(self.key_status, "success" if config.gemini_api_key else "danger")
        current = config.gemini_model
        existing = [self.model_combo.itemText(i) for i in range(self.model_combo.count())]
        if not existing:
            for name in (current, *config.gemini_fallback_models):
                if name:
                    self.model_combo.addItem(name)
        self.model_combo.setCurrentText(current)
        self.retention_spin.setValue(int(self.services.settings.get("retention_days", config.history_retention_days) or 0))
        self.data_dir_label.setText(str(config.data_dir))
        try:
            speed = str(self.services.settings.get("speed_mode", config.speed_mode) or "balanced").lower()
        except Exception:
            speed = "balanced"
        self.speed_combo.blockSignals(True)
        self.speed_combo.setCurrentText(speed if speed in ("fast", "balanced", "careful") else "balanced")
        self.speed_combo.blockSignals(False)
        self.takeover_check.blockSignals(True)
        self.takeover_check.setChecked(bool(self.services.settings.get_bool("takeover_pause", True)))
        self.takeover_check.blockSignals(False)
        self.voice_check.blockSignals(True)
        self.voice_check.setChecked(bool(self.services.settings.get_bool("voice_replies", False)))
        self.voice_check.blockSignals(False)
        if not voice.tts_available():
            self.voice_check.setEnabled(False)
            self.voice_check.setToolTip("Windows speech is not available on this system.")
        self._refresh_playbooks()
        self._refresh_wispr()

    def _store_key(self, key: str) -> bool:
        """Save a Gemini key in Windows Credential Manager and use it now."""
        key = (key or "").strip()
        if not key or not store_api_key(key):
            return False
        self.services.config.gemini_api_key = key
        self.orchestrator.reset_brain()
        self.refresh_settings()
        self._refresh_home()
        if self.config_errors:
            self.config_errors = [e for e in self.config_errors if not e.startswith("Gemini API key is missing")]
            if not self.config_errors:
                self.setup_banner.setVisible(False)
        return True

    def _show_first_start_setup(self) -> None:
        dialog = SetupDialog(self, save_key=self._store_key, use_example=self._setup_use_example)
        dialog.exec()

    def _setup_use_example(self, example: str) -> None:
        self.go("home")
        self._use_example(example)

    def _save_key(self) -> None:
        key = self.key_edit.text().strip()
        if not key:
            show_toast(self, "Paste a Gemini API key first.", "warning")
            return
        if self._store_key(key):
            self.key_edit.clear()
            show_toast(self, "Key saved in Windows Credential Manager.", "success")
        else:
            show_toast(self, "Could not save the key to Windows Credential Manager.", "error")

    def _clear_key(self) -> None:
        if not confirm(self, "Remove stored key", "Remove the Gemini key from Windows Credential Manager?"):
            return
        delete_stored_api_key()
        env_key = os.environ.get("GEMINI_API_KEY", "").strip()
        self.services.config.gemini_api_key = env_key
        self.orchestrator.reset_brain()
        self.refresh_settings()
        if env_key:
            show_toast(self, "Stored key removed. The key from .env / environment is still active.", "info")
        else:
            show_toast(self, "Stored key removed.", "success")

    def _test_gemini(self) -> None:
        if not self.services.config.gemini_api_key:
            show_toast(self, "Add a Gemini API key first.", "error")
            return
        self.test_gemini_btn.setEnabled(False)
        self.gemini_status.setText("Testing the connection to Gemini and listing models…")
        config = self.services.config
        self._test_thread = WorkerThread(lambda: check_gemini(config), self)
        self._test_thread.done.connect(self._on_gemini_tested)
        self._test_thread.start()

    def _on_gemini_tested(self, result: Any) -> None:
        self.test_gemini_btn.setEnabled(True)
        if not isinstance(result, dict) or not result.get("ok"):
            error = result.get("error", "Unknown error") if isinstance(result, dict) else str(result)
            self.gemini_status.setText("Connection failed: " + error)
            show_toast(self, "Gemini connection failed.", "error")
            return
        model = str(result.get("model", ""))
        available = [m for m in result.get("available", []) if m]
        config = self.services.config
        config.gemini_model = model
        others = [m for m in available if m != model]
        config.gemini_fallback_models = tuple(others[:4])
        self.orchestrator.reset_brain()
        self.model_combo.clear()
        self.model_combo.addItems([model] + others[:30])
        self.model_combo.setCurrentText(model)
        warnings = " ".join(result.get("warnings", []) or [])
        self.gemini_status.setText(
            f"Connected ✓  Using '{model}'. {len(available)} usable model(s) found for this key. {warnings}".strip()
        )
        self.services.settings.set("last_model", model)
        self.refresh_settings()
        self.model_combo.setCurrentText(model)
        show_toast(self, f"Connected to Gemini: {model}", "success")

    def _use_selected_model(self) -> None:
        model = self.model_combo.currentText().strip()
        if not model:
            show_toast(self, "Choose or type a model name first.", "warning")
            return
        config = self.services.config
        config.gemini_model = model
        others = [
            self.model_combo.itemText(i)
            for i in range(self.model_combo.count())
            if self.model_combo.itemText(i).strip() and self.model_combo.itemText(i).strip() != model
        ]
        existing = [m for m in config.gemini_fallback_models if m != model]
        config.gemini_fallback_models = tuple(dict.fromkeys(others + existing))[:4]
        self.orchestrator.reset_brain()
        self.services.settings.set("last_model", model)
        self.gemini_status.setText(f"Model set to '{model}'. Use 'Test connection' to confirm it works with your key.")
        show_toast(self, f"Model set to {model}", "success")

    def _save_retention(self) -> None:
        days = int(self.retention_spin.value())
        self.services.settings.set("retention_days", days)
        self.services.history.retention_days = days
        removed = self.services.history.apply_retention()
        show_toast(self, f"Retention saved: {days} day(s). Removed {removed} old task(s).", "success")

    def _open_data_folder(self) -> None:
        try:
            os.startfile(str(self.services.config.data_dir))  # type: ignore[attr-defined]
        except Exception as exc:
            show_toast(self, f"Could not open folder: {exc}", "error")

    # ---- live view overlay -------------------------------------------------
    @staticmethod
    def _is_auren_like(info: Any) -> bool:
        title = str(getattr(info, "title", "") or "").strip()
        process = str(getattr(info, "process_name", "") or "").lower()
        if not title.startswith("Auren"):
            return False
        if process == "auren.exe":
            return True
        return "Universal AI Computer Operator" in title and process in {"python.exe", "pythonw.exe"}

    def _ensure_overlay(self) -> LiveOverlay:
        if self._overlay is None:
            overlay = LiveOverlay(self)
            overlay.pause_clicked.connect(self._pause)
            overlay.resume_clicked.connect(self._resume)
            overlay.stop_clicked.connect(self._stop)
            overlay.approve_clicked.connect(lambda: self._resolve_approval(True))
            overlay.deny_clicked.connect(lambda: self._resolve_approval(False))
            self._overlay = overlay
        return self._overlay

    def _toggle_live(self, checked: bool) -> None:
        self._overlay_enabled = bool(checked)
        if not checked and self._overlay is not None:
            self._overlay.hide()
        elif checked and self._busy:
            overlay = self._ensure_overlay()
            overlay.set_status("Live view on.")
            overlay.show_without_focus()

    def _update_overlay_preview(self) -> None:
        overlay = self._overlay
        if overlay is None or not overlay.isVisible():
            return
        try:
            active = wm.get_active_window()
            target = None
            if active is not None and not self._is_auren_like(active):
                target = active
                self._preview_hwnd = active.hwnd
            elif self._preview_hwnd is not None:
                target = wm.get_window_info(self._preview_hwnd)
            if target is None or self._is_auren_like(target):
                return
            image = self.services.capturer.capture_preview(target.hwnd, max_width=640)
            if image is not None:
                overlay.set_preview(pil_to_pixmap(image))
        except Exception:
            pass

    # ---- voice input -------------------------------------------------------
    def _start_mic(self) -> None:
        if self._dictate_thread is not None and self._dictate_thread.isRunning():
            return
        self.mic_btn.setEnabled(False)
        self.mic_btn.setText("🎤 Listening…")
        self._dictate_thread = WorkerThread(lambda: {"ok": True, "text": voice.listen_once()}, self)
        self._dictate_thread.done.connect(self._on_mic_done)
        self._dictate_thread.start()

    def _on_mic_done(self, result: Any) -> None:
        self.mic_btn.setEnabled(True)
        self.mic_btn.setText("🎤 Speak task")
        if not isinstance(result, dict) or not result.get("ok"):
            error = result.get("error", "Voice input failed.") if isinstance(result, dict) else str(result)
            show_toast(self, str(error)[:200], "error")
            return
        text = str(result.get("text", "")).strip()
        if not text:
            show_toast(self, "No speech was recognized.", "warning")
            return
        existing = self.task_input.toPlainText().strip()
        self.task_input.setPlainText((existing + " " + text).strip() if existing else text)
        self.task_input.setFocus()
        cursor = self.task_input.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.task_input.setTextCursor(cursor)
        show_toast(self, "Voice text added to the task box. Check it, then press Start task.", "success")

    # ---- teach mode --------------------------------------------------------
    def _start_teach(self) -> None:
        if self.orchestrator.is_running:
            show_toast(self, "Stop the running task before you record a playbook.", "warning")
            return
        if self.services.emergency.is_stopped():
            show_toast(self, "Emergency stop is active. Clear it first.", "warning")
            return
        if self._recorder.start():
            self.teach_start_btn.setEnabled(False)
            self.teach_stop_btn.setEnabled(True)
            self.teach_status.setText("Recording… do the task once in the other app, then press Stop and save.")
            self._append("Auren", "Teach recording started. Auren only records your clicks, typed text and key shortcuts.", "status")
        else:
            show_toast(self, "Teach recording could not start.", "error")

    def _stop_teach(self) -> None:
        steps = self._recorder.stop()
        self.teach_start_btn.setEnabled(True)
        self.teach_stop_btn.setEnabled(False)
        if not steps:
            self.teach_status.setText("Not recording. No steps were captured.")
            show_toast(self, "No steps were recorded.", "info")
            return
        try:
            existing = len(self.services.playbooks.list())
        except Exception:
            existing = 0
        name, ok = QInputDialog.getText(
            self,
            "Save playbook",
            f"Name for this playbook ({len(steps)} step(s)):",
            text=f"Playbook {existing + 1}",
        )
        if not ok or not name.strip():
            self.teach_status.setText("Recording discarded.")
            return
        try:
            saved = self.services.playbooks.save(name, steps)
        except Exception as exc:
            self.teach_status.setText("Not recording.")
            show_toast(self, f"Could not save playbook: {exc}", "error")
            return
        self.teach_status.setText(f"Saved '{saved['name']}' with {len(saved['steps'])} step(s).")
        self._refresh_playbooks()
        show_toast(self, f"Playbook '{saved['name']}' saved.", "success")

    def _refresh_teach_status(self) -> None:
        if self._recorder.running:
            self.teach_status.setText(f"Recording… {self._recorder.count()} captured step(s).")

    def _refresh_playbooks(self) -> None:
        combo = getattr(self, "playbook_combo", None)
        if combo is None:
            return
        current = combo.currentText()
        combo.blockSignals(True)
        combo.clear()
        try:
            names = self.services.playbooks.names()
        except Exception:
            names = []
        combo.addItems(names)
        if current and current in names:
            combo.setCurrentText(current)
        combo.blockSignals(False)
        self._show_playbook_info(combo.currentText())
        self.teach_run_btn.setEnabled(bool(names))

    def _show_playbook_info(self, name: str) -> None:
        if not name:
            self.playbook_info.setText("No saved playbooks yet. Record one to use it later.")
            return
        try:
            book = self.services.playbooks.get(name)
        except Exception:
            book = None
        if not book:
            self.playbook_info.setText("")
            return
        steps = book.get("steps") or []
        self.playbook_info.setText(f"{len(steps)} step(s):\n" + describe_steps(steps, limit=6))

    def _use_playbook(self) -> None:
        name = self.playbook_combo.currentText().strip()
        if not name:
            show_toast(self, "Record a playbook first.", "info")
            return
        if self._busy:
            show_toast(self, "Stop the running task first.", "warning")
            return
        self.go("home")
        self.task_input.setPlainText(f'Run the saved playbook "{name}"')
        self.task_input.setFocus()
        show_toast(self, "Task text added. Press Start task; Auren shows every step for approval before it runs.", "info")

    # ---- speed and interaction settings ------------------------------------
    def _save_speed(self, value: str) -> None:
        mode = (value or "").strip().lower()
        if mode not in ("fast", "balanced", "careful"):
            return
        self.services.settings.set("speed_mode", mode)
        show_toast(self, f"Speed mode: {mode}.", "info")

    def _toggle_takeover(self, state: int) -> None:
        enabled = bool(state)
        self.services.settings.set("takeover_pause", enabled)
        show_toast(
            self,
            "Auren pauses while you use the mouse or keyboard." if enabled else "Takeover pause is off.",
            "info",
        )

    def _toggle_plan_only(self, state: int) -> None:
        enabled = bool(state)
        self.services.settings.set("plan_only", enabled)
        show_toast(
            self,
            "Plan only: Auren will show the plan and run nothing." if enabled else "Plan only is off. Auren will run the next task.",
            "info",
        )

    def _toggle_voice_replies(self, state: int) -> None:
        enabled = bool(state)
        self.services.settings.set("voice_replies", enabled)
        if enabled and not voice.tts_available():
            show_toast(self, "Windows speech is not available on this system.", "warning")

    # ---- close ------------------------------------------------------------
    def closeEvent(self, event) -> None:  # noqa: N802
        try:
            if self._recorder.running:
                self._recorder.stop()
        except Exception:
            pass
        try:
            if self._overlay is not None:
                self._overlay.hide()
        except Exception:
            pass
        try:
            self.orchestrator.stop_task()
        except Exception:
            pass
        try:
            if self.services.activity is not None:
                self.services.activity.stop()
        except Exception:
            pass
        try:
            self.services.browser.close()
        except Exception:
            pass
        try:
            self.services.emergency.stop_hotkey_listener()
        except Exception:
            pass
        try:
            self._hotkeys.stop()
        except Exception:
            pass
        try:
            if self.tray is not None:
                self.tray.hide()
        except Exception:
            pass
        super().closeEvent(event)
