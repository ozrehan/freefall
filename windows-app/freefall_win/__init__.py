"""Freefall Windows core: pure Python, no Qt imports.

The PySide6 shell (separate worker) builds on these modules:

* settings_store -- Settings dataclass + atomic JSON store
* keystore -- DPAPI-encrypted API keys (0600 file fallback off Windows)
* protocol_client -- brain WebSocket session (owner proof, frame pump,
  command acks, confirm/stop)
* executor_adapter -- command lines -> SendInput, per mode
* capture -- primary-monitor JPEG frames (mss + Pillow), FakeCapture
* brain_process -- launch/stop the Python brain child process
* hotkey_win -- Ctrl+Space push-to-talk hook + Esc-twice
* single_instance -- named mutex / pid lockfile guard

Imports are lazy so ``import freefall_win`` never pulls in websockets,
mss or Pillow.
"""

__version__ = "0.1.0"

_LAZY = {
    "Settings": "settings_store",
    "SettingsStore": "settings_store",
    "BrainClient": "protocol_client",
    "CommandExecutor": "executor_adapter",
    "RecordingBackend": "executor_adapter",
    "ScreenCapture": "capture",
    "FakeCapture": "capture",
    "BrainProcess": "brain_process",
    "PushToTalkHotkey": "hotkey_win",
    "HotkeyStateMachine": "hotkey_win",
}

__all__ = ["__version__", *_LAZY]


def __getattr__(name):
    module_name = _LAZY.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    return getattr(importlib.import_module(f".{module_name}", __name__), name)
