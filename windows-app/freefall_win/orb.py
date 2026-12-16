"""Companion orb: a frameless, always-on-top, mostly click-through overlay.

The state logic (:class:`OrbStateMachine`) is pure Python and testable
without a GUI.  :class:`OrbWidget` is only defined when PySide6 imports.
"""

from __future__ import annotations

import math
import time
from typing import Callable, Optional

STATES = (
    "idle",
    "listening",
    "thinking",
    "working",
    "waiting",
    "paused",
    "error",
    "done",
)

STATE_LABELS = {
    "idle": "Ready",
    "listening": "Listening",
    "thinking": "Thinking",
    "working": "Working",
    "waiting": "Waiting for you",
    "paused": "Paused",
    "error": "Something went wrong",
    "done": "Done",
}

# Hex colours, shared by the orb paint, the tray icon and tests.
STATE_COLORS = {
    "idle": "#8b93a7",
    "listening": "#38bdf8",
    "thinking": "#a78bfa",
    "working": "#fb923c",
    "waiting": "#facc15",
    "paused": "#94a3b8",
    "error": "#f87171",
    "done": "#4ade80",
}

# Seconds before a terminal state falls back to idle on its own.
AUTO_IDLE_AFTER = {"done": 4.0, "error": 8.0}

# Legal transitions.  ``idle``/``error``/``paused`` are reachable from
# anywhere (stop / failure / user takeover can happen at any moment).
_TRANSITIONS = {
    "idle": {"listening", "thinking", "working", "waiting"},
    "listening": {"thinking", "working", "done", "waiting"},
    "thinking": {"working", "waiting", "done", "listening"},
    "working": {"waiting", "done", "thinking", "listening"},
    "waiting": {"working", "thinking", "done", "listening"},
    "paused": {"listening", "thinking", "working", "waiting"},
    "error": {"listening", "thinking", "working"},
    "done": {"listening", "thinking", "working"},
}
_ALWAYS = {"idle", "error", "paused"}


