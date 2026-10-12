"""System controls port: volume (PipeWire/PulseAudio), media (MPRIS),
brightness, screenshots. Thin, well-tested CLI wrappers - each probes its
binary and reports exactly what to install when missing."""

from __future__ import annotations

import re
import shutil
import subprocess

from ..config import LayaConfig
from ..log import get_logger
from .executor import ActionResult

log = get_logger("act.system")


def _run(argv: list[str], timeout: float = 6.0) -> tuple[int, str]:
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return result.returncode, ((result.stdout or "") + (result.stderr or "")).strip()
    except subprocess.TimeoutExpired:
        return 124, "timeout"
    except OSError as exc:
        return 1, str(exc)


class SystemControls:
    def __init__(self, cfg: LayaConfig) -> None:
        self.cfg = cfg
        self._pactl = shutil.which("pactl")
        self._playerctl = shutil.which("playerctl")
        self._brightnessctl = shutil.which("brightnessctl")

    # ----------------------------------------------------------------- volume
    def volume(self, op: str, level: int | None, step: int) -> ActionResult:
        if not self._pactl:
            return ActionResult.unavail("pactl not installed (pacman -S libpulse)")
        if op == "set":
            rc, out = _run([self._pactl, "set-sink-volume", "@DEFAULT_SINK@", f"{int(level)}%"])
        elif op in ("up", "down"):
            sign = "+" if op == "up" else "-"
            rc, out = _run([self._pactl, "set-sink-volume", "@DEFAULT_SINK@", f"{sign}{step}%"])
        elif op == "mute":
            rc, out = _run([self._pactl, "set-sink-mute", "@DEFAULT_SINK@", "1"])
        elif op == "unmute":
            rc, out = _run([self._pactl, "set-sink-mute", "@DEFAULT_SINK@", "0"])
        else:
            return ActionResult.fail(f"unknown volume op {op}")
        if rc != 0:
            return ActionResult.fail(f"pactl failed: {out[:160]}")
        return ActionResult.ok_(f"volume {op}" + (f" to {level}%" if level is not None else ""))

    def get_volume(self) -> int | None:
        if not self._pactl:
            return None
        rc, out = _run([self._pactl, "get-sink-volume", "@DEFAULT_SINK@"])
        if rc != 0:
            return None
        match = re.search(r"(\d+)%", out)
        return int(match.group(1)) if match else None

    # ------------------------------------------------------------------- media
    def media(self, op: str) -> ActionResult:
        if not self._playerctl:
            return ActionResult.unavail("playerctl not installed (pacman -S playerctl)")
        mapping = {
            "play": "play", "pause": "pause", "play_pause": "play-pause",
            "next": "next", "previous": "previous", "stop": "stop",
        }
        if op not in mapping:
            return ActionResult.fail(f"unknown media op {op}")
        rc, out = _run([self._playerctl, mapping[op]])
        if rc != 0:
            if "No players were found" in out:
                return ActionResult.fail("no media player is running")
            return ActionResult.fail(f"playerctl failed: {out[:160]}")
        return ActionResult.ok_(f"media {op}")

    # --------------------------------------------------------------- brightness
    def brightness(self, op: str, level: int | None, step: int) -> ActionResult:
        if not self._brightnessctl:
            return ActionResult.unavail("brightnessctl not installed (pacman -S brightnessctl)")
        if op == "set":
            target = f"{int(level)}%"
        elif op == "up":
            target = f"+{step}%"
        else:
            target = f"{step}%-"
        rc, out = _run([self._brightnessctl, "set", target])
        if rc != 0:
            return ActionResult.fail(f"brightnessctl failed: {out[:160]}")
        return ActionResult.ok_(f"brightness {op}")

    # --------------------------------------------------------------- screenshot
    def screenshot(self, save: bool) -> ActionResult:
        from ..observe.vision import ScreenCapture, VisionUnavailable

        capture = ScreenCapture(self.cfg)
        try:
            path = capture.capture()
        except VisionUnavailable as exc:
            return ActionResult.unavail(f"screenshot unavailable: {exc}")
        return ActionResult.ok_(f"screenshot saved to {path}", data={"path": str(path)})
