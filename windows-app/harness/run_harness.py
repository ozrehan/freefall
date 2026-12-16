"""End-to-end harness: run real tasks through the Windows app code paths.

Starts the real Python brain (`freefall serve`) with the scripted fake
provider and fake STT, connects the real protocol client with a fake
capture source and a recording input backend, and executes representative
tasks: typed dry-run planning, guide mode, live-mode instant command
dispatch, push-to-talk voice pipeline (PCM chunks -> STT -> task),
confirmation flow, Esc stop, and orb state transitions.

Run:  PYTHONPATH=src:windows-app python windows-app/harness/run_harness.py
Exit code 0 only if every task completes as expected.
"""

from __future__ import annotations

import asyncio
import math
import os
import struct
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "windows-app"))

from freefall_win.brain_process import BrainProcess  # noqa: E402
from freefall_win.capture import FakeCapture  # noqa: E402
from freefall_win.executor_adapter import CommandExecutor, RecordingBackend  # noqa: E402
from freefall_win.orb import OrbStateMachine  # noqa: E402
from freefall_win.protocol_client import BrainClient  # noqa: E402
from freefall_win.settings_store import Settings  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


class EventLog:
    def __init__(self):
        self.events: list[dict] = []
        self.cond = asyncio.Condition()

    async def __call__(self, event: dict) -> None:
        async with self.cond:
            self.events.append(event)
            self.cond.notify_all()

    def types(self) -> list[str]:
        return [e.get("type", "?") for e in self.events]

    def find(self, type_: str) -> list[dict]:
        return [e for e in self.events if e.get("type") == type_]

    async def wait_for(self, pred, timeout=30.0, what="event"):
        deadline = time.monotonic() + timeout
        async with self.cond:
            while True:
                for e in self.events:
                    if pred(e):
                        return e
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError(f"timed out waiting for {what}; saw {self.types()}")
                await asyncio.wait_for(self.cond.wait(), left)


def task_done(e: dict) -> bool:
    return e.get("type") == "task.updated" and (e.get("data") or {}).get("state") in ("done", "stopped")


async def run_session(brain: BrainProcess, token: str, mode: str, backend: RecordingBackend,
                      confirmations=True):
    log = EventLog()
    executor = CommandExecutor(backend=backend)
    client = BrainClient(
        url=brain.url,
        owner_token=token,
        session_data={
            "mode": mode,
            "modes": ["dry-run", "background", "drive", "guide"],
            "displays": [{"id": 1, "width_pt": 1280, "height_pt": 720, "scale": 1.0, "origin": [0, 0]}],
            "confirmations": confirmations,
            "drive_consent": True,
        },
        on_event=log,
        executor=executor,
        capture_source=FakeCapture(1280, 720) if False else FakeCapture(width=1280, height=720),
    )
    await client.connect()
    return client, log


def pcm_tone(seconds=1.0, rate=24000, freq=440.0) -> bytes:
    frames = int(seconds * rate)
    return b"".join(
        struct.pack("<h", int(12000 * math.sin(2 * math.pi * freq * i / rate)))
        for i in range(frames)
    )


