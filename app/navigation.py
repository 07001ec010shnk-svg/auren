"""Sidebar navigation for Auren."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QButtonGroup, QLabel, QPushButton, QVBoxLayout, QWidget

NAV_ITEMS = (
    ("home", "Home", "Ask Auren"),
    ("assistant", "Assistant", "Live task and approvals"),
    ("computer", "Computer", "Windows and apps"),
    ("history", "History", "Past tasks"),
    ("safety", "Safety", "Control and limits"),
    ("settings", "Settings", "Gemini and preferences"),
)


class NavigationBar(QWidget):
    navigate = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("sidebar")
        self.setFixedWidth(214)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 22, 16, 16)
        layout.setSpacing(6)

        brand = QLabel("◆ AUREN")
        brand.setObjectName("brand")
        layout.addWidget(brand)
        sub = QLabel("Universal AI computer operator")
        sub.setObjectName("brandSub")
        sub.setWordWrap(True)
        layout.addWidget(sub)
        layout.addSpacing(22)

        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[str, QPushButton] = {}
        for key, label, tip in NAV_ITEMS:
            btn = QPushButton(f"  {label}")
            btn.setObjectName("navButton")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setToolTip(tip)
            btn.clicked.connect(lambda _checked=False, k=key: self.navigate.emit(k))
            self._group.addButton(btn)
            self._buttons[key] = btn
            layout.addWidget(btn)

        layout.addStretch(1)
        foot = QLabel("Auren acts only on your computer.\nPayments are permanently blocked.")
        foot.setObjectName("mutedSmall")
        foot.setWordWrap(True)
        layout.addWidget(foot)

    def set_active(self, key: str) -> None:
        button = self._buttons.get(key)
        if button is not None:
            button.setChecked(True)
