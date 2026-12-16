"""Single-instance guard: a second launch should focus the first, not
start a second shell (two hotkey hooks, two brains, one port).

Windows: a named mutex (``Local\\<name>``) via ctypes; the handle is
held until :func:`release`. Elsewhere (dev/tests): a pid lockfile in
the config directory, with stale-pid reclamation. ``lock_path``
overrides the lockfile location for tests.

``acquire()`` is idempotent within one process. The lockfile path has
the usual small race between checking a stale pid and recreating the
file; acceptable for a dev fallback, the mutex is the real guard.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

try:
    from .settings_store import default_config_dir
except ImportError:  # pragma: no cover
    from settings_store import default_config_dir

_held = {}  # name -> ("mutex", handle) | ("lockfile", Path)


def acquire(name="FreefallWindows", lock_path=None) -> bool:
    """True when this process now owns the instance slot."""
    if name in _held:
        return True
    if sys.platform == "win32" and lock_path is None:
        return _acquire_mutex(name)
    return _acquire_lockfile(name, lock_path)


def release(name="FreefallWindows") -> None:
    """Give up the slot (no-op when not held)."""
    entry = _held.pop(name, None)
    if entry is None:
        return
    kind, value = entry
    if kind == "mutex":  # pragma: no cover - Windows only
        import ctypes

        ctypes.windll.kernel32.CloseHandle(value)
    else:
        try:
            if value.read_text(encoding="utf-8").strip() == str(os.getpid()):
                value.unlink()
        except OSError:
            pass


def _acquire_mutex(name: str) -> bool:  # pragma: no cover - Windows only
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.CreateMutexW(None, False, f"Local\\{name}")
    if not handle:
        return False
    ERROR_ALREADY_EXISTS = 183
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return False
    _held[name] = ("mutex", handle)
    return True


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by someone else
    except OSError:
        return False
    return True


def _acquire_lockfile(name: str, lock_path) -> bool:
    path = Path(lock_path).expanduser() if lock_path else (
        default_config_dir() / f"{name}.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            try:
                pid = int(path.read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                pid = -1
            if _pid_alive(pid):
                return pid == os.getpid()
            try:
                path.unlink()  # stale: previous owner is gone
            except OSError:
                return False
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(str(os.getpid()))
        _held[name] = ("lockfile", path)
        return True
    return False


class SingleInstance:
    """Context-manager form: ``with SingleInstance() as ok: ...``"""

    def __init__(self, name="FreefallWindows", lock_path=None):
        self.name = name
        self.lock_path = lock_path
        self.acquired = False

    def __enter__(self) -> bool:
        self.acquired = acquire(self.name, lock_path=self.lock_path)
        return self.acquired

    def __exit__(self, *exc):
        if self.acquired:
            release(self.name)
        return False
