"""Wispr Flow detection tests (detect only, no control)."""
from __future__ import annotations

from pathlib import Path

from integrations.wispr_flow import WisprFlowIntegration


def _fake_env(monkeypatch, tmp_path):
    local = tmp_path / "LocalAppData"
    roaming = tmp_path / "AppData"
    local.mkdir()
    roaming.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("APPDATA", str(roaming))
    monkeypatch.setenv("PROGRAMFILES", str(tmp_path / "ProgramFiles"))
    monkeypatch.setenv("PROGRAMFILES(X86)", str(tmp_path / "ProgramFilesX86"))
    # Do not let the real Windows registry or running processes leak into the test.
    monkeypatch.setattr(
        WisprFlowIntegration, "_registry_install_dirs", staticmethod(lambda: [])
    )
    monkeypatch.setattr(WisprFlowIntegration, "_processes", lambda self: [])
    return local, roaming


def _make_exe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"MZ")
    return path


def test_wispr_not_installed(monkeypatch, tmp_path):
    _fake_env(monkeypatch, tmp_path)
    integration = WisprFlowIntegration()
    assert integration.install_dirs() == []
    assert integration.is_installed() is False
    status = integration.status()
    assert status["installed"] is False
    assert "not detected" in status["note"].lower()
    assert integration.launch() is False


def test_wispr_detected_in_squirrel_layout_and_picks_newest_version(monkeypatch, tmp_path):
    local, _ = _fake_env(monkeypatch, tmp_path)
    root = local / "WisprFlow"
    _make_exe(root / "Wispr Flow.exe")
    old = _make_exe(root / "app-1.6.999" / "Wispr Flow.exe")
    new = _make_exe(root / "app-1.6.1898" / "Wispr Flow.exe")
    assert old.is_file() and new.is_file()

    integration = WisprFlowIntegration()
    assert integration.is_installed() is True
    assert integration.find_executable() == root / "Wispr Flow.exe"

    # Without the top-level launcher, the newest app-* version is used.
    (root / "Wispr Flow.exe").unlink()
    assert integration.find_executable() == new

    status = integration.status()
    assert status["installed"] is True
    assert status["available"] is True
    assert status["running"] is False
    assert "ready" in status["note"].lower()


def test_wispr_detected_from_registry_install_location(monkeypatch, tmp_path):
    _fake_env(monkeypatch, tmp_path)
    custom = tmp_path / "Custom Install" / "WisprFlow"
    exe = _make_exe(custom / "app-2.0.1" / "Wispr Flow.exe")
    monkeypatch.setattr(
        WisprFlowIntegration, "_registry_install_dirs", staticmethod(lambda: [custom])
    )
    integration = WisprFlowIntegration()
    assert integration.is_installed() is True
    assert integration.find_executable() == exe


def test_wispr_shortcut_scan_and_launch(monkeypatch, tmp_path):
    local, roaming = _fake_env(monkeypatch, tmp_path)
    _make_exe(local / "WisprFlow" / "Wispr Flow.exe")
    config = roaming / "Wispr Flow"
    config.mkdir(parents=True, exist_ok=True)
    (config / "settings.json").write_text('{"hotkey": "ctrl+alt+space", "theme": "dark"}', encoding="utf-8")

    integration = WisprFlowIntegration()
    shortcuts = integration.inspect_shortcuts()
    assert {"key": "hotkey", "value": "ctrl+alt+space"} in shortcuts

    launched: list[list[str]] = []
    monkeypatch.setattr("integrations.wispr_flow.subprocess.Popen", lambda cmd, **kw: launched.append(cmd))
    assert integration.launch() is True
    assert launched and launched[0][0].endswith("Wispr Flow.exe")
