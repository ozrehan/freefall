# Freefall for Windows — parity spec

Goal: the macOS Freefall app experience, on Windows, for a Windows user.
Same brain, same protocol, same safety model. Different shell.

## Architecture choice

**PySide6 shell + existing Python brain (`freefall serve`) + protocol client
in pure Python**, reusing the brain's own command parser
(`freefall.commands`), event planner (`freefall.act.events`) and Windows
SendInput backend (`freefall.act.windows`).

Why not the Rust client (`clients/windows`) as the engine? It is a strong
headless engine (Graphics Capture, UIA, background acting, hooks, MSI), but
it has no GUI, no voice, no confirmations (auto-denied), Drive refused, and
building/iterating it needs a Rust + MSVC toolchain on the user's laptop.
The Python path installs with one double-click on a machine that already has
Python 3.12, and every line is testable headlessly. The Rust engine remains
the upgrade path for Background/UIA acting; the shell speaks the same
protocol either way.

Why not rewrite the brain? The brain is the product: planner, safety gate,
STT, Live, instant commands. It already supports Windows semantics
(`platform:"windows"`, Ctrl shortcuts, Win key). Reuse, don't fork.

## Feature parity: macOS app → Windows app

| macOS app | Windows app | Notes |
|---|---|---|
| Menu-bar icon + popover | System-tray icon + flyout window | Tray has no text label; "Screen → Provider" indicator lives in flyout + tooltip |
| Hold ⌃Space to talk | Hold Ctrl+Space (WH_KEYBOARD_LL hook, press+release) | RegisterHotKey has no key-up; low-level hook used |
| Companion orb (Drop) states idle/listening/thinking/working/waiting/paused/error/done | Same states, frameless always-on-top orb + label pill + Stop | No overlay over UAC secure desktop / lock screen (impossible on Windows) |
| Speech bubble for `say` replies | Same bubble + answer card in flyout | |
| Confirmation pill, countdown, timeout = No | Confirmation dialog, countdown, timeout = No | |
| Modes: Dry-run / Background / Drive / Guide | Same 4 modes in UI | Background acting via UIA is Rust-engine territory; Python shell refuses acting lines in Background with a clear error instead of faking it (see Gaps) |
| Esc twice stops everything | Same (hook + brain nack `escape`) | Elevated foreground window can block hooks (UIPI) — disclosed |
| User input takeover in Drive | Brain-side + stop button; held keys released | Full takeover hook parity is Rust-engine; shell releases held input on stop |
| Onboarding: agent/key, disclosure gate, permissions, voice | Same flow; permissions step becomes mic-privacy + UIPI/elevated-window explanation | No TCC prompts on Windows |
| Keychain key storage | DPAPI-encrypted key store (`%APPDATA%\Freefall\keys.json`) | Keys only ever passed to brain as child env |
| Model picker (OpenRouter/OpenAI/Anthropic/Gemini/DeepSeek/Local/Demo) | Same provider list + model field | |
| Settings: General/Voice/Models/Safety/Shortcuts/Privacy/About | Same tabs | Launch-at-login via registry Run key |
| History with steps + clocks | History list with tasks, steps, result; replay = re-run in Dry-run | |
| Spoken replies (AVSpeech / OpenAI) | SAPI voice on Windows (optional, off by default) | Voice catalogue differs |
| Push-to-talk STT (cloud/local/on-device) | Cloud STT via brain (`--stt gemini:…` default for Gemini key); local/on-device via brain config | Mic streamed 24 kHz PCM16, same as Mac |
| Live mode (always-on voice+screen) | Live toggle wired to `live.start/stop`, transcripts in flyout, voice playback | Needs realtime provider key; preview, same as Mac |
| Private mode (one app only) | Not in Python shell v1 — whole-screen only, disclosed in Privacy tab | Rust engine has it; faking it would be a lie |
| Password-field masking | Brain gate + confirmations; frame masking needs UIA (Rust engine) | Disclosed, not faked |
| Draw/Guide ink overlay | Guide mode points via orb + label; full draw grammar not advertised to brain | Brain sends point/ink v1 only |
| Brain auto-start + owner-proof handshake | Same: shell spawns `freefall serve` on loopback with owner token, verifies HMAC proof before sending anything | |
| Update check (signed manifest) | Not in v1; About shows version + repo link | |
| Doctor/health checks | Doctor panel: Python, key present, mic, brain reachable, display | |

## Safety model (unchanged from upstream)

- Brain safety gate decides allow/confirm/block per command line.
- Confirmations on by default; timeout = No.
- Drive mode needs explicit consent toggle in Safety settings.
- Dry-run and Guide post no input, enforced client-side.
- Owner-token handshake: only the shell that spawned the brain can drive it;
  keys never cross the socket, argv, or logs.
- Esc twice stops; Stop button stops; held keys/buttons released on stop.

## Install / run (user)

1. Unzip `freefall-windows.zip`.
2. Double-click `SETUP_WINDOWS.bat` once (creates `.venv`, installs brain +
   PySide6 + voice deps, per-package import checks, single-instance lock so
   double-launch cannot corrupt the install).
3. Double-click `Freefall.bat` (or the desktop shortcut setup creates).
4. Onboarding: pick provider, paste API key, accept disclosure.
5. Hold **Ctrl+Space**, speak, release. Or type in the flyout.

## Honest gaps vs macOS

- Background mode acting (UIA) and Private mode: Rust engine only; shell
  refuses rather than fakes.
- Password-field frame masking: needs UIA; not in shell v1.
- Overlay cannot cover UAC/lock/exclusive-fullscreen.
- Elevated (admin) windows cannot be clicked/typed into unless Freefall
  itself runs elevated (UIPI) — same class of limit as macOS TCC, different
  mechanism.
- Unsigned app: SmartScreen may warn on first run.
- Live mode and voice quality depend on provider key/model entitlements.

## Testing

- Unit tests: settings/keystore, protocol framing + owner proof, hotkey
  state machine, executor mode enforcement, orb state machine, audio helpers.
- End-to-end harness (`windows-app/harness/`): real brain `serve` with fake
  provider + fake capture + recording backend, executing typed tasks,
  voice-file pipeline, dry-run, live dispatch, Esc stop, orb transitions.
- Real SendInput clicking, real mic, global hotkey on the Victus: only the
  laptop can prove those.
