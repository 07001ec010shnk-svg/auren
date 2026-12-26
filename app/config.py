"""Secure configuration loader for Auren.

Secrets are read from environment variables (loaded from ``.env`` /
``api_keys.env`` beside the app) or from Windows Credential Manager. Secrets
are never written to logs and are hidden from ``repr``.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

APP_NAME = "Auren"
KEYRING_SERVICE = "Auren"
KEYRING_USER = "gemini_api_key"


def app_data_dir() -> Path:
    """Return %LOCALAPPDATA%/Auren and make sure it exists."""
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    path = Path(base) / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def resource_dir() -> Path:
    """Folder that holds ``.env`` (exe folder when frozen, else project root)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def load_env_files() -> list[Path]:
    """Load ``api_keys.env`` and ``.env`` without overriding real env vars."""
    loaded: list[Path] = []
    for name in ("api_keys.env", ".env"):
        candidate = resource_dir() / name
        if candidate.is_file():
            load_dotenv(candidate, override=False)
            loaded.append(candidate)
    return loaded


# --------------------------------------------------------------------------
# Windows Credential Manager (through keyring)
# --------------------------------------------------------------------------
def stored_api_key() -> str:
    try:
        import keyring

        return keyring.get_password(KEYRING_SERVICE, KEYRING_USER) or ""
    except Exception:
        return ""


def store_api_key(api_key: str) -> bool:
    """Save the Gemini key in Windows Credential Manager. Returns True on success."""
    api_key = (api_key or "").strip()
    if not api_key:
        return False
    try:
        import keyring

        keyring.set_password(KEYRING_SERVICE, KEYRING_USER, api_key)
        return True
    except Exception:
        return False


def delete_stored_api_key() -> bool:
    try:
        import keyring

        keyring.delete_password(KEYRING_SERVICE, KEYRING_USER)
        return True
    except Exception:
        return False


# --------------------------------------------------------------------------
# Config object
# --------------------------------------------------------------------------
def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def _env_list(name: str) -> tuple[str, ...]:
    raw = os.environ.get(name, "")
    return tuple(item.strip() for item in raw.split(",") if item.strip())


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return default


def _normalize_speed_mode(raw: str) -> str:
    value = (raw or "").strip().lower()
    return value if value in ("fast", "balanced", "careful") else "balanced"


@dataclass
class Config:
    gemini_api_key: str = field(default="", repr=False)
    gemini_model: str = "gemini-2.5-flash"
    gemini_fallback_models: tuple[str, ...] = ()
    max_output_tokens: int = 4096
    timeout_seconds: int = 60
    max_retries: int = 2
    agent_max_steps: int = 40
    agent_max_consecutive_failures: int = 3
    approval_ttl_seconds: int = 180
    history_retention_days: int = 30
    speed_mode: str = "balanced"
    auto_pause_on_user: bool = True
    data_dir: Path = field(default_factory=app_data_dir)
    env_files: tuple[str, ...] = ()
    # Optional fallback AI providers (used only when Gemini fails).
    ai_provider_order: tuple[str, ...] = ("gemini", "cloudflare", "openrouter")
    openrouter_enabled: bool = False
    openrouter_api_key: str = field(default="", repr=False)
    openrouter_model: str = "openrouter/free"
    cloudflare_enabled: bool = False
    cloudflare_api_key: str = field(default="", repr=False)
    cloudflare_account_id: str = ""
    cloudflare_model: str = "@cf/meta/llama-3.3-70b-instruct-fp8-fast"
    groq_enabled: bool = False
    groq_api_key: str = field(default="", repr=False)
    groq_model: str = "llama-3.3-70b-versatile"
    ollama_enabled: bool = False
    ollama_base_url: str = "http://localhost:11434/v1"
    ollama_model: str = "llama3.2"

    def has_api_key(self) -> bool:
        return bool(self.gemini_api_key)


def load_config(use_keyring: bool = True) -> Config:
    """Load configuration. Never raises for a missing key; call validate()."""
    env_files = load_env_files()
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key and use_keyring:
        api_key = stored_api_key().strip()
    model = os.environ.get("GEMINI_MODEL", "").strip() or "gemini-2.5-flash"
    fallbacks = _env_list("GEMINI_FALLBACK_MODELS")
    if not fallbacks:
        fallbacks = tuple(m for m in ("gemini-2.5-flash-lite", "gemini-2.0-flash") if m != model)
    return Config(
        gemini_api_key=api_key,
        gemini_model=model,
        gemini_fallback_models=tuple(m for m in fallbacks if m != model),
        max_output_tokens=max(256, _env_int("AGENT_MAX_OUTPUT_TOKENS", 4096)),
        timeout_seconds=max(5, _env_int("GEMINI_TIMEOUT_SECONDS", 60)),
        max_retries=max(0, min(5, _env_int("GEMINI_MAX_RETRIES", 2))),
        agent_max_steps=max(1, min(200, _env_int("AGENT_MAX_STEPS", 40))),
        agent_max_consecutive_failures=max(1, min(10, _env_int("AGENT_MAX_CONSECUTIVE_FAILURES", 3))),
        approval_ttl_seconds=max(10, _env_int("APPROVAL_TTL_SECONDS", 180)),
        history_retention_days=max(0, _env_int("HISTORY_RETENTION_DAYS", 30)),
        speed_mode=_normalize_speed_mode(os.environ.get("AUREN_SPEED_MODE", "")),
        auto_pause_on_user=_env_bool("AUTO_PAUSE_ON_USER", True),
        env_files=tuple(str(p) for p in env_files),
        ai_provider_order=_env_list("AI_PROVIDER_ORDER") or ("gemini", "openrouter", "cloudflare"),
        openrouter_enabled=_env_bool("OPENROUTER_ENABLED", False),
        openrouter_api_key=os.environ.get("OPENROUTER_API_KEY", "").strip(),
        openrouter_model=os.environ.get("OPENROUTER_MODEL", "").strip() or "openrouter/free",
        cloudflare_enabled=_env_bool("CLOUDFLARE_ENABLED", False),
        cloudflare_api_key=os.environ.get("CLOUDFLARE_API_KEY", "").strip(),
        cloudflare_account_id=os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip(),
        cloudflare_model=os.environ.get("CLOUDFLARE_MODEL", "").strip()
        or "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
        groq_enabled=_env_bool("GROQ_ENABLED", False),
        groq_api_key=os.environ.get("GROQ_API_KEY", "").strip(),
        groq_model=os.environ.get("GROQ_MODEL", "").strip() or "llama-3.3-70b-versatile",
        ollama_enabled=_env_bool("OLLAMA_ENABLED", False),
        ollama_base_url=os.environ.get("OLLAMA_BASE_URL", "").strip() or "http://localhost:11434/v1",
        ollama_model=os.environ.get("OLLAMA_MODEL", "").strip() or "llama3.2",
    )


def validate_required(config: Config) -> list[str]:
    """Return a list of human-readable configuration errors (empty = OK)."""
    errors: list[str] = []
    if not config.gemini_api_key:
        errors.append(
            "Gemini API key is missing. Set GEMINI_API_KEY in .env or add the key "
            "in Settings (it is stored in Windows Credential Manager)."
        )
    if not config.gemini_model:
        errors.append("GEMINI_MODEL is empty.")
    if config.timeout_seconds < 5:
        errors.append("GEMINI_TIMEOUT_SECONDS must be at least 5.")
    try:
        config.data_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        errors.append(f"Data folder is not writable: {config.data_dir} ({exc})")
    return errors
