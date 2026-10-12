"""Utterance router: command / dictation / question / control.

Runs BEFORE any model call and before the orchestrator:
- stop/cancel words interrupt the running task (always honoured);
- an active dictation session swallows everything except control words, so
  dictated prose is never mistaken for computer commands ("write everything I
  say in my notes" must not trigger app switching mid-sentence);
- questions about the screen are answered from observation, deterministically;
- everything else is a command for the fast path / decision engine.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum

from ..config import LayaConfig

__all__ = ["Route", "UtteranceKind", "Router", "DictationSession"]


class UtteranceKind(Enum):
    COMMAND = "command"            # operate the computer
    DICTATION = "dictation"        # raw text into the dictation target
    DICTATION_START = "dictation_start"
    QUESTION = "question"          # answer from observation (no action)
    CONTROL_STOP = "control_stop"  # stop the current task
    CONTROL_CANCEL = "control_cancel"
    DICTATION_STOP = "dictation_stop"


@dataclass
class DictationSession:
    target_app: str
    target_window: str = ""
    appended_chars: int = 0


@dataclass
class Route:
    kind: UtteranceKind
    text: str
    target_hint: str = ""          # for DICTATION_START: app to dictate into
    reason: str = ""
    payload: dict = field(default_factory=dict)


_QUESTION_MARKERS = re.compile(
    r"^(what|whats|what's|who|how|why|when|where|which|describe|explain|tell me about|read)\b"
)
_SCREEN_MARKERS = re.compile(r"\b(my screen|the screen|on screen|currently open|right now|open windows?)\b")

_DICTATION_START = re.compile(
    r"^(?:write|type|note|put|take)\s+(?:down\s+)?(?:everything|what|all|this|that|it)\b.*"
    r"(?:notes?|notebook|journal|diary|document|editor|kate|obsidian)"
)
_DICTATION_START_ALT = re.compile(r"^(?:start|begin)\s+(?:a\s+)?dictation\b")


class Router:
    def __init__(self, cfg: LayaConfig) -> None:
        self.cfg = cfg
        self.session: DictationSession | None = None

    # ------------------------------------------------------------------ main
    def classify(self, text: str) -> Route:
        u = re.sub(r"\s+", " ", text.lower().strip())

        # 1. control words always win - even mid-dictation
        stop_words = [w.lower() for w in self.cfg.activation.stop_words]
        cancel_words = [w.lower() for w in self.cfg.activation.cancel_words]
        stop_dict = [w.lower() for w in self.cfg.activation.stop_dictation_words]
        if u in stop_dict:
            return Route(UtteranceKind.DICTATION_STOP, text)
        if u in cancel_words or u.startswith("cancel "):
            return Route(UtteranceKind.CONTROL_CANCEL, text)
        if u in stop_words:
            # "stop" ends dictation if active, otherwise interrupts the task
            if self.session:
                return Route(UtteranceKind.DICTATION_STOP, text)
            return Route(UtteranceKind.CONTROL_STOP, text)

        # 2. active dictation session absorbs everything else
        if self.session:
            return Route(UtteranceKind.DICTATION, text)

        # 3. dictation start?
        m = _DICTATION_START.search(u) or (_DICTATION_START_ALT.match(u))
        if m:
            hint = self._dictation_target_from(u) or self._default_dictation_target()
            return Route(UtteranceKind.DICTATION_START, text, target_hint=hint)

        # 4. question about the current desktop state?
        if _QUESTION_MARKERS.match(u) and (_SCREEN_MARKERS.search(u) or "on my screen" in u):
            return Route(UtteranceKind.QUESTION, text)

        # 5. plain command
        return Route(UtteranceKind.COMMAND, text)

    # ------------------------------------------------------------- dictation
    def start_dictation(self, target_app: str, target_window: str = "") -> DictationSession:
        self.session = DictationSession(target_app=target_app, target_window=target_window)
        return self.session

    def end_dictation(self) -> DictationSession | None:
        session, self.session = self.session, None
        return session

    def _dictation_target_from(self, u: str) -> str:
        for app in self.cfg.intent.dictation_apps:
            if app.lower() in u:
                return app
        m = re.search(r"(?:in|into|to)\s+(?:my\s+)?([a-z ]+?)\s*$", u)
        return m.group(1).strip() if m else ""

    def _default_dictation_target(self) -> str:
        return self.cfg.intent.dictation_apps[0] if self.cfg.intent.dictation_apps else "kate"