class OrbStateMachine:
    """Pure orb state logic: transitions plus auto-idle after done/error."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self.state = "idle"
        self.detail = ""
        self.since = clock()
        self.history: list[tuple[str, str]] = [("idle", "")]

    def can(self, to: str) -> bool:
        if to not in STATES:
            return False
        return to == self.state or to in _ALWAYS or to in _TRANSITIONS[self.state]

    def transition(self, to: str, detail: str = "", *, force: bool = False) -> bool:
        """Move to ``to``.  Returns False (and changes nothing) if illegal."""
        if to not in STATES:
            raise ValueError(f"unknown orb state {to!r}; expected one of {STATES}")
        if not force and not self.can(to):
            return False
        self.state = to
        self.detail = detail or ""
        self.since = self._clock()
        self.history.append((to, self.detail))
        if len(self.history) > 100:
            del self.history[:-100]
        return True

    def tick(self, now: Optional[float] = None) -> bool:
        """Apply auto-idle.  Returns True if the state changed."""
        limit = AUTO_IDLE_AFTER.get(self.state)
        if limit is None:
            return False
        now = self._clock() if now is None else now
        if now - self.since >= limit:
            return self.transition("idle", "")
        return False

    @property
    def busy(self) -> bool:
        return self.state in ("listening", "thinking", "working", "waiting")

    @property
    def label(self) -> str:
        return self.detail or STATE_LABELS[self.state]

    @property
    def color(self) -> str:
        return STATE_COLORS[self.state]


try:  # pragma: no cover - exercised when PySide6 is present
    from PySide6.QtCore import QEasingCurve, QPropertyAnimation, Qt, QTimer, Signal
    from PySide6.QtGui import QColor, QCursor, QPainter, QPainterPath, QRadialGradient
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QLabel, QMenu, QPushButton, QWidget

    _QT = True
except Exception:  # pragma: no cover
    _QT = False


if _QT:

    class OrbWidget(QWidget):
        """Teardrop orb with a label pill, Stop button and speech bubble.

        The window is click-through (``WA_TransparentForMouseEvents``)
        except while the cursor is over the pill/Stop button, when mouse
        events are re-enabled so Stop stays clickable.  A short poll timer
        watches the global cursor position to flip that attribute, which
        is the reliable way to do "click-through except these controls"
        in a single top-level Qt window.
        """

        stop_requested = Signal()
        clicked = Signal()
        hide_requested = Signal()
        quit_requested = Signal()

        ORB = 56          # orb body diameter, px
        PAD = 26          # room for listening rings
        PILL_H = 30

        def __init__(self, parent=None) -> None:
            super().__init__(parent)
            self.machine = OrbStateMachine()
            self._auto_hide = True
            self._idle_hide_s = 6.0
            self._user_hidden = False
            self._last_activity = time.monotonic()
            self._level = 0.0
            self._phase = 0.0
            self._anim: Optional[QPropertyAnimation] = None

            self.setWindowFlags(
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.Tool
            )
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.setFixedSize(self.ORB + 2 * self.PAD, self.ORB + 2 * self.PAD + self.PILL_H + 8)

            self._bubble = QLabel(self)
            self._bubble.setWordWrap(True)
            self._bubble.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._bubble.setStyleSheet(
                "QLabel{background:rgba(24,26,34,235);color:#f2f4f8;"
                "border:1px solid rgba(255,255,255,40);border-radius:12px;"
                "padding:8px 10px;font-size:13px;}"
            )
            self._bubble.hide()
            self._bubble_timer = QTimer(self)
            self._bubble_timer.setSingleShot(True)
            self._bubble_timer.timeout.connect(self.clear_speech)

            self._pill = QLabel(self)
            self._pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._pill.setStyleSheet(
                "QLabel{background:rgba(24,26,34,220);color:#e8ebf2;"
                "border:1px solid rgba(255,255,255,36);border-radius:14px;"
                "padding:2px 10px;font-size:12px;font-weight:600;}"
            )

            self._stop = QPushButton("Stop", self)
            self._stop.setCursor(Qt.CursorShape.PointingHandCursor)
            self._stop.setStyleSheet(
                "QPushButton{background:#b91c1c;color:white;border:none;"
                "border-radius:14px;padding:4px 14px;font-size:12px;font-weight:700;}"
                "QPushButton:hover{background:#dc2626;}"
            )
            self._stop.clicked.connect(self.stop_requested.emit)
            self._stop.hide()

            self._close = QPushButton("×", self)
            self._close.setToolTip("Hide companion orb")
            self._close.setCursor(Qt.CursorShape.PointingHandCursor)
            self._close.setFixedSize(24, 24)
            self._close.setStyleSheet(
                "QPushButton{background:rgba(24,26,34,220);color:#e8ebf2;"
                "border:1px solid rgba(255,255,255,50);border-radius:12px;"
                "font-size:15px;font-weight:700;padding:0;}"
                "QPushButton:hover{background:#b91c1c;color:white;}"
            )
            self._close.clicked.connect(self.hide_requested.emit)

            self._tick = QTimer(self)
            self._tick.setInterval(50)
            self._tick.timeout.connect(self._on_tick)
            self._tick.start()
            self._layout_children()
            self.set_state("idle")

        # -- public API -------------------------------------------------
        @property
        def state(self) -> str:
            return self.machine.state

        def set_auto_hide(self, enabled: bool, idle_hide_s: float = 6.0) -> None:
            self._auto_hide = bool(enabled)
            self._idle_hide_s = min(120.0, max(2.0, float(idle_hide_s or 6.0)))
            self._last_activity = time.monotonic()

        def show_companion(self) -> None:
            self._user_hidden = False
            self._last_activity = time.monotonic()
            self.show()
            self.raise_()

        def hide_companion(self, *, user: bool = False) -> None:
            if user:
                self._user_hidden = True
            self.hide()

        @property
        def user_hidden(self) -> bool:
            return self._user_hidden

        def set_state(self, state: str, detail: str = "") -> None:
            # The widget must never refuse a state the app asks for; the
            # machine's legality rules are for logic/tests, so force here
            # but still record through the machine.
            self.machine.transition(state, detail, force=True)
            if state != "idle":
                self._last_activity = time.monotonic()
                if not self._user_hidden:
                    self.show()
            self._pill.setText(self.machine.label)
            self._pill.adjustSize()
            self._stop.setVisible(self.machine.busy)
            self._layout_children()
            self.update()

        def set_level(self, level: float) -> None:
            """Voice level 0..1, drawn as rings while listening."""
            self._level = max(0.0, min(1.0, float(level)))
            if self.machine.state == "listening":
                self.update()

        def say(self, text: str, timeout_ms: int = 8000) -> None:
            text = (text or "").strip()
            if not text:
                self.clear_speech()
                return
            self._bubble.setText(text[:400])
            self._bubble.setFixedWidth(260)
            self._bubble.adjustSize()
            self._bubble.show()
            self._layout_children()
            if timeout_ms > 0:
                self._bubble_timer.start(timeout_ms)

        def clear_speech(self) -> None:
            self._bubble_timer.stop()
            self._bubble.hide()
            self._layout_children()

        def fly_to(self, x: int, y: int, duration_ms: int = 450) -> None:
            """Animate the orb so its centre lands on (x, y) screen px."""
            target_x = int(x - self.width() / 2)
            target_y = int(y - (self.PAD + self.ORB / 2))
            if self._anim is not None:
                self._anim.stop()
            anim = QPropertyAnimation(self, b"pos", self)
            anim.setDuration(max(0, duration_ms))
            anim.setStartValue(self.pos())
            anim.setEndValue(self.pos().__class__(target_x, target_y))
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._anim = anim
            anim.start()

        # -- internals --------------------------------------------------
        def _layout_children(self) -> None:
            bubble_h = self._bubble.height() + 8 if self._bubble.isVisible() else 0
            width = max(self.ORB + 2 * self.PAD, self._bubble.width() if bubble_h else 0)
            height = bubble_h + self.ORB + 2 * self.PAD + self.PILL_H + 8
            if (width, height) != (self.width(), self.height()):
                # Keep the orb body where it was on screen while resizing.
                old_cx = self.x() + self.width() / 2
                old_top = self.y()
                self.setFixedSize(width, height)
                self.move(int(old_cx - width / 2), old_top)
            if bubble_h:
                self._bubble.move((width - self._bubble.width()) // 2, 0)
            self._orb_top = bubble_h + self.PAD
            pill_y = bubble_h + 2 * self.PAD + self.ORB + 4
            self._pill.adjustSize()
            self._stop.adjustSize()
            if self._stop.isVisible():
                total = self._pill.width() + 6 + self._stop.width() + 6 + self._close.width()
                x = (width - total) // 2
                self._pill.move(x, pill_y)
                self._stop.move(x + self._pill.width() + 6, pill_y)
                self._close.move(x + self._pill.width() + 6 + self._stop.width() + 6, pill_y + 1)
            else:
                total = self._pill.width() + 6 + self._close.width()
                x = (width - total) // 2
                self._pill.move(x, pill_y)
                self._close.move(x + self._pill.width() + 6, pill_y + 1)

        def _on_tick(self) -> None:
            self._phase += 0.12
            if self.machine.tick():
                self.set_state(self.machine.state)
            if (
                self._auto_hide
                and self.isVisible()
                and self.machine.state == "idle"
                and time.monotonic() - self._last_activity >= self._idle_hide_s
            ):
                self.hide()
            if self.machine.state in ("listening", "thinking", "working"):
                self.update()
            self._update_click_through()

        def _update_click_through(self) -> None:
            if not self.isVisible():
                return
            local = self.mapFromGlobal(QCursor.pos())
            over_pill = self._pill.geometry().contains(local)
            over_stop = self._stop.isVisible() and self._stop.geometry().contains(local)
            over_close = self._close.geometry().contains(local)
            cx = self.width() / 2.0
            cy = self._orb_top + self.ORB / 2.0
            over_orb = (local.x() - cx) ** 2 + (local.y() - cy) ** 2 <= (self.ORB / 2.0 + 4) ** 2
            interactive = over_pill or over_stop or over_close or over_orb
            if self.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents) == interactive:
                self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not interactive)

        def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt name)
            if event.button() == Qt.MouseButton.LeftButton:
                self.clicked.emit()
            super().mousePressEvent(event)

        def contextMenuEvent(self, event) -> None:  # noqa: N802 (Qt name)
            menu = QMenu(self)
            hide_action = QAction("Hide companion orb", self)
            hide_action.triggered.connect(self.hide_requested.emit)
            menu.addAction(hide_action)
            open_action = QAction("Open Freefall", self)
            open_action.triggered.connect(self.clicked.emit)
            menu.addAction(open_action)
            menu.addSeparator()
            quit_action = QAction("Quit Freefall", self)
            quit_action.triggered.connect(self.quit_requested.emit)
            menu.addAction(quit_action)
            menu.exec(event.globalPos())

        def paintEvent(self, _event) -> None:  # noqa: N802 (Qt name)
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            cx = self.width() / 2.0
            cy = self._orb_top + self.ORB / 2.0
            r = self.ORB / 2.0
            color = QColor(STATE_COLORS[self.machine.state])

            if self.machine.state == "listening":
                for i in range(3):
                    frac = ((self._phase * 0.35) + i / 3.0) % 1.0
                    ring_r = r + 3 + frac * (self.PAD - 4) * (0.35 + 0.65 * self._level)
                    alpha = int(150 * (1.0 - frac) * (0.3 + 0.7 * self._level))
                    pen_color = QColor(color)
                    pen_color.setAlpha(alpha)
                    painter.setPen(pen_color)
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawEllipse(
                        int(cx - ring_r), int(cy - ring_r), int(2 * ring_r), int(2 * ring_r)
                    )

            pulse = 1.0
            if self.machine.state in ("thinking", "working"):
                pulse = 1.0 + 0.045 * math.sin(self._phase * 2.2)
            rr = r * pulse

            # Teardrop: circle body with a soft point at the top.
            path = QPainterPath()
            path.moveTo(cx, cy - rr * 1.22)
            path.cubicTo(cx + rr * 0.55, cy - rr * 0.72, cx + rr, cy - rr * 0.25, cx + rr, cy + rr * 0.18)
            path.cubicTo(cx + rr, cy + rr * 0.78, cx + rr * 0.55, cy + rr, cx, cy + rr)
            path.cubicTo(cx - rr * 0.55, cy + rr, cx - rr, cy + rr * 0.78, cx - rr, cy + rr * 0.18)
            path.cubicTo(cx - rr, cy - rr * 0.25, cx - rr * 0.55, cy - rr * 0.72, cx, cy - rr * 1.22)
            path.closeSubpath()

            gradient = QRadialGradient(cx - rr * 0.35, cy - rr * 0.45, rr * 1.9)
            light = color.lighter(145)
            gradient.setColorAt(0.0, light)
            gradient.setColorAt(0.55, color)
            gradient.setColorAt(1.0, color.darker(135))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(gradient)
            painter.drawPath(path)

            # Highlight + simple face (two eyes; a smile when done).
            painter.setBrush(QColor(255, 255, 255, 90))
            painter.drawEllipse(int(cx - rr * 0.52), int(cy - rr * 0.62), int(rr * 0.42), int(rr * 0.26))
            painter.setBrush(QColor(20, 22, 30, 220))
            eye_y = cy - rr * 0.05
            if self.machine.state == "paused":
                for dx in (-0.34, 0.34):
                    painter.drawRoundedRect(
                        int(cx + dx * rr - rr * 0.13), int(eye_y), int(rr * 0.26), max(2, int(rr * 0.07)), 2, 2
                    )
            else:
                for dx in (-0.34, 0.34):
                    painter.drawEllipse(
                        int(cx + dx * rr - rr * 0.09), int(eye_y - rr * 0.13), int(rr * 0.18), int(rr * 0.26)
                    )
            if self.machine.state in ("done", "listening"):
                pen = painter.pen()
                pen.setColor(QColor(20, 22, 30, 220))
                pen.setWidth(max(2, int(rr * 0.08)))
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawArc(
                    int(cx - rr * 0.34), int(cy + rr * 0.08), int(rr * 0.68), int(rr * 0.5), 200 * 16, 140 * 16
                )
            painter.end()

else:  # pragma: no cover
    OrbWidget = None  # type: ignore[assignment]
