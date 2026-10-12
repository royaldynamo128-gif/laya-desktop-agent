# Baseline Audit & On-Device Audit Kit

## Part 1 - What was audited at build time (and what could not be)

### The build environment (fully verified)

The workspace this project was built in is a **Debian 13 (trixie) container**:
kernel 5.10.134, 2-core Intel Xeon, 4.1 GiB RAM, no GPU, no graphical
session (`XDG_SESSION_TYPE`, `DISPLAY`, `WAYLAND_DISPLAY` all unset), no
D-Bus session bus, no sound devices, no microphone. Python 3.12.15 (tests)
and 3.13 (console script), pytest 9.0.2, Playwright 1.57 + Chromium,
Tesseract 5.5.0, gdbus/busctl/espeak-ng/gio present.

Consequences respected throughout the build:

1. **No existing Laya repository was accessible** - a filesystem search found
   none. The audit of your existing voice-agent code therefore could not be
   performed here; the clean rebuild proceeded per your decision framework
   (option 3). Part 2 below is the audit kit to reconcile your repo against
   this build if you provide it.
2. **Every laptop-specific behaviour is capability-gated**, never assumed:
   AT-SPI, KWin, ydotool, audio, whisper - each has a runtime probe, honest
   unavailability handling, and an on-device test.
3. **Recorded specs were never treated as facts.** They live in
   `docs/recorded_specs.json` marked unverified, including the known
   discrepancies (Ryzen 5 7235HS vs Ryzen 7 7435HS, kernel version).

### Jev / TypeSafe AI (verified real, contract unverified)

Web search confirmed: TypeSafe AI is a real AI lab; Jev is its "System One"
decision model - typed questions + state in, typed decisions with
probabilities/confidence out. Third-party pages describe a hosted HTTPS API
(`POST .../api/v1/decide`, `jv_live_...` bearer keys). The official API
reference could not be retrieved from the build environment, so the
`JevProvider` adapter (`src/laya/decide/jev.py`) encodes the contract as
best-effort and is explicitly marked for verification against official docs.
The default provider is any OpenAI-compatible endpoint, so this gap blocks
nothing.

## Part 2 - On-device audit kit (run on the laptop)

### 2a. System inventory vs recorded specs

```bash
laya inventory --json > docs/inventory-$(date +%F).json
```

Runs the mandatory read-only commands from the brief (`uname -a`,
`/etc/os-release`, `lscpu`, `free -h`, `lsblk`, `df -h`, `lspci`,
`nvidia-smi`, session env, python/node/audio info) and diffs against
`docs/recorded_specs.json`, flagging conflicts (e.g. the CPU model
discrepancy) with "live value wins". Keep the output in `docs/` as the
authoritative baseline. It contains no credentials.

### 2b. Capability matrix

```bash
laya doctor --json > docs/doctor-$(date +%F).json
```

### 2c. Auditing YOUR existing Laya code against this build

If you can provide the old repository (zip or git URL), check it against
this list - these were the brief's audit points and where each lives in the
new build:

| Audit point (from your brief) | New home |
|---|---|
| Voice activation & hotkey reliability | `voice/activation.py`, `voice/hotkey.py` (debounce, toggle/hold, cancel) |
| Microphone capture & device selection | `voice/capture.py` (device match, reconnect) |
| Recognition accuracy & latency | `stt/whisper_local.py` + `laya benchmark` |
| Model routing & command classification | `intent/router.py`, `intent/fastpath.py`, `decide/provider.py` |
| Desktop interaction on KDE Wayland | `act/*`, `observe/kwin.py` |
| Accessibility discovery & element selection | `observe/atspi.py`, `decide/schema.py` (ElementRef) |
| Keyboard/mouse execution | `act/input.py` (AT-SPI actions → ydotool fallback) |
| Multi-step orchestration | `orch/loop.py` |
| Error recovery & action verification | `orch/loop.py` retry/verify, `act/executor.py` verify |
| Concurrency & duplicate commands | single-flight + debounce + audio-hash dedupe |
| GPU/RAM consumption | CPU-int8 default STT; `laya benchmark` measures |
| Startup/restart/crash recovery & logging | `service/daemon.py`, `log.py` |
| Unexpected popups/overlays | confirmation gate + honest BLOCKED reports |
| KWin/Polonium conflicts | no KWin changes; shortcut conflict guidance in SETUP.md |

Common failure patterns from the brief, each with a designed fix here:
duplicate key events → `ActivationMachine` debounce (tested); retranscribed
utterances → sha1 dedupe in `stt/pipeline.py` (tested); tasks marked done on
issue-not-outcome → `verify()` with honest `unverified` (tested); model
free-form output parsed with regexes → strict typed schema, one bounded
repair round (tested); sudo suggestions from models → no such action type +
policy deny (tested).

### 2d. Acceptance

```bash
pytest -m on_device     # 15 scenarios; skips explain themselves
```
