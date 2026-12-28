"""Find, detect and launch Windows applications by friendly name.

Launch is limited to resolved executables, registered App Paths, Start Menu
shortcuts and a small set of Windows settings URIs. No arbitrary command
lines and no shell=True.
"""
from __future__ import annotations

import glob
import logging
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from browser import browser_detect
from computer import window_manager as wm

log = logging.getLogger(__name__)

# alias -> candidate executable names, relative glob paths, or URIs
APP_ALIASES: dict[str, dict] = {
    "notepad": {"exe": "notepad.exe", "title_hint": "Notepad"},
    "chrome": {
        "exe": "chrome.exe",
        "paths": [
            r"%PROGRAMFILES%\Google\Chrome\Application\chrome.exe",
            r"%PROGRAMFILES(X86)%\Google\Chrome\Application\chrome.exe",
            r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
        ],
    },
    "edge": {
        "exe": "msedge.exe",
        "paths": [
            r"%PROGRAMFILES(X86)%\Microsoft\Edge\Application\msedge.exe",
            r"%PROGRAMFILES%\Microsoft\Edge\Application\msedge.exe",
        ],
    },
    "excel": {"exe": "EXCEL.EXE"},
    "word": {"exe": "WINWORD.EXE"},
    "powerpoint": {"exe": "POWERPNT.EXE"},
    "explorer": {"exe": "explorer.exe"},
    "vscode": {
        "exe": "Code.exe",
        "paths": [
            r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe",
            r"%PROGRAMFILES%\Microsoft VS Code\Code.exe",
        ],
        "title_hint": "Visual Studio Code",
    },
    "whatsapp": {
        "exe": "WhatsApp.exe",
        "paths": [
            r"%LOCALAPPDATA%\WhatsApp\WhatsApp.exe",
            r"%LOCALAPPDATA%\Programs\WhatsApp\WhatsApp.exe",
            r"%LOCALAPPDATA%\WhatsApp\app-*\WhatsApp.exe",
            r"%PROGRAMFILES%\WindowsApps\*WhatsApp*\WhatsApp.exe",
        ],
        "title_hint": "WhatsApp",
        "store": True,
        "processes": ["whatsapp.exe", "whatsapp.root.exe", "whatsapp beta.exe"],
    },
    "freebuff": {
        "exe": "Freebuff.exe",
        "paths": [
            r"%LOCALAPPDATA%\Programs\@codebufffreebuff-desktop\Freebuff.exe",
            r"%LOCALAPPDATA%\Programs\Freebuff\Freebuff.exe",
            r"%LOCALAPPDATA%\Programs\freebuff-desktop\Freebuff.exe",
            r"%PROGRAMFILES%\Freebuff\Freebuff.exe",
        ],
        "title_hint": "Freebuff",
    },
    "firefox": {
        "exe": "firefox.exe",
        "paths": [
            r"%PROGRAMFILES%\Mozilla Firefox\firefox.exe",
            r"%PROGRAMFILES(X86)%\Mozilla Firefox\firefox.exe",
        ],
        "title_hint": "Firefox",
    },
    "calculator": {"exe": "calc.exe", "title_hint": "Calculator"},
    "paint": {"exe": "mspaint.exe", "title_hint": "Paint"},
    "settings": {"uri": "ms-settings:"},
    "control panel": {"exe": "control.exe"},
    "task manager": {"exe": "taskmgr.exe"},
}

# Friendly names that map to one alias.
_EXTRA_ALIASES = {
    "google chrome": "chrome",
    "chrome browser": "chrome",
    "microsoft edge": "edge",
    "ms edge": "edge",
    "msedge": "edge",
    "file explorer": "explorer",
    "windows explorer": "explorer",
    "vs code": "vscode",
    "visual studio code": "vscode",
    "code": "vscode",
    "ms word": "word",
    "microsoft word": "word",
    "winword": "word",
    "ms excel": "excel",
    "microsoft excel": "excel",
    "ms powerpoint": "powerpoint",
    "microsoft powerpoint": "powerpoint",
    "calc": "calculator",
    "ms paint": "paint",
    "mspaint": "paint",
    "whatsapp desktop": "whatsapp",
    "freebuff desktop": "freebuff",
    "free buff": "freebuff",
    "mozilla firefox": "firefox",
    "firefox browser": "firefox",
    "windows settings": "settings",
    "microsoft store": "store",
}
APP_ALIASES["store"] = {"exe": "WinStore.App.exe"}

