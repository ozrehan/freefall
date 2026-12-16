"""Freefall for Windows UI: flyout, onboarding, settings, history, logs.

Pure helpers (provider/env mapping, :class:`HistoryStore`) import without
Qt so they are unit-testable anywhere; widgets need PySide6.
"""

from __future__ import annotations

import copy
import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Optional

# --------------------------------------------------------------------------
# Modes / providers (mirrors the macOS app and protocol x-modes)
# --------------------------------------------------------------------------

MODES = (
    ("dry-run", "Dry-run", "Plans every step, posts nothing to your apps."),
    ("background", "Background", "Not able to open or control apps on Windows yet — use Drive to let Freefall act."),
    ("drive", "Drive", "Uses your real mouse and keyboard. Move to take over."),
    ("guide", "Guide", "Explains, points and draws. You do the clicking; it never acts."),
)
MODE_IDS = tuple(m[0] for m in MODES)

# vendor -> (label, default model, key env var or None for local servers)
PROVIDERS = {
    "openrouter": ("OpenRouter", "google/gemini-3.1-flash-lite", "OPENROUTER_API_KEY"),
    "openai": ("OpenAI", "gpt-6-luna", "OPENAI_API_KEY"),
    "anthropic": ("Anthropic", "claude-sonnet-4-5", "ANTHROPIC_API_KEY"),
    "gemini": ("Google Gemini", "gemini-3.1-flash-lite", "GEMINI_API_KEY"),
    "deepseek": ("DeepSeek", "deepseek-chat", "DEEPSEEK_API_KEY"),
    "vercel": ("Vercel AI Gateway", "google/gemini-3.1-flash-lite", "AI_GATEWAY_API_KEY"),
    "dashscope": ("DashScope (Qwen)", "qwen3-vl-plus", "DASHSCOPE_API_KEY"),
    "openai-compatible": ("OpenAI-compatible server", "", "OPENAI_COMPATIBLE_API_KEY"),
    "ollama": ("Ollama (local)", "qwen3-vl", None),
    "lmstudio": ("LM Studio (local)", "", None),
    "vllm": ("vLLM (local)", "", None),
}

STT_PROVIDERS = {
    "deepgram": ("Deepgram", "nova-3", "DEEPGRAM_API_KEY"),
    "openai": ("OpenAI Whisper", "whisper-1", "OPENAI_API_KEY"),
    "gemini": ("Google Gemini", "gemini-3.1-flash-lite", "GEMINI_API_KEY"),
    "whisper-local": ("Whisper (local server)", "", None),
}

# Every vendor the brain knows, for key lookup (src/freefall/config.py).
VENDOR_ENV_NAMES = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "vercel": "AI_GATEWAY_API_KEY",
    "openai-compatible": "OPENAI_COMPATIBLE_API_KEY",
    "deepgram": "DEEPGRAM_API_KEY",
    "typesafe": "TYPESAFE_API_KEY",
    "dashscope": "DASHSCOPE_API_KEY",
    "dexter": "FREEFALL_DEXTER_KEY",
    "ollama": None,
    "lmstudio": None,
    "vllm": None,
    "whisper-local": None,
    "local": None,
}


def vendor_of(spec: Optional[str]) -> str:
    """'openrouter:google/model' -> 'openrouter' ('' for empty spec)."""
    if not spec:
        return ""
    return str(spec).split(":", 1)[0].strip().lower()


def model_of(spec: Optional[str]) -> str:
    if not spec or ":" not in str(spec):
        return ""
    return str(spec).split(":", 1)[1].strip()


def make_spec(vendor: str, model: str) -> str:
    vendor = (vendor or "").strip().lower()
    model = (model or "").strip()
    return f"{vendor}:{model}" if model else vendor


def vendor_env_name(spec: Optional[str]) -> Optional[str]:
    """Env var that holds the API key for a 'vendor:model' spec.

    Returns None for local vendors that need no key and for empty specs.
    Unknown vendors get the conventional ``<VENDOR>_API_KEY`` name so a
    key the user saved for them is still found.
    """
    vendor = vendor_of(spec)
    if not vendor:
        return None
    if vendor in VENDOR_ENV_NAMES:
        return VENDOR_ENV_NAMES[vendor]
    return vendor.upper().replace("-", "_") + "_API_KEY"


def provider_label(spec: Optional[str]) -> str:
    vendor = vendor_of(spec)
    for table in (PROVIDERS, STT_PROVIDERS):
        if vendor in table:
            return table[vendor][0]
    return vendor or "no provider"


def default_config_dir() -> Path:
    override = os.environ.get("FREEFALL_WINDOWS_CONFIG_DIR") or os.environ.get("FREEFALL_WIN_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "Freefall"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg) / "freefall-windows"
    return Path.home() / ".config" / "freefall-windows"


# --------------------------------------------------------------------------
# History
# --------------------------------------------------------------------------


@dataclass
class HistoryEntry:
    title: str
    status: str = "done"          # done | stopped | error
    detail: str = ""
    mode: str = ""
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, row: dict) -> "HistoryEntry":
        return cls(
            title=str(row.get("title", "")),
            status=str(row.get("status", "done")),
            detail=str(row.get("detail", "")),
            mode=str(row.get("mode", "")),
            ts=float(row.get("ts", 0) or 0),
        )


class HistoryStore:
    """Task history as JSON in the config dir.  Newest first, capped."""

    MAX_ENTRIES = 200

    def __init__(self, path: Optional[Path | str] = None) -> None:
        self.path = Path(path) if path else default_config_dir() / "history.json"

    def list(self, limit: int = 50) -> list[HistoryEntry]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        rows = data.get("entries") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            return []
        entries = []
        for row in rows:
            if isinstance(row, dict) and row.get("title"):
                try:
                    entries.append(HistoryEntry.from_dict(row))
                except (TypeError, ValueError):
                    continue
        return entries[:limit]

    def add(self, title: str, status: str = "done", detail: str = "", mode: str = "") -> HistoryEntry:
        entry = HistoryEntry(title=title.strip(), status=status, detail=detail, mode=mode)
        entries = [entry] + self.list(limit=self.MAX_ENTRIES)
        self._write(entries[: self.MAX_ENTRIES])
        return entry

    def clear(self) -> None:
        self._write([])

    def _write(self, entries: list[HistoryEntry]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps({"entries": [e.to_dict() for e in entries]}, indent=1),
            encoding="utf-8",
        )
        os.replace(tmp, self.path)


