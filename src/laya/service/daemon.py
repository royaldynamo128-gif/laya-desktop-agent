"""The Laya background daemon.

Lifecycle and behaviour:
- single instance (fcntl lock on state_dir/laya.lock);
- no windows, no notifications, no tray, no desktop widgets - silent;
- SIGTERM/SIGINT -> cancel active task, close audio/sockets, exit;
- health.json in the state dir is the quiet health check (pid, uptime,
  capabilities summary, active task) - `laya status` reads the live socket,
  `laya doctor` reads this file when the daemon is down;
- voice pipeline runs on worker threads; the orchestrator executes one task
  at a time (single-flight) on its own thread;
- KDE autostart is NEVER touched automatically - only `laya install
  --autostart` writes the autostart desktop file (explicit opt-in).
"""

from __future__ import annotations

import fcntl
import json
import os
import signal
import threading
import time
from pathlib import Path

from .. import __version__
from ..act.bundle import build_real_stack
from ..config import LayaConfig, load_config
from ..decide.provider import DecisionProvider, MockDecisionProvider
from ..feedback.speech import Speaker
from ..intent.appindex import AppIndex
from ..intent.fastpath import FastPath
from ..intent.router import Router
from ..log import get_logger, setup_logging
from ..orch.loop import NullSpeaker, Orchestrator, TaskRun, TaskStatus
from ..policy.risk import Policy
from ..stt.pipeline import UtterancePipeline
from ..stt.transcriber import Transcriber
from ..voice.capture import MicRecorder
from ..voice.hotkey import build_backend
from .control import ControlServer

log = get_logger("service.daemon")


class DaemonConfirmGate:
    """Confirmation over the control socket + optional spoken prompt.
    ask() blocks until `laya confirm yes|no`, a voice "yes/no", or timeout."""

    def __init__(self, speaker) -> None:
        self.speaker = speaker
        self._event = threading.Event()
        self._answer: bool | None = None
        self.pending_prompt: str | None = None

    def ask(self, prompt: str, timeout_s: float) -> bool | None:
        self._event.clear()
        self._answer = None
        self.pending_prompt = prompt
        self.speaker.say(f"Please confirm: {prompt} Say yes or no.")
        log.info("awaiting confirmation: %s", prompt)
        answered = self._event.wait(timeout_s)
        self.pending_prompt = None
        if not answered:
            return None
        return self._answer

    def resolve(self, answer: bool) -> bool:
        if self.pending_prompt is None:
            return False
        self._answer = answer
        self._event.set()
        return True


