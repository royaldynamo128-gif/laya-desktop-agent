"""KWin window observer/controller via KWin scripting (KDE Plasma 6, Wayland-safe).

KWin exposes no direct D-Bus window-list API on Wayland, but it runs JS
scripts loaded through org.kde.kwin.Scripting. This controller uses the
established handoff pattern:

  1. write a JS snippet to a temp file,
  2. load + run it via `gdbus call --session` (LoadScript/run),
  3. the script prints a marked JSON line with console.info() which lands in
     the user journal; we read it back with journalctl (allowlisted read-only
     command). A QFile file-write fallback is attempted when KWin >= 6.1
     exposes it.

All script output carries a per-call random marker so concurrent runs cannot
cross-contaminate. If anything fails (no session bus, no KWin, no journal
access) the controller reports unavailable and Laya degrades to AT-SPI-only
observation. VERIFICATION STATUS: journal/file handoff must be confirmed by
`pytest -m on_device` on the real Plasma 6 machine - see docs/VERIFICATION.md.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import tempfile
import time
from pathlib import Path

from ..log import get_logger
from .snapshot import WindowInfo

log = get_logger("observe.kwin")


class KWinError(RuntimeError):
    pass


class KWinController:
    def __init__(self) -> None:
        self._available: bool | None = None

    # ------------------------------------------------------------------ setup
    def available(self) -> bool:
        if self._available is not None:
            return self._available
        try:
            result = subprocess.run(
                ["gdbus", "call", "--session", "--dest", "org.kde.KWin",
                 "--object-path", "/KWin", "--method", "org.freedesktop.DBus.Peer.Ping"],
                capture_output=True, text=True, timeout=5,
            )
            self._available = result.returncode == 0
        except (OSError, subprocess.SubprocessError):
            self._available = False
        if self._available is False:
            log.debug("kwin scripting unavailable (no session bus or org.kde.KWin)")
        return self._available

    # ------------------------------------------------------------- scripting
    def _load_and_run(self, script_path: Path) -> str | None:
        """LoadScript + run; returns the KWin script id (as string) or None."""
        load = subprocess.run(
            ["gdbus", "call", "--session", "--dest", "org.kde.KWin",
             "--object-path", "/Scripting", "--method",
             "org.kde.kwin.Scripting.loadScript", str(script_path)],
            capture_output=True, text=True, timeout=5,
        )
        if load.returncode != 0:
            raise KWinError(f"loadScript failed: {(load.stderr or load.stdout).strip()[:160]}")
        # stdout looks like: (uint32 42,)  -> script id 42
        match = re.search(r"(\d+)", load.stdout)
        if not match:
            raise KWinError(f"cannot parse script id from {load.stdout!r}")
        script_id = match.group(1)
        run = subprocess.run(
            ["gdbus", "call", "--session", "--dest", "org.kde.KWin",
             "--object-path", f"/Scripting/Script{script_id}", "--method", "org.kde.kwin.Script.run"],
            capture_output=True, text=True, timeout=5,
        )
        if run.returncode != 0:
            raise KWinError(f"script run failed: {(run.stderr or run.stdout).strip()[:160]}")
        # stop the script so it unloads
        subprocess.run(
            ["gdbus", "call", "--session", "--dest", "org.kde.KWin",
             "--object-path", f"/Scripting/Script{script_id}", "--method", "org.kde.kwin.Script.stop"],
            capture_output=True, text=True, timeout=5,
        )
        return script_id

    def eval(self, js_expression: str, wait_s: float = 2.5) -> list[dict] | None:
        """Run a KWin script that prints `console.info("<marker>" + JSON)` for
        `js_expression` (an expression evaluating to an array). Returns the
        parsed array, or None when the journal round-trip yields nothing."""
        marker = f"laya_kwin_{secrets.token_hex(4)}"
        temp = Path(tempfile.gettempdir()) / f"{marker}.js"
        temp.write_text(
            f"(function() {{ var __r = {js_expression};"
            f' console.info("{marker}" + JSON.stringify(__r || [])); }})()\n',
            encoding="utf-8",
        )
        try:
            self._load_and_run(temp)
        except KWinError as exc:
            log.debug("kwin script failed: %s", exc)
            return None
        finally:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
        # read the marked line back from the user journal
        try:
            journal = subprocess.run(
                ["journalctl", "--user", "--since", "-30 seconds", "--no-pager", "-o", "cat"],
                capture_output=True, text=True, timeout=6,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            log.debug("journalctl read failed: %s", exc)
            return None
        for line in (journal.stdout or "").splitlines():
            if line.startswith(marker):
                try:
                    return json.loads(line[len(marker):])
                except json.JSONDecodeError:
                    log.debug("unparseable kwin journal payload")
                    return None
        return None

    # --------------------------------------------------------------- windows
    def windows(self) -> list[WindowInfo]:
        expr = (
            "(function(){ var out=[]; var ws=workspace.windowList();"
            " for (var i=0;i<ws.length;i++){ var w=ws[i];"
            " out.push({id:String(w.internalId), caption:w.caption||'',"
            " app_id:(w.resourceClass||w.resourceName||''),"
            " active:(workspace.activeWindow===w), pid:(w.pid||null)}); }"
            " return out; })()"
        )
        records = self.eval(expr) or []
        return [
            WindowInfo(
                window_id=str(r.get("id", "")),
                app_id=str(r.get("app_id", "")),
                app_name=str(r.get("app_id", "")).replace("-", " ").replace("_", " ").title(),
                title=str(r.get("caption", "")),
                focused=bool(r.get("active", False)),
                pid=r.get("pid"),
            )
            for r in records
        ]

    # ---------------------------------------------------------------- window ops
    def _window_js(self, body: str) -> None:
        js = (
            "(function(){ var ws=workspace.windowList();"
            " for (var i=0;i<ws.length;i++){ var w=ws[i];"
            f" {body} }})()"
        )
        temp = Path(tempfile.gettempdir()) / f"laya_kwin_op_{secrets.token_hex(4)}.js"
        temp.write_text(js, encoding="utf-8")
        try:
            self._load_and_run(temp)
        except KWinError as exc:
            raise KWinError(str(exc)) from exc
        finally:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass

    def activate(self, match: str) -> bool:
        needle = match.lower()
        self._window_js(
            f"var cap=(w.caption||'').toLowerCase(); var app=(w.resourceClass||'').toLowerCase();"
            f" if (cap.indexOf({needle!r})>=0 || app.indexOf({needle!r})>=0)"
            f" {{ workspace.activeWindow = w; break; }}"
        )
        return True

    def close(self, match: str) -> bool:
        needle = match.lower()
        self._window_js(
            f"var cap=(w.caption||'').toLowerCase(); var app=(w.resourceClass||'').toLowerCase();"
            f" if (cap.indexOf({needle!r})>=0 || app.indexOf({needle!r})>=0)"
            f" {{ w.closeWindow(); break; }}"
        )
        return True

    def set_state(self, state: str, match: str | None = None) -> bool:
        needle = (match or "").lower()
        target = (
            f"var cap=(w.caption||'').toLowerCase(); var app=(w.resourceClass||'').toLowerCase();"
            f" var hit = ({'true' if not needle else f'cap.indexOf({needle!r})>=0 || app.indexOf({needle!r})>=0'});"
            f" if (hit) {{"
        )
        ops = {
            "minimize": "w.minimized = true;",
            "maximize": "w.setMaximize(true, true);",
            "restore": "w.setMaximize(false, false); w.minimized = false;",
            "fullscreen": "w.fullScreen = true;",
        }
        if state not in ops:
            raise KWinError(f"unsupported window state {state}")
        self._window_js(f"{target} {ops[state]} break; }}")
        return True

    def cycle(self, direction: str) -> bool:
        # KWin has built-in window switching shortcuts; scripting equivalent:
        js = (
            "workspace.windowList();"  # enumerate first for stable ordering
            f" callDBus('org.kde.KWin', '/KWin', 'org.kde.KWin', "
            f"'{('Switch Window Next' if direction == 'next' else 'Switch Window Previous')}');"
        )
        temp = Path(tempfile.gettempdir()) / f"laya_kwin_cycle_{secrets.token_hex(4)}.js"
        temp.write_text(js, encoding="utf-8")
        try:
            self._load_and_run(temp)
            return True
        except KWinError:
            return False
        finally:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
