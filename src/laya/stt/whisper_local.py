"""Local transcription with faster-whisper (CTranslate2).

Model guidance for this laptop class (24 GiB RAM, RTX 3050 6 GB):
- CPU int8:  tiny.en ~ 75 MiB RAM, base ~ 140 MiB, small.en ~ 480 MiB
- GPU float16: small.en ~ 1.0 GiB VRAM, medium.en ~ 2.5-3 GiB
The default small.en / int8-on-CPU is chosen deliberately: it leaves the GPU
free for games/workloads and keeps latency predictable; switching to CUDA is
one config change ([stt] device = "cuda"). Nothing is downloaded silently at
import time - models load lazily on first use.

This adapter could not be executed in the build environment (no model cache,
no audio); it is exercised on-device by `pytest -m on_device`.
"""

from __future__ import annotations

import io
import time

from ..log import get_logger
from .transcriber import Transcript, Transcriber, pcm_to_wav_bytes

log = get_logger("stt.whisper")


class FasterWhisperTranscriber(Transcriber):
    name = "faster-whisper"

    def __init__(self, cfg) -> None:
        self.cfg = cfg
        self._model = None
        self._device = None
        self._compute_type = None

    # ------------------------------------------------------------------ model
    def _load(self):
        if self._model is not None:
            return self._model
        from faster_whisper import WhisperModel

        device = self.cfg.stt.device
        compute = self.cfg.stt.compute_type
        if device == "auto":
            try:
                import ctranslate2

                device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
            except Exception:
                device = "cpu"
        if compute == "auto":
            compute = "float16" if device == "cuda" else "int8"
        try:
            log.info("loading whisper model %s on %s (%s)", self.cfg.stt.model, device, compute)
            self._model = WhisperModel(self.cfg.stt.model, device=device, compute_type=compute)
            self._device = device
            self._compute_type = compute
        except Exception as exc:
            if device != "cpu":
                log.warning("failed loading whisper on %s (%s): %s; falling back to cpu int8", device, compute, exc)
                device = "cpu"
                compute = "int8"
                self._model = WhisperModel(self.cfg.stt.model, device=device, compute_type=compute)
                self._device = device
                self._compute_type = compute
            else:
                raise
        return self._model

    def warm_up(self) -> None:
        # A 0.3s silent buffer forces model load + first inference path.
        try:
            self._load()
            buf = io.BytesIO(pcm_to_wav_bytes(b"\x00" * 9600, self.cfg.audio.sample_rate))
            list(self._model.transcribe(buf)[0])
        except Exception as exc:
            if "libcublas" in str(exc) or "cuda" in str(exc).lower():
                log.info("CUDA inference failed (%s), switching whisper to CPU int8", exc)
                from faster_whisper import WhisperModel
                self._model = WhisperModel(self.cfg.stt.model, device="cpu", compute_type="int8")
                self._device = "cpu"
                self._compute_type = "int8"
                buf = io.BytesIO(pcm_to_wav_bytes(b"\x00" * 9600, self.cfg.audio.sample_rate))
                list(self._model.transcribe(buf)[0])
            else:
                log.warning("warm-up failed: %s", exc)

    # ------------------------------------------------------------- transcribe
    def transcribe(self, pcm: bytes, sample_rate: int, language: str = "en") -> Transcript:
        started = time.monotonic()
        model = self._load()
        wav = io.BytesIO(pcm_to_wav_bytes(pcm, sample_rate, self.cfg.audio.channels))
        try:
            segments, info = model.transcribe(
                wav,
                language=None if language == "auto" else language,
                beam_size=self.cfg.stt.beam_size,
                vad_filter=True,
                initial_prompt=self.cfg.stt.initial_prompt or None,
            )
            text = " ".join(segment.text.strip() for segment in segments).strip()
        except RuntimeError as exc:
            if "libcublas" in str(exc) or "cuda" in str(exc).lower():
                log.info("CUDA transcribe failed (%s), retrying with CPU int8", exc)
                from faster_whisper import WhisperModel
                self._model = WhisperModel(self.cfg.stt.model, device="cpu", compute_type="int8")
                self._device = "cpu"
                self._compute_type = "int8"
                wav = io.BytesIO(pcm_to_wav_bytes(pcm, sample_rate, self.cfg.audio.channels))
                segments, info = self._model.transcribe(
                    wav,
                    language=None if language == "auto" else language,
                    beam_size=self.cfg.stt.beam_size,
                    vad_filter=True,
                    initial_prompt=self.cfg.stt.initial_prompt or None,
                )
                text = " ".join(segment.text.strip() for segment in segments).strip()
            else:
                raise
        return Transcript(
            text=text,
            language=getattr(info, "language", language),
            duration_s=getattr(info, "duration", len(pcm) / (2 * sample_rate)),
            latency_s=time.monotonic() - started,
            backend=f"faster-whisper:{self.cfg.stt.model}@{self._device}",
        )
