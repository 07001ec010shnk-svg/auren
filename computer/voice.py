"""Voice input and output with Windows Speech (built in, no cloud).

Speech output uses SAPI through ``win32com``. Speech input starts a short
PowerShell helper that uses the Windows System.Speech recognizer once.
Nothing is sent to a third-party voice service.
"""
from __future__ import annotations

import logging
import re
import subprocess
import sys
import threading

log = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"

_URL_RE = re.compile(r"https?://\S+")
_MARKUP_RE = re.compile(r"[#*_`>]+")


class VoiceError(RuntimeError):
    pass


def clean_for_speech(text: str, limit: int = 600) -> str:
    """Turn a task summary into short plain text for reading aloud."""
    value = str(text or "")
    value = _URL_RE.sub(" link ", value)
    value = _MARKUP_RE.sub(" ", value)
    value = " ".join(value.split())
    if len(value) > limit:
        value = value[: limit - 3].rsplit(" ", 1)[0] + "..."
    return value


def tts_available() -> bool:
    if not IS_WINDOWS:
        return False
    try:
        import win32com.client  # noqa: F401

        return True
    except Exception:
        return False


def _sapi_speak(text: str, rate: int) -> None:
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    try:
        voice = win32com.client.Dispatch("SAPI.SpVoice")
        try:
            voice.Rate = max(-5, min(5, int(rate)))
        except Exception:
            pass
        voice.Speak(text)
    finally:
        try:
            pythoncom.CoUninitialize()
        except Exception:
            pass


def speak(text: str, rate: int = 1) -> bool:
    """Read text aloud in a background thread. Returns False when unavailable."""
    cleaned = clean_for_speech(text)
    if not cleaned or not tts_available():
        return False

    def _run() -> None:
        try:
            _sapi_speak(cleaned, rate)
        except Exception:
            log.debug("Speech output failed", exc_info=True)

    threading.Thread(target=_run, name="AurenVoice", daemon=True).start()
    return True


_DICTATE_SCRIPT = "\n".join(
    [
        "$ErrorActionPreference = 'Stop'",
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8",
        "Add-Type -AssemblyName System.Speech",
        "$rec = New-Object System.Speech.Recognition.SpeechRecognitionEngine",
        "$rec.SetInputToDefaultAudioDevice()",
        "$rec.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar))",
        "$rec.InitialSilenceTimeout = [TimeSpan]::FromSeconds(6)",
        "$rec.BabbleTimeout = [TimeSpan]::FromSeconds(4)",
        "$rec.EndSilenceTimeout = [TimeSpan]::FromSeconds(1)",
        "$result = $rec.Recognize([TimeSpan]::FromSeconds(12))",
        "if ($result) { Write-Output $result.Text } else { Write-Error 'No speech was recognized.'; exit 1 }",
    ]
)


def listen_once(timeout: float = 25.0) -> str:
    """Listen for one English phrase with the Windows speech recognizer."""
    if not IS_WINDOWS:
        raise VoiceError("Voice input is only available on Windows.")
    command = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", _DICTATE_SCRIPT]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=flags,
        )
    except subprocess.TimeoutExpired as exc:
        raise VoiceError("Voice input timed out. Press the microphone button and try again.") from exc
    except Exception as exc:
        raise VoiceError(f"Voice input could not start: {exc}") from exc
    text = " ".join((proc.stdout or "").split())
    if proc.returncode != 0 or not text:
        detail = " ".join((proc.stderr or proc.stdout or "").split())[:200]
        raise VoiceError("Speech was not recognized. Check your microphone. " + detail)
    return text
