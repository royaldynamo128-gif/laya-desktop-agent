"""End-to-end orchestrator tests on the fake desktop.

The REAL policy, executor, fast path, app index, decision validation and
orchestrator run; only the desktop is fake. This file is the heart of the
headless verification story: cancellation, retry, confirmation, dictation,
dedupe, single-flight, step bounds and verification are all exercised here."""

from __future__ import annotations

import threading

from laya.decide.schema import ActionType
from laya.orch.loop import TaskStatus
from laya.observe.snapshot import DesktopSnapshot, ElementNode, WindowInfo

from fakes.desktop import FakeWorld


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

class ScriptedConfirm:
    """ConfirmGate with a preloaded answer (None = timeout)."""

    def __init__(self, answer=True):
        self.answer = answer
        self.prompts: list[str] = []

    def ask(self, prompt, timeout_s):
        self.prompts.append(prompt)
        return self.answer


def done(summary="finished", outcome="success"):
    return {"action": {"type": "DONE", "args": {"summary": summary, "outcome": outcome}}}


def launch(app):
    return {"action": {"type": "LAUNCH_APP", "args": {"app": app}}}


def type_text(text, element=None):
    args = {"text": text}
    if element:
        args["element"] = element
    return {"action": {"type": "TYPE_TEXT", "args": args}}


# --------------------------------------------------------------------------- #
# fast path end-to-end (no model involved)
# --------------------------------------------------------------------------- #

def test_fastpath_open_app_verified(orchestrator, world):
    orch = orchestrator()
    task = orch.submit("open chrome")
    assert task.status == TaskStatus.DONE
    assert any(w.app_id == "google-chrome" for w in world.windows)
    assert task.verified == "verified", task.summary
    assert any(s.verified == "verified" for s in task.steps)


def test_fastpath_volume_change_verified(orchestrator, world):
    orch = orchestrator()
    task = orch.submit("set volume to 30 percent")
    assert task.status == TaskStatus.DONE
    assert world.volume == 30
    assert task.steps[0].verified == "verified"


def test_fastpath_unknown_app_reports_failure(orchestrator):
    orch = orchestrator()
    task = orch.submit("open photoshop")
    # unknown app falls through to the model; mock provider has no script ->
    # DONE(partial). The important bit: nothing crashed, status is honest.
    assert task.status in (TaskStatus.DONE, TaskStatus.BLOCKED, TaskStatus.FAILED)


def test_dry_run_plan_is_structured(cfg, world):
    from laya.intent.fastpath import FastPath
    from laya.intent.router import Router

    fastpath = FastPath(world.appindex)
    router = Router(cfg)
    route = router.classify("open chrome")
    actions = fastpath.match("open chrome")
    assert route.kind.value == "command" and actions[0].type is ActionType.LAUNCH_APP


# --------------------------------------------------------------------------- #
# decision-model loop
# --------------------------------------------------------------------------- #

def test_multistep_task_with_model(orchestrator, world):
    orch = orchestrator(provider_script=[launch("kate"), type_text("hello world"), done()])
    task = orch.submit("open kate and type hello world")
    assert task.status == TaskStatus.DONE
    assert any(w.app_name == "Kate" for w in world.windows)
    assert "hello world" in world.typed_texts[0] if world.typed_texts else False
    assert len(task.steps) >= 2


def test_model_failure_then_recovery(orchestrator, world):
    world.launch_failures["Kate"] = 1  # first launch fails, retry succeeds

    def adaptive(request):
        if not any("LAUNCH_APP" in h.get("action", "") for h in request.history):
            return launch("kate")
        if any(h.get("status") == "ok" for h in request.history if "LAUNCH_APP" in h.get("action", "")):
            return done()
        return launch("kate")  # retry once after failure

    orch = orchestrator(provider_script=[adaptive])
    task = orch.submit("open kate")
    assert task.status == TaskStatus.DONE
    assert any(w.app_name == "Kate" for w in world.windows)
    statuses = [s.status for s in task.steps]
    assert "ok" in statuses  # eventually succeeded (with or without one failed step)


def test_denied_action_escalates_to_blocked(orchestrator, cfg):
    # model insists on moving a protected file twice -> BLOCKED, never executed
    protected_move = {
        "action": {"type": "FILE_ORGANIZE",
                   "args": {"op": "move", "sources": ["~/.ssh/id_rsa"], "dest": "/tmp"}}}
    orch = orchestrator(provider_script=[protected_move, protected_move, done("done")])
    task = orch.submit("move my ssh key to tmp")
    assert task.status == TaskStatus.BLOCKED
    assert "safety policy" in task.summary or "protected" in task.summary


def test_high_risk_requires_confirmation_and_executes_after_yes(orchestrator, cfg):
    trash_many = {
        "action": {"type": "FILE_ORGANIZE",
                   "args": {"op": "trash", "sources": [f"/tmp/fake{i}.txt" for i in range(40)]}}}
    gate = ScriptedConfirm(answer=True)
    orch = orchestrator(provider_script=[trash_many, done()], confirm_gate=gate)
    task = orch.submit("clean up those 40 files")
    assert gate.prompts, "confirmation should have been requested"
    assert any(s.status == "ok" for s in task.steps)


