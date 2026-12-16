"""WebSocket client for the Freefall brain protocol v1.

One WebSocket per session to ``ws://127.0.0.1:8765/v1/session``
(protocol/freefall-protocol.v1.json). Text frames are JSON envelopes
``{type, id, session, ts, data}``; binary frames are media with a
13-byte big-endian header ``>BdI`` (kind, ts, seq): 1 = screen JPEG,
2 = mic PCM16 24 kHz mono in, 3 = voice PCM16 out.

The client proves it started the brain (owner token HMAC, token itself
never sent) and verifies the brain's proof in ``session.created``
before sending frames, audio or text -- anything else listening on the
port gets nothing. No Origin header is sent.

Threading: everything runs on one asyncio loop. ``on_event`` (a callable
taking the event dict, or a dict of type -> callable with optional
``"*"``) is invoked on that loop thread; a Qt shell must marshal to its
UI thread itself (queued signal). Executor calls run in a worker thread
so a long ``wait``/post never blocks stop/confirm traffic.

Events forwarded to ``on_event``: session.created, computer.commands
(before execution, so the orb can fly to the target),
computer.safety.started/finished, confirm.request, ink.draw, say,
task.updated, computer.label.updated, clock.report, error, live.*,
and binary voice as ``{"type": "voice.out", "data": {"pcm": bytes,
"ts": ..., "seq": ...}}``. Reply to confirm.request via :meth:`confirm`.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import secrets
import struct
import time
import uuid

HEADER = struct.Struct(">BdI")
KIND_SCREEN = 1
KIND_AUDIO_IN = 2
KIND_VOICE_OUT = 3

OWNER_APP_LABEL = "freefall owner app\n"
OWNER_BRAIN_LABEL = "freefall owner brain\n"

DEFAULT_URL = "ws://127.0.0.1:8765/v1/session"
# What this client actually implements. No ax.* (no UIA table) and no
# draw (no overlay drawing layer yet): the brain then sends only point
# and the v1 show lines, which the executor acks as overlay/no-input.
CAPABILITIES = ["live", "voice.out"]
_UNIMPLEMENTED_CAPABILITIES = {"ax.query", "ax.elements", "draw", "draw.visible"}

MODES = ("dry-run", "background", "drive", "guide")


# ---------------------------------------------------------------- pure helpers


def media_frame(kind: int, ts: float, seq: int, payload: bytes) -> bytes:
    """One binary media frame: 13-byte ``>BdI`` header + payload."""
    return HEADER.pack(int(kind), float(ts), int(seq) & 0xFFFFFFFF) + bytes(payload)


def parse_media_frame(data: bytes):
    """(kind, ts, seq, payload). Raises ValueError on a short frame."""
    if len(data) < HEADER.size:
        raise ValueError(f"media frame too short: {len(data)} bytes")
    kind, ts, seq = HEADER.unpack_from(data)
    return kind, ts, seq, bytes(data[HEADER.size:])


def make_nonce() -> str:
    """Fresh owner-proof nonce (64 alphanumerics; protocol allows 32-128)."""
    return secrets.token_hex(32)


def make_owner_token() -> str:
    """Fresh owner token for a brain this app starts (32 random bytes hex,
    same shape as the macOS app's). Memory only: never logged or saved."""
    return secrets.token_hex(32)


def owner_proof(token: str, nonce: str, label) -> str:
    """hex HMAC-SHA256(token, label + nonce).

    ``label`` is "app" or "brain" (expanded to the protocol role labels
    ``freefall owner app\\n`` / ``freefall owner brain\\n``), or a full
    label string/bytes used as-is.
    """
    if isinstance(label, bytes):
        role = label
    elif label == "app":
        role = OWNER_APP_LABEL.encode()
    elif label == "brain":
        role = OWNER_BRAIN_LABEL.encode()
    else:
        role = str(label).encode()
    return hmac.new(token.encode(), role + nonce.encode(), hashlib.sha256).hexdigest()


def proofs_match(a, b) -> bool:
    return isinstance(a, str) and isinstance(b, str) and hmac.compare_digest(a, b)


# --------------------------------------------------------------------- client


class BrainClient:
    """One session with the brain.

    ``session_data`` is merged over safe defaults; recognised keys are
    the protocol SessionCreate fields (mode, modes, displays,
    capabilities, confirmations, drive_consent, capture, client,
    input_backend, target_app, app_notes). platform is forced to
    "windows", capture defaults to "screen", capabilities are forced to
    what this client implements (live, voice.out), and modes defaults
    to ["dry-run", mode] like the macOS app -- switching mode means a
    new session unless the caller passes a wider ``modes`` list.

    ``executor`` needs ``execute_line(line, mode, frame_w, frame_h,
    display) -> (ok, error, observed)`` and optionally ``release_all()
    -> list[str]``. ``capture_source`` is a callable returning
    ``(jpeg, width, height, display_dict)`` or None, or an object with
    ``grab()`` (ScreenCapture/FakeCapture); frames are change-gated at
    <= ``frame_fps`` with a heartbeat resend so the brain's frame ring
    stays fresh.
    """

    def __init__(self, url=DEFAULT_URL, owner_token=None, session_data=None,
                 on_event=None, executor=None, capture_source=None,
                 *, frame_fps=4.0, heartbeat_s=2.0, connect_timeout=10.0):
        self.url = url
        self.owner_token = owner_token
        self.session_data = dict(session_data or {})
        self.on_event = on_event
        self.executor = executor
        self.capture_source = capture_source
        self.frame_fps = float(frame_fps)
        self.heartbeat_s = float(heartbeat_s)
        self.connect_timeout = float(connect_timeout)

        self.mode = self.session_data.get("mode", "dry-run")
        self.session_id = None
        self.owner_verified = False
        self.connected = False
        self._ws = None
        self._t0 = time.monotonic()
        self._send_lock = asyncio.Lock()
        self._recv_task = None
        self._pump_task = None
        self._closing = False
        self._frame_seq = 0
        self._audio_seq = 0
        self._frames = {}  # seq -> (width, height, display)
        self._last_frame = None  # (width, height, display)
        self._pending_cmd_ids = set()
        self._capture_error_reported = False

    # ------------------------------------------------------------------ util
    def now(self) -> float:
        """Session clock seconds (envelope ts, media ts, ack ``at``)."""
        return time.monotonic() - self._t0

    def _emit(self, event: dict) -> None:
        handler = self.on_event
        if handler is None:
            return
        try:
            if isinstance(handler, dict):
                fn = handler.get(event.get("type")) or handler.get("*")
                result = fn(event) if fn else None
            else:
                result = handler(event)
            if asyncio.iscoroutine(result):
                asyncio.get_running_loop().create_task(result)
        except Exception:
            pass  # a UI callback must never kill the receive loop

    def _error_event(self, code: str, message: str) -> None:
        self._emit({"type": "error", "data": {"code": code, "message": message}})

    async def _send_json(self, type_: str, data: dict) -> None:
        if self._ws is None:
            raise ConnectionError("not connected to the brain")
        envelope = {
            "type": type_,
            "id": uuid.uuid4().hex[:16],
            "session": self.session_id,
            "ts": self.now(),
            "data": data,
        }
        async with self._send_lock:
            await self._ws.send(json.dumps(envelope))

    async def _send_binary(self, payload: bytes) -> None:
        if self._ws is None:
            raise ConnectionError("not connected to the brain")
        async with self._send_lock:
            await self._ws.send(payload)

    # --------------------------------------------------------------- connect
    def _build_session_create(self, nonce: str | None) -> dict:
        data = dict(self.session_data)
        mode = data.get("mode", "dry-run")
        if mode not in MODES:
            raise ValueError(f"unknown mode {mode!r}; use one of {MODES}")
        if mode == "drive" and not data.get("drive_consent"):
            raise ValueError("drive mode requires drive_consent=True (user consent)")
        self.mode = mode
        modes = data.get("modes") or (["dry-run"] if mode == "dry-run" else ["dry-run", mode])
        caps = [c for c in (data.get("capabilities") or CAPABILITIES)
                if c not in _UNIMPLEMENTED_CAPABILITIES]
        for cap in CAPABILITIES:
            if cap not in caps:
                caps.append(cap)
        displays = data.get("displays") or [{
            "id": 1, "width_pt": 1920.0, "height_pt": 1080.0,
            "scale": 1.0, "origin": [0, 0],
        }]
        create = {
            "client": data.get("client", "FreefallWindows/0.1"),
            "displays": displays,
            "modes": list(modes),
            "mode": mode,
            "input_backend": data.get(
                "input_backend", "sendinput" if mode == "drive" else "none"),
            "capabilities": caps,
            "drive_consent": bool(data.get("drive_consent", False)),
            "capture": data.get("capture", "screen"),
            "confirmations": bool(data.get("confirmations", True)),
            "platform": "windows",
        }
        if data.get("target_app"):
            create["target_app"] = data["target_app"]
        if "app_notes" in data:
            create["app_notes"] = bool(data["app_notes"])
        if nonce is not None and self.owner_token:
            create["owner_nonce"] = nonce
            create["owner_proof"] = owner_proof(self.owner_token, nonce, "app")
        return create

    async def connect(self) -> dict:
        """Connect, create the session, verify the brain. Returns the
        session.created data. Raises PermissionError when a brain that
        should prove the owner token does not, ConnectionError/timeout
        otherwise. Nothing but session.create is sent before proof."""
        import websockets

        nonce = make_nonce() if self.owner_token else None
        create = self._build_session_create(nonce)  # validates before dialing
        self._closing = False
        # No Origin header: websockets only sends one when origin= is set.
        self._ws = await asyncio.wait_for(
            websockets.connect(self.url, max_size=16 * 1024 * 1024),
            timeout=self.connect_timeout,
        )
        try:
            await self._send_json("session.create", create)
            created, buffered = await self._await_created(nonce)
        except BaseException:
            await self._close_ws()
            raise
        self.connected = True
        self._recv_task = asyncio.create_task(self._recv_loop(buffered))
        if self.capture_source is not None:
            self._pump_task = asyncio.create_task(self._frame_pump())
        return created

    async def _await_created(self, nonce):
        """Read until session.created; buffer anything else for later."""
        buffered = []
        deadline = time.monotonic() + self.connect_timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ConnectionError("brain did not answer session.create in time")
            try:
                raw = await asyncio.wait_for(self._ws.recv(), timeout=remaining)
            except asyncio.TimeoutError:
                raise ConnectionError("brain did not answer session.create in time") from None
            if isinstance(raw, bytes):
                continue  # media before created: not ours to trust, drop
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            if event.get("type") != "session.created":
                buffered.append(event)
                continue
            data = event.get("data") or {}
            if nonce is not None:
                expected = owner_proof(self.owner_token, nonce, "brain")
                if not proofs_match(data.get("owner_proof"), expected):
                    self._error_event(
                        "unverified_brain",
                        "Another program is answering on the brain's port and "
                        "could not prove it is the brain Freefall started. "
                        "Nothing was sent to it.",
                    )
                    raise PermissionError(
                        "brain did not prove it holds the owner token; aborting")
                self.owner_verified = True
            self.session_id = data.get("session") or event.get("session")
            self._emit(event)
            return data, buffered

    async def _close_ws(self):
        ws, self._ws = self._ws, None
        self.connected = False
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass

    async def close(self) -> None:
        """Stop pumps, release held input, close the socket. Idempotent."""
        self._closing = True
        for task in (self._pump_task, self._recv_task):
            if task is not None and task is not asyncio.current_task():
                task.cancel()
        self._pump_task = self._recv_task = None
        self._release_input()
        await self._close_ws()

    def _release_input(self) -> list:
        release = getattr(self.executor, "release_all", None)
        if release is None:
            return []
        try:
            return list(release() or [])
        except Exception:
            return []

    # ------------------------------------------------------------ client API
    async def send_text_task(self, text: str, pointer=None) -> None:
        data = {"text": str(text)}
        if pointer is not None:
            data["pointer"] = pointer
        await self._send_json("input.text.append", data)

    async def send_audio_chunk(self, pcm16_24k: bytes) -> None:
        """One mic chunk: PCM16 little-endian, 24 kHz mono."""
        if len(pcm16_24k) % 2:
            raise ValueError("PCM16 chunk must have an even byte count")
        self._audio_seq += 1
        await self._send_binary(
            media_frame(KIND_AUDIO_IN, self.now(), self._audio_seq, pcm16_24k))

    async def end_audio(self, pointer=None) -> None:
        """Push-to-talk released: transcribe what was sent."""
        data = {}
        if pointer is not None:
            data["pointer"] = pointer
        await self._send_json("input.audio.end", data)

    async def stop(self, scope: str = "escape") -> None:
        """User stop (Esc twice / orb stop): NACK in-flight commands,
        release held input, tell the brain to stop everything."""
        released = self._release_input()
        await self._send_json("computer.input.nack", {
            "scope": scope,
            "cmd_ids": sorted(self._pending_cmd_ids),
            "released": released,
        })

    async def confirm(self, confirm_id: str, approved: bool) -> None:
        await self._send_json("confirm.reply", {
            "confirm_id": str(confirm_id), "approved": bool(approved)})

    async def send_client_state(self, held=(), pointer=(0, 0),
                                frontmost_app=None, drive_consent=None) -> None:
        data = {
            "held": list(held),
            "frontmost_app": frontmost_app,
            "pointer": {"x": float(pointer[0]), "y": float(pointer[1])},
        }
        if drive_consent is not None:
            data["drive_consent"] = bool(drive_consent)
        await self._send_json("client.state", data)

    async def live_start(self, speak: bool = False, provider=None) -> None:
        data = {"speak": bool(speak)}
        if provider:
            data["provider"] = provider
        await self._send_json("live.start", data)

    async def live_stop(self) -> None:
        await self._send_json("live.stop", {})

    # -------------------------------------------------------------- frame pump
    def _grab(self):
        source = self.capture_source
        grab = getattr(source, "grab", None)
        return grab() if callable(grab) else source()

    async def _frame_pump(self):
        interval = 1.0 / max(self.frame_fps, 0.1)
        last_hash = None
        last_sent = 0.0
        while not self._closing:
            started = time.monotonic()
            try:
                frame = await asyncio.to_thread(self._grab)
            except Exception as exc:
                frame = None
                if not self._capture_error_reported:
                    self._capture_error_reported = True
                    self._error_event("capture", f"Screen capture failed: {exc}")
            if frame:
                self._capture_error_reported = False
                jpeg, width, height, display = frame
                digest = hashlib.blake2b(jpeg, digest_size=16).digest()
                changed = digest != last_hash
                heartbeat = (time.monotonic() - last_sent) >= self.heartbeat_s
                if changed or heartbeat:
                    try:
                        await self._send_frame(jpeg, width, height, display)
                        last_hash = digest
                        last_sent = time.monotonic()
                    except Exception:
                        if self._closing:
                            return
                        raise
            elapsed = time.monotonic() - started
            await asyncio.sleep(max(0.0, interval - elapsed))

    async def _send_frame(self, jpeg, width, height, display):
        self._frame_seq += 1
        seq = self._frame_seq
        ts = self.now()
        display = display or {}
        self._frames[seq] = (int(width), int(height), display)
        if len(self._frames) > 64:
            for old in sorted(self._frames)[:-64]:
                del self._frames[old]
        self._last_frame = self._frames[seq]
        await self._send_binary(media_frame(KIND_SCREEN, ts, seq, jpeg))
        await self._send_json("media.frame.meta", {
            "seq": seq,
            "width": int(width),
            "height": int(height),
            "display": int(display.get("id", 1)),
            "scale": float(display.get("scale", 1.0)),
            "captured": ts,
        })

    # -------------------------------------------------------------- receive
    async def _recv_loop(self, buffered):
        try:
            for event in buffered:
                await self._handle(event)
            async for raw in self._ws:
                if isinstance(raw, bytes):
                    self._handle_media(raw)
                    continue
                try:
                    event = json.loads(raw)
                except ValueError:
                    continue
                await self._handle(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not self._closing:
                self._error_event("disconnected", f"Brain connection lost: {exc}")
        finally:
            self.connected = False
            if not self._closing:
                self._emit({"type": "disconnected", "data": {}})

    def _handle_media(self, raw: bytes):
        try:
            kind, ts, seq, payload = parse_media_frame(raw)
        except ValueError:
            return
        if kind == KIND_VOICE_OUT:
            self._emit({"type": "voice.out",
                        "data": {"pcm": payload, "ts": ts, "seq": seq}})

    async def _handle(self, event: dict):
        type_ = event.get("type")
        data = event.get("data") or {}
        if type_ == "computer.commands":
            self._emit(event)  # orb flies to the target while we execute
            await self._run_commands(data.get("cmds") or [])
        elif type_ == "ax.query":
            # Not advertised, but answer empty rather than hang the brain.
            await self._send_json("ax.result", {
                "query_id": data.get("query_id", ""), "app": None, "elements": []})
        else:
            # confirm.request, say, task.updated, computer.label.updated,
            # computer.safety.*, ink.draw, clock.report, error, live.*
            self._emit(event)

    async def _run_commands(self, cmds):
        results = []
        for cmd in cmds:
            cmd_id = str(cmd.get("cmd_id", ""))
            self._pending_cmd_ids.add(cmd_id)
            try:
                ok, error, observed = await self._execute_one(cmd)
            finally:
                self._pending_cmd_ids.discard(cmd_id)
            result = {"cmd_id": cmd_id, "ok": bool(ok), "at": self.now()}
            if error:
                result["error"] = str(error)
            if observed:
                result["observed"] = observed
            results.append(result)
        if results:
            await self._send_json("computer.command.results", {"results": results})

    async def _execute_one(self, cmd):
        if self.executor is None:
            return False, "no_executor", {"via": "none"}
        mode = cmd.get("mode") or self.mode
        frame_seq = cmd.get("frame_seq", cmd.get("seq"))
        width, height, display = self._frames.get(frame_seq) or self._last_frame or (0, 0, None)
        try:
            return await asyncio.to_thread(
                self.executor.execute_line,
                str(cmd.get("line", "")), mode, width, height, display)
        except Exception as exc:
            return False, f"bad_command: {type(exc).__name__}: {exc}", {"via": "none"}
