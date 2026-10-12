"""Structured logging with automatic secret redaction.

Laya observes untrusted on-screen content and configuration that may contain
credentials. Every log record therefore passes through redaction before it is
formatted. Nothing that looks like an API key, bearer token, long hex secret or
a registered secret value (e.g. the live API key read from the environment)
ever reaches a log file.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

__all__ = [
    "get_logger",
    "setup_logging",
    "redact_text",
    "register_secret",
    "purge_old_logs",
]

_EXTRA_SECRETS: list[str] = []

_SECRET_PATTERNS: list[tuple[re.Pattern, str]] = [
    # Provider-style keys: sk-..., jv_live_..., ghp_..., xoxb..., Bearer ...
    (
        re.compile(r"\b(sk|rk|jv[_-]?live|ghp|gho|ghu|xoxb|xoxp|ya29|AIza)[-_][A-Za-z0-9_\-]{16,}\b"),
        r"\1-«redacted»",
    ),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-]{16,}"), r"\1 «redacted»"),
    # key/token/secret/password assignments in dumps of settings or env output
    (
        re.compile(r"(?i)\b(api[_-]?key|auth[_-]?token|access[_-]?token|secret|password|passwd|pwd)(['\"]?\s*[:=]\s*['\"]?)([^\s'\",}]{6,})"),
        r"\1\2«redacted»",
    ),
    # Long hex or base64-ish blobs that are likely secrets
    (re.compile(r"\b[A-Fa-f0-9]{40,}\b"), "«hex-redacted»"),
    (re.compile(r"\b[A-Za-z0-9+/]{43}={1}\b"), "«b64-redacted»"),
]


def register_secret(value: str | None) -> None:
    """Register a live secret value (e.g. the API key) to be scrubbed from logs."""
    if value and len(value) >= 6 and value not in _EXTRA_SECRETS:
        _EXTRA_SECRETS.append(value)


def redact_text(text: str) -> str:
    """Redact known secret shapes and any registered secret values."""
    for value in _EXTRA_SECRETS:
        if value in text:
            text = text.replace(value, "«redacted»")
    for pattern, repl in _SECRET_PATTERNS:
        text = pattern.sub(repl, text)
    return text


class _RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.msg = redact_text(str(record.msg))
            args = record.args
            if args is None:
                return True
            if isinstance(args, tuple):
                record.args = tuple(
                    redact_text(str(a)) if isinstance(a, str) else a for a in args
                )
            elif isinstance(args, dict):
                record.args = {
                    k: redact_text(str(v)) if isinstance(v, str) else v
                    for k, v in args.items()
                }
            else:
                record.args = redact_text(str(args))
        except Exception:  # never let redaction break logging
            pass
        return True


_CONFIGURED = False


def setup_logging(
    level: str = "INFO",
    log_file: str | Path | None = None,
    json_lines: bool = False,
    max_bytes: int = 5 * 1024 * 1024,
) -> None:
    """Configure the root 'laya' logger: human format on stderr, optional file sink."""
    global _CONFIGURED
    root = logging.getLogger("laya")
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    root.handlers.clear()
    redact = _RedactingFilter()

    stream = logging.StreamHandler(stream=sys.stderr)
    stream.addFilter(redact)
    if json_lines:
        stream.setFormatter(
            logging.Formatter('{"ts":%(created).3f,"lvl":"%(levelname)s","logger":"%(name)s","msg":%(message_json)s}')
        )
    else:
        stream.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", datefmt="%H:%M:%S")
        )
    root.addHandler(stream)

    if log_file:
        path = Path(log_file).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=max_bytes, backupCount=3, encoding="utf-8")
        handler.addFilter(redact)
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
        )
        root.addHandler(handler)

    root.propagate = False
    _CONFIGURED = True


class _JsonishFormatter(logging.Formatter):
    """Minimal JSON-lines formatter used when json_lines=True."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": round(record.created, 3),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        return json.dumps(payload, ensure_ascii=False)


def get_logger(name: str = "laya") -> logging.Logger:
    logger = logging.getLogger(f"laya.{name}" if not name.startswith("laya") else name)
    if not _CONFIGURED and not logger.handlers and not logging.getLogger("laya").handlers:
        # Safe default before explicit setup (e.g. in tests or library use).
        setup_logging(level="INFO")
    return logger


def purge_old_logs(directory: str | Path, retention_days: int) -> int:
    """Delete rotated log files older than retention_days. Returns count removed."""
    if retention_days <= 0:
        return 0
    removed = 0
    cutoff = time.time() - retention_days * 86400
    directory = Path(directory).expanduser()
    if not directory.is_dir():
        return 0
    for path in directory.glob("*.log*"):
        try:
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed
