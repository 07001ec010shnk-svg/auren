"""Find the Windows default browser and installed browsers that Auren can drive.

Auren prefers the Windows default browser when it is Chromium-based. If the
default is not Chromium-based (for example Firefox), Auren uses another
installed Chromium-based browser, including custom Chromium forks registered
on Windows, before it falls back to Chrome, Edge or bundled Chromium.
Set AUREN_BROWSER_EXE to a browser .exe path to force one browser.
"""
from __future__ import annotations

import glob
import os
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class BrowserInfo:
    name: str
    exe: str
    family: str  # "chromium" | "firefox" | "other"
    is_default: bool = False


# name, path patterns, family
_KNOWN_BROWSERS: tuple[tuple[str, tuple[str, ...], str], ...] = (
    (
        "Google Chrome",
        (
            r"%PROGRAMFILES%\Google\Chrome\Application\chrome.exe",
            r"%PROGRAMFILES(X86)%\Google\Chrome\Application\chrome.exe",
            r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
        ),
        "chromium",
    ),
    (
        "Microsoft Edge",
        (
            r"%PROGRAMFILES(X86)%\Microsoft\Edge\Application\msedge.exe",
            r"%PROGRAMFILES%\Microsoft\Edge\Application\msedge.exe",
        ),
        "chromium",
    ),
    (
        "Brave",
        (
            r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe",
            r"%PROGRAMFILES%\BraveSoftware\Brave-Browser\Application\brave.exe",
        ),
        "chromium",
    ),
    (
        "Chromium",
        (
            r"%PROGRAMFILES%\Chromium\Application\chrome.exe",
            r"%LOCALAPPDATA%\Chromium\Application\chrome.exe",
        ),
        "chromium",
    ),
    (
        "Vivaldi",
        (
            r"%LOCALAPPDATA%\Vivaldi\Application\vivaldi.exe",
            r"%PROGRAMFILES%\Vivaldi\Application\vivaldi.exe",
        ),
        "chromium",
    ),
    (
        "Opera",
        (
            r"%LOCALAPPDATA%\Programs\Opera\opera.exe",
            r"%PROGRAMFILES%\Opera\opera.exe",
        ),
        "chromium",
    ),
    (
        "Mozilla Firefox",
        (
            r"%PROGRAMFILES%\Mozilla Firefox\firefox.exe",
            r"%PROGRAMFILES(X86)%\Mozilla Firefox\firefox.exe",
            r"%LOCALAPPDATA%\Mozilla Firefox\firefox.exe",
        ),
        "firefox",
    ),
)

_CHROMIUM_WORDS = (
    "chrome", "chromium", "edge", "brave", "opera", "vivaldi", "arc", "comet",
    "dia", "browseros", "thorium", "yandex", "sidekick", "ungoogled", "browser",
)
_FIREFOX_WORDS = ("firefox", "mozilla", "librewolf", "waterfox", "floorp", "zen browser")


def family_for(name: str, exe: str) -> str:
    """Guess the engine family from a browser name or executable name."""
    text = f"{name or ''} {Path(exe or '').name}".lower()
    if any(word in text for word in _FIREFOX_WORDS):
        return "firefox"
    if any(word in text for word in _CHROMIUM_WORDS):
        return "chromium"
    return "other"


def exe_from_command(command: str) -> str:
    """Extract the executable path from a Windows shell open command."""
    command = (command or "").strip()
    match = re.match(r'"([^"]+)"', command)
    if match:
        return match.group(1)
    part = command.split(" ")[0] if command else ""
    return part.strip('"')


def is_browser_exe(exe_name: str) -> bool:
    """True when a named executable can open a web address."""
    name = (exe_name or "").lower()
    if name in {"chrome.exe", "msedge.exe", "firefox.exe"}:
        return True
    return family_for("", name) != "other"


def _same(first: str, second: str) -> bool:
    return os.path.normcase(os.path.abspath(first)) == os.path.normcase(os.path.abspath(second))


def _reg_value(root, path: str, name: str = "") -> str:
    try:
        import winreg

        with winreg.OpenKey(root, path) as key:
            value, _ = winreg.QueryValueEx(key, name)
            return str(value or "")
    except Exception:
        return ""


def _default_progid() -> str:
    if os.name != "nt":
        return ""
    import winreg

    return _reg_value(
        winreg.HKEY_CURRENT_USER,
        r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice",
        "ProgId",
    )


