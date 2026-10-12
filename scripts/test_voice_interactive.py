#!/usr/bin/env python3
"""Interactive microphone capture + local faster-whisper transcription tester.

Allows the user to speak into their physical microphone and immediately view:
- Audio capture duration & RMS signal level
- Local Faster-Whisper speech-to-text transcript & latency
- What Laya's deterministic fast-path or decision router would execute for that command
"""

from __future__ import annotations

import math
import sys
import time
from pathlib import Path

# Add src to sys.path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from laya.config import LayaConfig
from laya.intent.appindex import AppIndex
from laya.intent.fastpath import FastPath
from laya.intent.router import Router
from laya.stt.whisper_local import FasterWhisperTranscriber
from laya.voice.capture import MicRecorder


def calculate_rms(pcm: bytes) -> float:
    """Calculate RMS volume level from 16-bit signed PCM."""
    if not pcm:
        return 0.0
    import struct
    count = len(pcm) // 2
    if count == 0:
        return 0.0
    samples = struct.unpack(f"<{count}h", pcm[:count * 2])
    sum_squares = sum(s * s for s in samples)
    return math.sqrt(sum_squares / count)


def main() -> None:
    print("=" * 60)
    print(" Laya AI - Interactive Microphone & Speech Recognition Test")
    print("=" * 60)

    cfg = LayaConfig()
    recorder = MicRecorder(cfg)

    # 1. Device list
    inputs = recorder.list_inputs()
    if not inputs:
        print("\n[ERROR] No microphone input devices found on system!")
        sys.exit(1)

    print(f"\nDetected {len(inputs)} microphone input device(s):")
    for d in inputs[:6]:
        print(f"  [{d['index']}] {d['name']} ({d['channels']} channels)")

    # 2. Warm up transcriber
    print("\nInitializing local Faster-Whisper transcriber (small.en)...")
    transcriber = FasterWhisperTranscriber(cfg)
    t0 = time.time()
    transcriber.warm_up()
    print(f"Transcriber ready in {time.time() - t0:.2f}s")

    # 3. Interactive recording loop
    router = Router(cfg)
    appindex = AppIndex()
    fastpath = FastPath(appindex)

    while True:
        print("\n" + "-" * 60)
        try:
            duration_input = input("Enter recording duration in seconds [default: 4s, or 'q' to quit]: ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\nExiting.")
            break

        if duration_input.lower() in ("q", "quit", "exit"):
            break

        try:
            record_sec = float(duration_input) if duration_input else 4.0
        except ValueError:
            record_sec = 4.0

        print(f"\n[RECORDING] Speak clearly into your microphone for {record_sec:.1f}s...")
        print("Example: 'open kate', 'open youtube and search for lofi', 'volume up'")
        time.sleep(0.3)

        recorder.start()
        start_time = time.time()

        while time.time() - start_time < record_sec:
            elapsed = time.time() - start_time
            remaining = record_sec - elapsed
            print(f"  Recording... {remaining:.1f}s remaining", end="\r", flush=True)
            time.sleep(0.1)

        utterance = recorder.stop()
        print(f"\n[DONE] Captured {utterance.duration_s:.2f}s of audio.")

        rms = calculate_rms(utterance.pcm)
        print(f"  Signal RMS level: {rms:.1f} ({'Good audio level' if rms > 300 else 'Low/silent audio - check mic volume'})")

        if len(utterance.pcm) < 3200:
            print("  Audio burst too short, skipping transcription.")
            continue

        print("\n[TRANSCRIBING] Processing speech with local faster-whisper...")
        transcript = transcriber.transcribe(utterance.pcm, utterance.sample_rate)

        print("\n" + "=" * 40)
        print(f" TRANSCRIPT: \"{transcript.text}\"")
        print(f" Latency:    {transcript.latency_s * 1000:.1f} ms")
        print(f" Backend:    {transcript.backend}")
        print("=" * 40)

        if not transcript.text:
            print("  (No speech detected in audio)")
            continue

        # Show what Laya would do
        route = router.classify(transcript.text)
        print(f"\nIntent Route: {route.kind.value}")

        actions = fastpath.match(transcript.text)
        if actions:
            print(f"Fast-Path Match: Yes ({len(actions)} deterministic action(s))")
            for i, act in enumerate(actions, 1):
                print(f"  Action {i}: {act.type.value} -> {act.args}")
        else:
            print("Fast-Path Match: None (would consult decision model)")

        print("\nTest completed.")


if __name__ == "__main__":
    main()
