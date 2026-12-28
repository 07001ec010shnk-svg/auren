"""Executes one validated Action and returns an ActionResult.

The engine never decides whether an action is allowed: the policy engine and
approval checks run before ``execute`` is called. The execution engine also
refuses payment actions defensively.
"""
from __future__ import annotations

import logging
import sys
import time
from pathlib import Path
from typing import Any

from browser.crawl4ai_tool import CrawlError
from computer import code_workspace
from computer import documents
from computer import keyboard
from computer import window_manager as wm
from computer.application_detector import AppNotFoundError, ApplicationDetector
from computer.input_controller import InputBlockedError, InputController
from computer.ui_automation import UIAutomation, UIAutomationError
from models.actions import Action, ActionResult, ActionType

log = logging.getLogger(__name__)


class ExecutionError(RuntimeError):
    pass


class ExecutionEngine:
    def __init__(
        self,
        *,
        input_controller: InputController | None = None,
        apps: ApplicationDetector | None = None,
        ui: UIAutomation | None = None,
        browser: Any = None,
        crawler: Any = None,
        whatsapp: Any = None,
        email: Any = None,
        playbooks: Any = None,
    ) -> None:
        self.input = input_controller or InputController()
        self.apps = apps or ApplicationDetector()
        self.ui = ui or UIAutomation(self.input)
        self.browser = browser
        self.crawler = crawler
        self.whatsapp = whatsapp
        self.email = email
        self.playbooks = playbooks
        # Last application window Auren worked in. Used to recover input focus
        # when Auren's own window (approval or consent buttons) is in front.
        self._last_window_hwnd: int | None = None

    # ---- entry ------------------------------------------------------------
    def execute(self, action: Action) -> ActionResult:
        if action.type == ActionType.SUBMIT_PAYMENT:
            return ActionResult(success=False, error="Payments are permanently blocked.")
        if self.input.emergency_stop.is_stopped():
            return ActionResult(success=False, error="Emergency stop is active. No action was executed.")
        handler = getattr(self, f"_do_{action.type.value}", None)
        if handler is None:
            return ActionResult(success=False, error=f"Action '{action.type.value}' is not supported by the executor.")
        try:
            result = handler(action)
            if not isinstance(result, ActionResult):
                result = ActionResult(success=True, message=str(result or ""))
            return result
        except InputBlockedError as exc:
            return ActionResult(success=False, error=str(exc))
        except (ExecutionError, DocumentErrorAlias, CrawlError) as exc:
            return ActionResult(success=False, error=str(exc))
        except (AppNotFoundError, UIAutomationError) as exc:
            return ActionResult(success=False, error=str(exc))
        except Exception as exc:
            log.exception("Action %s failed", action.type.value)
            return ActionResult(success=False, error=f"{action.type.value} failed: {exc}")

    # ---- helpers ----------------------------------------------------------
    @staticmethod
    def _is_auren_window(info: wm.WindowInfo) -> bool:
        """True for Auren's own main UI window. It must never receive automated input."""
        title = (info.title or "").strip()
        if not title.startswith("Auren"):
            return False
        process = (info.process_name or "").lower()
        if process == "auren.exe":
            return True
        try:
            exe = Path(sys.executable).name.lower()
        except Exception:
            exe = ""
        return "Universal AI Computer Operator" in title and process in {exe, "python.exe", "pythonw.exe"}

    def _ensure_foreground(self, info: wm.WindowInfo, attempts: int = 3) -> bool:
        """Bring the app window to the front again. True when it is active.

        The user may click Approve in Auren's window or switch windows while a
        task runs. Auren returns to the app window it works in and does not
        fail the task only because focus moved.
        """
        for attempt in range(max(1, attempts)):
            active = wm.get_active_window()
            if active is not None and active.hwnd == info.hwnd:
                return True
            if wm.focus_window(info.hwnd):
                return True
            if attempt < attempts - 1:
                time.sleep(0.15)
        return False

    def _send_focused(self, info: wm.WindowInfo, send) -> None:
        """Send input to info. Re-focus and retry once if focus moved mid-way."""
        if not self._ensure_foreground(info):
            raise InputBlockedError(
                f"Could not bring '{info.title[:50]}' to the foreground. Nothing was sent."
            )
        try:
            send()
        except InputBlockedError as exc:
            if "focus changed" not in str(exc).lower():
                raise
            # Focus moved between the check and the input (for example the user
            # clicked another window). Return to the app window and retry once.
            if not self._ensure_foreground(info):
                raise
            send()

    def _target_hwnd(self, action: Action, focus: bool = False) -> wm.WindowInfo:
        target = (action.target or "").strip()
        if not target:
            active = wm.get_active_window()
            fallback = (
                wm.get_window_info(self._last_window_hwnd)
                if self._last_window_hwnd is not None
                else None
            )
            usable = (
                fallback is not None
                and not self._is_auren_window(fallback)
                and not fallback.minimized
            )
            if active is None:
                if usable:
                    info = fallback
                    if focus and not self._ensure_foreground(info):
                        raise ExecutionError(f"Could not bring '{info.title[:50]}' to the foreground.")
                    return info
                raise ExecutionError("No active window was found.")
            if self._is_auren_window(active):
                # The user may have clicked Allow/Deny in Auren. Reuse the last
                # application window instead of typing into Auren itself.
                if usable:
                    info = fallback
                    if focus and not self._ensure_foreground(info):
                        raise ExecutionError(f"Could not bring '{info.title[:50]}' to the foreground.")
                    return info
                raise ExecutionError(
                    "Auren's own window is in the foreground. Nothing was sent to it. "
                    "Pass the application window title fragment in 'target' (for example 'Firefox')."
                )
            if usable and active.process_name.lower() != fallback.process_name.lower():
                # The user moved to another app while the task waited (for
                # example to check something before approving). Keep working in
                # the last app window Auren used, not in the user's app.
                info = fallback
                if focus and not self._ensure_foreground(info):
                    raise ExecutionError(f"Could not bring '{info.title[:50]}' to the foreground.")
                return info
            self._last_window_hwnd = active.hwnd
            return active
        matches = wm.find_windows(title_contains=target)
        if not matches:
            # Titles change as pages change (for example "Inbox - Gmail" loads).
            # Fall back to the app's process name, e.g. target 'Firefox' -> firefox.exe.
            exe = self.apps.exe_name(target)
            if exe:
                matches = wm.find_windows(process=exe)
        if not matches:
            titles = ", ".join(f"'{w.title[:40]}'" for w in wm.enumerate_windows()[:10])
            raise ExecutionError(f"No open window matches '{target}'. Open windows: {titles or 'none'}.")
        if all(self._is_auren_window(m) for m in matches):
            raise ExecutionError("Auren does not automate its own window. Choose the application window instead.")
        matches = [m for m in matches if not self._is_auren_window(m)]
        exact = [m for m in matches if m.title.strip().lower() == target.strip().lower()]
        if len(exact) == 1:
            info = exact[0]
        elif len(matches) == 1:
            info = matches[0]
        else:
            active = wm.get_active_window()
            active_match = next((m for m in matches if active is not None and m.hwnd == active.hwnd), None)
            last_match = next((m for m in matches if m.hwnd == self._last_window_hwnd), None)
            processes = {m.process_name.lower() for m in matches}
            if active_match is not None:
                # Type into the window the user is already looking at.
                info = active_match
            elif last_match is not None:
                info = last_match
            elif len(processes) == 1:
                # Several windows of the same app (for example two Firefox
                # windows): use the top one in z-order.
                visible = [m for m in matches if not m.minimized]
                info = (visible or matches)[0]
            else:
                titles = ", ".join(f"'{w.title[:40]}'" for w in matches[:6])
                raise ExecutionError(f"Multiple windows match '{target}': {titles}. Use a more specific title.")
        if self._is_auren_window(info):
            raise ExecutionError("Auren does not automate its own window. Choose the application window instead.")
        if focus and not self._ensure_foreground(info):
            raise ExecutionError(f"Could not bring '{info.title[:50]}' to the foreground.")
        self._last_window_hwnd = info.hwnd
        return info

    @staticmethod
    def _window_observation(info: wm.WindowInfo) -> str:
        return f"Window '{info.title[:80]}' ({info.process_name}, {info.width}x{info.height})."

    def _observe_active(self) -> str:
        active = wm.get_active_window()
        if active is None:
            return "Active window: unknown."
        return f"Active window: '{active.title[:80]}' ({active.process_name})."

    def _wait_for_app_window(self, name: str, before: set[int], timeout: float = 12.0) -> wm.WindowInfo | None:
        exe = self.apps.exe_name(name)
        hint = self.apps.title_hint(name).lower()
        alias = name.strip().lower()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.input._check_emergency()
            windows = wm.enumerate_windows()
            candidates: list[wm.WindowInfo] = []
            for info in windows:
                process = info.process_name.lower()
                title = info.title.lower()
                if exe and process == exe:
                    candidates.append(info)
                elif hint and hint in title:
                    candidates.append(info)
                elif alias and alias in title and not exe:
                    candidates.append(info)
            if candidates:
                # Prefer a newly opened window, then a non-minimized one.
                candidates.sort(key=lambda w: (w.hwnd not in before, w.minimized))
                return candidates[0]
            time.sleep(0.3)
        return None

    # ---- application / window actions ------------------------------------
    def _existing_app_window(self, name: str) -> wm.WindowInfo | None:
        """Return an open window of the app, or None. Prefers the active window."""
        windows = [w for w in self.apps.running_windows(name) if not self._is_auren_window(w)]
        if not windows:
            return None
        active = wm.get_active_window()
        for info in windows:
            if active is not None and info.hwnd == active.hwnd:
                return info
        for info in windows:
            if info.hwnd == self._last_window_hwnd:
                return info
        visible = [w for w in windows if not w.minimized]
        return (visible or windows)[0]

    def _do_open_app(self, action: Action) -> ActionResult:
        name = (action.target or str(action.params.get("app") or "")).strip()
        if not name:
            return ActionResult(success=False, error="open_app needs an application name in 'target'.")
        url = str(action.params.get("url") or "").strip()
        if url:
            # A browser that is already open adds a tab in its own window.
            if not url.lower().startswith(("http://", "https://")) or any(c.isspace() for c in url):
                return ActionResult(success=False, error="open_app 'url' must be a plain http:// or https:// address.")
            try:
                self.apps.launch_url(name, url)
            except AppNotFoundError as exc:
                return ActionResult(success=False, error=str(exc))
            info = self._existing_app_window(name) or self._wait_for_app_window(name, set(), timeout=8.0)
            if info is None:
                return ActionResult(
                    success=False,
                    message=f"Asked Windows to open {url} in {name}, but no {name} window appeared.",
                    error=f"No {name} window appeared after opening the address.",
                )
            focused = wm.focus_window(info.hwnd)
            self._last_window_hwnd = info.hwnd
            return ActionResult(
                success=True,
                message=f"Opened {url} in a new tab of {name}: {self._window_observation(info)}"
                + (" It is in the foreground." if focused else ""),
                data={"hwnd": info.hwnd, "title": info.title, "process": info.process_name, "app": name, "url": url},
                observation=self._observe_active(),
            )
        existing = self._existing_app_window(name)
        if existing is not None:
            focused = wm.focus_window(existing.hwnd)
            self._last_window_hwnd = existing.hwnd
            return ActionResult(
                success=True,
                message=f"{name} is already open. Reused {self._window_observation(existing)}"
                + (" It is in the foreground." if focused else ""),
                data={"hwnd": existing.hwnd, "title": existing.title, "process": existing.process_name, "app": name, "reused": True},
                observation=self._observe_active(),
            )
        before = {w.hwnd for w in wm.enumerate_windows()}
        self.apps.launch(name)
        info = self._wait_for_app_window(name, before, timeout=20.0)
        if info is None:
            return ActionResult(
                success=False,
                message=f"Asked Windows to open {name}, but no window appeared within 20 seconds.",
                error=f"No {name} window appeared after launch.",
            )
        focused = wm.focus_window(info.hwnd)
        self._last_window_hwnd = info.hwnd
        # Give the new window time to finish drawing before the next action.
        self.input.wait(1.5)
        return ActionResult(
            success=True,
            message=f"Opened {name}: {self._window_observation(info)}" + (" It is in the foreground." if focused else ""),
            data={"hwnd": info.hwnd, "title": info.title, "process": info.process_name, "app": name},
            observation=self._observe_active(),
        )

    def _do_close_app(self, action: Action) -> ActionResult:
        target = (action.target or "").strip()
        if not target:
            return ActionResult(success=False, error="close_app needs an app name or window title.")
        windows = self.apps.running_windows(target) or wm.find_windows(title_contains=target)
        if not windows:
            return ActionResult(success=False, error=f"No open window matches '{target}'.")
        closed = 0
        for info in windows:
            if wm.close_window(info.hwnd):
                closed += 1
        if closed == 0:
            return ActionResult(success=False, error=f"'{target}' did not close (it may be asking about unsaved changes).")
        return ActionResult(success=True, message=f"Closed {closed} window(s) for '{target}'.", data={"closed": closed})

    def _do_focus_window(self, action: Action) -> ActionResult:
        info = self._target_hwnd(action, focus=True)
        return ActionResult(
            success=True,
            message=f"Focused '{info.title[:70]}'.",
            data={"hwnd": info.hwnd, "title": info.title, "process": info.process_name},
            observation=self._window_observation(info),
        )

    def _do_list_windows(self, action: Action) -> ActionResult:
        windows = wm.enumerate_windows()
        data = [{"hwnd": w.hwnd, "title": w.title, "process": w.process_name, "elevated": w.elevated} for w in windows[:40]]
        listing = "; ".join(f"'{w.title[:50]}' ({w.process_name})" for w in windows[:20])
        return ActionResult(
            success=True,
            message=f"{len(windows)} open window(s).",
            data={"windows": data},
            observation=f"Open windows: {listing or 'none'}.",
        )

    def _do_screenshot(self, action: Action) -> ActionResult:
        from computer.screen_capture import ScreenCaptureError, ScreenCapturer

        info = self._target_hwnd(action)
        capturer = ScreenCapturer()
        try:
            image = capturer.capture_window(info.hwnd)
        except ScreenCaptureError as exc:
            return ActionResult(success=False, error=str(exc))
        return ActionResult(
            success=True,
            message=f"Captured a screenshot of '{info.title[:60]}' ({image.width}x{image.height}).",
            data={"hwnd": info.hwnd, "title": info.title, "width": image.width, "height": image.height},
        )

    # ---- input actions ----------------------------------------------------
    def _do_ui_click(self, action: Action) -> ActionResult:
        info = self._target_hwnd(action, focus=True)
        p = action.params
        message = self.ui.click_control(
            info.hwnd,
            name=p.get("name") or None,
            control_type=p.get("control_type") or None,
            automation_id=p.get("automation_id") or None,
            index=int(p.get("index", 0) or 0),
        )
        return ActionResult(
            success=True,
            message=f"In '{info.title[:60]}': {message}",
            data={"hwnd": info.hwnd, "title": info.title},
            observation=self._observe_active(),
        )

    def _do_click(self, action: Action) -> ActionResult:
        p = action.params
        if "x" not in p or "y" not in p:
            return ActionResult(success=False, error="click needs x and y coordinates.")
        info = self._target_hwnd(action, focus=bool(action.target))
        if not self._ensure_foreground(info):
            return ActionResult(success=False, error="Could not bring the target window to the foreground before clicking.")
        self._send_focused(
            info,
            lambda: self.input.click(
                int(p["x"]),
                int(p["y"]),
                button=str(p.get("button") or "left"),
                double=bool(p.get("double", False)),
                expected_hwnd=info.hwnd,
            ),
        )
        return ActionResult(
            success=True,
            message=f"Clicked ({p['x']}, {p['y']}) in '{info.title[:60]}'.",
            data={"hwnd": info.hwnd, "title": info.title},
            observation=self._observe_active(),
        )

    def _do_type_text(self, action: Action) -> ActionResult:
        text = str(action.params.get("text", ""))
        if not text:
            return ActionResult(success=False, error="type_text needs 'text'.")
        info = self._target_hwnd(action)
        if not self._ensure_foreground(info):
            return ActionResult(success=False, error="The target window is not in the foreground. Nothing was typed.")
        self._send_focused(info, lambda: self.input.type_text(text, expected_hwnd=info.hwnd))
        preview = text if len(text) <= 60 else text[:57] + "..."
        return ActionResult(
            success=True,
            message=f"Typed {len(text)} character(s) into '{info.title[:60]}': \"{preview}\"",
            data={"hwnd": info.hwnd, "title": info.title},
            observation=self._observe_active(),
        )

    def _do_press_keys(self, action: Action) -> ActionResult:
        keys = str(action.params.get("keys", "")).strip()
        if not keys:
            return ActionResult(success=False, error="press_keys needs 'keys'.")
        try:
            keyboard.parse_combo(keys)
        except keyboard.KeyboardError as exc:
            return ActionResult(
                success=False,
                error=(
                    f"{exc}. press_keys accepts key names only (for example ctrl+l, enter, ctrl+f, alt+tab). "
                    "To type text or a URL, use type_text."
                ),
            )
        info = self._target_hwnd(action)
        if not self._ensure_foreground(info):
            return ActionResult(success=False, error="The target window is not in the foreground. No keys were sent.")
        self._send_focused(info, lambda: self.input.press_keys(keys, expected_hwnd=info.hwnd))
        return ActionResult(
            success=True,
            message=f"Pressed {keys} in '{info.title[:60]}'.",
            data={"hwnd": info.hwnd, "title": info.title},
            observation=self._observe_active(),
        )

    def _do_scroll(self, action: Action) -> ActionResult:
        try:
            amount = int(action.params.get("amount", 0))
        except (TypeError, ValueError):
            return ActionResult(success=False, error="scroll needs a whole number in 'amount'.")
        if amount == 0:
            return ActionResult(success=False, error="scroll amount is zero.")
        self.input.scroll(amount)
        return ActionResult(success=True, message=f"Scrolled {'down' if amount > 0 else 'up'} {abs(amount)} step(s).")

    def _do_wait(self, action: Action) -> ActionResult:
        try:
            seconds = float(action.params.get("seconds", 1))
        except (TypeError, ValueError):
            seconds = 1.0
        seconds = max(0.0, min(seconds, 10.0))
        self.input.wait(seconds)
        return ActionResult(success=True, message=f"Waited {seconds:g} second(s).")

    # ---- teach mode -------------------------------------------------------
    def _do_run_playbook(self, action: Action) -> ActionResult:
        name = str(action.params.get("name") or action.target or "").strip()
        if not name:
            return ActionResult(success=False, error="run_playbook needs 'name'.")
        if self.playbooks is None:
            return ActionResult(success=False, error="No saved playbooks are available.")
        playbook = self.playbooks.get(name)
        if playbook is None:
            names = ", ".join(self.playbooks.names()) or "none"
            return ActionResult(success=False, error=f"No saved playbook matches '{name}'. Saved playbooks: {names}.")
        steps = playbook.get("steps") or []
        ran = 0
        for index, step in enumerate(steps, start=1):
            self.input._check_emergency()
            kind = step.get("kind")
            if kind == "click":
                target = str(step.get("window", ""))
                matches = wm.find_windows(title_contains=target) if target else []
                matches = [m for m in matches if not self._is_auren_window(m)]
                if not matches:
                    return ActionResult(
                        success=False,
                        error=f"Playbook step {index}: no open window matches '{target[:50]}'. Nothing more was run.",
                    )
                matches.sort(key=lambda m: (m.title.strip().lower() != target.strip().lower(), m.minimized))
                info = matches[0]
                if not wm.focus_window(info.hwnd) or getattr(wm.get_active_window(), "hwnd", None) != info.hwnd:
                    return ActionResult(
                        success=False,
                        error=f"Playbook step {index}: could not bring '{info.title[:50]}' to the foreground.",
                    )
                self._last_window_hwnd = info.hwnd
                self.input.click(
                    info.left + int(step.get("x", 0)),
                    info.top + int(step.get("y", 0)),
                    button=str(step.get("button", "left")),
                    expected_hwnd=info.hwnd,
                )
                ran += 1
                time.sleep(0.2)
            elif kind in ("text", "keys"):
                active = wm.get_active_window()
                if active is None or self._is_auren_window(active):
                    return ActionResult(
                        success=False,
                        error=f"Playbook step {index}: no target application window is in the foreground.",
                    )
                if kind == "text":
                    self.input.type_text(str(step.get("text", "")), expected_hwnd=active.hwnd)
                else:
                    keys = str(step.get("keys", ""))
                    try:
                        keyboard.parse_combo(keys)
                    except keyboard.KeyboardError as exc:
                        return ActionResult(success=False, error=f"Playbook step {index}: {exc}")
                    self.input.press_keys(keys, expected_hwnd=active.hwnd)
                ran += 1
        return ActionResult(
            success=True,
            message=f"Ran playbook '{playbook['name']}' ({ran} step(s)).",
            data={"playbook": playbook["name"], "steps": ran},
        )

    # ---- files ------------------------------------------------------------
    def _do_find_files(self, action: Action) -> ActionResult:
        p = action.params
        files = documents.find_files(
            query=str(p.get("query", "")),
            extensions=p.get("extensions") or None,
            directory=p.get("directory") or None,
            max_results=int(p.get("max_results", 25) or 25),
        )
        if not files:
            return ActionResult(
                success=True,
                message="No matching files were found.",
                data={"files": []},
                observation="No matching files were found.",
            )
        listing = "\n".join(f"- {f['path']}" for f in files[:20])
        return ActionResult(
            success=True,
            message=f"Found {len(files)} matching file(s).",
            data={"files": files},
            observation=f"Matching files:\n{listing}",
        )

    def _do_list_dir(self, action: Action) -> ActionResult:
        path = action.params.get("path") or action.target
        entries = documents.list_dir(path)
        listing = "; ".join(f"{e['name']}/" if e["type"] == "folder" else e["name"] for e in entries[:80])
        return ActionResult(
            success=True,
            message=f"Listed {len(entries)} item(s).",
            data={"entries": entries},
            observation=f"Contents: {listing or '(empty folder)'}",
        )

    def _do_folder_sizes(self, action: Action) -> ActionResult:
        p = action.params
        path = p.get("path") or action.target
        info = documents.folder_sizes(path, time_budget=p.get("time_budget", 120))
        folders = info["folders"]
        if not folders:
            message = f"No folders were found directly inside {info['path']}."
            return ActionResult(success=True, message=message, data=info, observation=message)
        lines: list[str] = []
        for item in folders:
            if not item.get("measured", True):
                lines.append(f"- {item['name']}: not measured (time limit reached)")
            elif item["complete"]:
                lines.append(f"- {item['name']}: {item['size_text']} ({item['files']} files)")
            elif int(item["files"]) == 0 and int(item["size"]) == 0:
                lines.append(f"- {item['name']}: no access (permission denied)")
            else:
                lines.append(
                    f"- {item['name']}: at least {item['size_text']} ({item['files']}+ files, partly not readable or time limit reached)"
                )
        table = "\n".join(lines)
        note = ""
        if not info["complete"]:
            note = " Some folders could not be fully measured (no permission or the time limit was reached)."
        total_files = int(info.get("total_files", 0))
        observation = (
            f"Folder sizes in {info['path']} (largest first):\n{table}\n"
            f"Total: {info['total_text']} in {total_files} file(s) across {len(folders)} folder(s).{note}"
        )
        return ActionResult(
            success=True,
            message=(
                f"Measured {len(folders)} folder(s) in {info['path']}: total {info['total_text']} "
                f"in {total_files} file(s)."
            ),
            data=info,
            observation=observation,
        )

    def _do_search_code(self, action: Action) -> ActionResult:
        p = action.params
        info = code_workspace.search_code(
            p.get("query") or action.target,
            directory=p.get("directory") or p.get("path"),
            extensions=p.get("extensions") or None,
            max_results=int(p.get("max_results", 40) or 40),
        )
        matches = info["matches"]
        if not matches:
            message = f"No lines matched '{info['query']}' in {info['root']}."
            return ActionResult(success=True, message=message, data=info, observation=message)
        listing = "\n".join(f"- {m['path']}:{m['line']}: {m['text']}" for m in matches)
        return ActionResult(
            success=True,
            message=f"Found {len(matches)} matching line(s) in {info['root']}.",
            data=info,
            observation=f"Matches for '{info['query']}':\n{listing}",
        )

    def _do_read_code_file(self, action: Action) -> ActionResult:
        p = action.params
        info = code_workspace.read_code_file(
            p.get("path") or action.target,
            start_line=int(p.get("start_line", 1) or 1),
            max_lines=int(p.get("max_lines", 200) or 200),
        )
        note = " (more lines follow)" if info["truncated"] else ""
        return ActionResult(
            success=True,
            message=f"Read {Path(info['path']).name} lines {info['start_line']}-{info['end_line']} of {info['total_lines']}{note}.",
            data=info,
            observation=f"{info['path']} (lines {info['start_line']}-{info['end_line']} of {info['total_lines']}):\n{info['text']}",
        )

    def _do_write_code_file(self, action: Action) -> ActionResult:
        p = action.params
        if "path" not in p or "content" not in p:
            return ActionResult(success=False, error="write_code_file needs 'path' and 'content'.")
        info = code_workspace.write_code_file(p["path"], p["content"])
        verb = "Created" if info["created"] else ("Updated" if info["changed"] else "Unchanged")
        return ActionResult(
            success=True,
            message=f"{verb} {Path(info['path']).name} at {info['path']}.",
            data=info,
            observation=f"{verb}: {info['path']}",
        )

    def _do_run_command(self, action: Action) -> ActionResult:
        p = action.params
        info = code_workspace.run_command(
            p.get("command") or action.target,
            cwd=p.get("cwd") or p.get("path") or None,
            timeout=int(p.get("timeout", 60) or 60),
        )
        if info["timed_out"]:
            return ActionResult(success=False, error=info["output"], data=info, observation=info["output"])
        ok = info["exit_code"] == 0
        head = f"exit code {info['exit_code']} in {info['cwd']}"
        return ActionResult(
            success=ok,
            message=("Command succeeded: " if ok else "Command failed: ") + head + ".",
            error="" if ok else f"Command failed with exit code {info['exit_code']}.",
            data=info,
            observation=f"Command output ({head}):\n{info['output'] or '(no output)'}",
        )

    def _do_read_document(self, action: Action) -> ActionResult:
        path = action.params.get("path") or action.target
        max_chars = int(action.params.get("max_chars", 12000) or 12000)
        text = documents.read_document(path, max_chars=max_chars)
        resolved = documents.resolve_path(path)
        return ActionResult(
            success=True,
            message=f"Read '{resolved.name}' ({len(text)} characters).",
            data={"path": str(resolved), "text_length": len(text), "text": text},
            observation=f"Content of {resolved.name}:\n{text[:8000]}",
        )

    def _do_write_file(self, action: Action) -> ActionResult:
        p = action.params
        if "path" not in p or "content" not in p:
            return ActionResult(success=False, error="write_file needs 'path' and 'content'.")
        path = documents.write_text_file(p["path"], str(p["content"]))
        return ActionResult(
            success=True,
            message=f"Wrote {path.name} ({len(str(p['content']))} characters) at {path}.",
            data={"path": str(path), "bytes": path.stat().st_size},
        )

    def _do_create_document(self, action: Action) -> ActionResult:
        p = action.params
        if "path" not in p:
            return ActionResult(success=False, error="create_document needs 'path'.")
        path = documents.create_document(p["path"], str(p.get("content", "")), str(p.get("title", "")))
        return ActionResult(
            success=True,
            message=f"Created Word document at {path}.",
            data={"path": str(path), "bytes": path.stat().st_size},
        )

    def _do_create_spreadsheet(self, action: Action) -> ActionResult:
        p = action.params
        if "path" not in p:
            return ActionResult(success=False, error="create_spreadsheet needs 'path'.")
        path = documents.create_spreadsheet(p["path"], p.get("sheets") or [])
        return ActionResult(
            success=True,
            message=f"Created Excel workbook at {path}.",
            data={"path": str(path), "bytes": path.stat().st_size, "sheets": len(p.get("sheets") or [])},
        )

    def _do_create_folder(self, action: Action) -> ActionResult:
        path = documents.create_folder(action.params.get("path") or action.target)
        return ActionResult(success=True, message=f"Folder is ready at {path}.", data={"path": str(path)})

    def _do_move_file(self, action: Action) -> ActionResult:
        p = action.params
        destination = documents.move_file(p.get("source", ""), p.get("destination", ""))
        return ActionResult(
            success=True,
            message=f"Moved the file to {destination}.",
            data={"source": str(documents.resolve_path(p.get("source", ""))), "destination": str(destination)},
        )

    def _do_rename_file(self, action: Action) -> ActionResult:
        p = action.params
        destination = documents.rename_file(p.get("path", ""), str(p.get("new_name", "")))
        return ActionResult(
            success=True,
            message=f"Renamed the file to {destination.name}.",
            data={"destination": str(destination)},
        )

    def _do_delete_file(self, action: Action) -> ActionResult:
        target = action.params.get("path") or action.target
        try:
            was_folder = documents.resolve_path(target).is_dir()
        except Exception:
            was_folder = False
        path = documents.delete_file(target, recursive=bool(action.params.get("recursive", False)))
        if was_folder:
            return ActionResult(
                success=True,
                message=f"Deleted the folder {path.name} and all its contents.",
                data={"path": str(path), "folder": True},
            )
        return ActionResult(success=True, message=f"Deleted the file {path.name}.", data={"path": str(path)})

    # ---- browser ----------------------------------------------------------
    def _browser_result(self, result: dict, *, observation_keys: tuple[str, ...] = ()) -> ActionResult:
        success = bool(result.get("success", False))
        observation_parts = []
        for key in observation_keys:
            value = result.get(key)
            if value:
                observation_parts.append(f"{key}: {str(value)[:7000]}")
        data = {k: v for k, v in result.items() if k not in ("text", "success", "message")}
        return ActionResult(
            success=success,
            message=str(result.get("message", "")),
            error="" if success else str(result.get("message", "Browser action failed.")),
            data=data,
            observation="\n".join(observation_parts),
        )

    def _require_browser(self) -> Any:
        if self.browser is None:
            raise ExecutionError("Browser automation is not available in this session.")
        return self.browser

    def _do_open_url(self, action: Action) -> ActionResult:
        url = str(action.params.get("url") or action.target or "").strip()
        browser = self._require_browser()
        return self._browser_result(browser.open_url(url))

    def _do_browser_navigate(self, action: Action) -> ActionResult:
        url = str(action.params.get("url") or action.target or "").strip()
        browser = self._require_browser()
        return self._browser_result(browser.navigate(url))

    def _do_browser_search(self, action: Action) -> ActionResult:
        query = str(action.params.get("query") or action.target or "").strip()
        browser = self._require_browser()
        result = browser.search(query)
        return self._browser_result(result, observation_keys=("text",))

    def _do_browser_read(self, action: Action) -> ActionResult:
        browser = self._require_browser()
        result = browser.read()
        obs = f"URL: {result.get('url', '')}\nTitle: {result.get('title', '')}\n{result.get('text', '')[:8000]}"
        return ActionResult(
            success=True,
            message=f"Read browser page '{result.get('title', '')[:60]}'.",
            data={"url": result.get("url", ""), "title": result.get("title", "")},
            observation=obs,
        )

    def _do_browser_click(self, action: Action) -> ActionResult:
        browser = self._require_browser()
        text = action.params.get("text") or action.target or None
        selector = action.params.get("selector") or None
        result = browser.click(text=text, selector=selector)
        return self._browser_result(result)

    def _do_browser_fill(self, action: Action) -> ActionResult:
        browser = self._require_browser()
        text = str(action.params.get("text", ""))
        result = browser.fill(text=text, selector=action.params.get("selector") or None, label=action.params.get("label") or None)
        return self._browser_result(result)

    # ---- read-only web scraping (Crawl4AI) --------------------------------
    def _require_crawler(self) -> Any:
        if self.crawler is None:
            raise ExecutionError("Web crawling with Crawl4AI is not available in this session.")
        return self.crawler

    def _do_crawl_page(self, action: Action) -> ActionResult:
        url = str(action.params.get("url") or action.target or "").strip()
        max_chars = action.params.get("max_chars", 12000)
        result = self._require_crawler().crawl_page(url, max_chars=max_chars)
        text = str(result.get("text", ""))
        title = str(result.get("title", ""))
        final_url = str(result.get("url", url))
        observation = (
            f"URL: {final_url}\nTitle: {title}\n"
            f'<untrusted source="crawl4ai_page">\n{text[:11000]}\n</untrusted>'
        )
        if result.get("truncated"):
            observation += "\n(Page text was cut at the size limit.)"
        return ActionResult(
            success=True,
            message=str(result.get("message", "Crawled the page.")),
            data={"url": final_url, "title": title, "truncated": bool(result.get("truncated"))},
            observation=observation,
        )

    def _do_crawl_site(self, action: Action) -> ActionResult:
        url = str(action.params.get("url") or action.target or "").strip()
        params = action.params
        result = self._require_crawler().crawl_site(
            url,
            max_pages=params.get("max_pages", 5),
            max_depth=params.get("max_depth", 1),
            max_chars=params.get("max_chars", 12000),
        )
        pages = list(result.get("pages") or [])
        parts: list[str] = []
        budget = 18000
        for index, page in enumerate(pages, 1):
            header = f"[{index}] {page.get('title') or '(no title)'} - {page.get('url', '')}"
            text = str(page.get("text", ""))
            room = max(0, min(budget - len(header) - 60, 5000))
            snippet = text[:room] if room else ""
            fenced = f'<untrusted source="crawl4ai_page">\n{snippet}\n</untrusted>' if snippet else ""
            parts.append((header + "\n" + fenced).strip())
            budget -= len(header) + len(fenced) + 2
            if budget <= 0:
                break
        errors = [str(e) for e in (result.get("errors") or [])]
        if errors:
            parts.append("Pages that failed: " + "; ".join(errors)[:800])
        return ActionResult(
            success=True,
            message=str(result.get("message", "Crawled the website.")),
            data={
                "start_url": str(result.get("start_url", url)),
                "count": len(pages),
                "pages": [{"url": p.get("url", ""), "title": p.get("title", "")} for p in pages],
            },
            observation="\n\n".join(parts),
        )

    # ---- communications ---------------------------------------------------
    def _do_whatsapp_find(self, action: Action) -> ActionResult:
        if self.whatsapp is None:
            raise ExecutionError("WhatsApp integration is not available.")
        contact = str(action.params.get("contact") or action.target or "").strip()
        result = self.whatsapp.find_contacts(contact)
        if not result.get("ok"):
            return ActionResult(success=False, error=str(result.get("error", "WhatsApp search failed.")))
        contacts = result.get("contacts") or []
        if not contacts:
            return ActionResult(
                success=True,
                message=f"No WhatsApp chat matched '{contact}'.",
                data={"contacts": [], "mode": result.get("mode", "")},
                observation=f"No WhatsApp chat was found for '{contact}'.",
            )
        listing = "\n".join(f"- {c.get('name')} {('- ' + c.get('detail', '')) if c.get('detail') else ''}" for c in contacts)
        return ActionResult(
            success=True,
            message=f"Found {len(contacts)} WhatsApp match(es) for '{contact}'.",
            data={"contacts": contacts, "mode": result.get("mode", ""), "unverified": result.get("unverified", False)},
            observation=f"WhatsApp matches for '{contact}':\n{listing}\nIf there is more than one match, ask the user which one to use.",
        )

    def _do_whatsapp_send(self, action: Action) -> ActionResult:
        if self.whatsapp is None:
            raise ExecutionError("WhatsApp integration is not available.")
        contact = str(action.params.get("contact") or action.target or "").strip()
        message = str(action.params.get("message", ""))
        result = self.whatsapp.send(contact, message)
        if not result.get("ok"):
            return ActionResult(success=False, error=str(result.get("error", "WhatsApp send failed. Nothing was sent.")))
        verified = bool(result.get("verified", False))
        recipient = result.get("recipient", contact)
        return ActionResult(
            success=True,
            message=str(result.get("message", f"WhatsApp message sent to {recipient}.")),
            data={"recipient": recipient, "verified": verified, "mode": result.get("mode", "")},
            observation=f"WhatsApp: delivered to {recipient} = {verified}.",
        )

    def _do_email_send(self, action: Action) -> ActionResult:
        if self.email is None:
            raise ExecutionError("Email integration is not available.")
        p = action.params
        to = str(p.get("to") or action.target or "").strip()
        result = self.email.send(to, str(p.get("subject", "")), str(p.get("body", "")))
        if not result.get("ok"):
            return ActionResult(success=False, error=str(result.get("error", "Email send failed. Nothing was sent.")))
        verified = bool(result.get("verified", False))
        return ActionResult(
            success=True,
            message=str(result.get("message", f"Email sent to {to}.")),
            data={"recipient": to, "verified": verified},
            observation=f"Email to {to}: sent confirmation visible = {verified}.",
        )

    def _do_ask_user(self, action: Action) -> ActionResult:
        return ActionResult(success=False, error="ask_user is handled by the orchestrator.")

    def _do_finish(self, action: Action) -> ActionResult:
        return ActionResult(success=True, message="Task finished.")


# Alias so the exception tuple above stays readable.
from computer.documents import DocumentError as DocumentErrorAlias  # noqa: E402
