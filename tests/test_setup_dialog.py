"""First-start setup dialog: pages, key save and example callback."""
from __future__ import annotations


def test_setup_dialog_pages_and_callbacks():
    from PySide6.QtWidgets import QApplication

    from app.setup_dialog import FIRST_EXAMPLE, SetupDialog

    app = QApplication.instance() or QApplication([])
    saved: list[str] = []
    examples: list[str] = []
    dialog = SetupDialog(save_key=lambda key: saved.append(key) or True, use_example=examples.append)
    try:
        assert dialog.pages.count() == 4
        assert dialog.page_index == 0
        assert dialog.back_btn.isEnabled() is False

        dialog.next_page()
        dialog.next_page()
        assert dialog.page_index == 2
        dialog.key_edit.setText("test-key-value")
        dialog.save_key_btn.click()
        assert saved == ["test-key-value"]
        assert "saved" in dialog.key_status.text().lower()

        dialog.next_page()
        assert dialog.page_index == 3
        assert dialog.next_btn.isVisible() is False
        dialog.use_example_btn.click()
        assert examples == [FIRST_EXAMPLE]
    finally:
        dialog.deleteLater()
        app.processEvents()
