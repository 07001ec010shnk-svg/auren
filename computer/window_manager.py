"""Window enumeration, inspection and focus control (pywin32)."""
from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass
from typing import Iterable

import psutil

try:  # Windows only
    import win32api
    import win32con
    import win32gui
    import win32process
    import win32security
except Exception:  # pragma: no cover - non-Windows
    win32api = win32con = win32gui = win32process = win32security = None

log = logging.getLogger(__name__)

# Windows that must never receive automated input.
PROTECTED_CLASSES = {
    "Progman",
    "WorkerW",
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "TaskSwitcherWnd",
    "MultitaskingViewFrame",
    "ForegroundStaging",
    "XamlExplorerHostIslandWindow",
    "LockScreenBackstopFrame",
    "LogonUI",
    "Winlogon",
    "Windows.UI.Core.CoreWindow",
}


def is_windows() -> bool:
    return win32gui is not None


@dataclass
class WindowInfo:
    hwnd: int
    title: str
    class_name: str
    pid: int
    process_name: str
    left: int
    top: int
    right: int
    bottom: int
    minimized: bool = False
    elevated: bool = False

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    @property
    def is_protected(self) -> bool:
        return self.class_name in PROTECTED_CLASSES

    def to_dict(self) -> dict:
        return asdict(self)


class WindowError(RuntimeError):
    pass


def _process_name(pid: int) -> str:
    try:
        return psutil.Process(pid).name()
    except Exception:
        return ""


def _is_elevated_pid(pid: int) -> bool:
    """True when the process runs with an elevated (admin) token."""
    if win32security is None or not pid:
        return False
    try:
        handle = win32api.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        token = win32security.OpenProcessToken(handle, win32con.TOKEN_QUERY)
        elevated = bool(win32security.GetTokenInformation(token, win32security.TokenElevation))
        return elevated
    except Exception:
        # If the token cannot be opened, assume it is more privileged than us.
        return True


def get_window_info(hwnd: int) -> WindowInfo | None:
    if not is_windows():
        return None
    try:
        if not win32gui.IsWindow(hwnd):
            return None
        title = win32gui.GetWindowText(hwnd)
        class_name = win32gui.GetClassName(hwnd)
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        minimized = bool(win32gui.IsIconic(hwnd))
        return WindowInfo(
            hwnd=hwnd,
            title=title,
            class_name=class_name,
            pid=pid,
            process_name=_process_name(pid),
            left=left,
            top=top,
            right=right,
            bottom=bottom,
            minimized=minimized,
            elevated=_is_elevated_pid(pid),
        )
    except Exception as exc:
        log.debug("get_window_info failed for hwnd %s: %s", hwnd, exc)
        return None


def enumerate_windows(visible_only: bool = True, include_elevated: bool = True) -> list[WindowInfo]:
    """Return top-level application windows with a title, in z-order (top first)."""
    if not is_windows():
        return []
    handles: list[int] = []

    def _collect(hwnd: int, _extra: object) -> bool:
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            if not win32gui.GetWindowText(hwnd):
                return True
            ex_style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
            if ex_style & win32con.WS_EX_TOOLWINDOW:
                return True
            if win32gui.GetWindow(hwnd, win32con.GW_OWNER) and not (ex_style & win32con.WS_EX_APPWINDOW):
                return True
            handles.append(hwnd)
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_collect, None)
    except Exception:
        pass
    result: list[WindowInfo] = []
    for hwnd in handles:
        info = get_window_info(hwnd)
        if info is None:
            continue
        if visible_only and not info.title:
            continue
        if not include_elevated and info.elevated:
            continue
        result.append(info)
    return result


def get_active_window() -> WindowInfo | None:
    if not is_windows():
        return None
    try:
        hwnd = win32gui.GetForegroundWindow()
        return get_window_info(hwnd) if hwnd else None
    except Exception:
        return None


def get_window_title(hwnd: int) -> str:
    try:
        return win32gui.GetWindowText(hwnd) if is_windows() else ""
    except Exception:
        return ""


def find_windows(
    title_contains: str | None = None,
    process: str | None = None,
    class_name: str | None = None,
    exclude_classes: Iterable[str] = (),
) -> list[WindowInfo]:
    """Find visible top-level windows by title fragment / process / class."""
    title_lower = (title_contains or "").lower().strip()
    process_lower = (process or "").lower().strip()
    if process_lower and not process_lower.endswith(".exe"):
        process_lower += ".exe"
    excluded = set(exclude_classes)
    matches: list[WindowInfo] = []
    for info in enumerate_windows():
        if info.class_name in excluded:
            continue
        if title_lower and title_lower not in info.title.lower():
            continue
        if process_lower and info.process_name.lower() != process_lower:
            continue
        if class_name and info.class_name != class_name:
            continue
        matches.append(info)
    return matches


def focus_window(hwnd: int, wait_seconds: float = 2.0) -> bool:
    """Bring a window to the foreground and confirm it is active."""
    if not is_windows():
        return False
    info = get_window_info(hwnd)
    if info is None:
        return False
    if info.elevated and not _is_elevated_pid(psutil.Process().pid):
        # Never try to drive elevated windows.
        return False
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        if _is_foreground(hwnd):
            return True
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            _force_foreground(hwnd)
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            if _is_foreground(hwnd):
                return True
            time.sleep(0.05)
        return _is_foreground(hwnd)
    except Exception as exc:
        log.debug("focus_window failed: %s", exc)
        return False


def _is_foreground(hwnd: int) -> bool:
    try:
        fg = win32gui.GetForegroundWindow()
        if fg == hwnd:
            return True
        # Owned/dialog windows: compare root owner.
        root = win32gui.GetAncestor(fg, win32con.GA_ROOTOWNER) if fg else 0
        return root == hwnd
    except Exception:
        return False


def _force_foreground(hwnd: int) -> None:
    """Attach to the foreground thread so Windows allows the focus change."""
    try:
        fg = win32gui.GetForegroundWindow()
        fg_thread, _ = win32process.GetWindowThreadProcessId(fg) if fg else (0, 0)
        target_thread, _ = win32process.GetWindowThreadProcessId(hwnd)
        current_thread = win32api.GetCurrentThreadId()
        attached: list[int] = []
        for thread in {fg_thread, target_thread}:
            if thread and thread != current_thread:
                try:
                    win32process.AttachThreadInput(current_thread, thread, True)
                    attached.append(thread)
                except Exception:
                    pass
        try:
            win32gui.BringWindowToTop(hwnd)
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
            win32gui.SetForegroundWindow(hwnd)
        finally:
            for thread in attached:
                try:
                    win32process.AttachThreadInput(current_thread, thread, False)
                except Exception:
                    pass
    except Exception as exc:
        log.debug("_force_foreground failed: %s", exc)


def close_window(hwnd: int, wait_seconds: float = 3.0) -> bool:
    """Ask a window to close politely (WM_CLOSE)."""
    if not is_windows():
        return False
    try:
        if not win32gui.IsWindow(hwnd):
            return True
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            if not win32gui.IsWindow(hwnd):
                return True
            time.sleep(0.1)
        return not win32gui.IsWindow(hwnd)
    except Exception:
        return False


def window_geometry(hwnd: int) -> tuple[int, int, int, int] | None:
    info = get_window_info(hwnd)
    if info is None:
        return None
    return (info.left, info.top, info.right, info.bottom)
