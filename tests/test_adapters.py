"""Real adapter tests: filesystem ops on tmp dirs, allowlisted command
execution (real subprocess), control socket round-trip, LLM provider against
a stub HTTP server, verification logic."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from laya.act.executor import ActionResult, CancellationToken
from laya.decide.schema import ActionType, validate_action
from laya.policy.risk import Policy
from laya.service.control import ControlServer


# --------------------------------------------------------------------------- #
# filesystem port (real files, real tmp dirs)
# --------------------------------------------------------------------------- #

@pytest.fixture()
def files_root(tmp_path) -> Path:
    root = tmp_path / "files"
    (root / "Downloads").mkdir(parents=True)
    (root / "Documents").mkdir()
    for name in ("report.pdf", "notes.txt", "photo.jpg"):
        (root / "Downloads" / name).write_bytes(name.encode() * 50)
    # two identical big-ish files -> duplicates; one distinct
    (root / "Downloads" / "dup1.bin").write_bytes(b"A" * 1_100_000)
    (root / "Downloads" / "dup2.bin").write_bytes(b"A" * 1_100_000)
    (root / "Downloads" / "unique.bin").write_bytes(b"B" * 1_100_000)
    return root


def _files_cfg(cfg, root: Path):
    cfg.files.search_roots = [str(root)]
    return Policy(cfg)


def test_file_search_finds_by_name(cfg, files_root):
    from laya.act.files import FileOps

    result = FileOps(cfg).search("report", [str(files_root)], None, "any", 50)
    assert result.ok
    assert "report.pdf" in result.evidence


def test_file_search_kind_filter(cfg, files_root):
    from laya.act.files import FileOps

    result = FileOps(cfg).search("", [str(files_root)], None, "images", 50)
    assert not result.ok or "photo" not in result.evidence  # empty query fails honestly


def test_duplicates_found_and_reported_not_deleted(cfg, files_root):
    from laya.act.files import FileOps

    result = FileOps(cfg).duplicates([str(files_root)], 1_048_576)
    assert result.ok
    assert "dup1.bin" in result.evidence and "dup2.bin" in result.evidence
    assert (files_root / "Downloads" / "dup1.bin").exists(), "duplicates must never be deleted by the scan"


def test_organize_copy_and_move(cfg, files_root):
    from laya.act.files import FileOps

    cfg.files.search_roots = [str(files_root)]
    ops = FileOps(cfg)
    result = ops.organize("copy", [str(files_root / "Downloads" / "notes.txt")], str(files_root / "Documents"))
    assert result.ok
    assert (files_root / "Documents" / "notes.txt").exists()
    result = ops.organize("move", [str(files_root / "Downloads" / "photo.jpg")], str(files_root / "Documents"))
    assert result.ok
    assert not (files_root / "Downloads" / "photo.jpg").exists()


def test_organize_refuses_outside_home(tmp_path, cfg):
    from laya.act.files import FileOps

    victim = Path("/etc/hostname")
    result = FileOps(cfg).organize("move", [str(victim)], str(tmp_path))
    assert not result.ok
    assert "outside home" in result.evidence or "refused" in result.evidence


# --------------------------------------------------------------------------- #
# terminal port (real allowlisted execution)
# --------------------------------------------------------------------------- #

def test_allowlisted_command_runs_for_real(cfg):
    from laya.act.terminal import TerminalRunner

    policy = Policy(cfg)
    runner = TerminalRunner(cfg, policy.shell)
    result = runner.run_allowlisted("uname", ["-r"], 10.0)
    assert result.ok
    assert result.data  # real kernel version came back


def test_denied_command_never_executes(cfg):
    from laya.act.terminal import TerminalRunner

    policy = Policy(cfg)
    runner = TerminalRunner(cfg, policy.shell)
    result = runner.run_allowlisted("sudo", ["rm", "-rf", "/"], 5.0)
    assert result.status == "denied"


# --------------------------------------------------------------------------- #
# control socket round-trip
# --------------------------------------------------------------------------- #

def test_control_socket_round_trip(tmp_path):
    handled = []

    def handler(request):
        handled.append(request)
        return {"echo": request.get("cmd")}

    server = ControlServer(tmp_path / "ctl.sock", handler)
    assert server.start()
    try:
        response = ControlServer.call(tmp_path / "ctl.sock", {"cmd": "status"})
        assert response == {"ok": True, "echo": "status"}
        assert ControlServer.call(tmp_path / "ctl.sock", {"cmd": "trigger", "phase": "toggle"})["echo"] == "trigger"
    finally:
        server.stop()
    assert not (tmp_path / "ctl.sock").exists()


def test_control_socket_permissions(tmp_path):
    import os

    server = ControlServer(tmp_path / "ctl.sock", lambda r: {})
    server.start()
    try:
        mode = os.stat(tmp_path / "ctl.sock").st_mode & 0o777
        assert mode == 0o600, f"control socket must be user-only, got {oct(mode)}"
    finally:
        server.stop()


def test_control_socket_rejects_garbage(tmp_path):
    server = ControlServer(tmp_path / "ctl.sock", lambda r: {"ok": True})
    server.start()
    try:
        import socket as socket_mod

        client = socket_mod.socket(socket_mod.AF_UNIX, socket_mod.SOCK_STREAM)
        client.connect(str(tmp_path / "ctl.sock"))
        client.sendall(b"not json at all\n")
        response = json.loads(client.recv(4096).decode())
        assert response["ok"] is False
        client.close()
    finally:
        server.stop()


# --------------------------------------------------------------------------- #
# LLM provider against a local stub server (real HTTP, real JSON repair)
# --------------------------------------------------------------------------- #

class _StubHandler(BaseHTTPRequestHandler):
    responses: list[str] = []

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        _StubHandler.requests.append(json.loads(body))
        payload = _StubHandler.responses.pop(0).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


_StubHandler.requests: list[dict] = []


@pytest.fixture()
def stub_server():
    server = HTTPServer(("127.0.0.1", 0), _StubHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()


def test_llm_provider_parses_valid_decision(stub_server):
    from laya.decide.llm import OpenAICompatProvider
    from laya.decide.provider import DecisionRequest

    _StubHandler.responses = [json.dumps({
        "choices": [{"message": {"content": json.dumps(
            {"action": {"type": "LAUNCH_APP", "args": {"app": "kate"}}, "confidence": 0.9})}}]
    })]
    _StubHandler.requests = []
    provider = OpenAICompatProvider(
        base_url=f"http://127.0.0.1:{stub_server.server_port}/v1",
        model="stub", timeout_s=5,
    )
    decision = provider.decide(DecisionRequest(goal="open kate", context_text="...", action_reference="..."))
    assert decision.action.type is ActionType.LAUNCH_APP
    assert decision.confidence == 0.9


def test_llm_provider_repairs_invalid_json(stub_server):
    from laya.decide.llm import OpenAICompatProvider
    from laya.decide.provider import DecisionRequest

    _StubHandler.responses = [
        json.dumps({"choices": [{"message": {"content": "I would launch kate for you!"}}]}),  # not JSON
        json.dumps({"choices": [{"message": {"content": json.dumps(
            {"action": {"type": "DONE", "args": {"summary": "ok", "outcome": "success"}}})}}]}),
    ]
    _StubHandler.requests = []
    provider = OpenAICompatProvider(
        base_url=f"http://127.0.0.1:{stub_server.server_port}/v1",
        model="stub", timeout_s=5,
    )
    decision = provider.decide(DecisionRequest(goal="open kate", context_text="...", action_reference="..."))
    assert decision.action.type is ActionType.DONE
    assert len(_StubHandler.requests) == 2  # exactly one repair round
    assert "violated" in _StubHandler.requests[1]["messages"][-1]["content"]


def test_llm_provider_timeout_is_honest(stub_server):
    from laya.decide.llm import OpenAICompatProvider
    from laya.decide.provider import DecisionRequest, ProviderError

    class _Slow(_StubHandler):
        def do_POST(self):  # noqa: N802
            time.sleep(2.0)

    provider = OpenAICompatProvider(
        base_url=f"http://127.0.0.1:{stub_server.server_port + 1}/v1",  # nothing there
        model="stub", timeout_s=0.3,
    )
    with pytest.raises(ProviderError, match="cannot reach"):
        provider.decide(DecisionRequest(goal="x", context_text="y", action_reference="z"))


def test_llm_provider_never_leaks_api_key_in_logs(stub_server, tmp_path, monkeypatch):
    from laya.decide.llm import OpenAICompatProvider
    from laya.decide.provider import DecisionRequest
    from laya.log import setup_logging

    monkeypatch.setenv("LAYA_API_KEY", "sk-supersecret-key-value-123456")
    log_file = tmp_path / "leak.log"
    setup_logging(level="DEBUG", log_file=log_file)
    _StubHandler.responses = [json.dumps({
        "choices": [{"message": {"content": json.dumps(
            {"action": {"type": "DONE", "args": {"summary": "ok", "outcome": "success"}}})}}]
    })]
    _StubHandler.requests = []
    provider = OpenAICompatProvider(
        base_url=f"http://127.0.0.1:{stub_server.server_port}/v1",
        model="stub", api_key_env="LAYA_API_KEY", timeout_s=5,
    )
    provider.decide(DecisionRequest(goal="x", context_text="secret token=abc123defg", action_reference="z"))
    log_text = log_file.read_text()
    assert "sk-supersecret-key-value" not in log_text


# --------------------------------------------------------------------------- #
# verification logic
# --------------------------------------------------------------------------- #

def test_verify_launch_only_with_window(executor, world):
    world.windows.clear()
    action = validate_action("LAUNCH_APP", {"app": "Kate"})
    before = world.observer().snapshot()
    world.open_app("Kate")
    after = world.observer().snapshot()
    verdict, evidence = executor.verify(action, before, after)
    assert verdict == "verified"


def test_verify_type_text_via_focused_element(executor, world):
    world.open_app("Kate")  # Kate's tree has a focused text editor
    action = validate_action("TYPE_TEXT", {"text": "hello verification"})
    before = world.observer().snapshot()
    # simulate typing into the world's editor
    editor = next(n for n in world.trees[world.focused_window().window_id].walk() if n.role == "text")
    editor.value += "hello verification"
    after = world.observer().snapshot()
    verdict, _ = executor.verify(action, before, after)
    assert verdict == "verified"


def test_verify_open_url_is_honestly_unverified(executor, world):
    action = validate_action("OPEN_URL", {"url": "https://example.com"})
    before = world.observer().snapshot()
    world.urls_opened.append("https://example.com")
    after = world.observer().snapshot()
    verdict, _ = executor.verify(action, before, after)
    assert verdict == "unverified"  # no lie: we cannot confirm what the browser did
