"""End-to-end: load extension/ into Chromium and drive a quiz page through it.

Skipped when the full Chromium build (the one that can load extensions) is not
installed. ``playwright install chromium`` provides it; the headless shell that
Playwright uses by default cannot load extensions.
"""

import asyncio
import functools
import http.server
import os
import socket
import tempfile
import threading
import unittest
from pathlib import Path

from browser.extension_backend import ExtensionBackend
from browser.extension_bridge import ExtensionBridge
from config import Config

REPO_ROOT = Path(__file__).resolve().parents[1]
EXTENSION_DIR = REPO_ROOT / "extension"
SKIP_ENV = "TRAINEE_SKIP_BROWSER_TESTS"

QUIZ_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>Module 1 quiz</title></head>
<body>
  <h1>Module 1</h1>
  <form id="quiz">
    <p class="question-text">Which control gates access to a managed browser?</p>
    <label for="a"><input type="radio" id="a" name="q" value="a">Firewall rules</label>
    <label for="b"><input type="radio" id="b" name="q" value="b">A managed browser policy</label>
    <label for="c"><input type="radio" id="c" name="q" value="c">A longer password</label>
    <button type="submit">Check Answer</button>
  </form>
  <script>
    document.getElementById('quiz').addEventListener('submit', (event) => {
      event.preventDefault();
      const picked = document.querySelector("input[name='q']:checked");
      document.body.dataset.submitted = picked ? picked.value : '';
    });
  </script>
</body></html>
"""

PLAYING_VIDEO_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>Module 3 video</title></head>
<body>
  <h1>Module 3</h1>
  <video id="preload" style="display:none"></video>
  <canvas id="src" width="64" height="64"></canvas>
  <video id="live" muted playsinline autoplay></video>
  <script>
    const canvas = document.getElementById('src');
    const ctx = canvas.getContext('2d');
    let hue = 0;
    setInterval(() => {
      hue = (hue + 20) % 360;
      ctx.fillStyle = `hsl(${hue},90%,50%)`;
      ctx.fillRect(0, 0, 64, 64);
    }, 50);
    const live = document.getElementById('live');
    live.srcObject = canvas.captureStream(10);
    live.play().catch(() => {});
  </script>
</body></html>
"""

SEARCH_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>Realize Your Potential: NVLearn</title></head>
<body>
  <header>
    <form role="search" action="/search">
      <input type="text" name="q" placeholder="Search this site">
      <button type="submit">Go</button>
    </form>
  </header>
  <h1>Realize Your Potential: NVLearn</h1>
  <p>Introduction to Export Control for Technology</p>
  <script>var _APP_PATH = '/'; var popupBlockCorpMsg = 'WARNING!';</script>
</body></html>
"""

NEXT_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>Module 2</title></head>
<body>
  <h1>Module 2</h1>
  <button class="btn-next">Continue</button>
  <script>
    document.querySelector('.btn-next').addEventListener('click', () => {
      document.body.dataset.advanced = 'yes';
    });
  </script>
</body></html>
"""


# The test browser's extension dials these ports in order, so the test must own
# the first one: otherwise it connects to whatever else is listening there (for
# example a real trainee session) and the bridge under test never sees it.
BRIDGE_PORT = 8917


def _can_own_bridge_port() -> bool:
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", BRIDGE_PORT))
        except OSError:
            return False
    return True


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D401 - silence request logging
        return


