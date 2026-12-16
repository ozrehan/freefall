"""Freefall for Windows entry point.

Wires the UI (tray, flyout, orb, dialogs) to the core modules built
alongside this file: settings_store, keystore, protocol_client,
executor_adapter, capture, brain_process, hotkey_win, single_instance.

The brain WebSocket client is asyncio-based, so it runs on its own
QThread with a private event loop; events cross into Qt via signals.
No qasync dependency.
"""

from __future__ import annotations

import asyncio
import os
import socket
import sys
import threading
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

try:
    from .main_window import (
        HistoryStore,
        default_config_dir,
        provider_label,
        vendor_env_name,
        vendor_of,
    )
except Exception:  # running as a loose script
    from main_window import (  # type: ignore
        HistoryStore,
        default_config_dir,
        provider_label,
        vendor_env_name,
        vendor_of,
    )

__all__ = ["main", "vendor_env_name", "collect_keys", "session_data", "doctor",
           "set_launch_at_login", "FreefallApp"]

DEFAULT_BRAIN_URL = "ws://127.0.0.1:8765/v1/session"
APP_NAME = "Freefall"


def _core(name: str):
    """Import a sibling core module, package-style or loose."""
    try:
        return __import__(f"{__package__}.{name}", fromlist=[name]) if __package__ else __import__(name)
    except Exception:
        return __import__(name)


# --------------------------------------------------------------------------
# Pure helpers (tested headless)
# --------------------------------------------------------------------------


def collect_keys(settings, keystore=None) -> dict:
    """{env_name: key} for the provider/decider/STT vendors in settings."""
    if keystore is None:
        try:
            keystore = _core("keystore")
        except Exception:
            keystore = None
    keys: dict[str, str] = {}
    for spec in (
        getattr(settings, "provider_spec", ""),
        getattr(settings, "decider_spec", ""),
        getattr(settings, "stt_spec", ""),
    ):
        env = vendor_env_name(spec)
        if not env or env in keys:
            continue
        value = None
        if keystore is not None:
            try:
                value = keystore.get_key(env)
            except Exception:
                value = None
        if not value:
            value = os.environ.get(env)
        if value:
            keys[env] = value
    return keys


def session_data(settings) -> dict:
    """session.create payload for the current settings."""
    mode = getattr(settings, "mode", "dry-run") or "dry-run"
    if mode == "drive" and not getattr(settings, "drive_consent", False):
        mode = "dry-run"
    displays = []
    try:
        displays = _core("capture").ScreenCapture().displays()
    except Exception:
        displays = []
    return {
        "client": "freefall-windows",
        "platform": "windows",
        "displays": displays,
        "mode": mode,
        "modes": ["dry-run", "background", "drive", "guide"],
        "capture": "screen",
        "confirmations": bool(getattr(settings, "confirmations", True)),
        "drive_consent": bool(getattr(settings, "drive_consent", False)),
        "capabilities": ["confirm", "voice", "orb"],
    }


def doctor(settings=None, brain_url: Optional[str] = None, mic=None) -> list[dict]:
    """Environment checks for Settings → About.  Each: name/ok/detail."""
    rows: list[dict] = []
    rows.append({
        "name": "Python",
        "ok": sys.version_info >= (3, 11),
        "detail": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro} at {sys.executable}",
    })
    try:
        import PySide6

        rows.append({"name": "PySide6", "ok": True, "detail": PySide6.__version__})
    except Exception as exc:
        rows.append({"name": "PySide6", "ok": False, "detail": str(exc)})
    if settings is not None:
        env = vendor_env_name(getattr(settings, "provider_spec", ""))
        if env is None:
            rows.append({"name": "Provider key", "ok": True,
                         "detail": f"{provider_label(getattr(settings, 'provider_spec', ''))} is local, no key needed"})
        else:
            present = env in collect_keys(settings)
            rows.append({"name": "Provider key", "ok": present,
                         "detail": f"{env} {'saved' if present else 'missing — add it in Settings → Models'}"})
        rows.append({"name": "Disclosure", "ok": bool(getattr(settings, "disclosure_accepted", False)),
                     "detail": "accepted" if getattr(settings, "disclosure_accepted", False)
                     else "not accepted yet — finish onboarding"})
    if mic is None:
        try:
            from .voice_capture import MicCapture
        except Exception:
            from voice_capture import MicCapture  # type: ignore
        mic = MicCapture(lambda _pcm: None)
    rows.append({"name": "Microphone", "ok": bool(getattr(mic, "available", False)),
                 "detail": "sounddevice ready" if getattr(mic, "available", False)
                 else (getattr(mic, "last_error", None) or "unavailable")})
    url = brain_url or DEFAULT_BRAIN_URL
    parts = urlsplit(url)
    host, port = parts.hostname or "127.0.0.1", parts.port or 8765
    try:
        with socket.create_connection((host, port), timeout=1.0):
            reachable = True
    except OSError:
        reachable = False
    rows.append({"name": "Brain", "ok": reachable,
                 "detail": f"{host}:{port} {'reachable' if reachable else 'not running (starts on first task)'}"})
    return rows


