# Freefall for Windows

The Freefall app for Windows: system tray, hold **Ctrl+Space** and talk,
companion orb, Dry-run / Background / Drive / Guide modes, same brain and
safety gate as the macOS app. See [SPEC.md](SPEC.md) for the parity map and
honest gaps.

## Install (one double-click)

From the repo root:

1. Double-click **`SETUP_WINDOWS.bat`** once. It creates `.venv`, installs
   the brain + app shell, checks every package import, and adds a desktop
   shortcut. Run it only once at a time — it locks against double-launch.
2. Double-click **`Freefall.bat`** (or the Freefall desktop shortcut).
3. Onboarding: choose your provider/model, paste your API key (stored
   DPAPI-encrypted on your PC, never in the repo), accept the disclosure.
4. Hold **Ctrl+Space**, speak your task, release. Or click the tray icon
   and type. **Esc twice** stops everything at any time.

Start in **Dry-run** to see the plan, then enable **Drive** in
Settings → Safety when you want it to actually click and type. Confirmations
stay on by default: risky actions ask first, timeout means No.

## Layout

- `freefall_win/` — app shell (PySide6) + pure-Python core (protocol
  client, executor adapter, capture, brain process, hotkey, keystore).
- `tests/` — unit tests (core + UI logic), headless.
- `harness/run_harness.py` — end-to-end: real brain with scripted provider,
  typed/voice/guide/live/Esc-stop tasks through the app code paths.

## Test

```text
PYTHONPATH=src:windows-app python -m pytest windows-app/tests -q
PYTHONPATH=src:windows-app python windows-app/harness/run_harness.py
```
