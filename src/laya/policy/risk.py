"""Risk classification for actions.

The model NEVER sets its own risk level. This module independently classifies
each validated action against the safety policy:

- LOW  : ordinary reversible actions - proceed silently.
- MEDIUM : side effects but bounded and reversible - proceed (logged).
- HIGH : potentially impactful - require explicit user confirmation first
         (spoken yes/no via the confirmation gate, or `laya confirm yes|no`).
- DENY : never executed - reported with the specific reason and the safest
         next step.

Confirmation policy notes:
- file deletion does not exist in Laya; "delete" maps to trash (gio trash);
- protected paths (~/.ssh, ~/.gnupg, KWin/systemd config) are never written;
- typing into password fields requires confirmation and values are never echoed
  back into logs or spoken;
- sudo/system mutations are DENIED outright - the user runs those themselves.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ..config import LayaConfig
from ..decide.schema import ActionSpec, ActionType
from .shell import CommandPolicy, ShellPolicyError

__all__ = ["RiskLevel", "RiskDecision", "Policy"]


class RiskLevel:
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    DENY = "DENY"


@dataclass
class RiskDecision:
    level: str
    reasons: list[str] = field(default_factory=list)

    @property
    def needs_confirmation(self) -> bool:
        return self.level == RiskLevel.HIGH

    @property
    def denied(self) -> bool:
        return self.level == RiskLevel.DENY

    def describe(self) -> str:
        return f"{self.level}: " + ("; ".join(self.reasons) or "no reasons recorded")


class Policy:
    def __init__(self, cfg: LayaConfig) -> None:
        self.cfg = cfg
        self.shell = CommandPolicy(cfg.policy.extra_shell_allowlist)
        self._protected = [Path(p).expanduser() for p in cfg.policy.protected_paths]

    # ------------------------------------------------------------------ main
    def classify(self, action: ActionSpec, snapshot=None) -> RiskDecision:
        handler = getattr(self, f"_risk_{action.type.value.lower()}", None)
        decision = handler(action, snapshot) if handler else RiskDecision(RiskLevel.LOW)
        if decision.level == RiskLevel.HIGH and not self.cfg.policy.confirm_high:
            decision = RiskDecision(RiskLevel.MEDIUM, decision.reasons + ["confirm_high disabled - downgraded (not recommended)"])
        return decision

    # ------------------------------------------------------------- utilities
    def _expanded(self, path: str) -> Path:
        return Path(path).expanduser().resolve(strict=False)

    def _is_protected(self, path: Path) -> bool:
        try:
            for protected in self._protected:
                if path == protected or protected in path.parents:
                    return True
        except OSError:
            return True
        return False

    def _password_field_focused(self, snapshot) -> bool:
        if snapshot is None:
            return False
        focused = getattr(snapshot, "focused_element", None)
        if focused is not None and getattr(focused, "is_password", False):
            return True
        return False

    # --------------------------------------------------------------- actions
    def _risk_type_text(self, action: ActionSpec, snapshot) -> RiskDecision:
        text = action.args.get("text", "")
        target = action.args.get("element")
        reasons: list[str] = []
        # typing into a password/secret field is high-impact and never echoed
        if self._password_field_focused(snapshot) and not target:
            reasons.append("focused element is a password field")
        if target and self._element_is_passwordish(target):
            reasons.append("target element looks like a credential field")
        if len(text) > 1500:
            reasons.append("very long text - confirming to avoid runaway paste")
        if reasons and self.cfg.policy.require_password_confirm:
            return RiskDecision(RiskLevel.HIGH, reasons)
        return RiskDecision(RiskLevel.LOW)

    @staticmethod
    def _element_is_passwordish(element: dict) -> bool:
        blob = " ".join(str(v) for v in element.values()).lower()
        return any(word in blob for word in ("password", "passphrase", "secret", "pin", "otp"))

    def _risk_file_organize(self, action: ActionSpec, snapshot) -> RiskDecision:
        op = action.args["op"]
        sources = action.args["sources"]
        reasons: list[str] = []
        level = RiskLevel.LOW
        if op == "trash":
            level = RiskLevel.MEDIUM
            reasons.append("moves files to trash (recoverable)")
        if op in ("move", "rename"):
            level = RiskLevel.MEDIUM
            reasons.append("relocates/renames files")
        if len(sources) > self.cfg.policy.max_bulk_file_ops:
            level = RiskLevel.HIGH
            reasons.append(f"bulk operation on {len(sources)} items exceeds safe bound ({self.cfg.policy.max_bulk_file_ops})")
        for src in sources:
            path = self._expanded(src)
            if self._is_protected(path):
                return RiskDecision(
                    RiskLevel.DENY,
                    [f"{path} is a protected path (credentials/system config); Laya will not modify it - move it manually if really intended"],
                )
            home = Path.home()
            if home not in path.parents:
                level = RiskLevel.HIGH
                reasons.append(f"{path} is outside your home directory")
        return RiskDecision(level, reasons)

    def _risk_run_diagnostic(self, action: ActionSpec, snapshot) -> RiskDecision:
        command = action.args["command"]
        args = action.args.get("args", [])
        try:
            argv = self.shell.parse(" ".join([command, *args]))
        except ShellPolicyError as exc:
            return RiskDecision(RiskLevel.DENY, [f"command rejected by shell policy: {exc}"])
        decision = self.shell.check(argv)
        if not decision.allowed:
            return RiskDecision(RiskLevel.DENY, [f"command not allowed: {decision.reason}"])
        return RiskDecision(RiskLevel.LOW, ["allowlisted read-only diagnostic"])

    def _risk_press_keys(self, action: ActionSpec, snapshot) -> RiskDecision:
        for combo in action.args["keys"]:
            parts = [p.strip().lower() for p in combo.split("+")]
            if "ctrl" in parts and "alt" in parts and any(p.startswith("f") and p[1:].isdigit() for p in parts):
                return RiskDecision(
                    RiskLevel.HIGH, [f"'{combo}' switches virtual terminals - needs confirmation"]
                )
        return RiskDecision(RiskLevel.LOW)

    def _risk_open_url(self, action: ActionSpec, snapshot) -> RiskDecision:
        return RiskDecision(RiskLevel.LOW, ["opens in the desktop browser"])

    def _risk_open_terminal(self, action: ActionSpec, snapshot) -> RiskDecision:
        if action.args.get("command"):
            return RiskDecision(RiskLevel.MEDIUM, ["opens a terminal pre-loaded with a command for you to review"])
        return RiskDecision(RiskLevel.LOW)

    # everything else is LOW by default; explicit table for clarity
    def _risk_launch_app(self, action, snapshot): return RiskDecision(RiskLevel.LOW)
    def _risk_close_window(self, action, snapshot): return RiskDecision(RiskLevel.LOW)
    def _risk_focus_window(self, action, snapshot): return RiskDecision(RiskLevel.LOW)
    def _risk_switch_window(self, action, snapshot): return RiskDecision(RiskLevel.LOW)
    def _risk_window_state(self, action, snapshot): return RiskDecision(RiskLevel.LOW)
    def _risk_switch_tab(self, action, snapshot): return RiskDecision(RiskLevel.LOW)
    def _risk_click_element(self, action, snapshot): return RiskDecision(RiskLevel.LOW)
    def _risk_scroll(self, action, snapshot): return RiskDecision(RiskLevel.LOW)
    def _risk_clipboard(self, action, snapshot): return RiskDecision(RiskLevel.LOW)
    def _risk_read_text(self, action, snapshot): return RiskDecision(RiskLevel.LOW, ["read-only"])
    def _risk_file_search(self, action, snapshot): return RiskDecision(RiskLevel.LOW, ["read-only"])
    def _risk_file_duplicates(self, action, snapshot): return RiskDecision(RiskLevel.LOW, ["read-only"])
    def _risk_set_volume(self, action, snapshot): return RiskDecision(RiskLevel.LOW)
    def _risk_media(self, action, snapshot): return RiskDecision(RiskLevel.LOW)
    def _risk_brightness(self, action, snapshot): return RiskDecision(RiskLevel.LOW)
    def _risk_screenshot(self, action, snapshot): return RiskDecision(RiskLevel.LOW)
    def _risk_wait(self, action, snapshot): return RiskDecision(RiskLevel.LOW)
    def _risk_ask_user(self, action, snapshot): return RiskDecision(RiskLevel.LOW)
    def _risk_done(self, action, snapshot): return RiskDecision(RiskLevel.LOW)
