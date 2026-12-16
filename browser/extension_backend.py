"""Managed-browser implementation of :class:`browser.backend.PageBackend`.

Used when policy forbids launching a browser trainee controls: the approved
browser is already running, the ``trainee bridge`` extension is installed in it,
and every page question travels over a local WebSocket.
"""

from __future__ import annotations

from urllib.parse import urlparse

from browser.extension_bridge import (
    ExtensionBridge,
    ExtensionError,
    ExtensionInfo,
    ExtensionUnavailable,
)
from config import Config

_EXTENSION_INSTRUCTIONS = """
{bars}
  Extension driver: trainee will not launch a browser.

  1. Open the browser you use for training (the one that does not
     accept developer command-line options).
  2. Load this directory as an unpacked extension if it is not installed yet:
       {extension_dir}
  3. Open the course in a tab and leave it in front when you are ready.

  Waiting for the extension to connect on ws://{host}:{port} ...
{bars}
"""


class ExtensionBackend:
    """Drive an already-running browser through the trainee bridge extension."""

    def __init__(
        self,
        config: Config,
        bridge: ExtensionBridge | None = None,
        on_stop=None,
    ):
        self.config = config
        self.on_stop = on_stop
        self.bridge = bridge or ExtensionBridge(
            host=config.extension_host,
            port=config.extension_port,
            request_timeout=config.extension_request_timeout,
            connect_timeout=config.extension_connect_timeout,
        )
        self.info: ExtensionInfo | None = None
        self._frame_key: str | None = None
        self._tab_id: int | None = None

    # -- lifecycle -----------------------------------------------------------

    async def start(self, url: str) -> None:
        # Bind first: a port conflict should fail before printing setup steps.
        self.bridge.on_event = self._handle_event
        await self.bridge.start()
        print(
            _EXTENSION_INSTRUCTIONS.format(
                bars="=" * 60,
                extension_dir=self.config.extension_dir,
                host=self.config.extension_host,
                port=self.config.extension_port,
            )
        )
        self.info = await self.bridge.wait_for_extension(self.config.extension_connect_timeout)
        await self.select_target(url)

    async def stop(self) -> None:
        await self.bridge.stop()

    def _handle_event(self, event: str) -> None:
        if event == "stop" and callable(self.on_stop):
            self.on_stop("finished from the browser")

    async def bring_to_front(self) -> None:
        """The managed browser owns its own window ordering."""
        return None

    async def select_target(self, url: str) -> None:
        """Point the extension at the tab whose URL matches the course URL."""
        try:
            listing = await self.bridge.request("tabs")
        except (ExtensionError, ExtensionUnavailable) as error:
            print(f"[extension] Could not list browser tabs: {error}")
            return

        frames = listing.get("frames") or []
        tabs = listing.get("tabs") or []
        wanted_host = urlparse(url).netloc

        # A frame can outlive its tab (closed window, or an extension that
        # reconnected after a browser restart); only trust live tabs.
        live_tabs = {tab.get("tabId") for tab in tabs if tab.get("tabId") is not None}
        if live_tabs:
            frames = [frame for frame in frames if frame.get("tabId") in live_tabs]

        # The live tab list is authoritative: a registered frame can outlive its
        # tab, so frames are only a fallback. The worker injects the content
        # script on demand, so an open tab without a frame is fine.
        candidates: list[dict] = [
            {"tabId": tab["tabId"], "url": tab.get("url", "")} for tab in tabs
        ]
        for frame in sorted(frames, key=lambda item: not item.get("top")):
            if frame.get("tabId") is not None:
                candidate = {"tabId": frame["tabId"], "url": frame.get("url", "")}
                if candidate not in candidates:
                    candidates.append(candidate)

        match = None
        if wanted_host:
            match = next(
                (item for item in candidates if wanted_host in (item["url"] or "")),
                None,
            )
            if match is None and candidates:
                print("[extension] No tab matched the course URL — using the active tab.")
        if match is None:
            active = next((tab for tab in tabs if tab.get("active")), None)
            match = active or (candidates[0] if candidates else None)
        if match is None:
            print("[extension] No browser tab is available to watch.")
            return

        self._tab_id = match["tabId"]
        try:
            result = await self.bridge.request("set_target", tabId=self._tab_id)
        except (ExtensionError, ExtensionUnavailable) as error:
            print(f"[extension] Could not select target tab: {error}")
            return
        frame_count = result.get("frames") if isinstance(result, dict) else None
        print(
            f"[extension] Watching tab {self._tab_id}: {match['url']}"
            + (f" ({frame_count} frame(s))" if frame_count is not None else "")
        )

    # -- observation ---------------------------------------------------------

    async def capture_jpeg(self, quality: int = 75) -> str | None:
        try:
            result = await self.bridge.request("capture", quality=quality)
        except (ExtensionError, ExtensionUnavailable) as error:
            print(f"[extension] Screenshot failed: {error}")
            return None
        jpeg = result.get("jpeg") if isinstance(result, dict) else None
        return jpeg or None

    async def detect_quiz(self) -> dict | None:
        try:
            result = await self.bridge.request("detect_quiz")
        except (ExtensionError, ExtensionUnavailable) as error:
            print(f"[extension] Quiz detection failed: {error}")
            return None
        if not result:
            return None
        self._frame_key = result.get("frameKey")
        return result

    async def extract_quiz(self, question_type: str = "multiple_choice") -> dict:
        if self._frame_key is None:
            return {
                "questionText": "",
                "options": [],
                "error": "no quiz frame detected",
            }
        try:
            result = await self.bridge.request(
                "extract_quiz",
                frameKey=self._frame_key,
                questionType=question_type,
            )
        except (ExtensionError, ExtensionUnavailable) as error:
            return {"questionText": "", "options": [], "error": str(error)}
        if not isinstance(result, dict):
            return {"questionText": "", "options": [], "error": "malformed result"}
        result.setdefault("questionType", question_type)
        return result

    async def video_state(self) -> dict | None:
        try:
            result = await self.bridge.request("video_state")
        except (ExtensionError, ExtensionUnavailable) as error:
            print(f"[extension] Video probe failed: {error}")
            return None
        return result if isinstance(result, dict) else None

    async def advance(self) -> bool:
        try:
            result = await self.bridge.request("advance")
        except (ExtensionError, ExtensionUnavailable) as error:
            print(f"[extension] Navigation failed: {error}")
            return False
        if not isinstance(result, dict):
            return False
        if result.get("clicked"):
            print(f"[navigator] Clicked next button: {result.get('selector')}")
            return True
        return False

    # -- quiz interaction ----------------------------------------------------

    async def click_option(self, option: dict) -> None:
        if self._frame_key is None:
            print("[solver] Warning: no quiz frame to click in.")
            return
        try:
            result = await self.bridge.request(
                "click_option", frameKey=self._frame_key, option=option
            )
        except (ExtensionError, ExtensionUnavailable) as error:
            print(f"[solver] Warning: could not click option '{option.get('label')}': {error}")
            return
        if isinstance(result, dict) and result.get("ok") is False:
            print(
                "[solver] Warning: could not click option "
                f"'{option.get('label')}': {result.get('error')}"
            )

    async def type_answer(self, option: dict, text: str) -> None:
        if self._frame_key is None:
            print("[solver] Warning: no quiz frame to type in.")
            return
        try:
            result = await self.bridge.request(
                "type_answer", frameKey=self._frame_key, option=option, text=text
            )
        except (ExtensionError, ExtensionUnavailable) as error:
            print(f"[solver] Warning: could not fill text field: {error}")
            return
        if isinstance(result, dict) and result.get("ok") is False:
            print(f"[solver] Warning: could not fill text field: {result.get('error')}")

    async def submit(self) -> bool:
        if self._frame_key is None:
            return False
        try:
            result = await self.bridge.request("submit", frameKey=self._frame_key)
        except (ExtensionError, ExtensionUnavailable) as error:
            print(f"[solver] Warning: could not submit quiz: {error}")
            return False
        if isinstance(result, dict) and result.get("clicked"):
            print(f"[solver] Submitted via: {result.get('selector')}")
            return True
        print("[solver] No submit button found — quiz may auto-advance.")
        return False
