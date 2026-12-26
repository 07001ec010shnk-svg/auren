"""Small always-on-top live view overlay (Skydive-style status panel)."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget


class LiveOverlay(QWidget):
    pause_clicked = Signal()
    resume_clicked = Signal()
    stop_clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setWindowTitle("Auren live view")
        self.setFixedSize(372, 306)
        self._paused = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        root = QFrame()
        root.setObjectName("overlayRoot")
        root.setStyleSheet(
            "QFrame#overlayRoot { background:#0F172A; border:1px solid #334155; border-radius:12px; }"
            "QLabel#overlayTitle { color:#F8FAFC; font-size:13px; font-weight:700; }"
            "QLabel#overlayStatus { color:#CBD5E1; font-size:12px; }"
            "QLabel#overlayPreview { background:#020617; color:#64748B; border-radius:8px; font-size:11px; }"
            "QPushButton { background:#1E293B; color:#E2E8F0; border:1px solid #334155; border-radius:7px; padding:5px 10px; font-size:12px; }"
            "QPushButton#overlayStop { background:#7F1D1D; border-color:#B91C1C; color:#FEE2E2; font-weight:700; }"
        )
        outer.addWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)

        head = QHBoxLayout()
        title = QLabel("Auren live view")
        title.setObjectName("overlayTitle")
        head.addWidget(title)
        head.addStretch(1)
        self.close_btn = QPushButton("Hide")
        self.close_btn.clicked.connect(self.hide)
        head.addWidget(self.close_btn)
        layout.addLayout(head)

        self.preview = QLabel("Waiting for the first frame…")
        self.preview.setObjectName("overlayPreview")
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setFixedSize(348, 190)
        self.preview.setScaledContents(True)
        layout.addWidget(self.preview)

        self.status = QLabel("Ready.")
        self.status.setObjectName("overlayStatus")
        self.status.setWordWrap(True)
        self.status.setFixedHeight(34)
        layout.addWidget(self.status)

        buttons = QHBoxLayout()
        self.pause_btn = QPushButton("Pause")
        self.pause_btn.clicked.connect(self._toggle_pause)
        self.stop_btn = QPushButton("Stop task")
        self.stop_btn.setObjectName("overlayStop")
        self.stop_btn.clicked.connect(self.stop_clicked.emit)
        buttons.addWidget(self.pause_btn)
        buttons.addWidget(self.stop_btn)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self.set_paused(False)
        self._place()

    def _place(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        self.move(area.right() - self.width() - 16, area.top() + 16)

    def set_status(self, text: str) -> None:
        self.status.setText(str(text or "")[:160])

    def set_preview(self, pixmap) -> None:
        if pixmap is None or pixmap.isNull():
            self.preview.clear()
            self.preview.setText("Preview not available for this window.")
            return
        self.preview.setPixmap(pixmap)

    def set_paused(self, paused: bool) -> None:
        self._paused = bool(paused)
        self.pause_btn.setText("Resume" if self._paused else "Pause")

    def _toggle_pause(self) -> None:
        if self._paused:
            self.resume_clicked.emit()
        else:
            self.pause_clicked.emit()

    def show_without_focus(self) -> None:
        self._place()
        self.show()
        self.raise_()
