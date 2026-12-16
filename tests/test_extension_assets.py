"""Static checks on the browser extension: manifest, selector parity, protocol parity."""

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from browser.navigator import _ADVANCE_SELECTORS
from browser.playwright_backend import SUBMIT_SELECTORS
from quiz.detector import FREE_TEXT_SELECTORS, QUIZ_SELECTORS

REPO_ROOT = Path(__file__).resolve().parents[1]
EXTENSION_DIR = REPO_ROOT / "extension"
BACKEND_SOURCE = (REPO_ROOT / "browser" / "extension_backend.py").read_text(encoding="utf-8")
CONTENT_JS = (EXTENSION_DIR / "content.js").read_text(encoding="utf-8")
SW_JS = (EXTENSION_DIR / "sw.js").read_text(encoding="utf-8")
MANIFEST = json.loads((EXTENSION_DIR / "manifest.json").read_text(encoding="utf-8"))


class ManifestTest(unittest.TestCase):
    def test_is_manifest_v3(self) -> None:
        self.assertEqual(MANIFEST["manifest_version"], 3)

    def test_runs_a_module_service_worker(self) -> None:
        background = MANIFEST["background"]
        self.assertEqual(background["service_worker"], "sw.js")
        self.assertEqual(background["type"], "module")

    def test_content_script_covers_every_frame(self) -> None:
        script = MANIFEST["content_scripts"][0]
        self.assertTrue(script["all_frames"])
        self.assertEqual(script["js"], ["content.js"])
        self.assertEqual(script["matches"], ["<all_urls>"])

    def test_referenced_files_exist(self) -> None:
        for name in (
            MANIFEST["background"]["service_worker"],
            *MANIFEST["content_scripts"][0]["js"],
        ):
            self.assertTrue((EXTENSION_DIR / name).is_file(), f"{name} is missing")

    def test_can_inject_the_content_script_on_demand(self) -> None:
        self.assertIn("scripting", MANIFEST["permissions"])
        self.assertIn("chrome.scripting.executeScript", SW_JS)
        self.assertIn('files: ["content.js"]', SW_JS)
        # Injecting twice must not register two ports for one frame.
        self.assertIn("__traineeBridgeLoaded", CONTENT_JS)

    def test_has_a_popup_with_a_finish_button(self) -> None:
        action = MANIFEST["action"]
        self.assertEqual(action["default_popup"], "popup.html")
        self.assertTrue((EXTENSION_DIR / "popup.html").is_file())
        popup_js = (EXTENSION_DIR / "popup.js").read_text(encoding="utf-8")
        self.assertIn("trainee-stop", popup_js)
        self.assertIn("trainee-stop", SW_JS)

    def test_does_not_request_the_debugger_permission(self) -> None:
        for permission in MANIFEST["permissions"]:
            self.assertNotIn("debugger", permission.lower())
        for name, source in (("content.js", CONTENT_JS), ("sw.js", SW_JS)):
            self.assertNotIn("chrome.debugger", source, f"{name} must not use chrome.debugger")


class SelectorParityTest(unittest.TestCase):
    """The JavaScript copies of the Python selector lists must not drift."""

    def test_quiz_selectors_are_present_in_content_script(self) -> None:
        for selector in QUIZ_SELECTORS:
            self.assertIn(selector, CONTENT_JS, f"missing quiz selector: {selector}")

    def test_free_text_selectors_are_present_in_content_script(self) -> None:
        for selector in FREE_TEXT_SELECTORS:
            self.assertIn(selector, CONTENT_JS, f"missing free-text selector: {selector}")

    def test_advance_selectors_are_present_in_content_script(self) -> None:
        for selector in _ADVANCE_SELECTORS:
            self.assertIn(selector, CONTENT_JS, f"missing advance selector: {selector}")

    def test_submit_selectors_are_present_in_content_script(self) -> None:
        for selector in SUBMIT_SELECTORS:
            self.assertIn(selector, CONTENT_JS, f"missing submit selector: {selector}")


class DetectionParityTest(unittest.TestCase):
    """content.js must apply the same conservative detection rules as Python."""

    def test_both_implementations_reject_script_source_as_question_text(self) -> None:
        extractor = (REPO_ROOT / "quiz" / "extractor.py").read_text(encoding="utf-8")
        detector = (REPO_ROOT / "quiz" / "detector.py").read_text(encoding="utf-8")

        for source in (extractor, CONTENT_JS):
            self.assertIn("innerText", source, "question text must use innerText")
            self.assertIn("CODE_LIKE", source, "question text must reject code-like text")

        for source in (detector, CONTENT_JS):
            self.assertIn("SEARCH_LIKE", source, "detection must skip search-like fields")
            self.assertIn("QUIZ_HINT", source, "detection must look for a quiz container")

    def test_question_text_is_length_capped(self) -> None:
        extractor = (REPO_ROOT / "quiz" / "extractor.py").read_text(encoding="utf-8")

        for source in (extractor, CONTENT_JS):
            self.assertIn("MAX_QUESTION_CHARS", source)


class ProtocolParityTest(unittest.TestCase):
    def test_every_bridge_method_is_dispatched_by_the_worker(self) -> None:
        bridge_calls = set(re.findall(r'self\.bridge\.request\(\s*"([a-z_]+)"', BACKEND_SOURCE))
        self.assertIn("capture", bridge_calls)
        self.assertIn("detect_quiz", bridge_calls)

        dispatched = set(re.findall(r'case "([a-z_]+)":', SW_JS))
        missing = sorted(bridge_calls - dispatched)
        self.assertEqual(missing, [], f"sw.js does not dispatch: {missing}")

    def test_message_types_agree_between_worker_and_content_script(self) -> None:
        for message_type in ("call", "result", "register"):
            self.assertIn(f'"{message_type}"', SW_JS)
            self.assertIn(f'"{message_type}"', CONTENT_JS)


@unittest.skipIf(shutil.which("node") is None, "node is not installed")
class JavaScriptSyntaxTest(unittest.TestCase):
    def test_javascript_parses(self) -> None:
        for path in sorted(EXTENSION_DIR.glob("*.js")):
            result = subprocess.run(
                ["node", "--check", str(path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                result.returncode,
                0,
                f"{path.name} failed to parse:\n{result.stderr}",
            )


if __name__ == "__main__":
    unittest.main()
