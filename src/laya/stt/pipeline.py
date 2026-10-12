"""Utterance pipeline: activation -> capture -> VAD trim -> transcribe -> submit.

Responsibilities beyond plumbing:
- end-of-utterance detection (toggle mode): stops capture automatically when
  the user stops speaking, so nobody has to press anything twice;
- duplicate suppression: the same audio hash submitted twice within a few
  seconds is ignored (protects against double-firing hotkey backends);
- memory hygiene: transcripts are never written to disk unless
  stt.persist_transcripts is enabled (then with bounded retention).
"""

from __future__ import annotations

import hashlib
import threading
import time
from pathlib import Path

from ..config import LayaConfig
from ..intent.router import UtteranceKind
from ..log import get_logger
from .transcriber import Transcriber
from ..voice.activation import ActivationEvent, ActivationMachine
from ..voice.capture import CaptureError, MicRecorder
from ..voice.vad import EndOfUtteranceDetector, UtteranceState, best_available_vad

log = get_logger("stt.pipeline")


class UtterancePipeline:
    def __init__(self, cfg: LayaConfig, recorder: MicRecorder, transcriber: Transcriber,
                 on_transcript) -> None:
        """on_transcript(text) is called once per accepted utterance (usually
        the orchestrator submit, on a worker thread)."""
        self.cfg = cfg
        self.recorder = recorder
        self.transcriber = transcriber
        self.on_transcript = on_transcript
        self.activation = ActivationMachine(
            mode=cfg.activation.mode,
            debounce_ms=cfg.activation.debounce_ms,
            min_utterance_ms=cfg.activation.min_utterance_ms,
        )
        self._last_hashes: list[tuple[str, float]] = []
        self._lock = threading.Lock()
        self._worker: threading.Thread | None = None

    # ------------------------------------------------------------------ public
    def trigger(self, phase: str) -> str:
        """External trigger event ('press' | 'release' | 'toggle' | 'cancel')."""
        if phase == "cancel":
            event = self.activation.cancel()
            return event.value if event else "ignored"
        if phase == "press":
            event = self.activation.press()
        elif phase == "release":
            event = self.activation.release()
        elif phase == "toggle":
            event = self.activation.press()
        else:
            return "unknown-phase"
        if event == ActivationEvent.START_RECORDING:
            self._start_capture()
            return "recording"
        if event == ActivationEvent.STOP_RECORDING:
            self._finish_capture()
            return "transcribing"
        if event == ActivationEvent.CANCEL_RECORDING:
            self._discard_capture()
            return "cancelled"
        return "ignored"

    # ---------------------------------------------------------------- capture
    def _start_capture(self) -> None:
        def run() -> None:
            try:
                self.recorder.start()
            except CaptureError as exc:
                log.error("microphone unavailable: %s", exc)

        self._spawn(run)

    def _finish_capture(self) -> None:
        if self.activation.consume_noise_flag():
            log.info("activation too short - discarded as noise")
            self._discard_capture()
            return

        def run() -> None:
            try:
                utterance = self.recorder.stop()
            except CaptureError as exc:
                log.error("capture stop failed: %s", exc)
                return
            if utterance.duration_s < self.cfg.activation.min_utterance_ms / 1000:
                log.info("audio too short (%.2fs) - discarded", utterance.duration_s)
                return
            audio_hash = hashlib.sha1(utterance.pcm).hexdigest()
            if self._is_duplicate(audio_hash):
                log.info("duplicate audio hash - ignored")
                return
            self._remember_hash(audio_hash)
            trimmed = self._trim_with_vad(utterance.pcm)
            try:
                transcript = self.transcriber.transcribe(
                    trimmed, utterance.sample_rate,
                    language=self.cfg.stt.languages[0] if self.cfg.stt.languages else "en",
                )
            except Exception as exc:
                log.error("transcription failed: %s", exc)
                return
            if not transcript.text.strip():
                log.info("empty transcript - nothing to do")
                return
            log.info("heard: %s (%.2fs, %.2fs latency)",
                     transcript.text[:80], transcript.duration_s, transcript.latency_s)
            self._persist(transcript.text)
            try:
                self.on_transcript(transcript.text)
            except Exception:
                log.exception("utterance handler crashed")

        self._spawn(run)

    def _discard_capture(self) -> None:
        def run() -> None:
            try:
                self.recorder.stop()
            except CaptureError:
                pass

        self._spawn(run)

    # ------------------------------------------------------------------- vad
    def _trim_with_vad(self, pcm: bytes) -> bytes:
        """Drop leading/trailing silence so the model sees only speech."""
        try:
            vad = best_available_vad(self.cfg)
        except ImportError:
            return pcm
        detector = EndOfUtteranceDetector(
            vad, self.cfg.audio.frame_ms, self.cfg.audio.sample_rate,
            silence_ms=self.cfg.vad.silence_ms, min_speech_ms=1,
        )
        frame_bytes = 2 * (self.cfg.audio.sample_rate * self.cfg.audio.frame_ms // 1000)
        frames = [pcm[i:i + frame_bytes] for i in range(0, len(pcm), frame_bytes)]
        speech_frames: list[bytes] = []
        started = False
        trailing_silence = 0
        for frame in frames:
            state = detector.feed(frame)
            if state == UtteranceState.SPEAKING:
                started = True
                trailing_silence = 0
                speech_frames.append(frame)
            elif started and state == UtteranceState.IDLE:
                trailing_silence += 1
                speech_frames.append(frame)  # keep brief intra-speech pauses
                if trailing_silence > 8:  # ~160ms+ of trailing silence: stop
                    break
        if not speech_frames:
            return pcm
        return b"".join(speech_frames)

    # -------------------------------------------------------------- utilities
    def _is_duplicate(self, audio_hash: str) -> bool:
        now = time.time()
        with self._lock:
            self._last_hashes = [(h, t) for h, t in self._last_hashes if now - t < 3.0]
            return any(h == audio_hash for h, _ in self._last_hashes)

    def _remember_hash(self, audio_hash: str) -> None:
        with self._lock:
            self._last_hashes.append((audio_hash, time.time()))

    def _persist(self, text: str) -> None:
        if not self.cfg.stt.persist_transcripts:
            return  # default: transcripts live only in memory, never on disk
        directory = Path(self.cfg.data_dir) / "transcripts"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"utterance-{int(time.time())}.txt"
        path.write_text(text, encoding="utf-8")
        cutoff = time.time() - self.cfg.stt.transcript_retention_hours * 3600
        for old in directory.glob("utterance-*.txt"):
            try:
                if old.stat().st_mtime < cutoff:
                    old.unlink()
            except OSError:
                continue

    def _spawn(self, fn) -> None:
        self._worker = threading.Thread(target=fn, daemon=True, name="laya-pipeline")
        self._worker.start()
