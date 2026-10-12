# Testing

Four tiers, each honest about what it proves.

## Tier 1 - unit + fake-desktop end-to-end (runs anywhere)

```bash
pytest                     # or: pytest -m "not on_device"
```

Runs the **real** orchestrator, executor, policy, fast paths, app index,
schema validation, VAD math, activation machine, control socket (real AF_UNIX
round-trips), and the LLM provider against a local stub HTTP server
(including the JSON-repair round and the no-key-leak check). Only the desktop
itself is fake (`tests/fakes/desktop.py`) - and the fakes are deliberately
observable so assertions check world state, not return codes.

What it proves: routing, cancellation, single-flight, confirmation gating,
denied-action escalation, bounded retries/step limits, dictation sessions,
duplicate-utterance suppression, verification honesty (unverified stays
unverified), redaction, shell allowlisting, config validation.

Current result in the build container: **97 passed, 0 failed**,
3 desktop-session tests skipped with explicit reasons.

## Tier 2 - real infrastructure (runs where the tooling exists)

`tests/integration/test_real_infrastructure.py` - each test self-selects:

- **Playwright + Chromium** (real browser, headless): fills a form by
  accessible role/name, clicks, asserts the outcome; exercises the actual
  `BrowserController.extract_url` path.
- **Tesseract** (real OCR): renders an image with PIL, reads back the text,
  finds the text's coordinates.
- AT-SPI2 / KWin / microphone: skip with an explicit reason when the session
  does not exist; on your laptop they run for real.

## Tier 3 - on-device acceptance (your laptop)

```bash
pytest -m on_device
```

The 15 scenarios from the project brief, in
`tests/acceptance/test_on_device.py`: background start + health, shortcut
trigger, app open with verification, window switching, website + search,
typing, scrolling, document create/save, compound multi-app tasks, failure
recovery, cancellation, confirmation gating, **no workspace disruption**
(KWin config checksummed before/after), controlled-restart recovery, and a
manual voice round-trip. Each test skips with an explanation if its
prerequisite is missing - a skip is an honest "cannot verify", never a pass.

## Tier 4 - operational checks

```bash
laya doctor        # capability matrix - the ground truth for this machine
laya inventory     # hardware/software baseline, diffed vs recorded specs
laya benchmark     # measured latencies (fast path, observation, provider)
laya say --dry "…" # structured plan, executes nothing
```

## Dry-run mode

`laya say --dry "move the report to my documents"` prints the exact route
(command), the fast-path actions (validated, with expected results), or - if
no fast path matches - the note that the decision provider would be consulted
with the current observation. Nothing executes.

## Mock-based testing without any model endpoint

`[decide] provider = "mock"` (or `MockDecisionProvider`) gives a scripted,
deterministic provider that still passes through the SAME strict validation -
so the entire engine, including model-loop behaviour (retry, denial handling,
confirmation), is testable with zero network and zero API keys.
