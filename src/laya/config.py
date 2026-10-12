"""Typed, validated configuration.

Layering: built-in defaults <- TOML file (~/.config/laya/laya.toml) <- LAYA_* env overrides.
Secrets are NEVER stored in config files: the decision provider reads its key from the
environment variable named by `decide.api_key_env` (default LAYA_API_KEY) or from a
session keyring at runtime. The config only ever holds the *name* of the variable.
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any, get_type_hints

try:  # Python >= 3.11
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib  # type: ignore


class ConfigError(Exception):
    """Raised when a configuration value is missing, malformed or out of range."""


def _xdg(env: str, default: str) -> Path:
    return Path(os.environ.get(env) or Path.home() / default)


# --------------------------------------------------------------------------- #
# Sections
# --------------------------------------------------------------------------- #


@dataclass
class GeneralConfig:
    log_level: str = "INFO"
    log_json: bool = False
    log_file: str = ""  # empty = state_dir/laya.log
    speak_responses: bool = False  # spoken completion reports (off = fully silent)
    ack_beep: bool = False  # brief optional acknowledgement when recording starts


@dataclass
class ActivationConfig:
    # toggle: hotkey starts recording, VAD end-of-utterance or repeat press stops it.
    #   Works with ANY KDE shortcut mechanism (System Settings custom shortcut ->
    #   `laya trigger toggle`), because KDE shortcuts do not expose key-release.
    # hold: true push-to-talk press/release - requires the evdev backend
    #   (user in `input` group) because only it can see key-release events.
    mode: str = "toggle"  # "toggle" | "hold"
    backend: str = "auto"  # "auto" | "cli" | "evdev" | "kwin-script"
    shortcut_hint: str = "Meta+Alt+Space"
    debounce_ms: int = 140  # ignore duplicate key events within this window
    min_utterance_ms: int = 300  # discard ultra-short blips (double press, coughs)
    max_utterance_s: float = 25.0
    stop_words: list[str] = field(default_factory=lambda: ["stop", "stop it"])
    cancel_words: list[str] = field(default_factory=lambda: ["cancel", "never mind", "forget it"])
    stop_dictation_words: list[str] = field(
        default_factory=lambda: ["stop dictation", "end dictation", "that's all", "thats all"]
    )
    enable_handsfree: bool = False  # optional always-listening wake word (not default)


@dataclass
class AudioConfig:
    device: str = ""  # empty = system default; else substring/regex of device name
    sample_rate: int = 16000
    frame_ms: int = 20  # VAD frame size (10 | 20 | 30 for webrtcvad)
    channels: int = 1
    reconnect_attempts: int = 3
    reconnect_backoff_ms: int = 600


@dataclass
class VadConfig:
    engine: str = "auto"  # "auto" | "webrtc" | "energy"
    energy_threshold: float = 550.0  # RMS threshold for the pure-python VAD
    silence_ms: int = 650  # trailing silence that ends an utterance
    max_silence_s: float = 6.0  # give up waiting if no speech at all
    min_speech_ms: int = 280  # shorter bursts are treated as noise


@dataclass
class SttConfig:
    backend: str = "faster-whisper"  # "faster-whisper" | "mock" (text fallback dev)
    model: str = "small.en"  # tiny.en/base/small/small.en/distil-small.en/...
    device: str = "auto"  # "auto" | "cpu" | "cuda"
    compute_type: str = "auto"  # "auto" | int8 | float16 | ...
    languages: list[str] = field(default_factory=lambda: ["en"])  # e.g. ["en","hi"]
    initial_prompt: str = ""  # bias transcription of app names / technical vocab
    beam_size: int = 5
    persist_transcripts: bool = False  # off = transcripts stay in memory only
    transcript_retention_hours: int = 24


@dataclass
class IntentConfig:
    fastpath_enabled: bool = True
    dictation_apps: list[str] = field(
        default_factory=lambda: ["kate", "kwrite", "obsidian", "notes", "xpad"]
    )
    app_aliases: dict[str, str] = field(
        default_factory=lambda: {
            "chrome": "google-chrome",
            "google chrome": "google-chrome",
            "edge": "microsoft-edge",
            "notes": "kate",
            "editor": "kate",
            "files": "dolphin",
            "file manager": "dolphin",
            "terminal": "org.kde.konsole",
        }
    )


@dataclass
class DecideConfig:
    provider: str = "openai-compat"  # "openai-compat" | "jev" | "mock"
    base_url: str = "http://127.0.0.1:11434/v1"  # any OpenAI-compatible endpoint
    model: str = "qwen2.5:7b-instruct"  # local default; replace freely
    api_key_env: str = "LAYA_API_KEY"  # NAME of env var - never the key itself
    temperature: float = 0.0
    timeout_s: float = 45.0
    max_context_elements: int = 70
    max_context_chars: int = 7000
    max_steps: int = 16  # hard bound on actions per task (no runaway loops)
    step_retries: int = 1  # bounded retries per failed action
    confirm_timeout_s: float = 60.0


@dataclass
class ObserveConfig:
    use_atspi: bool = True
    use_kwin: bool = True
    use_ocr: bool = False  # OCR only when enabled - costs CPU per frame
    use_vision: bool = False  # multimodal model analysis of screenshots (privacy-sensitive)
    max_elements: int = 350
    element_max_depth: int = 14
    stale_after_ms: int = 1500  # snapshot older than this is re-observed before acting


@dataclass
class ActConfig:
    input_backend: str = "auto"  # "auto" | "atspi" | "ydotool" | "wtype" | "xdotool"
    typing_delay_ms: int = 8
    browser: str = "auto"  # "auto" | "chromium" | "chrome" | "brave" | "edge" | "firefox"
    browser_mode: str = "cdp"  # "cdp" = attach to your browser | "launch" = own instance
    cdp_port: int = 9222
    action_timeout_s: float = 12.0


@dataclass
class PolicyConfig:
    confirm_high: bool = True  # require explicit confirmation before high-impact actions
    allow_shell_diagnostics: bool = True  # allowlisted read-only commands only
    trash_not_delete: bool = True  # file removal uses the trash, never unlink
    max_bulk_file_ops: int = 25  # more file operations than this requires confirmation
    require_password_confirm: bool = True  # typing into password fields needs confirmation
    protected_paths: list[str] = field(
        default_factory=lambda: ["~/.ssh", "~/.gnupg", "~/.config/systemd", "~/.config/kwin"]
    )
    extra_shell_allowlist: list[str] = field(default_factory=list)  # e.g. ["fastfetch"]


@dataclass
class FilesConfig:
    search_roots: list[str] = field(
        default_factory=lambda: ["~/Downloads", "~/Documents", "~/Desktop", "~/Projects"]
    )
    duplicate_min_bytes: int = 1_048_576  # ignore tiny files in duplicate scans


@dataclass
class ServiceConfig:
    single_instance: bool = True
    control_socket: str = ""  # empty = $XDG_RUNTIME_DIR/laya/control.sock (0600)
    health_file: str = ""  # empty = state_dir/health.json
    hotkey_listener: bool = True  # start hotkey backend inside the daemon


@dataclass
class PrivacyConfig:
    upload_screenshots: bool = False  # never send screenshots to a provider unless opted in
    log_retention_days: int = 14
    max_transcript_chars_logged: int = 200


@dataclass
class LayaConfig:
    general: GeneralConfig = field(default_factory=GeneralConfig)
    activation: ActivationConfig = field(default_factory=ActivationConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    vad: VadConfig = field(default_factory=VadConfig)
    stt: SttConfig = field(default_factory=SttConfig)
    intent: IntentConfig = field(default_factory=IntentConfig)
    decide: DecideConfig = field(default_factory=DecideConfig)
    observe: ObserveConfig = field(default_factory=ObserveConfig)
    act: ActConfig = field(default_factory=ActConfig)
    policy: PolicyConfig = field(default_factory=PolicyConfig)
    files: FilesConfig = field(default_factory=FilesConfig)
    service: ServiceConfig = field(default_factory=ServiceConfig)
    privacy: PrivacyConfig = field(default_factory=PrivacyConfig)

    # ------------------------------------------------------------------ paths
    @property
    def state_dir(self) -> Path:
        base = _xdg("XDG_STATE_HOME", ".local/state")
        return base / "laya"

    @property
    def data_dir(self) -> Path:
        base = _xdg("XDG_DATA_HOME", ".local/share")
        return base / "laya"

    @property
    def log_file_path(self) -> Path:
        return Path(self.general.log_file).expanduser() if self.general.log_file else self.state_dir / "laya.log"

    @property
    def control_socket_path(self) -> Path:
        if self.service.control_socket:
            return Path(self.service.control_socket).expanduser()
        runtime = os.environ.get("XDG_RUNTIME_DIR")
        if runtime:
            return Path(runtime) / "laya" / "control.sock"
        return self.state_dir / "control.sock"

    @property
    def health_file_path(self) -> Path:
        return Path(self.service.health_file).expanduser() if self.service.health_file else self.state_dir / "health.json"

    # ------------------------------------------------------------- utilities
    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def redacted(self) -> dict[str, Any]:
        """Config as a safe dict (masks nothing extra today because no secret is
        ever stored here; kept as the single print/redact entrypoint)."""
        data = self.to_dict()
        for section in data.values():
            if isinstance(section, dict):
                for key in ("api_key", "token", "secret"):
                    if key in section:
                        section[key] = "«redacted»"
        return data


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #

_EN_BOOL = {"1": True, "true": True, "yes": True, "0": False, "false": False, "no": False}


def _coerce(section_name: str, key: str, annotation: Any, value: Any) -> Any:
    origin = getattr(annotation, "__origin__", None)
    try:
        if annotation is bool:
            if isinstance(value, bool):
                return value
            if isinstance(value, str) and value.lower() in _EN_BOOL:
                return _EN_BOOL[value.lower()]
            raise ConfigError(f"[{section_name}] {key}: expected true/false, got {value!r}")
        if annotation is int and not isinstance(value, bool):
            return int(value)
        if annotation is float and not isinstance(value, bool):
            return float(value)
        if annotation is str:
            if not isinstance(value, str):
                raise ConfigError(f"[{section_name}] {key}: expected string")
            return value
        if annotation is list[str]:
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise ConfigError(f"[{section_name}] {key}: expected list of strings")
            return value
        if annotation is dict[str, str]:
            if not isinstance(value, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in value.items()
            ):
                raise ConfigError(f"[{section_name}] {key}: expected table of string -> string")
            return value
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"[{section_name}] {key}: cannot interpret {value!r} as {annotation}") from exc
    raise ConfigError(f"[{section_name}] {key}: unsupported config type {annotation!r}")


def _apply_section(section_name: str, instance: Any, data: dict[str, Any]) -> list[str]:
    # get_type_hints resolves string annotations (dataclasses stores them as
    # strings under `from __future__ import annotations`).
    known: dict[str, Any] = get_type_hints(type(instance))
    applied: list[str] = []
    for key, value in data.items():
        if key not in known:
            raise ConfigError(
                f"[{section_name}] unknown key '{key}' (known keys: {', '.join(sorted(known))})"
            )
        setattr(instance, key, _coerce(section_name, key, known[key], value))
        applied.append(key)
    return applied


_ENV_MAP = {
    "LAYA_LOG_LEVEL": ("general", "log_level"),
    "LAYA_ACTIVATE_MODE": ("activation", "mode"),
    "LAYA_PROVIDER": ("decide", "provider"),
    "LAYA_BASE_URL": ("decide", "base_url"),
    "LAYA_MODEL": ("decide", "model"),
    "LAYA_STT_MODEL": ("stt", "model"),
}


def config_search_paths(explicit: str | Path | None = None) -> list[Path]:
    paths: list[Path] = []
    if explicit:
        paths.append(Path(explicit))
    elif os.environ.get("LAYA_CONFIG"):
        paths.append(Path(os.environ["LAYA_CONFIG"]))
    else:
        paths.append(Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "laya" / "laya.toml")
    return paths


def load_config(explicit_path: str | Path | None = None) -> LayaConfig:
    """Build a validated LayaConfig from defaults + first existing TOML file + env."""
    cfg = LayaConfig()
    for path in config_search_paths(explicit_path):
        if path.is_file():
            try:
                with open(path, "rb") as fh:
                    raw = tomllib.load(fh)
            except tomllib.TOMLDecodeError as exc:
                raise ConfigError(f"{path}: invalid TOML ({exc})") from exc
            for section_name, data in raw.items():
                if not isinstance(data, dict):
                    raise ConfigError(f"{path}: top-level '{section_name}' must be a table")
                if not hasattr(cfg, section_name):
                    raise ConfigError(
                        f"{path}: unknown section [{section_name}] "
                        f"(known: {', '.join(_section_names())})"
                    )
                _apply_section(section_name, getattr(cfg, section_name), data)
            break
    # Environment overrides (never secrets, only switcheroos for quick testing)
    for env_key, (section, key) in _ENV_MAP.items():
        if os.environ.get(env_key):
            _apply_section(section, getattr(cfg, section), {key: os.environ[env_key]})
    validate(cfg)
    return cfg


def _section_names() -> list[str]:
    return [f.name for f in fields(LayaConfig) if is_dataclass(f.type)]


def validate(cfg: LayaConfig) -> None:
    if cfg.activation.mode not in ("toggle", "hold"):
        raise ConfigError("activation.mode must be 'toggle' or 'hold'")
    if cfg.activation.backend not in ("auto", "cli", "evdev", "kwin-script"):
        raise ConfigError("activation.backend must be one of auto|cli|evdev|kwin-script")
    if cfg.stt.backend not in ("faster-whisper", "mock"):
        raise ConfigError("stt.backend must be 'faster-whisper' or 'mock'")
    if cfg.decide.provider not in ("openai-compat", "jev", "mock"):
        raise ConfigError("decide.provider must be one of openai-compat|jev|mock")
    if cfg.decide.max_steps < 1 or cfg.decide.max_steps > 60:
        raise ConfigError("decide.max_steps must be between 1 and 60")
    if not (0 <= cfg.decide.temperature <= 2):
        raise ConfigError("decide.temperature out of range")
    if cfg.act.browser_mode not in ("cdp", "launch"):
        raise ConfigError("act.browser_mode must be 'cdp' or 'launch'")
    if cfg.vad.engine not in ("auto", "webrtc", "energy"):
        raise ConfigError("vad.engine must be auto|webrtc|energy")
    if cfg.activation.min_utterance_ms < 0 or cfg.activation.debounce_ms < 0:
        raise ConfigError("activation timing values must be >= 0")
    if cfg.policy.max_bulk_file_ops < 1:
        raise ConfigError("policy.max_bulk_file_ops must be >= 1")
    if cfg.general.log_level.upper() not in ("DEBUG", "INFO", "WARNING", "ERROR"):
        raise ConfigError("general.log_level invalid")
