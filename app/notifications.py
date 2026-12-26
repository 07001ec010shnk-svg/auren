"""Small notification helpers (toast banner and confirmation dialog)."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QLabel, QMessageBox, QWidget


class Toast(QLabel):
    def __init__(self, parent: QWidget, text: str, kind: str = "info", ms: int = 3800) -> None:
        super().__init__(text, parent)
        self.setObjectName("toast")
        self.setProperty("kind", kind)
        self.setAlignment(Qt.AlignCenter)
        self.setWordWrap(False)
        self.setMaximumWidth(640)
        self.adjustSize()
        self.style().unpolish(self)
        self.style().polish(self)
        self._reposition()
        self.raise_()
        self.show()
        QTimer.singleShot(ms, self.close)

    def _reposition(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        x = max(10, (parent.width() - self.width()) // 2)
        y = max(10, parent.height() - self.height() - 46)
        self.move(x, y)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self.close()


def show_toast(parent: QWidget, text: str, kind: str = "info", ms: int = 3800) -> None:
    window = parent.window() if parent is not None else None
    if window is None:
        return
    old = getattr(window, "_active_toast", None)
    if old is not None:
        try:
            old.close()
        except Exception:
            pass
    toast = Toast(window, text, kind, ms)
    window._active_toast = toast  # type: ignore[attr-defined]


def confirm(parent: QWidget, title: str, text: str) -> bool:
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setText(text)
    box.setIcon(QMessageBox.Question)
    yes = box.addButton("Yes", QMessageBox.YesRole)
    box.addButton("Cancel", QMessageBox.NoRole)
    box.exec()
    return box.clickedButton() is yes
