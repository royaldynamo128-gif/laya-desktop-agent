"""Voice activity detection and end-of-utterance detection (pure Python).

Two VAD engines:
- EnergyVad: zero-dependency RMS threshold on 16-bit PCM frames, with an
  optional adaptive noise floor for noisy laptops;
- WebRtcVad: the battle-tested webrtcvad, when the optional package exists.

EndOfUtteranceDetector turns frame decisions into a small state machine:
speech must exceed min_speech_ms to count; trailing silence of silence_ms
ends the utterance; a hard cap aborts runaway recordings. Everything is
deterministic and unit-testable with synthetic PCM - no microphone needed.
"""

from __future__ import annotations

import struct

__all__ = ["EnergyVad", "WebRtcVad", "EndOfUtteranceDetector"]


class EnergyVad:
    def __init__(self, threshold: float = 550.0, adaptive_floor: bool = True) -> None:
        self.threshold = threshold
        self.adaptive_floor = adaptive_floor
        self._noise_floor = 0.0
        self._frames_seen = 0

    def frame_rms(self, pcm: bytes) -> float:
        count = len(pcm) // 2
        if count == 0:
            return 0.0
        samples = struct.unpack(f"<{count}h", pcm[: count * 2])
        return (sum(s * s for s in samples) / count) ** 0.5

    def is_speech(self, pcm: bytes, sample_rate: int) -> bool:
        rms = self.frame_rms(pcm)
        if self.adaptive_floor:
            # slowly-tracking noise floor (never rises above half the threshold)
            self._frames_seen += 1
            alpha = 0.02 if rms < self.threshold else 0.0
            self._noise_floor = (1 - alpha) * self._noise_floor + alpha * rms
            self._noise_floor = min(self._noise_floor, self.threshold * 0.5)
        effective = max(self.threshold, self._noise_floor * 2.2)
        return rms >= effective


class WebRtcVad:
    """webrtcvad wrapper - created lazily; 10/20/30 ms frames only."""

    def __init__(self, aggressiveness: int = 2) -> None:
        import webrtcvad  # optional dependency

        self._vad = webrtcvad.Vad(aggressiveness)

    def is_speech(self, pcm: bytes, sample_rate: int) -> bool:
        try:
            return self._vad.is_speech(pcm, sample_rate)
        except Exception:
            return False


def best_available_vad(cfg) -> "EnergyVad | WebRtcVad":
    engine = cfg.vad.engine
    if engine in ("auto", "webrtc"):
        try:
            return WebRtcVad()
        except ImportError:
            if engine == "webrtc":
                raise
    return EnergyVad(cfg.vad.energy_threshold)


class UtteranceState:
    IDLE = "idle"                # waiting for speech
    SPEAKING = "speaking"        # speech detected
    DONE = "done"                # speech + trailing silence -> utterance complete
    TOO_SHORT = "too_short"      # speech burst below min_speech_ms
    GAVE_UP = "gave_up"          # no speech within max_silence_s
    MAX_LEN = "max_len"          # hit the hard length cap


class EndOfUtteranceDetector:
    def __init__(self, vad, frame_ms: int, sample_rate: int,
                 silence_ms: int = 650, min_speech_ms: int = 280,
                 max_silence_s: float = 6.0, max_utterance_s: float = 25.0) -> None:
        self.vad = vad
        self.frame_ms = frame_ms
        self.sample_rate = sample_rate
        self.silence_ms = silence_ms
        self.min_speech_ms = min_speech_ms
        self.max_silence_s = max_silence_s
        self.max_utterance_s = max_utterance_s
        self._reset()

    def _reset(self) -> None:
        self.speech_ms = 0
        self.silence_ms_seen = 0
        self.total_ms = 0
        self.started = False

    def _frame_bytes(self) -> int:
        return 2 * (self.sample_rate * self.frame_ms // 1000)

    def feed(self, pcm: bytes) -> str:
        """Feed one frame (frame_ms long). Returns UtteranceState events.
        DONE/TOO_SHORT/GAVE_UP/MAX_LEN events reset the detector."""
        frame_len = self._frame_bytes()
        if len(pcm) < frame_len:
            pcm = pcm.ljust(frame_len, b"\x00")
        speech = self.vad.is_speech(pcm[:frame_len], self.sample_rate)
        self.total_ms += self.frame_ms

        # hard length cap applies to speech AND silence frames alike
        if self.total_ms >= self.max_utterance_s * 1000:
            had_speech = self.started
            self._reset()
            return UtteranceState.MAX_LEN if had_speech else UtteranceState.GAVE_UP

        if speech:
            self.speech_ms += self.frame_ms
            self.silence_ms_seen = 0
            if self.speech_ms >= self.min_speech_ms:
                self.started = True
                return UtteranceState.SPEAKING
            return UtteranceState.IDLE  # burst too short so far

        # silence
        if self.started:
            self.silence_ms_seen += self.frame_ms
            if self.silence_ms_seen >= self.silence_ms:
                self._reset()
                return UtteranceState.DONE
        if not self.started and self.total_ms >= self.max_silence_s * 1000:
            self._reset()
            return UtteranceState.GAVE_UP
        return UtteranceState.IDLE
