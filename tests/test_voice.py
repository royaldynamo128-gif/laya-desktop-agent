"""Voice layer tests: VAD/EOU on synthetic PCM, activation state machine."""

from __future__ import annotations

import struct

from laya.voice.activation import ActivationEvent, ActivationMachine
from laya.voice.vad import EndOfUtteranceDetector, EnergyVad, UtteranceState


def tone(freq: float = 440.0, ms: int = 20, rate: int = 16000, amplitude: int = 9000) -> bytes:
    count = rate * ms // 1000
    return b"".join(
        struct.pack("<h", int(amplitude * 0.5 * (1 + __import__("math").sin(2 * 3.14159 * freq * i / rate))))
        for i in range(count)
    )


def silence(ms: int = 20, rate: int = 16000) -> bytes:
    return b"\x00" * (2 * rate * ms // 1000)


# --------------------------------------------------------------------------- #
# VAD
# --------------------------------------------------------------------------- #

def test_energy_vad_distinguishes_tone_and_silence():
    vad = EnergyVad(threshold=550.0, adaptive_floor=False)
    assert vad.is_speech(tone(), 16000)
    assert not vad.is_speech(silence(), 16000)


def test_eou_requires_min_speech():
    detector = EndOfUtteranceDetector(EnergyVad(adaptive_floor=False), 20, 16000,
                                      silence_ms=200, min_speech_ms=280)
    states = [detector.feed(tone()) for _ in range(10)]  # 200ms of speech
    assert UtteranceState.SPEAKING not in states  # below min_speech_ms -> still IDLE


def test_eou_completes_after_silence():
    detector = EndOfUtteranceDetector(EnergyVad(adaptive_floor=False), 20, 16000,
                                      silence_ms=400, min_speech_ms=100)
    for _ in range(10):  # 200 ms speech
        detector.feed(tone())
    events = [detector.feed(silence()) for _ in range(30)]  # 600 ms silence
    assert UtteranceState.DONE in events


def test_eou_gives_up_without_speech():
    detector = EndOfUtteranceDetector(EnergyVad(adaptive_floor=False), 20, 16000,
                                      max_silence_s=1.0)
    events = [detector.feed(silence()) for _ in range(60)]  # 1.2 s of nothing
    assert UtteranceState.GAVE_UP in events


def test_eou_hard_length_cap():
    detector = EndOfUtteranceDetector(EnergyVad(adaptive_floor=False), 20, 16000,
                                      silence_ms=10_000, min_speech_ms=100,
                                      max_utterance_s=0.5)
    events = []
    for _ in range(40):  # 800 ms of continuous speech
        events.append(detector.feed(tone()))
    assert UtteranceState.MAX_LEN in events


# --------------------------------------------------------------------------- #
# activation machine
# --------------------------------------------------------------------------- #

def test_toggle_mode_press_start_press_stop():
    machine = ActivationMachine(mode="toggle", debounce_ms=0, min_utterance_ms=0)
    assert machine.press() is ActivationEvent.START_RECORDING
    assert machine.recording
    assert machine.press() is ActivationEvent.STOP_RECORDING
    assert not machine.recording


def test_hold_mode_press_release():
    machine = ActivationMachine(mode="hold", debounce_ms=0, min_utterance_ms=0)
    machine.press()
    assert machine.recording
    assert machine.release() is ActivationEvent.STOP_RECORDING
    assert not machine.recording


def test_release_ignored_in_toggle_mode():
    machine = ActivationMachine(mode="toggle", debounce_ms=0, min_utterance_ms=0)
    machine.press()
    assert machine.release() is None
    assert machine.recording  # release did not stop recording


def test_duplicate_presses_debounced():
    machine = ActivationMachine(mode="toggle", debounce_ms=500, min_utterance_ms=0)
    assert machine.press() is ActivationEvent.START_RECORDING
    assert machine.press() is None  # duplicate swallowed
    assert machine.stats.duplicates_swallowed == 1
    assert machine.recording  # still recording, exactly one command


def test_cancel_discards_capture():
    machine = ActivationMachine(mode="toggle", debounce_ms=0, min_utterance_ms=0)
    machine.press()
    assert machine.cancel() is ActivationEvent.CANCEL_RECORDING
    assert not machine.recording


def test_too_short_activation_is_flagged_noise():
    machine = ActivationMachine(mode="toggle", debounce_ms=0, min_utterance_ms=5000)
    machine.press()
    machine.press()  # stop immediately (near-zero duration)
    assert machine.stats.noise_swallowed == 1
