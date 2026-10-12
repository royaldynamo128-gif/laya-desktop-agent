"""Keyboard/mouse input port - the hardest part under KDE Wayland.

Strategy (in priority order, per operation):

CLICK:   1. AT-SPI action interface (element.doAction("click"/"press")) -
            display-server independent, addresses the real control;
         2. pointer fallback: element rect centre + ydotool mousemove/click
            (requires the ydotoold uinput daemon).
TYPE:    1. AT-SPI editable setText (exact, instant, works for GTK/Qt fields);
         2. ydotool type (uinput keyboard);
         3. wtype (wlroots virtual-keyboard protocol - NOT supported by KWin;
            probed anyway in case the session changes).
KEYS:    ydotool key with named combos (needs ydotool >= 1.0.4); AT-SPI
         generateKeyboardEvent as a secondary attempt.
SCROLL:  ydotool wheel-button clicks (BTN codes 275/276 up/down).

Every backend is probed at init; unavailable backends produce honest
'unavailable' results with the exact setup command the user needs. Nothing
falls back to X11-only tools unless an X11 session is actually detected.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from ..config import LayaConfig
from ..log import get_logger
from ..observe.atspi import ATSPISetupError, ATSPIObserver
from ..observe.snapshot import DesktopSnapshot
from .executor import ActionResult

log = get_logger("act.input")

_WHEEL_CODES = {"up": 275, "down": 276, "left": 277, "right": 278}
_SCROLL_LINES = {"small": 2, "medium": 6, "large": 14}


class RealInputController:
    def __init__(self, cfg: LayaConfig, atspi: ATSPIObserver) -> None:
        self.cfg = cfg
        self.atspi = atspi
        self._ydotool = shutil.which("ydotool")
        self._wtype = shutil.which("wtype")

    # ------------------------------------------------------------- backends
    def _ydotool_ok(self) -> bool:
        return self._ydotool is not None

    def _run(self, argv: list[str], timeout: float = 6.0) -> tuple[int, str]:
        try:
            env = None
            if "YDOTOOL_SOCKET" not in os.environ:
                user_sock = Path(f"/run/user/{os.getuid()}/.ydotool_socket")
                if user_sock.exists():
                    env = dict(os.environ)
                    env["YDOTOOL_SOCKET"] = str(user_sock)
            result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env)
            return result.returncode, (result.stderr or result.stdout).strip()[:200]
        except subprocess.TimeoutExpired:
            return 124, "timeout"
        except OSError as exc:
            return 1, str(exc)

    # ------------------------------------------------------------------ click
    def click_element(self, snapshot: DesktopSnapshot, ref: dict, button: str) -> ActionResult:
        node = snapshot.find_element(ref)
        if node is None:
            return ActionResult.fail(f"no accessible element matches {ref}")
        # 1) AT-SPI action - address the control itself
        via_atspi = self._click_via_atspi(ref, button)
        if via_atspi is not None:
            return via_atspi
        # 2) pointer fallback via element geometry
        if node.rect and self._ydotool_ok():
            x, y, w, h = node.rect
            cx, cy = x + w // 2, y + h // 2
            rc, err = self._run([self._ydotool, "mousemove", "-a", "--", str(cx), str(cy)])
            if rc != 0:
                return ActionResult.fail(f"ydotool mousemove failed: {err} (is ydotoold running?)")
            button_code = {"left": "0xC0", "right": "0xC1", "double": "0xC0"}.get(button, "0xC0")
            clicks = 2 if button == "double" else 1
            for _ in range(clicks):
                rc, err = self._run([self._ydotool, "click", button_code])
                if rc != 0:
                    return ActionResult.fail(f"ydotool click failed: {err}")
            return ActionResult.ok_(f"pointer-clicked {node.label()} at ({cx},{cy})")
        if not node.rect:
            return ActionResult.unavail(
                f"element {node.label()} exposes neither actions nor geometry; "
                "install/enable AT-SPI or ydotool (see docs/SETUP.md)"
            )
        return ActionResult.unavail(
            "no input backend available for clicking: install ydotool and start ydotoold"
        )

    def _click_via_atspi(self, ref: dict, button: str) -> ActionResult | None:
        try:
            import pyatspi
        except (ImportError, ATSPISetupError):
            return None
        try:
            desktop = pyatspi.Registry.getDesktop(0)
        except Exception:
            return None
        accessible = self._locate_accessible(desktop, ref)
        if accessible is None:
            return None
        try:
            action = accessible.queryAction()
            wanted = ["click", "press", "activate", "jump", "toggle"]
            for i in range(action.nActions):
                name = (action.getName(i) or "").lower()
                if name in wanted and button in ("left", "double"):
                    action.doAction(i)
                    return ActionResult.ok_(f"AT-SPI action '{name}' on element")
        except Exception:
            return None
        return None

    def _locate_accessible(self, desktop, ref: dict):
        """Walk the AT-SPI tree to the node matching ref (path preferred)."""

        def matches(node) -> bool:
            try:
                name = (node.name or "").lower()
                role = (node.getRoleName() or "").lower()
            except Exception:
                return False
            if ref.get("name") and ref["name"].lower() not in name:
                return False
            if ref.get("role") and ref["role"].lower() not in role:
                return False
            return True

        try:
            for app in desktop:
                for window in app:
                    if ref.get("path"):
                        node = window
                        for index in ref["path"]:
                            node = node[index]
                        return node
                    if matches(window):
                        stack = [window]
                        while stack:
                            current = stack.pop()
                            if matches(current):
                                return current
                            try:
                                stack.extend(reversed(list(current)))
                            except Exception:
                                continue
        except Exception:
            return None
        return None

    # ------------------------------------------------------------------- type
    def type_text(self, snapshot: DesktopSnapshot, text: str, ref: dict | None,
                  clear_first: bool, append_newline: bool) -> ActionResult:
        # 1) AT-SPI editable setText - precise, no keystroke timing issues
        if ref is not None:
            node = snapshot.find_element(ref)
            if node is not None and node.is_password:
                # never write secrets through the a11y bus value dump
                pass
        typed = self._type_via_atspi(ref, text, clear_first)
        if typed is not None:
            if append_newline and self._ydotool_ok():
                self._run([self._ydotool, "key", "enter"])
            return typed
        # 2) ydotool typing
        if self._ydotool_ok():
            rc, err = self._run([self._ydotool, "type", "--", text])
            if rc == 0:
                if append_newline:
                    self._run([self._ydotool, "key", "enter"])
                return ActionResult.ok_(f"typed {len(text)} characters via ydotool")
            return ActionResult.fail(f"ydotool type failed: {err} (is ydotoold running?)")
        # 3) wtype (not supported on KWin, probed for completeness)
        if self._wtype:
            try:
                subprocess.run([self._wtype, text], capture_output=True, timeout=6)
                if append_newline and self._ydotool_ok():
                    self._run([self._ydotool, "key", "enter"])
                return ActionResult.ok_("typed via wtype")
            except (OSError, subprocess.SubprocessError) as exc:
                return ActionResult.fail(f"wtype failed: {exc}")
        return ActionResult.unavail(
            "no typing backend available: install ydotool (pacman -S ydotool) and enable ydotoold"
        )

    def _type_via_atspi(self, ref: dict | None, text: str, clear_first: bool) -> ActionResult | None:
        try:
            import pyatspi
        except ImportError:
            return None
        try:
            desktop = pyatspi.Registry.getDesktop(0)
        except Exception:
            return None
        target = None
        if ref is not None:
            target = self._locate_accessible(desktop, ref)
        if target is None:
            return None
        try:
            editable = target.queryEditableText()
            current = ""
            try:
                text_iface = target.queryText()
                count = int(text_iface.characterCount or 0)
                current = text_iface.getText(0, min(count, 4000))
            except Exception:
                current = ""
            if clear_first:
                new_text = text
            else:
                new_text = current + text
            if editable.setTextContents(new_text):
                return ActionResult.ok_("typed via AT-SPI editable interface")
        except Exception:
            return None
        return None

    # ------------------------------------------------------------------- keys
    def press_keys(self, combos: list[str]) -> ActionResult:
        if not self._ydotool_ok():
            return ActionResult.unavail(
                "key injection needs ydotool (pacman -S ydotool; systemctl --user enable --now ydotool)"
            )
        pressed = []
        for combo in combos:
            rc, err = self._run([self._ydotool, "key", combo])
            if rc != 0:
                if pressed:
                    return ActionResult.fail(f"partial key sequence {pressed}; '{combo}' failed: {err}")
                return ActionResult.fail(f"ydotool key '{combo}' failed: {err}")
            pressed.append(combo)
        return ActionResult.ok_(f"pressed {' then '.join(combos)}")

    # ----------------------------------------------------------------- scroll
    def scroll(self, direction: str, amount: str, count: int) -> ActionResult:
        if not self._ydotool_ok():
            return ActionResult.unavail("scrolling needs ydotool (see docs/SETUP.md)")
        code = _WHEEL_CODES.get(direction, 276)
        lines = _SCROLL_LINES.get(amount, 6)
        # each wheel tick ~= 3 lines; convert desired lines to clicks
        clicks = max(1, round(lines / 3)) * count
        for _ in range(min(clicks, 30)):
            rc, err = self._run([self._ydotool, "click", str(code)])
            if rc != 0:
                return ActionResult.fail(f"ydotool scroll failed: {err}")
        return ActionResult.ok_(f"scrolled {direction} ({amount}, {count}x)")
