"""Wiring: build the real adapter bundle for the KDE Plasma / Wayland desktop."""

from __future__ import annotations

from ..config import LayaConfig
from ..intent.appindex import AppIndex
from ..observe.atspi import ATSPIObserver
from ..observe.composite import CompositeObserver
from ..observe.kwin import KWinController
from ..policy.risk import Policy
from .apps import AppController
from .browser import BrowserController
from .executor import ActionExecutor, Adapters
from .files import FileOps
from .input import RealInputController
from .system import SystemControls
from .terminal import TerminalRunner
from .windows import WindowController


def build_real_stack(cfg: LayaConfig):
    """Create and connect every real component. Returns (executor, observer,
    appindex, policy, kwin, browser) - the objects the orchestrator needs."""
    appindex = AppIndex(aliases=cfg.intent.app_aliases)
    atspi = ATSPIObserver(cfg)
    kwin = KWinController()
    observer = CompositeObserver(cfg, atspi=atspi, kwin=kwin)
    policy = Policy(cfg)
    adapters = Adapters(
        observer=observer,
        apps=AppController(cfg, appindex, observer),
        windows=WindowController(cfg, kwin),
        input=RealInputController(cfg, atspi),
        browser=BrowserController(cfg),
        files=FileOps(cfg),
        terminal=TerminalRunner(cfg, policy.shell),
        system=SystemControls(cfg),
    )
    executor = ActionExecutor(cfg, adapters)
    return {
        "executor": executor,
        "observer": observer,
        "appindex": appindex,
        "policy": policy,
        "kwin": kwin,
        "browser": adapters.browser,
        "adapters": adapters,
    }
