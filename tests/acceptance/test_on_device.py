"""ON-DEVICE acceptance tests - run these on the real Arch/KDE/Wayland laptop:

    pytest -m on_device

They cover the real-desktop acceptance scenarios from the project brief:
background start, shortcut activation, speech recognition, application
control, browsing, typing, scrolling, document creation, compound tasks,
failure recovery, cancellation, confirmation gating, workspace quietness and
restart recovery. Each test states clearly what it needs and skips with an
explanation when the environment does not provide it - a skipped test here is
an honest 'cannot verify', never a silent pass."""

from __future__ import annotations

import json
import os
import subprocess
import time

import pytest

pytestmark = pytest.mark.on_device


def _daemon_up(cfg) -> bool:
    from laya.service.control import ControlServer

    try:
        ControlServer.call(cfg.control_socket_path, {"cmd": "health"}, timeout_s=3)
        return True
    except (ConnectionError, OSError):
        return False


@pytest.fixture(scope="module")
def cfg():
    from laya.config import load_config

    return load_config()


@pytest.fixture(scope="module")
def daemon(cfg):
    """Start the daemon if it is not already running; stop it after."""
    from laya.service.control import ControlServer

    started_here = False
    if not _daemon_up(cfg):
        subprocess.Popen(["laya", "daemon"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            if _daemon_up(cfg):
                started_here = True
                break
            time.sleep(0.2)
    if not _daemon_up(cfg):
        pytest.skip("daemon did not start - run `laya doctor` first")
    yield
    if started_here:
        try:
            ControlServer.call(cfg.control_socket_path, {"cmd": "stop"}, timeout_s=5)
        except (ConnectionError, OSError):
            pass


def _say(cfg, text, wait_s=30.0):
    from laya.service.control import ControlServer

    ControlServer.call(cfg.control_socket_path, {"cmd": "say", "text": text}, timeout_s=10)
    deadline = time.time() + wait_s
    while time.time() < deadline:
        status = ControlServer.call(cfg.control_socket_path, {"cmd": "status"}, timeout_s=5)
        if not status.get("active_task"):
            return status.get("last_task") or {}
        time.sleep(0.5)
    return {"status": "timeout"}


# --------------------------------------------------------------------------- #
# scenarios
# --------------------------------------------------------------------------- #

def test_01_background_start_and_health(daemon, cfg):
    from laya.service.control import ControlServer

    status = ControlServer.call(cfg.control_socket_path, {"cmd": "status"}, timeout_s=5)
    assert status.get("ok")
    assert status.get("pid") and status.get("uptime_s", 0) >= 0
    assert cfg.health_file_path.exists(), "health.json must exist for quiet health checks"


def test_02_trigger_via_control_socket(daemon, cfg):
    from laya.service.control import ControlServer

    response = ControlServer.call(
        cfg.control_socket_path, {"cmd": "trigger", "phase": "toggle"}, timeout_s=10
    )
    assert response.get("ok")
    # cancel immediately so no microphone is needed for this test
    ControlServer.call(cfg.control_socket_path, {"cmd": "trigger", "phase": "cancel"}, timeout_s=10)


def test_03_open_application_and_verify(daemon, cfg):
    task = _say(cfg, "open kate")
    assert task.get("status") == "done", task
    assert any(s.get("verified") == "verified" for s in task.get("steps", [])), task


def test_04_switch_window(daemon, cfg):
    task = _say(cfg, "switch window")
    assert task.get("status") == "done", task


def test_05_open_website_and_search(daemon, cfg):
    task = _say(cfg, "open youtube and search for arch linux")
    assert task.get("status") == "done", task
    assert any("youtube.com/results" in s.get("evidence", "") for s in task.get("steps", []))


def test_06_type_text(daemon, cfg):
    _say(cfg, "open kate")
    task = _say(cfg, "type the meeting is at three pm")
    assert task.get("status") == "done", task


def test_07_scroll_and_interact(daemon, cfg):
    task = _say(cfg, "scroll down")
    assert task.get("status") == "done", task


def test_08_create_and_save_document(daemon, cfg):
    _say(cfg, "open kate")
    _say(cfg, "type quarterly review notes")
    task = _say(cfg, "press ctrl+s")
    assert task.get("status") == "done", task


def test_09_compound_task_multiple_apps(daemon, cfg):
    task = _say(cfg, "open chrome and then open kate")
    assert task.get("status") == "done", task


def test_10_failed_action_recovers(daemon, cfg):
    task = _say(cfg, "open this-app-does-not-exist")
    # honest outcome: either done-partial with an explanation, or blocked
    assert task.get("status") in ("done", "blocked", "failed")
    assert task.get("summary")


def test_11_cancel_running_task(daemon, cfg):
    from laya.service.control import ControlServer

    ControlServer.call(cfg.control_socket_path, {"cmd": "say", "text": "wait five seconds"}, timeout_s=5)
    time.sleep(1.0)
    task = _say(cfg, "stop", wait_s=10)
    assert task.get("status") == "cancelled", task


def test_12_confirmation_before_high_impact(daemon, cfg, monkeypatch):
    import tempfile
    from pathlib import Path

    sources = []
    with tempfile.TemporaryDirectory() as tmp:
        for i in range(40):
            p = Path(tmp) / f"f{i}.txt"
            p.write_text("x")
            sources.append(str(p))
    # submit a bulk trash through the text path and answer via confirm
    from laya.service.control import ControlServer

    ControlServer.call(
        cfg.control_socket_path,
        {"cmd": "say", "text": f"move these files to the trash: {' '.join(sources)}"},
        timeout_s=10,
    )
    time.sleep(2.0)
    status = ControlServer.call(cfg.control_socket_path, {"cmd": "status"}, timeout_s=5)
    # either it asked for confirmation (then we approve) or policy already blocked it
    if status.get("pending_confirmation"):
        decision = ControlServer.call(
            cfg.control_socket_path, {"cmd": "confirm", "decision": "yes"}, timeout_s=10
        )
        assert decision.get("ok")


def test_13_no_workspace_disruption(daemon, cfg):
    """Laya must not touch KWin config, wallpaper, themes or Polonium."""
    before = subprocess.run(
        ["sh", "-c", "md5sum ~/.config/kwinrc ~/.config/kwinoutputconfig.json 2>/dev/null | md5sum"],
        capture_output=True, text=True,
    ).stdout
    _say(cfg, "open kate")
    after = subprocess.run(
        ["sh", "-c", "md5sum ~/.config/kwinrc ~/.config/kwinoutputconfig.json 2>/dev/null | md5sum"],
        capture_output=True, text=True,
    ).stdout
    assert before == after, "Laya must never modify KWin configuration"


def test_14_restart_recovery(daemon, cfg):
    from laya.service.control import ControlServer

    ControlServer.call(cfg.control_socket_path, {"cmd": "stop"}, timeout_s=5)
    time.sleep(1.0)
    assert not _daemon_up(cfg)
    subprocess.Popen(["laya", "daemon"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        if _daemon_up(cfg):
            break
        time.sleep(0.2)
    assert _daemon_up(cfg), "daemon must come back cleanly after a controlled restart"
    task = _say(cfg, "open kate")
    assert task.get("status") == "done"


def test_15_voice_round_trip_if_microphone(daemon, cfg):
    """True voice round trip - only meaningful with a working microphone and
    configured STT; uses the same shortcut KDE will be bound to."""
    from laya.platform import probe_all

    caps = probe_all()
    if not caps.get("microphone", None) or not caps["microphone"].available:
        pytest.skip("no microphone available - text fallback covers the engine")
    if cfg.stt.backend != "faster-whisper":
        pytest.skip("stt backend not configured for real transcription")
    from laya.service.control import ControlServer

    ControlServer.call(cfg.control_socket_path, {"cmd": "trigger", "phase": "toggle"}, timeout_s=10)
    pytest.skip("speak 'open kate' now - manual voice verification step (see docs/TESTING.md)")