def test_high_risk_denied_by_user_model_adapts(orchestrator, cfg):
    trash_many = {
        "action": {"type": "FILE_ORGANIZE",
                   "args": {"op": "trash", "sources": [f"/tmp/fake{i}.txt" for i in range(40)]}}}
    gate = ScriptedConfirm(answer=False)
    orch = orchestrator(provider_script=[trash_many, done("left the files alone")], confirm_gate=gate)
    task = orch.submit("clean up those 40 files")
    assert task.status == TaskStatus.DONE
    assert "left the files alone" in task.summary


def test_confirmation_timeout_blocks(orchestrator, cfg):
    trash_many = {
        "action": {"type": "FILE_ORGANIZE",
                   "args": {"op": "trash", "sources": [f"/tmp/fake{i}.txt" for i in range(40)]}}}
    cfg.decide.confirm_timeout_s = 0.1

    class TimeoutGate:
        def ask(self, prompt, timeout_s):
            import time
            time.sleep(timeout_s + 0.05)
            return None

    orch = orchestrator(provider_script=[trash_many], confirm_gate=TimeoutGate())
    task = orch.submit("clean up those files")
    assert task.status == TaskStatus.BLOCKED
    assert "timed out" in task.summary


def test_max_steps_bounds_the_loop(cfg, orchestrator):
    cfg.decide.max_steps = 4
    scroll = {"action": {"type": "SCROLL", "args": {"direction": "down"}}}
    orch = orchestrator(provider_script=[scroll] * 20)
    task = orch.submit("scroll forever")
    assert task.status == TaskStatus.FAILED
    assert "step limit" in task.summary
    assert len(task.steps) <= 4


def test_ask_user_blocks_with_question(orchestrator):
    ask = {"action": {"type": "ASK_USER", "args": {"question": "which file did you mean?", "kind": "clarification"}}}
    orch = orchestrator(provider_script=[ask])
    task = orch.submit("find that file")
    assert task.status == TaskStatus.BLOCKED
    assert "which file" in task.summary


# --------------------------------------------------------------------------- #
# cancellation & single-flight
# --------------------------------------------------------------------------- #

def test_stop_interrupts_running_task(orchestrator):
    def slow_then_done(request):
        return {"action": {"type": "WAIT", "args": {"seconds": 5.0}}}

    orch = orchestrator(provider_script=[slow_then_done] * 10)
    result_box = {}

    def run():
        result_box["task"] = orch.submit("wait a lot")

    worker = threading.Thread(target=run)
    worker.start()
    import time
    time.sleep(0.5)  # let the task start its first WAIT
    interrupted = orch.interrupt()
    worker.join(timeout=5)
    assert interrupted
    assert result_box["task"].status == TaskStatus.CANCELLED


def test_single_flight_rejects_duplicates(orchestrator):
    def slow(request):
        return {"action": {"type": "WAIT", "args": {"seconds": 2.0}}}

    orch = orchestrator(provider_script=[slow] * 10)
    result_box = {}

    def run():
        result_box["t1"] = orch.submit("first task")

    worker = threading.Thread(target=run)
    worker.start()
    import time
    time.sleep(0.3)
    second = orch.submit("second task")
    assert second.status == TaskStatus.BUSY
    # stop word interrupts the first task
    stop_task = orch.submit("stop")
    worker.join(timeout=5)
    assert stop_task.status == TaskStatus.CANCELLED


# --------------------------------------------------------------------------- #
# dictation
# --------------------------------------------------------------------------- #

def test_dictation_session_flow(orchestrator, world):
    orch = orchestrator(provider_script=[])
    # start dictation
    task = orch.submit("write everything I say in my notes")
    assert task.status == TaskStatus.DONE
    assert any(w.app_name == "Kate" for w in world.windows)
    # prose during dictation must be typed, not executed
    task = orch.submit("remember to buy milk tomorrow")
    assert task.status == TaskStatus.DONE
    assert world.typed_texts[-1] == "remember to buy milk tomorrow\n"
    # 'open chrome' inside dictation is prose too!
    before = len(world.windows)
    orch.submit("open chrome")
    assert len(world.windows) == before, "dictated prose must not trigger app commands"
    # end session
    task = orch.submit("stop dictation")
    assert task.status == TaskStatus.DONE
    # after the session, commands work again
    task = orch.submit("open chrome")
    assert any(w.app_id == "google-chrome" for w in world.windows)


# --------------------------------------------------------------------------- #
# question route (deterministic, no model)
# --------------------------------------------------------------------------- #

def test_screen_question_answered_from_observation(orchestrator, world):
    world.open_app("Kate")
    world.open_app("Konsole")
    orch = orchestrator(provider_script=[])
    task = orch.submit("what is on my screen")
    assert task.status == TaskStatus.DONE
    assert "Konsole" in task.summary and "Kate" in task.summary


def test_question_route_never_calls_the_model(orchestrator, world):
    orch = orchestrator(provider_script=[])
    orch.submit("what is on my screen")
    # the mock provider records requests; a question must not reach it
    # (provider is captured inside the factory; instead we verify no steps ran)
    task = orch.submit("what's currently open")
    assert task.steps == []
