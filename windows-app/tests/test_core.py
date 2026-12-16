"""Core tests for the Freefall Windows shell (pure Python, no Qt).

Run: cd repo && PYTHONPATH=src:windows-app python3 -m pytest windows-app/tests/test_core.py -q
Deps: websockets, pillow, mss, pytest (mss only for capture import paths).
"""

import asyncio
import hashlib
import hmac
import json
import os
import re
import stat
import sys

import pytest

from freefall_win import brain_process, capture, hotkey_win, keystore
from freefall_win import protocol_client as pc
from freefall_win import single_instance
from freefall_win.executor_adapter import CommandExecutor, RecordingBackend
from freefall_win.settings_store import Settings, SettingsStore

TOKEN = "test-owner-token-0123456789abcdef0123456789abcdef"


# ------------------------------------------------------------------- settings


def test_settings_defaults():
    s = Settings()
    assert s.provider_spec == "gemini:gemini-3.1-flash-lite"
    assert s.decider_spec == "local"
    assert s.stt_spec == "gemini:gemini-3.1-flash-lite"
    assert s.stt_language == "en"
    assert s.mode == "dry-run"
    assert s.confirmations is True
    assert s.drive_consent is False
    assert s.speak_replies is False
    assert s.show_orb is True
    assert s.follow_cursor is True
    assert s.hotkey == "ctrl+space"
    assert s.disclosure_accepted is False
    assert s.onboarded is False
    assert s.launch_at_login is False


def test_settings_roundtrip(tmp_path):
    store = SettingsStore(tmp_path / "settings.json")
    assert store.load() == Settings()  # missing file -> defaults
    want = Settings(mode="guide", drive_consent=True, onboarded=True,
                    provider_spec="openai:gpt-6-luna", hotkey="ctrl+shift+space")
    store.save(want)
    assert store.load() == want
    assert not list(tmp_path.glob("*.tmp"))  # atomic write leaves no temp


