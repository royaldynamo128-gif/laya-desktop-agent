"""Composite desktop observer: merges sources in the priority order
AT-SPI2 -> KWin window info -> OCR screen text. Never blocks: an unavailable
source is skipped and recorded in snapshot.sources."""

from __future__ import annotations

from ..config import LayaConfig
from ..log import get_logger
from .atspi import ATSPISetupError, ATSPIObserver
from .kwin import KWinController
from .snapshot import DesktopSnapshot
from .vision import OcrEngine, ScreenCapture, VisionUnavailable

log = get_logger("observe.composite")


class CompositeObserver:
    def __init__(self, cfg: LayaConfig, atspi: ATSPIObserver | None = None,
                 kwin: KWinController | None = None,
                 capture: ScreenCapture | None = None, ocr: OcrEngine | None = None) -> None:
        self.cfg = cfg
        self.atspi = atspi or ATSPIObserver(cfg)
        self.kwin = kwin or KWinController()
        self.capture = capture or ScreenCapture(cfg)
        self.ocr = ocr or OcrEngine(cfg)

    def snapshot(self) -> DesktopSnapshot:
        snap = DesktopSnapshot(sources=[])

        # --- window list: KWin first (authoritative on Plasma), AT-SPI merge
        kwin_windows = []
        if self.cfg.observe.use_kwin and self.kwin.available():
            try:
                kwin_windows = self.kwin.windows()
                if kwin_windows:
                    snap.sources.append("kwin")
            except Exception as exc:  # never let observation crash a task
                log.debug("kwin windows failed: %s", exc)
        atspi_windows = []
        if self.cfg.observe.use_atspi and self.atspi.available():
            try:
                atspi_windows = self.atspi.windows()
                if atspi_windows:
                    snap.sources.append("atspi-windows")
            except (ATSPISetupError, Exception) as exc:  # noqa: BLE001
                log.debug("atspi windows failed: %s", exc)

        snap.windows = _merge_windows(kwin_windows, atspi_windows)

        # --- element tree of the focused window (AT-SPI only)
        focused = snap.focused_window
        if focused is None and atspi_windows:
            focused = next((w for w in atspi_windows if w.focused), None)
        if self.cfg.observe.use_atspi and self.atspi.available():
            try:
                tree = self.atspi.element_tree(focused)
                if tree is not None:
                    snap.elements = tree
                    snap.focused_element = ATSPIObserver._find_focused(tree)
                    snap.sources.append("atspi-elements")
            except Exception as exc:  # noqa: BLE001
                log.debug("atspi tree failed: %s", exc)
        if focused:
            snap.active_app = focused.app_name or focused.app_id
            snap.active_window = focused.window_id

        # --- OCR fallback only when we still know nothing about content
        if self.cfg.observe.use_ocr and not snap.elements and self.capture.available():
            try:
                image = self.capture.capture()
                snap.screen_text = self.ocr.read_text(image)
                snap.sources.append("ocr")
            except VisionUnavailable as exc:
                log.debug("ocr fallback failed: %s", exc)
        return snap


def _merge_windows(kwin_windows, atspi_windows):
    """Prefer KWin records; add AT-SPI windows that KWin did not report."""
    merged = list(kwin_windows)
    seen = {w.window_id for w in merged}
    seen_apps = {w.app_id.lower() for w in merged if w.app_id}
    for w in atspi_windows:
        key = w.window_id or w.title
        if key and key not in seen and w.app_id.lower() not in seen_apps:
            merged.append(w)
            seen.add(key)
    # exactly one focused window
    focused = [w for w in merged if w.focused]
    if len(focused) > 1:
        for w in focused[1:]:
            w.focused = False
    return merged
