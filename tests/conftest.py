"""Shared fixtures: isolated config, app fixtures, fake world, orchestrator."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

# make src/laya importable without installation
SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from laya.config import LayaConfig, load_config  # noqa: E402
from laya.decide.provider import MockDecisionProvider  # noqa: E402
from laya.intent.fastpath import FastPath  # noqa: E402
from laya.intent.router import Router  # noqa: E402
from laya.orch.loop import NullSpeaker, Orchestrator  # noqa: E402
from laya.policy.risk import Policy  # noqa: E402
from laya.act.executor import ActionExecutor  # noqa: E402

from fakes.desktop import FakeWorld, write_desktop_fixtures  # noqa: E402


@pytest.fixture()
def cfg(tmp_path, monkeypatch) -> LayaConfig:
    """Fully isolated config: state/data/config under the test tmp dir."""
    config = LayaConfig()
    # keep logs silent unless LAYA_TEST_LOG is set
    import os

    config.general.log_level = os.environ.get("LAYA_TEST_LOG", "WARNING")
    return config


@pytest.fixture()
def apps_dir(tmp_path) -> Path:
    return write_desktop_fixtures(tmp_path / "applications")


@pytest.fixture()
def world(apps_dir) -> FakeWorld:
    return FakeWorld(apps_dir)


@pytest.fixture()
def executor(cfg, world) -> ActionExecutor:
    return ActionExecutor(cfg, world.adapters(cfg))


@pytest.fixture()
def policy(cfg) -> Policy:
    return Policy(cfg)


@pytest.fixture()
def orchestrator(cfg, world, policy) -> Orchestrator:
    def build(provider_script=None, confirm_gate=None):
        provider = MockDecisionProvider(script=provider_script or [])
        return Orchestrator(
            cfg=cfg,
            executor=ActionExecutor(cfg, world.adapters(cfg)),
            observer=world.observer(),
            router=Router(cfg),
            fastpath=FastPath(world.appindex),
            provider=provider,
            appindex=world.appindex,
            policy=policy,
            speaker=NullSpeaker(),
            confirm_gate=confirm_gate,
        )

    return build


@pytest.fixture()
def loaded_config(tmp_path, monkeypatch):
    """Config loaded through the real TOML path."""
    config_file = tmp_path / "laya.toml"
    config_file.write_text(
        '[general]\nlog_level = "DEBUG"\n\n[decide]\nprovider = "mock"\nmax_steps = 3\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    return load_config(config_file)