DISCLOSURE_TEXT = (
    "What leaves this computer\n\n"
    "• Screenshots of your screen are sent to your chosen AI provider so the "
    "agent can see what you see. They are sent while a task runs, and in "
    "Live mode continuously.\n"
    "• Your voice is sent to your speech-to-text provider while you hold "
    "the talk key (or continuously in Live mode).\n"
    "• Typed tasks and the agent's replies go to the same provider.\n"
    "• API keys stay on this computer, encrypted with Windows DPAPI, and "
    "are only used to call the provider you chose. They are stored encrypted with Windows DPAPI, tied to your Windows account.\n"
    "• Nothing is sent until you start a task, hold the talk key, or turn "
    "Live on. Dry-run still sends screenshots — it only stops the agent "
    "from acting.\n\n"
    "Windows permissions\n\n"
    "• Microphone: Windows will ask the first time you talk. You can "
    "revoke it in Settings → Privacy → Microphone.\n"
    "• Screen capture needs no special permission on Windows, but "
    "protected content (some video players, password fields) may appear "
    "black.\n"
    "• UIPI: a normal app cannot click or type into windows running as "
    "administrator. If a task needs an elevated app, Freefall will say so "
    "instead of failing silently; running Freefall itself as administrator "
    "removes that limit but is not recommended for everyday use.\n"
    "• This version always captures the whole screen: there is no "
    "single-app Private mode and no password-field masking yet, so do not "
    "start a task while secrets you do not want sent are on screen."
)

# --------------------------------------------------------------------------
# Qt widgets
# --------------------------------------------------------------------------

try:  # pragma: no cover - exercised when PySide6 is present
    from PySide6.QtCore import Qt, QTimer, Signal
    from PySide6.QtGui import QColor, QPainter, QPen
    from PySide6.QtWidgets import (
        QCheckBox,
        QComboBox,
        QDialog,
        QFormLayout,
        QFrame,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QListWidget,
        QListWidgetItem,
        QMessageBox,
        QPlainTextEdit,
        QPushButton,
        QScrollArea,
        QStackedWidget,
        QTabWidget,
        QVBoxLayout,
        QWidget,
    )

    _QT = True
except Exception:  # pragma: no cover
    _QT = False

DARK_QSS = """
QWidget { background:#171922; color:#e8ebf2; font-family:'Segoe UI',sans-serif; font-size:13px; }
QLabel#title { font-size:17px; font-weight:700; }
QLabel#subtitle, QLabel#hint { color:#9aa3b5; }
QLabel#status { color:#c7cede; }
QLineEdit, QComboBox, QPlainTextEdit, QListWidget {
  background:#10121a; border:1px solid #2c3042; border-radius:8px; padding:7px 9px;
  selection-background-color:#3b4a7a;
}
QLineEdit:focus, QComboBox:focus { border-color:#fb923c; }
QPushButton {
  background:#262b3d; border:1px solid #363d55; border-radius:8px; padding:7px 14px; font-weight:600;
}
QPushButton:hover { background:#2f3650; }
QPushButton:disabled { color:#5d6579; background:#1c1f2b; }
QPushButton#primary { background:#ea580c; border-color:#ea580c; color:white; }
QPushButton#primary:hover { background:#f97316; }
QPushButton#primary:disabled { background:#4a3423; color:#a08b7a; }
QPushButton#danger { background:#b91c1c; border-color:#b91c1c; color:white; }
QPushButton#danger:hover { background:#dc2626; }
QPushButton#segment { border-radius:7px; padding:6px 4px; background:transparent; border:none; color:#9aa3b5; }
QPushButton#segment:checked { background:#e8ebf2; color:#171922; }
QPushButton#segment:disabled { color:#4c5468; }
QFrame#card { background:#1e2231; border:1px solid #2c3042; border-radius:12px; }
QFrame#segmentTrack { background:#10121a; border:1px solid #2c3042; border-radius:10px; }
QCheckBox { spacing:8px; }
QTabWidget::pane { border:1px solid #2c3042; border-radius:10px; top:-1px; }
QTabBar::tab { background:#10121a; color:#9aa3b5; padding:7px 14px; border:1px solid #2c3042; }
QTabBar::tab:selected { background:#262b3d; color:#e8ebf2; }
QScrollBar:vertical { background:transparent; width:10px; }
QScrollBar::handle:vertical { background:#363d55; border-radius:5px; }
"""


def _keystore():
    """Import the sibling keystore module however we were launched."""
    try:
        from . import keystore

        return keystore
    except Exception:
        pass
    try:
        import keystore  # type: ignore

        return keystore
    except Exception:
        return None