@unittest.skipIf(os.environ.get(SKIP_ENV) == "1", f"skipped by {SKIP_ENV}=1")
class ExtensionRoundTripTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        from playwright.async_api import async_playwright

        self.page_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.page_dir.name)
        (self.root / "quiz.html").write_text(QUIZ_PAGE, encoding="utf-8")
        (self.root / "next.html").write_text(NEXT_PAGE, encoding="utf-8")
        (self.root / "search.html").write_text(SEARCH_PAGE, encoding="utf-8")
        (self.root / "video.html").write_text(PLAYING_VIDEO_PAGE, encoding="utf-8")

        handler = functools.partial(_QuietHandler, directory=str(self.root))
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

        self.playwright = await async_playwright().start()
        self.profile = tempfile.TemporaryDirectory()
        try:
            self.context = await self.playwright.chromium.launch_persistent_context(
                self.profile.name,
                headless=True,
                channel="chromium",
                args=[
                    f"--disable-extensions-except={EXTENSION_DIR}",
                    f"--load-extension={EXTENSION_DIR}",
                ],
            )
        except Exception as error:  # noqa: BLE001 - missing full Chromium build
            await self.playwright.stop()
            self.server.shutdown()
            self.profile.cleanup()
            self.page_dir.cleanup()
            self.skipTest(f"a Chromium build that loads extensions is unavailable: {error}")

        self.page = self.context.pages[0] if self.context.pages else await self.context.new_page()
        await self.page.goto(f"{self.base_url}/quiz.html")

        if not _can_own_bridge_port():
            self.skipTest(
                f"port {BRIDGE_PORT} is in use, so the test extension would connect "
                "to that listener instead of this bridge"
            )
        self.bridge = ExtensionBridge(port=BRIDGE_PORT, request_timeout=20.0, connect_timeout=30.0)
        await self.bridge.start()
        self.backend = ExtensionBackend(
            Config(driver="extension", extension_connect_timeout=30.0),
            bridge=self.bridge,
        )
        await self.bridge.wait_for_extension(30.0)
        await self.backend.select_target(f"{self.base_url}/quiz.html")

    async def asyncTearDown(self) -> None:
        await self.backend.stop()
        await self.context.close()
        await self.playwright.stop()
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.profile.cleanup()
        self.page_dir.cleanup()

    async def test_detects_extracts_answers_and_submits(self) -> None:
        detection = await self.backend.detect_quiz()
        self.assertIsNotNone(detection)
        self.assertEqual(detection["questionType"], "multiple_choice")
        self.assertEqual(detection["selector"], "input[type='radio']")

        quiz = await self.backend.extract_quiz("multiple_choice")
        self.assertIn("managed browser", quiz["questionText"].lower())
        self.assertEqual(
            [option["label"] for option in quiz["options"]],
            ["Firewall rules", "A managed browser policy", "A longer password"],
        )

        await self.backend.click_option(quiz["options"][1])
        self.assertEqual(
            await self.page.evaluate("document.querySelector(\"input[name='q']:checked\").id"),
            "b",
        )

        self.assertTrue(await self.backend.submit())
        await asyncio.sleep(0.2)
        self.assertEqual(await self.page.evaluate("document.body.dataset.submitted"), "b")

    async def test_capture_returns_a_real_jpeg(self) -> None:
        # captureVisibleTab can need a moment after the tab is activated.
        jpeg = None
        for _ in range(10):
            jpeg = await self.backend.capture_jpeg(60)
            if jpeg:
                break
            await asyncio.sleep(0.2)

        self.assertIsNotNone(jpeg, "the extension returned no frame")
        self.assertGreater(len(jpeg), 1000)

    async def test_site_search_box_is_not_reported_as_a_quiz(self) -> None:
        # The content script must apply the same conservative rules as
        # quiz/detector.py: a page-wide search box is not a quiz.
        await self.page.goto(f"{self.base_url}/search.html")

        self.assertIsNone(await self.backend.detect_quiz())

    async def test_reports_the_video_that_is_actually_playing(self) -> None:
        # A hidden preload <video> must not mask the playing one, in this frame
        # or in any other frame of the tab.
        await self.page.goto(f"{self.base_url}/video.html")
        await asyncio.sleep(0.8)

        state = await self.backend.video_state()

        self.assertIsNotNone(state)
        self.assertFalse(state["paused"])
        self.assertGreaterEqual(state.get("videoCount") or 1, 2)

    async def test_advance_clicks_the_next_control(self) -> None:
        await self.page.goto(f"{self.base_url}/next.html")

        self.assertIsNone(await self.backend.detect_quiz())
        self.assertIsNone(await self.backend.video_state())
        self.assertTrue(await self.backend.advance())
        await asyncio.sleep(0.2)
        self.assertEqual(await self.page.evaluate("document.body.dataset.advanced"), "yes")


if __name__ == "__main__":
    unittest.main()
