"""Optional Wispr Flow integration (detect only; never modifies settings).

Auren focuses its task input and lets the user dictate with their own Wispr
Flow shortcut. Auren never assumes a shortcut and never depends on Wispr.
"""
from __future__ import annotations

import glob
import json
import os
import re
import subprocess
from pathlib import Path

import psutil

_PROCESS_HINTS = ("wispr flow", "wisprflow", "wispr")
_HOTKEY_KEYS = re.compile(r"(hotkey|shortcut|keybinding|push.?to.?talk)", re.IGNORECASE)


class WisprFlowIntegration:
    def install_dirs(self) -> list[Path]:
        env = os.environ
        candidates = [
            # Squirrel install (current Wispr Flow installer): %LOCALAPPDATA%\WisprFlow
            Path(env.get("LOCALAPPDATA", "")) / "WisprFlow",
            Path(env.get("LOCALAPPDATA", "")) / "Programs" / "Wispr Flow",
            Path(env.get("LOCALAPPDATA", "")) / "Programs" / "WisprFlow",
            Path(env.get("LOCALAPPDATA", "")) / "Wispr Flow",
            Path(env.get("LOCALAPPDATA", "")) / "Programs" / "Wispr AI",
            Path(env.get("PROGRAMFILES", "")) / "Wispr Flow",
            Path(env.get("PROGRAMFILES(X86)", "")) / "Wispr Flow",
            Path(env.get("APPDATA", "")) / "Wispr Flow",
        ]
        candidates.extend(self._registry_install_dirs())
        result: list[Path] = []
        seen: set[str] = set()
        for path in candidates:
            text = str(path)
            if text in ("", ".") or text.lower() in seen:
                continue
            try:
                if path.is_dir():
                    seen.add(text.lower())
                    result.append(path)
            except OSError:
                continue
        return result

    @staticmethod
    def _registry_install_dirs() -> list[Path]:
        """Install folders from the uninstall entries the Wispr Flow installer writes."""
        if os.name != "nt":
            return []
        try:
            import winreg
        except Exception:
            return []
        found: list[Path] = []
        subkey = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                root = winreg.OpenKey(hive, subkey)
            except OSError:
                continue
            with root:
                index = 0
                while True:
                    try:
                        child_name = winreg.EnumKey(root, index)
                        index += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(root, child_name) as child:
                            name, _ = winreg.QueryValueEx(child, "DisplayName")
                            if "wispr" not in str(name).lower():
                                continue
                            location, _ = winreg.QueryValueEx(child, "InstallLocation")
                            if location:
                                found.append(Path(os.path.expandvars(str(location).strip('"'))))
                    except OSError:
                        continue
        return found

    @staticmethod
    def _version_key(path: Path) -> list[int]:
        return [int(n) for n in re.findall(r"\d+", path.parent.name)] or [0]

    def find_executable(self) -> Path | None:
        for folder in self.install_dirs():
            for name in ("Wispr Flow.exe", "WisprFlow.exe"):
                candidate = folder / name
                if candidate.is_file():
                    return candidate
            # Squirrel keeps versioned folders: app-1.6.1898\Wispr Flow.exe
            versioned = sorted(folder.glob("app-*/Wispr*.exe"), key=self._version_key, reverse=True)
            if versioned:
                return versioned[0]
            for pattern in ("Wispr*.exe", "*/Wispr*.exe", "**/Wispr*.exe"):
                for hit in glob.glob(str(folder / pattern), recursive=True)[:5]:
                    candidate = Path(hit)
                    if candidate.is_file():
                        return candidate
        # Also check running processes for the executable path.
        for proc in self._processes():
            try:
                exe = proc.exe()
                if exe and "wispr" in Path(exe).name.lower():
                    return Path(exe)
            except Exception:
                continue
        return None

    def _processes(self) -> list:
        result = []
        try:
            for proc in psutil.process_iter(["name"]):
                name = (proc.info.get("name") or "").lower()
                if any(hint in name for hint in _PROCESS_HINTS):
                    result.append(proc)
        except Exception:
            pass
        return result

    def is_installed(self) -> bool:
        return self.find_executable() is not None

    def is_running(self) -> bool:
        return bool(self._processes())

    def launch(self) -> bool:
        exe = self.find_executable()
        if exe is None:
            return False
        try:
            subprocess.Popen([str(exe)], cwd=str(exe.parent))
            return True
        except Exception:
            return False

    def inspect_shortcuts(self) -> list[dict]:
        """Best-effort read-only scan of Wispr Flow config files for shortcuts."""
        found: list[dict] = []
        for folder in self.install_dirs():
            config_dir = Path(os.environ.get("APPDATA", "")) / "Wispr Flow"
            scan_roots = [config_dir] if config_dir.is_dir() else [folder]
            for root in scan_roots:
                for pattern in ("*.json", "*.toml", "*/*.json"):
                    for hit in glob.glob(str(root / pattern))[:20]:
                        path = Path(hit)
                        try:
                            if path.stat().st_size > 512_000:
                                continue
                            text = path.read_text(encoding="utf-8", errors="ignore")
                            if "json" in path.suffix:
                                data = json.loads(text)
                                entries = _walk_json(data)
                                found.extend(entries)
                            elif _HOTKEY_KEYS.search(text):
                                for line in text.splitlines():
                                    if _HOTKEY_KEYS.search(line):
                                        found.append({"file": path.name, "value": line.strip()[:160]})
                        except Exception:
                            continue
        # Deduplicate
        seen = set()
        unique = []
        for item in found:
            key = item.get("key", "") + "|" + item.get("value", "")
            if key not in seen:
                seen.add(key)
                unique.append(item)
        return unique[:10]

    def status(self) -> dict:
        exe = self.find_executable()
        return {
            "installed": exe is not None,
            "running": self.is_running(),
            "executable": str(exe) if exe else "",
            "shortcuts": self.inspect_shortcuts() if exe else [],
            "available": exe is not None,
            "note": (
                "Wispr Flow is ready. Click the task box and use your own Wispr Flow shortcut to dictate."
                if exe
                else "Wispr Flow was not detected. Typed instructions work normally."
            ),
        }


def _walk_json(data, prefix: str = "") -> list[dict]:
    results: list[dict] = []
    if isinstance(data, dict):
        for key, value in data.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            lowered = path.lower()
            if any(part in lowered for part in ("notification", "anonymous", ".flags.")):
                continue
            if lowered.endswith(("lastshownTime".lower(), "numtimesshown")):
                continue
            if isinstance(value, str) and value.strip() and _HOTKEY_KEYS.search(path):
                results.append({"key": path[:120], "value": value[:120]})
            elif isinstance(value, dict):
                results.extend(_walk_json(value, path))
    return results
