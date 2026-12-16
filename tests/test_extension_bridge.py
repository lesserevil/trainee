import asyncio
import json
import unittest

from websockets.asyncio.client import connect

from browser.extension_bridge import (
    ExtensionBridge,
    ExtensionError,
    ExtensionUnavailable,
    port_holder,
)


def _free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class ExtensionBridgeTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.port = _free_port()
        self.bridge = ExtensionBridge(port=self.port, request_timeout=2.0, connect_timeout=2.0)
        await self.bridge.start()
        self.client = None
        self.client_task = None

    async def asyncTearDown(self) -> None:
        if self.client is not None:
            await self.client.close()
        if self.client_task is not None:
            await asyncio.gather(self.client_task, return_exceptions=True)
        await self.bridge.stop()

    async def _connect(self, responder=None) -> None:
        """Attach a fake extension service worker to the bridge."""

        async def handler(socket):
            try:
                async for raw in socket:
                    message = json.loads(raw)
                    if responder is None:
                        continue
                    reply = responder(message)
                    await socket.send(json.dumps(reply))
            except Exception:  # noqa: BLE001 - closing socket ends the fake worker
                pass

        self.client = await connect(f"ws://127.0.0.1:{self.port}")
        await self.client.send(
            json.dumps(
                {
                    "event": "ready",
                    "version": "0.1.0",
                    "frames": [{"frameKey": "abc", "tabId": 4, "top": True}],
                }
            )
        )
        self.client_task = asyncio.create_task(handler(self.client))
        await self.bridge.wait_for_extension(2.0)

    async def test_reports_ready_metadata(self) -> None:
        await self._connect()
        self.assertTrue(self.bridge.connected)
        self.assertEqual(self.bridge.info.version, "0.1.0")
        self.assertEqual(self.bridge.info.frames[0]["frameKey"], "abc")

    async def test_stop_event_invokes_the_callback(self) -> None:
        await self._connect()
        events: list[str] = []
        self.bridge.on_event = events.append

        await self.client.send(json.dumps({"event": "stop"}))
        for _ in range(100):
            if events:
                break
            await asyncio.sleep(0.01)

        self.assertEqual(events, ["stop"])

    async def test_request_returns_result(self) -> None:
        await self._connect(
            responder=lambda message: {"id": message["id"], "ok": True, "result": {"pong": True}}
        )
        self.assertEqual(await self.bridge.request("ping"), {"pong": True})

    async def test_request_surfaces_extension_errors(self) -> None:
        await self._connect(
            responder=lambda message: {
                "id": message["id"],
                "ok": False,
                "error": "no target tab",
            }
        )
        with self.assertRaises(ExtensionError) as caught:
            await self.bridge.request("capture")
        self.assertIn("no target tab", str(caught.exception))

    async def test_request_times_out_when_extension_is_silent(self) -> None:
        await self._connect()
        with self.assertRaises(ExtensionError):
            await self.bridge.request("ping")

    async def test_request_without_extension_raises_unavailable(self) -> None:
        with self.assertRaises(ExtensionUnavailable):
            await self.bridge.request("ping")

    async def test_wait_for_extension_times_out(self) -> None:
        with self.assertRaises(ExtensionUnavailable):
            await self.bridge.wait_for_extension(0.1)

    async def test_reconnecting_extension_replaces_the_previous_one(self) -> None:
        await self._connect(
            responder=lambda message: {"id": message["id"], "ok": True, "result": 1}
        )
        first = self.client
        second = await connect(f"ws://127.0.0.1:{self.port}")
        await second.send(json.dumps({"event": "ready", "version": "0.2.0", "frames": []}))
        for _ in range(100):
            if self.bridge.info.version == "0.2.0":
                break
            await asyncio.sleep(0.01)
        self.assertEqual(self.bridge.info.version, "0.2.0")
        self.assertEqual(self.bridge.info.frames, [])
        await second.close()
        await first.close()
        self.client = None


class PortConflictTest(unittest.IsolatedAsyncioTestCase):
    async def test_busy_port_is_reported_with_guidance(self) -> None:
        import socket

        port = _free_port()
        blocker = socket.socket()
        blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        blocker.bind(("127.0.0.1", port))
        blocker.listen(1)
        bridge = ExtensionBridge(port=port)
        try:
            with self.assertRaises(ExtensionUnavailable) as caught:
                await bridge.start()
        finally:
            blocker.close()
            await bridge.stop()

        message = str(caught.exception)
        self.assertIn(str(port), message)
        self.assertIn("--extension-port", message)
        self.assertIn("already in use", message)

    async def test_port_holder_returns_none_for_a_free_port(self) -> None:
        self.assertIsNone(port_holder(_free_port()))


class ExtensionBridgeServerTest(unittest.IsolatedAsyncioTestCase):
    async def test_start_and_stop_bind_and_release_the_port(self) -> None:
        port = _free_port()
        bridge = ExtensionBridge(port=port)
        await bridge.start()
        self.assertFalse(bridge.connected)
        await bridge.stop()
        # The port must be reusable immediately after stop().
        bridge_again = ExtensionBridge(port=port)
        await bridge_again.start()
        await bridge_again.stop()


if __name__ == "__main__":
    unittest.main()
