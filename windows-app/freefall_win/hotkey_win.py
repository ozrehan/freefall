"""Push-to-talk hotkey (default Ctrl+Space hold) + Esc-twice stop.

Two layers:

* :class:`HotkeyStateMachine` -- pure logic, unit-tested anywhere.
  Feed normalized key events; it emits "press" / "release" for the
  combo hold and "escape" / "escape_twice" for Esc handling.
* :class:`PushToTalkHotkey` -- Windows low-level keyboard hook
  (WH_KEYBOARD_LL via ctypes) feeding the state machine. Keys are
  never swallowed (Ctrl+Space still reaches the focused app, matching
  the macOS behaviour of observing rather than capturing), and injected
  input (the agent's own SendInput, accessibility tools) is ignored so
  the agent can never trigger its own push-to-talk. On non-Windows it
  is a no-op with ``available == False``.

Callbacks fire on the hook thread; a Qt shell must marshal to its UI
thread (queued signal) before touching widgets.
"""

from __future__ import annotations

import sys
import threading
import time

_MODIFIERS = {
    "ctrl": "ctrl", "control": "ctrl", "lctrl": "ctrl", "rctrl": "ctrl",
    "lcontrol": "ctrl", "rcontrol": "ctrl",
    "alt": "alt", "option": "alt", "lalt": "alt", "ralt": "alt",
    "shift": "shift", "lshift": "shift", "rshift": "shift",
    "win": "win", "cmd": "win", "meta": "win", "super": "win",
    "lwin": "win", "rwin": "win",
}
_KEY_ALIASES = {"esc": "escape", " ": "space", "spacebar": "space"}


def normalize_key(key: str) -> str:
    k = str(key).strip().lower()
    if k in _MODIFIERS:
        return _MODIFIERS[k]
    return _KEY_ALIASES.get(k, k)


def parse_combo(combo: str):
    """'ctrl+space' -> (frozenset({'ctrl'}), 'space'). Raises ValueError."""
    parts = [normalize_key(p) for p in str(combo).split("+") if p.strip()]
    if not parts:
        raise ValueError(f"empty hotkey combo {combo!r}")
    mods = frozenset(p for p in parts if p in {"ctrl", "alt", "shift", "win"})
    mains = [p for p in parts if p not in mods]
    if len(mains) != 1:
        raise ValueError(f"hotkey combo {combo!r} needs exactly one main key")
    return mods, mains[0]


class HotkeyStateMachine:
    """Combo hold/release + Esc-twice detection.

    ``feed(key, down, t)`` returns event names: "press" when the combo
    becomes fully held, "release" when the main key or any required
    modifier goes up while held, "escape" on each Esc press and
    "escape_twice" when two Esc presses land within ``esc_window_s``.
    Key auto-repeat (down while already down) is ignored. Extra
    modifiers beyond the combo do not block it (Ctrl+Shift+Space still
    counts as Ctrl+Space).
    """

    def __init__(self, combo="ctrl+space", esc_window_s=1.0):
        self.combo = combo
        self.mods, self.main = parse_combo(combo)
        self.esc_window_s = float(esc_window_s)
        self._down = set()
        self.active = False
        self._last_escape = None

    def feed(self, key, down, t=None) -> list[str]:
        if t is None:
            t = time.monotonic()
        k = normalize_key(key)
        events = []
        if down:
            if k in self._down:
                return events  # auto-repeat
            self._down.add(k)
            if k == "escape":
                events.append("escape")
                if self._last_escape is not None and t - self._last_escape <= self.esc_window_s:
                    events.append("escape_twice")
                    self._last_escape = None
                else:
                    self._last_escape = t
            if not self.active and self.main in self._down and self.mods <= self._down:
                self.active = True
                events.append("press")
        else:
            self._down.discard(k)
            if self.active and (k == self.main or k in self.mods):
                self.active = False
                events.append("release")
        return events

    def reset(self):
        self._down.clear()
        self.active = False
        self._last_escape = None


# --------------------------------------------------------------- Windows hook

