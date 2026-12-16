"""Spoken replies: Windows SAPI first, Qt TextToSpeech second, else silent.

``Speaker.speak()`` never blocks the caller.  SAPI utterances run on a
dedicated worker thread (COM objects must live on one thread); the Qt
backend is driven directly because ``QTextToSpeech`` belongs to the GUI
thread.
"""

from __future__ import annotations

import queue
import threading
from typing import Optional


def _sapi_importable() -> bool:
    try:
        import win32com.client  # noqa: F401

        return True
    except Exception:
        return False


def _qt_tts_importable() -> bool:
    try:
        from PySide6.QtTextToSpeech import QTextToSpeech  # noqa: F401

        return True
    except Exception:
        return False


class Speaker:
    """Queue text for speech.  ``available`` is False when no backend."""

    def __init__(self, rate: float = 0.0, volume: float = 1.0) -> None:
        """rate: -1..1 (Qt scale; mapped to SAPI -10..10), volume 0..1."""
        self.rate = max(-1.0, min(1.0, float(rate)))
        self.volume = max(0.0, min(1.0, float(volume)))
        self.last_error: Optional[str] = None
        if _sapi_importable():
            self.backend = "sapi"
        elif _qt_tts_importable():
            self.backend = "qt"
        else:
            self.backend = None
        self.available = self.backend is not None
        if not self.available:
            self.last_error = "no speech backend (install pywin32 or PySide6 QtTextToSpeech)"
        self._queue: "queue.Queue[Optional[str]]" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._voice = None          # SAPI voice, owned by the worker thread
        self._qt_engine = None      # QTextToSpeech, owned by the GUI thread
        self._lock = threading.Lock()

    # -- public API -----------------------------------------------------
    def speak(self, text: str) -> bool:
        text = (text or "").strip()
        if not text or not self.available:
            return False
        if self.backend == "qt":
            return self._speak_qt(text)
        self._ensure_worker()
        self._queue.put(text)
        return True

    def stop(self) -> None:
        """Drop queued utterances and interrupt the current one."""
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        if self.backend == "qt" and self._qt_engine is not None:
            try:
                self._qt_engine.stop()
            except Exception:
                pass
        try:
            import sounddevice as sd

            sd.stop()
        except Exception:
            pass
        voice = self._voice
        if voice is not None:
            try:
                # SVSFPurgeBeforeSpeak | SVSFlagsAsync: cut current speech.
                voice.Speak("", 3)
            except Exception:
                pass

    def play_pcm(self, pcm: bytes, sample_rate: int = 24000) -> bool:
        """Play raw PCM16 mono (Live voice-out) via sounddevice if present."""
        if not pcm:
            return False
        try:
            import sounddevice as sd
        except Exception as exc:
            self.last_error = f"voice playback unavailable: {exc}"
            return False

        def _play() -> None:
            try:
                import array as _array

                samples = _array.array("h")
                samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
                sd.play(samples, samplerate=sample_rate, blocking=True)
            except Exception as exc:
                self.last_error = f"voice playback failed: {exc}"

        threading.Thread(target=_play, name="freefall-voice-out", daemon=True).start()
        return True

    def shutdown(self) -> None:
        self.stop()
        if self._thread is not None and self._thread.is_alive():
            self._queue.put(None)
            self._thread.join(timeout=2.0)
        self._thread = None

    # -- SAPI worker ------------------------------------------------------
    def _ensure_worker(self) -> None:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._worker, name="freefall-tts", daemon=True
                )
                self._thread.start()

    def _worker(self) -> None:
        try:
            import pythoncom
            import win32com.client

            pythoncom.CoInitialize()
        except Exception as exc:
            self.last_error = f"SAPI unavailable: {exc}"
            self.available = False
            return
        try:
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            voice.Rate = int(round(self.rate * 10))
            voice.Volume = int(round(self.volume * 100))
            self._voice = voice
            while True:
                text = self._queue.get()
                if text is None:
                    break
                try:
                    voice.Speak(text)  # synchronous: queue stays ordered
                except Exception as exc:
                    self.last_error = f"SAPI speak failed: {exc}"
        except Exception as exc:
            self.last_error = f"SAPI unavailable: {exc}"
            self.available = False
        finally:
            self._voice = None
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass

    # -- Qt backend -------------------------------------------------------
    def _speak_qt(self, text: str) -> bool:
        try:
            if self._qt_engine is None:
                from PySide6.QtTextToSpeech import QTextToSpeech

                self._qt_engine = QTextToSpeech()
                self._qt_engine.setRate(self.rate)
                self._qt_engine.setVolume(self.volume)
            self._qt_engine.say(text)
            return True
        except Exception as exc:
            self.last_error = f"Qt text-to-speech failed: {exc}"
            self.available = False
            return False
