"""Headless tests for the Windows UI layer.

Pure-logic tests always run.  GUI tests need PySide6 and run with
QT_QPA_PLATFORM=offscreen (set below before Qt is imported).
"""

import os
import struct
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from freefall_win.main_window import (  # noqa: E402
    HistoryStore,
    make_spec,
    model_of,
    vendor_env_name,
    vendor_of,
)
from freefall_win.orb import OrbStateMachine  # noqa: E402
from freefall_win.voice_capture import (  # noqa: E402
    MicCapture,
    float32_to_pcm16,
    pcm16_level,
    resample_linear,
)

try:
    import PySide6  # noqa: F401

    HAS_QT = True
except Exception:
    HAS_QT = False

qt_only = pytest.mark.skipif(not HAS_QT, reason="PySide6 not installed")


# ---------------------------------------------------------------------------
# Orb state machine
# ---------------------------------------------------------------------------


def test_orb_happy_path_transitions():
    machine = OrbStateMachine()
    assert machine.state == "idle"
    for state in ("listening", "thinking", "working", "waiting", "working", "done"):
        assert machine.transition(state), state
    assert machine.state == "done"
    assert not machine.busy


def test_orb_rejects_illegal_and_unknown():
    machine = OrbStateMachine()
    assert not machine.transition("done")  # idle -> done makes no sense
    assert machine.state == "idle"
    with pytest.raises(ValueError):
        machine.transition("exploding")
    assert machine.transition("done", force=True)
    assert machine.state == "done"


def test_orb_stop_and_error_from_anywhere():
    machine = OrbStateMachine()
    machine.transition("listening")
    machine.transition("thinking")
    machine.transition("working")
    assert machine.transition("paused")  # user stop
    assert machine.transition("working")
    assert machine.transition("error", "boom")
    assert machine.label == "boom"


def test_orb_auto_idle_after_done_and_error():
    now = [100.0]
    machine = OrbStateMachine(clock=lambda: now[0])
    machine.transition("listening")
    machine.transition("thinking")
    machine.transition("working")
    machine.transition("done")
    now[0] += 3.0
    assert not machine.tick()
    assert machine.state == "done"
    now[0] += 2.0
    assert machine.tick()
    assert machine.state == "idle"
    machine.transition("working")
    machine.transition("error")
    now[0] += 9.0
    assert machine.tick()
    assert machine.state == "idle"


def test_orb_working_never_auto_idles():
    now = [0.0]
    machine = OrbStateMachine(clock=lambda: now[0])
    machine.transition("working")
    now[0] += 3600
    assert not machine.tick()
    assert machine.state == "working"
    assert machine.busy


# ---------------------------------------------------------------------------
# Audio conversion
# ---------------------------------------------------------------------------


def test_float32_to_pcm16_values():
    pcm = float32_to_pcm16([0.0, 1.0, -1.0, 0.5, -0.5])
    assert struct.unpack("<5h", pcm) == (0, 32767, -32768, 16384, -16384)


def test_float32_to_pcm16_clips_and_handles_nan():
    pcm = float32_to_pcm16([2.0, -2.0, float("nan")])
    assert struct.unpack("<3h", pcm) == (32767, -32768, 0)


def test_float32_to_pcm16_from_bytes_and_empty():
    raw = struct.pack("<3f", 0.25, -0.25, 0.0)
    assert float32_to_pcm16(raw) == float32_to_pcm16([0.25, -0.25, 0.0])
    assert float32_to_pcm16([]) == b""
    assert float32_to_pcm16(b"") == b""


def test_resample_linear():
    assert resample_linear([0.0, 1.0], 24000, 24000) == [0.0, 1.0]
    up = resample_linear([0.0, 1.0], 12000, 24000)
    assert len(up) == 4
    assert up[0] == 0.0 and up[-1] == 1.0
    down = resample_linear([0.0, 0.5, 1.0, 0.5], 48000, 24000)
    assert len(down) == 2
    with pytest.raises(ValueError):
        resample_linear([0.0], 0, 24000)


def test_pcm16_level_and_mic_unavailable_flag():
    assert pcm16_level(b"") == 0.0
    assert pcm16_level(float32_to_pcm16([0.0] * 100)) == 0.0
    assert pcm16_level(float32_to_pcm16([0.9, -0.9] * 50)) > 0.5
    mic = MicCapture(lambda _pcm: None)
    # Either sounddevice is installed (available) or we say why not.
    assert mic.available or mic.last_error
    if not mic.available:
        assert mic.start() is False


