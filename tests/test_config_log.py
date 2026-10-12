"""Config loading/validation and log redaction tests."""

from __future__ import annotations

import logging

import pytest

from laya.config import ConfigError, LayaConfig, load_config
from laya.log import get_logger, redact_text, register_secret, setup_logging


def test_defaults_are_valid():
    cfg = LayaConfig()
    from laya.config import validate

    validate(cfg)  # should not raise
    assert cfg.activation.mode == "toggle"
    assert cfg.policy.trash_not_delete is True
    assert cfg.privacy.upload_screenshots is False  # privacy-safe default


def test_toml_layering_and_unknown_key(tmp_path):
    good = tmp_path / "a.toml"
    good.write_text('[activation]\ndebounce_ms = 300\n[decide]\nmax_steps = 5\n', encoding="utf-8")
    cfg = load_config(good)
    assert cfg.activation.debounce_ms == 300
    assert cfg.decide.max_steps == 5
    assert cfg.decide.provider == "openai-compat"  # untouched default

    bad = tmp_path / "b.toml"
    bad.write_text("[activation]\nnot_a_key = 1\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="unknown key"):
        load_config(bad)


def test_type_and_range_validation(tmp_path):
    f = tmp_path / "c.toml"
    f.write_text('[activation]\ndebounce_ms = "fast"\n', encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(f)
    f.write_text('[activation]\nmode = "someting"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="toggle"):
        load_config(f)


def test_env_override(monkeypatch):
    monkeypatch.setenv("LAYA_LOG_LEVEL", "DEBUG")
    monkeypatch.delenv("LAYA_CONFIG", raising=False)
    cfg = load_config(None)
    assert cfg.general.log_level == "DEBUG"


def test_secrets_never_in_config_output(loaded_config):
    data = loaded_config.redacted()
    assert "api_key_env" in data["decide"]
    assert "api_key" not in data["decide"]


# --------------------------------------------------------------------------- #
# redaction
# --------------------------------------------------------------------------- #

def test_redact_provider_keys():
    text = "key sk-abcdef0123456789abcdef0123456789 failed"
    assert "sk-abcdef" not in redact_text(text)
    assert "«redacted»" in redact_text(text)


def test_redact_assignment_shapes():
    assert "hunter2" not in redact_text("password=hunter2")
    assert "hunter2" not in redact_text('{"token": "ghp_abcdefghijklmnopqrst"}')


def test_redact_registered_secret():
    register_secret("jv_live_SUPERSECRETVALUE123")
    assert "SUPERSECRET" not in redact_text("auth jv_live_SUPERSECRETVALUE123 ok")


def test_log_filter_scrubs_records(tmp_path):
    setup_logging(level="INFO", log_file=tmp_path / "t.log")
    logger = get_logger("test")
    logger.info("using password=hunter2 to connect")
    content = (tmp_path / "t.log").read_text()
    assert "hunter2" not in content
    assert "password=" in content  # key survived, value did not
