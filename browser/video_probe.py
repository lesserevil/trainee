"""JavaScript injection helpers to inspect video element state."""

import asyncio

from playwright.async_api import Page

# JS that finds video elements across the document and any open shadow roots,
# then reports the most interesting one: a playing video beats a paused one, and
# a longer duration beats a shorter one. LMS players often ship hidden preload
# <video> elements, so "the first video in the DOM" is the wrong answer.
_VIDEO_STATE_JS = """
() => {
    function collectVideos(root, found) {
        if (!root || typeof root.querySelectorAll !== 'function') return found;
        for (const video of root.querySelectorAll('video')) found.push(video);
        for (const element of root.querySelectorAll('*')) {
            if (element.shadowRoot) collectVideos(element.shadowRoot, found);
        }
        return found;
    }

    const videos = collectVideos(document, []);
    if (videos.length === 0) return null;

    function describe(video) {
        return {
            currentTime: video.currentTime,
            duration: video.duration || 0,
            paused: video.paused,
            ended: video.ended,
            readyState: video.readyState,
            hasSrc: !!(video.src || video.srcObject || video.querySelector('source')),
        };
    }

    const ranked = videos.map(describe).sort((left, right) => {
        // Playing first, then a real duration, then the furthest through.
        if (left.paused !== right.paused) return left.paused ? 1 : -1;
        if (left.ended !== right.ended) return left.ended ? 1 : -1;
        if (right.duration !== left.duration) return right.duration - left.duration;
        return right.currentTime - left.currentTime;
    });

    const best = ranked[0];
    best.videoCount = videos.length;
    return best;
}
"""


async def get_video_state(page: Page) -> dict | None:
    """Return the most relevant video element state, or None if no video is present."""
    try:
        return await page.evaluate(_VIDEO_STATE_JS)
    except Exception:
        return None


async def wait_for_video_end(page: Page, poll_interval: float = 3.0) -> None:
    """Block until the primary video has ended, or return immediately if no video."""
    while True:
        state = await get_video_state(page)
        if state is None:
            return  # No video on this page
        if state["ended"]:
            return
        if state["duration"] > 0 and state["currentTime"] >= state["duration"] - 1.0:
            return
        await asyncio.sleep(poll_interval)