if _QT:

    def _card() -> QFrame:
        frame = QFrame()
        frame.setObjectName("card")
        return frame

    class MainWindow(QWidget):
        """Tray flyout: ask field, mic, modes, Live, task timeline."""

        task_submitted = Signal(str)
        mic_pressed = Signal()
        mic_released = Signal()
        mode_changed = Signal(str)
        live_changed = Signal(bool)
        stop_requested = Signal()
        history_requested = Signal()
        settings_requested = Signal()
        logs_requested = Signal()
        quit_requested = Signal()

        def __init__(self, settings=None, history: Optional[HistoryStore] = None, parent=None) -> None:
            super().__init__(parent)
            self.settings = settings
            self.history = history or HistoryStore()
            self.setWindowTitle("Freefall")
            self.setWindowFlags(
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.Tool
            )
            self.setStyleSheet(DARK_QSS)
            self.setFixedWidth(400)
            self._build()
            if settings is not None:
                self.apply_settings(settings)
            self.refresh_recent()

        # -- construction ------------------------------------------------
        def _build(self) -> None:
            root = QVBoxLayout(self)
            root.setContentsMargins(16, 14, 16, 14)
            root.setSpacing(10)

            header = QHBoxLayout()
            title = QLabel("Freefall")
            title.setObjectName("title")
            header.addWidget(title)
            header.addStretch(1)
            self.live_btn = QPushButton("● Live")
            self.live_btn.setCheckable(True)
            self.live_btn.setToolTip(
                "Live streams your screen and microphone to the provider continuously."
            )
            self.live_btn.toggled.connect(self.live_changed.emit)
            header.addWidget(self.live_btn)
            root.addLayout(header)

            self.privacy_label = QLabel("Screen → —")
            self.privacy_label.setObjectName("hint")
            root.addWidget(self.privacy_label)

            ask_row = QHBoxLayout()
            self.ask_edit = QLineEdit()
            self.ask_edit.setPlaceholderText("Ask Freefall to do something…")
            self.ask_edit.returnPressed.connect(self._submit)
            ask_row.addWidget(self.ask_edit, 1)
            self.mic_btn = QPushButton("🎙 Hold")
            self.mic_btn.setToolTip("Hold to talk, release to send")
            self.mic_btn.pressed.connect(self.mic_pressed.emit)
            self.mic_btn.released.connect(self.mic_released.emit)
            ask_row.addWidget(self.mic_btn)
            self.send_btn = QPushButton("Send")
            self.send_btn.setObjectName("primary")
            self.send_btn.clicked.connect(self._submit)
            ask_row.addWidget(self.send_btn)
            root.addLayout(ask_row)

            track = QFrame()
            track.setObjectName("segmentTrack")
            seg_row = QHBoxLayout(track)
            seg_row.setContentsMargins(3, 3, 3, 3)
            seg_row.setSpacing(2)
            self.mode_btns: dict[str, QPushButton] = {}
            for mode_id, label, note in MODES:
                btn = QPushButton(label)
                btn.setObjectName("segment")
                btn.setCheckable(True)
                btn.setToolTip(note)
                btn.clicked.connect(lambda _checked=False, m=mode_id: self._mode_clicked(m))
                self.mode_btns[mode_id] = btn
                seg_row.addWidget(btn, 1)
            root.addWidget(track)
            self.mode_note = QLabel("")
            self.mode_note.setObjectName("hint")
            self.mode_note.setWordWrap(True)
            root.addWidget(self.mode_note)

            self.status_label = QLabel("Ready")
            self.status_label.setObjectName("status")
            self.status_label.setWordWrap(True)
            root.addWidget(self.status_label)

            answer_card = _card()
            answer_layout = QVBoxLayout(answer_card)
            answer_layout.setContentsMargins(12, 10, 12, 10)
            self.answer_label = QLabel("Answers and updates appear here.")
            self.answer_label.setWordWrap(True)
            self.answer_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            answer_layout.addWidget(self.answer_label)
            root.addWidget(answer_card)

            task_row = QHBoxLayout()
            self.task_label = QLabel("No task running")
            self.task_label.setStyleSheet("font-weight:700;")
            task_row.addWidget(self.task_label, 1)
            self.stop_btn = QPushButton("Stop")
            self.stop_btn.setObjectName("danger")
            self.stop_btn.setEnabled(False)
            self.stop_btn.clicked.connect(self.stop_requested.emit)
            task_row.addWidget(self.stop_btn)
            root.addLayout(task_row)

            self.steps_list = QListWidget()
            self.steps_list.setMaximumHeight(130)
            root.addWidget(self.steps_list)

            recent_label = QLabel("Recent tasks")
            recent_label.setObjectName("hint")
            root.addWidget(recent_label)
            self.recent_list = QListWidget()
            self.recent_list.setMaximumHeight(96)
            self.recent_list.itemClicked.connect(
                lambda item: self.ask_edit.setText(item.data(Qt.ItemDataRole.UserRole) or "")
            )
            self.recent_list.itemDoubleClicked.connect(
                lambda item: self.task_submitted.emit(item.data(Qt.ItemDataRole.UserRole) or "")
            )
            root.addWidget(self.recent_list)

            footer = QHBoxLayout()
            for label, signal in (
                ("History", self.history_requested),
                ("Logs", self.logs_requested),
                ("Settings", self.settings_requested),
                ("Quit", self.quit_requested),
            ):
                btn = QPushButton(label)
                btn.clicked.connect(signal.emit)
                footer.addWidget(btn)
            root.addLayout(footer)

        # -- public API ----------------------------------------------------
        def apply_settings(self, settings) -> None:
            self.settings = settings
            self.set_mode(getattr(settings, "mode", "dry-run") or "dry-run")
            drive_ok = bool(getattr(settings, "drive_consent", False))
            drive_btn = self.mode_btns["drive"]
            drive_btn.setEnabled(drive_ok)
            drive_btn.setToolTip(
                dict((m[0], m[2]) for m in MODES)["drive"]
                if drive_ok
                else "Turn on Allow Drive mode in Settings → Safety first"
            )
            self.set_provider_label(getattr(settings, "provider_spec", ""))

        def set_provider_label(self, spec: Optional[str], live: bool = False) -> None:
            label = provider_label(spec)
            suffix = " (Live: continuous)" if live else ""
            self.privacy_label.setText(f"Screen → {label}{suffix}")

        def set_mode(self, mode: str) -> None:
            if mode not in self.mode_btns:
                mode = "dry-run"
            for mode_id, btn in self.mode_btns.items():
                btn.setChecked(mode_id == mode)
            self.mode_note.setText(dict((m[0], m[2]) for m in MODES)[mode])
            self._mode = mode

        @property
        def mode(self) -> str:
            return getattr(self, "_mode", "dry-run")

        def set_live(self, on: bool) -> None:
            self.live_btn.blockSignals(True)
            self.live_btn.setChecked(on)
            self.live_btn.blockSignals(False)
            self.live_btn.setStyleSheet("color:#f87171;" if on else "")

        @property
        def live(self) -> bool:
            return self.live_btn.isChecked()

        def set_status(self, text: str) -> None:
            self.status_label.setText(text)

        def set_answer(self, text: str) -> None:
            self.answer_label.setText(text)

        def set_current_task(self, title: str, running: bool = True) -> None:
            self.task_label.setText(title or "No task running")
            self.stop_btn.setEnabled(bool(running and title))

        def add_step(self, text: str) -> None:
            item = QListWidgetItem(text)
            self.steps_list.addItem(item)
            self.steps_list.scrollToBottom()

        def clear_steps(self) -> None:
            self.steps_list.clear()

        def set_busy(self, busy: bool) -> None:
            self.send_btn.setEnabled(not busy)
            self.stop_btn.setEnabled(busy)

        def refresh_recent(self) -> None:
            self.recent_list.clear()
            for entry in self.history.list(limit=8):
                item = QListWidgetItem(f"{entry.title}  ·  {entry.status}")
                item.setData(Qt.ItemDataRole.UserRole, entry.title)
                self.recent_list.addItem(item)
            if self.recent_list.count() == 0:
                item = QListWidgetItem("No tasks yet")
                item.setFlags(Qt.ItemFlag.NoItemFlags)
                self.recent_list.addItem(item)

        def show_near_tray(self) -> None:
            """Show at the bottom-right of the primary screen, above the taskbar."""
            screen = self.screen()
            if screen is not None:
                geo = screen.availableGeometry()
                self.adjustSize()
                self.move(geo.right() - self.width() - 12, geo.bottom() - self.height() - 12)
            self.show()
            self.raise_()
            self.activateWindow()
            self.ask_edit.setFocus()

        def toggle_near_tray(self) -> None:
            if self.isVisible():
                self.hide()
            else:
                self.show_near_tray()

        # -- internals -----------------------------------------------------
        def _submit(self) -> None:
            text = self.ask_edit.text().strip()
            if not text:
                return
            self.ask_edit.clear()
            self.task_submitted.emit(text)

        def _mode_clicked(self, mode: str) -> None:
            self.set_mode(mode)
            self.mode_changed.emit(mode)

        def closeEvent(self, event) -> None:  # noqa: N802
            event.ignore()
            self.hide()

        def keyPressEvent(self, event) -> None:  # noqa: N802
            if event.key() == Qt.Key.Key_Escape:
                self.hide()
            else:
                super().keyPressEvent(event)

    # ----------------------------------------------------------------------
    # Confirmation dialog: countdown, timeout = No, hover pauses
    # ----------------------------------------------------------------------

    class _CountdownRing(QWidget):
        def __init__(self, parent=None) -> None:
            super().__init__(parent)
            self.fraction = 1.0
            self.setFixedSize(54, 54)

        def set_fraction(self, fraction: float) -> None:
            self.fraction = max(0.0, min(1.0, fraction))
            self.update()

        def paintEvent(self, _event) -> None:  # noqa: N802
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            rect = self.rect().adjusted(5, 5, -5, -5)
            pen = QPen(QColor("#2c3042"), 5)
            painter.setPen(pen)
            painter.drawEllipse(rect)
            pen.setColor(QColor("#facc15" if self.fraction > 0.25 else "#f87171"))
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawArc(rect, 90 * 16, int(-360 * 16 * self.fraction))
            painter.end()

    class ConfirmDialog(QDialog):
        """Ask before a risky action.  Silence is a No."""

        def __init__(self, summary: str, countdown_s: float = 30.0, parent=None) -> None:
            super().__init__(parent)
            self.setWindowTitle("Freefall — confirm")
            self.setWindowFlags(
                Qt.WindowType.Dialog
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.FramelessWindowHint
            )
            self.setStyleSheet(DARK_QSS)
            self.setMinimumWidth(380)
            self.approved = False
            self._total = max(0.1, float(countdown_s))
            self._remaining = self._total
            self._paused = False

            root = QVBoxLayout(self)
            root.setContentsMargins(18, 16, 18, 16)
            root.setSpacing(12)
            title = QLabel("Allow this action?")
            title.setObjectName("title")
            root.addWidget(title)
            self.summary_label = QLabel(summary)
            self.summary_label.setWordWrap(True)
            root.addWidget(self.summary_label)

            row = QHBoxLayout()
            self.ring = _CountdownRing()
            row.addWidget(self.ring)
            self.countdown_label = QLabel("")
            self.countdown_label.setWordWrap(True)
            row.addWidget(self.countdown_label, 1)
            root.addLayout(row)

            buttons = QHBoxLayout()
            self.no_btn = QPushButton("No")
            self.no_btn.setObjectName("danger")
            self.no_btn.clicked.connect(lambda: self._finish(False))
            buttons.addWidget(self.no_btn, 1)
            self.yes_btn = QPushButton("Yes, do it")
            self.yes_btn.setObjectName("primary")
            self.yes_btn.clicked.connect(lambda: self._finish(True))
            buttons.addWidget(self.yes_btn, 1)
            root.addLayout(buttons)
            self.no_btn.setFocus()  # Enter must never mean Yes by accident

            self._timer = QTimer(self)
            self._timer.setInterval(100)
            self._timer.timeout.connect(self._tick)
            self._timer.start()
            self._refresh()

        def _refresh(self) -> None:
            self.ring.set_fraction(self._remaining / self._total)
            if self._paused:
                self.countdown_label.setText(
                    f"Paused while you decide ({self._remaining:.0f}s left). "
                    "Move the pointer away to resume the countdown."
                )
            else:
                self.countdown_label.setText(
                    f"No answer in {self._remaining:.0f}s counts as No. "
                    "Hover here to pause the countdown."
                )

        def _tick(self) -> None:
            if self._paused:
                return
            self._remaining -= 0.1
            if self._remaining <= 0:
                self._remaining = 0
                self._refresh()
                self._finish(False)
                return
            self._refresh()

        def _finish(self, approved: bool) -> None:
            self.approved = approved
            self._timer.stop()
            self.accept() if approved else self.reject()

        def enterEvent(self, event) -> None:  # noqa: N802
            self._paused = True
            self._refresh()
            super().enterEvent(event)

        def leaveEvent(self, event) -> None:  # noqa: N802
            self._paused = False
            self._refresh()
            super().leaveEvent(event)

        def closeEvent(self, event) -> None:  # noqa: N802
            self.approved = False
            self._timer.stop()
            super().closeEvent(event)

        def keyPressEvent(self, event) -> None:  # noqa: N802
            if event.key() == Qt.Key.Key_Escape:
                self._finish(False)
            else:
                super().keyPressEvent(event)

    # ----------------------------------------------------------------------
    # Shared provider/key editor used by onboarding + settings
    # ----------------------------------------------------------------------

    class _ProviderEditor(QWidget):
        """Vendor combo + model field + API key field with Save/Delete."""

        def __init__(self, table: dict, spec: str = "", parent=None) -> None:
            super().__init__(parent)
            self.table = table
            layout = QFormLayout(self)
            layout.setContentsMargins(0, 0, 0, 0)
            self.vendor_combo = QComboBox()
            for vendor, (label, _model, _env) in table.items():
                self.vendor_combo.addItem(label, vendor)
            layout.addRow("Provider", self.vendor_combo)
            self.model_edit = QLineEdit()
            layout.addRow("Model", self.model_edit)
            key_row = QHBoxLayout()
            self.key_edit = QLineEdit()
            self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
            self.key_edit.setPlaceholderText("Paste API key")
            key_row.addWidget(self.key_edit, 1)
            self.save_key_btn = QPushButton("Save key")
            self.save_key_btn.clicked.connect(self.save_key)
            key_row.addWidget(self.save_key_btn)
            self.delete_key_btn = QPushButton("Delete")
            self.delete_key_btn.clicked.connect(self.delete_key)
            key_row.addWidget(self.delete_key_btn)
            layout.addRow("API key", key_row)
            self.key_status = QLabel("")
            self.key_status.setObjectName("hint")
            layout.addRow("", self.key_status)
            self.vendor_combo.currentIndexChanged.connect(self._vendor_changed)
            self.set_spec(spec)

        @property
        def vendor(self) -> str:
            return self.vendor_combo.currentData() or ""

        @property
        def spec(self) -> str:
            return make_spec(self.vendor, self.model_edit.text())

        def set_spec(self, spec: str) -> None:
            vendor = vendor_of(spec)
            idx = self.vendor_combo.findData(vendor)
            if idx < 0 and vendor:
                label = "Local (built-in)" if vendor == "local" else vendor
                self.vendor_combo.addItem(label, vendor)
                idx = self.vendor_combo.findData(vendor)
            if idx >= 0:
                self.vendor_combo.setCurrentIndex(idx)
            model = model_of(spec)
            if model:
                self.model_edit.setText(model)
            elif idx >= 0:
                self.model_edit.setText(self.table.get(self.vendor, ('', '', None))[1])
            self._refresh_key_status()

        def _vendor_changed(self) -> None:
            default_model = self.table.get(self.vendor, ("", "", None))[1]
            self.model_edit.setEnabled(self.vendor != "local")
            if default_model:
                self.model_edit.setText(default_model)
            self.key_edit.clear()
            self._refresh_key_status()

        def env_name(self) -> Optional[str]:
            return vendor_env_name(self.spec)

        def has_key(self) -> bool:
            env = self.env_name()
            if env is None:
                return True  # local server: no key needed
            ks = _keystore()
            if ks is None:
                return bool(os.environ.get(env))
            try:
                return bool(ks.has_key(env))
            except Exception:
                return False

        def save_key(self) -> bool:
            env = self.env_name()
            if env is None:
                self.key_status.setText("This provider runs locally — no key needed.")
                return True
            key = self.key_edit.text().strip()
            if not key:
                self.key_status.setText("Paste a key first, then Save.")
                return False
            ks = _keystore()
            if ks is None:
                self.key_status.setText("Key store unavailable in this build.")
                return False
            try:
                ks.set_key(env, key)
            except Exception as exc:
                self.key_status.setText(f"Could not save key: {exc}")
                return False
            self.key_edit.clear()
            self._refresh_key_status()
            return True

        def delete_key(self) -> None:
            env = self.env_name()
            ks = _keystore()
            if env and ks is not None:
                try:
                    ks.delete_key(env)
                except Exception as exc:
                    self.key_status.setText(f"Could not delete key: {exc}")
                    return
            self._refresh_key_status()

        def _refresh_key_status(self) -> None:
            env = self.env_name()
            local = env is None
            self.key_edit.setEnabled(not local)
            self.save_key_btn.setEnabled(not local)
            self.delete_key_btn.setEnabled(not local)
            if local:
                self.key_status.setText("Local provider — no API key needed.")
            elif self.has_key():
                self.key_status.setText(f"Key saved, DPAPI-encrypted ({env}).")
            else:
                self.key_status.setText(f"No key saved yet ({env}).")

    # ----------------------------------------------------------------------
    # Onboarding: provider -> disclosure gate -> voice
    # ----------------------------------------------------------------------

    class OnboardingDialog(QDialog):
        def __init__(self, settings, on_save: Optional[Callable] = None, parent=None) -> None:
            super().__init__(parent)
            self.settings = settings
            self.on_save = on_save
            self.setWindowTitle("Welcome to Freefall")
            self.setStyleSheet(DARK_QSS)
            self.setMinimumSize(520, 560)
            root = QVBoxLayout(self)
            root.setContentsMargins(22, 20, 22, 20)
            root.setSpacing(12)
            title = QLabel("Welcome to Freefall")
            title.setObjectName("title")
            root.addWidget(title)
            self.step_label = QLabel("")
            self.step_label.setObjectName("subtitle")
            root.addWidget(self.step_label)

            self.pages = QStackedWidget()
            root.addWidget(self.pages, 1)
            self.pages.addWidget(self._provider_page())
            self.pages.addWidget(self._disclosure_page())
            self.pages.addWidget(self._voice_page())

            nav = QHBoxLayout()
            self.back_btn = QPushButton("Back")
            self.back_btn.clicked.connect(lambda: self._go(self.pages.currentIndex() - 1))
            nav.addWidget(self.back_btn)
            nav.addStretch(1)
            self.next_btn = QPushButton("Continue")
            self.next_btn.setObjectName("primary")
            self.next_btn.clicked.connect(self._next)
            nav.addWidget(self.next_btn)
            root.addLayout(nav)
            self._mic = None
            self._go(0)

        def _provider_page(self) -> QWidget:
            page = QWidget()
            layout = QVBoxLayout(page)
            layout.setContentsMargins(0, 0, 0, 0)
            text = QLabel(
                "Choose the AI provider that will see your screen and plan tasks. "
                "Your key is stored encrypted (Windows DPAPI) and only used "
                "to call this provider."
            )
            text.setWordWrap(True)
            layout.addWidget(text)
            self.provider_editor = _ProviderEditor(
                PROVIDERS, getattr(self.settings, "provider_spec", "") or ""
            )
            layout.addWidget(self.provider_editor)
            self.provider_error = QLabel("")
            self.provider_error.setStyleSheet("color:#f87171;")
            self.provider_error.setWordWrap(True)
            layout.addWidget(self.provider_error)
            layout.addStretch(1)
            return page

        def _disclosure_page(self) -> QWidget:
            page = QWidget()
            layout = QVBoxLayout(page)
            layout.setContentsMargins(0, 0, 0, 0)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            body = QLabel(DISCLOSURE_TEXT)
            body.setWordWrap(True)
            body.setAlignment(Qt.AlignmentFlag.AlignTop)
            scroll.setWidget(body)
            layout.addWidget(scroll, 1)
            self.disclosure_check = QCheckBox(
                "I understand what is sent, and to whom, and I agree to continue."
            )
            self.disclosure_check.toggled.connect(lambda _on: self._refresh_nav())
            layout.addWidget(self.disclosure_check)
            return page

        def _voice_page(self) -> QWidget:
            page = QWidget()
            layout = QVBoxLayout(page)
            layout.setContentsMargins(0, 0, 0, 0)
            text = QLabel(
                "Voice is optional. Hold the talk key, speak, release to send. "
                "Pick a speech-to-text provider, or skip and type instead."
            )
            text.setWordWrap(True)
            layout.addWidget(text)
            self.stt_editor = _ProviderEditor(
                STT_PROVIDERS, getattr(self.settings, "stt_spec", "") or ""
            )
            layout.addWidget(self.stt_editor)
            form = QFormLayout()
            self.language_edit = QLineEdit(getattr(self.settings, "stt_language", "") or "")
            self.language_edit.setPlaceholderText("e.g. en, hi, te — blank = auto-detect")
            form.addRow("Language", self.language_edit)
            self.hotkey_edit = QLineEdit(getattr(self.settings, "hotkey", "") or "ctrl+space")
            form.addRow("Hold-to-talk key", self.hotkey_edit)
            layout.addLayout(form)
            self.speak_check = QCheckBox("Speak replies out loud")
            self.speak_check.setChecked(bool(getattr(self.settings, "speak_replies", False)))
            layout.addWidget(self.speak_check)
            self.drive_check = QCheckBox(
                "Allow Drive mode — Freefall uses my real mouse and keyboard "
                "(Esc twice stops it)"
            )
            self.drive_check.setChecked(True)
            layout.addWidget(self.drive_check)
            mic_row = QHBoxLayout()
            self.mic_test_btn = QPushButton("Test microphone (3s)")
            self.mic_test_btn.clicked.connect(self._test_mic)
            mic_row.addWidget(self.mic_test_btn)
            self.mic_status = QLabel("")
            self.mic_status.setObjectName("hint")
            mic_row.addWidget(self.mic_status, 1)
            layout.addLayout(mic_row)
            layout.addStretch(1)
            return page

        def _test_mic(self) -> None:
            try:
                from .voice_capture import MicCapture
            except Exception:
                from voice_capture import MicCapture  # type: ignore
            levels: list[float] = []
            mic = MicCapture(lambda _pcm: None, on_level=levels.append)
            self._mic = mic
            if not mic.available or not mic.start():
                self.mic_status.setText(mic.last_error or "Microphone unavailable.")
                return
            self.mic_test_btn.setEnabled(False)
            self.mic_status.setText("Listening… say something.")

            def finish() -> None:
                mic.stop()
                self.mic_test_btn.setEnabled(True)
                peak = max(levels) if levels else 0.0
                self.mic_status.setText(
                    f"Microphone works (peak level {peak:.0%})."
                    if peak > 0.02
                    else "No sound heard — check the mic and Windows privacy settings."
                )

            QTimer.singleShot(3000, finish)

        def _go(self, index: int) -> None:
            index = max(0, min(2, index))
            self.pages.setCurrentIndex(index)
            self.step_label.setText(
                ("Step 1 of 3 — AI provider", "Step 2 of 3 — What is sent",
                 "Step 3 of 3 — Voice")[index]
            )
            self._refresh_nav()

        def _refresh_nav(self) -> None:
            index = self.pages.currentIndex()
            self.back_btn.setEnabled(index > 0)
            self.next_btn.setText("Finish" if index == 2 else "Continue")
            if index == 1:
                self.next_btn.setEnabled(self.disclosure_check.isChecked())
            else:
                self.next_btn.setEnabled(True)

        def _next(self) -> None:
            index = self.pages.currentIndex()
            if index == 0:
                if self.provider_editor.key_edit.text().strip():
                    if not self.provider_editor.save_key():
                        return
                if not self.provider_editor.model_edit.text().strip():
                    self.provider_error.setText("Enter a model name to continue.")
                    return
                if not self.provider_editor.has_key():
                    self.provider_error.setText(
                        "Save an API key for this provider, or pick a local provider."
                    )
                    return
                self.provider_error.setText("")
                self._go(1)
            elif index == 1:
                if not self.disclosure_check.isChecked():
                    return
                self._go(2)
            else:
                self._finish()

        def _finish(self) -> None:
            if self.stt_editor.key_edit.text().strip():
                self.stt_editor.save_key()
            s = self.settings
            s.provider_spec = self.provider_editor.spec
            s.stt_spec = self.stt_editor.spec
            s.stt_language = self.language_edit.text().strip()
            s.hotkey = self.hotkey_edit.text().strip() or "ctrl+space"
            s.speak_replies = self.speak_check.isChecked()
            s.drive_consent = self.drive_check.isChecked()
            s.mode = "drive" if s.drive_consent else "dry-run"
            s.disclosure_accepted = True
            s.onboarded = True
            if self.on_save is not None:
                self.on_save(s)
            self.accept()

        def closeEvent(self, event) -> None:  # noqa: N802
            if self._mic is not None:
                self._mic.stop()
            super().closeEvent(event)

    # ----------------------------------------------------------------------
    # Settings
    # ----------------------------------------------------------------------

    class SettingsDialog(QDialog):
        settings_saved = Signal(object)
        logs_requested = Signal()
        history_requested = Signal()

        def __init__(
            self,
            settings,
            on_save: Optional[Callable] = None,
            doctor_provider: Optional[Callable[[], list]] = None,
            parent=None,
        ) -> None:
            super().__init__(parent)
            self.original = settings
            self.settings = copy.deepcopy(settings)
            self.on_save = on_save
            self.doctor_provider = doctor_provider
            self.setWindowTitle("Freefall Settings")
            self.setStyleSheet(DARK_QSS)
            self.setMinimumSize(560, 560)
            root = QVBoxLayout(self)
            root.setContentsMargins(18, 16, 18, 16)
            tabs = QTabWidget()
            root.addWidget(tabs, 1)
            tabs.addTab(self._general_tab(), "General")
            tabs.addTab(self._voice_tab(), "Voice")
            tabs.addTab(self._models_tab(), "Models")
            tabs.addTab(self._safety_tab(), "Safety")
            tabs.addTab(self._shortcuts_tab(), "Shortcuts")
            tabs.addTab(self._privacy_tab(), "Privacy")
            tabs.addTab(self._about_tab(), "About")
            buttons = QHBoxLayout()
            buttons.addStretch(1)
            cancel = QPushButton("Cancel")
            cancel.clicked.connect(self.reject)
            buttons.addWidget(cancel)
            save = QPushButton("Save")
            save.setObjectName("primary")
            save.clicked.connect(self._save)
            buttons.addWidget(save)
            root.addLayout(buttons)

        def _general_tab(self) -> QWidget:
            page = QWidget()
            form = QFormLayout(page)
            self.mode_combo = QComboBox()
            for mode_id, label, _note in MODES:
                self.mode_combo.addItem(label, mode_id)
            idx = self.mode_combo.findData(getattr(self.settings, "mode", "dry-run"))
            self.mode_combo.setCurrentIndex(max(0, idx))
            form.addRow("Default mode", self.mode_combo)
            self.show_orb_check = QCheckBox("Show companion orb")
            self.show_orb_check.setChecked(bool(getattr(self.settings, "show_orb", True)))
            form.addRow("", self.show_orb_check)
            self.orb_auto_hide_check = QCheckBox(
                "Hide companion orb when idle (it returns during tasks)"
            )
            self.orb_auto_hide_check.setChecked(
                bool(getattr(self.settings, "orb_auto_hide", True))
            )
            form.addRow("", self.orb_auto_hide_check)
            self.follow_check = QCheckBox("Orb follows the action on screen")
            self.follow_check.setChecked(bool(getattr(self.settings, "follow_cursor", True)))
            form.addRow("", self.follow_check)
            self.launch_check = QCheckBox("Launch Freefall when I sign in to Windows")
            self.launch_check.setChecked(bool(getattr(self.settings, "launch_at_login", False)))
            form.addRow("", self.launch_check)
            return page

        def _voice_tab(self) -> QWidget:
            page = QWidget()
            layout = QVBoxLayout(page)
            self.stt_editor = _ProviderEditor(
                STT_PROVIDERS, getattr(self.settings, "stt_spec", "") or ""
            )
            layout.addWidget(self.stt_editor)
            form = QFormLayout()
            self.language_edit = QLineEdit(getattr(self.settings, "stt_language", "") or "")
            self.language_edit.setPlaceholderText("e.g. en, hi, te — blank = auto-detect")
            form.addRow("Language", self.language_edit)
            layout.addLayout(form)
            self.speak_check = QCheckBox("Speak replies out loud")
            self.speak_check.setChecked(bool(getattr(self.settings, "speak_replies", False)))
            layout.addWidget(self.speak_check)
            row = QHBoxLayout()
            test_voice = QPushButton("Test voice")
            test_voice.clicked.connect(self._test_voice)
            row.addWidget(test_voice)
            self.voice_status = QLabel("")
            self.voice_status.setObjectName("hint")
            row.addWidget(self.voice_status, 1)
            layout.addLayout(row)
            layout.addStretch(1)
            return page

        def _test_voice(self) -> None:
            try:
                from .tts import Speaker
            except Exception:
                from tts import Speaker  # type: ignore
            speaker = Speaker()
            if speaker.speak("Freefall voice test. Spoken replies are working."):
                self.voice_status.setText(f"Speaking via {speaker.backend}.")
            else:
                self.voice_status.setText(speaker.last_error or "No speech backend available.")

        def _models_tab(self) -> QWidget:
            page = QWidget()
            layout = QVBoxLayout(page)
            layout.addWidget(QLabel("Agent (sees the screen, plans tasks)"))
            self.provider_editor = _ProviderEditor(
                PROVIDERS, getattr(self.settings, "provider_spec", "") or ""
            )
            layout.addWidget(self.provider_editor)
            layout.addWidget(QLabel("Decider (safety check before acting)"))
            self.decider_editor = _ProviderEditor(
                PROVIDERS, getattr(self.settings, "decider_spec", "") or ""
            )
            layout.addWidget(self.decider_editor)
            layout.addStretch(1)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(page)
            return scroll

        def _safety_tab(self) -> QWidget:
            page = QWidget()
            layout = QVBoxLayout(page)
            self.confirm_check = QCheckBox(
                "Ask for confirmation before risky actions (sending, deleting, paying)"
            )
            self.confirm_check.setChecked(bool(getattr(self.settings, "confirmations", True)))
            layout.addWidget(self.confirm_check)
            note = QLabel(
                "When a confirmation appears, no answer before the countdown "
                "ends counts as No."
            )
            note.setObjectName("hint")
            note.setWordWrap(True)
            layout.addWidget(note)
            self.drive_check = QCheckBox("Allow Drive mode (uses your real mouse and keyboard)")
            self.drive_check.setChecked(bool(getattr(self.settings, "drive_consent", False)))
            layout.addWidget(self.drive_check)
            warn = QLabel(
                "In Drive mode Freefall moves your actual pointer. Moving the "
                "mouse yourself, or pressing Esc twice, stops it immediately. "
                "Windows UIPI means it still cannot control apps running as "
                "administrator unless Freefall itself is elevated."
            )
            warn.setObjectName("hint")
            warn.setWordWrap(True)
            layout.addWidget(warn)
            layout.addStretch(1)
            return page

        def _shortcuts_tab(self) -> QWidget:
            page = QWidget()
            form = QFormLayout(page)
            self.hotkey_edit = QLineEdit(getattr(self.settings, "hotkey", "") or "ctrl+space")
            form.addRow("Hold-to-talk", self.hotkey_edit)
            hint = QLabel(
                "Hold the key, speak, release to send. Examples: ctrl+space, "
                "ctrl+shift+v, f9. Pressing Esc twice anywhere stops the current "
                "task immediately."
            )
            hint.setObjectName("hint")
            hint.setWordWrap(True)
            form.addRow("", hint)
            return page

        def _privacy_tab(self) -> QWidget:
            page = QWidget()
            layout = QVBoxLayout(page)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            body = QLabel(DISCLOSURE_TEXT)
            body.setWordWrap(True)
            body.setAlignment(Qt.AlignmentFlag.AlignTop)
            scroll.setWidget(body)
            layout.addWidget(scroll, 1)
            row = QHBoxLayout()
            history_btn = QPushButton("Task history")
            history_btn.clicked.connect(self.history_requested.emit)
            row.addWidget(history_btn)
            logs_btn = QPushButton("Brain logs")
            logs_btn.clicked.connect(self.logs_requested.emit)
            row.addWidget(logs_btn)
            layout.addLayout(row)
            return page

        def _about_tab(self) -> QWidget:
            page = QWidget()
            layout = QVBoxLayout(page)
            title = QLabel("Freefall for Windows")
            title.setObjectName("title")
            layout.addWidget(title)
            sub = QLabel(
                "A computer-use agent: describe a task, it sees your screen and "
                "does it — in Dry-run, Background, Drive or Guide mode."
            )
            sub.setWordWrap(True)
            layout.addWidget(sub)
            try:
                from . import __version__ as _version
            except Exception:
                _version = "0.1.0"
            version_label = QLabel(
                f'Version {_version} · <a href="https://github.com/walidboulanouar/freefall">'
                "github.com/walidboulanouar/freefall</a>"
            )
            version_label.setOpenExternalLinks(True)
            version_label.setObjectName("hint")
            layout.addWidget(version_label)
            layout.addWidget(QLabel("Doctor checks"))
            self.doctor_list = QListWidget()
            layout.addWidget(self.doctor_list, 1)
            row = QHBoxLayout()
            refresh = QPushButton("Re-run checks")
            refresh.clicked.connect(self.refresh_doctor)
            row.addWidget(refresh)
            logs_btn = QPushButton("Brain logs")
            logs_btn.clicked.connect(self.logs_requested.emit)
            row.addWidget(logs_btn)
            layout.addLayout(row)
            self.refresh_doctor()
            return page

        def refresh_doctor(self) -> None:
            self.doctor_list.clear()
            if self.doctor_provider is None:
                self.doctor_list.addItem("Doctor checks unavailable in this context.")
                return
            try:
                rows = self.doctor_provider()
            except Exception as exc:
                self.doctor_list.addItem(f"Doctor failed: {exc}")
                return
            for row in rows:
                if isinstance(row, dict):
                    name, ok, detail = row.get("name", "?"), row.get("ok"), row.get("detail", "")
                else:
                    name, ok, detail = row[0], row[1], row[2] if len(row) > 2 else ""
                mark = "✓" if ok else "✗"
                self.doctor_list.addItem(f"{mark} {name}" + (f" — {detail}" if detail else ""))

        def _save(self) -> None:
            s = self.settings
            for editor in (self.provider_editor, self.decider_editor, self.stt_editor):
                if editor.key_edit.text().strip():
                    editor.save_key()
            s.provider_spec = self.provider_editor.spec
            s.decider_spec = self.decider_editor.spec
            s.stt_spec = self.stt_editor.spec
            s.stt_language = self.language_edit.text().strip()
            s.mode = self.mode_combo.currentData() or "dry-run"
            if s.mode == "drive" and not self.drive_check.isChecked():
                s.mode = "dry-run"
            s.show_orb = self.show_orb_check.isChecked()
            s.orb_auto_hide = self.orb_auto_hide_check.isChecked()
            s.follow_cursor = self.follow_check.isChecked()
            s.launch_at_login = self.launch_check.isChecked()
            s.speak_replies = self.speak_check.isChecked()
            s.confirmations = self.confirm_check.isChecked()
            s.drive_consent = self.drive_check.isChecked()
            s.hotkey = self.hotkey_edit.text().strip() or "ctrl+space"
            # Copy back onto the caller's object so references stay valid.
            for name, value in vars(s).items():
                setattr(self.original, name, value)
            if self.on_save is not None:
                self.on_save(self.original)
            self.settings_saved.emit(self.original)
            self.accept()

    # ----------------------------------------------------------------------
    # History + logs
    # ----------------------------------------------------------------------

    class HistoryDialog(QDialog):
        replay_requested = Signal(str)

        def __init__(self, history: HistoryStore, parent=None) -> None:
            super().__init__(parent)
            self.history = history
            self.setWindowTitle("Freefall — History")
            self.setStyleSheet(DARK_QSS)
            self.setMinimumSize(520, 440)
            root = QVBoxLayout(self)
            root.setContentsMargins(18, 16, 18, 16)
            self.search_edit = QLineEdit()
            self.search_edit.setPlaceholderText("Search past tasks…")
            self.search_edit.textChanged.connect(lambda _t: self.refresh())
            root.addWidget(self.search_edit)
            self.list_widget = QListWidget()
            self.list_widget.currentItemChanged.connect(self._show_detail)
            self.list_widget.itemDoubleClicked.connect(
                lambda item: self.replay_requested.emit(item.data(Qt.ItemDataRole.UserRole) or "")
            )
            root.addWidget(self.list_widget, 1)
            self.detail_label = QLabel("")
            self.detail_label.setWordWrap(True)
            self.detail_label.setObjectName("hint")
            root.addWidget(self.detail_label)
            row = QHBoxLayout()
            replay = QPushButton("Run again")
            replay.setObjectName("primary")
            replay.clicked.connect(self._replay_selected)
            row.addWidget(replay)
            clear = QPushButton("Clear history")
            clear.clicked.connect(self._clear)
            row.addWidget(clear)
            row.addStretch(1)
            close = QPushButton("Close")
            close.clicked.connect(self.accept)
            row.addWidget(close)
            root.addLayout(row)
            self.refresh()

        def refresh(self) -> None:
            query = self.search_edit.text().strip().lower()
            self.list_widget.clear()
            for entry in self.history.list(limit=200):
                if query and query not in entry.title.lower() and query not in entry.detail.lower():
                    continue
                when = time.strftime("%Y-%m-%d %H:%M", time.localtime(entry.ts)) if entry.ts else ""
                item = QListWidgetItem(f"{entry.title}  ·  {entry.status}  ·  {when}")
                item.setData(Qt.ItemDataRole.UserRole, entry.title)
                item.setData(Qt.ItemDataRole.UserRole + 1, entry)
                self.list_widget.addItem(item)
            if self.list_widget.count() == 0:
                item = QListWidgetItem("No tasks recorded yet.")
                item.setFlags(Qt.ItemFlag.NoItemFlags)
                self.list_widget.addItem(item)

        def _show_detail(self, current, _previous) -> None:
            entry = current.data(Qt.ItemDataRole.UserRole + 1) if current else None
            if entry is None:
                self.detail_label.setText("")
                return
            parts = [f"Status: {entry.status}"]
            if entry.mode:
                parts.append(f"Mode: {entry.mode}")
            if entry.detail:
                parts.append(entry.detail)
            self.detail_label.setText(" · ".join(parts))

        def _replay_selected(self) -> None:
            item = self.list_widget.currentItem()
            if item is not None:
                title = item.data(Qt.ItemDataRole.UserRole)
                if title:
                    self.replay_requested.emit(title)

        def _clear(self) -> None:
            answer = QMessageBox.question(
                self, "Clear history", "Delete all recorded task history on this computer?"
            )
            if answer == QMessageBox.StandardButton.Yes:
                self.history.clear()
                self.refresh()

    class LogsDialog(QDialog):
        def __init__(self, log_provider: Callable[[int], str], parent=None) -> None:
            super().__init__(parent)
            self.log_provider = log_provider
            self.setWindowTitle("Freefall — Brain logs")
            self.setStyleSheet(DARK_QSS)
            self.setMinimumSize(640, 440)
            root = QVBoxLayout(self)
            root.setContentsMargins(18, 16, 18, 16)
            self.text = QPlainTextEdit()
            self.text.setReadOnly(True)
            self.text.setStyleSheet("font-family:Consolas,monospace; font-size:12px;")
            root.addWidget(self.text, 1)
            row = QHBoxLayout()
            self.auto_check = QCheckBox("Auto-refresh")
            self.auto_check.setChecked(True)
            row.addWidget(self.auto_check)
            refresh = QPushButton("Refresh")
            refresh.clicked.connect(self.refresh)
            row.addWidget(refresh)
            copy_btn = QPushButton("Copy")
            copy_btn.clicked.connect(self._copy)
            row.addWidget(copy_btn)
            row.addStretch(1)
            close = QPushButton("Close")
            close.clicked.connect(self.accept)
            row.addWidget(close)
            root.addLayout(row)
            self._timer = QTimer(self)
            self._timer.setInterval(2000)
            self._timer.timeout.connect(lambda: self.auto_check.isChecked() and self.refresh())
            self._timer.start()
            self.refresh()

        def refresh(self) -> None:
            try:
                text = self.log_provider(300)
            except Exception as exc:
                text = f"Could not read brain log: {exc}"
            if isinstance(text, (list, tuple)):
                text = "\n".join(str(line) for line in text)
            scrollbar = self.text.verticalScrollBar()
            at_bottom = scrollbar.value() >= scrollbar.maximum() - 4
            self.text.setPlainText(text or "(brain log is empty — the brain may not be running)")
            if at_bottom:
                scrollbar.setValue(scrollbar.maximum())

        def _copy(self) -> None:
            from PySide6.QtWidgets import QApplication

            QApplication.clipboard().setText(self.text.toPlainText())

else:  # pragma: no cover
    MainWindow = ConfirmDialog = OnboardingDialog = SettingsDialog = None  # type: ignore
    HistoryDialog = LogsDialog = None  # type: ignore
