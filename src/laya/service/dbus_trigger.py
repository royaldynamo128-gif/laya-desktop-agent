"""D-Bus trigger service for the KWin script backend.

When dbus-next is installed, the daemon exports org.laya.Trigger with a
single Toggle() method - this is what the installed KWin script calls when
the global shortcut fires. Purely optional: without a session bus the CLI
and evdev backends still work identically."""

from __future__ import annotations

import threading

from ..log import get_logger

log = get_logger("service.dbus_trigger")


class DBusTriggerService:
    def __init__(self, on_toggle) -> None:
        self.on_toggle = on_toggle
        self._thread: threading.Thread | None = None
        self._loop = None

    def available(self) -> bool:
        try:
            import dbus_next  # noqa: F401
        except ImportError:
            return False
        import os
        from pathlib import Path

        return bool(os.environ.get("DBUS_SESSION_BUS_ADDRESS")) or (
            Path(os.environ.get("XDG_RUNTIME_DIR", "/run/user/0")).joinpath("bus").exists()
        )

    def start(self) -> bool:
        if not self.available():
            log.debug("dbus trigger unavailable (no dbus-next or no session bus)")
            return False
        self._thread = threading.Thread(target=self._run, daemon=True, name="laya-dbus")
        self._thread.start()
        return True

    def _run(self) -> None:
        import asyncio

        import dbus_next
        from dbus_next.aio import MessageBus
        from dbus_next.service import ServiceInterface, method

        class TriggerInterface(ServiceInterface):
            def __init__(self, callback) -> None:
                super().__init__("org.laya.Trigger")
                self._callback = callback

            @method()
            def Toggle(self):  # noqa: N802 (D-Bus naming)
                log.debug("trigger received over D-Bus")
                try:
                    self._callback()
                except Exception:
                    log.exception("toggle callback failed")

        async def serve() -> None:
            bus = await MessageBus().connect()
            bus.export("/laya", TriggerInterface(self.on_toggle))
            await bus.request_name("org.laya.Trigger")
            log.info("D-Bus trigger service ready: org.laya.Trigger")
            await asyncio.get_running_loop().create_future()

        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(serve())
        except Exception as exc:
            log.debug("dbus trigger service stopped: %s", exc)

    def stop(self) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._loop.stop)
