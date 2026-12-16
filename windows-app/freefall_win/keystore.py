"""API-key storage for the Freefall Windows shell.

Keys are addressed by the environment-variable name the brain expects
(``GEMINI_API_KEY``, ``OPENAI_API_KEY``, ...), matching the macOS app's
Keychain accounts.

Windows: each value is encrypted with DPAPI (``CryptProtectData``, current
user scope, UI forbidden) via ctypes and stored base64 in
``%APPDATA%/Freefall/keys.json``. The env-var name is passed as DPAPI
optional entropy, so an entry copied under another name will not decrypt.
Only the same Windows user on the same machine can read them back.

Non-Windows fallback (development and tests only): values are stored as
plain text in ``keys.json`` inside the config directory, with the file
chmod 0600 and the directory 0700 where the OS supports it. Do not ship
that path as a product feature; it exists so the core is testable on
Linux. ``FREEFALL_WINDOWS_CONFIG_DIR`` overrides the directory (see
settings_store).

Values are never logged and never appear in exceptions or reprs.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
from pathlib import Path

try:  # package import (normal) or plain module import (scripts/tests)
    from .settings_store import default_config_dir
except ImportError:  # pragma: no cover
    from settings_store import default_config_dir

_FILE_VERSION = 1


def keys_path(path=None) -> Path:
    """Where keys live; ``path`` overrides (tests)."""
    return Path(path).expanduser() if path else default_config_dir() / "keys.json"


def _read_all(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    keys = data.get("keys")
    return keys if isinstance(keys, dict) else {}


def _write_all(path: Path, keys: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
    text = json.dumps({"version": _FILE_VERSION, "keys": keys}, indent=2, sort_keys=True) + "\n"
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        if sys.platform != "win32":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        if sys.platform != "win32":
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# --------------------------------------------------------------------- DPAPI


def _dpapi(protect: bool, env_name: str, blob: bytes) -> bytes:
    """CryptProtectData / CryptUnprotectData for the current user."""
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]

    def make_blob(data: bytes) -> DATA_BLOB:
        buf = (ctypes.c_byte * len(data)).from_buffer_copy(data) if data else None
        return DATA_BLOB(len(data), buf)

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    func = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    func.argtypes = [
        ctypes.POINTER(DATA_BLOB),  # pDataIn
        wintypes.LPCWSTR,  # szDataDescr
        ctypes.POINTER(DATA_BLOB),  # pOptionalEntropy
        ctypes.c_void_p,  # pvReserved
        ctypes.c_void_p,  # pPromptStruct
        wintypes.DWORD,  # dwFlags
        ctypes.POINTER(DATA_BLOB),  # pDataOut
    ]
    func.restype = wintypes.BOOL

    data_in = make_blob(blob)
    entropy = make_blob(env_name.encode("utf-8"))
    data_out = DATA_BLOB(0, None)
    CRYPTPROTECT_UI_FORBIDDEN = 0x1
    ok = func(
        ctypes.byref(data_in),
        "Freefall API key" if protect else None,
        ctypes.byref(entropy),
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(data_out),
    )
    if not ok:
        raise OSError(ctypes.get_last_error(), "DPAPI operation failed")
    try:
        return ctypes.string_at(data_out.pbData, data_out.cbData)
    finally:
        kernel32.LocalFree(data_out.pbData)


def _encode(env_name: str, value: str) -> dict:
    if sys.platform == "win32":
        sealed = _dpapi(True, env_name, value.encode("utf-8"))
        return {"dpapi": base64.b64encode(sealed).decode("ascii")}
    return {"plain": value}


def _decode(env_name: str, entry) -> str | None:
    if not isinstance(entry, dict):
        return None
    try:
        if "dpapi" in entry:
            if sys.platform != "win32":
                return None  # sealed on Windows; unreadable elsewhere
            sealed = base64.b64decode(str(entry["dpapi"]), validate=True)
            return _dpapi(False, env_name, sealed).decode("utf-8")
        plain = entry.get("plain")
        return plain if isinstance(plain, str) and plain else None
    except (OSError, ValueError, UnicodeDecodeError):
        return None


# ------------------------------------------------------------------ public API


def _check_name(env_name: str) -> str:
    name = (env_name or "").strip()
    if not name:
        raise ValueError("env_name must not be empty")
    return name


def set_key(env_name: str, value: str, path=None) -> None:
    """Store ``value`` under ``env_name``. An empty value deletes the key."""
    name = _check_name(env_name)
    if not value:
        delete_key(name, path=path)
        return
    p = keys_path(path)
    keys = _read_all(p)
    keys[name] = _encode(name, value)
    _write_all(p, keys)


def get_key(env_name: str, path=None) -> str | None:
    """The stored value, or None when absent/unreadable. Never raises for
    a missing or corrupt store."""
    name = _check_name(env_name)
    return _decode(name, _read_all(keys_path(path)).get(name))


def delete_key(env_name: str, path=None) -> bool:
    """Remove a key. True when one was present."""
    name = _check_name(env_name)
    p = keys_path(path)
    keys = _read_all(p)
    if name not in keys:
        return False
    del keys[name]
    _write_all(p, keys)
    return True


def has_key(env_name: str, path=None) -> bool:
    return get_key(env_name, path=path) is not None
