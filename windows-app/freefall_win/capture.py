"""Screen capture for the Freefall Windows shell (mss + Pillow).

``ScreenCapture.grab()`` returns ``(jpeg_bytes, width, height, display)``
where width/height are the JPEG's pixels (long edge capped at
``max_edge``, matching the brain's frame space) and ``display`` is the
protocol Display dict ``{id, width_pt, height_pt, scale, origin}``.

Geometry is physical pixels with ``scale == 1`` (see
freefall.types.DisplayGeometry: "physical pixels on Windows (scale 1)"),
so frame pixels map straight onto the virtual-screen coordinates
SendInput uses. The process must be DPI-aware for that to hold at
non-100% scaling; the shell calls the brain's ``ensure_dpi_aware``.

v1 captures the primary monitor only and advertises only that display.
On any failure ``grab()`` returns None and sets ``last_error``; it never
raises into the frame pump. ``FakeCapture`` serves tests and harnesses.
"""

from __future__ import annotations

import io
import threading


def make_jpeg(width: int, height: int, color=(32, 32, 32), quality: int = 70) -> bytes:
    """A solid-colour JPEG (fake frames that still decode in the brain)."""
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (int(width), int(height)), color).save(buf, "JPEG", quality=quality)
    return buf.getvalue()


class FakeCapture:
    """Deterministic capture source: same frame every grab (mutable)."""

    def __init__(self, jpeg=None, width=1280, height=720, display=None):
        self.width = int(width)
        self.height = int(height)
        self.jpeg = jpeg if jpeg is not None else make_jpeg(self.width, self.height)
        self.display = display or {
            "id": 1,
            "width_pt": float(self.width),
            "height_pt": float(self.height),
            "scale": 1.0,
            "origin": [0, 0],
        }
        self.last_error = None
        self.grabs = 0

    def grab(self):
        self.grabs += 1
        return self.jpeg, self.width, self.height, dict(self.display)

    __call__ = grab

    def displays(self):
        return [dict(self.display)]


class ScreenCapture:
    """Primary-monitor capture via mss, downscaled JPEG via Pillow."""

    def __init__(self, max_edge=1280, quality=70):
        self.max_edge = int(max_edge)
        self.quality = int(quality)
        self.last_error: str | None = None
        self._mss = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------- internals
    def _ensure_mss(self):
        if self._mss is None:
            import mss

            self._mss = mss.MSS() if hasattr(mss, "MSS") else mss.mss()
        return self._mss

    def _reset(self):
        if self._mss is not None:
            try:
                self._mss.close()
            except Exception:
                pass
            self._mss = None

    @staticmethod
    def _display_dict(monitor) -> dict:
        return {
            "id": 1,
            "width_pt": float(monitor["width"]),
            "height_pt": float(monitor["height"]),
            "scale": 1.0,
            "origin": [int(monitor["left"]), int(monitor["top"])],
        }

    # ---------------------------------------------------------------- public
    def displays(self):
        """[primary display dict] for session.create; a sane default on
        failure so the session can still start and frames can follow."""
        with self._lock:
            try:
                sct = self._ensure_mss()
                # monitors[0] is the combined virtual screen; [1] is primary.
                return [self._display_dict(sct.monitors[1])]
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                self._reset()
                return [{
                    "id": 1, "width_pt": 1920.0, "height_pt": 1080.0,
                    "scale": 1.0, "origin": [0, 0],
                }]

    def grab(self):
        """(jpeg, width, height, display) or None (see ``last_error``)."""
        with self._lock:
            try:
                from PIL import Image

                sct = self._ensure_mss()
                monitor = sct.monitors[1]
                shot = sct.grab(monitor)
                # mss gives BGRA; Pillow wants the raw mode named.
                img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
                if max(img.size) > self.max_edge:
                    img.thumbnail((self.max_edge, self.max_edge), Image.LANCZOS)
                buf = io.BytesIO()
                img.save(buf, "JPEG", quality=self.quality)
                self.last_error = None
                return buf.getvalue(), img.width, img.height, self._display_dict(monitor)
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                self._reset()  # next grab rebuilds (display change, lock, ...)
                return None

    __call__ = grab

    def close(self):
        with self._lock:
            self._reset()
