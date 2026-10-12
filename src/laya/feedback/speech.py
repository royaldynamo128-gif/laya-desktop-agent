"""Spoken feedback - optional, brief, off by default (silent background rule).

espeak-ng is used when configured; any failure is swallowed silently because
feedback must never break task execution. Responses are capped short - Laya
speaks one-sentence completion reports, never logs."""

from __future__ import annotations

import shutil
import subprocess
import threading

from ..config import LayaConfig
from ..log import get_logger

log = get_logger("feedback.speech")

MAX_SPOKEN_CHARS = 300


class Speaker:
    def __init__(self, cfg: LayaConfig) -> None:
        self.cfg = cfg
        self._espeak = shutil.which("espeak-ng") or shutil.which("espeak")
        self.enabled = bool(cfg.general.speak_responses and self._espeak)

    def say(self, text: str) -> None:
        if not self.enabled or not text:
            return
        text = text.strip().replace("\n", " ")[:MAX_SPOKEN_CHARS]

        def speak() -> None:
            try:
                subprocess.run(
                    [self._espeak, "-s", "165", "--", text],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                log.debug("tts failed: %s", exc)

        threading.Thread(target=speak, daemon=True, name="laya-tts").start()

    def ack(self) -> None:
        """Brief acknowledgement that recording started (optional)."""
        if self.cfg.general.ack_beep:
            self.say("listening")
