# Setup on Arch Linux / KDE Plasma 6 / Wayland

Every step is verified by a probe - run `laya doctor` after each section and
the matrix tells you exactly what became available. Nothing here changes your
KWin config, Polonium, wallpaper, themes or keyboard layout.

## 1. System packages

```bash
sudo pacman -S --needed \
    ydotool            # input injection under Wayland (uinput)
    libpulse           # pactl for volume control + verification
    playerctl          # MPRIS media control
    brightnessctl      # backlight control
    spectacle          # screenshots (KDE, works on Wayland)
    tesseract          # OCR engine (optional fallback)
    tesseract-data-eng # OCR English data
    glib2              # gio (trash, launch, open)
    python-pyatspi     # AT-SPI2 accessibility bindings (or pip install pyatspi)
```

## 2. Python environment

```bash
cd laya
python -m venv ~/.venvs/laya && source ~/.venvs/laya/bin/activate
pip install -e '.[voice,stt,browser,ocr,dbus]'   # pick extras, or '.[all]'
playwright install chromium                       # only for the browser extra
```

> **One interpreter rule:** `laya doctor` probes the interpreter that runs
> `laya`. If you install extras into a venv, run `laya` from that same venv
> (`~/.venvs/laya/bin/laya` or after activation), otherwise the probes will
> honestly report the extras as missing.

## 3. Input injection (ydotool)

KWin on Wayland does not let applications synthesize input. ydotool does it
at the uinput level:

```bash
sudo usermod -aG input "$USER"        # then log out and back in
sudo pacman -S ydotool
# ydotoold must run with permission on its socket (Arch ships a unit):
systemctl --user enable --now ydotool
# if the user unit cannot access /dev/uinput, use the system unit:
# sudo systemctl enable --now ydotool   (socket: /run/ydotool-socket)
export YDOTOOL_SOCKET=/run/ydotool-socket   # add to ~/.profile / fish config
```

Verify: `laya doctor` → `ydotool`, `ydotool_socket` both `ok`.

## 4. Accessibility (AT-SPI2) - makes Laya precise

For Qt/KDE apps and Chromium/Electron browsers to expose their UI trees:

```bash
# ~/.config/plasma-workspace/env/atspi.sh (create if missing):
export QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1
export GTK_MODULES=gail:atk-bridge
export ACCESSIBILITY_ENABLED=1        # Chromium/Electron (Chrome, Brave, Edge, VS Code)
```

Re-login after creating the file. Verify: open Kate, then
`laya doctor` → `atspi` ok, and `pytest -m on_device -k atspi` returns a
real element tree.

## 5. Voice activation

**Option A (recommended, works everywhere):** KDE custom shortcut.
System Settings → Shortcuts → Custom Shortcuts → New → Global Shortcut →
Command/URL → Trigger: `Meta+Alt+Space` (or any free combo - check for
conflicts with Polonium) → Action: `laya trigger toggle`.
Toggle semantics: press → record; press again, or just stop speaking (VAD
end-of-utterance) → transcribe.

**Option B (true push-to-talk):** evdev backend.
```bash
pip install evdev            # included in the [all] extra
# your user must be in the input group (step 3)
# [activation] mode = "hold", backend = "evdev" in laya.toml
```
Laya then watches Meta+Alt directly (press and hold to talk). Avoid also
binding Meta+Alt in KDE or the events will double-fire (the debouncer will
still swallow duplicates, but keep them distinct).

**Option C (KWin script):** `laya install --kwin-script` registers a KWin
script that calls Laya over D-Bus when `Meta+Alt+Space` fires. Requires
`pip install dbus-next` and a session bus. Enable it in System Settings →
KWin Scripts if auto-load did not pick it up.

Escape-style cancellation: say "cancel", press the hotkey again quickly
(too-short activations are discarded as noise), or `laya trigger cancel`.

## 6. Decision provider

Default: local Ollama (no key, no network):
```bash
ollama pull qwen2.5:7b-instruct      # ~4.7 GB, fits 24 GiB RAM easily
systemctl --user enable --now ollama
```
Any OpenAI-compatible endpoint works - change `[decide] base_url` + `model`.
Remote providers need `export LAYA_API_KEY=...` (the key is read from the
environment, scrubbed from all logs). The Jev/TypeSafe adapter
(`provider = "jev"`) must be checked against the official TypeSafe API docs
first - see docs/VERIFICATION.md.

## 7. Browser automation (optional but recommended)

- Plain "open this website" always works via `gio open` - no setup.
- Page reading / form filling uses Playwright:
  - **launch mode** (default, zero setup): Laya uses its own headless
    Chromium for extraction tasks. No access to your logged-in sessions.
  - **cdp mode** (your real browser session): start the browser with
    `google-chrome-stable --remote-debugging-port=9222` (same for Brave/Edge;
    make a copy of your profile or use a separate profile directory for
    safety). Laya attaches read/act through CDP with the access you already
    have - it never bypasses authentication, paywalls or anti-bot checks.

## 8. Run

```bash
laya daemon &            # silent background agent
laya status              # pid, uptime, active/last task
laya say "open kate"     # text fallback through the same engine
laya stop                # graceful shutdown
```

Autostart (explicit opt-in only - Laya never installs itself):
```bash
laya install --autostart     # writes ~/.config/autostart/laya.desktop
```

## 9. On-device verification

```bash
laya doctor                   # capability matrix - everything green?
pytest                        # engine suite
pytest -m on_device           # the 15 real-desktop acceptance scenarios
laya inventory                # hardware/software baseline vs recorded specs
laya benchmark                # measured latencies
```

Known-good expectation on the LOQ: all probes `ok` except possibly `wtype`
(not needed on KWin), `grim` (wlroots-only), and `decision_provider_key`
(unneeded for local Ollama). Anything else showing `MISS` maps to a step
above.
