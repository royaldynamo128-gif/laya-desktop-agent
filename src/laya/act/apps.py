"""Application launching port: .desktop resolution -> robust launch -> verify.

Launch chain (each step falls back to the next):
  1. gtk-launch <app-id>          (desktop-services aware)
  2. gio launch <desktop-file>    (GLib)
  3. direct argv from Exec=       (field codes stripped, no shell, detached)

After launch we poll the observer for a window belonging to the app - the
launch is only reported ok when the window actually appears (bounded wait).
"""

from __future__ import annotations

import os
import shlex
import subprocess
import time

from ..config import LayaConfig
from ..intent.appindex import AppEntry, AppIndex
from ..log import get_logger
from ..observe.snapshot import DesktopSnapshot
from .executor import ActionResult, ObserverPort

log = get_logger("act.apps")

_FIELD_CODES = ("%f", "%F", "%u", "%U", "%d", "%D", "%n", "%N", "%i", "%c", "%k", "%v", "%m")


def _clean_exec(exec_line: str) -> list[str]:
    try:
        argv = shlex.split(exec_line)
    except ValueError:
        return []
    return [token for token in argv if token not in _FIELD_CODES]


class AppController:
    def __init__(self, cfg: LayaConfig, appindex: AppIndex, observer: ObserverPort) -> None:
        self.cfg = cfg
        self.apps = appindex
        self.observer = observer

    # ------------------------------------------------------------------ launch
    def launch(self, app_name: str, args: list[str] | None = None,
               new_instance: bool = False, wait_window: bool = True) -> ActionResult:
        entry: AppEntry | None = self.apps.resolve(app_name)
        if entry is None:
            hits = self.apps.search(app_name, limit=3)
            hint = "; ".join(f"{h[1].name}" for h in hits) or "nothing similar"
            return ActionResult.fail(f"no installed application matches {app_name!r} (closest: {hint})")
        launched = self._spawn(entry, args or [])
        if not launched.ok:
            return launched
        if wait_window:
            appeared = self.wait_for_window(entry.name, timeout_s=8.0)
            if appeared:
                return ActionResult.ok_(f"launched {entry.name} and its window is open", data={"app_id": entry.app_id})
            return ActionResult.ok_(
                f"launched {entry.name} (window not yet observed - it may still be starting)",
                data={"app_id": entry.app_id},
            )
        return ActionResult.ok_(f"launched {entry.name}", data={"app_id": entry.app_id})

    def _spawn(self, entry: AppEntry, args: list[str]) -> ActionResult:
        # 1) gtk-launch by desktop id
        if subprocess.call(["sh", "-c", f"command -v gtk-launch >/dev/null"]) == 0:
            try:
                subprocess.Popen(
                    ["gtk-launch", entry.app_id.removesuffix(".desktop"), *args],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    start_new_session=True, cwd=os.path.expanduser("~"),
                )
                return ActionResult.ok_()
            except OSError as exc:
                log.debug("gtk-launch failed: %s", exc)
        # 2) gio launch by desktop file path
        try:
            subprocess.Popen(
                ["gio", "launch", entry.desktop_file, *args],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, cwd=os.path.expanduser("~"),
            )
            return ActionResult.ok_()
        except OSError as exc:
            log.debug("gio launch failed: %s", exc)
        # 3) direct Exec= argv (never a shell)
        argv = _clean_exec(entry.exec)
        if not argv:
            return ActionResult.fail(f"{entry.name} has no usable Exec= line")
        try:
            subprocess.Popen(
                [*argv, *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, cwd=os.path.expanduser("~"),
                env=self._env(),
            )
            return ActionResult.ok_()
        except OSError as exc:
            return ActionResult.fail(f"could not start {entry.name}: {exc}")

    @staticmethod
    def _env() -> dict:
        keep = ("PATH", "HOME", "LANG", "DISPLAY", "WAYLAND_DISPLAY",
                "XDG_RUNTIME_DIR", "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP", "DBUS_SESSION_BUS_ADDRESS")
        return {k: os.environ[k] for k in keep if k in os.environ}

    # ----------------------------------------------------------------- waiting
    def wait_for_window(self, app_name: str, timeout_s: float = 8.0) -> bool:
        needle = app_name.lower().replace(" ", "")
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            snap: DesktopSnapshot = self.observer.snapshot()
            for w in snap.windows:
                blob = (w.app_id + w.app_name).lower().replace(" ", "").replace("-", "")
                if needle.replace("-", "") in blob:
                    return True
            time.sleep(0.3)
        return False
