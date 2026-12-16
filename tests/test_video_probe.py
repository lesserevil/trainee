"""Video probing must find the video that is actually playing.

LMS players ship hidden preload <video> elements and sometimes keep the real
player inside a shadow root, so "the first <video> in the document" reports a
paused video while the lesson plays — which made trainee click past the lesson.
"""

import asyncio
import unittest

from playwright.async_api import async_playwright

from browser.video_probe import get_video_state

PLAYING_BEHIND_A_PRELOAD = """<!doctype html><html><body>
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
</body></html>"""

SHADOW_ROOT_VIDEO = """<!doctype html><html><body>
  <div id="host"></div>
  <script>
    const root = document.getElementById('host').attachShadow({ mode: 'open' });
    root.innerHTML = '<video id="inner" muted playsinline></video>';
  </script>
</body></html>"""

NO_VIDEO = """<!doctype html><html><body><h1>Slides only</h1></body></html>"""


class VideoProbeTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.playwright = await async_playwright().start()
        try:
            self.browser = await self.playwright.chromium.launch(headless=True)
        except Exception as error:  # noqa: BLE001 - chromium not installed
            await self.playwright.stop()
            self.skipTest(f"a Chromium build is unavailable: {error}")
        self.page = await self.browser.new_page()

    async def asyncTearDown(self) -> None:
        await self.browser.close()
        await self.playwright.stop()

    async def test_prefers_the_playing_video_over_a_hidden_preload(self) -> None:
        await self.page.set_content(PLAYING_BEHIND_A_PRELOAD)
        await asyncio.sleep(0.8)

        state = await get_video_state(self.page)

        self.assertIsNotNone(state)
        self.assertFalse(state["paused"])
        self.assertEqual(state["videoCount"], 2)
        self.assertTrue(state["hasSrc"])

    async def test_finds_a_video_inside_an_open_shadow_root(self) -> None:
        await self.page.set_content(SHADOW_ROOT_VIDEO)

        state = await get_video_state(self.page)

        self.assertIsNotNone(state)
        self.assertEqual(state["videoCount"], 1)

    async def test_returns_none_without_a_video(self) -> None:
        await self.page.set_content(NO_VIDEO)

        self.assertIsNone(await get_video_state(self.page))


if __name__ == "__main__":
    unittest.main()
