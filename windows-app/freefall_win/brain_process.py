"""Start/stop the Python brain as a child process.

Launches ``python -m freefall.cli serve`` on loopback with the shell's
provider/decider/STT settings. API keys travel in the child environment
only (never argv, files or logs), together with:

* ``FREEFALL_OWNER_TOKEN`` -- fresh per launch; the brain reads it once
  and removes it from its environment. The shell proves possession via
  HMAC in session.create (see protocol_client).
* ``FREEFALL_APP_KEYS`` -- comma-separated key *names* supplied, so the
  brain can say where a key came from.
* ``FREEFALL_EXIT_WITH_APP=1`` -- stdin is kept open; when this process
  goes away (even a crash) stdin closes and the brain exits with it, so
  a stale brain with old keys never outlives the app.

stdout/stderr go to ``brain.log`` in the config directory (truncated at
start when over 5 MB). ``PYTHONPATH`` includes ``<repo_root>/src``.
"""

from __future__ import annotations

import os
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

try:
    from .settings_store import default_config_dir
except ImportError:  # pragma: no cover
    from settings_store import default_config_dir

_LOG_MAX_BYTES = 5 * 1024 * 1024
_CREATE_NO_WINDOW = 0x08000000


def _setting(settings, name, default):
    if settings is None:
        return default
    if isinstance(settings, dict):
        return settings.get(name, default)
    return getattr(settings, name, default)


class BrainProcess:
    """Owns one brain child process.

    ``settings`` is a settings_store.Settings (or dict) with
    provider_spec / decider_spec / stt_spec / stt_language. ``keys`` maps
    env-var names to values (empty values are dropped). Changing
    settings or keys means stop() + start() again, like the macOS app.
    """

    def __init__(self, python_exe, repo_root, settings=None, keys=None,
                 *, host="127.0.0.1", port=8765, log_path=None, env_extra=None):
        self.python_exe = str(python_exe)
        self.repo_root = Path(repo_root).expanduser()
        self.settings = settings
        self.keys = {k: v for k, v in dict(keys or {}).items() if v}
        self.host = host
        self.port = int(port)
        self.log_path = Path(log_path).expanduser() if log_path else (
            default_config_dir() / "brain.log")
        self.env_extra = dict(env_extra or {})
        self.owner_token = None
        self._proc = None
        self._exit_code = None
        self._log_fh = None

    def __repr__(self):  # never include keys or the owner token
        return (f"BrainProcess(port={self.port}, running={self.poll() is None and self._proc is not None}, "
                f"keys={sorted(self.keys)})")

    @property
    def url(self) -> str:
        return f"ws://{self.host}:{self.port}/v1/session"

    @property
    def pid(self):
        return self._proc.pid if self._proc is not None else None

    # ------------------------------------------------------------ construction
    def build_command(self) -> list[str]:
        cmd = [
            self.python_exe, "-m", "freefall.cli", "serve",
            "--host", self.host, "--port", str(self.port),
        ]
        for flag, name in (("--provider", "provider_spec"),
                           ("--decider", "decider_spec"),
                           ("--stt", "stt_spec"),
                           ("--stt-language", "stt_language")):
            value = _setting(self.settings, name, None)
            if value:
                cmd += [flag, str(value)]
        return cmd

    def build_env(self, owner_token: str) -> dict:
        env = dict(os.environ)
        env.pop("FREEFALL_OWNER_TOKEN", None)  # only this launch's token
        env.update(self.keys)
        env["FREEFALL_OWNER_TOKEN"] = owner_token
        env["FREEFALL_APP_KEYS"] = ",".join(sorted(self.keys))
        env["FREEFALL_EXIT_WITH_APP"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        src = str(self.repo_root / "src")
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = src + (os.pathsep + existing if existing else "")
        env.update(self.env_extra)
        return env

    # ---------------------------------------------------------------- control
    def start(self) -> str:
        """Launch the brain; returns the owner token for BrainClient.

        Idempotent while running (returns the same token). Does not wait
        for the port -- see :meth:`wait_ready`.
        """
        if self._proc is not None and self._proc.poll() is None:
            return self.owner_token
        self.owner_token = secrets.token_hex(32)
        self._exit_code = None
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if self.log_path.stat().st_size > _LOG_MAX_BYTES:
                self.log_path.write_bytes(b"")
        except OSError:
            pass
        self._log_fh = open(self.log_path, "ab")
        kwargs = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = _CREATE_NO_WINDOW
        try:
            self._proc = subprocess.Popen(
                self.build_command(),
                cwd=str(self.repo_root),
                env=self.build_env(self.owner_token),
                stdin=subprocess.PIPE,  # kept open: brain exits when it closes
                stdout=self._log_fh,
                stderr=subprocess.STDOUT,
                close_fds=True,
                **kwargs,
            )
        except BaseException:
            self._log_fh.close()
            self._log_fh = None
            self.owner_token = None
            raise
        return self.owner_token

    def poll(self):
        """Exit code once finished (including after stop()), else None."""
        if self._proc is not None:
            code = self._proc.poll()
            if code is not None:
                self._exit_code = code
            return code
        return self._exit_code

    def wait_ready(self, timeout=15.0, interval=0.1) -> bool:
        """Wait until the brain accepts TCP connections (or dies)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._proc is not None and self._proc.poll() is not None:
                return False
            try:
                with socket.create_connection((self.host, self.port), timeout=0.5):
                    return True
            except OSError:
                time.sleep(interval)
        return False

    def stop(self, timeout=5.0) -> None:
        """Close stdin (brain exits with the app), then terminate/kill."""
        proc, self._proc = self._proc, None
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except (OSError, ValueError):
                pass
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            self._exit_code = proc.returncode
        if self._log_fh is not None:
            try:
                self._log_fh.close()
            except OSError:
                pass
            self._log_fh = None
        self.owner_token = None

    def log_tail(self, n=50) -> str:
        """Last ``n`` lines of brain.log ('' when there is no log yet)."""
        try:
            data = self.log_path.read_bytes()
        except OSError:
            return ""
        lines = data.decode("utf-8", errors="replace").splitlines()
        return "\n".join(lines[-int(n):]) if n else ""