_VK_NAMES = {
    0x11: "ctrl", 0xA2: "ctrl", 0xA3: "ctrl",
    0x12: "alt", 0xA4: "alt", 0xA5: "alt",
    0x10: "shift", 0xA0: "shift", 0xA1: "shift",
    0x5B: "win", 0x5C: "win",
    0x20: "space", 0x1B: "escape",
    0x0D: "return", 0x09: "tab",
}
_VK_NAMES.update({ord(c.upper()): c for c in "abcdefghijklmnopqrstuvwxyz"})
_VK_NAMES.update({ord(c): c for c in "0123456789"})
_VK_NAMES.update({0x70 + i: f"f{i + 1}" for i in range(12)})


class PushToTalkHotkey:
    """Global hold-to-talk hook. ``start()`` returns True when armed.

    ``on_press`` / ``on_release`` bracket the hold; ``on_escape`` fires
    per Esc press (clear drawings), ``on_escape_twice`` is the stop.
    """

    def __init__(self, on_press=None, on_release=None, combo="ctrl+space",
                 on_escape_twice=None, on_escape=None):
        self.on_press = on_press
        self.on_release = on_release
        self.on_escape_twice = on_escape_twice
        self.on_escape = on_escape
        self.machine = HotkeyStateMachine(combo)
        self.available = sys.platform == "win32"
        self.running = False
        self._thread = None
        self._thread_id = None
        self._hook = None
        self._callback = None  # keep the ctypes callback alive

    def _dispatch(self, events):
        callbacks = {
            "press": self.on_press,
            "release": self.on_release,
            "escape": self.on_escape,
            "escape_twice": self.on_escape_twice,
        }
        for event in events:
            fn = callbacks.get(event)
            if fn is not None:
                try:
                    fn()
                except Exception:
                    pass  # never let a UI callback break the hook chain

    def start(self) -> bool:
        if not self.available:
            return False
        if self.running:
            return True
        self._thread = threading.Thread(
            target=self._hook_thread, name="freefall-hotkey", daemon=True)
        self._thread.start()
        # Wait briefly for the hook to install so start() means armed.
        for _ in range(50):
            if self.running or not self._thread.is_alive():
                break
            time.sleep(0.01)
        return self.running

    def stop(self) -> None:
        if not self.available or self._thread is None:
            self.running = False
            return
        import ctypes

        if self._thread_id:
            WM_QUIT = 0x0012
            ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        self._thread.join(timeout=2.0)
        self._thread = None
        self._thread_id = None
        self.running = False
        self.machine.reset()

    def _hook_thread(self):  # pragma: no cover - Windows only
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._thread_id = kernel32.GetCurrentThreadId()

        WH_KEYBOARD_LL = 13
        WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
        WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0104, 0x0105
        LLKHF_INJECTED = 0x10

        class KBDLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [
                ("vkCode", wintypes.DWORD),
                ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        HOOKPROC = ctypes.CFUNCTYPE(
            ctypes.c_ssize_t, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t)
        user32.SetWindowsHookExW.argtypes = [
            ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = ctypes.c_void_p
        user32.CallNextHookEx.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t]
        user32.CallNextHookEx.restype = ctypes.c_ssize_t

        def proc(n_code, w_param, l_param):
            if n_code >= 0:
                info = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                # Ignore injected input: the agent must not trigger itself.
                if not (info.flags & LLKHF_INJECTED):
                    name = _VK_NAMES.get(info.vkCode)
                    if name is not None:
                        down = w_param in (WM_KEYDOWN, WM_SYSKEYDOWN)
                        up = w_param in (WM_KEYUP, WM_SYSKEYUP)
                        if down or up:
                            self._dispatch(self.machine.feed(name, down))
            # Never swallow: the focused app still gets Ctrl+Space/Esc.
            return user32.CallNextHookEx(self._hook, n_code, w_param, l_param)

        self._callback = HOOKPROC(proc)
        self._hook = user32.SetWindowsHookExW(
            WH_KEYBOARD_LL, self._callback, None, 0)
        if not self._hook:
            return
        self.running = True
        try:
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            user32.UnhookWindowsHookEx(self._hook)
            self._hook = None
            self.running = False
