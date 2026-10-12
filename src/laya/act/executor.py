"""Action executor: validated actions -> real desktop operations.

The executor is the ONLY component that touches the desktop. It dispatches a
validated ActionSpec to the port-adapter for its action type, each guarded by
a timeout and a cancellation check. Every handler returns an ActionResult
with human-readable evidence - success claims are backed by evidence, never
assumed. Verification against the observation before/after happens in
verify(), called by the orchestrator.

The adapters (apps/input/browser/files/terminal/system) are constructor
injected: real implementations for the KDE desktop, fakes for the headless
test world. This is what makes the whole engine testable without a display.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..config import LayaConfig
from ..decide.schema import ActionSpec, ActionType
from ..log import get_logger
from ..observe.snapshot import DesktopSnapshot

log = get_logger("act.executor")

__all__ = ["ActionResult", "StepRecord", "VerifyResult", "CancellationToken", "ActionExecutor", "Adapters"]


@dataclass
class ActionResult:
    status: str  # "ok" | "failed" | "timeout" | "denied" | "unavailable"
    evidence: str = ""
    data: Any = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    @classmethod
    def ok_(cls, evidence: str = "", data: Any = None) -> "ActionResult":
        return cls("ok", evidence, data)

    @classmethod
    def fail(cls, evidence: str) -> "ActionResult":
        return cls("failed", evidence)

    @classmethod
    def unavail(cls, evidence: str) -> "ActionResult":
        return cls("unavailable", evidence)

    @classmethod
    def denied_(cls, evidence: str) -> "ActionResult":
        return cls("denied", evidence)


@dataclass
class StepRecord:
    action: str
    status: str
    evidence: str
    verified: str = "unverified"  # "verified" | "unverified" | "failed"
    risk: str = "LOW"

    def to_history(self) -> dict:
        return {"action": self.action, "status": self.status, "evidence": self.evidence[:200],
                "verified": self.verified}


class VerifyResult:
    VERIFIED = "verified"
    UNVERIFIED = "unverified"
    FAILED = "failed"


class CancellationToken:
    """Thread-safe cooperative cancellation (checked between steps and
    before every action executes)."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()


# --------------------------------------------------------------------------- #
# Ports - real adapters on the laptop, fakes in the test world
# --------------------------------------------------------------------------- #


class ObserverPort(Protocol):
    def snapshot(self) -> DesktopSnapshot: ...


class AppsPort(Protocol):
    def launch(self, app_name: str, args: list[str] | None = None,
               new_instance: bool = False, wait_window: bool = True) -> ActionResult: ...


class WindowsPort(Protocol):
    def focus(self, match: str) -> ActionResult: ...
    def close(self, match: str | None) -> ActionResult: ...
    def set_state(self, state: str, match: str | None) -> ActionResult: ...
    def cycle(self, direction: str) -> ActionResult: ...
    def switch_tab(self, direction: str, count: int) -> ActionResult: ...


class InputPort(Protocol):
    def click_element(self, snapshot: DesktopSnapshot, ref: dict, button: str) -> ActionResult: ...
    def type_text(self, snapshot: DesktopSnapshot, text: str, ref: dict | None,
                  clear_first: bool, append_newline: bool) -> ActionResult: ...
    def press_keys(self, combos: list[str]) -> ActionResult: ...
    def scroll(self, direction: str, amount: str, count: int) -> ActionResult: ...


class BrowserPort(Protocol):
    def open_url(self, url: str, new_tab: bool, browser: str | None) -> ActionResult: ...
    def read_page(self, source: str, max_chars: int) -> ActionResult: ...


class FilesPort(Protocol):
    def search(self, query: str, roots: list[str], modified_within_days: int | None,
               kinds: str, max_results: int) -> ActionResult: ...
    def organize(self, op: str, sources: list[str], dest: str | None) -> ActionResult: ...
    def duplicates(self, roots: list[str], min_bytes: int) -> ActionResult: ...