class LayaDaemon:
    def __init__(self, cfg: LayaConfig, provider: DecisionProvider | None = None,
                 transcriber: Transcriber | None = None) -> None:
        self.cfg = cfg
        self.started = time.time()
        self._lock_file = None
        self._stop = threading.Event()
        self.provider = provider
        self.transcriber = transcriber
        self.confirm_gate = DaemonConfirmGate(NullSpeaker())
        # built lazily so headless environments can still construct the daemon
        self.stack = None
        self.orchestrator: Orchestrator | None = None
        self.pipeline: UtterancePipeline | None = None
        self.control: ControlServer | None = None
        self.dbus_trigger = None
        self.speaker = None
        self.last_task: dict = {}

    # ------------------------------------------------------------------ start
    def acquire_single_instance(self) -> bool:
        self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        self._lock_file = open(self.cfg.state_dir / "laya.lock", "w")
        try:
            fcntl.flock(self._lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._lock_file.write(str(os.getpid()))
            self._lock_file.flush()
            return True
        except OSError:
            self._lock_file.close()
            self._lock_file = None
            return False

    def start(self) -> None:
        if self.cfg.service.single_instance and not self.acquire_single_instance():
            raise RuntimeError("another Laya daemon is already running (state lock held)")

        self.stack = build_real_stack(self.cfg)
        self.speaker = Speaker(self.cfg)
        self.confirm_gate.speaker = self.speaker
        provider = self.provider or self._build_provider()
        policy: Policy = self.stack["policy"]
        self.orchestrator = Orchestrator(
            cfg=self.cfg,
            executor=self.stack["executor"],
            observer=self.stack["observer"],
            router=Router(self.cfg),
            fastpath=FastPath(self.stack["appindex"]),
            provider=provider,
            appindex=self.stack["appindex"],
            policy=policy,
            speaker=self.speaker,
            confirm_gate=self.confirm_gate,
        )

        # voice pipeline (microphone optional: doctor reports its absence)
        transcriber = self.transcriber or self._build_transcriber()
        recorder = MicRecorder(self.cfg)
        self.pipeline = UtterancePipeline(
            self.cfg, recorder, transcriber,
            on_transcript=lambda text: self.submit_utterance(text, source="voice"),
        )

        self.write_health()
        self.control = ControlServer(self.cfg.control_socket_path, self.handle_command)
        self.control.start()

        # optional D-Bus trigger (KWin script callback) - never required
        from .dbus_trigger import DBusTriggerService

        self.dbus_trigger = DBusTriggerService(
            on_toggle=lambda: self.pipeline and self.pipeline.trigger("toggle")
        )
        self.dbus_trigger.start()

        if self.cfg.service.hotkey_listener:
            backend = build_backend(self.cfg)
            if backend.available():
                backend.start(
                    on_press=lambda: self.pipeline.trigger("press"),
                    on_release=lambda: self.pipeline.trigger("release"),
                )
                log.info("hotkey backend: %s (mode=%s)", backend.name, self.cfg.activation.mode)

        signal.signal(signal.SIGTERM, self._signal)
        signal.signal(signal.SIGINT, self._signal)
        log.info("Laya %s daemon ready (pid %d) - silent background mode", __version__, os.getpid())
        self.write_health()
        self._health_thread = threading.Thread(target=self._health_loop, daemon=True)
        self._health_thread.start()

    def _build_provider(self) -> DecisionProvider:
        choice = self.cfg.decide.provider
        if choice == "mock":
            return MockDecisionProvider()
        if choice == "jev":
            from ..decide.jev import JevProvider

            return JevProvider(
                base_url=self.cfg.decide.base_url,
                api_key_env=self.cfg.decide.api_key_env,
                timeout_s=self.cfg.decide.timeout_s,
            )
        from ..decide.llm import OpenAICompatProvider

        return OpenAICompatProvider(
            base_url=self.cfg.decide.base_url,
            model=self.cfg.decide.model,
            api_key_env=self.cfg.decide.api_key_env,
            timeout_s=self.cfg.decide.timeout_s,
            temperature=self.cfg.decide.temperature,
        )

    def _build_transcriber(self) -> Transcriber:
        if self.cfg.stt.backend == "mock":
            from ..stt.transcriber import MockTranscriber

            return MockTranscriber()
        from ..stt.whisper_local import FasterWhisperTranscriber

        return FasterWhisperTranscriber(self.cfg)

    # ------------------------------------------------------------------ loop
    def run_forever(self) -> None:
        try:
            while not self._stop.is_set():
                time.sleep(0.5)
        finally:
            self.shutdown()

    def _signal(self, signum, frame) -> None:
        log.info("received signal %d - shutting down", signum)
        self._stop.set()

    def _health_loop(self) -> None:
        while not self._stop.is_set():
            self.write_health()
            time.sleep(10)

    def write_health(self) -> None:
        active = self.orchestrator.active_task if self.orchestrator else None
        health = {
            "version": __version__,
            "pid": os.getpid(),
            "uptime_s": round(time.time() - self.started, 1),
            "active_task": active.to_dict() if active else None,
            "last_task": self.last_task,
            "mode": self.cfg.activation.mode,
            "provider": self.cfg.decide.provider,
            "stt": self.cfg.stt.backend,
        }
        path = self.cfg.health_file_path
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(health, indent=2), encoding="utf-8")
        except OSError as exc:
            log.debug("health write failed: %s", exc)

    # ---------------------------------------------------------------- commands
    def submit_utterance(self, text: str, source: str) -> dict:
        assert self.orchestrator is not None

        def run() -> None:
            task = self.orchestrator.submit(text, source=source)
            self.last_task = task.to_dict()
            log.info("task %s: %s -> %s (%s)", task.id, task.goal[:80], task.status, task.summary[:120])

        threading.Thread(target=run, daemon=True, name="laya-task").start()
        return {"ok": True, "submitted": text[:100]}

    def handle_command(self, request: dict) -> dict:
        cmd = request.get("cmd", "")
        if cmd == "health" or cmd == "status":
            active = self.orchestrator.active_task if self.orchestrator else None
            return {
                "ok": True,
                "version": __version__,
                "pid": os.getpid(),
                "uptime_s": round(time.time() - self.started, 1),
                "active_task": active.to_dict() if active else None,
                "last_task": self.last_task,
                "pending_confirmation": self.confirm_gate.pending_prompt,
            }
        if cmd == "stop":
            self._stop.set()
            return {"ok": True, "stopping": True}
        if cmd == "trigger":
            phase = request.get("phase", "toggle")
            result = self.pipeline.trigger(phase) if self.pipeline else "no-pipeline"
            return {"ok": True, "result": result}
        if cmd == "say":
            text = str(request.get("text", "")).strip()
            if not text:
                return {"ok": False, "error": "empty text"}
            return self.submit_utterance(text, source="text")
        if cmd == "confirm":
            decision = str(request.get("decision", "")).lower()
            if decision not in ("yes", "no"):
                return {"ok": False, "error": "decision must be yes|no"}
            resolved = self.confirm_gate.resolve(decision == "yes")
            return {"ok": resolved, "pending": self.confirm_gate.pending_prompt}
        return {"ok": False, "error": f"unknown command {cmd!r}"}

    # ------------------------------------------------------------------ stop
    def shutdown(self) -> None:
        log.info("shutting down")
        if self.orchestrator:
            self.orchestrator.interrupt()
        if self.control:
            self.control.stop()
        if self._lock_file:
            try:
                fcntl.flock(self._lock_file, fcntl.LOCK_UN)
                self._lock_file.close()
            except OSError:
                pass
        try:
            (self.cfg.state_dir / "laya.lock").unlink(missing_ok=True)
        except OSError:
            pass
        self.write_health()
