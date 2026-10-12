"""Global hotkey backends for KDE Plasma / Wayland.

Wayland forbids global key grabbing by design, so Laya offers three honest
routes instead of pretending one size fits all:

1. CliTrigger      - ANY KDE custom shortcut (System Settings -> Shortcuts ->
                     Custom Shortcuts) runs `laya trigger toggle`. Works
                     everywhere, toggle semantics (KDE gives no key-release).
2. EvdevTrigger    - reads /dev/input/event* directly (user in `input` group);
                     the ONLY backend with true press/release -> hold mode.
                     Avoids binding shortcuts that KWin already owns.
3. KWinScriptTrigger - installs a tiny KWin script that registers a global
                     shortcut (default Meta+Alt+Space) and pokes Laya's
                     control socket through DBus when it fires. Requires the
                     optional dbus-next package and a session bus.

All backends funnel into ActivationMachine.press()/release() through the
daemon's trigger handler - one code path, one debounce, no duplicates.
`laya doctor` reports which backends are actually usable on the machine.
"""

from __future__ import annotations

import os
import subprocess
import threading
from pathlib import Path
from typing import Callable

from ..log import get_logger

log = get_logger("voice.hotkey")

KWIN_SCRIPT_DIR = Path.home() / ".local/share/kwin/scripts/laya-trigger"

KWIN_MAIN_JS = """// Laya voice trigger - installed by `laya install --kwin-script`
// Registering a global shortcut inside KWin is the only sanctioned way to
// receive key events globally on Wayland.
registerShortcut(
    "laya-trigger",
    "Laya: Push-to-talk",
    "Meta+Alt+Space",
    function () {
        callDBus("org.laya.Trigger", "/laya", "org.laya.Trigger", "Toggle");
    }
);
"""

KWIN_METADATA = """[Desktop Entry]
Name=Laya Trigger
Comment=Laya push-to-talk global shortcut (Meta+Alt+Space)
Type=Service
X-KDE-ServiceTypes=KWin/Script
X-KDE-PluginInfo-Author=Laya
X-KDE-PluginInfo-Name=laya-trigger
X-KDE-PluginInfo-Version=0.1.0
X-KDE-PluginInfo-License=MIT
X-KDE-PluginInfo-EnabledByDefault=false
"""


class TriggerBackend:
    name = "base"

    def available(self) -> bool:
        return False

    def start(self, on_press: Callable[[], None], on_release: Callable[[], None]) -> bool:
        return False

    def stop(self) -> None:
        pass


class CliTrigger(TriggerBackend):
    """No listener: the user binds `laya trigger ...` to a KDE shortcut.
    Always 'available' - it is documentation plus a stub that keeps wiring
    uniform; the actual events arrive via the control socket."""

    name = "cli"

    def available(self) -> bool:
        return True

    def start(self, on_press, on_release) -> bool:
        log.info("CLI trigger backend: bind a KDE custom shortcut to `laya trigger toggle`")
        return True


class EvdevTrigger(TriggerBackend):
    """Read key events from /dev/input/event* (needs `input` group membership).
    Supports true push-to-talk (hold mode)."""

    name = "evdev"

    def __init__(self, key_name: str = "KEY_LEFTMETA", modifier_name: str = "KEY_LEFTALT") -> None:
        # default: hold Meta+Alt (either key alone is used by other apps)
        self.key_name = key_name
        self.modifier_name = modifier_name
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._on_press: Callable[[], None] = lambda: None
        self._on_release: Callable[[], None] = lambda: None

    def available(self) -> bool:
        try:
            import evdev  # noqa: F401
        except ImportError:
            return False
        return any(Path("/dev/input").glob("event*")) and self._has_input_access()

    @staticmethod
    def _has_input_access() -> bool:
        try:
            with open("/dev/input/event0", "rb"):
                return True
        except OSError:
            return False

    def start(self, on_press, on_release) -> bool:
        if not self.available():
            return False
        self._on_press = on_press
        self._on_release = on_release
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="laya-evdev")
        self._thread.start()
        return True

    def _loop(self) -> None:
        import evdev

        watched = {self.key_name, self.modifier_name}
        devices = []
        for path in sorted(Path("/dev/input").glob("event*")):
            try:
                device = evdev.InputDevice(str(path))
                caps = device.capabilities().get(evdev.ecodes.EV_KEY, [])
                names = {evdev.ecodes.KEY[n] if isinstance(n, int) else n for n in caps}
                if watched & names or any(watched):
                    devices.append(device)
            except (OSError, PermissionError):
                continue
        if not devices:
            log.warning("evdev backend found no readable input devices")
            return
        held = set()
        while not self._stop.is_set():
            for device in devices:
                try:
                    for event in device.read():
                        if event.type != evdev.ecodes.EV_KEY:
                            continue
                        name = evdev.ecodes.KEY[event.code]
                        if name not in watched:
                            continue
                        if event.value == 1:  # press
                            held.add(name)
                            if held == watched:
                                self._on_press()
                        elif event.value == 0:  # release
                            if held == watched:
                                self._on_release()
                            held.discard(name)
                except BlockingIOError:
                    continue
                except OSError:
                    continue
            self._stop.wait(0.01)

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.0)


