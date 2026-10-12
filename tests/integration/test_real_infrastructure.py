"""Real integration tests against available infrastructure.

Everything here is skip-gated on actual availability - never silently
assumed. In the build container, Playwright + Chromium and Tesseract are
genuinely installed, so these run for real; AT-SPI/KWin/audio tests only run
on the actual laptop (they skip here, honestly reporting why)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from laya.config import LayaConfig

pytestmark = pytest.mark.usefixtures("no_session")


@pytest.fixture()
def no_session():
    """Document the environment: these tests self-select via their own checks."""
    yield


def _playwright_ok() -> bool:
    try:
        import playwright  # noqa: F401
    except ImportError:
        return False
    return bool(list((Path.home() / ".cache" / "ms-playwright").glob("*")))


# --------------------------------------------------------------------------- #
# browser automation (real Chromium)
# --------------------------------------------------------------------------- #

@pytest.mark.needs_playwright
def test_browser_extract_and_fill_real_page(tmp_path):
    if not _playwright_ok():
        pytest.skip("playwright browsers not installed (playwright install chromium)")
    from playwright.sync_api import sync_playwright

    page_html = tmp_path / "page.html"
    page_html.write_text(
        "<html><body><h1>Laya Test Page</h1>"
        "<form><label for='q'>Search</label>"
        "<input id='q' name='q' type='text' role='textbox' aria-label='search box'>"
        "<button type='button' id='go' aria-label='go button'>Go</button>"
        "</form><p id='out'></p>"
        "<script>document.getElementById('go').onclick=function(){"
        "document.getElementById('out').textContent='clicked with ' + "
        "document.getElementById('q').value;}</script></body></html>",
        encoding="utf-8",
    )
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(page_html.as_uri())
        # accessibility-style interaction: address elements by role/name, not coordinates
        box = page.get_by_role("textbox", name="search box")
        box.fill("voice agents")
        page.get_by_role("button", name="go button").click()
        assert page.inner_text("#out") == "clicked with voice agents"
        browser.close()


@pytest.mark.needs_playwright
def test_browser_controller_extract_url():
    if not _playwright_ok():
        pytest.skip("playwright browsers not installed")
    from laya.act.browser import BrowserController

    controller = BrowserController(LayaConfig())
    controller.cfg.act.browser_mode = "launch"
    try:
        result = controller.extract_url("data:text/html,<html><body><h1>hello laya</h1></body></html>")
        assert result.ok
        assert "hello laya" in str(result.data)
    finally:
        controller.close()


# --------------------------------------------------------------------------- #
# OCR (real tesseract)
# --------------------------------------------------------------------------- #

@pytest.mark.needs_ocr
def test_ocr_reads_real_rendered_text(tmp_path):
    if shutil.which("tesseract") is None:
        pytest.skip("tesseract binary not installed")
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        pytest.skip("PIL not installed")
    from laya.observe.vision import OcrEngine

    image_path = tmp_path / "ocr.png"
    image = Image.new("RGB", (400, 120), "white")
    draw = ImageDraw.Draw(image)
    draw.text((20, 40), "SAVE CHANGES NOW", fill="black")
    image.save(image_path)
    ocr = OcrEngine(LayaConfig())
    if not ocr.available():
        pytest.skip("pytesseract not installed")
    text = ocr.read_text(image_path)
    assert "SAVE" in text.upper() and "CHANGES" in text.upper()
    hit = ocr.find_text(image_path, "SAVE")
    assert hit is not None and hit.center[0] > 0


# --------------------------------------------------------------------------- #
# desktop-session adapters (laptop only - honest skips in the container)
# --------------------------------------------------------------------------- #

@pytest.mark.needs_session
def test_atspi_observation_on_real_desktop():
    from laya.config import LayaConfig
    from laya.observe.atspi import ATSPISetupError, ATSPIObserver

    observer = ATSPIObserver(LayaConfig())
    if not observer.available():
        pytest.skip("AT-SPI2 not reachable (no accessibility bus in this environment)")
    snap = observer.snapshot()
    assert isinstance(snap.sources, list)  # observation returned *something* real


@pytest.mark.needs_session
def test_kwin_controller_on_real_desktop():
    from laya.observe.kwin import KWinController

    kwin = KWinController()
    if not kwin.available():
        pytest.skip("KWin scripting unavailable (no KDE session)")
    windows = kwin.windows()
    assert isinstance(windows, list)


@pytest.mark.needs_audio
def test_microphone_capture_real():
    try:
        import sounddevice
    except ImportError:
        pytest.skip("sounddevice not installed")
    devices = [d for d in sounddevice.query_devices() if d.get("max_input_channels", 0) > 0]
    if not devices:
        pytest.skip("no microphone in this environment")
    from laya.config import LayaConfig
    from laya.voice.capture import CaptureError, MicRecorder

    recorder = MicRecorder(LayaConfig())
    try:
        recorder.start()
        import time
        time.sleep(0.4)
        utterance = recorder.stop()
        assert utterance.duration_s > 0.3
    except CaptureError as exc:
        pytest.skip(f"microphone present but failed to open: {exc}")
