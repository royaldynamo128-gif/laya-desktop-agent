"""Typed action schemas and strict validation.

The decision engine (model) proposes actions as JSON. This module is the ONLY
gateway from model output to the executor:

- every action is validated against a declarative per-type argument spec
  (required/optional, types, ranges, whitelisted values);
- unknown argument keys are REJECTED (no smuggling extra fields);
- there is no action type that executes arbitrary shell, sudo, or raw code -
  RUN_DIAGNOSTIC only ever carries a policy-allowlisted command (checked again
  by laya.policy.shell at execution time, never trusting the model);
- the model cannot lower its own risk level: policy classification is computed
  independently from the action, not read from the model's output.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable
from urllib.parse import urlparse

__all__ = [
    "ActionType",
    "ActionSpec",
    "Decision",
    "SchemaError",
    "validate_action",
    "parse_decision",
    "action_reference",
    "VALID_KEY_TOKENS",
]


class SchemaError(ValueError):
    """Raised when a proposed action does not match its schema."""


class ActionType(str, Enum):
    # applications & windows
    LAUNCH_APP = "LAUNCH_APP"
    CLOSE_WINDOW = "CLOSE_WINDOW"
    FOCUS_WINDOW = "FOCUS_WINDOW"
    SWITCH_WINDOW = "SWITCH_WINDOW"
    WINDOW_STATE = "WINDOW_STATE"
    SWITCH_TAB = "SWITCH_TAB"
    # interaction
    CLICK_ELEMENT = "CLICK_ELEMENT"
    TYPE_TEXT = "TYPE_TEXT"
    PRESS_KEYS = "PRESS_KEYS"
    SCROLL = "SCROLL"
    CLIPBOARD = "CLIPBOARD"
    # web
    OPEN_URL = "OPEN_URL"
    READ_TEXT = "READ_TEXT"
    # files
    FILE_SEARCH = "FILE_SEARCH"
    FILE_ORGANIZE = "FILE_ORGANIZE"
    FILE_DUPLICATES = "FILE_DUPLICATES"
    # terminal & diagnostics (policy-allowlisted commands only)
    OPEN_TERMINAL = "OPEN_TERMINAL"
    RUN_DIAGNOSTIC = "RUN_DIAGNOSTIC"
    # system controls
    SET_VOLUME = "SET_VOLUME"
    MEDIA = "MEDIA"
    BRIGHTNESS = "BRIGHTNESS"
    SCREENSHOT = "SCREENSHOT"
    # control flow of the task itself
    WAIT = "WAIT"
    ASK_USER = "ASK_USER"
    DONE = "DONE"


# --------------------------------------------------------------------------- #
# Validators - each returns a normalised value or raises SchemaError
# --------------------------------------------------------------------------- #


def v_str(max_len: int, min_len: int = 1, pattern: str | None = None) -> Callable[[Any], Any]:
    def check(value: Any) -> str:
        if not isinstance(value, str):
            raise SchemaError(f"expected string, got {type(value).__name__}")
        if len(value) < min_len:
            raise SchemaError(f"string too short (min {min_len})")
        if len(value) > max_len:
            raise SchemaError(f"string too long (max {max_len})")
        if pattern and not re.fullmatch(pattern, value):
            raise SchemaError(f"does not match required pattern {pattern}")
        return value

    return check


def v_int(lo: int, hi: int) -> Callable[[Any], Any]:
    def check(value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise SchemaError(f"expected integer, got {type(value).__name__}")
        try:
            ivalue = int(value)
        except (TypeError, ValueError) as exc:
            raise SchemaError(f"expected integer, got {value!r}") from exc
        if not lo <= ivalue <= hi:
            raise SchemaError(f"integer {ivalue} out of range [{lo}, {hi}]")
        return ivalue

    return check


def v_float(lo: float, hi: float) -> Callable[[Any], Any]:
    def check(value: Any) -> float:
        try:
            fvalue = float(value)
        except (TypeError, ValueError) as exc:
            raise SchemaError(f"expected number, got {value!r}") from exc
        if not lo <= fvalue <= hi:
            raise SchemaError(f"number {fvalue} out of range [{lo}, {hi}]")
        return fvalue

    return check


def v_bool(value: Any) -> bool:
    if not isinstance(value, bool):
        raise SchemaError(f"expected true/false, got {value!r}")
    return value


def v_enum(*allowed: str) -> Callable[[Any], Any]:
    def check(value: Any) -> str:
        if not isinstance(value, str) or value not in allowed:
            raise SchemaError(f"must be one of: {', '.join(allowed)}")
        return value

    return check


def v_strlist(max_items: int, item_max_len: int = 300, min_items: int = 1) -> Callable[[Any], Any]:
    def check(value: Any) -> list[str]:
        if not isinstance(value, list) or not (min_items <= len(value) <= max_items):
            raise SchemaError(f"expected list of {min_items}..{max_items} strings")
        for item in value:
            if not isinstance(item, str) or len(item) > item_max_len:
                raise SchemaError(f"list item too long or not a string: {item!r}")
        return value

    return check


_URL_RE = re.compile(r"^https?://[^\s]+$")
_BARE_DOMAIN_RE = re.compile(
    r"^[a-z0-9]([a-z0-9\-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9\-]*[a-z0-9])?)+(/[^\s]*)?$",
    re.IGNORECASE,
)


def v_url(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SchemaError("expected non-empty url string")
    url = value.strip()
    if "://" not in url and _BARE_DOMAIN_RE.match(url):
        url = "https://" + url  # tolerate "youtube.com" style input
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise SchemaError("only http/https URLs are allowed")
    if parsed.username or parsed.password:
        raise SchemaError("URLs with embedded credentials are rejected")
    if len(url) > 2000:
        raise SchemaError("URL too long")
    return url


# --- key names for PRESS_KEYS ---------------------------------------------- #
MODIFIERS = {"ctrl", "control", "alt", "shift", "meta", "super", "win", "altgr"}
NAMED_KEYS = {
    "enter", "return", "tab", "esc", "escape", "space", "backspace", "delete", "del",
    "insert", "home", "end", "pageup", "pagedown", "pgup", "pgdn", "up", "down", "left", "right",
    "print", "printscreen", "sysrq", "pause", "menu",
} | {f"f{i}" for i in range(1, 13)}
VALID_KEY_TOKENS = MODIFIERS | NAMED_KEYS | {
    "a","b","c","d","e","f","g","h","i","j","k","l","m","n","o","p","q","r","s","t","u","v","w","x","y","z",
    "0","1","2","3","4","5","6","7","8","9",
    "-", "=", "[", "]", ";", "'", ",", ".", "/", "\\", "`",
}


def v_keys(value: Any) -> list[str]:
    if not isinstance(value, list) or not (1 <= len(value) <= 6):
        raise SchemaError("keys must be a list of 1..6 combos, e.g. [\"ctrl+w\"]")
    for combo in value:
        if not isinstance(combo, str) or not combo:
            raise SchemaError(f"invalid key combo {combo!r}")
        parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
        if not parts:
            raise SchemaError(f"invalid key combo {combo!r}")
        for part in parts:
            if part not in VALID_KEY_TOKENS:
                raise SchemaError(
                    f"unknown key '{part}' in '{combo}' (valid examples: ctrl, alt, shift, meta, enter, tab, esc, a-z, 0-9, f1-f12)"
                )
        if parts[-1] in MODIFIERS and len(parts) > 1:
            raise SchemaError(f"combo '{combo}' ends with a bare modifier")
    return value


def v_element_ref(value: Any) -> dict[str, Any]:
    """Element selector: identify a control by label/role/ordinal/path - never
    by raw screen coordinates."""
    if not isinstance(value, dict):
        raise SchemaError("element must be an object like {\"name\": \"Save\", \"role\": \"push button\"}")
    allowed = {"name", "role", "ordinal", "text_contains", "path"}
    unknown = set(value) - allowed
    if unknown:
        raise SchemaError(f"element has unknown keys: {sorted(unknown)}; allowed: {sorted(allowed)}")
    if not any(key in value for key in ("name", "role", "text_contains", "path")):
        raise SchemaError("element needs at least one of name/role/text_contains/path")
    out: dict[str, Any] = {}
    for key in allowed:
        if key not in value:
            continue
        if key == "ordinal":
            out[key] = v_int(1, 50)(value[key])
        elif key == "path":
            if not isinstance(value[key], list) or not all(
                isinstance(i, int) and 0 <= i < 500 for i in value[key]
            ):
                raise SchemaError("element.path must be a list of child indices")
            out[key] = value[key]
        else:
            out[key] = v_str(200)(value[key])
    return out


# --------------------------------------------------------------------------- #
# Argument specifications per action type
# --------------------------------------------------------------------------- #

_ARG: dict[ActionType, tuple[dict[str, Callable], dict[str, Callable]]] = {
    ActionType.LAUNCH_APP: (
        {"app": v_str(100)},
        {
            "args": v_strlist(4, 200, min_items=1),
            "new_instance": v_bool,
            "wait_window": v_bool,
        },
    ),
    ActionType.CLOSE_WINDOW: ({}, {"window": v_str(200), "force": v_bool}),
    ActionType.FOCUS_WINDOW: ({}, {"window": v_str(200), "app": v_str(100)}),
    ActionType.SWITCH_WINDOW: ({"direction": v_enum("next", "previous")}, {}),
    ActionType.WINDOW_STATE: (
        {"state": v_enum("minimize", "maximize", "restore", "fullscreen")},
        {"window": v_str(200)},
    ),
    ActionType.SWITCH_TAB: ({"direction": v_enum("next", "previous")}, {"count": v_int(1, 20)}),
    ActionType.CLICK_ELEMENT: (
        {"element": v_element_ref},
        {"button": v_enum("left", "right", "double"), "via": v_enum("atspi", "pointer")},
    ),
    ActionType.TYPE_TEXT: (
        {"text": v_str(4000)},
        {"element": v_element_ref, "clear_first": v_bool, "append_newline": v_bool},
    ),
    ActionType.PRESS_KEYS: ({"keys": v_keys}, {}),
    ActionType.SCROLL: (
        {"direction": v_enum("up", "down", "left", "right")},
        {"amount": v_enum("small", "medium", "large"), "count": v_int(1, 10)},
    ),
    ActionType.CLIPBOARD: ({"op": v_enum("copy", "cut", "paste", "select_all")}, {}),
    ActionType.OPEN_URL: ({"url": v_url}, {"new_tab": v_bool, "browser": v_str(40)}),
    ActionType.READ_TEXT: (
        {"source": v_enum("focused", "window", "selection", "browser_page")},
        {"max_chars": v_int(100, 20000)},
    ),
    ActionType.FILE_SEARCH: (
        {"query": v_str(200)},
        {
            "roots": v_strlist(4, 300, min_items=1),
            "modified_within_days": v_int(1, 3650),
            "kinds": v_enum("any", "documents", "images", "archives", "media", "code"),
            "max_results": v_int(1, 200),
        },
    ),
    ActionType.FILE_ORGANIZE: (
        {"op": v_enum("copy", "move", "rename", "trash"), "sources": v_strlist(200, 1000)},
        {"dest": v_str(1000)},
    ),
    ActionType.FILE_DUPLICATES: (
        {"roots": v_strlist(4, 300)},
        {"min_bytes": v_int(1, 10_000_000_000)},
    ),
    ActionType.OPEN_TERMINAL: ({}, {"workdir": v_str(500), "command": v_str(300)}),
    ActionType.RUN_DIAGNOSTIC: (
        {"command": v_str(60, pattern=r"[a-z0-9_\-\.]+"), "reason": v_str(300)},
        {"args": v_strlist(8, 200, min_items=0), "timeout_s": v_float(1.0, 60.0)},
    ),
    ActionType.SET_VOLUME: (
        {"op": v_enum("set", "up", "down", "mute", "unmute")},
        {"level": v_int(0, 100), "step": v_int(1, 25)},
    ),
    ActionType.MEDIA: (
        {"op": v_enum("play", "pause", "play_pause", "next", "previous", "stop")},
        {},
    ),
    ActionType.BRIGHTNESS: (
        {"op": v_enum("set", "up", "down")},
        {"level": v_int(1, 100), "step": v_int(1, 50)},
    ),
    ActionType.SCREENSHOT: ({}, {"save": v_bool}),
    ActionType.WAIT: ({"seconds": v_float(0.1, 5.0)}, {"reason": v_str(200)}),
    ActionType.ASK_USER: (
        {"question": v_str(400), "kind": v_enum("clarification", "confirmation", "report")},
        {"options": v_strlist(4, 80, min_items=0)},
    ),
    ActionType.DONE: (
        {"summary": v_str(500), "outcome": v_enum("success", "partial", "blocked")},
        {},
    ),
}

# Action types that terminate a task (never retried, never confirmed).
TERMINAL_ACTIONS = {ActionType.DONE}
# Types safe to retry automatically after failure.
RETRYABLE = {
    ActionType.LAUNCH_APP, ActionType.FOCUS_WINDOW, ActionType.SWITCH_WINDOW,
    ActionType.OPEN_URL, ActionType.CLICK_ELEMENT, ActionType.PRESS_KEYS,
    ActionType.SCROLL, ActionType.SET_VOLUME, ActionType.MEDIA, ActionType.BRIGHTNESS,
    ActionType.WAIT, ActionType.SWITCH_TAB, ActionType.WINDOW_STATE,
}


@dataclass(frozen=True)
class ActionSpec:
    type: ActionType
    args: dict[str, Any] = field(default_factory=dict)
    expect: str = ""  # short human-readable expected observable result
    note: str = ""    # optional model note (never executed, only logged)

    def describe(self) -> str:
        return f"{self.type.value}({', '.join(f'{k}={v!r}' for k, v in self.args.items())})"

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type.value, "args": dict(self.args), "expect": self.expect}


@dataclass
class Decision:
    action: ActionSpec
    confidence: float = 0.5
    ambiguity: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


def validate_action(action_type: str, args: Any, expect: str = "", note: str = "") -> ActionSpec:
    """Validate and normalise a proposed action. Strict: unknown keys rejected."""
    if not isinstance(action_type, str):
        raise SchemaError("action.type must be a string")
    try:
        atype = ActionType(action_type.strip().upper())
    except ValueError:
        raise SchemaError(
            f"unknown action type '{action_type}' (valid: {', '.join(t.value for t in ActionType)})"
        ) from None
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise SchemaError("action.args must be an object")
    required, optional = _ARG[atype]
    unknown = set(args) - set(required) - set(optional)
    if unknown:
        raise SchemaError(f"{atype.value}: unknown argument(s) {sorted(unknown)}")
    normalised: dict[str, Any] = {}
    errors: list[str] = []
    for key, validator in required.items():
        if key not in args:
            errors.append(f"missing required argument '{key}'")
            continue
        try:
            normalised[key] = validator(args[key])
        except SchemaError as exc:
            errors.append(f"{key}: {exc}")
    for key, validator in optional.items():
        if key in args:
            try:
                normalised[key] = validator(args[key])
            except SchemaError as exc:
                errors.append(f"{key}: {exc}")
    if errors:
        raise SchemaError("; ".join(errors))
    expect = str(expect)[:200] if expect else ""
    note = str(note)[:300] if note else ""
    return ActionSpec(type=atype, args=normalised, expect=expect, note=note)


def parse_decision(raw: dict[str, Any]) -> Decision:
    """Parse a full model decision: {"action": {...}, "confidence": 0..1, ...}."""
    if not isinstance(raw, dict):
        raise SchemaError("decision must be a JSON object")
    action = raw.get("action")
    if not isinstance(action, dict):
        raise SchemaError("decision.action must be an object")
    spec = validate_action(
        action.get("type", ""),
        action.get("args", {}),
        expect=action.get("expect", ""),
        note=action.get("note", ""),
    )
    confidence = raw.get("confidence", 0.5)
    try:
        confidence = float(confidence)
    except (TypeError, ValueError):
        confidence = 0.5
    confidence = max(0.0, min(1.0, confidence))
    ambiguity = raw.get("ambiguity")
    if ambiguity is not None:
        ambiguity = str(ambiguity)[:300]
    return Decision(action=spec, confidence=confidence, ambiguity=ambiguity, raw=raw)


# --------------------------------------------------------------------------- #
# Prompt reference - generated from the same spec table used for validation
# (single source of truth; the model cannot be shown an action the validator
# would reject).
# --------------------------------------------------------------------------- #


def _spec_description(atype: ActionType) -> str:
    required, optional = _ARG[atype]
    doc = {
        ActionType.LAUNCH_APP: "Open an application by name (resolved against installed .desktop entries).",
        ActionType.CLOSE_WINDOW: "Close a window (default: the focused one).",
        ActionType.FOCUS_WINDOW: "Bring a window/app to the foreground.",
        ActionType.SWITCH_WINDOW: "Cycle to the next/previous window.",
        ActionType.WINDOW_STATE: "Minimize / maximize / restore / fullscreen a window.",
        ActionType.SWITCH_TAB: "Next/previous tab in the focused app.",
        ActionType.CLICK_ELEMENT: "Click an on-screen control identified by accessibility label/role - NOT coordinates.",
        ActionType.TYPE_TEXT: "Type text (optionally into a specific element; clear_first replaces its content).",
        ActionType.PRESS_KEYS: "Press key combos, e.g. [\"ctrl+a\", \"delete\"].",
        ActionType.SCROLL: "Scroll up/down/left/right a small/medium/large amount.",
        ActionType.CLIPBOARD: "copy / cut / paste / select_all via keyboard.",
        ActionType.OPEN_URL: "Open a URL in the desktop browser.",
        ActionType.READ_TEXT: "Read text: focused element, whole window, selection, or the browser page.",
        ActionType.FILE_SEARCH: "Search files by name/kind/recency in allowed roots. Read-only.",
        ActionType.FILE_ORGANIZE: "copy/move/rename/trash files (trash = move to trash, never delete).",
        ActionType.FILE_DUPLICATES: "Find duplicate files by content hash. Read-only report.",
        ActionType.OPEN_TERMINAL: "Open Konsole (optionally at a workdir).",
        ActionType.RUN_DIAGNOSTIC: "Run a read-only, policy-allowlisted diagnostic command. Never sudo.",
        ActionType.SET_VOLUME: "Volume: set N / up / down / mute / unmute.",
        ActionType.MEDIA: "Media playback control.",
        ActionType.BRIGHTNESS: "Screen brightness.",
        ActionType.SCREENSHOT: "Take and save a screenshot.",
        ActionType.WAIT: "Wait briefly (<= 5s) e.g. for an app to settle.",
        ActionType.ASK_USER: "Ask the user a short question (clarification) or report a blocker.",
        ActionType.DONE: "Goal complete (or genuinely blocked) - always include a one-sentence summary.",
    }
    parts = [f"- {atype.value}: {doc[atype]}"]
    if required:
        reqs = ", ".join(f'"{k}"' for k in required)
        parts.append(f"    required: {reqs}")
    if optional:
        opts = ", ".join(k for k in optional)
        parts.append(f"    optional: {opts}")
    return "\n".join(parts)


def action_reference() -> str:
    lines = [f"- {t.value}" for t in ActionType]
    lines.insert(0, "AVAILABLE ACTIONS (respond with exactly one, as strict JSON):")
    return "\n".join(_spec_description(t) for t in ActionType)


def decision_json_example() -> str:
    return (
        '{"action": {"type": "CLICK_ELEMENT", "args": {"element": {"name": "Save", "role": "push button"}, "button": "left"}, '
        '"expect": "file is saved, dialog closes"}, "confidence": 0.9, "ambiguity": null, "note": "primary save button"}'
    )
