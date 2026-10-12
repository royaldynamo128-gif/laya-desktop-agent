# Configuration Reference

Layering: built-in defaults ← `~/.config/laya/laya.toml` (or `$LAYA_CONFIG`,
or `--config`) ← `LAYA_*` environment overrides. An unknown key or an
out-of-range value refuses to load with a message naming the section and key.
The fully-commented template is `config/laya.example.toml`.

Environment overrides: `LAYA_LOG_LEVEL`, `LAYA_ACTIVATE_MODE` (toggle|hold),
`LAYA_PROVIDER`, `LAYA_BASE_URL`, `LAYA_MODEL`, `LAYA_STT_MODEL`,
`LAYA_CONFIG` (config path). The API key itself is read at runtime from the
variable NAMED by `decide.api_key_env` (default `LAYA_API_KEY`) - it is never
stored in config, never logged.

## Sections

### [general]
`log_level` (DEBUG…ERROR), `log_json`, `log_file` (empty = state dir),
`speak_responses` (spoken completion reports; default false = silent),
`ack_beep`.

### [activation]
`mode`: `toggle` (press→record; press again / stop speaking→transcribe - works
with any KDE shortcut) or `hold` (true push-to-talk; needs the evdev backend,
the only one that sees key-release on Wayland). `backend`: `auto` (evdev →
kwin-script → cli), `cli`, `evdev`, `kwin-script`. `shortcut_hint` is
documentation only - the real binding is KDE's. `debounce_ms` swallows
duplicate key events (double-fire protection). `min_utterance_ms` discards
noise-length blips. `max_utterance_s` hard cap. `stop_words`,
`cancel_words`, `stop_dictation_words` - always honoured, even mid-dictation.
`enable_handsfree` (reserved; wake-word mode is not implemented in 0.1.0).

### [audio]
`device` (empty = default; else substring match on the PortAudio device
name), `sample_rate` (16000 recommended for whisper), `frame_ms` (10/20/30),
`channels`, `reconnect_attempts`, `reconnect_backoff_ms`.

### [vad]
`engine` (`auto` picks webrtcvad when installed, else the zero-dependency
energy VAD), `energy_threshold` (RMS; raise if fan noise triggers it, lower
if soft speech is cut), `silence_ms` (trailing silence that ends an
utterance), `max_silence_s` (give up waiting for speech),
`min_speech_ms` (bursts shorter than this are noise).

### [stt]
`backend` (`faster-whisper` | `mock`), `model` (`small.en` recommended on
your hardware; `tiny.en` for speed, `distil-small.en` for a middle ground),
`device` (`auto`|`cpu`|`cuda` - CPU int8 by default so your RTX 3050 stays
free; CUDA float16 uses ≈1 GB VRAM), `compute_type`, `languages`
(`["en"]`; add `"hi"` - code-mixed Hinglish accuracy varies, honestly),
`initial_prompt` (bias vocabulary: "Chrome, Kate, Dolphin, Konsole, ydotool"),
`beam_size`, `persist_transcripts` (false = memory only),
`transcript_retention_hours`.

### [intent]
`fastpath_enabled` (keep on - deterministic, free), `dictation_apps`
(candidates for "write this in my notes"), `app_aliases` (spoken name →
.desktop id or name; extend freely, e.g. `vs code = code`).

### [decide]
`provider` (`openai-compat` | `jev` | `mock`), `base_url`, `model`,
`api_key_env`, `temperature` (0.0 recommended - decisions, not poetry),
`timeout_s`, `max_context_elements` / `max_context_chars` (how much of the
desktop state each decision sees), `max_steps` (hard bound per task),
`step_retries`, `confirm_timeout_s`.

### [observe]
`use_atspi`, `use_kwin`, `use_ocr`, `use_vision` (all privacy/CPU knobs),
`max_elements`, `element_max_depth`, `stale_after_ms`.

### [act]
`input_backend` (`auto` prefers AT-SPI element actions, falls back to
ydotool), `typing_delay_ms`, `browser`, `browser_mode` (`cdp` = your browser
via `--remote-debugging-port`; `launch` = own headless Chromium),
`cdp_port`, `action_timeout_s`.

### [policy]
`confirm_high` (confirmation for HIGH-risk actions; keep true),
`allow_shell_diagnostics`, `trash_not_delete` (always true in spirit -
there is no delete code path), `max_bulk_file_ops`, `require_password_confirm`,
`protected_paths`, `extra_shell_allowlist` (e.g. `["fastfetch"]` - appended
to the built-in read-only allowlist).

### [files]
`search_roots` (also defines where file WRITES are allowed besides $HOME),
`duplicate_min_bytes`.

### [service]
`single_instance`, `control_socket` (default
`$XDG_RUNTIME_DIR/laya/control.sock`, mode 0600), `health_file`,
`hotkey_listener`.

### [privacy]
`upload_screenshots` (false; no provider in 0.1.0 sends images anyway),
`log_retention_days`, `max_transcript_chars_logged`.

## Paths

| Purpose | Default |
|---|---|
| Config | `~/.config/laya/laya.toml` |
| State (lock, health, logs) | `~/.local/state/laya/` |
| Data (screenshots, transcripts) | `~/.local/share/laya/` |
| Control socket | `$XDG_RUNTIME_DIR/laya/control.sock` |
