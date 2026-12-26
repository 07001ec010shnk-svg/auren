"""Windows UI Automation layer built on comtypes (UIAutomationCore).

Controls are found by name, control type or automation id. A semantic
Invoke pattern is used when the control supports it; otherwise Auren clicks
the control's on-screen rectangle through the guarded InputController.

pywinauto is not used because its native win32ui extension needs the MFC
runtime, which is not present on every Windows machine.
"""
from __future__ import annotations

import logging
import threading
from typing import Any

from computer import window_manager as wm
from computer.input_controller import InputController
from safety.emergency_stop import EMERGENCY_STOP, EmergencyStop

log = logging.getLogger(__name__)

# UI Automation control type ids -> readable names.
_CONTROL_TYPES: dict[int, str] = {
    50000: "Button", 50001: "Calendar", 50002: "CheckBox", 50003: "ComboBox",
    50004: "Edit", 50005: "Hyperlink", 50006: "Image", 50007: "ListItem",
    50008: "List", 50009: "Menu", 50010: "MenuBar", 50011: "MenuItem",
    50012: "ProgressBar", 50013: "RadioButton", 50014: "ScrollBar", 50015: "Slider",
    50016: "Spinner", 50017: "StatusBar", 50018: "Tab", 50019: "TabItem",
    50020: "Text", 50021: "ToolBar", 50022: "ToolTip", 50023: "Tree",
    50024: "TreeItem", 50025: "Custom", 50026: "Group", 50027: "Thumb",
    50028: "DataGrid", 50029: "DataItem", 50030: "Document", 50031: "SplitButton",
    50032: "Window", 50033: "Pane", 50034: "Header", 50035: "HeaderItem",
    50036: "Table", 50037: "TitleBar", 50038: "Separator", 50039: "SemanticZoom",
    50040: "AppBar",
}
_TYPE_ALIASES = {
    "textbox": "edit", "text field": "edit", "textfield": "edit", "input": "edit",
    "link": "hyperlink", "check box": "checkbox", "radio button": "radiobutton",
    "combo box": "combobox", "tab item": "tabitem", "menu item": "menuitem",
    "list item": "listitem", "tree item": "treeitem", "data item": "dataitem",
    "push button": "button", "label": "text", "static": "text",
}
_UIA_IMPORT_LOCK = threading.Lock()
_UIA_MODULE: Any = None


class UIAutomationError(RuntimeError):
    pass


def _clean(text: Any) -> str:
    return " ".join(str(text or "").split())


def _load_uia() -> Any:
    global _UIA_MODULE
    with _UIA_IMPORT_LOCK:
        if _UIA_MODULE is not None:
            return _UIA_MODULE
        try:
            import comtypes.client

            comtypes.client.GetModule("UIAutomationCore.dll")
            from comtypes.gen import UIAutomationClient as UIA
        except Exception as exc:
            raise UIAutomationError(f"Windows UI Automation is not available: {exc}") from exc
        _UIA_MODULE = UIA
        return UIA


