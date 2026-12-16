"""Playwright/CDP implementation of :class:`browser.backend.PageBackend`."""

from __future__ import annotations

from playwright.async_api import Frame

from browser.controller import BrowserController
from browser.navigator import try_advance_page
from browser.screenshot import capture_base64_jpeg
from browser.video_probe import get_video_state
from config import Config
from quiz.detector import detect_quiz
from quiz.extractor import extract_quiz


SUBMIT_SELECTORS = [
    "button[type='submit']",
    "input[type='submit']",
    "button:has-text('Submit')",
    "button:has-text('Check')",
    "button:has-text('Check Answer')",
    "button:has-text('Confirm')",
    ".submit-button",
    ".h5p-check-button",
    "button:has-text('Next')",
    ".btn-submit",
    "[data-action='submit']",
]


class PlaywrightBackend:
    """Drive a browser that trainee launches and controls over CDP."""

    def __init__(self, config: Config):
        self.config = config
        self.controller = BrowserController(config)
        self._quiz_frame: Frame | None = None

    # -- lifecycle -----------------------------------------------------------

    async def start(self, url: str) -> None:
        await self.controller.start(url)

    async def stop(self) -> None:
        await self.controller.stop()

    async def bring_to_front(self) -> None:
        page = self.controller.page
        if page is not None:
            await page.bring_to_front()

    async def select_target(self, url: str) -> None:
        """Not needed: the launched browser is the only target."""
        return None

    # -- observation ---------------------------------------------------------

    async def capture_jpeg(self, quality: int = 75) -> str | None:
        page = self.controller.page
        if page is None:
            return None
        return await capture_base64_jpeg(page, quality)

    async def detect_quiz(self) -> dict | None:
        page = self.controller.page
        if page is None:
            return None
        result = await detect_quiz(page)
        if result:
            self._quiz_frame = result.get("frame")
        return result

    async def extract_quiz(self, question_type: str = "multiple_choice") -> dict:
        if self._quiz_frame is None:
            return {
                "questionText": "",
                "options": [],
                "error": "no quiz frame detected",
            }
        return await extract_quiz(self._quiz_frame, question_type)

    async def video_state(self) -> dict | None:
        page = self.controller.page
        if page is None:
            return None
        return await get_video_state(page)

    async def advance(self) -> bool:
        page = self.controller.page
        if page is None:
            return False
        return await try_advance_page(page)

    # -- quiz interaction ----------------------------------------------------

    async def click_option(self, option: dict) -> None:
        frame = self._require_frame()
        element_type = option.get("elementType", "input")
        input_type = option.get("inputType", "radio")
        option_id = option.get("id", "")
        label_text = (option.get("label") or "").strip()

        try:
            if element_type == "input" and input_type in ("radio", "checkbox"):
                if option_id:
                    label = frame.locator(f"label[for='{option_id}']")
                    if await label.count() > 0:
                        await label.first.click()
                        return
                    await frame.locator(f"#{option_id}").check()
                elif label_text:
                    await frame.get_by_label(label_text, exact=False).check()
            elif option_id:
                await frame.locator(f"#{option_id}").click()
            elif label_text:
                await frame.get_by_text(label_text, exact=False).first.click()
        except Exception as error:  # noqa: BLE001 - clicking is best effort
            print(f"[solver] Warning: could not click option '{label_text}': {error}")

    async def type_answer(self, option: dict, text: str) -> None:
        frame = self._require_frame()
        option_id = option.get("id", "")
        selector = option.get("selector", "")
        try:
            if option_id:
                locator = frame.locator(f"#{option_id}")
                if await locator.count() > 0:
                    await locator.first.fill(text)
                    return
            if selector:
                locator = frame.locator(selector)
                if await locator.count() > 0:
                    await locator.first.fill(text)
        except Exception as error:  # noqa: BLE001 - filling is best effort
            print(f"[solver] Warning: could not fill text field: {error}")

    async def submit(self) -> bool:
        frame = self._require_frame()
        submit_selectors = SUBMIT_SELECTORS
        for selector in submit_selectors:
            try:
                button = frame.locator(selector)
                if await button.count() == 0:
                    continue
                first = button.first
                if await first.is_visible():
                    await first.click()
                    print(f"[solver] Submitted via: {selector}")
                    return True
            except Exception:  # noqa: BLE001 - try the next selector
                continue
        print("[solver] No submit button found — quiz may auto-advance.")
        return False

    # -- internals -----------------------------------------------------------

    def _require_frame(self) -> Frame:
        if self._quiz_frame is None:
            raise RuntimeError("no quiz frame detected")
        return self._quiz_frame
