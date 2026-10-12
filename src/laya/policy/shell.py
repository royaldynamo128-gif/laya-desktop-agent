"""Shell command policy: the only path from a model request to process execution.

Rules:
- commands are parsed with shlex (punctuation mode) and REJECTED if they contain
  shell operators, substitutions, redirects, or env assignments;
- only allowlisted, read-only diagnostic binaries with argument patterns pass;
- sudo/doas/pkexec/su are always rejected - Laya never escalates privileges;
- execution always happens via an argv array (never shell=True), which is
  enforced again in laya.act.terminal.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field

__all__ = ["ShellDecision", "CommandPolicy", "DEFAULT_ALLOWLIST"]


class ShellPolicyError(Exception):
    pass


@dataclass
class ShellDecision:
    allowed: bool
    reason: str
    argv: list[str] = field(default_factory=list)


_DENY_BINARIES = {"sudo", "doas", "pkexec", "su", "sudoedit", "visudo", "mount", "umount",
                  "mkfs", "fdisk", "parted", "dd", "shred", "rm", "mv", "cp", "chmod",
                  "chown", "kill", "pkill", "reboot", "shutdown", "systemctl"}
# ^ systemctl (system mode) is denied; only `systemctl --user` (read-only verbs) passes.

# bin -> list of regexes; ALL argv[1:] tokens must match at least one pattern.
_WORD = r"[A-Za-z0-9_\-\.:/,%+@]+"
DEFAULT_ALLOWLIST: dict[str, list[str]] = {
    "df": [r"-h$", r"-$", r"^$"],
    "free": [r"-h$", r"-$", r"^$"],
    "uptime": [r"^$"],
    "whoami": [r"^$"],
    "uname": [r"^-{0,2}[a-zA-Z]+$", r"^$"],
    "lsblk": [r"^--?[a-zA-Z]+$", r"^$"],
    "lscpu": [r"^$"],
    "nvidia-smi": [r"^--?[a-zA-Z]+$", r"^-?\d+$", r"^$", r"^--query-gpu=.*$"],
    "pgrep": [r"^-{0,2}[a-zA-Z]+$", _WORD],
    "ip": [r"^(addr|link|route|neigh|rule)$", r"^-{1,2}[a-zA-Z]+$", _WORD],
    "ping": [r"^-c\s?\d+$", r"^-W\s?\d+$", r"^-{1,2}[a-zA-Z]+$", r"^[A-Za-z0-9\.\-]+$"],
    "du": [r"^-{1,2}[a-zA-Z]+$", r"^[~/\.][^\s]*$", r"^$"],
    "ls": [r"^-{1,2}[a-zA-Z]+$", r"^[~/\.][^\s]*$", r"^$"],
    "git": [r"^(status|log|diff|branch|show|remote|stash list)$", r"^-{1,2}[a-zA-Z\-]+$", r"^\d+$", r"^[A-Za-z0-9_\-\.\/]+$"],
    "systemctl": [r"^--user$", r"^(status|list-units|list-unit-files|is-active|is-failed|show)$", r"^[A-Za-z0-9_\-\.@\+]+$"],
    "journalctl": [r"^--user$", r"^-{1,2}[a-zA-Z\-]+$", r"^\d+$", r"^[A-Za-z0-9_\-\.@\+]+$", r"^=.*$"],
    "fastfetch": [r"^$"],
    "date": [r"^$"],
    "echo": [r"^[^\s|;&<>`$()]{1,120}$"],
}

_DANGEROUS_CHARS = re.compile(r"[;|&<>`$()\n\r]")


class CommandPolicy:
    def __init__(self, extra_allowlist: list[str] | None = None) -> None:
        self._allow = {k: [re.compile(p + r"$") for p in v] for k, v in DEFAULT_ALLOWLIST.items()}
        for entry in extra_allowlist or []:
            parts = entry.split(None, 1)
            if parts:
                binname = parts[0]
                patterns = [re.compile(re.escape(parts[1]) + r"$")] if len(parts) > 1 else [re.compile(r"^$")]
                self._allow.setdefault(binname, []).extend(patterns)

    # ------------------------------------------------------------------ parse
    def parse(self, command: str) -> list[str]:
        """Parse a command line to argv, rejecting anything shell-ish."""
        command = (command or "").strip()
        if not command:
            raise ShellPolicyError("empty command")
        if _DANGEROUS_CHARS.search(command):
            raise ShellPolicyError(
                f"shell metacharacters/operators are not allowed: {command!r}"
            )
        try:
            lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
            lexer.whitespace_split = True
            argv = list(lexer)
        except ValueError as exc:
            raise ShellPolicyError(f"unparseable command {command!r}: {exc}") from exc
        if not argv:
            raise ShellPolicyError("empty command")
        if "=" in argv[0] and not argv[0].startswith("-"):
            raise ShellPolicyError("environment assignments are not allowed")
        return argv

    # ----------------------------------------------------------------- check
    def check(self, argv: list[str]) -> ShellDecision:
        binname = argv[0]
        if "/" in binname:
            return ShellDecision(False, f"path-qualified binaries not allowed: {binname}")
        if binname in _DENY_BINARIES and not (binname == "systemctl" and "--user" in argv[1:]):
            return ShellDecision(
                False,
                f"'{binname}' is denied: Laya never escalates privileges or mutates system state via shell",
            )
        patterns = self._allow.get(binname)
        if patterns is None:
            return ShellDecision(
                False,
                f"'{binname}' is not on the diagnostic allowlist (only read-only, allowlisted commands run; add via policy.extra_shell_allowlist)",
            )
        for token in argv[1:]:
            if token == "--user" and binname == "systemctl":
                continue
            if not any(p.match(token) for p in patterns):
                return ShellDecision(
                    False, f"argument '{token}' not allowed for allowlisted '{binname}'",
                )
        # bin-specific hard rules
        if binname == "systemctl":
            if "--user" not in argv[1:]:
                return ShellDecision(False, "systemctl is only allowed in --user mode")
            # the FIRST non-flag token is the verb; later ones are unit names
            verbs = [t for t in argv[1:] if not t.startswith("-")]
            verb = verbs[0] if verbs else "status"
            if verb not in ("status", "list-units", "list-unit-files", "is-active", "is-failed", "show"):
                return ShellDecision(False, f"systemctl verb '{verb}' is not read-only")
        if binname == "ping":
            # bound ping: -c N with N <= 10, or no -c at all (default 5 in the wrapper)
            for i, token in enumerate(argv[1:], start=1):
                if token == "-c" and i + 1 < len(argv):
                    count = argv[i + 1]
                    if not count.isdigit() or int(count) > 10:
                        return ShellDecision(False, "ping count must be <= 10 packets")
        return ShellDecision(True, "allowlisted read-only diagnostic", argv)