class UIAutomation:
    def __init__(self, input_controller: InputController | None = None, emergency_stop: EmergencyStop | None = None) -> None:
        self.input = input_controller or InputController()
        self.emergency_stop = emergency_stop or EMERGENCY_STOP
        self._uia = None

    def available(self) -> bool:
        if not wm.is_windows():
            return False
        try:
            _load_uia()
            return True
        except UIAutomationError:
            return False

    # ---- UIA core ---------------------------------------------------------
    def _automation(self):
        if self._uia is None:
            UIA = _load_uia()
            try:
                import comtypes.client

                self._uia = comtypes.client.CreateObject(UIA.CUIAutomation, interface=UIA.IUIAutomation)
            except Exception as exc:
                raise UIAutomationError(f"Could not start UI Automation: {exc}") from exc
        return self._uia

    def _element(self, hwnd: int):
        info = self.input.check_window(hwnd)
        if info.elevated:
            raise UIAutomationError("Elevated windows cannot be automated.")
        uia = self._automation()
        try:
            element = uia.ElementFromHandle(hwnd)
        except Exception as exc:
            raise UIAutomationError(f"Could not connect to the window: {exc}") from exc
        if element is None:
            raise UIAutomationError("The window is not available for UI Automation.")
        return element

    def _descendants(self, element, cap: int = 400) -> list[Any]:
        uia = self._automation()
        UIA = _load_uia()
        try:
            found = element.FindAll(UIA.TreeScope_Descendants, uia.CreateTrueCondition())
        except Exception:
            return []
        items: list[Any] = []
        try:
            count = min(int(found.Length), cap)
        except Exception:
            return []
        for index in range(count):
            try:
                items.append(found.GetElement(index))
            except Exception:
                continue
        return items

    @staticmethod
    def _cname(element: Any) -> str:
        try:
            return _clean(element.CurrentName)
        except Exception:
            return ""

    @staticmethod
    def _ctype(element: Any):
        try:
            return int(element.CurrentControlType)
        except Exception:
            return 0

    @staticmethod
    def _ctype_name(element: Any) -> str:
        return _CONTROL_TYPES.get(UIAutomation._ctype(element), str(UIAutomation._ctype(element)))

    @staticmethod
    def _caid(element: Any) -> str:
        try:
            return str(element.CurrentAutomationId or "")
        except Exception:
            return ""

    @staticmethod
    def _rect(element: Any) -> tuple[int, int, int, int]:
        try:
            rect = element.CurrentBoundingRectangle
            return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
        except Exception:
            return (0, 0, 0, 0)

    @staticmethod
    def _enabled(element: Any) -> bool:
        try:
            return bool(element.CurrentIsEnabled)
        except Exception:
            return True

    # ---- public API -------------------------------------------------------
    def list_controls(self, hwnd: int, limit: int = 80) -> list[dict[str, Any]]:
        """Return accessible controls with names, types and rectangles."""
        self.input._check_emergency()
        element = self._element(hwnd)
        controls: list[dict[str, Any]] = []
        for child in self._descendants(element, cap=max(100, limit * 3)):
            name = self._cname(child)
            auto_id = self._caid(child)
            if not name and not auto_id:
                continue
            left, top, right, bottom = self._rect(child)
            if right - left <= 0 or bottom - top <= 0:
                continue
            controls.append(
                {
                    "name": name[:120],
                    "control_type": self._ctype_name(child),
                    "automation_id": auto_id,
                    "left": left,
                    "top": top,
                    "right": right,
                    "bottom": bottom,
                    "enabled": self._enabled(child),
                }
            )
            if len(controls) >= limit:
                break
        return controls

    def _find(
        self,
        hwnd: int,
        name: str | None,
        control_type: str | None,
        automation_id: str | None,
        index: int = 0,
    ):
        element = self._element(hwnd)
        name_lower = _clean(name).lower()
        type_lower = _clean(control_type).lower()
        type_lower = _TYPE_ALIASES.get(type_lower, type_lower)
        auto_lower = _clean(automation_id).lower()
        if not (name_lower or type_lower or auto_lower):
            raise UIAutomationError("Give a control name, control type or automation id.")
        matches: list[Any] = []
        seen_names: list[str] = []
        for child in self._descendants(element, cap=500):
            c_name = self._cname(child)
            c_type = self._ctype_name(child).lower()
            c_auto = self._caid(child).lower()
            if name_lower and name_lower not in c_name.lower():
                continue
            if type_lower and type_lower != c_type:
                continue
            if auto_lower and auto_lower != c_auto:
                continue
            matches.append(child)
            if len(seen_names) < 12 and c_name:
                seen_names.append(c_name[:40])
        if not matches:
            hint = f" Visible controls include: {', '.join(seen_names)}." if seen_names else ""
            raise UIAutomationError(f"No matching accessible control was found.{hint}")
        if index < 0 or index >= len(matches):
            raise UIAutomationError(f"Only {len(matches)} matching control(s) exist; index {index} is out of range.")
        return matches[index]

    def click_control(
        self,
        hwnd: int,
        name: str | None = None,
        control_type: str | None = None,
        automation_id: str | None = None,
        index: int = 0,
    ) -> str:
        self.input._check_emergency()
        UIA = _load_uia()
        child = self._find(hwnd, name, control_type, automation_id, index)
        label = self._cname(child) or control_type or automation_id or "control"
        if not self._enabled(child):
            raise UIAutomationError(f"Control '{label}' is disabled.")
        # 1. Semantic invoke pattern (no mouse movement).
        try:
            pattern = child.GetCurrentPattern(UIA.UIA_InvokePatternId)
            invoke = pattern.QueryInterface(UIA.IUIAutomationInvokePattern)
            invoke.Invoke()
            return f"Invoked control '{label}'."
        except Exception:
            pass
        # 2. Semantic selection / toggle patterns.
        for pattern_id, iface_name in (
            (UIA.UIA_SelectionItemPatternId, "IUIAutomationSelectionItemPattern"),
            (UIA.UIA_TogglePatternId, "IUIAutomationTogglePattern"),
        ):
            try:
                pattern = child.GetCurrentPattern(pattern_id)
                iface = getattr(UIA, iface_name)
                semantic = pattern.QueryInterface(iface)
                if hasattr(semantic, "Select"):
                    semantic.Select()
                else:
                    semantic.Toggle()
                return f"Activated control '{label}'."
            except Exception:
                continue
        # 3. Guarded click on the control's on-screen rectangle.
        left, top, right, bottom = self._rect(child)
        if right - left <= 0 or bottom - top <= 0:
            raise UIAutomationError(f"Control '{label}' has no usable on-screen position.")
        self.input.check_window(hwnd)
        if not wm.focus_window(hwnd, 1.5):
            raise UIAutomationError(f"Could not bring the window to the foreground to click '{label}'.")
        self.input.click((left + right) // 2, (top + bottom) // 2, expected_hwnd=hwnd)
        return f"Clicked control '{label}'."

    def set_text(
        self,
        hwnd: int,
        text: str,
        name: str | None = None,
        control_type: str | None = None,
        automation_id: str | None = None,
        index: int = 0,
    ) -> str:
        self.input._check_emergency()
        UIA = _load_uia()
        child = self._find(hwnd, name, control_type, automation_id, index)
        label = self._cname(child) or control_type or automation_id or "control"
        # 1. Value pattern.
        try:
            pattern = child.GetCurrentPattern(UIA.UIA_ValuePatternId)
            value = pattern.QueryInterface(UIA.IUIAutomationValuePattern)
            value.SetValue(text)
            return f"Entered text into '{label}'."
        except Exception:
            pass
        # 2. Focus the control, select all, type through guarded input.
        left, top, right, bottom = self._rect(child)
        if right - left <= 0 or bottom - top <= 0:
            raise UIAutomationError(f"Control '{label}' has no usable on-screen position.")
        if not wm.focus_window(hwnd, 1.5):
            raise UIAutomationError(f"Could not bring the window to the foreground to fill '{label}'.")
        self.input.click((left + right) // 2, (top + bottom) // 2, expected_hwnd=hwnd)
        self.input.press_keys("ctrl+a", expected_hwnd=hwnd)
        self.input.type_text(text, expected_hwnd=hwnd)
        return f"Entered text into '{label}'."

    def get_text(
        self,
        hwnd: int,
        name: str | None = None,
        control_type: str | None = None,
        automation_id: str | None = None,
        index: int = 0,
    ) -> str:
        UIA = _load_uia()
        child = self._find(hwnd, name, control_type, automation_id, index)
        try:
            pattern = child.GetCurrentPattern(UIA.UIA_ValuePatternId)
            value = pattern.QueryInterface(UIA.IUIAutomationValuePattern)
            return _clean(value.CurrentValue)
        except Exception:
            pass
        try:
            pattern = child.GetCurrentPattern(UIA.UIA_TextPatternId)
            text_pattern = pattern.QueryInterface(UIA.IUIAutomationTextPattern)
            return _clean(text_pattern.DocumentRange.GetText(-1))
        except Exception:
            return self._cname(child)

    def read_window_text(self, hwnd: int, limit: int = 4000) -> str:
        """Collect readable text from the window's accessible controls."""
        self.input._check_emergency()
        element = self._element(hwnd)
        parts: list[str] = []
        total = 0
        for child in self._descendants(element, cap=300):
            name = self._cname(child)
            if name and name not in parts:
                parts.append(name)
                total += len(name)
                if total >= limit:
                    break
        title = ""
        try:
            title = element.CurrentName or ""
        except Exception:
            title = wm.get_window_title(hwnd)
        full = " | ".join(parts)
        if title and not full.startswith(title):
            full = f"{title} {full}".strip()
        return full[:limit]