def set_launch_at_login(enabled: bool, command: Optional[str] = None) -> bool:
    """HKCU Run key on Windows; a no-op returning False elsewhere."""
    if sys.platform != "win32":
        return False
    import winreg

    if command is None:
        exe = Path(sys.executable)
        pythonw = exe.with_name("pythonw.exe")
        runner = str(pythonw if pythonw.exists() else exe)
        command = f'"{runner}" -m freefall_win.app'
    key = winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        r"Software\Microsoft\Windows\CurrentVersion\Run",
        0,
        winreg.KEY_SET_VALUE,
    )
    try:
        if enabled:
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(key, APP_NAME)
            except FileNotFoundError:
                pass
    finally:
        winreg.CloseKey(key)
    return True


def repo_root() -> Path:
    """windows-app/freefall_win/app.py -> repository root."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "src" / "freefall").is_dir():
            return parent
    return here.parents[2]


# --------------------------------------------------------------------------
# Qt application
# --------------------------------------------------------------------------

try:
    from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal
    from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPainterPath, QPixmap
    from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

    _QT = True
except Exception:  # pragma: no cover
    _QT = False


if _QT:

    def make_tray_icon(color_hex: str = "#fb923c") -> QIcon:
        """Drawn teardrop icon — no external assets."""
        pixmap = QPixmap(64, 64)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        path = QPainterPath()
        path.moveTo(32, 4)
        path.cubicTo(44, 20, 54, 30, 54, 42)
        path.cubicTo(54, 54, 44, 62, 32, 62)
        path.cubicTo(20, 62, 10, 54, 10, 42)
        path.cubicTo(10, 30, 20, 20, 32, 4)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color_hex))
        painter.drawPath(path)
        painter.setBrush(QColor(20, 22, 30))
        painter.drawEllipse(23, 36, 6, 9)
        painter.drawEllipse(36, 36, 6, 9)
        painter.end()
        return QIcon(pixmap)

    class _Bridge(QObject):
        """Thread-safe signal hub: audio/hotkey/asyncio threads -> GUI."""

        event = Signal(dict)
        brain_error = Signal(str)
        connected = Signal()
        disconnected = Signal()
        hotkey_press = Signal()
        hotkey_release = Signal()
        escape_twice = Signal()
        mic_chunk = Signal(bytes)
        mic_level = Signal(float)

    class _BrainThread(QThread):
        """Runs the asyncio BrainClient; commands arrive via call()."""

        def __init__(self, bridge: _Bridge, client_factory, before_connect=None) -> None:
            super().__init__()
            self.bridge = bridge
            self.client_factory = client_factory
            self.before_connect = before_connect
            self.loop: Optional[asyncio.AbstractEventLoop] = None
            self.client = None
            self._ready = threading.Event()

        def run(self) -> None:  # noqa: N802 (QThread)
            self.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self.loop)
            self._ready.set()
            try:
                self.loop.run_forever()
            finally:
                self.loop.close()

        def call(self, coro_factory) -> None:
            """Schedule a coroutine factory on the brain loop."""
            if not self._ready.wait(timeout=5) or self.loop is None:
                self.bridge.brain_error.emit("Brain thread did not start.")
                return

            async def runner() -> None:
                try:
                    await coro_factory(self.client)
                except Exception as exc:
                    self.bridge.brain_error.emit(str(exc))

            asyncio.run_coroutine_threadsafe(runner(), self.loop)

        def connect_client(self) -> None:
            async def _connect(_client) -> None:
                if self.before_connect is not None and not self.before_connect():
                    raise ConnectionError("brain did not become ready in time")
                self.client = self.client_factory()
                await self.client.connect()
                self.bridge.connected.emit()

            self.call(_connect)

        def shutdown(self) -> None:
            if self.loop is None:
                return

            done = threading.Event()

            async def _close() -> None:
                try:
                    if self.client is not None:
                        await self.client.close()
                except Exception:
                    pass
                finally:
                    self.client = None
                    done.set()
                    self.loop.stop()

            try:
                asyncio.run_coroutine_threadsafe(_close(), self.loop)
                if not done.wait(timeout=3) and self.loop.is_running():
                    self.loop.call_soon_threadsafe(self.loop.stop)
            except Exception:
                if self.loop.is_running():
                    self.loop.call_soon_threadsafe(self.loop.stop)
            self.wait(3000)

    class FreefallApp(QObject):
        def __init__(self, qt_app: QApplication) -> None:
            super().__init__()
            self.qt_app = qt_app
            self.bridge = _Bridge()
            self._load_settings()
            self.history = HistoryStore()
            self.brain_process = None
            self.brain_url = DEFAULT_BRAIN_URL
            self.brain_token: Optional[str] = None
            self.brain_thread: Optional[_BrainThread] = None
            self.connected = False
            self.live_on = False
            self.current_task_title = ""
            self._pending_texts: list[str] = []
            self._pending_audio: list[bytes] = []
            self._pending_end_audio = False
            self._confirm_dialog = None
            self._dialogs: list = []

            from .main_window import MainWindow
            from .orb import OrbWidget, STATE_COLORS
            from .tts import Speaker
            from .voice_capture import MicCapture

            self._state_colors = STATE_COLORS
            self.window = MainWindow(self.settings, self.history)
            self.orb = OrbWidget()
            self.speaker = Speaker()
            self.mic = MicCapture(
                on_chunk=lambda pcm: self.bridge.mic_chunk.emit(pcm),
                on_level=lambda level: self.bridge.mic_level.emit(level),
            )
            self.hotkey = None
            self._quitting = False
            self._build_tray()
            self._wire()
            self._apply_settings_to_ui()
            self._start_hotkey()

        # -- settings -----------------------------------------------------
        def _load_settings(self) -> None:
            store_mod = _core("settings_store")
            self.settings_store = store_mod.SettingsStore()
            self.settings = self.settings_store.load()

        def save_settings(self) -> None:
            try:
                self.settings_store.save(self.settings)
            except Exception as exc:
                self.window.set_status(f"Could not save settings: {exc}")

        def _apply_settings_to_ui(self) -> None:
            self.window.apply_settings(self.settings)
            self.window.set_provider_label(self.settings.provider_spec, live=self.live_on)
            self.orb.set_auto_hide(
                bool(getattr(self.settings, "orb_auto_hide", True)),
                float(getattr(self.settings, "orb_idle_hide_s", 6.0) or 6.0),
            )
            if getattr(self.settings, "show_orb", True):
                self._place_orb()
                self.orb.show_companion()
            else:
                self.orb.hide_companion(user=True)
            if getattr(self, "orb_action", None) is not None:
                self.orb_action.setChecked(bool(getattr(self.settings, "show_orb", True)))
            set_launch_at_login(bool(getattr(self.settings, "launch_at_login", False)))

        def _place_orb(self) -> None:
            screen = self.qt_app.primaryScreen()
            if screen is None:
                return
            geo = screen.availableGeometry()
            self.orb.move(geo.right() - self.orb.width() - 24, geo.bottom() - self.orb.height() - 24)

        # -- tray -----------------------------------------------------------
        def _build_tray(self) -> None:
            self.tray = QSystemTrayIcon(make_tray_icon(), self)
            self.tray.setToolTip("Freefall")
            menu = QMenu()
            for label, slot in (
                ("Open Freefall", self.window.show_near_tray),
                ("Stop task", lambda: self.stop_task("user-input")),
                ("History", self.show_history),
                ("Brain logs", self.show_logs),
                ("Settings", self.show_settings),
            ):
                action = QAction(label, self)
                action.triggered.connect(slot)
                menu.addAction(action)
            self.orb_action = QAction("Show companion orb", self)
            self.orb_action.setCheckable(True)
            self.orb_action.setChecked(bool(getattr(self.settings, "show_orb", True)))
            self.orb_action.toggled.connect(self.set_orb_visible)
            menu.addAction(self.orb_action)
            menu.addSeparator()
            quit_action = QAction("Quit Freefall", self)
            quit_action.triggered.connect(self.quit)
            menu.addAction(quit_action)
            self.tray.setContextMenu(menu)
            self.tray.activated.connect(self._tray_activated)
            self.tray.show()

        def _tray_activated(self, reason) -> None:
            if reason in (
                QSystemTrayIcon.ActivationReason.Trigger,
                QSystemTrayIcon.ActivationReason.DoubleClick,
            ):
                self.window.toggle_near_tray()

        # -- wiring ---------------------------------------------------------
        def _wire(self) -> None:
            w = self.window
            w.task_submitted.connect(self.submit_text)
            w.mic_pressed.connect(self.start_voice)
            w.mic_released.connect(self.end_voice)
            w.mode_changed.connect(self.change_mode)
            w.live_changed.connect(self.set_live)
            w.stop_requested.connect(lambda: self.stop_task("user-input"))
            w.history_requested.connect(self.show_history)
            w.settings_requested.connect(self.show_settings)
            w.logs_requested.connect(self.show_logs)
            w.quit_requested.connect(self.quit)
            self.orb.stop_requested.connect(lambda: self.stop_task("user-input"))
            self.orb.clicked.connect(self.window.show_near_tray)
            self.orb.hide_requested.connect(lambda: self.set_orb_visible(False))
            self.orb.quit_requested.connect(self.quit)
            b = self.bridge
            b.event.connect(self._on_brain_event)
            b.brain_error.connect(self._on_brain_error)
            b.connected.connect(self._on_connected)
            b.disconnected.connect(self._on_disconnected)
            b.hotkey_press.connect(self.start_voice)
            b.hotkey_release.connect(self.end_voice)
            b.escape_twice.connect(lambda: self.stop_task("escape"))
            b.mic_chunk.connect(self._on_mic_chunk)
            b.mic_level.connect(self.orb.set_level)

        def set_orb_visible(self, visible: bool) -> None:
            self.settings.show_orb = bool(visible)
            self.save_settings()
            if getattr(self, "orb_action", None) is not None:
                self.orb_action.setChecked(bool(visible))
            if visible:
                self._place_orb()
                self.orb.show_companion()
                self.window.set_status("Companion orb shown. Right-click it to hide or quit.")
            else:
                self.orb.hide_companion(user=True)
                self.window.set_status("Companion orb hidden. Re-enable it from the tray menu.")

        def _start_hotkey(self) -> None:
            if self.hotkey is not None:
                try:
                    self.hotkey.stop()
                except Exception:
                    pass
                self.hotkey = None
            try:
                hotkey_mod = _core("hotkey_win")
                self.hotkey = hotkey_mod.PushToTalkHotkey(
                    on_press=lambda: self.bridge.hotkey_press.emit(),
                    on_release=lambda: self.bridge.hotkey_release.emit(),
                    combo=getattr(self.settings, "hotkey", "ctrl+alt+space"),
                )
                self.hotkey.on_escape_twice = lambda: self.bridge.escape_twice.emit()
                self.hotkey.start()
                if not getattr(self.hotkey, "available", True):
                    self.window.set_status(
                        "Global hotkey unavailable — use the mic button in the flyout."
                    )
            except Exception as exc:
                self.hotkey = None
                self.window.set_status(f"Global hotkey unavailable ({exc}) — use the mic button.")

        # -- disclosure gate --------------------------------------------------
        def ensure_ready(self) -> bool:
            """Onboarding + disclosure must precede any task or voice."""
            if getattr(self.settings, "onboarded", False) and getattr(
                self.settings, "disclosure_accepted", False
            ):
                return True
            self.show_onboarding()
            return bool(
                getattr(self.settings, "onboarded", False)
                and getattr(self.settings, "disclosure_accepted", False)
            )

        def show_onboarding(self) -> None:
            from .main_window import OnboardingDialog

            dialog = OnboardingDialog(self.settings, on_save=lambda _s: self.save_settings(), parent=None)
            if dialog.exec():
                self.save_settings()
                self._apply_settings_to_ui()
                self._start_hotkey()
                self.window.set_status("Ready — type a task or hold the talk key.")

        # -- brain lifecycle ----------------------------------------------------
        def ensure_brain(self) -> bool:
            """Start the brain process + client if needed.  Async connect."""
            if self.connected:
                return True
            if self.brain_thread is not None and self.brain_thread.isRunning():
                return True  # connecting; work is queued
            try:
                if self.brain_process is None or self.brain_process.poll() is not None:
                    brain_mod = _core("brain_process")
                    keys = collect_keys(self.settings)
                    self.brain_process = brain_mod.BrainProcess(
                        sys.executable, repo_root(), self.settings, keys
                    )
                    started = self.brain_process.start()
                    self.brain_token, self.brain_url = self._parse_brain_start(started)
                    if getattr(self.brain_process, "url", None):
                        self.brain_url = self.brain_process.url
            except Exception as exc:
                self._brain_failed(str(exc))
                return False
            self.window.set_status("Starting brain…")
            self.set_orb_state("thinking", "Starting")
            proc = self.brain_process
            self.brain_thread = _BrainThread(
                self.bridge, self._make_client,
                before_connect=(lambda: proc.wait_ready(timeout=20.0))
                if proc is not None and hasattr(proc, "wait_ready") else None,
            )
            self.brain_thread.start()
            self.brain_thread.connect_client()
            return True

        @staticmethod
        def _parse_brain_start(started) -> tuple[Optional[str], str]:
            """BrainProcess.start() -> token (str), or dict/tuple variants."""
            if isinstance(started, dict):
                return started.get("token") or started.get("owner_token"), \
                    started.get("url") or DEFAULT_BRAIN_URL
            if isinstance(started, (tuple, list)) and started:
                token = started[0]
                url = started[1] if len(started) > 1 else DEFAULT_BRAIN_URL
                return token, url or DEFAULT_BRAIN_URL
            return (str(started) if started else None), DEFAULT_BRAIN_URL

        def _make_client(self):
            protocol = _core("protocol_client")
            executor_mod = _core("executor_adapter")
            capture_mod = _core("capture")
            executor = executor_mod.CommandExecutor()
            capture_source = capture_mod.ScreenCapture()
            return protocol.BrainClient(
                self.brain_url,
                self.brain_token,
                session_data(self.settings),
                on_event=lambda event: self.bridge.event.emit(
                    event if isinstance(event, dict) else {"type": "unknown", "data": event}
                ),
                executor=executor,
                capture_source=capture_source,
            )

        def _brain_failed(self, message: str) -> None:
            tail = ""
            if self.brain_process is not None:
                try:
                    lines = self.brain_process.log_tail(30)
                    tail = "\n".join(lines) if isinstance(lines, (list, tuple)) else str(lines)
                except Exception:
                    tail = ""
            self.set_orb_state("error", "Brain failed to start")
            self.window.set_status("The brain could not start.")
            self.window.set_answer(
                f"Freefall could not start its brain.\n\n{message}"
                + (f"\n\nLast brain log lines:\n{tail}" if tail else "")
                + "\n\nOpen Logs for the full output, or check Settings → About."
            )
            self.window.show_near_tray()

        def restart_session(self, restart_brain: bool = False) -> None:
            """Mode/settings change: new session (and brain if provider changed)."""
            was_connected = self.connected or self.brain_thread is not None
            self._close_client()
            if restart_brain and self.brain_process is not None:
                try:
                    self.brain_process.stop()
                except Exception:
                    pass
                self.brain_process = None
            if was_connected:
                self.ensure_brain()

        def _close_client(self) -> None:
            self.connected = False
            if self.brain_thread is not None:
                self.brain_thread.shutdown()
                self.brain_thread = None

        # -- tasks / voice --------------------------------------------------------
        def submit_text(self, text: str) -> None:
            text = (text or "").strip()
            if not text:
                return
            if not self.ensure_ready():
                self.window.set_status("Finish setup first — nothing was sent.")
                return
            self.current_task_title = text
            self.window.set_current_task(text, running=True)
            self.window.clear_steps()
            self.window.add_step(f"› {text}")
            self.window.set_status("Working…")
            self.set_orb_state("thinking", "Thinking")
            if not self.ensure_brain():
                return
            if self.connected:
                self._send_text(text)
            else:
                self._pending_texts.append(text)

        def _send_text(self, text: str) -> None:
            if self.brain_thread is not None:
                self.brain_thread.call(lambda client: client.send_text_task(text))

        def start_voice(self) -> None:
            if self.mic.running:
                return
            if not self.ensure_ready():
                self.window.set_status("Finish setup first — microphone stayed off.")
                return
            if not self.ensure_brain():
                return
            if not self.mic.available or not self.mic.start():
                message = self.mic.last_error or "Microphone unavailable."
                self.set_orb_state("error", "No microphone")
                self.window.set_status(message)
                self.window.set_answer(
                    message + "\n\nCheck Windows Settings → Privacy → Microphone, "
                    "then try again. You can always type instead."
                )
                return
            self.set_orb_state("listening", "Listening")
            self.window.set_status("Listening — release to send.")

        def _on_mic_chunk(self, pcm: bytes) -> None:
            if self.connected and self.brain_thread is not None:
                self.brain_thread.call(lambda client: client.send_audio_chunk(pcm))
            elif len(self._pending_audio) < 500:  # ~20s at 40ms chunks
                self._pending_audio.append(pcm)

        def end_voice(self) -> None:
            if not self.mic.running:
                return
            self.mic.stop()
            self.orb.set_level(0.0)
            self.set_orb_state("thinking", "Thinking")
            self.window.set_status("Sent — thinking…")
            if self.connected and self.brain_thread is not None:
                self.brain_thread.call(lambda client: client.end_audio())
            else:
                self._pending_end_audio = True

        def stop_task(self, scope: str = "user-input") -> None:
            self.mic.stop()
            self.speaker.stop()
            self._pending_texts.clear()
            self._pending_audio.clear()
            self._pending_end_audio = False
            if self.brain_thread is not None and self.connected:
                self.brain_thread.call(lambda client: client.stop(scope))
            self.set_orb_state("paused", "Stopped")
            self.window.set_status("Stopped.")
            self.window.set_current_task(self.current_task_title, running=False)
            QTimer.singleShot(1500, lambda: self.set_orb_state("idle"))

        def change_mode(self, mode: str) -> None:
            if mode == "drive" and not getattr(self.settings, "drive_consent", False):
                answer = QMessageBox.question(
                    self.window,
                    "Allow Drive mode?",
                    "Drive mode lets Freefall use your real mouse and keyboard "
                    "to do tasks. Moving the mouse yourself, or pressing Esc "
                    "twice, stops it immediately.\n\nAllow Drive mode?",
                )
                if answer != QMessageBox.StandardButton.Yes:
                    self.window.set_mode(getattr(self.settings, "mode", "dry-run"))
                    self.window.set_status(
                        "Drive not allowed yet. Dry-run only plans and clicks nothing."
                    )
                    return
                self.settings.drive_consent = True
            self.settings.mode = mode
            self.save_settings()
            self.window.set_status(f"Mode: {mode}. Reconnecting session…")
            self.restart_session(restart_brain=False)

        def set_live(self, on: bool) -> None:
            if on and not self.ensure_ready():
                self.window.set_live(False)
                return
            if on and not self.ensure_brain():
                self.window.set_live(False)
                return

            def apply(client) -> None:
                # protocol_client may expose any of these spellings.
                if on and callable(getattr(client, "live_start", None)):
                    return client.live_start(
                        speak=bool(getattr(self.settings, "speak_replies", False)))
                if not on and callable(getattr(client, "live_stop", None)):
                    return client.live_stop()
                for name in ("set_live", "live"):
                    method = getattr(client, name, None)
                    if callable(method):
                        return method(on)
                raise RuntimeError("this brain client build has no Live control")

            async def runner(client) -> None:
                result = apply(client)
                if asyncio.iscoroutine(result):
                    await result

            if self.brain_thread is not None:
                self.brain_thread.call(runner)
            self.live_on = on
            self.window.set_provider_label(self.settings.provider_spec, live=on)
            self.window.set_status(
                "Live on — screen and microphone stream to the provider."
                if on else "Live off."
            )
            if on:
                self.set_orb_state("listening", "Live")
                if not self.mic.running:
                    self.mic.start()
            else:
                self.mic.stop()
                self.set_orb_state("idle")

        # -- brain events -----------------------------------------------------------
        def _on_connected(self) -> None:
            self.connected = True
            self.window.set_status("Connected. Ready.")
            self.set_orb_state("idle")
            pending, self._pending_texts = self._pending_texts, []
            for text in pending:
                self._send_text(text)
            audio, self._pending_audio = self._pending_audio, []
            if audio and self.brain_thread is not None:
                for chunk in audio:
                    self.brain_thread.call(
                        lambda client, c=chunk: client.send_audio_chunk(c)
                    )
                if self._pending_end_audio:
                    self._pending_end_audio = False
                    self.brain_thread.call(lambda client: client.end_audio())

        def _on_disconnected(self) -> None:
            self.connected = False
            self.window.set_status("Brain disconnected.")

        def _on_brain_error(self, message: str) -> None:
            self.set_orb_state("error", "Brain error")
            self.window.set_status(f"Brain error: {message}")
            if not self.connected:
                self._close_client()
                self._brain_failed(message)

        def _on_brain_event(self, event: dict) -> None:
            event_type = event.get("type", "")
            data = event.get("data") if isinstance(event.get("data"), dict) else event
            if event_type == "session.created":
                provider = data.get("provider") or self.settings.provider_spec
                self.window.set_provider_label(provider, live=self.live_on)
                self.window.set_status("Connected. Ready.")
            elif event_type == "say":
                text = str(data.get("text", "")).strip()
                if text:
                    self.window.set_answer(text)
                    self.orb.say(text)
                    if getattr(self.settings, "speak_replies", False):
                        self.speaker.speak(text)
            elif event_type == "task.updated":
                self._on_task_updated(data)
            elif event_type == "computer.commands":
                self.set_orb_state("working", "Working")
                for cmd in data.get("cmds", []) or []:
                    line = cmd.get("line") if isinstance(cmd, dict) else str(cmd)
                    if line:
                        self.window.add_step(line)
            elif event_type in ("computer.safety.started", "computer.label.updated"):
                label = data.get("label") or data.get("reason")
                if label:
                    self.window.add_step(str(label))
                target = data.get("target") if isinstance(data.get("target"), dict) else None
                if target and getattr(self.settings, "follow_cursor", True):
                    self.orb.fly_to(int(target.get("x", 0)), int(target.get("y", 0)))
                self.set_orb_state("working", "Working")
            elif event_type == "confirm.request":
                self._on_confirm_request(data)
            elif event_type == "live.state":
                on = bool(data.get("on"))
                self.live_on = on
                self.window.set_live(on)
                self.window.set_provider_label(
                    data.get("provider") or self.settings.provider_spec, live=on
                )
                if data.get("error"):
                    self.window.set_status(f"Live error: {data['error']}")
                    self.set_orb_state("error", "Live error")
            elif event_type == "live.transcript":
                text = str(data.get("text", "")).strip()
                if text:
                    self.window.set_answer(text)
            elif event_type == "disconnected":
                self._on_disconnected()
                self._close_client()
            elif event_type == "voice.out":
                pcm = data.get("pcm")
                if isinstance(pcm, (bytes, bytearray)) and getattr(
                    self.settings, "speak_replies", False
                ):
                    self.speaker.play_pcm(bytes(pcm))
            elif event_type == "error":
                message = str(data.get("message") or data.get("code") or "Unknown brain error")
                if "ConnectTimeout" in message or "timed out" in message.lower():
                    message = (
                        "Could not reach the AI provider in time. Check your "
                        "internet connection (turn off VPN if one is on), then "
                        f"send the task again.\n\nDetails: {message}"
                    )
                self.set_orb_state("error", "Error")
                self.window.set_status(message)
                self.window.set_answer(message)

        def _on_task_updated(self, data: dict) -> None:
            title = str(data.get("title") or self.current_task_title)
            state = str(data.get("state", ""))
            notes = data.get("notes") or []
            if isinstance(notes, str):
                notes = [notes]
            self.current_task_title = title
            if state in ("active", "queued"):
                self.window.set_current_task(title, running=True)
                self.window.set_status("Working…" if state == "active" else "Queued…")
                self.set_orb_state("working", "Working")
                for note in notes:
                    self.window.add_step(str(note))
            elif state in ("done", "stopped"):
                self.window.set_current_task(title, running=False)
                self.window.set_status("Done." if state == "done" else "Stopped.")
                self.set_orb_state("done" if state == "done" else "paused",
                                   "Done" if state == "done" else "Stopped")
                self.history.add(
                    title,
                    status=state,
                    detail="; ".join(str(n) for n in notes),
                    mode=getattr(self.settings, "mode", ""),
                )
                self.window.refresh_recent()

        def _on_confirm_request(self, data: dict) -> None:
            from .main_window import ConfirmDialog

            confirm_id = str(data.get("confirm_id", ""))
            summary = str(data.get("summary", "The agent wants to do something risky."))
            countdown = float(data.get("countdown_s", 30) or 30)
            self.set_orb_state("waiting", "Waiting for you")
            self.orb.say(summary)
            dialog = ConfirmDialog(summary, countdown_s=countdown, parent=None)
            self._confirm_dialog = dialog

            def answered(_result: int) -> None:
                approved = dialog.approved
                if self.brain_thread is not None:
                    self.brain_thread.call(
                        lambda client: client.confirm(confirm_id, approved)
                    )
                self.window.add_step(
                    f"Confirmation {'approved' if approved else 'declined'}: {summary}"
                )
                self.set_orb_state("working" if approved else "paused",
                                   "Working" if approved else "Declined")
                self._confirm_dialog = None

            dialog.finished.connect(answered)
            dialog.show()
            dialog.raise_()
            dialog.activateWindow()

        def set_orb_state(self, state: str, detail: str = "") -> None:
            if getattr(self.settings, "show_orb", True) and state in (
                "listening", "thinking", "working", "waiting", "done", "error",
            ):
                self.orb.show_companion()
            self.orb.set_state(state, detail)
            self.tray.setIcon(make_tray_icon(self._state_colors.get(state, "#fb923c")))
            self.tray.setToolTip(f"Freefall — {detail or state}")

        # -- dialogs ------------------------------------------------------------------
        def show_settings(self) -> None:
            from .main_window import SettingsDialog

            before = (
                self.settings.provider_spec, self.settings.decider_spec,
                self.settings.stt_spec, self.settings.mode, self.settings.hotkey,
            )
            dialog = SettingsDialog(
                self.settings,
                on_save=lambda _s: self.save_settings(),
                doctor_provider=lambda: doctor(self.settings, self.brain_url, self.mic),
                parent=None,
            )
            dialog.logs_requested.connect(self.show_logs)
            dialog.history_requested.connect(self.show_history)
            self._dialogs.append(dialog)
            if dialog.exec():
                self.save_settings()
                self._apply_settings_to_ui()
                after = (
                    self.settings.provider_spec, self.settings.decider_spec,
                    self.settings.stt_spec, self.settings.mode, self.settings.hotkey,
                )
                if after[4] != before[4]:
                    self._start_hotkey()
                if after[:3] != before[:3]:
                    self.restart_session(restart_brain=True)
                elif after[3] != before[3]:
                    self.restart_session(restart_brain=False)
            self._dialogs.remove(dialog)

        def show_history(self) -> None:
            from .main_window import HistoryDialog

            dialog = HistoryDialog(self.history, parent=None)
            def replay(title: str) -> None:
                dialog.accept()
                # History replay always re-runs in Dry-run (parity spec).
                if getattr(self.settings, "mode", "dry-run") != "dry-run":
                    self.window.set_mode("dry-run")
                    self.change_mode("dry-run")
                self.submit_text(title)

            dialog.replay_requested.connect(replay)
            self._dialogs.append(dialog)
            dialog.exec()
            self._dialogs.remove(dialog)
            self.window.refresh_recent()

        def show_logs(self) -> None:
            from .main_window import LogsDialog

            def provider(n: int):
                if self.brain_process is None:
                    return "The brain is not running yet. It starts on your first task."
                return self.brain_process.log_tail(n)

            dialog = LogsDialog(provider, parent=None)
            self._dialogs.append(dialog)
            dialog.exec()
            self._dialogs.remove(dialog)

        # -- shutdown ---------------------------------------------------------------------
        def quit(self) -> None:
            if getattr(self, "_quitting", False):
                return
            self._quitting = True
            self.orb.hide()
            self.window.hide()
            self.mic.stop()
            if self.hotkey is not None:
                try:
                    self.hotkey.stop()
                except Exception:
                    pass
            self.speaker.shutdown()
            self._close_client()
            if self.brain_process is not None:
                try:
                    self.brain_process.stop()
                except Exception:
                    pass
                self.brain_process = None
            self.tray.hide()
            self.orb.close()
            self.window.close()
            self.qt_app.quit()


def main(argv: Optional[list] = None) -> int:
    if not _QT:
        print("Freefall needs PySide6: pip install PySide6-Essentials", file=sys.stderr)
        return 2
    single = None
    try:
        single = _core("single_instance")
        if not single.acquire("FreefallWindows"):
            app = QApplication(argv or sys.argv)
            QMessageBox.information(
                None, "Freefall", "Freefall is already running — check the system tray."
            )
            return 0
    except Exception:
        single = None  # never let the guard stop the app from starting
    if sys.platform == "win32":
        try:
            from freefall._win32 import ensure_dpi_aware

            ensure_dpi_aware()
        except Exception:
            pass
    app = QApplication(argv or sys.argv)
    app.setApplicationName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)
    controller = FreefallApp(app)
    if not getattr(controller.settings, "onboarded", False):
        controller.show_onboarding()
    controller.window.show_near_tray()
    try:
        return app.exec()
    finally:
        if single is not None:
            try:
                single.release()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
