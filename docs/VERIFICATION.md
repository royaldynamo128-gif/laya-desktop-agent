# Verification Log

The rule this project is built under: **a claim without a command and its
real output is not a claim, it is a wish.** This file records what was
actually verified, where, and what remains pending on-device.

Environment of record: the build container (Debian 13 trixie, 2-core Xeon,
4.1 GiB RAM, no GPU, no graphical session, no microphone, Python 3.12/3.13,
pytest 9.0.2, Playwright 1.57 + Chromium, Tesseract 5.5.0).

## VERIFIED in the build container

| # | Claim | How verified | Result |
|---|---|---|---|
| 1 | Full engine suite passes headlessly | `pytest -m "not on_device"` | **97 passed, 0 failed**, 3 skipped (session-only tests, reasons shown) |
| 2 | Real browser automation: address elements by role/name, fill, click | `tests/integration/...::test_browser_extract_and_fill_real_page` (real Chromium) | **PASSED** - form filled via `get_by_role`, output asserted |
| 3 | Real URL extraction through the actual adapter | `...::test_browser_controller_extract_url` (headless Chromium via `BrowserController`) | **PASSED** - "hello laya" extracted from a data: URL |
| 4 | Real OCR fallback | `...::test_ocr_reads_real_rendered_text` (real tesseract 5.5.0 on a PIL-rendered image) | **PASSED** - "SAVE CHANGES NOW" read back; `find_text` located coordinates |
| 5 | Schema gateway rejects malformed/dangerous actions | `tests/test_schema.py` (11 cases incl. "no hidden shell action type") | PASSED |
| 6 | Shell policy: operators, sudo, destructive bins denied; allowlisted read-only passes | `tests/test_policy.py` (13 cases, incl. bounded ping, systemctl user-mode-only) | PASSED |
| 7 | Risk policy: bulk trash HIGH + confirm, protected paths DENY, password fields HIGH | `tests/test_policy.py` | PASSED |
| 8 | Dictation prose is never executed as commands ("open chrome" while dictating stays prose) | `test_dictation_session_flow` on the fake world | PASSED |
| 9 | Cancellation interrupts mid-task; single-flight rejects duplicates; stop words win | `test_stop_interrupts_running_task`, `test_single_flight_rejects_duplicates` | PASSED |
| 10 | Confirmation gating: yes executes, no adapts, timeout blocks | three orchestrator tests with scripted gates | PASSED |
| 11 | Bounded loops: max_steps caps runaway tasks; failed repeats stop the task | `test_max_steps_bounds_the_loop`, repeat-failure logic | PASSED |
| 12 | Verification honesty: OPEN_URL reports "unverified" (no evidence = no success claim) | `test_verify_open_url_is_honestly_unverified` | PASSED |
| 13 | LLM provider: JSON repair round, timeout honesty, API key never leaks into logs | stub HTTP server tests incl. log-scan | PASSED |
| 14 | Control socket: JSON round-trips, 0600 permissions, garbage rejected | real AF_UNIX socket tests | PASSED |
| 15 | Daemon lifecycle: start → status → trigger → say → stop; single-instance; health file; silent operation | `scripts/daemon_smoke_test.sh` equivalent (see below) | **PASSED** end-to-end |
| 16 | Honest degradation: missing pactl/ydotool/mic produce clear "unavailable + install hint" results, tasks still complete or block honestly | daemon smoke test + adapter design | VERIFIED (output captured) |
| 17 | Fast-path latency | `laya benchmark` (build container) | **2.1 ms** average across 4 intent classes |
| 18 | Real allowlisted command executes (not mocked) | `test_allowlisted_command_runs_for_real` → `uname -r` output returned | PASSED |
| 19 | Duplicates found but never deleted | real tmp-dir filesystem test | PASSED |

Daemon smoke evidence (abridged, real output):

```
$ laya status   → {"ok": true, "version": "0.1.0", "pid": …, "uptime_s": 1.9,
                   "active_task": null, "last_task": {}}
$ laya trigger toggle → {"ok": true, "result": "recording"}
$ laya trigger cancel → {"ok": true, "result": "cancelled"}
$ laya say "set volume to 40"
  fastpath action failed, escalating to the decision engine:
    pactl not installed (pacman -S libpulse)
  task …: set volume to 40 -> done (mock provider has no script)
  [done] …
  - SET_VOLUME(op='set', level=40) -> unavailable (unverified)
$ laya stop → {"ok": true, "stopping": true}; socket removed on shutdown
```

## PENDING on-device verification (your LOQ laptop)

These paths are implemented, capability-gated and covered by tests/fakes -
but their real-desktop behaviour can only be verified on the machine:

| Path | Verify with |
|---|---|
| AT-SPI2 element trees on Plasma 6 (Kate, Chrome, Dolphin) | `pytest -m on_device -k atspi`; `laya doctor` → atspi ok |
| KWin scripting window list/activate/close via journal handoff | `pytest -m on_device -k kwin` |
| ydotool input injection (type/click/scroll/key) incl. hold-mode activation | `pytest -m on_device` scenarios 3,6,7,8 |
| faster-whisper small.en accuracy/latency on Ryzen 5/7 + optional CUDA | `pytest -m on_device -k microphone`; `laya benchmark` |
| Audio capture + VAD end-of-utterance with your microphone | scenario 15 (manual) |
| pactl volume verification, playerctl, brightnessctl, Spectacle | scenarios + `laya doctor` |
| OpenAI-compat provider against a real endpoint (Ollama or remote) | `laya say "open kate"` with provider configured |
| **Jev/TypeSafe API contract** - the adapter's request/response encoding is a best-effort from public descriptions; the official API reference could not be fetched from the build container. Check docs, adjust `decide/jev.py` if needed (one isolated file) | configure `provider = "jev"` + key, run a goal |
| Meta+Alt shortcut availability/conflict vs Polonium | KDE Shortcuts settings + scenario 2 |

## Known limitations (honest list)

- Drag & drop is not implemented (no reliable Wayland method; documented as
  unsupported rather than half-working).
- Generic "change this setting" beyond volume/media/brightness is not
  implemented (capability matrix says so; KDE system settings automation
  needs per-setting adapters).
- Vision (multimodal screenshot understanding) is a stub behind a
  privacy-gated provider flag - not enabled, not advertised.
- The KWin journal handoff for window listing depends on user journal access;
  the QFile fallback is attempted first. Which one works on your Plasma
  build is an on-device check.
- `switch_tab` uses Ctrl+PgUp/PgDn which most apps honour; Firefox may need
  Ctrl+Tab - configurable in the adapter if needed.
