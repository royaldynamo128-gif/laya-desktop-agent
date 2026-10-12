# Capability Matrix

Laya never assumes an integration works because it is installed. Every
capability below is probed at runtime by `laya doctor`, and adapters refuse
honestly (with the exact install command) when their backend is missing.

## How to generate this matrix on YOUR machine

```bash
laya doctor          # human-readable
laya doctor --json   # machine-readable
```

## Build-container reference matrix (real output, real absences)

```
[MISS] session                XDG_SESSION_TYPE=unset (headless environment)
[MISS] session_bus            no D-Bus session bus
[MISS] atspi                  pyatspi import failed (not installed here)
[ok  ] gdbus                  present
[ok  ] gio                    present (2.84.4)
[MISS] ydotool                binary not found
[MISS] wtype                  binary not found (wlroots-only; not needed on KWin)
[MISS] xdotool                binary not found (X11-only; not needed on Wayland)
[MISS] pactl / playerctl / brightnessctl / spectacle / grim    binaries not found
[ok  ] tesseract              present (tesseract 5.5.0)
[ok  ] espeak-ng              present (1.52.0)
[MISS] gtk-launch             binary not found
[MISS] sounddevice / webrtcvad / faster_whisper / dbus_next / evdev   python modules
[ok  ] playwright*            present in the test interpreter
[ok  ] pytesseract*           present in the test interpreter
[MISS] microphone             sounddevice not installed
[MISS] decision_provider_key  LAYA_API_KEY not set (unneeded for local endpoints)
```
*playwright/pytesseract are probed per-interpreter: the `laya` console script
used Python 3.13 in the container while the test suite ran under 3.12 - both
reports are correct for their interpreters. This is why SETUP.md insists on
the one-interpreter rule.

## Feature → capability mapping

| Feature | Needs | Degrades to |
|---|---|---|
| Voice input | sounddevice + microphone + faster-whisper | `laya say` text fallback (same engine) |
| Global hotkey | KDE custom shortcut (always) / evdev / KWin script | `laya trigger` command |
| Precise clicks/typing | AT-SPI2 bridges enabled | ydotool pointer + typing (less precise) |
| Window management | KWin scripting (gdbus + session bus) | AT-SPI window list (slower) |
| Web page open | gio/xdg-open | n/a - present everywhere |
| Page read/fill | playwright (+chromium for launch mode; CDP port for your browser) | READ_TEXT via AT-SPI window text |
| Volume / media / brightness | pactl / playerctl / brightnessctl | honest "unavailable + install hint" |
| Screenshot / OCR | spectacle (+ tesseract for OCR) | skipped when absent |
| Model decisions | any OpenAI-compatible endpoint; no key needed for local | mock provider (dev) - engine still runs |
| Spoken replies | espeak-ng (optional) | silent operation (default) |

## Explicitly unsupported (documented, not hidden)

- Permanent file deletion (trash only, by design).
- sudo / privilege escalation (denied by policy, by design).
- Sending messages/email, payments, publishing (no action types exist).
- Drag & drop (no reliable Wayland method in v0.1.0).
- X11-only tools (wmctrl, xdotool under Wayland) - probed but never assumed.
