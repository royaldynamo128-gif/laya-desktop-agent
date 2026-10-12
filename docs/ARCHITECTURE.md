# Laya Architecture

## The one-paragraph version

An utterance is routed (command / dictation / question / control) before any
model is involved. Commands run deterministic fast paths when they match;
otherwise a decision provider proposes exactly one strictly-validated typed
action per step. An independent policy classifies the action's risk
(LOW/MEDIUM/HIGH/DENY), a confirmation gate protects high-impact steps, the
executor runs the action through capability-gated desktop adapters, the
observer re-snapshots the desktop, and a verifier compares before/after
before the loop continues. The task ends DONE / BLOCKED / CANCELLED / FAILED
with an honest summary - never "success" without positive evidence.

```
        utterance (voice or `laya say`)
                     |
              intent.Router  ── control words ──> interrupt/cancel active task
                     │         (always win, even mid-dictation)
        ┌────────────┼──────────────┐
     question    dictation       command
        │            │              │
  describe from   focus-guarded    FastPath (deterministic, ~2 ms)
  observation     TYPE_TEXT into         │ match?
  (no model)      notes target           │ yes → execute plan → verify → DONE
        │            │              no
        └────────────┴──→ DecisionProvider (OpenAI-compat / Jev / mock)
                              │  one action per call, JSON-schema enforced,
                              │  one bounded repair round on invalid output
                              ▼
                       decide/schema.validate_action  ── reject malformed
                              │
                       policy.Policy.classify  ── DENY → never executed
                              │                     HIGH → ConfirmGate
                              ▼
                    act.ActionExecutor (timeout + cancellation guarded)
                              │  dispatch to port adapters:
                              │  apps / windows / input / browser / files /
                              │  terminal / system
                              ▼
                    observe.CompositeObserver (re-snapshot)
                              │
                    executor.verify(before, after)
                              │
              verified / unverified / failed  → loop (bounded by max_steps)
```

## Components and their guarantees

| Component | File(s) | Guarantee |
|---|---|---|
| Config | `config.py` | typed, validated, layered (defaults → TOML → env); secrets only ever named, never stored |
| Logging | `log.py` | every record passes redaction (API keys, tokens, registered secrets) |
| Capabilities | `platform.py` | runtime probes, never "it exists so it works"; powers `laya doctor` |
| Action schemas | `decide/schema.py` | strict per-type argument specs; unknown keys rejected; **no action type can carry arbitrary execution** |
| Decision providers | `decide/llm.py`, `decide/jev.py`, `decide/provider.py` | swappable behind one port; JSON-mode + one bounded repair round; context is compact and redacted |
| Fast paths | `intent/fastpath.py` | deterministic intents, zero model calls, compound commands deliberately fall through to the model |
| Router | `intent/router.py` | control words > dictation session > question > command; dictation prose is never mistaken for commands |
| Policy | `policy/risk.py`, `policy/shell.py` | risk computed independently of the model; shell commands parsed with shlex, operators rejected, read-only allowlist, sudo always denied |
| Observation | `observe/` | AT-SPI2 first, KWin windows merged, OCR last; password values masked at the observer boundary |
| Execution | `act/` | ports with real adapters (KDE) and fakes (tests); per-action timeouts; cancellation checked before every execute |
| Orchestrator | `orch/loop.py` | bounded steps, bounded retries, single-flight with interruption, stale-state re-check before typing, honest completion reports |
| Voice | `voice/`, `stt/` | debounced activation (toggle/hold), VAD-trimmed utterances, duplicate-audio suppression, reconnecting capture |
| Service | `service/` | single instance (flock), 0600 control socket, health file, SIGTERM-safe shutdown, no desktop footprint |

## Why these choices

**Accessibility-first.** AT-SPI2 addresses controls by their real labels,
roles and actions, works identically on Wayland and X11, and makes
verification possible (the focused element's text actually contains what was
typed). Screenshots are the fallback, not the plan.

**Synchronous core + threads, not asyncio.** A local single-user agent gains
nothing from an event loop but pays in stack traces and adapter noise. Audio
callbacks, control socket, hotkey backends and task execution each get a
thread; cancellation is cooperative via events; subprocesses carry their own
timeouts.

**Ports and adapters (hexagonal).** The orchestrator knows interfaces
(`AppsPort`, `InputPort`, ...). Real adapters wrap KDE tooling; the test
world implements the same ports in-process. That is why the entire engine -
including retry, cancellation and confirmation flows - is tested headlessly
in CI without a display.

**Deterministic first, model second.** The model is consulted only when
rules cannot decide. This halves latency for the common case, removes an
entire failure class (model outages) from simple commands, and keeps model
cost/privacy exposure proportional to task complexity.

**Provider-agnostic by contract.** The Jev/TypeSafe adapter exists because
its decision-model shape fits this architecture, but its HTTP contract could
not be verified from the build environment - so it is isolated in one file,
flagged in the verification log, and the default provider is any local
OpenAI-compatible endpoint. Swapping providers never touches the desktop
engine.

## Latency budget (measured where possible)

| Stage | Where measured | Result |
|---|---|---|
| Fast-path intent match | build container (`laya benchmark`) | **2.1 ms** average |
| Observation snapshot (headless, empty) | build container | 2.7 ms |
| Decision-model round trip | device-dependent | measure on-device: `laya benchmark` with provider configured |
| Transcription (faster-whisper small.en) | device-dependent | measure on-device (`pytest -m on_device`) |

## Failure philosophy

Every action result is one of `ok / failed / timeout / denied / unavailable`,
each carrying evidence. Verification returns `verified / unverified / failed`
- "unverified" is a legitimate outcome and is reported as such (e.g.
xdg-open gives no feedback, so OPEN_URL is honestly unverified unless a
browser is attached). Tasks never mark themselves complete merely because
commands were issued.