# ---------------------------------------------------------------------------
# Provider / env mapping + history
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "spec,env",
    [
        ("openrouter:google/gemini-3.1-flash-lite", "OPENROUTER_API_KEY"),
        ("openai:gpt-6-luna", "OPENAI_API_KEY"),
        ("anthropic:claude-sonnet-4-5", "ANTHROPIC_API_KEY"),
        ("gemini:gemini-3.1-flash-lite", "GEMINI_API_KEY"),
        ("vercel:google/model", "AI_GATEWAY_API_KEY"),
        ("deepgram:nova-3", "DEEPGRAM_API_KEY"),
        ("dashscope:qwen3-vl-plus", "DASHSCOPE_API_KEY"),
        ("ollama:qwen3-vl", None),
        ("whisper-local", None),
        ("local", None),
        ("", None),
        (None, None),
        ("somevendor:model-x", "SOMEVENDOR_API_KEY"),
    ],
)
def test_vendor_env_name(spec, env):
    assert vendor_env_name(spec) == env


def test_spec_roundtrip():
    assert vendor_of("openrouter:google/model") == "openrouter"
    assert model_of("openrouter:google/model") == "google/model"
    assert make_spec("openrouter", "google/model") == "openrouter:google/model"
    assert make_spec("local", "") == "local"


def test_history_roundtrip(tmp_path):
    store = HistoryStore(tmp_path / "history.json")
    assert store.list() == []
    store.add("open notepad", status="done", detail="typed hello", mode="background")
    store.add("check mail", status="stopped", mode="dry-run")
    entries = store.list()
    assert [e.title for e in entries] == ["check mail", "open notepad"]  # newest first
    assert entries[1].detail == "typed hello"
    assert entries[1].mode == "background"
    assert entries[0].ts > 0
    # A fresh store over the same file sees the same entries.
    assert [e.title for e in HistoryStore(tmp_path / "history.json").list()] == [
        "check mail",
        "open notepad",
    ]
    store.clear()
    assert store.list() == []


def test_history_tolerates_corrupt_file(tmp_path):
    path = tmp_path / "history.json"
    path.write_text("{not json", encoding="utf-8")
    assert HistoryStore(path).list() == []


def test_app_helpers_without_qt():
    from freefall_win.app import collect_keys, session_data

    class FakeSettings:
        provider_spec = "openrouter:google/model"
        decider_spec = "local"
        stt_spec = "deepgram:nova-3"
        mode = "drive"
        drive_consent = False
        confirmations = True

    class FakeKeystore:
        @staticmethod
        def get_key(env):
            return {"OPENROUTER_API_KEY": "k1"}.get(env)

    keys = collect_keys(FakeSettings(), keystore=FakeKeystore)
    assert keys.get("OPENROUTER_API_KEY") == "k1"
    assert "DEEPGRAM_API_KEY" not in keys  # missing keys are omitted, not faked
    data = session_data(FakeSettings())
    assert data["platform"] == "windows"
    assert data["mode"] == "dry-run"  # drive without consent downgrades to dry-run, never background


def test_speaker_backend_detection():
    from freefall_win.tts import Speaker

    speaker = Speaker()
    assert speaker.available == (speaker.backend is not None)
    if not speaker.available:
        assert speaker.speak("hello") is False
        assert speaker.last_error
    speaker.stop()  # never raises, whatever the backend
    speaker.shutdown()


# ---------------------------------------------------------------------------
# GUI tests (offscreen)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def qapp():
    if not HAS_QT:
        pytest.skip("PySide6 not installed")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _settings(**overrides):
    from freefall_win.settings_store import Settings

    settings = Settings()
    for name, value in overrides.items():
        setattr(settings, name, value)
    return settings


@qt_only
def test_main_window_modes_and_submit(qapp, tmp_path):
    from freefall_win.main_window import MainWindow

    window = MainWindow(_settings(drive_consent=False), HistoryStore(tmp_path / "h.json"))
    assert window.mode == "dry-run"
    assert not window.mode_btns["drive"].isEnabled()  # gated on consent
    submitted = []
    window.task_submitted.connect(submitted.append)
    window.ask_edit.setText("open notepad")
    window._submit()
    assert submitted == ["open notepad"]
    modes = []
    window.mode_changed.connect(modes.append)
    window.mode_btns["guide"].click()
    assert modes == ["guide"] and window.mode == "guide"
    window.set_answer("done it")
    assert window.answer_label.text() == "done it"
    assert "Screen →" in window.privacy_label.text()
    window.close()


@qt_only
def test_orb_widget_states_and_speech(qapp):
    from freefall_win.orb import OrbWidget

    orb = OrbWidget()
    orb.show()
    for state in ("listening", "thinking", "working", "waiting", "paused", "error", "done", "idle"):
        orb.set_state(state)
        assert orb.state == state
    orb.set_level(0.8)
    orb.say("Hello from Freefall")
    assert orb._bubble.isVisible()
    orb.clear_speech()
    assert not orb._bubble.isVisible()
    orb.fly_to(200, 200, duration_ms=10)
    qapp.processEvents()
    orb.close()