class TerminalPort(Protocol):
    def run_allowlisted(self, command: str, args: list[str], timeout_s: float) -> ActionResult: ...
    def open_terminal(self, workdir: str | None, command: str | None) -> ActionResult: ...


class SystemPort(Protocol):
    def volume(self, op: str, level: int | None, step: int) -> ActionResult: ...
    def get_volume(self) -> int | None: ...
    def media(self, op: str) -> ActionResult: ...
    def brightness(self, op: str, level: int | None, step: int) -> ActionResult: ...
    def screenshot(self, save: bool) -> ActionResult: ...


@dataclass
class Adapters:
    observer: ObserverPort
    apps: AppsPort
    windows: WindowsPort
    input: InputPort
    browser: BrowserPort
    files: FilesPort
    terminal: TerminalPort
    system: SystemPort


class ActionExecutor:
    def __init__(self, cfg: LayaConfig, adapters: Adapters) -> None:
        self.cfg = cfg
        self.adapters = adapters
        self._dispatch = {
            ActionType.LAUNCH_APP: self._h_launch,
            ActionType.CLOSE_WINDOW: self._h_close_window,
            ActionType.FOCUS_WINDOW: self._h_focus,
            ActionType.SWITCH_WINDOW: self._h_switch,
            ActionType.WINDOW_STATE: self._h_window_state,
            ActionType.SWITCH_TAB: self._h_switch_tab,
            ActionType.CLICK_ELEMENT: self._h_click,
            ActionType.TYPE_TEXT: self._h_type,
            ActionType.PRESS_KEYS: self._h_keys,
            ActionType.SCROLL: self._h_scroll,
            ActionType.CLIPBOARD: self._h_clipboard,
            ActionType.OPEN_URL: self._h_open_url,
            ActionType.READ_TEXT: self._h_read,
            ActionType.FILE_SEARCH: self._h_file_search,
            ActionType.FILE_ORGANIZE: self._h_file_organize,
            ActionType.FILE_DUPLICATES: self._h_file_duplicates,
            ActionType.OPEN_TERMINAL: self._h_open_terminal,
            ActionType.RUN_DIAGNOSTIC: self._h_run_diagnostic,
            ActionType.SET_VOLUME: self._h_volume,
            ActionType.MEDIA: self._h_media,
            ActionType.BRIGHTNESS: self._h_brightness,
            ActionType.SCREENSHOT: self._h_screenshot,
            ActionType.WAIT: self._h_wait,
            ActionType.ASK_USER: self._h_ask_user,
            ActionType.DONE: self._h_done,
        }

    # ------------------------------------------------------------------ public
    def execute(self, action: ActionSpec, cancel: CancellationToken,
                timeout_s: float | None = None) -> ActionResult:
        if cancel.cancelled:
            return ActionResult.denied_("cancelled before execution")
        handler = self._dispatch[action.type]
        timeout = timeout_s or self.cfg.act.action_timeout_s
        box: list[ActionResult] = [ActionResult.fail("handler never ran")]

        def run() -> None:
            try:
                box[0] = handler(action, cancel)
            except Exception as exc:  # adapter bugs must never kill a task silently
                log.exception("handler %s crashed", action.type.value)
                box[0] = ActionResult.fail(f"internal error in {action.type.value}: {exc}")

        worker = threading.Thread(target=run, daemon=True, name=f"laya-{action.type.value.lower()}")
        worker.start()
        worker.join(timeout)
        if worker.is_alive():
            log.warning("action %s timed out after %.1fs (worker thread continues in background)",
                        action.type.value, timeout)
            return ActionResult(f"timeout", f"{action.type.value} exceeded {timeout:.1f}s")
        return box[0]

    # ------------------------------------------------------------- verification
    def verify(self, action: ActionSpec, before: DesktopSnapshot,
               after: DesktopSnapshot) -> tuple[str, str]:
        """Honest verification: 'verified' only with positive evidence."""
        t = action.type
        args = action.args
        if t == ActionType.LAUNCH_APP:
            app = args["app"].lower()
            for w in after.windows:
                blob = (w.app_name + " " + w.app_id + " " + (w.title or "")).lower()
                if app in blob:
                    return VerifyResult.VERIFIED, f"window for {args['app']} is open"
            return VerifyResult.UNVERIFIED, "window not yet visible (app may still be starting)"
        if t in (ActionType.FOCUS_WINDOW,):
            match = (args.get("app") or args.get("window") or "").lower()
            focused = after.focused_window
            if focused and match and match in (focused.app_name.lower() + " " + focused.app_id.lower() + " " + focused.title.lower()):
                return VerifyResult.VERIFIED, f"focused {focused.label()}"
            return VerifyResult.UNVERIFIED, "cannot confirm focus change"
        if t == ActionType.TYPE_TEXT:
            fe = after.focused_element
            text = args["text"]
            if fe is not None and (text[-40:] in (fe.value or "") or (fe.value or "").endswith(text[-40:])):
                return VerifyResult.VERIFIED, "focused element contains the typed text"
            return VerifyResult.UNVERIFIED, "typed text not reflected in the focused element (no accessible text state)"
        if t == ActionType.SET_VOLUME:
            level = self.adapters.system.get_volume()
            if level is not None:
                if args.get("op") == "set" and abs(level - int(args["level"])) <= 5:
                    return VerifyResult.VERIFIED, f"volume is {level}%"
                if args.get("op") in ("up", "down", "mute", "unmute"):
                    return VerifyResult.VERIFIED, f"volume is now {level}%"
            return VerifyResult.UNVERIFIED, "volume state not readable"
        if t == ActionType.CLOSE_WINDOW:
            match = (args.get("window") or "").lower()
            if match:
                for w in after.windows:
                    if match in w.label().lower():
                        return VerifyResult.FAILED, f"window matching {match!r} still open"
                return VerifyResult.VERIFIED, "window closed"
            return VerifyResult.UNVERIFIED, "closed focused window (assumed)"
        if t == ActionType.CLICK_ELEMENT:
            ref = args["element"]
            name = ref.get("name", "")
            if name and after.find_element(ref) is None:
                return VerifyResult.VERIFIED, f"element {name!r} no longer present (dialog advanced?)"
            return VerifyResult.UNVERIFIED, "clicked, but no state change observable"
        return VerifyResult.UNVERIFIED, "no automatic verification for this action type"

    # ---------------------------------------------------------------- handlers
    def _snapshot(self) -> DesktopSnapshot:
        return self.adapters.observer.snapshot()

    def _h_launch(self, a: ActionSpec, c) -> ActionResult:
        return self.adapters.apps.launch(
            a.args["app"], a.args.get("args"), a.args.get("new_instance", False),
            a.args.get("wait_window", True),
        )

    def _h_close_window(self, a: ActionSpec, c) -> ActionResult:
        return self.adapters.windows.close(a.args.get("window"))

    def _h_focus(self, a: ActionSpec, c) -> ActionResult:
        return self.adapters.windows.focus(a.args.get("app") or a.args.get("window") or "")

    def _h_switch(self, a: ActionSpec, c) -> ActionResult:
        return self.adapters.windows.cycle(a.args["direction"])

    def _h_window_state(self, a: ActionSpec, c) -> ActionResult:
        return self.adapters.windows.set_state(a.args["state"], a.args.get("window"))

    def _h_switch_tab(self, a: ActionSpec, c) -> ActionResult:
        return self.adapters.windows.switch_tab(a.args["direction"], a.args.get("count", 1))

    def _h_click(self, a: ActionSpec, c) -> ActionResult:
        snap = self._snapshot()
        return self.adapters.input.click_element(snap, a.args["element"], a.args.get("button", "left"))

    def _h_type(self, a: ActionSpec, c) -> ActionResult:
        snap = self._snapshot()
        return self.adapters.input.type_text(
            snap, a.args["text"], a.args.get("element"),
            a.args.get("clear_first", False), a.args.get("append_newline", False),
        )

    def _h_keys(self, a: ActionSpec, c) -> ActionResult:
        return self.adapters.input.press_keys(a.args["keys"])

    def _h_scroll(self, a: ActionSpec, c) -> ActionResult:
        return self.adapters.input.scroll(
            a.args["direction"], a.args.get("amount", "medium"), a.args.get("count", 1)
        )

    def _h_clipboard(self, a: ActionSpec, c) -> ActionResult:
        combos = {"copy": ["ctrl+c"], "cut": ["ctrl+x"], "paste": ["ctrl+v"], "select_all": ["ctrl+a"]}
        return self.adapters.input.press_keys(combos[a.args["op"]])

    def _h_open_url(self, a: ActionSpec, c) -> ActionResult:
        return self.adapters.browser.open_url(a.args["url"], a.args.get("new_tab", True), a.args.get("browser"))

    def _h_read(self, a: ActionSpec, c) -> ActionResult:
        return self.adapters.browser.read_page(a.args["source"], a.args.get("max_chars", 3000))

    def _h_file_search(self, a: ActionSpec, c) -> ActionResult:
        return self.adapters.files.search(
            a.args["query"], a.args.get("roots", []), a.args.get("modified_within_days"),
            a.args.get("kinds", "any"), a.args.get("max_results", 50),
        )

    def _h_file_organize(self, a: ActionSpec, c) -> ActionResult:
        return self.adapters.files.organize(a.args["op"], a.args["sources"], a.args.get("dest"))

    def _h_file_duplicates(self, a: ActionSpec, c) -> ActionResult:
        return self.adapters.files.duplicates(a.args["roots"], a.args.get("min_bytes", self.cfg.files.duplicate_min_bytes))

    def _h_open_terminal(self, a: ActionSpec, c) -> ActionResult:
        return self.adapters.terminal.open_terminal(a.args.get("workdir"), a.args.get("command"))

    def _h_run_diagnostic(self, a: ActionSpec, c) -> ActionResult:
        return self.adapters.terminal.run_allowlisted(
            a.args["command"], a.args.get("args", []), a.args.get("timeout_s", 20.0)
        )

    def _h_volume(self, a: ActionSpec, c) -> ActionResult:
        return self.adapters.system.volume(a.args["op"], a.args.get("level"), a.args.get("step", 10))

    def _h_media(self, a: ActionSpec, c) -> ActionResult:
        return self.adapters.system.media(a.args["op"])

    def _h_brightness(self, a: ActionSpec, c) -> ActionResult:
        return self.adapters.system.brightness(a.args["op"], a.args.get("level"), a.args.get("step", 10))

    def _h_screenshot(self, a: ActionSpec, c) -> ActionResult:
        return self.adapters.system.screenshot(a.args.get("save", True))

    def _h_wait(self, a: ActionSpec, c) -> ActionResult:
        deadline = time.monotonic() + a.args["seconds"]
        while time.monotonic() < deadline:
            if c.cancelled:
                return ActionResult.denied_("cancelled during wait")
            time.sleep(0.05)
        return ActionResult.ok_(f"waited {a.args['seconds']}s")

    def _h_ask_user(self, a: ActionSpec, c) -> ActionResult:
        # ASK_USER is handled by the orchestrator's confirmation/question gate;
        # reaching here means it was executed directly - surface the question.
        return ActionResult.ok_(f"question: {a.args['question']}")

    def _h_done(self, a: ActionSpec, c) -> ActionResult:
        return ActionResult.ok_(f"task outcome: {a.args['outcome']} - {a.args['summary']}")
