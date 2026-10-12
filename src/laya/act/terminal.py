"""Terminal port: open Konsole, and run strictly allowlisted diagnostics.

RUN_DIAGNOSTIC never goes through a shell: the policy layer parses and
allowlists the command, and this port executes the argv array directly with a
hard timeout, a minimal environment and captured output. There is no code
path from model output to arbitrary execution - by construction.
"""

from __future__ import annotations

import os
import shlex
import subprocess

from ..config import LayaConfig
from ..log import get_logger
from ..policy.shell import ShellPolicyError
from .executor import ActionResult

log = get_logger("act.terminal")


class TerminalRunner:
    def __init__(self, cfg: LayaConfig, shell_policy) -> None:
        self.cfg = cfg
        self.policy = shell_policy

    # ------------------------------------------------------------ diagnostics
    def run_allowlisted(self, command: str, args: list[str], timeout_s: float) -> ActionResult:
        line = " ".join([command, *args])
        try:
            argv = self.policy.parse(line)
        except ShellPolicyError as exc:
            return ActionResult.denied_(f"command rejected: {exc}")
        decision = self.policy.check(argv)
        if not decision.allowed:
            return ActionResult.denied_(f"command not allowed: {decision.reason}")
        env = {
            k: os.environ.get(k, "")
            for k in ("PATH", "HOME", "LANG", "TERM", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR")
        }
        env["TERM"] = "dumb"
        try:
            result = subprocess.run(
                decision.argv, capture_output=True, text=True, timeout=timeout_s,
                cwd=os.path.expanduser("~"), env=env,
            )
        except subprocess.TimeoutExpired:
            return ActionResult.fail(f"command timed out after {timeout_s:.0f}s")
        except OSError as exc:
            return ActionResult.fail(f"could not run {command!r}: {exc}")
        output = ((result.stdout or "") + (result.stderr or "")).strip()
        evidence = f"$ {command} {' '.join(args)}".strip() + f" -> rc={result.returncode}: {output[-600:]}"
        if result.returncode != 0:
            return ActionResult("failed", evidence)
        return ActionResult.ok_(evidence, data=output)

    # ---------------------------------------------------------------- konsole
    def open_terminal(self, workdir: str | None, command: str | None) -> ActionResult:
        argv = ["konsole"]
        if workdir:
            workdir = os.path.abspath(os.path.expanduser(workdir))
            if not os.path.isdir(workdir):
                return ActionResult.fail(f"workdir does not exist: {workdir}")
            argv += ["--workdir", workdir]
        if command:
            # Present the command for review rather than silently executing it:
            # `--hold -e sh -c` would execute; showing it keeps the user in control.
            argv += ["--hold", "-e", "sh", "-c", f"echo 'Laya suggests:'; echo $ {shlex.quote(command)}; read -r -p 'Run it? [y/N] ' ans; [ \"$ans\" = y ] && {command} || echo skipped"]
        try:
            subprocess.Popen(
                argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True
            )
        except OSError as exc:
            return ActionResult.fail(f"could not open Konsole: {exc}")
        return ActionResult.ok_("Konsole opened" + (" with a reviewable command" if command else ""))
