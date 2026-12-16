"""Windows backend pure-logic tests: run on any OS, no Win32 calls.

The SendInput structures and coordinate/key mapping are plain data until
WindowsBackend is constructed, so they can be verified on macOS/Linux CI.
Live injection itself is only proven on a real Windows machine.
"""

from freefall.act import windows
from freefall.act.keys import KEY_CODES


def test_normalize_absolute_corners_and_center():
    # Single 1920x1080 display at origin.
    assert windows.normalize_absolute(0, 0, 0, 0, 1920, 1080) == (0, 0)
    assert windows.normalize_absolute(1919, 1079, 0, 0, 1920, 1080) == (65535, 65535)
    cx, cy = windows.normalize_absolute(960, 540, 0, 0, 1920, 1080)
    assert 32000 < cx < 33500
    assert 32000 < cy < 33500


def test_normalize_absolute_virtual_screen_offset_and_clamp():
    # Second monitor to the left: virtual screen starts at x=-1920.
    assert windows.normalize_absolute(-1920, 0, -1920, 0, 3840, 1080) == (0, 0)
    # Out-of-range points clamp instead of wrapping.
    assert windows.normalize_absolute(-5000, 99999, 0, 0, 1920, 1080) == (0, 65535)
    # Degenerate span never divides by zero.
    assert windows.normalize_absolute(5, 5, 0, 0, 1, 1) == (0, 0)


def test_every_canonical_key_has_a_windows_vk():
    # "fn" is the one exception: Windows has no generic Fn virtual-key code
    # (it is handled in laptop firmware), so the backend raises a clear
    # "unavailable key on Windows" error for it instead of faking a mapping.
    missing = sorted(set(KEY_CODES) - set(windows.VK_NAMES))
    assert missing == ["fn"], f"keys with no Windows VK mapping: {missing}"


def test_mouse_input_masks_wheel_data_to_dword():
    inp = windows._mouse_input(windows.MOUSEEVENTF_WHEEL, data=-120)
    assert inp.mi.mouseData == (-120) & 0xFFFFFFFF
    assert inp.mi.dwExtraInfo == windows.OUR_TAG


def test_key_input_carries_tag_and_flags():
    inp = windows._key_input(vk=0x0D, scan=0x1C, flags=windows.KEYEVENTF_KEYUP)
    assert inp.ki.wVk == 0x0D
    assert inp.ki.dwFlags == windows.KEYEVENTF_KEYUP
    assert inp.ki.dwExtraInfo == windows.OUR_TAG
