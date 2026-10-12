"""Microphone capture with device selection and disconnect recovery.

sounddevice/PortAudio runs its own callback thread; frames are appended to a
thread-safe buffer. If the device disappears (Bluetooth headset off, USB
unplug), capture reports the error instead of crashing - the pipeline decides
whether to reconnect (bounded attempts with backoff).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

from ..log import get_logger

log = get_logger("voice.capture")


class CaptureError(RuntimeError):
    pass


@dataclass
class Utterance:
    pcm: bytes
    sample_rate: int
    duration_s: float
    started_ts: float


class MicRecorder:
    """Start/stop capture of a single utterance."""

    def __init__(self, cfg, device: str = "") -> None:
        self.cfg = cfg
        self.device_hint = device or cfg.audio.device
        self._buffer = bytearray()
        self._lock = threading.Lock()
        self._stream = None
        self._error: str | None = None
        self._device_index: int | None = None

    # ----------------------------------------------------------------- device
    def list_inputs(self) -> list[dict]:
        import sounddevice as sd

        devices = sd.query_devices()
        return [
            {"index": i, "name": d["name"], "channels": d.get("max_input_channels", 0)}
            for i, d in enumerate(devices)
            if d.get("max_input_channels", 0) > 0
        ]

    def _resolve_device(self):
        import sounddevice as sd

        if not self.device_hint:
            return None  # system default
        for device in self.list_inputs():
            if self.device_hint.lower() in device["name"].lower():
                return device["index"]
        raise CaptureError(f"no input device matches {self.device_hint!r}")

    # ---------------------------------------------------------------- capture
    def _callback(self, indata, frames, time_info, status) -> None:
        if status:
            log.debug("capture status: %s", status)
        with self._lock:
            self._buffer.extend(bytes(indata))

    def start(self) -> None:
        try:
            import sounddevice as sd
        except ImportError as exc:
            raise CaptureError(
                "sounddevice not installed - voice input unavailable "
                "(pip install 'laya[voice]'); the text fallback still works"
            ) from exc
        if self._stream is not None:
            raise CaptureError("capture already running")
        self._buffer.clear()
        self._error = None
        self._device_index = self._resolve_device()
        try:
            self._stream = sd.RawInputStream(
                samplerate=self.cfg.audio.sample_rate,
                channels=self.cfg.audio.channels,
                dtype="int16",
                blocksize=int(self.cfg.audio.sample_rate * self.cfg.audio.frame_ms / 1000),
                device=self._device_index,
                callback=self._callback,
            )
            self._stream.start()
        except Exception as exc:
            self._stream = None
            raise CaptureError(f"could not open microphone: {exc}") from exc

    def stop(self) -> Utterance:
        try:
            if self._stream is not None:
                self._stream.stop()
                self._stream.close()
        finally:
            self._stream = None
        with self._lock:
            pcm = bytes(self._buffer)
            self._buffer.clear()
        duration = len(pcm) / (2 * self.cfg.audio.sample_rate)
        return Utterance(pcm=pcm, sample_rate=self.cfg.audio.sample_rate,
                         duration_s=duration, started_ts=time.time())

    def is_running(self) -> bool:
        return self._stream is not None

    # ---------------------------------------------------------------- recovery
    def record_with_recovery(self, stop_flag, on_error=None) -> Utterance | None:
        """start(); keep the stream alive until stop_flag() is True, with
        bounded reconnect attempts on device loss. Returns None on hard failure."""
        attempts = 0
        while attempts <= self.cfg.audio.reconnect_attempts:
            try:
                self.start()
            except CaptureError as exc:
                attempts += 1
                if on_error:
                    on_error(str(exc))
                if attempts > self.cfg.audio.reconnect_attempts:
                    return None
                time.sleep(self.cfg.audio.reconnect_backoff_ms / 1000)
                continue
            break
        if self._stream is None:
            return None
        while not stop_flag():
            time.sleep(0.05)
            if self._error:
                attempts += 1
                if attempts > self.cfg.audio.reconnect_attempts:
                    self.stop()
                    return None
                try:
                    self.stop()
                    self.start()
                    self._error = None
                except CaptureError:
                    time.sleep(self.cfg.audio.reconnect_backoff_ms / 1000)
        return self.stop()
