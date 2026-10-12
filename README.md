# Laya AI

A voice-controlled computer-use agent for **Arch Linux / KDE Plasma / Wayland**.
You speak a goal - Laya plans structured actions, executes them on your real
desktop through an **observe-act-verify loop**, and reports only verified results.

> **"Open Chrome, go to YouTube, search for this video."** - and it actually
> does it, on your machine, without you dictating every click.

## Status - read this first

Laya 0.1.0 was built and tested in a **headless Debian 13 build container**.
There, the full engine runs green: 97 automated tests pass, including **real
Chromium automation and real Tesseract OCR**; a background-daemon smoke test
exercises start -> trigger -> command -> stop.

What that environment **cannot** verify: your microphone, AT-SPI2 on your
Plasma session, KWin scripting, ydotool input injection, faster-whisper
transcription accuracy, and any live model endpoint. Those paths are
implemented behind runtime capability probes and are verified **on your
laptop** with three commands (see below). Nothing is claimed to work without
its verification step - `laya doctor` always tells the truth about the machine
it runs on.

## What Laya does

- **Voice activation** - toggle or true push-to-talk, debounced against
  duplicate key events, cancel any time ("stop" / "cancel" always win).
- **Local speech recognition** - faster-whisper on CPU (default) or CUDA,
  VAD-trimmed utterances, English/Indian-English tuned, Hindi/Hinglish
  configurable; transcripts never touch disk unless you opt in.
- **Deterministic fast paths** - "open chrome", "volume down", "scroll up",
  "open youtube and search for lofi" are resolved by code in ~2 ms, no model
  call, no network.
- **Decision engine** - for anything ambiguous, a provider (default: any
  OpenAI-compatible endpoint such as local Ollama; Jev/TypeSafe adapter
  included) chooses exactly **one** next action per step from a strictly
  validated, typed action schema. The model can never emit shell code, sudo,
  or coordinates - there is no such action type.
- **Accessibility-first desktop control** - AT-SPI2 element trees (labels,
  roles, actions) drive clicks and typing; Playwright covers browser pages;
  KWin scripting manages windows; OCR is the last resort. Never blind
  coordinate clicking when a named control exists.
- **Safety policy, enforced in code** - independent risk classification;
  confirmation gates for bulk/high-impact actions; file deletion does not
  exist (trash only); `~/.ssh`, `~/.gnupg`, KWin/systemd config are protected;
  sudo is denied outright; password fields are masked everywhere and never
  echoed.
- **Silent background operation** - no windows, no tray, no notifications; a
  0600 control socket, a health file, and single-instance locking. Autostart
  is only ever installed by your explicit command.

## Quick start (on the laptop)

```bash
# 1. system packages (Arch)
sudo pacman -S --needed ydotool pactl playerctl brightnessctl spectacle \
    tesseract python-pyatspi glib2

# 2. python package with the extras you want
pip install --user -e '.[voice,stt,browser,ocr,dbus,all]'   # pick your set
playwright install chromium          # only for the browser extra

# 3. enable the ydotool daemon (input injection)
sudo usermod -aG input $USER         # log out/in afterwards
systemctl --user enable --now ydotool

# 4. see exactly what works on your machine
laya doctor

# 5. bind a shortcut: System Settings -> Shortcuts -> Custom Shortcuts
#    New -> Command: `laya trigger toggle`  -> e.g. Meta+Alt+Space

# 6. run it
laya daemon &

# text fallback (no microphone needed) - same engine:
laya say "open kate"
laya say "open youtube and search for arch linux"
laya say --dry "move the report to my documents"   # plan only, executes nothing
```

Full setup, including CDP mode for browser automation and the KWin-script
trigger: **docs/SETUP.md**. Every configuration key: **docs/CONFIGURATION.md**.

## Verify on your machine

```bash
pytest                # engine suite (headless, no desktop needed)
pytest -m on_device   # real-desktop acceptance: the 15 scenarios
laya inventory        # read-only hardware/software baseline vs recorded specs
laya benchmark        # measured latencies - real numbers, no claims
```

## Repository layout

```
src/laya/
  config.py  log.py  platform.py     config/logging/capability probes
  intent/                      router, deterministic fast paths, .desktop app index
  decide/                      typed action schemas, providers (OpenAI-compat, Jev, mock)
  policy/                      risk classification, shell allowlist
  observe/                     snapshots, AT-SPI2, KWin, OCR/vision fallback
  act/                         executor + apps/windows/input/browser/files/terminal/system
  orch/                        the observe-act-verify state machine
  voice/                       activation, hotkey backends, capture, VAD
  stt/                         transcriber, faster-whisper, utterance pipeline
  feedback/  service/          optional TTS; daemon, control socket, D-Bus trigger
  cli.py                       laya say/repl/status/stop/trigger/confirm/doctor/...
tests/                         unit + fake-desktop e2e + real-infrastructure + on-device
docs/                          architecture, setup, security, verification, ...
config/laya.example.toml       fully commented reference configuration
```

## Design commitments

1. **Honesty over demos** - a skipped test says why; an unavailable backend
   says what to install; verification never upgrades "probably worked" to
   "verified".
2. **The model proposes, the code disposes** - every action passes schema
   validation and an independent policy before execution; the model cannot
   lower its own risk level.
3. **Local by default** - local transcription, local decision endpoint, no
   screenshot uploads, no transcripts on disk.
4. **Wayland is first-class** - AT-SPI2, KWin scripting, D-Bus, xdg-desktop
   conventions; no X11 fallback is *assumed*, and the session is never
   switched to X11 for convenience.

License: MIT (your personal project - do what you want).
