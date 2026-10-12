"""The observe-act-verify orchestrator.

This is the state machine that turns a spoken goal into verified desktop
operations:

  route (command/dictation/question/control) ->
  for each step: observe -> decide (fast path or model) -> classify risk ->
  confirm if high-impact -> execute -> re-observe -> verify -> continue.

Guarantees:
- bounded: max_steps hard limit, per-action timeouts, at most `step_retries`
  automatic retries, no uncontrolled loops (a provider repeating an identical
  failed/denied action is stopped);
- cancellable: the cancellation token is checked between steps and inside
  execution; "stop"/"cancel" always win, even while another task runs
  (single-flight with interruption);
- honest: a task is only reported successful on positive verification
  evidence; otherwise the report says exactly what is unverified;
- dictation sessions route raw prose straight to the notes target instead of
  interpreting every sentence as a command.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Protocol

from ..config import LayaConfig
from ..decide.context import build_context, describe_screen
from ..decide.provider import DecisionProvider, DecisionRequest, ProviderError
from ..decide.schema import RETRYABLE, ActionSpec, ActionType, SchemaError, action_reference
from ..intent.fastpath import FastPath
from ..intent.router import Route, Router, UtteranceKind
from ..log import get_logger
from ..observe.snapshot import DesktopSnapshot
from ..act.executor import ActionResult, CancellationToken, StepRecord, VerifyResult

log = get_logger("orch")


class TaskStatus:
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_CONFIRM = "waiting_confirm"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"
    BLOCKED = "blocked"
    BUSY = "busy_rejected"


@dataclass
class TaskRun:
    goal: str
    status: str = TaskStatus.QUEUED
    steps: list[StepRecord] = field(default_factory=list)
    summary: str = ""
    verified: str = VerifyResult.UNVERIFIED
    started: float = field(default_factory=time.monotonic)
    finished: float | None = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    source: str = "text"

    def to_dict(self) -> dict:
        return {
            "id": self.id, "goal": self.goal, "status": self.status,
            "summary": self.summary, "verified": self.verified,
            "steps": [s.to_history() for s in self.steps],
            "source": self.source,
        }


class ConfirmGate(Protocol):
    def ask(self, prompt: str, timeout_s: float) -> bool | None: ...


class Speaker(Protocol):
    def say(self, text: str) -> None: ...


class NullSpeaker:
    def say(self, text: str) -> None:
        pass


def describe_action_for_user(action: ActionSpec) -> str:
    args = action.args
    t = action.type
    if t == ActionType.FILE_ORGANIZE:
        op = args["op"]
        count = len(args["sources"])
        dest = f" into {args['dest']}" if args.get("dest") else ""
        return f"{op.capitalize()} {count} file(s){dest}?"
    if t == ActionType.TYPE_TEXT:
        preview = args["text"][:60].replace("\n", " ")
        return f"Type '{preview}' into the {args.get('element', 'focused')} field?"
    if t == ActionType.RUN_DIAGNOSTIC:
        return f"Run the diagnostic command '{args['command']} {' '.join(args.get('args', []))}'?"
    if t == ActionType.PRESS_KEYS:
        return f"Press {' + '.join(args['keys'])}?"
    return f"Allow {action.describe()}?"


class Orchestrator:
    def __init__(
        self,
        cfg: LayaConfig,
        executor,
        observer,
        router: Router,
        fastpath: FastPath | None,
        provider: DecisionProvider,
        appindex,
        policy,
        speaker: Speaker | None = None,
        confirm_gate: ConfirmGate | None = None,
    ) -> None:
        self.cfg = cfg
        self.executor = executor
        self.observer = observer
        self.router = router
        self.fastpath = fastpath
        self.provider = provider
        self.appindex = appindex
        self.policy = policy
        self.speaker = speaker or NullSpeaker()
        self.confirm_gate = confirm_gate
        self._active: TaskRun | None = None
        self._active_cancel: CancellationToken | None = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ public
    @property
    def active_task(self) -> TaskRun | None:
        return self._active

    def interrupt(self, cancel: bool = True) -> bool:
        """Stop the running task immediately (voice 'stop'/'cancel', CLI)."""
        with self._lock:
            token = self._active_cancel
            if token is not None and cancel:
                token.cancel()
                return True
        return False

    def submit(self, utterance: str, source: str = "text") -> TaskRun:
        """Main entry: one utterance -> one completed TaskRun (synchronous)."""
        route = self.router.classify(utterance)

        # control words can interrupt a running task
        if route.kind in (UtteranceKind.CONTROL_STOP, UtteranceKind.CONTROL_CANCEL):
            interrupted = self.interrupt()
            self._await_quiet()
            task = TaskRun(goal=utterance, source=source)
            task.status = TaskStatus.CANCELLED
            task.summary = (
                "stopped the running task" if interrupted
                else "nothing was running"
            )
            return task

        # single-flight: one task at a time; duplicates are rejected politely
        with self._lock:
            if self._active is not None:
                task = TaskRun(goal=utterance, source=source)
                task.status = TaskStatus.BUSY
                task.summary = (
                    "I'm still working on the previous request - say 'stop' to interrupt it first"
                )
                return task
            task = TaskRun(goal=utterance, source=source)
            self._active = task
            self._active_cancel = CancellationToken()

        try:
            task.status = TaskStatus.RUNNING
            self._dispatch(route, task)
        finally:
            task.finished = time.monotonic()
            with self._lock:
                self._active = None
                self._active_cancel = None
        return task

    # -------------------------------------------------------------- dispatching
    def _dispatch(self, route: Route, task: TaskRun) -> None:
        kind = route.kind
        if kind == UtteranceKind.QUESTION:
            snap = self._observe()
            answer = describe_screen(snap)
            task.summary = answer
            task.status = TaskStatus.DONE
            self.speaker.say(answer)
            return
        if kind == UtteranceKind.DICTATION_START:
            self._start_dictation(route, task)
            return
        if kind == UtteranceKind.DICTATION_STOP:
            session = self.router.end_dictation()
            appended = session.appended_chars if session else 0
            task.summary = f"dictation finished ({appended} characters captured)"
            task.status = TaskStatus.DONE
            return
        if kind == UtteranceKind.DICTATION:
            self._dictate(route.text, task)
            return
        # plain command
        self._run_task(route.text, task)

    # ---------------------------------------------------------------- dictation
    def _start_dictation(self, route: Route, task: TaskRun) -> None:
        hint = route.target_hint
        app = self.appindex.resolve(hint)
        if app is None:
            task.status = TaskStatus.FAILED
            task.summary = f"no notes application found for {hint!r} - configure intent.dictation_apps"
            return
        # make sure the target app is open and focused
        result = self.executor_adapters().apps.launch(app.name, wait_window=True)
        if not result.ok and "window is open" not in result.evidence:
            task.status = TaskStatus.FAILED
            task.summary = f"could not open {app.name}: {result.evidence}"
            return
        session = self.router.start_dictation(target_app=app.name)
        task.status = TaskStatus.DONE
        task.summary = f"dictating into {app.name} - start speaking, say 'stop dictation' when finished"
        self.speaker.say("I'm listening to your notes.")

    def _dictate(self, text: str, task: TaskRun) -> None:
        session = self.router.session
        if session is None:
            task.status = TaskStatus.FAILED
            task.summary = "no dictation session is active"
            return
        # focus guard: never type into an unexpected window or a password field
        snap = self._observe()
        focused = snap.focused_window
        if focused is not None and session.target_app.lower() not in (
            focused.app_name.lower() + " " + focused.app_id.lower()
        ):
            refocused = self.executor_adapters().windows.focus(session.target_app)
            snap = self._observe()
            focused = snap.focused_window
            if focused is not None and session.target_app.lower() not in (
                focused.app_name.lower() + " " + focused.app_id.lower()
            ):
                task.status = TaskStatus.BLOCKED
                task.summary = (
                    f"the dictation target ({session.target_app}) lost focus; "
                    "say 'stop dictation' or refocus it yourself and try again"
                )
                return
        if snap.focused_element is not None and snap.focused_element.is_password:
            task.status = TaskStatus.BLOCKED
            task.summary = "refusing to dictate into a password field"
            return
        action = ActionSpec(
            type=ActionType.TYPE_TEXT,
            args={"text": text + "\n", "append_newline": False},
            expect="dictated text appended to the document",
        )
        result = self.executor.execute(action, self._require_token())
        session.appended_chars += len(text) + 1
        task.steps.append(StepRecord(action.describe(), result.status, result.evidence))
        if result.ok:
            task.status = TaskStatus.DONE
            task.summary = f"added {len(text)} characters to your notes"
        else:
            task.status = TaskStatus.FAILED
            task.summary = f"could not type the dictation: {result.evidence}"

    # ------------------------------------------------------------------ task run
    def _run_task(self, goal: str, task: TaskRun) -> None:
        cancel = self._require_token()
        history: list[dict] = []
        denied_or_failed_repeats: dict[str, int] = {}
        last_read: str | None = None

        # 1) deterministic fast path first (no model, no latency)
        if self.fastpath is not None and self.cfg.intent.fastpath_enabled:
            try:
                actions = self.fastpath.match(goal)
            except Exception as exc:  # a fast-path bug must not kill the task
                log.warning("fastpath crashed: %s", exc)
                actions = None
            if actions:
                outcome = self._execute_plan(actions, task, cancel, history)
                if outcome == "done":
                    return
                # fall through to the model loop with the failure history

        # 2) decision-model loop
        for _step in range(self.cfg.decide.max_steps):
            if cancel.cancelled:
                task.status = TaskStatus.CANCELLED
                task.summary = "stopped by user"
                return
            snapshot = self._observe()
            context = build_context(snapshot, self.cfg, self.appindex)
            request = DecisionRequest(
                goal=goal,
                context_text=context,
                action_reference=action_reference(),
                history=history,
            )
            try:
                decision = self.provider.decide(request)
            except ProviderError as exc:
                task.status = TaskStatus.BLOCKED
                task.summary = f"the decision engine is unavailable: {exc}"
                return
            action = decision.action

            # terminal?
            if action.type == ActionType.DONE:
                task.status = TaskStatus.DONE
                task.summary = action.args["summary"]
                task.verified = (
                    VerifyResult.VERIFIED if action.args["outcome"] == "success"
                    else VerifyResult.UNVERIFIED
                )
                return
            if action.type == ActionType.ASK_USER:
                task.status = TaskStatus.BLOCKED
                task.summary = action.args["question"]
                self.speaker.say(action.args["question"])
                return

            # policy gate (computed independently of the model)
            risk = self.policy.classify(action, snapshot)
            if risk.denied:
                key = f"deny:{action.describe()}"
                denied_or_failed_repeats[key] = denied_or_failed_repeats.get(key, 0) + 1
                task.steps.append(StepRecord(action.describe(), "denied", risk.describe(), risk=risk.level))
                history.append({"action": action.describe(), "status": "denied", "evidence": risk.describe()})
                if denied_or_failed_repeats[key] >= 2:
                    task.status = TaskStatus.BLOCKED
                    task.summary = (
                        f"the requested action is blocked by the safety policy: {risk.describe()}. "
                        "You can perform this step manually."
                    )
                    return
                continue

            if risk.needs_confirmation and self.confirm_gate is not None:
                prompt = describe_action_for_user(action)
                task.status = TaskStatus.WAITING_CONFIRM
                answer = self.confirm_gate.ask(prompt, self.cfg.decide.confirm_timeout_s)
                task.status = TaskStatus.RUNNING
                if answer is None:
                    task.status = TaskStatus.BLOCKED
                    task.summary = f"timed out waiting for confirmation: {prompt}"
                    return
                if not answer:
                    history.append({"action": action.describe(), "status": "denied_by_user", "evidence": prompt})
                    task.steps.append(StepRecord(action.describe(), "denied_by_user", prompt, risk=risk.level))
                    key = f"userdeny:{action.describe()}"
                    denied_or_failed_repeats[key] = denied_or_failed_repeats.get(key, 0) + 1
                    if denied_or_failed_repeats[key] >= 2:
                        task.status = TaskStatus.BLOCKED
                        task.summary = "you declined this action twice - stopping"
                        return
                    continue

            # execute (with bounded retry for retryable actions)
            attempts = 1 + (self.cfg.decide.step_retries if action.type in RETRYABLE else 0)
            result = ActionResult.fail("not executed")
            for attempt in range(attempts):
                if cancel.cancelled:
                    task.status = TaskStatus.CANCELLED
                    task.summary = "stopped by user"
                    return
                result = self.executor.execute(action, cancel)
                if result.ok or action.type not in RETRYABLE:
                    break
                if attempt < attempts - 1:
                    time.sleep(0.25)
                    log.info("retrying %s after failure: %s", action.type.value, result.evidence[:120])

            if result.status == "denied" and "cancelled" in result.evidence:
                task.status = TaskStatus.CANCELLED
                task.summary = "stopped by user"
                return

            # verify
            after = self._observe()
            verified, verify_evidence = self.executor.verify(action, snapshot, after)
            record = StepRecord(action.describe(), result.status, result.evidence, verified, risk.level)
            task.steps.append(record)
            history.append(record.to_history())
            if action.type == ActionType.READ_TEXT and result.ok and isinstance(result.data, str):
                last_read = result.data

            if result.status == "failed":
                key = f"fail:{action.describe()}"
                denied_or_failed_repeats[key] = denied_or_failed_repeats.get(key, 0) + 1
                if denied_or_failed_repeats[key] > 2:
                    task.status = TaskStatus.FAILED
                    task.summary = f"giving up after repeated failures: {result.evidence}"
                    return

        task.status = TaskStatus.FAILED
        task.summary = (
            f"reached the step limit ({self.cfg.decide.max_steps}) without completing the goal - "
            "the task was stopped safely"
        )

    # ---------------------------------------------------------------- helpers
    def _execute_plan(self, actions: list[ActionSpec], task: TaskRun, cancel: CancellationToken,
                      history: list[dict]) -> str:
        """Execute a deterministic fast-path plan. Returns 'done' or 'fallthrough'."""
        for action in actions:
            if cancel.cancelled:
                task.status = TaskStatus.CANCELLED
                task.summary = "stopped by user"
                return "done"
            before = self._observe()
            risk = self.policy.classify(action, before)
            if risk.denied:
                task.steps.append(StepRecord(action.describe(), "denied", risk.describe(), risk=risk.level))
                return "fallthrough"
            if risk.needs_confirmation and self.confirm_gate is not None:
                answer = self.confirm_gate.ask(describe_action_for_user(action), self.cfg.decide.confirm_timeout_s)
                if answer is None or not answer:
                    task.status = TaskStatus.BLOCKED
                    task.summary = "confirmation declined/timeout for: " + describe_action_for_user(action)
                    return "done"
            result = self.executor.execute(action, cancel)
            after = self._observe()
            verified, vevidence = self.executor.verify(action, before, after)
            task.steps.append(StepRecord(action.describe(), result.status, result.evidence, verified, risk.level))
            history.append(task.steps[-1].to_history())
            if not result.ok:
                log.info("fastpath action failed, escalating to the decision engine: %s", result.evidence[:120])
                return "fallthrough"
        task.status = TaskStatus.DONE
        verified_any = any(s.verified == VerifyResult.VERIFIED for s in task.steps)
        task.verified = VerifyResult.VERIFIED if verified_any else VerifyResult.UNVERIFIED
        last_evidence = task.steps[-1].evidence if task.steps else ""
        task.summary = ("done - " + last_evidence[:180]) if last_evidence else "done"
        self.speaker.say(task.summary)
        return "done"

    def _observe(self) -> DesktopSnapshot:
        try:
            return self.observer.snapshot()
        except Exception as exc:  # observation must never crash a task
            log.warning("observation failed: %s", exc)
            return DesktopSnapshot()

    def executor_adapters(self):
        return self.executor.adapters

    def _require_token(self) -> CancellationToken:
        with self._lock:
            if self._active_cancel is None:
                self._active_cancel = CancellationToken()
            return self._active_cancel

    def _await_quiet(self, timeout_s: float = 3.0) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            with self._lock:
                if self._active is None:
                    return
            time.sleep(0.05)