# Exposed to Gemini so it uses a known friendly name.
KNOWN_APPS = [
    "Notepad", "Default browser", "Chrome", "Firefox", "Edge", "Excel", "Word", "PowerPoint",
    "File Explorer", "VS Code", "WhatsApp", "FreeBuff", "Calculator", "Paint", "Settings",
    "Microsoft Store",
]

_DEFAULT_BROWSER_NAMES = {"default browser", "default", "system browser", "my browser", "web browser"}


class AppNotFoundError(RuntimeError):
    pass


_STORE_APP_IDS: dict[str, str] = {}


def _store_app_id(display_name: str) -> str:
    """Return the AppUserModelId of a Microsoft Store app, or ''."""
    key = (display_name or "").strip().lower()
    if not key:
        return ""
    if key in _STORE_APP_IDS:
        return _STORE_APP_IDS[key]
    app_id = ""
    if os.name == "nt":
        script = (
            "$n = $env:AUREN_STORE_APP_NAME; "
            "Get-StartApps | Where-Object { $_.Name -eq $n } | "
            "Select-Object -First 1 -ExpandProperty AppID"
        )
        try:
            env = dict(os.environ, AUREN_STORE_APP_NAME=(display_name or "").strip())
            done = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True,
                text=True,
                timeout=15,
                env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            lines = [line.strip() for line in (done.stdout or "").splitlines() if line.strip()]
            app_id = lines[0] if lines else ""
            if not app_id or "!" not in app_id:
                app_id = ""
        except Exception:
            app_id = ""
    _STORE_APP_IDS[key] = app_id
    return app_id


@dataclass
class AppInfo:
    name: str
    kind: str  # exe | shortcut | uri
    target: str
    running_pids: list[int] = field(default_factory=list)


def _normalize(name: str) -> str:
    key = (name or "").strip().lower().strip('"')
    if key.endswith(".exe"):
        key = key[:-4]
    return _EXTRA_ALIASES.get(key, key)


def _expand(path_pattern: str) -> list[Path]:
    expanded = os.path.expandvars(path_pattern)
    matches = glob.glob(expanded)
    return [Path(m) for m in matches if Path(m).is_file()]


def _start_menu_shortcut(name: str) -> Path | None:
    """Look for a Start Menu shortcut with this name (no recursion bombs)."""
    roots = [
        os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs"),
        os.path.join(os.environ.get("PROGRAMDATA", ""), r"Microsoft\Windows\Start Menu\Programs"),
    ]
    wanted = f"{name}.lnk".lower()
    for root in roots:
        if not os.path.isdir(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in {"Windows Accessories", "System Tools", "Administrative Tools"}]
            for filename in filenames:
                if filename.lower() == wanted:
                    return Path(dirpath) / filename
    return None


def _app_paths_registry(exe_name: str) -> Path | None:
    if os.name != "nt":
        return None
    try:
        import winreg
    except Exception:
        return None
    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                value, _ = winreg.QueryValueEx(key, "")
                path = Path(os.path.expandvars(str(value).strip('"')))
                if path.is_file():
                    return path
        except OSError:
            continue
    return None