@qt_only
def test_confirm_dialog_timeout_is_no(qapp):
    from freefall_win.main_window import ConfirmDialog

    dialog = ConfirmDialog("send the email?", countdown_s=0.3)
    dialog.show()
    deadline = time.time() + 3
    while dialog.isVisible() and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.02)
    assert not dialog.isVisible()
    assert dialog.approved is False


@qt_only
def test_confirm_dialog_yes(qapp):
    from freefall_win.main_window import ConfirmDialog

    dialog = ConfirmDialog("send the email?", countdown_s=30)
    dialog.show()
    dialog.yes_btn.click()
    assert dialog.approved is True


@qt_only
def test_onboarding_disclosure_gate(qapp):
    from freefall_win.main_window import OnboardingDialog

    settings = _settings(provider_spec="ollama:qwen3-vl")
    saved = []
    dialog = OnboardingDialog(settings, on_save=saved.append)
    dialog._next()  # local provider: no key needed
    assert dialog.pages.currentIndex() == 1
    assert not dialog.next_btn.isEnabled()  # gate closed
    dialog.disclosure_check.setChecked(True)
    assert dialog.next_btn.isEnabled()
    dialog._next()
    assert dialog.pages.currentIndex() == 2
    dialog._next()  # Finish
    assert settings.onboarded and settings.disclosure_accepted
    assert settings.provider_spec == "ollama:qwen3-vl"
    assert saved == [settings]


@qt_only
def test_settings_dialog_tabs_and_save(qapp):
    from freefall_win.main_window import SettingsDialog
    from PySide6.QtWidgets import QTabWidget

    settings = _settings()
    dialog = SettingsDialog(
        settings,
        doctor_provider=lambda: [{"name": "Python", "ok": True, "detail": "3.12"}],
    )
    tabs = dialog.findChild(QTabWidget)
    assert [tabs.tabText(i) for i in range(tabs.count())] == [
        "General", "Voice", "Models", "Safety", "Shortcuts", "Privacy", "About",
    ]
    assert dialog.doctor_list.count() == 1
    dialog.show_orb_check.setChecked(False)
    dialog.drive_check.setChecked(True)
    dialog._save()
    assert settings.show_orb is False
    assert settings.drive_consent is True
    assert settings.decider_spec == "local"  # untouched decider survives


@qt_only
def test_history_and_logs_dialogs(qapp, tmp_path):
    from freefall_win.main_window import HistoryDialog, LogsDialog

    store = HistoryStore(tmp_path / "h.json")
    store.add("open notepad", status="done")
    history = HistoryDialog(store)
    assert history.list_widget.count() == 1
    replayed = []
    history.replay_requested.connect(replayed.append)
    history.list_widget.setCurrentRow(0)
    history._replay_selected()
    assert replayed == ["open notepad"]
    logs = LogsDialog(lambda n: "line one\nline two")
    assert "line two" in logs.text.toPlainText()
    history.close()
    logs.close()


@qt_only
def test_orb_close_button_and_user_hide(qapp):
    from freefall_win.orb import OrbWidget

    orb = OrbWidget()
    orb.show_companion()
    assert orb.isVisible()
    hidden = []
    orb.hide_requested.connect(lambda: hidden.append(True))
    orb._close.click()
    assert hidden == [True]
    orb.hide_companion(user=True)
    assert not orb.isVisible() and orb.user_hidden
    # Activity must not resurrect an orb the user explicitly hid.
    orb.set_state("working")
    assert not orb.isVisible()
    orb.show_companion()
    assert orb.isVisible() and not orb.user_hidden
    orb.close()


@qt_only
def test_orb_auto_hides_when_idle_and_returns_for_task(qapp):
    from freefall_win.orb import OrbWidget

    orb = OrbWidget()
    orb.set_auto_hide(True, idle_hide_s=2.0)
    orb.show_companion()
    orb.set_state("idle")
    orb._last_activity -= 10.0
    orb._on_tick()
    assert not orb.isVisible()
    orb.set_state("working")
    assert orb.isVisible()
    orb.set_auto_hide(False, idle_hide_s=2.0)
    orb.set_state("idle")
    orb._last_activity -= 10.0
    orb._on_tick()
    assert orb.isVisible()
    orb.close()


@qt_only
def test_app_orb_toggle_and_quit_removes_orb(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("FREEFALL_WINDOWS_CONFIG_DIR", str(tmp_path))
    from freefall_win.app import FreefallApp

    app = FreefallApp(qapp)
    assert app.orb.isVisible()
    app.set_orb_visible(False)
    assert not app.orb.isVisible() and app.settings.show_orb is False
    app.set_orb_visible(True)
    assert app.orb.isVisible()
    app.quit()
    assert not app.orb.isVisible()
    assert app.brain_process is None
    app.quit()  # idempotent, never raises
