"""Short first-start setup dialog: welcome, privacy, API key, first task."""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

FIRST_EXAMPLE = "Open Notepad and type a short meeting note"


class SetupDialog(QDialog):
    """Four short pages shown when Auren has no Gemini key yet."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        save_key: Callable[[str], bool],
        use_example: Callable[[str], None],
    ) -> None:
        super().__init__(parent)
        self._save_key = save_key
        self._use_example = use_example
        self.setWindowTitle("Auren setup")
        self.setMinimumWidth(520)

        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        self.pages = QStackedWidget()
        layout.addWidget(self.pages)

        # 1. Welcome
        self.pages.addWidget(self._page(
            "Welcome to Auren",
            "Auren carries out tasks in plain language on your Windows computer: apps, files, "
            "documents, the browser and email.\n\nIt plans the task, checks each action with the "
            "local safety engine, and asks you before anything risky.\n\n"
            "Auren never makes payments. That rule cannot be turned off.",
        ))

        # 2. What is sent
        self.pages.addWidget(self._page(
            "What leaves your computer",
            "Your task text and the text it reads on screen go to Google Gemini in the cloud, "
            "because Gemini makes the plan.\n\n"
            "A screenshot goes to Gemini only after you approve it. Private windows (banking, "
            "login, password managers) are never captured.\n\n"
            "Your API key is stored in Windows Credential Manager, not in a file. "
            "The payment blocker, approvals and emergency stop run on this computer.",
        ))

        # 3. API key
        key_page = QWidget()
        key_layout = QVBoxLayout(key_page)
        key_layout.setSpacing(10)
        key_layout.addWidget(self._title("Add your Google Gemini API key"))
        key_note = QLabel(
            "A free key is available at https://aistudio.google.com/apikey. "
            "You can also skip this and add the key later in Settings.\n\n"
            "Built-in commands such as \"open notepad\" or \"scroll down\" work without a key."
        )
        key_note.setWordWrap(True)
        key_layout.addWidget(key_note)
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.Password)
        self.key_edit.setPlaceholderText("Paste your Gemini API key here…")
        key_layout.addWidget(self.key_edit)
        key_row = QHBoxLayout()
        self.save_key_btn = QPushButton("Save key")
        self.save_key_btn.setObjectName("primary")
        self.save_key_btn.clicked.connect(self._on_save_key)
        key_row.addWidget(self.save_key_btn)
        key_row.addStretch(1)
        key_layout.addLayout(key_row)
        self.key_status = QLabel("")
        self.key_status.setWordWrap(True)
        self.key_status.setObjectName("mutedSmall")
        key_layout.addWidget(self.key_status)
        key_layout.addStretch(1)
        self.pages.addWidget(key_page)

        # 4. First task
        example_page = QWidget()
        example_layout = QVBoxLayout(example_page)
        example_layout.setSpacing(10)
        example_layout.addWidget(self._title("Try one example task"))
        example_note = QLabel(
            f"Example: \"{FIRST_EXAMPLE}\"\n\n"
            "You can type it yourself on the Home page, or use the example there.\n"
            "Press Ctrl + Alt + Shift + S at any time for the emergency stop."
        )
        example_note.setWordWrap(True)
        example_layout.addWidget(example_note)
        self.use_example_btn = QPushButton("Use this example in the task box")
        self.use_example_btn.setObjectName("primary")
        self.use_example_btn.clicked.connect(self._on_use_example)
        example_layout.addWidget(self.use_example_btn, alignment=Qt.AlignLeft)
        example_layout.addStretch(1)
        self.pages.addWidget(example_page)

        nav = QHBoxLayout()
        self.skip_btn = QPushButton("Skip setup")
        self.skip_btn.setObjectName("ghost")
        self.skip_btn.clicked.connect(self.reject)
        self.back_btn = QPushButton("Back")
        self.back_btn.setObjectName("ghost")
        self.back_btn.clicked.connect(self.back_page)
        self.next_btn = QPushButton("Next")
        self.next_btn.setObjectName("primary")
        self.next_btn.clicked.connect(self.next_page)
        nav.addWidget(self.skip_btn)
        nav.addStretch(1)
        nav.addWidget(self.back_btn)
        nav.addWidget(self.next_btn)
        layout.addLayout(nav)
        self._update_nav()

    @staticmethod
    def _title(text: str) -> QLabel:
        label = QLabel(text)
        label.setStyleSheet("font-size: 17px; font-weight: 700;")
        label.setWordWrap(True)
        return label

    def _page(self, title: str, body: str) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(10)
        layout.addWidget(self._title(title))
        text = QLabel(body)
        text.setWordWrap(True)
        layout.addWidget(text)
        layout.addStretch(1)
        return page

    @property
    def page_index(self) -> int:
        return self.pages.currentIndex()

    def next_page(self) -> None:
        if self.pages.currentIndex() < self.pages.count() - 1:
            self.pages.setCurrentIndex(self.pages.currentIndex() + 1)
            self._update_nav()

    def back_page(self) -> None:
        if self.pages.currentIndex() > 0:
            self.pages.setCurrentIndex(self.pages.currentIndex() - 1)
            self._update_nav()

    def _update_nav(self) -> None:
        index = self.pages.currentIndex()
        last = index == self.pages.count() - 1
        self.back_btn.setEnabled(index > 0)
        self.next_btn.setText("Close" if last else "Next")
        self.next_btn.setVisible(not last)
        self.skip_btn.setVisible(True)

    def _on_save_key(self) -> None:
        key = self.key_edit.text().strip()
        if not key:
            self.key_status.setText("Paste your Gemini API key first.")
            return
        if self._save_key(key):
            self.key_edit.clear()
            self.key_status.setText("Key saved in Windows Credential Manager. Test it in Settings.")
        else:
            self.key_status.setText("Could not save the key to Windows Credential Manager. Add it in Settings.")

    def _on_use_example(self) -> None:
        self._use_example(FIRST_EXAMPLE)
        self.accept()
