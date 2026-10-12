"""Activation state machine: toggle and hold modes, debounced, cancellable.

- toggle (default): press -> record; press again OR end-of-utterance OR the
  cancel word -> stop. Works with ANY KDE shortcut mechanism because it needs
  only key-down events.
- hold: press -> record, release -> stop (true push-to-talk; needs the evdev
  backend, the only one that sees key-release under Wayland).

Duplicate key events within debounce_ms are swallowed - this is the guard
against double-triggered commands. Ultra-short activations (< min_utterance_ms
of audio) are discarded as noise. Escape-style cancellation is exposed as a
first-class event the daemon can trigger from any backend.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable


class ActivationEvent(str, Enum):
    START_RECORDING = "start"
    STOP_RECORDING = "stop"        # end of activation -> transcribe now
    CANCEL_RECORDING = "cancel"    # discard the current capture
    DISCARDED_NOISE = "noise"      # too-short activation swallowed


@dataclass
class ActivationStats:
    presses: int = 0
    duplicates_swallowed: int = 0
    noise_swallowed: int = 0
    last_press_ts: float = 0.0


class ActivationMachine:
    def __init__(self, mode: str = "toggle", debounce_ms: int = 140,
                 min_utterance_ms: int = 300,
                 on_event: Callable[[ActivationEvent], None] | None = None,
                 utterance_length_fn: Callable[[], float] | None = None) -> None:
        if mode not in ("toggle", "hold"):
            raise ValueError("mode must be 'toggle' or 'hold'")
        self.mode = mode
        self.debounce_ms = debounce_ms
        self.min_utterance_ms = min_utterance_ms
        self.on_event = on_event or (lambda event: None)
        self.utterance_length_fn = utterance_length_fn or (lambda: 0.0)
        self.stats = ActivationStats()
        self._recording = False
        self._last_press = 0.0
        self._record_started_at = 0.0
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ state
    @property
    def recording(self) -> bool:
        return self._recording

    # ------------------------------------------------------------------ input
    def press(self) -> ActivationEvent | None:
        """Key/button press (or toggle trigger from any backend)."""
        with self._lock:
            now = time.monotonic()
            if now - self._last_press < self.debounce_ms / 1000:
                self.stats.duplicates_swallowed += 1
                return None  # duplicate event swallowed
            self._last_press = now
            self.stats.presses += 1

            if self._recording:
                # toggle: second press stops recording
                self._finish(stop_reason=ActivationEvent.STOP_RECORDING)
                stopping = True
            else:
                self._recording = True
                self._record_started_at = now
                stopping = False
        if stopping:
            self.on_event(ActivationEvent.STOP_RECORDING)
            return ActivationEvent.STOP_RECORDING
        self.on_event(ActivationEvent.START_RECORDING)
        return ActivationEvent.START_RECORDING

    def release(self) -> ActivationEvent | None:
        """Key release - only meaningful in hold mode."""
        with self._lock:
            if not self._recording:
                return None
            if self.mode != "hold":
                return None  # release ignored in toggle mode
            self._finish(stop_reason=ActivationEvent.STOP_RECORDING)
        self.on_event(ActivationEvent.STOP_RECORDING)
        return ActivationEvent.STOP_RECORDING

    def cancel(self) -> ActivationEvent | None:
        """Escape-style abort: discard whatever is being captured."""
        with self._lock:
            if not self._recording:
                return None
            self._recording = False
        self.on_event(ActivationEvent.CANCEL_RECORDING)
        return ActivationEvent.CANCEL_RECORDING

    # ----------------------------------------------------------------- helpers
    def _finish(self, stop_reason: ActivationEvent) -> None:
        """Must be called under lock."""
        self._recording = False
        elapsed_ms = (time.monotonic() - self._record_started_at) * 1000
        if elapsed_ms < self.min_utterance_ms:
            self.stats.noise_swallowed += 1
            # Promote the STOP to a NOISE event: the caller must discard audio.
            self._pending_noise = True
        else:
            self._pending_noise = False

    def consume_noise_flag(self) -> bool:
        """After a STOP event, check whether it was actually noise (too short)
        and should be discarded instead of transcribed."""
        with self._lock:
            flag = getattr(self, "_pending_noise", False)
            self._pending_noise = False
            return flag
