import base64
import unittest
from io import BytesIO

from PIL import Image

from browser.probe import describe_jpeg, format_report, probe_backend


def _jpeg(image: Image.Image) -> str:
    buffer = BytesIO()
    image.save(buffer, format="JPEG", quality=85)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _gradient(width: int = 64, height: int = 48) -> Image.Image:
    image = Image.new("L", (width, height))
    image.putdata([(x * 4) % 256 for _ in range(height) for x in range(width)])
    return image


def _solid(width: int = 64, height: int = 48) -> Image.Image:
    return Image.new("L", (width, height), color=255)


class DescribeJpegTest(unittest.TestCase):
    def test_missing_frame(self) -> None:
        self.assertEqual(describe_jpeg(None), {"present": False, "reason": "no frame returned"})

    def test_reports_dimensions_and_contrast(self) -> None:
        described = describe_jpeg(_jpeg(_gradient()))

        self.assertTrue(described["present"])
        self.assertEqual((described["width"], described["height"]), (64, 48))
        self.assertGreater(described["bytes"], 100)
        self.assertFalse(described["looks_blank"])

    def test_uniform_frame_is_flagged_blank(self) -> None:
        described = describe_jpeg(_jpeg(_solid()))

        self.assertTrue(described["present"])
        self.assertTrue(described["looks_blank"])

    def test_undecodable_payload(self) -> None:
        described = describe_jpeg("not-a-jpeg")

        self.assertFalse(described["present"])
        self.assertIn("could not decode", described["reason"])


class FakeBackend:
    def __init__(self, jpeg: str | None, quiz: dict | None, video: dict | None):
        self._jpeg = jpeg
        self._quiz = quiz
        self._video = video

    async def capture_jpeg(self, quality: int = 75) -> str | None:
        return self._jpeg

    async def detect_quiz(self) -> dict | None:
        return self._quiz

    async def video_state(self) -> dict | None:
        return self._video


class ProbeBackendTest(unittest.IsolatedAsyncioTestCase):
    async def test_collects_capture_quiz_and_video(self) -> None:
        backend = FakeBackend(
            _jpeg(_gradient()),
            {"selector": "#quiz", "questionType": "multiple_choice", "count": 3},
            {"paused": False, "ended": False, "duration": 90.0},
        )

        report = await probe_backend(backend)

        self.assertTrue(report["capture"]["present"])
        self.assertEqual(report["quiz"]["selector"], "#quiz")
        self.assertEqual(report["video"]["duration"], 90.0)

    async def test_handles_a_page_with_nothing_on_it(self) -> None:
        report = await probe_backend(FakeBackend(None, None, None))

        self.assertFalse(report["capture"]["present"])
        self.assertIsNone(report["quiz"])
        self.assertIsNone(report["video"])


class FormatReportTest(unittest.TestCase):
    def test_reports_a_healthy_page(self) -> None:
        text = format_report(
            {
                "capture": describe_jpeg(_jpeg(_gradient())),
                "quiz": {"selector": "#quiz", "questionType": "multiple_choice", "count": 2},
                "video": {"paused": True, "ended": False, "duration": 120.0},
            }
        )

        self.assertIn("capture : 64x48", text)
        self.assertIn("blank   : no", text)
        self.assertIn("#quiz", text)
        self.assertIn("not playing", text)

    def test_flags_a_blank_capture(self) -> None:
        text = format_report(
            {
                "capture": describe_jpeg(_jpeg(_solid())),
                "quiz": None,
                "video": None,
            }
        )

        self.assertIn("blank   : YES", text)
        self.assertIn("quiz    : none detected", text)
        self.assertIn("video   : none", text)

    def test_reports_a_missing_capture(self) -> None:
        text = format_report({"capture": {"present": False, "reason": "no frame returned"}})

        self.assertIn("capture : unavailable (no frame returned)", text)


if __name__ == "__main__":
    unittest.main()