class KWinScriptTrigger(TriggerBackend):
    """Installs a KWin script that calls back into Laya via D-Bus when the
    configured global shortcut fires (toggle semantics). Requires dbus-next
    inside Laya so the daemon can own org.laya.Trigger."""

    name = "kwin-script"

    def available(self) -> bool:
        try:
            import dbus_next  # noqa: F401
        except ImportError:
            return False
        return bool(os.environ.get("DBUS_SESSION_BUS_ADDRESS")) or Path(
            os.environ.get("XDG_RUNTIME_DIR", "/run/user/0")
        ).joinpath("bus").exists()

    @staticmethod
    def install() -> tuple[bool, str]:
        KWIN_SCRIPT_DIR.joinpath("contents/code").mkdir(parents=True, exist_ok=True)
        main = KWIN_SCRIPT_DIR / "contents" / "code" / "main.js"
        meta = KWIN_SCRIPT_DIR / "metadata.desktop"
        main.write_text(KWIN_MAIN_JS, encoding="utf-8")
        meta.write_text(KWIN_METADATA, encoding="utf-8")
        # best-effort auto-load; otherwise the user enables it in System Settings
        try:
            subprocess.run(
                ["gdbus", "call", "--session", "--dest", "org.kde.KWin",
                 "--object-path", "/Scripting", "--method",
                 "org.kde.kwin.Scripting.loadScript", str(main), "laya-trigger"],
                capture_output=True, timeout=5,
            )
            subprocess.run(
                ["kwriteconfig6", "--file", "kwinrc", "--group", "Plugins",
                 "--key", "laya-triggerEnabled", "true"],
                capture_output=True, timeout=5,
            )
            subprocess.run(
                ["dbus-send", "--session", "--dest=org.kde.KWin",
                 "/KWin", "org.kde.KWin.reconfigure"],
                capture_output=True, timeout=5,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return True, (
                f"script written to {KWIN_SCRIPT_DIR}; enable it manually in "
                f"System Settings -> KWin Scripts (auto-load failed: {exc})"
            )
        return True, (
            f"installed {KWIN_SCRIPT_DIR}; shortcut Meta+Alt+Space "
            "(change it in System Settings -> Shortcuts). If org.laya.Trigger "
            "is not running, the callback does nothing."
        )

    def start(self, on_press, on_release) -> bool:
        # The DBus service that receives the Toggle call is owned by the
        # daemon (service/dbus_trigger.py); this backend only ensures the
        # script exists.
        if not self.available():
            return False
        if not KWIN_SCRIPT_DIR.exists():
            log.info("kwin script not installed yet; run `laya install --kwin-script`")
            return False
        return True


def build_backend(cfg):
    """Pick the configured backend ('auto' prefers evdev, then kwin, then cli)."""
    choice = cfg.activation.backend
    candidates = {
        "evdev": EvdevTrigger,
        "kwin-script": KWinScriptTrigger,
        "cli": CliTrigger,
    }
    if choice == "auto":
        for name in ("evdev", "kwin-script", "cli"):
            backend = candidates[name]()
            if backend.available():
                return backend
        return CliTrigger()
    return candidates.get(choice, CliTrigger)()
