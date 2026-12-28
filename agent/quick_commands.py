"""Fixed local commands that run with no AI model and no API key.

Only exact phrases match, so a normal task never runs one by accident. Every
matched command still goes through the local policy engine and the emergency
stop before the execution engine runs it.
"""
from __future__ import annotations

from models.actions import Action, ActionType

_OPEN_APPS = {
    "open notepad": "Notepad",
    "open calculator": "Calculator",
    "open settings": "Settings",
    "open paint": "Paint",
}

_KEYS = {
    "press enter": "enter",
    "press escape": "esc",
    "mute": "volumemute",
    "volume up": "volumeup",
    "volume down": "volumedown",
}

_SCROLL = {
    "scroll down": 3,
    "scroll up": -3,
}


def match_quick_command(text: str) -> Action | None:
    """Return the fixed action for an exact quick phrase, or None."""
    phrase = " ".join(str(text or "").strip().lower().split()).rstrip(".!?")
    if phrase in _OPEN_APPS:
        return Action(type=ActionType.OPEN_APP, target=_OPEN_APPS[phrase], reason="Built-in quick command")
    if phrase in _KEYS:
        return Action(type=ActionType.PRESS_KEYS, params={"keys": _KEYS[phrase]}, reason="Built-in quick command")
    if phrase in _SCROLL:
        return Action(type=ActionType.SCROLL, params={"amount": _SCROLL[phrase]}, reason="Built-in quick command")
    return None