class ApplicationDetector:
    def resolve(self, name: str) -> AppInfo:
        """Resolve a friendly app name to something safe to launch."""
        original = (name or "").strip()
        key = _normalize(original)
        if not key:
            raise AppNotFoundError("No application name was given.")
        if key in _DEFAULT_BROWSER_NAMES:
            browser = browser_detect.default_browser()
            if browser is None:
                raise AppNotFoundError("Auren could not find the Windows default browser.")
            return AppInfo(name=key, kind="exe", target=browser.exe)
        spec = APP_ALIASES.get(key)
        if spec is None:
            # Unknown names are accepted only as a plain executable name on
            # PATH (never a command line) or as a Start Menu shortcut name.
            if original.lower().endswith(".exe") and " " not in original and all(c.isalnum() or c in "._-" for c in original):
                found = shutil.which(original)
                if found:
                    return AppInfo(name=original, kind="exe", target=found)
            shortcut = _start_menu_shortcut(original) or _start_menu_shortcut(key)
            if shortcut:
                return AppInfo(name=key, kind="shortcut", target=str(shortcut))
            raise AppNotFoundError(
                f"Application '{original}' is not known. Known applications: {', '.join(KNOWN_APPS)}."
            )
        if "uri" in spec:
            return AppInfo(name=key, kind="uri", target=spec["uri"])
        if "exe" in spec:
            exe = spec["exe"]
            for pattern in spec.get("paths", []):
                found = _expand(pattern)
                if found:
                    return AppInfo(name=key, kind="exe", target=str(found[0]))
            found = shutil.which(exe)
            if found:
                return AppInfo(name=key, kind="exe", target=found)
            reg = _app_paths_registry(exe)
            if reg:
                return AppInfo(name=key, kind="exe", target=str(reg))
            if spec.get("store"):
                app_id = _store_app_id(str(spec.get("title_hint") or original))
                if app_id:
                    return AppInfo(name=key, kind="appx", target=app_id)
        shortcut = _start_menu_shortcut(original) or _start_menu_shortcut(key)
        if shortcut:
            return AppInfo(name=key, kind="shortcut", target=str(shortcut))
        raise AppNotFoundError(
            f"Application '{original}' was not found on this computer. It may not be installed."
        )

    def launch(self, name: str) -> AppInfo:
        info = self.resolve(name)
        try:
            if info.kind == "uri":
                os.startfile(info.target)  # type: ignore[attr-defined]
            elif info.kind == "shortcut":
                os.startfile(info.target)  # type: ignore[attr-defined]
            elif info.kind == "appx":
                # Microsoft Store apps start through the shell apps folder.
                subprocess.Popen(
                    ["explorer.exe", f"shell:AppsFolder\\{info.target}"], cwd=str(Path.home())
                )
            else:
                subprocess.Popen([info.target], cwd=str(Path.home()))
        except Exception as exc:
            raise AppNotFoundError(f"Could not launch '{name}': {exc}") from exc
        return info

    def launch_url(self, name: str, url: str) -> AppInfo:
        """Open an http(s) URL in a browser app. If the browser is already
        running, its own process opens the URL in a new tab."""
        url = (url or "").strip()
        if not url.lower().startswith(("http://", "https://")) or any(c.isspace() for c in url):
            raise AppNotFoundError("Only plain http:// or https:// addresses can be opened.")
        info = self.resolve(name)
        if info.kind != "exe" or not browser_detect.is_browser_exe(Path(info.target).name):
            raise AppNotFoundError(
                f"'{name}' cannot open a web address directly. Use a browser such as the default browser, Firefox, Chrome or Edge."
            )
        try:
            subprocess.Popen([info.target, url], cwd=str(Path.home()))
        except Exception as exc:
            raise AppNotFoundError(f"Could not open the address in '{name}': {exc}") from exc
        return info

    def title_hint(self, name: str) -> str:
        key = _normalize(name)
        if key in _DEFAULT_BROWSER_NAMES:
            browser = browser_detect.default_browser()
            return browser.name if browser else "default browser"
        spec = APP_ALIASES.get(key, {})
        return spec.get("title_hint", key.capitalize())

    def exe_name(self, name: str) -> str:
        key = _normalize(name)
        if key in _DEFAULT_BROWSER_NAMES:
            browser = browser_detect.default_browser()
            return Path(browser.exe).name.lower() if browser else ""
        spec = APP_ALIASES.get(key, {})
        return str(spec.get("exe", "")).lower()

    def running_windows(self, name: str) -> list[wm.WindowInfo]:
        key = _normalize(name)
        exe = self.exe_name(name)
        hint = self.title_hint(name).lower()
        processes = {exe} if exe else set()
        spec = APP_ALIASES.get(key, {})
        processes.update(str(p).lower() for p in spec.get("processes", []))
        processes.discard("")
        matches = []
        for info in wm.enumerate_windows():
            if processes and info.process_name.lower() in processes:
                matches.append(info)
            elif hint and hint in info.title.lower() and not processes:
                matches.append(info)
        return matches

    def is_running(self, name: str) -> bool:
        return bool(self.running_windows(name))

    def is_installed(self, name: str) -> bool:
        try:
            self.resolve(name)
            return True
        except AppNotFoundError:
            return False

    def status(self) -> list[dict]:
        """Installation + running status for each known application."""
        result = []
        for display in KNOWN_APPS:
            try:
                info = self.resolve(display)
                installed = True
                target = info.target if info.kind != "exe" else Path(info.target).name
            except AppNotFoundError:
                installed = False
                target = ""
            result.append(
                {
                    "name": display,
                    "installed": installed,
                    "running": bool(self.running_windows(display)) if installed else False,
                    "target": target,
                }
            )
        return result
