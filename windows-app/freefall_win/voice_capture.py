"""Microphone capture: 24 kHz mono PCM16 chunks for the brain.

Uses ``sounddevice`` (PortAudio) when available.  The conversion helpers
are pure Python and testable without audio hardware or numpy.
"""

from __future__ import annotations

import array
import math
import struct
from typing import Callable, Iterable, Optional, Sequence, Union

TARGET_RATE = 24000

FloatSamples = Union[bytes, bytearray, array.array, Sequence[float], Iterable[float]]


def _as_float_list(data: FloatSamples) -> list[float]:
    if isinstance(data, (bytes, bytearray)):
        raw = bytes(data)
        usable = len(raw) - (len(raw) % 4)
        if usable <= 0:
            return []
        return list(struct.unpack(f"<{usable // 4}f", raw[:usable]))
    if isinstance(data, array.array):
        if data.typecode == "f":
            return list(data)
        return [float(v) for v in data]
    # numpy arrays and friends: prefer tolist() without importing numpy.
    tolist = getattr(data, "tolist", None)
    if callable(tolist):
        flat: list[float] = []

        def walk(value) -> None:
            if isinstance(value, (list, tuple)):
                for item in value:
                    walk(item)
            else:
                flat.append(float(value))

        walk(tolist())
        return flat
    return [float(v) for v in data]  # type: ignore[union-attr]


def float32_to_pcm16(data: FloatSamples) -> bytes:
    """Convert float samples in [-1, 1] to little-endian PCM16 bytes.

    Accepts raw float32 bytes, an ``array('f')``, any sequence of floats,
    or a numpy-like array (flattened, so ``(n, 1)`` channel data works).
    Values outside [-1, 1] are clipped; NaN becomes silence.
    """
    out = array.array("h")
    for sample in _as_float_list(data):
        if math.isnan(sample):
            sample = 0.0
        sample = max(-1.0, min(1.0, sample))
        # Symmetric full scale: -1.0 -> -32768, +1.0 -> +32767.
        out.append(int(round(sample * 32767)) if sample >= 0 else int(round(sample * 32768)))
    if struct.pack("=h", 1) != struct.pack("<h", 1):  # big-endian host
        out.byteswap()
    return out.tobytes()


def resample_linear(samples: Sequence[float], src_rate: int, dst_rate: int) -> list[float]:
    """Resample mono float samples by linear interpolation."""
    if src_rate <= 0 or dst_rate <= 0:
        raise ValueError("sample rates must be positive")
    if not samples or src_rate == dst_rate:
        return list(samples)
    out_len = max(1, int(round(len(samples) * dst_rate / src_rate)))
    step = (len(samples) - 1) / max(1, out_len - 1) if out_len > 1 else 0.0
    out: list[float] = []
    for i in range(out_len):
        pos = i * step
        lo = int(math.floor(pos))
        hi = min(lo + 1, len(samples) - 1)
        frac = pos - lo
        out.append(samples[lo] * (1.0 - frac) + samples[hi] * frac)
    return out


def pcm16_level(pcm: bytes) -> float:
    """RMS level of PCM16 bytes as 0..1 (for orb rings / mic test)."""
    if len(pcm) < 2:
        return 0.0
    count = len(pcm) // 2
    values = struct.unpack(f"<{count}h", pcm[: count * 2])
    rms = math.sqrt(sum(v * v for v in values) / count) / 32768.0
    return max(0.0, min(1.0, rms * 2.5))  # speech RMS is small; scale up


class MicCapture:
    """Hold-to-talk microphone capture.

    ``on_chunk(pcm16_bytes)`` is called from the audio thread with
    24 kHz mono PCM16.  ``on_level(0..1)`` (optional) fires per chunk.
    """

    def __init__(
        self,
        on_chunk: Callable[[bytes], None],
        on_level: Optional[Callable[[float], None]] = None,
        *,
        sample_rate: int = TARGET_RATE,
        block_ms: int = 40,
        device=None,
    ) -> None:
        self.on_chunk = on_chunk
        self.on_level = on_level
        self.sample_rate = int(sample_rate)
        self.block_ms = int(block_ms)
        self.device = device
        self.last_error: Optional[str] = None
        self._stream = None
        self._device_rate = self.sample_rate
        try:
            import sounddevice  # noqa: F401

            self.available = True
        except Exception as exc:  # ImportError or PortAudio load failure
            self.available = False
            self.last_error = f"sounddevice unavailable: {exc}"

    @property
    def running(self) -> bool:
        return self._stream is not None

    def start(self) -> bool:
        if self._stream is not None:
            return True
        if not self.available:
            return False
        import sounddevice as sd

        blocksize = max(256, int(self.sample_rate * self.block_ms / 1000))
        # Prefer opening straight at 24 kHz; many Windows devices refuse
        # and only offer 44.1/48 kHz, so fall back and resample.
        attempts = [self.sample_rate]
        try:
            info = sd.query_devices(self.device, "input")
            default_rate = int(info.get("default_samplerate") or 0)
            if default_rate and default_rate not in attempts:
                attempts.append(default_rate)
        except Exception as exc:
            self.last_error = f"no input device: {exc}"
            return False
        last_exc: Optional[Exception] = None
        for rate in attempts:
            try:
                stream = sd.InputStream(
                    samplerate=rate,
                    blocksize=max(256, int(rate * self.block_ms / 1000)),
                    device=self.device,
                    channels=1,
                    dtype="float32",
                    callback=self._callback,
                )
                stream.start()
            except Exception as exc:
                last_exc = exc
                continue
            self._stream = stream
            self._device_rate = rate
            self.last_error = None
            return True
        self.last_error = f"could not open microphone: {last_exc}"
        return False

    def stop(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass

    def _callback(self, indata, _frames, _time_info, status) -> None:
        if status:
            self.last_error = str(status)
        try:
            samples = _as_float_list(indata)
            if self._device_rate != self.sample_rate:
                samples = resample_linear(samples, self._device_rate, self.sample_rate)
            pcm = float32_to_pcm16(samples)
        except Exception as exc:  # never raise into PortAudio's thread
            self.last_error = f"audio conversion failed: {exc}"
            return
        if self.on_level is not None:
            try:
                self.on_level(pcm16_level(pcm))
            except Exception:
                pass
        try:
            self.on_chunk(pcm)
        except Exception as exc:
            self.last_error = f"chunk handler failed: {exc}"
