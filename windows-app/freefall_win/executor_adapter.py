"""Execute brain command lines on Windows, mode by mode.

Wraps the brain package's own parser/planner (``freefall.commands``,
``freefall.act.events``, ``freefall.act.mapping``) and its SendInput
backend (``freefall.act.windows.WindowsBackend``), so the Windows shell
plans exactly the events the macOS client and the CLI plan.

Mode contract (mirrors app/Sources/FreefallClient/Executor.swift):

* ``dry-run``  -- plan, post NOTHING, ack ok with ``observed.planned``.
* ``guide``    -- show verbs (point/drawings) ack ok via ``overlay``;
  anything that acts is refused, ok=False,
  ``guide_mode: Guide never acts; point, circle or say instead``
  (the macOS client's refusal; the brain also refuses these first).
* ``background`` -- no UIA target in v1, so acting verbs are refused with
  error ``background_needs_target``. say/done/note/task/point/inspect/
  wait and drawings still ack ok. Nothing is posted, ever.
* ``drive``    -- plan and post each OSEvent to the backend
  (WindowsBackend/SendInput on win32; a RecordingBackend elsewhere, so
  Linux tests see exactly what would be posted).

``open`` is handled here (URL/folder/app name); ``copy`` is an error in
acting modes (clipboard picture copy is not implemented in v1 -- the
brain sends the cropped PNG with the command, a later version can put it
on the clipboard). Element lines (``press #N``) cannot parse without an
accessibility table, which this client does not advertise, so they ack
``bad_command``.

The brain package is imported lazily; :func:`ensure_brain_importable`
puts the repo's ``src/`` (sibling of ``windows-app/``) on ``sys.path``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

MODES = ("dry-run", "background", "drive", "guide")

GUIDE_REFUSAL = "guide_mode: Guide never acts; point, circle or say instead"
BACKGROUND_REFUSAL = "Background mode cannot open apps yet. Switch to Drive mode to let Freefall act."
COPY_REFUSAL = "copy_failed: clipboard copy is not implemented in the Windows client yet"

# Verbs that never post input in any mode.
_NOOP_VERBS = {"say", "done", "note", "task", "inspect"}
# Background v1 allow-list (task spec) plus show/draw verbs, which only
# draw on the overlay and post nothing.
_BACKGROUND_OK = _NOOP_VERBS | {"wait", "point_at"}
# Fallback if the brain package cannot be imported (kept in sync with
# freefall.commands.GUIDE_VERBS / SHOW_VERBS).
_FALLBACK_SHOW = {
    "point_at", "el_point", "box", "circle", "ellipse", "line", "arrow",
    "highlight", "stroke", "step", "label", "card", "text", "pen",
    "marker", "erase", "clear", "answer",
}
_FALLBACK_GUIDE = _NOOP_VERBS | {"wait"} | _FALLBACK_SHOW

_brain = None  # cached (commands, events, mapping) modules


def ensure_brain_importable() -> Path | None:
    """Put the repo ``src/`` on sys.path so ``import freefall`` works.

    ``FREEFALL_BRAIN_SRC`` overrides the location (packaged installs).
    Returns the directory added/found, or None when not found (an
    installed ``freefall`` package may still import).
    """
    candidates = []
    override = os.environ.get("FREEFALL_BRAIN_SRC")
    if override:
        candidates.append(Path(override).expanduser())
    # windows-app/freefall_win/executor_adapter.py -> repo root is parents[2]
    candidates.append(Path(__file__).resolve().parents[2] / "src")
    for cand in candidates:
        if (cand / "freefall" / "__init__.py").is_file():
            if str(cand) not in sys.path:
                sys.path.insert(0, str(cand))
            return cand
    return None


def _load_brain():
    global _brain
    if _brain is None:
        ensure_brain_importable()
        from freefall import commands
        from freefall.act import events, mapping

        _brain = (commands, events, mapping)
    return _brain


class RecordingBackend:
    """Backend that records events instead of posting them (tests/Linux)."""

    name = "recording"

    def __init__(self):
        self.events = []

    def post(self, event) -> None:
        self.events.append(event)


def _default_open(target: str):
    """Open a URL, folder/file path or app name. Returns (kind, opened_app).

    Raises FileNotFoundError when nothing matches. No shell is involved.
    Scripts/installers are refused even by path: ``open`` is for apps,
    folders and links, not for running arbitrary code files.
    """
    text = target.strip()
    parsed = urlparse(text)
    if parsed.scheme in ("http", "https", "mailto"):
        if sys.platform == "win32":
            os.startfile(text)  # noqa: S606 - validated scheme above
        else:
            import webbrowser

            if not webbrowser.open(text):
                raise FileNotFoundError(text)
        return "url" if parsed.scheme != "mailto" else "draft", None
    if parsed.scheme and len(parsed.scheme) > 1 and "://" in text:
        raise FileNotFoundError(text)  # unknown scheme: refuse

    expanded = os.path.expandvars(os.path.expanduser(text))
    path = Path(expanded)
    if path.exists():
        if path.is_file() and path.suffix.lower() in {
            ".bat", ".cmd", ".ps1", ".vbs", ".js", ".msi", ".scr", ".com", ".jar",
        }:
            raise FileNotFoundError(text)
        if sys.platform == "win32":
            os.startfile(str(path))  # noqa: S606 - existing local path
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)], close_fds=True)
        else:
            subprocess.Popen(["xdg-open", str(path)], close_fds=True)
        if path.is_dir():
            return "folder", None
        return "app", path.stem

    # App name: resolve on PATH (with .exe on Windows), never via a shell.
    exe = shutil.which(text) or (shutil.which(text + ".exe") if sys.platform == "win32" else None)
    if exe:
        subprocess.Popen([exe], close_fds=True)
        return "app", Path(exe).stem
    raise FileNotFoundError(text)


class CommandExecutor:
    """Runs one command line per :meth:`execute_line` call.

    ``backend`` defaults to WindowsBackend on win32 (created lazily on
    first Drive post) and RecordingBackend elsewhere. ``display_origin``
    / ``display_size`` describe the captured display in physical pixels
    when a command carries no display dict. ``opener`` is injectable for
    tests: ``opener(target) -> (kind, opened_app|None)``.
    """

    def __init__(self, backend=None, display_origin=(0, 0), display_size=(1920, 1080), opener=None):
        self._explicit_backend = backend
        self._windows_backend = None
        self._recording_backend = RecordingBackend()
        self.display_origin = tuple(display_origin)
        self.display_size = tuple(display_size)
        self._opener = opener or _default_open
        self._lock = threading.Lock()
        self._held = None  # freefall.act.events.HeldState, lazily built
        self._held_posted = False  # held keys/button were really posted (drive)

    # -------------------------------------------------------------- backend
    @property
    def backend(self):
        if self._explicit_backend is not None:
            return self._explicit_backend
        if sys.platform == "win32":
            if self._windows_backend is None:
                ensure_brain_importable()
                from freefall.act.windows import WindowsBackend

                self._windows_backend = WindowsBackend()
            return self._windows_backend
        return self._recording_backend

    @property
    def held(self):
        if self._held is None:
            _, events, _ = _load_brain()
            self._held = events.HeldState()
        return self._held

    def held_names(self) -> list[str]:
        if self._held is None:
            return []
        names = list(self._held.keys)
        if self._held.button:
            names.append(f"mouse:{self._held.button}")
        return names

    def release_all(self) -> list[str]:
        """Let go of every held key/button. Returns what was released.

        Events are posted only when the hold was really posted (Drive);
        a dry-run hold is just forgotten. Safe to call anytime.
        """
        with self._lock:
            return self._release_all_locked()

    def _release_all_locked(self) -> list[str]:
        if self._held is None:
            return []
        names = self.held_names()
        if not names:
            self._held_posted = False
            return []
        _, events, _ = _load_brain()
        planned = events.release_all(self._held)
        if self._held_posted:
            for ev in planned:
                try:
                    self.backend.post(ev)
                except Exception:
                    pass  # releasing must never raise into a stop path
        self._held_posted = False
        return names

    # ----------------------------------------------------------------- main
    def execute_line(self, line, mode, frame_w, frame_h, display=None):
        """Run one brain command line.

        Returns ``(ok, error, observed)``: ``error`` is None on success,
        ``observed`` is a JSON-able dict for the command ack (always
        carries ``via``). Never raises for a bad line or a failed post.
        """
        with self._lock:
            try:
                return self._execute(line, mode, frame_w, frame_h, display)
            except Exception as exc:  # a client bug must ack, not hang the brain
                return False, f"bad_command: {type(exc).__name__}: {exc}", {"via": "none"}

    def _execute(self, line, mode, frame_w, frame_h, display):
        if mode not in MODES:
            return False, f"bad_command: unknown mode {mode!r}", {"via": "none"}
        commands, events, mapping_mod = _load_brain()
        guide_verbs = getattr(commands, "GUIDE_VERBS", _FALLBACK_GUIDE)
        show_verbs = getattr(commands, "SHOW_VERBS", _FALLBACK_SHOW)

        width = int(frame_w) if frame_w else None
        height = int(frame_h) if frame_h else None
        parsed = commands.parse_line(str(line), width=width, height=height)
        if parsed is None:  # blank/prose: nothing to do, not an error
            return True, None, {"via": "noop"}
        if isinstance(parsed, commands.Rejected):
            return False, f"bad_command: {parsed.reason}", {"via": "none"}
        cmd = parsed
        verb = cmd.verb

        # Show verbs only draw on the overlay: ok in every mode, no input.
        if verb in show_verbs:
            observed = {"via": "overlay", "verb": verb}
            for key in ("x", "y", "label"):
                if key in cmd.args:
                    observed[key] = cmd.args[key]
            return True, None, observed

        if mode == "guide" and verb not in guide_verbs:
            return False, GUIDE_REFUSAL, {"via": "none"}

        if verb in _NOOP_VERBS:
            return True, None, {"via": "noop"}

        if verb == "wait":
            ms = int(cmd.args.get("ms", 0))
            if mode in ("drive", "background"):
                time.sleep(min(ms, 10_000) / 1000.0)
                return True, None, {"via": "noop"}
            return True, None, {"via": "dry-run" if mode == "dry-run" else "noop",
                                "planned": [f"sleep({ms}ms)"]}

        if mode == "background":
            # _NOOP/wait/show already returned; everything left acts.
            return False, BACKGROUND_REFUSAL, {"via": "none"}

        if verb == "open":
            return self._open(cmd.args.get("text", ""), mode)

        if verb == "copy":
            if mode == "dry-run":
                return True, None, {"via": "dry-run", "copied": "picture"}
            return False, COPY_REFUSAL, {"via": "none"}

        # Acting verbs: move/click/double/drag/scroll/type/press/hold/release.
        mapping = self._mapping(mapping_mod, width, height, display)
        if verb in getattr(commands, "POINTER", set()) and mapping is None:
            return False, "no_frame_mapping", {"via": "none"}
        try:
            planned = events.plan_events(cmd, mapping, self.held)
        except ValueError:
            return False, "no_frame_mapping", {"via": "none"}

        if mode == "dry-run":
            # Held state was mutated by planning, matching the mac client;
            # nothing is posted and release_all() will not post either.
            return True, None, {
                "via": "dry-run",
                "planned": [ev.describe() for ev in planned],
            }

        # drive
        try:
            for ev in planned:
                self.backend.post(ev)
        except Exception as exc:
            self._release_all_locked()
            return False, f"{type(exc).__name__}: {exc}", {"via": "hid-events"}
        if self.held_names():
            self._held_posted = True
        elif verb == "release":
            self._held_posted = False
        return True, None, {"via": "hid-events" if planned else "noop"}

    def _mapping(self, mapping_mod, width, height, display):
        if not width or not height:
            return None
        if isinstance(display, dict) and display.get("width_pt") and display.get("height_pt"):
            origin = display.get("origin") or (0, 0)
            return mapping_mod.Mapping(
                shot_w=width,
                shot_h=height,
                origin_x=float(origin[0]),
                origin_y=float(origin[1]),
                width_pt=float(display["width_pt"]),
                height_pt=float(display["height_pt"]),
                display_id=int(display.get("id", 0)),
            )
        return mapping_mod.Mapping(
            shot_w=width,
            shot_h=height,
            origin_x=float(self.display_origin[0]),
            origin_y=float(self.display_origin[1]),
            width_pt=float(self.display_size[0]),
            height_pt=float(self.display_size[1]),
            display_id=1,
        )

    def _open(self, target: str, mode: str):
        if mode == "dry-run":
            kind = "url" if urlparse(target.strip()).scheme in ("http", "https", "mailto") else "app"
            return True, None, {"via": "dry-run", "open": kind}
        # guide/background never reach here (refused above).
        try:
            kind, opened_app = self._opener(target)
        except FileNotFoundError:
            return False, "open_not_found", {"via": "none"}
        except OSError as exc:
            return False, f"open_not_found: {exc}", {"via": "none"}
        observed = {"via": "workspace", "open": kind}
        if opened_app:
            observed["opened_app"] = str(opened_app)
        return True, None, observed
