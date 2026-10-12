"""Runtime capability probing.

Nothing in Laya is assumed to work because a file exists or a package is
importable. Every integration is probed live: binaries are executed, sockets
are checked, and the result is a Capability record with a reason. `laya doctor`
prints this matrix; tests use it to skip themselves honestly; the docs tell
the user which probes map to which on-device verification step.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .log import get_logger

log = get_logger("platform")

__all__ = ["Capability", "probe_all", "probe_binary", "session_type"]


@dataclass
class Capability:
    name: str
    available: bool
    reason: str
    details: dict = field(default_factory=dict)

    def line(self) -> str:
        mark = "ok  " if self.available else "MISS"
        return f"[{mark}] {self.name:22s} {self.reason}"


def session_type() -> str:
    return os.environ.get("XDG_SESSION_TYPE", "")


def _session_bus_address() -> bool:
    return bool(os.environ.get("DBUS_SESSION_BUS_ADDRESS")) or Path(
        os.environ.get("XDG_RUNTIME_DIR", "/run/user/0")
    ).joinpath("bus").exists()


def probe_binary(name: str, version_args: tuple[str, ...] = ("--version",)) -> Capability:
    path = shutil.which(name)
    if not path:
        return Capability(name, False, f"binary '{name}' not found in PATH")
    version = ""
    try:
        out = subprocess.run(
            [path, *version_args], capture_output=True, text=True, timeout=10
        )
        version = (out.stdout or out.stderr).strip().splitlines()[0][:80] if (out.stdout or out.stderr) else ""
    except (OSError, subprocess.SubprocessError) as exc:
        return Capability(name, True, f"present at {path} (version probe failed: {exc})", {"path": path})
    return Capability(name, True, f"present ({version})" if version else f"present at {path}", {"path": path})


def probe_import(module_name: str, pip_name: str | None = None) -> Capability:
    try:
        found = importlib.util.find_spec(module_name) is not None
    except (ImportError, ValueError):
        found = False
    pip = pip_name or module_name
    if found:
        return Capability(module_name, True, "python module importable")
    return Capability(module_name, False, f"python module missing (pip install {pip})")


def probe_all() -> dict[str, Capability]:
    """Probe every integration Laya can use. Read-only; safe to run anywhere."""
    caps: dict[str, Capability] = {}

    caps["session"] = Capability(
        "session",
        bool(session_type()),
        f"XDG_SESSION_TYPE={session_type() or 'unset'}"
        + (" (headless environment)" if not session_type() else ""),
        {"session_type": session_type()},
    )
    caps["session_bus"] = Capability(
        "session_bus",
        _session_bus_address(),
        "D-Bus session bus address found" if _session_bus_address() else "no D-Bus session bus",
    )

    # --- accessibility -----------------------------------------------------
    # NOTE: importing pyatspi without an accessibility bus can block, so the
    # probe runs the import in a short-lived subprocess with a timeout.
    script = "import pyatspi; print('ok')"
    try:
        r = subprocess.run(
            ["python3", "-c", script], capture_output=True, text=True, timeout=12
        )
        caps["atspi"] = Capability(
            "atspi",
            r.returncode == 0 and "ok" in r.stdout,
            "pyatspi importable"
            if r.returncode == 0
            else f"pyatspi import failed: {(r.stderr or r.stdout).strip()[:120]}",
        )
    except subprocess.TimeoutExpired:
        caps["atspi"] = Capability("atspi", False, "pyatspi import timed out (no accessibility bus?)")
    except OSError as exc:
        caps["atspi"] = Capability("atspi", False, f"probe failed: {exc}")

    # --- desktop tools -----------------------------------------------------
    for tool in ("gdbus", "gio", "ydotool", "wtype", "xdotool", "pactl",
                 "playerctl", "brightnessctl", "tesseract", "espeak-ng",
                 "gtk-launch", "spectacle", "grim"):
        caps[tool] = probe_binary(tool)

    if caps["ydotool"].available:
        socket = os.environ.get("YDOTOOL_SOCKET")
        if not socket:
            user_sock = Path(f"/run/user/{os.getuid()}/.ydotool_socket")
            socket = str(user_sock) if user_sock.exists() else "/run/ydotool-socket"
        caps["ydotool_socket"] = Capability(
            "ydotool_socket",
            Path(socket).exists(),
            f"ydotoold socket at {socket}"
            + ("" if Path(socket).exists() else " - start the ydotoold systemd service"),
            {"socket": socket},
        )

    # --- python integrations ------------------------------------------------
    caps["sounddevice"] = probe_import("sounddevice", "sounddevice")
    caps["webrtcvad"] = probe_import("webrtcvad", "webrtcvad-wheels")
    caps["faster_whisper"] = probe_import("faster_whisper", "faster-whisper")
    caps["playwright"] = probe_import("playwright", "playwright")
    caps["pytesseract"] = probe_import("pytesseract", "pytesseract")
    caps["dbus_next"] = probe_import("dbus_next", "dbus-next")
    caps["evdev"] = probe_import("evdev", "evdev")

    if caps["sounddevice"].available:
        try:
            import sounddevice  # noqa: WPS433

            inputs = [d["name"] for d in sounddevice.query_devices() if d.get("max_input_channels", 0) > 0]
            caps["microphone"] = Capability(
                "microphone",
                bool(inputs),
                f"{len(inputs)} input device(s)" if inputs else "no input devices found",
                {"devices": inputs[:10]},
            )
        except Exception as exc:  # PortAudio errors, no server, etc.
            caps["microphone"] = Capability("microphone", False, f"audio query failed: {exc}")
    else:
        caps["microphone"] = Capability("microphone", False, "sounddevice not installed")

    if caps["playwright"].available:
        browsers_dir = Path.home() / ".cache" / "ms-playwright"
        browsers = sorted(p.name for p in browsers_dir.glob("*")) if browsers_dir.is_dir() else []
        caps["playwright_browsers"] = Capability(
            "playwright_browsers",
            bool(browsers),
            f"installed: {', '.join(browsers[:5])}" if browsers else "no browsers - run: playwright install chromium",
        )

    # --- config sanity -------------------------------------------------------
    api_key = os.environ.get("LAYA_API_KEY", "")
    caps["decision_provider_key"] = Capability(
        "decision_provider_key",
        bool(api_key),
        "LAYA_API_KEY set" if api_key else "LAYA_API_KEY not set (only needed for remote providers; local endpoints like Ollama need no key)",
    )

    log.debug("probed %d capabilities", len(caps))
    return caps


def capabilities_table(caps: dict[str, Capability] | None = None) -> str:
    caps = caps or probe_all()
    return "\n".join(cap.line() for cap in caps.values())
