"""Browser port.

Two clearly separated concerns:

1. OPEN_URL for the USER's desktop browser -> xdg-open / gio open. Simple,
   always works, keeps the user's session/profile/logins. No automation.

2. Page READING for tasks like "summarize this page" -> Playwright:
   - cdp mode: attach to the user's running browser started with
     --remote-debugging-port=9222 (reuses real logins; see docs/SETUP.md)
   - launch mode: a separate headless Chromium instance for extraction tasks.

Laya never bypasses authentication, anti-bot checks or paywalls - pages are
read with the same access the user already has, no more.
"""

from __future__ import annotations

import shutil
import subprocess

from ..config import LayaConfig
from ..log import get_logger
from .executor import ActionResult

log = get_logger("act.browser")


class BrowserController:
    def __init__(self, cfg: LayaConfig) -> None:
        self.cfg = cfg
        self._playwright = None
        self._browser = None

    # ------------------------------------------------------------ open in browser
    def open_url(self, url: str, new_tab: bool = True, browser: str | None = None) -> ActionResult:
        if browser:
            executable = shutil.which(browser)
            if not executable:
                return ActionResult.fail(f"browser binary '{browser}' not found")
            try:
                subprocess.Popen(
                    [executable, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                return ActionResult.ok_(f"opened {url} in {browser}")
            except OSError as exc:
                return ActionResult.fail(f"failed to open {browser}: {exc}")
        opener = shutil.which("gio") or shutil.which("xdg-open")
        if not opener:
            return ActionResult.unavail("neither gio nor xdg-open available to open URLs")
        argv = [opener, "open", url] if opener.endswith("gio") else [opener, url]
        try:
            subprocess.Popen(
                argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return ActionResult.ok_(f"opened {url} in the default browser")
        except OSError as exc:
            return ActionResult.fail(f"could not open URL: {exc}")

    # ---------------------------------------------------------------- playwright
    def _ensure_playwright(self):
        if self._browser is not None:
            return self._browser
        from playwright.sync_api import sync_playwright

        self._playwright = sync_playwright().start()
        if self.cfg.act.browser_mode == "cdp":
            try:
                self._browser = self._playwright.chromium.connect_over_cdp(
                    f"http://127.0.0.1:{self.cfg.act.cdp_port}", timeout=5000
                )
                return self._browser
            except Exception as exc:
                log.debug("CDP attach failed (%s); falling back to launch", exc)
        self._browser = self._playwright.chromium.launch(headless=True)
        return self._browser

    def read_page(self, source: str, max_chars: int) -> ActionResult:
        """READ_TEXT handler. source=focused/window/selection needs AT-SPI;
        browser_page reads the active browser page via Playwright."""
        if source != "browser_page":
            return self._read_via_atspi(source, max_chars)
        try:
            browser = self._ensure_playwright()
        except ImportError:
            return ActionResult.unavail("playwright not installed (pip install playwright && playwright install chromium)")
        except Exception as exc:
            return ActionResult.fail(f"cannot attach to a browser: {exc}")
        try:
            context = browser.contexts[0] if browser.contexts else browser.new_context()
            pages = context.pages
            if not pages:
                return ActionResult.fail("no open browser page to read")
            text = pages[-1].inner_text("body")[:max_chars]
            return ActionResult.ok_(f"read {len(text)} chars from the active page", data=text)
        except Exception as exc:
            return ActionResult.fail(f"page read failed: {exc}")

    def _read_via_atspi(self, source: str, max_chars: int) -> ActionResult:
        # Reading focused/window/selection text is an observation concern:
        # re-snapshot and pull text from the accessibility tree.
        from ..observe.composite import CompositeObserver

        snap = CompositeObserver(self.cfg).snapshot()
        if source == "focused" and snap.focused_element is not None:
            value = snap.focused_element.value or snap.focused_element.name
            return ActionResult.ok_(value[:max_chars], data=value[:max_chars])
        if snap.elements is not None:
            chunks = []
            for node in snap.elements.walk():
                if node.value:
                    chunks.append(node.value)
                elif node.name and node.role and "text" in node.role.lower():
                    chunks.append(node.name)
                if sum(len(c) for c in chunks) >= max_chars:
                    break
            text = "\n".join(chunks)[:max_chars]
            return ActionResult.ok_(f"read {len(text)} chars from the window", data=text)
        if snap.screen_text:
            return ActionResult.ok_("read via OCR", data=snap.screen_text[:max_chars])
        return ActionResult.unavail("no text source available (AT-SPI tree empty)")

    def extract_url(self, url: str, max_chars: int = 8000) -> ActionResult:
        """Navigate a Playwright page to a URL and extract its text."""
        try:
            browser = self._ensure_playwright()
        except ImportError:
            return ActionResult.unavail("playwright not installed")
        except Exception as exc:
            return ActionResult.fail(f"cannot start browser: {exc}")
        try:
            context = browser.contexts[0] if browser.contexts else browser.new_context()
            page = context.new_page()
            page.goto(url, timeout=20000, wait_until="domcontentloaded")
            text = page.inner_text("body")[:max_chars]
            page.close()
            return ActionResult.ok_(f"extracted {len(text)} chars from {url}", data=text)
        except Exception as exc:
            return ActionResult.fail(f"extraction failed for {url}: {str(exc)[:200]}")

    def close(self) -> None:
        try:
            if self._browser:
                self._browser.close()
            if self._playwright:
                self._playwright.stop()
        except Exception:
            pass
