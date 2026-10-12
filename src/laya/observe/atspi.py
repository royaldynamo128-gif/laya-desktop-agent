"""AT-SPI2 accessibility observer - Laya's primary way of seeing the desktop.

Accessibility-first means: controls are addressed by their real labels, roles,
states and actions ("click the button named Save"), not by pixel coordinates.
This works on Wayland (AT-SPI2 is display-server independent) and covers
GTK/Qt/Electron/Chromium apps when accessibility bridges are enabled:

  - Qt (KDE):        QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1
  - GTK:             GTK_MODULES=gail:atk-bridge
  - Chromium/Electron: ACCESSIBILITY_ENABLED=1 (or a screen reader is detected)

All of this is probed and documented by `laya doctor` on the real machine.
The observer is strictly read-only; element *actions* (click etc.) are invoked
by laya.act.input, never here.
"""

from __future__ import annotations

from ..config import LayaConfig
from ..log import get_logger
from .snapshot import DesktopSnapshot, ElementNode, WindowInfo

log = get_logger("observe.atspi")

_REDACTED = "«redacted»"


class ATSPISetupError(RuntimeError):
    pass


class ATSPIObserver:
    """Reads windows and the focused app's accessibility tree via pyatspi."""

    def __init__(self, cfg: LayaConfig) -> None:
        self.cfg = cfg
        self._desktop = None
        self._failed = False

    # ------------------------------------------------------------------ setup
    def _connect(self):
        if self._desktop is not None:
            return self._desktop
        if self._failed:
            raise ATSPISetupError("AT-SPI previously failed to initialise on this machine")
        try:
            import pyatspi  # lazy: heavy import, only on real desktops
        except ImportError as exc:
            self._failed = True
            raise ATSPISetupError(
                "pyatspi not installed (on Arch: pacman -S python-pyatspi or pip install pyatspi)"
            ) from exc
        try:
            self._desktop = pyatspi.Registry.getDesktop(0)
        except Exception as exc:  # no accessibility bus / at-spi2 not running
            self._failed = True
            raise ATSPISetupError(f"cannot reach the AT-SPI2 accessibility bus: {exc}") from exc
        return self._desktop

    def available(self) -> bool:
        try:
            self._connect()
            return True
        except ATSPISetupError:
            return False

    # ------------------------------------------------------------- observation
    def windows(self) -> list[WindowInfo]:
        """Enumerate top-level windows across all applications."""
        result: list[WindowInfo] = []
        desktop = self._connect()
        try:
            for app in desktop:
                try:
                    for window in app:
                        result.append(self._window_info(app, window))
                except Exception:
                    continue
        except Exception as exc:
            log.debug("atspi window enumeration failed: %s", exc)
        return result

    @staticmethod
    def _window_info(app, window) -> WindowInfo:
        def safe(getter, default=""):
            try:
                return getter() or default
            except Exception:
                return default

        states = []
        try:
            states = [s for s in window.getState().getStates()]
        except Exception:
            pass
        focused = any("active" in str(s).lower() or "focused" in str(s).lower() for s in states)
        return WindowInfo(
            window_id=safe(lambda: window.name, ""),
            app_id=safe(lambda: app.id if isinstance(app.id, str) else "", ""),
            app_name=safe(lambda: app.name, ""),
            title=safe(lambda: window.name, ""),
            focused=focused,
            pid=None,
        )

    def element_tree(self, window: WindowInfo | None = None) -> ElementNode | None:
        """Build an ElementNode tree for the focused (or given) window."""
        desktop = self._connect()
        target = None
        try:
            for app in desktop:
                for win in app:
                    info = self._window_info(app, win)
                    if window is None and info.focused:
                        target = (app, win)
                        break
                    if window is not None and info.window_id == window.window_id:
                        target = (app, win)
                        break
                if target:
                    break
        except Exception as exc:
            log.debug("atspi tree locate failed: %s", exc)
            return None
        if target is None:
            return None
        _, win = target
        budget = self.cfg.observe.max_elements
        return self._convert(win, path=[], depth=0, budget=[budget])

    def snapshot(self) -> DesktopSnapshot:
        """Combined snapshot: windows + focused app element tree."""
        snap = DesktopSnapshot(sources=[])
        try:
            snap.windows = self.windows()
            focused = snap.focused_window
            if focused:
                snap.active_app = focused.app_name or focused.app_id
                snap.active_window = focused.window_id
            tree = self.element_tree()
            if tree:
                snap.elements = tree
                snap.focused_element = self._find_focused(tree)
            snap.sources.append("atspi")
        except ATSPISetupError as exc:
            log.debug("atspi unavailable: %s", exc)
        return snap

    # ------------------------------------------------------------------ tree
    def _convert(self, accessible, path: list[int], depth: int, budget: list[int]) -> ElementNode | None:
        if budget[0] <= 0 or depth > self.cfg.observe.element_max_depth:
            return None
        budget[0] -= 1

        def safe(call, default=""):
            try:
                value = call()
                return default if value is None else value
            except Exception:
                return default

        name = safe(lambda: accessible.name)
        role = safe(lambda: accessible.getRoleName())
        node = ElementNode(name=name, role=role, path=list(path))

        try:
            states = accessible.getState()
            node.states = [str(s) for s in states.getStates()][:12]
        except Exception:
            node.states = []
        # Mask credential values before anything else sees them.
        node.password = node.is_password
        try:
            text = accessible.queryText()
            value = safe(lambda: text.getText(0, min(int(safe(lambda: text.characterCount, "200")), 200)))
        except Exception:
            value = ""
        node.value = _REDACTED if node.password else str(value)[:200]
        node.focused = any("focused" in s.lower() for s in node.states)
        try:
            action = accessible.queryAction()
            node.actions = [action.getName(i) for i in range(action.nActions)][:6]
        except Exception:
            node.actions = []
        try:
            import pyatspi as _pa

            component = accessible.queryComponent()
            extents = component.getExtents(_pa.XY_SCREEN)
            node.rect = (extents.x, extents.y, extents.width, extents.height)
        except Exception:
            node.rect = None

        try:
            for index, child in enumerate(accessible):
                converted = self._convert(child, path + [index], depth + 1, budget)
                if converted is not None:
                    node.children.append(converted)
        except Exception:
            pass
        return node

    @staticmethod
    def _find_focused(root: ElementNode) -> ElementNode | None:
        for node in root.walk():
            if node.focused:
                return node
        return None
