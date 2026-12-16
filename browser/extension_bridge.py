"""Local WebSocket bridge to the trainee browser extension.

The extension's service worker is the only client. It connects to
``ws://127.0.0.1:<port>``, announces itself with an unsolicited ``ready``
event, and then answers request/reply pairs::

    {"id": 7, "method": "detect_quiz", "params": {}}
    {"id": 7, "ok": true, "result": {...}}

One extension at a time is honoured; a newly connected client replaces the
previous one so a reloaded browser or extension does not wedge the bridge.
"""

from __future__ import annotations

import asyncio
import errno
import json
import subprocess
from dataclasses import dataclass, field
from typing import Any

from websockets.asyncio.server import serve

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8917
DEFAULT_REQUEST_TIMEOUT = 20.0
DEFAULT_CONNECT_TIMEOUT = 300.0
PORT_IN_USE_HINT = (
    'another trainee session is probably still running. Finish it ("Finish run" in '
    "the extension popup, press Enter in its terminal, or create the stop file), or "
    "start this run on a different port with --extension-port."
)
MAX_MESSAGE_BYTES = 16 * 1024 * 1024  # base64 JPEG frames travel over this socket


class ExtensionUnavailable(RuntimeError):
    """No extension is connected to the bridge."""


class ExtensionError(RuntimeError):
    """The extension reported a failure, or did not answer in time."""


def port_holder(port: int) -> str | None:
    """Best-effort description of the process listening on ``port``."""
    try:
        result = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if len(lines) < 2:
        return None
    fields = lines[1].split()
    if len(fields) < 2:
        return None
    return f"{fields[0]}, pid {fields[1]}"


@dataclass
class ExtensionInfo:
    """What the extension reported about itself when it connected."""

    version: str = ""
    frames: list[dict[str, Any]] = field(default_factory=list)


class ExtensionBridge:
    """Asyncio WebSocket server that speaks the extension protocol."""

    def __init__(
        self,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        request_timeout: float = DEFAULT_REQUEST_TIMEOUT,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
    ):
        self.host = host
        self.port = port
        self.request_timeout = request_timeout
        self.connect_timeout = connect_timeout
        self.info = ExtensionInfo()
        self._server: Any = None
        self._socket: Any = None
        self._connected = asyncio.Event()
        self._pending: dict[int, asyncio.Future] = {}
        self._next_id = 0
        self._closed = False
        # Called with "stop" when the browser asks to finish the run.
        self.on_event = None

    # -- lifecycle -----------------------------------------------------------

    async def start(self) -> None:
        """Bind the bridge port and begin accepting extension connections."""
        self._closed = False
        try:
            self._server = await serve(
                self._handle_connection,
                self.host,
                self.port,
                max_size=MAX_MESSAGE_BYTES,
                ping_interval=20,
                ping_timeout=20,
            )
        except OSError as error:
            if error.errno != errno.EADDRINUSE:
                raise
            holder = port_holder(self.port)
            detail = f" ({holder})" if holder else ""
            raise ExtensionUnavailable(
                f"port {self.port} is already in use{detail}: {PORT_IN_USE_HINT}"
            ) from error
        print(f"[bridge] Listening for the browser extension on ws://{self.host}:{self.port}")

    async def stop(self) -> None:
        """Close the extension connection and unbind the port."""
        self._closed = True
        socket = self._socket
        self._socket = None
        self._connected.clear()
        self._fail_pending(ExtensionUnavailable("bridge stopped"))
        if socket is not None:
            try:
                await socket.close()
            except Exception:  # noqa: BLE001 - shutdown is best effort
                pass
        server = self._server
        self._server = None
        if server is not None:
            server.close()
            try:
                await server.wait_closed()
            except Exception:  # noqa: BLE001 - shutdown is best effort
                pass

    # -- client state --------------------------------------------------------

    @property
    def connected(self) -> bool:
        """True while an extension service worker is attached."""
        return self._socket is not None

    async def wait_for_extension(self, timeout: float | None = None) -> ExtensionInfo:
        """Block until an extension connects, then return what it announced."""
        wait_for = self.connect_timeout if timeout is None else timeout
        try:
            await asyncio.wait_for(self._connected.wait(), wait_for)
        except asyncio.TimeoutError as error:
            raise ExtensionUnavailable(
                "the browser extension did not connect within "
                f"{wait_for:.0f}s — load the extension in the managed browser"
            ) from error
        return self.info

    # -- request/response ----------------------------------------------------

    async def request(self, method: str, **params: Any) -> Any:
        """Send one request to the extension and return its ``result``."""
        socket = self._socket
        if socket is None:
            raise ExtensionUnavailable("the browser extension is not connected")

        self._next_id += 1
        request_id = self._next_id
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        payload = json.dumps({"id": request_id, "method": method, "params": params})
        try:
            await socket.send(payload)
            reply = await asyncio.wait_for(future, self.request_timeout)
        except asyncio.TimeoutError as error:
            raise ExtensionError(f"{method} timed out after {self.request_timeout:.0f}s") from error
        finally:
            self._pending.pop(request_id, None)
            if not future.done():
                future.cancel()

        if not reply.get("ok"):
            raise ExtensionError(reply.get("error") or f"{method} failed")
        return reply.get("result")

    # -- server internals ----------------------------------------------------

    async def _handle_connection(self, socket: Any) -> None:
        previous = self._socket
        self._socket = socket
        self.info = ExtensionInfo()
        if previous is not None:
            print("[bridge] A new extension connected — dropping the previous one.")
            try:
                await previous.close()
            except Exception:  # noqa: BLE001 - the old socket is already going away
                pass

        try:
            async for raw in socket:
                self._handle_message(raw)
        except Exception:  # noqa: BLE001 - connection errors close the session
            pass
        finally:
            if self._socket is socket:
                self._socket = None
                self._connected.clear()
                self._fail_pending(ExtensionUnavailable("the browser extension disconnected"))
                if not self._closed:
                    print("[bridge] Extension disconnected — waiting for it to reconnect.")

    def _handle_message(self, raw: Any) -> None:
        try:
            message = json.loads(raw)
        except (TypeError, ValueError):
            return
        if not isinstance(message, dict):
            return

        if message.get("event") == "stop":
            print("[bridge] The browser asked to finish this run.")
            if callable(self.on_event):
                self.on_event("stop")
            return

        if message.get("event") == "ready":
            self.info = ExtensionInfo(
                version=str(message.get("version") or ""),
                frames=list(message.get("frames") or []),
            )
            print(
                f"[bridge] Extension connected (version {self.info.version or 'unknown'}), "
                f"{len(self.info.frames)} frame(s) registered."
            )
            self._connected.set()
            return

        request_id = message.get("id")
        if not isinstance(request_id, int):
            return
        future = self._pending.pop(request_id, None)
        if future is None or future.done():
            return
        future.set_result(message)

    def _fail_pending(self, error: Exception) -> None:
        pending = list(self._pending.values())
        self._pending.clear()
        for future in pending:
            if not future.done():
                future.set_exception(error)