def test_settings_tolerant_load(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{not json", encoding="utf-8")
    assert SettingsStore(path).load() == Settings()
    path.write_text(json.dumps({
        "mode": "ludicrous", "confirmations": "yes", "show_orb": False,
        "provider_spec": 42, "unknown_future_key": [1, 2],
    }), encoding="utf-8")
    s = SettingsStore(path).load()
    assert s.mode == "dry-run"           # invalid mode -> default
    assert s.confirmations is True       # wrong type -> default
    assert s.show_orb is False           # valid field kept
    assert s.provider_spec == Settings().provider_spec


# -------------------------------------------------------------------- keystore


def test_keystore_roundtrip(tmp_path):
    path = tmp_path / "keys.json"
    assert keystore.get_key("GEMINI_API_KEY", path=path) is None
    assert keystore.has_key("GEMINI_API_KEY", path=path) is False
    keystore.set_key("GEMINI_API_KEY", "secret-value", path=path)
    keystore.set_key("OPENAI_API_KEY", "other-secret", path=path)
    assert keystore.get_key("GEMINI_API_KEY", path=path) == "secret-value"
    assert keystore.has_key("OPENAI_API_KEY", path=path) is True
    if sys.platform != "win32":
        # Plain-text fallback must at least be owner-only.
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert keystore.delete_key("GEMINI_API_KEY", path=path) is True
    assert keystore.get_key("GEMINI_API_KEY", path=path) is None
    assert keystore.delete_key("GEMINI_API_KEY", path=path) is False
    keystore.set_key("OPENAI_API_KEY", "", path=path)  # empty deletes
    assert keystore.has_key("OPENAI_API_KEY", path=path) is False


def test_keystore_corrupt_file(tmp_path):
    path = tmp_path / "keys.json"
    path.write_text("garbage", encoding="utf-8")
    assert keystore.get_key("GEMINI_API_KEY", path=path) is None


# ------------------------------------------------------------- protocol helpers


def test_media_frame_roundtrip():
    frame = pc.media_frame(pc.KIND_SCREEN, 12.5, 17, b"\xff\xd8jpeg")
    assert len(frame) == 13 + 6
    kind, ts, seq, payload = pc.parse_media_frame(frame)
    assert (kind, ts, seq, payload) == (1, 12.5, 17, b"\xff\xd8jpeg")
    with pytest.raises(ValueError):
        pc.parse_media_frame(b"\x01\x02")


def test_owner_proof():
    nonce = pc.make_nonce()
    assert re.fullmatch(r"[A-Za-z0-9]{32,128}", nonce)
    expected_app = hmac.new(
        TOKEN.encode(), b"freefall owner app\n" + nonce.encode(), hashlib.sha256
    ).hexdigest()
    expected_brain = hmac.new(
        TOKEN.encode(), b"freefall owner brain\n" + nonce.encode(), hashlib.sha256
    ).hexdigest()
    assert pc.owner_proof(TOKEN, nonce, "app") == expected_app
    assert pc.owner_proof(TOKEN, nonce, "brain") == expected_brain
    assert pc.owner_proof(TOKEN, nonce, pc.OWNER_APP_LABEL) == expected_app
    assert expected_app != expected_brain  # labels prevent replay across roles


# --------------------------------------------------------------------- hotkey


def test_hotkey_hold_release():
    m = hotkey_win.HotkeyStateMachine("ctrl+space")
    assert m.feed("ctrl", True, t=0.0) == []
    assert m.feed("space", True, t=0.1) == ["press"]
    assert m.feed("space", True, t=0.2) == []        # auto-repeat ignored
    assert m.feed("space", False, t=1.0) == ["release"]
    assert m.feed("ctrl", False, t=1.1) == []


def test_hotkey_order_and_modifier_release():
    m = hotkey_win.HotkeyStateMachine("ctrl+space")
    assert m.feed("space", True, t=0.0) == []
    assert m.feed("lcontrol", True, t=0.1) == ["press"]   # alias normalized
    assert m.feed("ctrl", False, t=0.5) == ["release"]    # modifier up ends hold
    assert m.feed("space", False, t=0.6) == []


def test_hotkey_escape_twice():
    m = hotkey_win.HotkeyStateMachine("ctrl+space")
    assert m.feed("escape", True, t=0.0) == ["escape"]
    assert m.feed("escape", False, t=0.1) == []
    assert m.feed("escape", True, t=0.5) == ["escape", "escape_twice"]
    assert m.feed("escape", False, t=0.6) == []
    # Slow pair does not count.
    assert m.feed("esc", True, t=2.0) == ["escape"]
    assert m.feed("esc", False, t=2.1) == []
    assert m.feed("esc", True, t=3.5) == ["escape"]


def test_hotkey_bad_combo_and_non_windows_noop():
    with pytest.raises(ValueError):
        hotkey_win.HotkeyStateMachine("ctrl+shift")
    hk = hotkey_win.PushToTalkHotkey(on_press=lambda: None)
    if sys.platform != "win32":
        assert hk.available is False
        assert hk.start() is False
        hk.stop()


# -------------------------------------------------------------------- executor


def _executor(**kw):
    backend = RecordingBackend()
    return CommandExecutor(backend=backend, **kw), backend


def test_executor_dry_run_posts_nothing():
    ex, backend = _executor()
    ok, err, obs = ex.execute_line("click 640 360", "dry-run", 1280, 720)
    assert ok and err is None
    assert obs["via"] == "dry-run"
    assert any("mouse_down" in p for p in obs["planned"])
    assert backend.events == []
    ok, _, obs = ex.execute_line('open "https://example.com"', "dry-run", 1280, 720)
    assert ok and obs == {"via": "dry-run", "open": "url"}
    assert backend.events == []


def test_executor_drive_posts_to_backend():
    ex, backend = _executor()
    ok, err, obs = ex.execute_line("click 640 360", "drive", 1280, 720)
    assert ok and err is None and obs["via"] == "hid-events"
    kinds = [e.kind for e in backend.events]
    assert kinds == ["mouse_move", "mouse_down", "mouse_up"]
    # Frame 1280x720 maps onto the default 1920x1080 display.
    assert backend.events[0].x == pytest.approx(960.75, abs=1)
    ok, _, _ = ex.execute_line('type "hello"', "drive", 1280, 720)
    assert ok and backend.events[-1].kind == "unicode"
    assert backend.events[-1].text == "hello"
    ok, _, _ = ex.execute_line("press ctrl+c", "drive", 1280, 720)
    assert ok and [e.kind for e in backend.events[-4:]] == [
        "key_down", "key_down", "key_up", "key_up"]


def test_executor_drive_display_origin():
    ex, backend = _executor()
    display = {"id": 2, "width_pt": 1920.0, "height_pt": 1080.0,
               "scale": 1.0, "origin": [1920, 0]}
    ok, _, _ = ex.execute_line("click 0 0", "drive", 1280, 720, display)
    assert ok and backend.events[0].x > 1920  # second monitor offset applied


def test_executor_guide_refuses_click():
    ex, backend = _executor()
    ok, err, obs = ex.execute_line("click 640 360", "guide", 1280, 720)
    assert not ok and err.startswith("guide_mode")
    assert backend.events == []
    ok, err, obs = ex.execute_line('point 640 360 "the button"', "guide", 1280, 720)
    assert ok and obs["via"] == "overlay" and obs["x"] == 640
    ok, _, _ = ex.execute_line('say "look here"', "guide", 1280, 720)
    assert ok
    ok, err, _ = ex.execute_line('open "https://example.com"', "guide", 1280, 720)
    assert not ok and err.startswith("guide_mode")


def test_executor_background_refuses_click():
    ex, backend = _executor()
    ok, err, _ = ex.execute_line("click 640 360", "background", 1280, 720)
    assert not ok and "Drive mode" in err
    assert backend.events == []
    for line in ('say "hi"', "done \"ok\"", 'note "n"', 'point 10 10 "x"',
                 "inspect 0 0 100 100", "wait 0"):
        ok, err, _ = ex.execute_line(line, "background", 1280, 720)
        assert ok, (line, err)
    assert backend.events == []


def test_executor_open_and_copy_and_bad_lines():
    opened = []
    ex, _ = _executor(opener=lambda t: (opened.append(t), ("app", "Notepad"))[1])
    ok, _, obs = ex.execute_line('open "Notepad"', "drive", 1280, 720)
    assert ok and obs["opened_app"] == "Notepad" and opened == ["Notepad"]

    def missing(target):
        raise FileNotFoundError(target)

    ex2, _ = _executor(opener=missing)
    ok, err, _ = ex2.execute_line('open "NopeApp"', "drive", 1280, 720)
    assert not ok and err == "open_not_found"

    ok, err, _ = ex.execute_line("copy 0 0 100 100", "drive", 1280, 720)
    assert not ok and err.startswith("copy_failed")
    ok, err, _ = ex.execute_line("click 99999 0", "drive", 1280, 720)
    assert not ok and err.startswith("bad_command")
    ok, err, _ = ex.execute_line("click 1 1", "sideways", 1280, 720)
    assert not ok and "unknown mode" in err


def test_executor_hold_release_all():
    ex, backend = _executor()
    assert ex.execute_line("hold shift", "drive", 1280, 720)[0]
    assert ex.held_names() == ["shift"]
    assert ex.release_all() == ["shift"]
    assert backend.events[-1].kind == "key_up"
    assert ex.release_all() == []
    # A dry-run hold posts nothing on release either.
    assert ex.execute_line("hold shift", "dry-run", 1280, 720)[0]
    count = len(backend.events)
    assert ex.release_all() == ["shift"]
    assert len(backend.events) == count


# --------------------------------------------------------------------- capture


def test_capture_fake_and_real_failure_is_soft():
    fake = capture.FakeCapture(width=640, height=360)
    jpeg, w, h, display = fake.grab()
    assert jpeg[:2] == b"\xff\xd8" and (w, h) == (640, 360)
    assert display["id"] == 1 and display["origin"] == [0, 0]
    assert fake() == (jpeg, w, h, display)

    real = capture.ScreenCapture()
    result = real.grab()  # headless CI: None + last_error; desktop: a frame
    if result is None:
        assert real.last_error
    else:
        assert result[0][:2] == b"\xff\xd8"
    assert real.displays()[0]["width_pt"] > 0
    real.close()


# --------------------------------------------------------------- single instance


def test_single_instance_lockfile(tmp_path):
    lock = tmp_path / "FreefallWindows.lock"
    # A live foreign pid holds it.
    lock.write_text(str(os.getppid()), encoding="utf-8")
    assert single_instance.acquire("TestApp", lock_path=lock) is False
    # Stale pid is reclaimed.
    lock.write_text("999999", encoding="utf-8")
    try:
        os.kill(999999, 0)
        pytest.skip("pid 999999 unexpectedly alive")
    except (ProcessLookupError, PermissionError, OSError):
        pass
    assert single_instance.acquire("TestApp", lock_path=lock) is True
    assert single_instance.acquire("TestApp", lock_path=lock) is True  # idempotent
    single_instance.release("TestApp")
    assert not lock.exists()


# ---------------------------------------------------------------- brain process


def test_brain_process_command_and_env(tmp_path):
    settings = Settings(provider_spec="gemini:gemini-3.1-flash-lite",
                        decider_spec="local", stt_spec="gemini:gemini-3.1-flash-lite",
                        stt_language="en")
    bp = brain_process.BrainProcess(
        sys.executable, tmp_path, settings,
        {"GEMINI_API_KEY": "sekrit", "EMPTY_KEY": ""},
        log_path=tmp_path / "brain.log")
    cmd = bp.build_command()
    assert cmd[:4] == [sys.executable, "-m", "freefall.cli", "serve"]
    assert "--provider" in cmd and "gemini:gemini-3.1-flash-lite" in cmd
    assert "--stt-language" in cmd
    assert "sekrit" not in " ".join(cmd)  # keys never in argv
    env = bp.build_env("tok123")
    assert env["GEMINI_API_KEY"] == "sekrit"
    assert "EMPTY_KEY" not in env
    assert env["FREEFALL_OWNER_TOKEN"] == "tok123"
    assert env["FREEFALL_APP_KEYS"] == "GEMINI_API_KEY"
    assert env["FREEFALL_EXIT_WITH_APP"] == "1"
    assert str(tmp_path / "src") in env["PYTHONPATH"]
    assert "sekrit" not in repr(bp) and "tok123" not in repr(bp)
    assert bp.url == "ws://127.0.0.1:8765/v1/session"


def test_brain_process_start_stop_stub(tmp_path):
    pkg = tmp_path / "src" / "freefall"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "cli.py").write_text(
        "import sys\nprint('stub brain ready', flush=True)\n"
        "sys.stdin.buffer.read()\nprint('stub brain stdin closed', flush=True)\n",
        encoding="utf-8")
    bp = brain_process.BrainProcess(
        sys.executable, tmp_path, Settings(), {},
        port=18765, log_path=tmp_path / "brain.log")
    token = bp.start()
    assert re.fullmatch(r"[0-9a-f]{64}", token)
    assert bp.start() == token  # idempotent while running
    assert bp.poll() is None
    bp.stop(timeout=5)
    assert bp.poll() is not None
    assert "stub brain ready" in bp.log_tail(10)


# --------------------------------------------------------- protocol vs fake brain


class FakeBrain:
    """In-process websockets server speaking just enough protocol v1."""

    def __init__(self, proof="good"):
        self.proof = proof
        self.create = None
        self.headers = None
        self.json_q = asyncio.Queue()
        self.bin_q = asyncio.Queue()
        self.ws = None
        self.server = None

    async def start(self):
        from websockets.asyncio.server import serve

        self.server = await serve(self._handler, "127.0.0.1", 0)
        port = self.server.sockets[0].getsockname()[1]
        return f"ws://127.0.0.1:{port}/v1/session"

    async def stop(self):
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()

    async def _handler(self, ws):
        self.ws = ws
        self.headers = ws.request.headers
        raw = await ws.recv()
        self.create = json.loads(raw)
        data = {"session": "s_test", "brain": "freefall/0.2",
                "provider": "fake:demo", "decider": "local"}
        nonce = self.create["data"].get("owner_nonce")
        if self.proof == "good" and nonce:
            data["owner_proof"] = pc.owner_proof(TOKEN, nonce, "brain")
        elif self.proof == "bad":
            data["owner_proof"] = "0" * 64
        await ws.send(json.dumps({"type": "session.created", "id": "b1",
                                  "session": "s_test", "ts": 0.0, "data": data}))
        await ws.send(json.dumps({"type": "computer.label.updated", "id": "b2",
                                  "session": "s_test", "ts": 0.0,
                                  "data": {"label": "Idle"}}))
        try:
            async for raw in ws:
                if isinstance(raw, bytes):
                    self.bin_q.put_nowait(raw)
                else:
                    self.json_q.put_nowait(json.loads(raw))
        except Exception:
            pass

    async def send(self, type_, data):
        await self.ws.send(json.dumps(
            {"type": type_, "id": "bx", "session": "s_test", "ts": 0.0, "data": data}))

    async def next_json(self, type_, timeout=5.0):
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            event = await asyncio.wait_for(self.json_q.get(), remaining)
            if event.get("type") == type_:
                return event


def test_protocol_session_commands_confirm_stop():
    async def scenario():
        brain = FakeBrain()
        url = await brain.start()
        events = []
        backend = RecordingBackend()
        fake = capture.FakeCapture(width=1280, height=720)
        client = pc.BrainClient(
            url, owner_token=TOKEN,
            session_data={"mode": "dry-run", "confirmations": True,
                          "drive_consent": False,
                          "displays": [fake.display]},
            on_event=events.append,
            executor=CommandExecutor(backend=backend),
            capture_source=fake, heartbeat_s=30.0)
        try:
            created = await client.connect()
            assert created["session"] == "s_test"
            assert client.owner_verified is True

            # session.create shape
            assert brain.create["type"] == "session.create"
            data = brain.create["data"]
            assert data["platform"] == "windows"
            assert data["mode"] == "dry-run"
            assert data["modes"] == ["dry-run"]
            assert data["capabilities"] == ["live", "voice.out"]
            assert data["capture"] == "screen"
            assert data["confirmations"] is True
            assert data["drive_consent"] is False
            assert data["displays"][0]["width_pt"] == 1280.0
            assert pc.owner_proof(TOKEN, data["owner_nonce"], "app") == data["owner_proof"]
            assert "Origin" not in brain.headers

            # Frame pump: one gated frame + meta, no repeats of same JPEG.
            raw = await asyncio.wait_for(brain.bin_q.get(), 5)
            kind, ts, seq, payload = pc.parse_media_frame(raw)
            assert kind == pc.KIND_SCREEN and payload[:2] == b"\xff\xd8"
            meta = await brain.next_json("media.frame.meta")
            assert meta["data"]["seq"] == seq
            assert meta["data"]["width"] == 1280 and meta["data"]["display"] == 1
            await asyncio.sleep(0.6)
            assert brain.bin_q.empty()  # change-gated, heartbeat is 30 s

            # Changed frame goes out.
            fake.jpeg = capture.make_jpeg(1280, 720, color=(200, 30, 30))
            raw = await asyncio.wait_for(brain.bin_q.get(), 5)
            assert pc.parse_media_frame(raw)[2] == seq + 1
            await brain.next_json("media.frame.meta")

            # Text task + audio.
            await client.send_text_task("show me a dry run")
            event = await brain.next_json("input.text.append")
            assert event["data"]["text"] == "show me a dry run"
            await client.send_audio_chunk(b"\x01\x00" * 240)
            raw = await asyncio.wait_for(brain.bin_q.get(), 5)
            kind, _, _, payload = pc.parse_media_frame(raw)
            assert kind == pc.KIND_AUDIO_IN and len(payload) == 480
            await client.end_audio()
            await brain.next_json("input.audio.end")

            # say forwards to on_event.
            await brain.send("say", {"text": "This is a dry run."})
            await asyncio.sleep(0.1)
            assert any(e["type"] == "say" for e in events)

            # Confirm flow.
            await brain.send("confirm.request", {
                "confirm_id": "c1", "cmd_id": "0001",
                "summary": "press return (send)", "countdown_s": 60})
            await asyncio.sleep(0.1)
            assert any(e["type"] == "confirm.request" for e in events)
            await client.confirm("c1", True)
            reply = await brain.next_json("confirm.reply")
            assert reply["data"] == {"confirm_id": "c1", "approved": True}

            # Command ack: dry-run click plans, posts nothing.
            await brain.send("computer.commands", {"cmds": [{
                "cmd_id": "0001", "line": "click 640 360",
                "frame_seq": seq, "mode": "dry-run"}]})
            results = await brain.next_json("computer.command.results")
            result = results["data"]["results"][0]
            assert result["cmd_id"] == "0001" and result["ok"] is True
            assert result["observed"]["via"] == "dry-run"
            assert backend.events == []

            # Stop NACK.
            await client.stop()
            nack = await brain.next_json("computer.input.nack")
            assert nack["data"]["scope"] == "escape"
            assert nack["data"]["cmd_ids"] == []
            assert nack["data"]["released"] == []
        finally:
            await client.close()
            await brain.stop()

    asyncio.run(scenario())


def test_protocol_rejects_unverified_brain():
    async def scenario():
        brain = FakeBrain(proof="bad")
        url = await brain.start()
        events = []
        client = pc.BrainClient(
            url, owner_token=TOKEN, session_data={"mode": "dry-run"},
            on_event=events.append,
            executor=CommandExecutor(backend=RecordingBackend()),
            capture_source=capture.FakeCapture())
        try:
            with pytest.raises(PermissionError):
                await client.connect()
            assert client.connected is False
            assert any(e["type"] == "error"
                       and e["data"]["code"] == "unverified_brain" for e in events)
            await asyncio.sleep(0.2)
            assert brain.bin_q.empty()  # no frame ever sent to a stranger
        finally:
            await client.close()
            await brain.stop()

    asyncio.run(scenario())


def test_protocol_external_brain_without_token():
    async def scenario():
        brain = FakeBrain(proof="none")
        url = await brain.start()
        client = pc.BrainClient(url, session_data={"mode": "guide"})
        try:
            await client.connect()
            assert client.owner_verified is False
            assert brain.create["data"]["modes"] == ["dry-run", "guide"]
            assert "owner_nonce" not in brain.create["data"]
        finally:
            await client.close()
            await brain.stop()

    asyncio.run(scenario())


def test_protocol_drive_needs_consent_before_dialing():
    client = pc.BrainClient("ws://127.0.0.1:1/v1/session",
                            session_data={"mode": "drive", "drive_consent": False})
    with pytest.raises(ValueError, match="drive_consent"):
        asyncio.run(client.connect())


def test_no_qt_imports():
    # Subprocess: other test files legitimately import Qt in this process.
    import subprocess

    code = (
        "import sys, freefall_win;"
        "assert 'PySide6' not in sys.modules, 'core imported PySide6';"
        "assert 'PyQt6' not in sys.modules, 'core imported PyQt6'"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_background_mode_migrates_to_usable_mode():
    assert Settings.from_dict({"mode": "background"}).mode == "dry-run"
    assert Settings.from_dict(
        {"mode": "background", "drive_consent": True}
    ).mode == "drive"
    s = Settings.from_dict({"orb_auto_hide": False, "orb_idle_hide_s": 999})
    assert s.orb_auto_hide is False and s.orb_idle_hide_s == 120.0


def test_session_never_silently_falls_back_to_background():
    from freefall_win.app import session_data

    assert session_data(Settings(mode="drive", drive_consent=False))["mode"] == "dry-run"
    assert session_data(Settings(mode="drive", drive_consent=True))["mode"] == "drive"
