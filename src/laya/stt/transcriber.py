"""Transcriber protocol + mock + faster-whisper implementation."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Transcript:
    text: str
    language: str = "en"
    duration_s: float = 0.0
    latency_s: float = 0.0
    backend: str = "unknown"


class Transcriber:
    """Interface: bytes of 16-bit mono PCM -> Transcript."""

    name = "base"

    def warm_up(self) -> None:  # optional: load model eagerly
        pass

    def transcribe(self, pcm: bytes, sample_rate: int, language: str = "en") -> Transcript:
        raise NotImplementedError


class MockTranscriber(Transcriber):
    """Deterministic transcriber for tests / text-command fallback."""

    name = "mock"

    def __init__(self, texts: list[str] | None = None) -> None:
        self.texts = list(texts or [])
        self.calls: list[bytes] = []

    def transcribe(self, pcm: bytes, sample_rate: int, language: str = "en") -> Transcript:
        self.calls.append(pcm)
        text = self.texts.pop(0) if self.texts else "open kate"
        return Transcript(text=text, language=language, duration_s=len(pcm) / (2 * sample_rate),
                          latency_s=0.001, backend="mock")


def pcm_to_wav_bytes(pcm: bytes, sample_rate: int, channels: int = 1) -> bytes:
    """Wrap raw PCM in a WAV header without external libraries."""
    import struct

    data_size = len(pcm)
    header = b"RIFF" + struct.pack("<I", 36 + data_size) + b"WAVE"
    header += b"fmt " + struct.pack("<IHHIIHH", 16, 1, channels, sample_rate,
                                    sample_rate * channels * 2, channels * 2, 16)
    header += b"data" + struct.pack("<I", data_size)
    return header + pcm
