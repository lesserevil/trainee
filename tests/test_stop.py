import asyncio
import tempfile
import unittest
from pathlib import Path

from content.stop import DEFAULT_STOP_FILE, StopSignal


class StopSignalTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.stop_file = Path(self.temp_dir.name) / "stop"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    async def test_not_requested_initially(self) -> None:
        signal = StopSignal(self.stop_file)

        self.assertFalse(signal.requested)
        self.assertFalse(await signal.wait(0.01))

    async def test_request_is_one_way_and_records_the_reason(self) -> None:
        signal = StopSignal(self.stop_file)

        signal.request("finished from the browser")
        signal.request("something else")

        self.assertTrue(signal.requested)
        self.assertEqual(signal.reason, "finished from the browser")
        self.assertTrue(await signal.wait(0.01))

    async def test_wait_returns_when_requested_mid_sleep(self) -> None:
        signal = StopSignal(self.stop_file)
        asyncio.get_running_loop().call_later(0.05, signal.request, "terminal")

        started = asyncio.get_running_loop().time()
        stopped = await signal.wait(5.0)

        self.assertTrue(stopped)
        self.assertLess(asyncio.get_running_loop().time() - started, 1.0)
        self.assertEqual(signal.reason, "terminal")

    async def test_stop_file_finishes_the_run(self) -> None:
        signal = StopSignal(self.stop_file)
        self.stop_file.write_text("", encoding="utf-8")

        self.assertTrue(await signal.wait(0.01))
        self.assertIn(str(self.stop_file), signal.reason)

    async def test_cleanup_removes_the_stop_file(self) -> None:
        signal = StopSignal(self.stop_file)
        self.stop_file.write_text("", encoding="utf-8")

        signal.cleanup()

        self.assertFalse(self.stop_file.exists())

    async def test_cleanup_is_safe_without_a_file(self) -> None:
        StopSignal(self.stop_file).cleanup()

    async def test_no_stop_file_configured(self) -> None:
        signal = StopSignal(None)

        self.assertFalse(await signal.wait(0.01))
        signal.cleanup()

    def test_default_stop_file_name(self) -> None:
        self.assertEqual(StopSignal().stop_file, Path(DEFAULT_STOP_FILE))

    async def test_stdin_watcher_is_skipped_without_a_tty(self) -> None:
        signal = StopSignal(self.stop_file)

        # Under unittest stdin is not a tty, so no thread should start.
        self.assertIsNone(signal.watch_stdin(asyncio.get_running_loop()))


if __name__ == "__main__":
    unittest.main()
