"""Regression tests for quiz detection and extraction on realistic pages.

The failure these cover: a course page's site-search box matched the broad
`input[type='text']` fallback, and question extraction then returned inline
<script> source as the question text.
"""

import unittest

from playwright.async_api import async_playwright

from quiz.detector import detect_quiz
from quiz.extractor import extract_quiz

SEARCH_PAGE = """<!doctype html><html><body>
  <header>
    <form role="search" action="/search">
      <input type="text" name="q" placeholder="Search this site">
      <button type="submit">Go</button>
    </form>
  </header>
  <h1>Realize Your Potential: NVLearn</h1>
  <p>Introduction to Export Control for Technology</p>
  <script>var _APP_PATH = '/'; var popupBlockCorpMsg = 'WARNING!';</script>
</body></html>"""

SEARCH_PAGE_IN_FORM = """<!doctype html><html><body>
  <div class="header">
    <form>
      <input type="text" id="searchBox" name="searchBox" placeholder="Find a course">
      <input type="submit" value="Search">
    </form>
  </div>
  <script>var _APP_PATH = '/';</script>
</body></html>"""

REMEMBER_ME_PAGE = """<!doctype html><html><body>
  <form>
    <label><input type="checkbox" name="remember" value="1">Remember me</label>
    <button type="submit">Sign in</button>
  </form>
  <script>var _APP_PATH = '/';</script>
</body></html>"""

MULTIPLE_CHOICE_PAGE = """<!doctype html><html><body>
  <div class="quiz-question">
    <p class="question-text">Which control gates access to a managed browser?</p>
    <label for="a"><input type="radio" id="a" name="q" value="a">Firewall rules</label>
    <label for="b"><input type="radio" id="b" name="q" value="b">A browser policy</label>
    <label for="c"><input type="radio" id="c" name="q" value="c">A longer password</label>
    <button type="submit">Check Answer</button>
  </div>
  <script>var _APP_PATH = '/';</script>
</body></html>"""

FREE_TEXT_PAGE = """<!doctype html><html><body>
  <form class="quiz-question">
    <p class="question-text">Explain why export control matters.</p>
    <textarea name="answer"></textarea>
    <button type="submit">Submit</button>
  </form>
  <script>var _APP_PATH = '/';</script>
</body></html>"""


class QuizDetectionTest(unittest.IsolatedAsyncioTestCase):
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

    async def _load(self, html: str) -> None:
        await self.page.set_content(html)

    async def test_site_search_box_is_not_a_quiz(self) -> None:
        await self._load(SEARCH_PAGE)

        self.assertIsNone(await detect_quiz(self.page))

    async def test_search_field_in_a_submitting_form_is_not_a_quiz(self) -> None:
        await self._load(SEARCH_PAGE_IN_FORM)

        self.assertIsNone(await detect_quiz(self.page))

    async def test_single_remember_me_checkbox_is_not_a_quiz(self) -> None:
        await self._load(REMEMBER_ME_PAGE)

        self.assertIsNone(await detect_quiz(self.page))

    async def test_multiple_choice_quiz_is_detected_and_extracted(self) -> None:
        await self._load(MULTIPLE_CHOICE_PAGE)

        detection = await detect_quiz(self.page)
        self.assertIsNotNone(detection)
        self.assertEqual(detection["questionType"], "multiple_choice")

        quiz = await extract_quiz(self.page.main_frame, "multiple_choice")
        self.assertEqual(quiz["questionText"], "Which control gates access to a managed browser?")
        self.assertEqual(
            [option["label"] for option in quiz["options"]],
            ["Firewall rules", "A browser policy", "A longer password"],
        )

    async def test_free_text_quiz_is_detected_and_extracted(self) -> None:
        await self._load(FREE_TEXT_PAGE)

        detection = await detect_quiz(self.page)
        self.assertIsNotNone(detection)
        self.assertEqual(detection["questionType"], "free_text")

        quiz = await extract_quiz(self.page.main_frame, "free_text")
        self.assertEqual(quiz["questionText"], "Explain why export control matters.")
        self.assertEqual(len(quiz["options"]), 1)
        self.assertEqual(quiz["options"][0]["name"], "answer")

    async def test_question_text_never_contains_script_source(self) -> None:
        await self._load(MULTIPLE_CHOICE_PAGE)

        quiz = await extract_quiz(self.page.main_frame, "multiple_choice")

        self.assertNotIn("_APP_PATH", quiz["questionText"])
        self.assertNotIn("var ", quiz["questionText"])


if __name__ == "__main__":
    unittest.main()
