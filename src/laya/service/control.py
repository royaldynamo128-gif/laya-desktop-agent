"""Control plane: a 0600 AF_UNIX socket speaking one JSON object per line.

Commands (all unauthenticated local access is impossible: the socket is
created with user-only permissions in the user's runtime dir):
  {"cmd":"status"}                              -> daemon status + active task
  {"cmd":"stop"}                                -> graceful daemon shutdown
  {"cmd":"trigger","phase":"press|release|toggle|cancel"}
  {"cmd":"say","text":"open kate"}              -> submit a text command
  {"cmd":"confirm","decision":"yes|no"}         -> answer a pending confirmation
  {"cmd":"health"}                              -> lightweight liveness check

Used by the `laya` CLI (status/stop/trigger/confirm/say), by KDE custom
shortcuts (`laya trigger toggle`) and by the KWin script trigger.
"""

from __future__ import annotations

import json
import os
import socket
import threading
from pathlib import Path

from ..log import get_logger

log = get_logger("service.control")

MAX_LINE = 64 * 1024


class ControlServer:
    def __init__(self, socket_path: Path, handler) -> None:
        self.socket_path = socket_path
        self._handler = handler  # callable(dict) -> dict
        self._server: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    # ------------------------------------------------------------------ server
    def start(self) -> bool:
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        if self.socket_path.exists():
            try:
                self.socket_path.unlink()
            except OSError:
                pass
        self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server.bind(str(self.socket_path))
        os.chmod(self.socket_path, 0o600)  # user-only: local privilege boundary
        self._server.listen(8)
        self._server.settimeout(0.5)
        self._thread = threading.Thread(target=self._loop, daemon=True, name="laya-control")
        self._thread.start()
        log.info("control socket listening at %s", self.socket_path)
        return True

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(30)
            with conn:
                data = conn.recv(MAX_LINE)
                if not data:
                    return
                try:
                    request = json.loads(data.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    conn.sendall(json.dumps({"ok": False, "error": "invalid JSON"}).encode() + b"\n")
                    return
                try:
                    response = self._handler(request) or {}
                    response.setdefault("ok", True)
                except Exception as exc:  # handler bugs must not kill the server
                    log.exception("control handler error")
                    response = {"ok": False, "error": str(exc)}
                conn.sendall(json.dumps(response).encode("utf-8") + b"\n")
        except (OSError, socket.timeout):
            pass

    def stop(self) -> None:
        self._stop.set()
        if self._server:
            try:
                self._server.close()
            except OSError:
                pass
        try:
            self.socket_path.unlink(missing_ok=True)
        except OSError:
            pass

    # ------------------------------------------------------------------ client
    @staticmethod
    def call(socket_path: Path, request: dict, timeout_s: float = 90.0) -> dict:
        """One-shot client used by the CLI."""
        if not socket_path.exists():
            raise ConnectionError(f"Laya is not running (no socket at {socket_path})")
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(timeout_s)
        try:
            client.connect(str(socket_path))
            client.sendall(json.dumps(request).encode("utf-8") + b"\n")
            chunks = []
            while True:
                chunk = client.recv(MAX_LINE)
                if not chunk:
                    break
                chunks.append(chunk)
                if b"\n" in chunk:
                    break
            raw = b"".join(chunks).decode("utf-8", "replace").strip()
            return json.loads(raw) if raw else {"ok": False, "error": "empty response"}
        finally:
            client.close()
