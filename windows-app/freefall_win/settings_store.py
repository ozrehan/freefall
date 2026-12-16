"""Persisted user settings for the Freefall Windows shell.

Pure Python, no Qt. Settings live in one JSON file:

* Windows: ``%APPDATA%/Freefall/settings.json``
* elsewhere (dev/tests): ``~/.config/freefall-windows/settings.json``

``FREEFALL_WINDOWS_CONFIG_DIR`` overrides the directory on every platform
(tests and portable installs); the file is still ``settings.json`` inside it.

Loading is tolerant: a missing, unreadable or corrupt file, unknown keys,
wrong types and an unknown mode all fall back to defaults field by field,
so a bad edit can never brick startup. Saving is atomic (temp file in the
same directory, fsync, ``os.replace``).
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from dataclasses import asdict, dataclass, fields
from pathlib import Path

MODES = ("dry-run", "background", "drive", "guide")

CONFIG_DIR_ENV = "FREEFALL_WINDOWS_CONFIG_DIR"


def default_config_dir() -> Path:
    """Directory holding settings.json, keys.json and brain.log."""
    override = os.environ.get(CONFIG_DIR_ENV)
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        return base / "Freefall"
    return Path.home() / ".config" / "freefall-windows"


def default_settings_path() -> Path:
    return default_config_dir() / "settings.json"


@dataclass
class Settings:
    """Everything the shell remembers between runs.

    ``mode`` is one of :data:`MODES`. ``drive_consent`` is the user's
    explicit consent for Drive mode (the brain refuses a drive session
    without it); it is separate from ``confirmations``, which asks before
    each risky line. ``disclosure_accepted`` / ``onboarded`` gate the
    first-run flow.
    """

    provider_spec: str = "gemini:gemini-3.1-flash-lite"
    decider_spec: str = "local"
    stt_spec: str = "gemini:gemini-3.1-flash-lite"
    stt_language: str = "en"
    mode: str = "dry-run"
    confirmations: bool = True
    drive_consent: bool = False
    speak_replies: bool = False
    show_orb: bool = True
    orb_auto_hide: bool = True
    orb_idle_hide_s: float = 6.0
    follow_cursor: bool = True
    hotkey: str = "ctrl+space"
    disclosure_accepted: bool = False
    onboarded: bool = False
    launch_at_login: bool = False

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            self.mode = "dry-run"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data) -> "Settings":
        """Build from untrusted JSON: keep known fields with sane types only."""
        out = cls()
        if not isinstance(data, dict):
            return out
        for f in fields(cls):
            if f.name not in data:
                continue
            value = data[f.name]
            default = getattr(out, f.name)
            if isinstance(default, bool):
                if isinstance(value, bool):
                    setattr(out, f.name, value)
            elif isinstance(default, str):
                if isinstance(value, str) and value.strip():
                    setattr(out, f.name, value)
            elif isinstance(default, float):
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    setattr(out, f.name, float(value))
        if out.mode not in MODES:
            out.mode = "dry-run"
        # Migration: Background cannot act in the Windows client, and older
        # builds silently fell back to it. Never strand a user there.
        if out.mode == "background":
            out.mode = "drive" if out.drive_consent else "dry-run"
        out.orb_idle_hide_s = min(120.0, max(2.0, out.orb_idle_hide_s))
        return out


class SettingsStore:
    """Load/save :class:`Settings` at ``path`` (default: per-user config)."""

    def __init__(self, path=None):
        self.path = Path(path).expanduser() if path else default_settings_path()

    def load(self) -> Settings:
        try:
            raw = self.path.read_text(encoding="utf-8")
            return Settings.from_dict(json.loads(raw))
        except (OSError, ValueError):
            return Settings()

    def save(self, settings: Settings) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(settings.to_dict(), indent=2, sort_keys=True) + "\n"
        fd, tmp = tempfile.mkstemp(
            dir=str(self.path.parent), prefix=self.path.name + ".", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
