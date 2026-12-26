"""Auren dark theme: colours, fonts and the global stylesheet."""
from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication

COLORS = {
    "bg": "#0B0F17",
    "bg_soft": "#0F1420",
    "panel": "#121826",
    "card": "#161D2E",
    "card_hover": "#1B2437",
    "border": "#232C42",
    "text": "#E6EAF2",
    "muted": "#8A94A8",
    "accent": "#5B8DEF",
    "accent_strong": "#7AA2FF",
    "accent_soft": "#1C2A4A",
    "success": "#34D399",
    "warning": "#FBBF24",
    "danger": "#F87171",
    "danger_soft": "#3A1D22",
}

FONT_FAMILY = "Segoe UI"

QSS = """
* {
    font-family: 'Segoe UI', 'Inter', sans-serif;
    font-size: 13px;
    color: #E6EAF2;
}
QMainWindow, QWidget#root, QWidget#page, QWidget#sidebar {
    background: #0B0F17;
}
QWidget#sidebar {
    background: #0E1320;
    border-right: 1px solid #1B2335;
}
QLabel#brand {
    font-size: 22px;
    font-weight: 800;
    letter-spacing: 3px;
    color: #F3F6FC;
}
QLabel#brandSub {
    font-size: 11px;
    color: #8A94A8;
}
QLabel#pageTitle {
    font-size: 26px;
    font-weight: 700;
    color: #F3F6FC;
}
QLabel#heroTitle {
    font-size: 34px;
    font-weight: 800;
    color: #F5F8FF;
}
QLabel#subtitle {
    font-size: 14px;
    color: #8A94A8;
}
QLabel#sectionTitle {
    font-size: 15px;
    font-weight: 700;
    color: #E6EAF2;
}
QLabel#muted, QLabel#mutedSmall {
    color: #8A94A8;
}
QLabel#mutedSmall { font-size: 12px; }
QLabel#cardTitle {
    font-size: 14px;
    font-weight: 700;
}
QLabel#fieldLabel {
    font-size: 12px;
    font-weight: 600;
    color: #A7B0C2;
}
QLabel#badge {
    background: #1C2A4A;
    color: #9DBBFF;
    border-radius: 9px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 600;
}
QLabel#badge[state="success"] { background: #12352B; color: #6EE7B7; }
QLabel#badge[state="warning"] { background: #3A2E12; color: #FCD34D; }
QLabel#badge[state="danger"] { background: #3A1D22; color: #FCA5A5; }
QLabel#mono {
    font-family: 'Cascadia Mono', 'Consolas', monospace;
    font-size: 12px;
    color: #B8C2D6;
}
QFrame#card {
    background: #121826;
    border: 1px solid #1F2940;
    border-radius: 14px;
}
QFrame#cardAccent {
    background: #121826;
    border: 1px solid #2C4480;
    border-radius: 14px;
}
QFrame#approvalCard {
    background: #1A1622;
    border: 1px solid #8B5CF6;
    border-radius: 14px;
}
QFrame#consentCard {
    background: #141C2A;
    border: 1px solid #3B82F6;
    border-radius: 14px;
}
QFrame#dangerCard {
    background: #1F1318;
    border: 1px solid #7F2B34;
    border-radius: 14px;
}
QPushButton {
    background: #1A2236;
    border: 1px solid #283350;
    border-radius: 9px;
    padding: 8px 14px;
    font-weight: 600;
    color: #E6EAF2;
}
QPushButton:hover { background: #222C45; border-color: #34446B; }
QPushButton:pressed { background: #161D2E; }
QPushButton:disabled { color: #5C657A; background: #131A29; border-color: #1C2438; }
QPushButton#primary {
    background: #4C7DF0;
    border: 1px solid #5B8DEF;
    color: #FFFFFF;
    padding: 10px 22px;
}
QPushButton#primary:hover { background: #5B8DEF; }
QPushButton#primary:disabled { background: #233252; color: #7F8DA8; border-color: #233252; }
QPushButton#danger {
    background: #B91C1C;
    border: 1px solid #DC2626;
    color: #FFFFFF;
}
QPushButton#danger:hover { background: #DC2626; }
QPushButton#ghost {
    background: transparent;
    border: 1px solid #283350;
    color: #B8C2D6;
}
QPushButton#ghost:hover { background: #182036; }
QPushButton#chip {
    background: #131B2C;
    border: 1px solid #22304D;
    border-radius: 16px;
    padding: 8px 14px;
    font-weight: 500;
    color: #B8C6E4;
    text-align: left;
}
QPushButton#chip:hover { background: #1B2740; border-color: #3B5CA8; color: #FFFFFF; }
QPushButton#navButton {
    background: transparent;
    border: none;
    border-radius: 9px;
    padding: 10px 14px;
    text-align: left;
    font-weight: 600;
    color: #8A94A8;
    font-size: 13px;
}
QPushButton#navButton:hover { background: #141C2E; color: #D6DEEE; }
QPushButton#navButton:checked {
    background: #17233E;
    color: #FFFFFF;
    border-left: 2px solid #5B8DEF;
}
QPlainTextEdit, QTextEdit, QLineEdit, QSpinBox, QComboBox {
    background: #0D1320;
    border: 1px solid #24304A;
    border-radius: 10px;
    padding: 9px 11px;
    selection-background-color: #2D4A8A;
    color: #E6EAF2;
}
QPlainTextEdit:focus, QTextEdit:focus, QLineEdit:focus, QSpinBox:focus, QComboBox:focus {
    border-color: #4C7DF0;
}
QPlainTextEdit#taskInput {
    font-size: 15px;
    padding: 14px;
    border-radius: 14px;
    background: #0F1626;
    border: 1px solid #2A3A5E;
}
QPlainTextEdit#taskInput:focus { border-color: #5B8DEF; }
QTextBrowser {
    background: #0D1320;
    border: 1px solid #1F2940;
    border-radius: 12px;
    padding: 10px;
}
QListWidget, QTableWidget, QTreeWidget {
    background: #0D1320;
    border: 1px solid #1F2940;
    border-radius: 12px;
    alternate-background-color: #101727;
    outline: 0;
}
QListWidget::item { padding: 8px 10px; border-radius: 6px; }
QListWidget::item:hover { background: #141D30; }
QListWidget::item:selected { background: #1A2A4C; color: #FFFFFF; }
QTableWidget::item { padding: 6px 8px; }
QTableWidget::item:selected { background: #1A2A4C; }
QHeaderView::section {
    background: #111827;
    color: #8A94A8;
    border: none;
    border-bottom: 1px solid #1F2940;
    padding: 8px 8px;
    font-size: 11px;
    font-weight: 700;
}
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #26324D; border-radius: 5px; min-height: 28px; }
QScrollBar::handle:vertical:hover { background: #36476B; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar:horizontal { background: transparent; height: 10px; }
QScrollBar::handle:horizontal { background: #26324D; border-radius: 5px; min-width: 28px; }
QCheckBox { spacing: 8px; color: #D6DEEE; }
QCheckBox::indicator { width: 16px; height: 16px; border-radius: 4px; border: 1px solid #3A4A6E; background: #0D1320; }
QCheckBox::indicator:checked { background: #4C7DF0; border-color: #5B8DEF; }
QProgressBar {
    background: #0D1320;
    border: 1px solid #1F2940;
    border-radius: 6px;
    height: 10px;
    text-align: center;
    color: transparent;
}
QProgressBar::chunk { background: #4C7DF0; border-radius: 6px; }
QSplitter::handle { background: #1B2335; }
QToolTip { background: #161D2E; color: #E6EAF2; border: 1px solid #2A3A5E; padding: 5px; }
QLabel#toast {
    background: #1B2438;
    border: 1px solid #2E3D62;
    border-radius: 10px;
    padding: 9px 18px;
    font-weight: 600;
}
QLabel#toast[kind="error"] { background: #3A1D22; border-color: #7F2B34; color: #FECACA; }
QLabel#toast[kind="success"] { background: #12352B; border-color: #1F6B52; color: #A7F3D0; }
QLabel#toast[kind="warning"] { background: #3A2E12; border-color: #7A5B16; color: #FDE68A; }
QLabel#imagePreview {
    background: #0A0F1A;
    border: 1px solid #24304A;
    border-radius: 10px;
    padding: 4px;
}
"""


def apply_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    palette = QPalette()
    palette.setColor(QPalette.Window, QColor(COLORS["bg"]))
    palette.setColor(QPalette.WindowText, QColor(COLORS["text"]))
    palette.setColor(QPalette.Base, QColor("#0D1320"))
    palette.setColor(QPalette.AlternateBase, QColor("#101727"))
    palette.setColor(QPalette.Text, QColor(COLORS["text"]))
    palette.setColor(QPalette.Button, QColor("#1A2236"))
    palette.setColor(QPalette.ButtonText, QColor(COLORS["text"]))
    palette.setColor(QPalette.Highlight, QColor("#2D4A8A"))
    palette.setColor(QPalette.HighlightedText, QColor("#FFFFFF"))
    palette.setColor(QPalette.ToolTipBase, QColor("#161D2E"))
    palette.setColor(QPalette.ToolTipText, QColor(COLORS["text"]))
    palette.setColor(QPalette.PlaceholderText, QColor(COLORS["muted"]))
    app.setPalette(palette)
    app.setFont(QFont(FONT_FAMILY, 10))
    app.setStyleSheet(QSS)
