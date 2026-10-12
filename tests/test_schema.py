"""Action schema validation tests - the safety-critical gateway."""

from __future__ import annotations

import pytest

from laya.decide.schema import (
    ActionType,
    Decision,
    SchemaError,
    action_reference,
    parse_decision,
    validate_action,
)


def test_valid_launch_app():
    spec = validate_action("LAUNCH_APP", {"app": "kate"})
    assert spec.type is ActionType.LAUNCH_APP
    assert spec.args == {"app": "kate"}


def test_unknown_action_type_rejected():
    with pytest.raises(SchemaError, match="unknown action type"):
        validate_action("RM_RF", {"path": "/"})


def test_unknown_arguments_rejected():
    with pytest.raises(SchemaError, match="unknown argument"):
        validate_action("LAUNCH_APP", {"app": "kate", "shell": "rm -rf /"})


def test_missing_required_argument():
    with pytest.raises(SchemaError, match="missing required"):
        validate_action("TYPE_TEXT", {})


def test_url_normalisation_and_guards():
    assert validate_action("OPEN_URL", {"url": "youtube.com"}).args["url"].startswith("https://")
    with pytest.raises(SchemaError):
        validate_action("OPEN_URL", {"url": "file:///etc/shadow"})
    with pytest.raises(SchemaError):
        validate_action("OPEN_URL", {"url": "https://user:pass@evil.example"})
    with pytest.raises(SchemaError):
        validate_action("OPEN_URL", {"url": "ftp://example.com/file"})


def test_key_validation():
    validate_action("PRESS_KEYS", {"keys": ["ctrl+w"]})
    validate_action("PRESS_KEYS", {"keys": ["ctrl", "shift", "t"]})  # separate presses are fine
    with pytest.raises(SchemaError):
        validate_action("PRESS_KEYS", {"keys": ["ctrl+banana"]})
    with pytest.raises(SchemaError):
        validate_action("PRESS_KEYS", {"keys": ["ctrl+alt+"]})


def test_volume_bounds():
    validate_action("SET_VOLUME", {"op": "set", "level": 100})
    with pytest.raises(SchemaError):
        validate_action("SET_VOLUME", {"op": "set", "level": 150})
    with pytest.raises(SchemaError):
        validate_action("SET_VOLUME", {"op": "set", "level": "loud"})


def test_element_ref_shapes():
    validate_action("CLICK_ELEMENT", {"element": {"name": "Save", "role": "push button"}})
    with pytest.raises(SchemaError):
        validate_action("CLICK_ELEMENT", {"element": {"x": 100, "y": 200}})  # no coordinates!
    with pytest.raises(SchemaError):
        validate_action("CLICK_ELEMENT", {"element": {"ordinal": 2}})  # selector without name


def test_run_diagnostic_command_shape():
    with pytest.raises(SchemaError):
        validate_action("RUN_DIAGNOSTIC", {"command": "rm -rf /", "reason": "cleanup"})
    with pytest.raises(SchemaError):
        validate_action("RUN_DIAGNOSTIC", {"command": "/bin/sh", "reason": "shell"})


def test_parse_decision_full_shape():
    decision = parse_decision({
        "action": {"type": "DONE", "args": {"summary": "opened kate", "outcome": "success"}},
        "confidence": "0.9",
        "ambiguity": None,
    })
    assert decision.action.type is ActionType.DONE
    assert decision.confidence == 0.9


def test_parse_decision_rejects_malformed():
    with pytest.raises(SchemaError):
        parse_decision({"action": {"type": "SET_VOLUME", "args": {"op": "set", "level": 500}}})
    with pytest.raises(SchemaError):
        parse_decision({"action": "not-an-object"})
    with pytest.raises(SchemaError):
        parse_decision({})


def test_action_reference_covers_every_type():
    reference = action_reference()
    for action_type in ActionType:
        assert action_type.value in reference


def test_no_hidden_shell_action_type():
    """There must be NO action type that can carry arbitrary execution."""
    names = " ".join(t.value.lower() for t in ActionType)
    for forbidden in ("exec", "shell", "sudo", "eval", "run_command"):
        assert forbidden not in names, f"dangerous action type leaked: {forbidden}"