async def main() -> int:
    script = (
        'say "Opening Chrome and searching for the meaning of hi."\n'
        "press cmd\n"
        "wait 300\n"
        'type "chrome"\n'
        "press return\n"
        "wait 300\n"
        'type "meaning of hi"\n'
        "press return\n"
        'done "Searched for the meaning of hi."\n'
    )
    with tempfile.TemporaryDirectory() as tmp:
        script_file = Path(tmp) / "script.txt"
        script_file.write_text(script, encoding="utf-8")
        settings = Settings(
            provider_spec="fake:scripted",
            decider_spec="local",
            stt_spec="fake:open chrome and search the meaning of hi",
            stt_language="en",
        )
        brain = BrainProcess(
            sys.executable, REPO, settings, {},
            port=18765,
            log_path=Path(tmp) / "brain.log",
            env_extra={"FREEFALL_FAKE_SCRIPT_FILE": str(script_file),
                       "FREEFALL_ALLOW_SCRIPTED_DRIVE": "1"},
        )
        token = brain.start()
        try:
            ready = brain.wait_ready(timeout=20)
            check("brain starts and listens", ready, brain.log_tail(3).replace("\n", " | "))

            # 1. Typed task, dry-run planning (exact task Rehan tried).
            backend = RecordingBackend()
            client, log = await run_session(brain, token, "dry-run", backend)
            check("owner proof verified", client.owner_verified)
            await client.send_text_task("open chrome and search the meaning of hi")
            ev = await log.wait_for(task_done, what="dry-run task done")
            cmds = [c.get("line") for e in log.find("computer.commands")
                    for c in (e.get("data") or {}).get("cmds", [])]
            check("typed dry-run task completes", ev["data"]["state"] == "done",
                  f"commands={cmds}")
            check("dry-run posts no input", len(backend.events) == 0,
                  f"backend events={len(backend.events)}")
            says = [ (e.get("data") or {}).get("text") for e in log.find("say")]
            check("say reply delivered", any(says), f"say={says}")
            await client.close()

            # 2. Guide mode: acting lines refused client-side, nothing posted.
            backend = RecordingBackend()
            client, log = await run_session(brain, token, "guide", backend)
            await client.send_text_task("open chrome and search the meaning of hi")
            ev = await log.wait_for(task_done, what="guide task end")
            check("guide mode posts no input", len(backend.events) == 0,
                  f"state={ev['data']['state']} backend events={len(backend.events)}")
            await client.close()

            # 3. Live (drive) dispatch: instant command, no model call.
            backend = RecordingBackend()
            client, log = await run_session(brain, token, "drive", backend)
            await client.send_text_task("scroll down")
            ev = await log.wait_for(task_done, what="instant drive task done")
            kinds = [getattr(e, "kind", "?") for e in backend.events]
            check("live drive dispatch posts input to backend",
                  ev["data"]["state"] == "done" and len(backend.events) > 0,
                  f"events={kinds}")
            await client.close()

            # 3b. Drive typed task end-to-end (the exact task Rehan tried):
            # Win key -> type chrome -> Enter -> type query -> Enter, in order.
            backend = RecordingBackend()
            client, log = await run_session(brain, token, "drive", backend,
                                            confirmations=False)
            await client.send_text_task("open chrome and search the meaning of hi")
            ev = await log.wait_for(task_done, what="drive typed task done")
            described = [e.describe() for e in backend.events]
            expected = ["key_down(cmd", "key_up(cmd", "unicode('chrome')",
                        "key_down(return", "key_up(return",
                        "unicode('meaning of hi')",
                        "key_down(return", "key_up(return"]
            # Scripted provider may replay its script on a second turn;
            # the first full sequence must dispatch in exact order.
            order_ok = len(described) >= len(expected) and all(
                d.startswith(e) for d, e in zip(described, expected))
            check("drive typed task dispatches Win/type/Enter in order",
                  ev["data"]["state"] == "done" and order_ok,
                  f"events={described}")
            await client.close()

            # 4. Push-to-talk voice pipeline: PCM chunks -> fake STT -> task.
            backend = RecordingBackend()
            client, log = await run_session(brain, token, "dry-run", backend)
            pcm = pcm_tone(1.2)
            for i in range(0, len(pcm), 4800):
                await client.send_audio_chunk(pcm[i:i + 4800])
            await client.end_audio()
            ev = await log.wait_for(task_done, timeout=40, what="voice task done")
            titles = [(e.get("data") or {}).get("title") for e in log.find("task.updated")]
            check("voice pipeline completes task", ev["data"]["state"] == "done",
                  f"titles={titles}")
            await client.close()

            # 5. Esc stop mid-task.
            backend = RecordingBackend()
            client, log = await run_session(brain, token, "dry-run", backend)
            await client.send_text_task("open chrome and search the meaning of hi")
            await log.wait_for(lambda e: e.get("type") == "computer.commands",
                               what="first command")
            await client.stop(scope="escape")
            ev = await log.wait_for(
                lambda e: e.get("type") == "task.updated"
                and (e.get("data") or {}).get("state") == "stopped",
                timeout=15, what="stopped task")
            check("Esc stop stops the task", ev["data"]["state"] == "stopped")
            await client.close()
        finally:
            brain.stop()
            check("brain exits with app", brain.poll() is not None, f"exit={brain.poll()}")

    # 6. Orb state transitions (pure logic).
    orb = OrbStateMachine()
    seq = ["listening", "thinking", "working", "waiting", "working", "done"]
    ok = all(orb.transition(s) for s in seq)
    check("orb transitions idle->listening->thinking->working->waiting->working->done",
          ok and orb.state == "done", f"history={[h[0] for h in orb.history]}")

    # 7. Mode defaults: never silently Background.
    from freefall_win.app import session_data
    check("mode migration background->dry-run/drive",
          Settings.from_dict({"mode": "background"}).mode == "dry-run"
          and Settings.from_dict({"mode": "background", "drive_consent": True}).mode == "drive")
    check("session drive without consent downgrades to dry-run",
          session_data(Settings(mode="drive", drive_consent=False))["mode"] == "dry-run")

    # 8. Orb hide / auto-hide / quit (offscreen Qt).
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        from PySide6.QtWidgets import QApplication
        from freefall_win.orb import OrbWidget
        qt = QApplication.instance() or QApplication([])
        orb = OrbWidget()
        orb.set_auto_hide(True, idle_hide_s=2.0)
        orb.show_companion()
        orb.set_state("idle")
        orb._last_activity -= 10.0
        orb._on_tick()
        auto_hidden = not orb.isVisible()
        orb.set_state("working")
        returned = orb.isVisible()
        orb.hide_companion(user=True)
        orb.set_state("working")
        stayed_hidden = not orb.isVisible()
        check("orb auto-hides idle, returns for task, user-hide sticks",
              auto_hidden and returned and stayed_hidden)
        orb.close()
    except Exception as exc:  # PySide6 missing in some envs
        check("orb auto-hides idle, returns for task, user-hide sticks", False, str(exc))

    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} harness checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
