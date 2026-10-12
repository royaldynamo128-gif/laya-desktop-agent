"""Visual fallback: screenshots + OCR (and optional, privacy-gated vision).

Priority in Laya is accessibility-first; this module is the LAST resort for
apps with poor AT-SPI support. Screenshots are taken through KDE's Spectacle
CLI (works on Wayland), OCR via tesseract. Nothing is uploaded anywhere; the
optional multimodal "vision" path is config-gated OFF by default and only
sends images when privacy.upload_screenshots = true.
"""

from __future__ import annotations

import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from ..config import LayaConfig
from ..log import get_logger

log = get_logger("observe.vision")

__all__ = ["ScreenCapture", "OcrEngine"]


class VisionUnavailable(RuntimeError):
    pass


class ScreenCapture:
    """Screenshot via Spectacle CLI (KDE) - never interactive, never flashes."""

    def __init__(self, cfg: LayaConfig, out_dir: Path | None = None) -> None:
        self.cfg = cfg
        self.out_dir = out_dir or (cfg.data_dir / "screenshots")
        self._spectacle = shutil.which("spectacle")
        self._grim = shutil.which("grim")

    def available(self) -> bool:
        return bool(self._spectacle or self._grim)

    def capture(self, timeout_s: float = 8.0) -> Path:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        target = self.out_dir / f"screen-{int(time.time())}.png"
        if self._spectacle:
            cmd = [self._spectacle, "--background", "--nonotify", "--fullscreen",
                   "--output", str(target)]
        elif self._grim:
            cmd = [self._grim, str(target)]
        else:
            raise VisionUnavailable("neither spectacle nor grim is installed")
        try:
            result = subprocess.run(cmd, capture_output=True, timeout=timeout_s)
        except subprocess.TimeoutExpired as exc:
            raise VisionUnavailable("screenshot timed out") from exc
        if result.returncode != 0 or not target.exists():
            raise VisionUnavailable(
                f"screenshot failed (rc={result.returncode}): {(result.stderr or b'')[:120]!r}"
            )
        return target


@dataclass
class OcrHit:
    text: str
    x: int
    y: int
    width: int
    height: int

    @property
    def center(self) -> tuple[int, int]:
        return (self.x + self.width // 2, self.y + self.height // 2)


class OcrEngine:
    """Text extraction from images via pytesseract + the tesseract binary."""

    def __init__(self, cfg: LayaConfig) -> None:
        self.cfg = cfg

    def available(self) -> bool:
        try:
            import pytesseract  # noqa: F401
        except ImportError:
            return False
        return shutil.which("tesseract") is not None

    def read(self, image: Path) -> list[OcrHit]:
        try:
            from PIL import Image
            import pytesseract
        except ImportError as exc:
            raise VisionUnavailable("PIL/pytesseract not installed") from exc
        if not shutil.which("tesseract"):
            raise VisionUnavailable("tesseract binary not installed")
        with Image.open(image) as img:
            data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT)
        hits: list[OcrHit] = []
        for i, text in enumerate(data.get("text", [])):
            text = (text or "").strip()
            try:
                conf = float(data["conf"][i])
            except (ValueError, TypeError, KeyError):
                conf = -1.0
            if text and conf > 40:
                hits.append(OcrHit(
                    text=text,
                    x=int(data["left"][i]),
                    y=int(data["top"][i]),
                    width=int(data["width"][i]),
                    height=int(data["height"][i]),
                ))
        return hits

    def read_text(self, image: Path, max_chars: int = 3000) -> str:
        hits = self.read(image)
        text = " ".join(hit.text for hit in hits)
        return text[:max_chars]

    def find_text(self, image: Path, needle: str) -> OcrHit | None:
        needle = needle.lower().strip()
        for hit in self.read(image):
            if needle in hit.text.lower():
                return hit
        return None