def _start_menu_internet() -> list[tuple[str, str]]:
    """Browsers registered on Windows (StartMenuInternet), including custom forks."""
    if os.name != "nt":
        return []
    import winreg

    found: list[tuple[str, str]] = []
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            root = winreg.OpenKey(hive, r"SOFTWARE\Clients\StartMenuInternet")
        except OSError:
            continue
        try:
            count = winreg.QueryInfoKey(root)[0]
            for index in range(count):
                try:
                    key_name = winreg.EnumKey(root, index)
                    display = _reg_value(root, key_name, "") or key_name
                    command = _reg_value(root, key_name + r"\shell\open\command", "")
                    exe = exe_from_command(command)
                    if exe.lower().endswith(".exe") and Path(os.path.expandvars(exe)).is_file():
                        found.append((display, os.path.expandvars(exe)))
                except OSError:
                    continue
        finally:
            try:
                winreg.CloseKey(root)
            except Exception:
                pass
    return found


def _installed_raw() -> list[BrowserInfo]:
    by_exe: dict[str, BrowserInfo] = {}
    for name, patterns, family in _KNOWN_BROWSERS:
        for pattern in patterns:
            for match in glob.glob(os.path.expandvars(pattern)):
                path = Path(match)
                if path.is_file():
                    key = os.path.normcase(str(path))
                    by_exe.setdefault(key, BrowserInfo(name=name, exe=str(path), family=family))
                    break
    for display, exe in _start_menu_internet():
        key = os.path.normcase(exe)
        if key in by_exe:
            continue
        nice = display if display and not display.startswith(".") else Path(exe).stem
        by_exe[key] = BrowserInfo(name=nice, exe=exe, family=family_for(nice, exe))
    return list(by_exe.values())


def default_browser() -> BrowserInfo | None:
    """Return the Windows default browser, or None when it cannot be found."""
    if os.name != "nt":
        return None
    installed = _installed_raw()
    progid = _default_progid()
    exe = ""
    if progid:
        import winreg

        exe = exe_from_command(_reg_value(winreg.HKEY_CLASSES_ROOT, rf"{progid}\shell\open\command", ""))
        exe = os.path.expandvars(exe)
    if not exe or not Path(exe).is_file():
        return None
    for browser in installed:
        if _same(browser.exe, exe):
            return BrowserInfo(browser.name, browser.exe, browser.family, True)
    nice = Path(exe).stem.capitalize()
    return BrowserInfo(nice, exe, family_for(progid, exe), True)


def installed_browsers() -> list[BrowserInfo]:
    """All detected browsers. The default browser comes first and is marked."""
    default = default_browser()
    result: list[BrowserInfo] = []
    seen: set[str] = set()
    if default is not None:
        result.append(default)
        seen.add(os.path.normcase(default.exe))
    for browser in _installed_raw():
        key = os.path.normcase(browser.exe)
        if key in seen:
            continue
        seen.add(key)
        result.append(browser)
    return result


def automation_specs(
    installed: list[BrowserInfo] | None = None,
    default_exe: str | None = None,
    env_exe: str | None = None,
) -> list[dict]:
    """Playwright launch specs in preferred order, bundled Chromium last.

    Order: AUREN_BROWSER_EXE, the default browser (Chromium-based only), other
    installed Chromium browsers (custom forks before Chrome/Edge), Chrome,
    Edge, bundled Chromium.
    """
    if env_exe is None:
        env_exe = os.environ.get("AUREN_BROWSER_EXE", "").strip()
    if installed is None:
        installed = installed_browsers()
    if default_exe is None:
        default = next((b.exe for b in installed if b.is_default), "")
        if not default:
            found = default_browser()
            default = found.exe if found else ""
        default_exe = default
    specs: list[dict] = []
    seen: set[str] = set()

    def add(label: str, exe: str = "", channel: str = "") -> None:
        key = (channel or exe).lower()
        if key in seen:
            return
        seen.add(key)
        spec: dict = {"label": label}
        if channel:
            spec["channel"] = channel
        elif exe:
            spec["executable_path"] = exe
        specs.append(spec)

    if env_exe and Path(env_exe).is_file():
        add(f"{Path(env_exe).stem} (AUREN_BROWSER_EXE)", exe=env_exe)

    chromium = [b for b in installed if b.family == "chromium"]

    def order(browser: BrowserInfo) -> tuple[int, str]:
        exe = browser.exe.lower()
        if default_exe and exe == default_exe.lower():
            return (0, browser.name)
        if Path(browser.exe).name.lower() in {"chrome.exe", "msedge.exe"} and "chromium" not in browser.name.lower():
            return (2, browser.name)
        return (1, browser.name)

    for browser in sorted(chromium, key=order):
        exe_name = Path(browser.exe).name.lower()
        name = browser.name.lower()
        if exe_name == "chrome.exe" and "chromium" not in name:
            add(browser.name, channel="chrome")
        elif exe_name == "msedge.exe":
            add(browser.name, channel="msedge")
        else:
            add(browser.name, exe=browser.exe)
    specs.append({"label": "bundled Chromium"})
    return specs
