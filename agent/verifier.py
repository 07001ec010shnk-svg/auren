"""Local verification of action results after execution."""
from __future__ import annotations

import os
from dataclasses import dataclass

from computer import documents
from computer import window_manager as wm
from models.actions import Action, ActionResult, ActionType


@dataclass
class VerifyOutcome:
    verified: bool
    note: str


class Verifier:
    def verify(self, action: Action, result: ActionResult) -> VerifyOutcome:
        if not result.success:
            return VerifyOutcome(False, "The action did not succeed.")
        t = action.type
        p = action.params
        try:
            if t == ActionType.OPEN_APP:
                hwnd = result.data.get("hwnd")
                info = wm.get_window_info(int(hwnd)) if hwnd else None
                if info is None:
                    return VerifyOutcome(False, "The application window is no longer present.")
                return VerifyOutcome(True, f"Window '{info.title[:50]}' exists.")
            if t == ActionType.FOCUS_WINDOW:
                active = wm.get_active_window()
                if active and result.data.get("hwnd") and active.hwnd == result.data.get("hwnd"):
                    return VerifyOutcome(True, "The window is in the foreground.")
                return VerifyOutcome(False, "The window is not confirmed to be in the foreground.")
            if t == ActionType.WRITE_CODE_FILE:
                path = documents.resolve_path(p.get("path", ""))
                if not path.is_file():
                    return VerifyOutcome(False, f"The file {path} was not found on disk.")
                return VerifyOutcome(True, f"File exists ({path.stat().st_size} bytes).")
            if t in (ActionType.WRITE_FILE, ActionType.CREATE_DOCUMENT, ActionType.CREATE_SPREADSHEET):
                path = documents.resolve_path(p.get("path", ""))
                if t in (ActionType.CREATE_DOCUMENT,):
                    path = documents.ensure_file_extension(path, ".docx")
                if t in (ActionType.CREATE_SPREADSHEET,):
                    path = documents.ensure_file_extension(path, ".xlsx")
                if not path.is_file():
                    return VerifyOutcome(False, f"The file {path} was not found on disk.")
                if path.stat().st_size <= 0:
                    return VerifyOutcome(False, f"The file {path} is empty.")
                return VerifyOutcome(True, f"File exists ({path.stat().st_size} bytes).")
            if t == ActionType.CREATE_FOLDER:
                path = documents.resolve_path(p.get("path") or action.target or "")
                return VerifyOutcome(path.is_dir(), "Folder exists." if path.is_dir() else "Folder was not found.")
            if t in (ActionType.MOVE_FILE, ActionType.RENAME_FILE, ActionType.DELETE_FILE):
                if t == ActionType.DELETE_FILE:
                    path = documents.resolve_path(p.get("path") or action.target or "")
                    return VerifyOutcome(not path.exists(), "File removed." if not path.exists() else "The file still exists.")
                destination = result.data.get("destination") or result.data.get("path")
                if t == ActionType.MOVE_FILE:
                    destination = result.data.get("destination") or p.get("destination")
                if not destination:
                    return VerifyOutcome(False, "No destination was recorded.")
                dest_path = documents.resolve_path(destination)
                if t == ActionType.MOVE_FILE and dest_path.is_dir():
                    return VerifyOutcome(False, "The destination is a folder, not the moved file.")
                ok = dest_path.exists()
                if t == ActionType.MOVE_FILE:
                    source = documents.resolve_path(p.get("source", ""))
                    ok = ok and not source.exists()
                elif t == ActionType.RENAME_FILE:
                    source = documents.resolve_path(p.get("path", ""))
                    ok = ok and not source.exists()
                return VerifyOutcome(ok, "Filesystem change confirmed." if ok else "The filesystem change was not confirmed.")
            if t in (ActionType.WHATSAPP_SEND, ActionType.EMAIL_SEND):
                verified = bool(result.data.get("verified", False))
                return VerifyOutcome(
                    verified,
                    "Delivery confirmed by the application." if verified else "The application did not show a delivery confirmation.",
                )
        except Exception as exc:
            return VerifyOutcome(False, f"Verification error: {exc}")
        return VerifyOutcome(True, "Reported successful by the executor.")
