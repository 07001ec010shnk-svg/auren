"""Small PySide6 window used as a real UI Automation target in tests.

It is launched as a separate process so Auren's UIA layer can drive it:
- window title: "Auren Test Target"
- QLineEdit  automationId "nameEdit",  accessible name "Your name"
- QPushButton "Greet" automationId "greetButton"
- QLabel automationId "resultLabel" (its accessible name is its text)
"""
from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget


def main() -> int:
    app = QApplication(sys.argv)
    window = QWidget()
    window.setWindowTitle("Auren Test Target")

    layout = QVBoxLayout(window)
    edit = QLineEdit()
    edit.setObjectName("nameEdit")
    edit.setAccessibleName("Your name")
    button = QPushButton("Greet")
    button.setObjectName("greetButton")
    label = QLabel("Result: (none)")
    label.setObjectName("resultLabel")

    def greet() -> None:
        name = edit.text().strip()
        label.setText(f"Hello, {name}!")

    button.clicked.connect(greet)
    layout.addWidget(edit)
    layout.addWidget(button)
    layout.addWidget(label)

    window.resize(360, 160)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
