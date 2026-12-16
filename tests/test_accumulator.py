import asyncio
import tempfile
import unittest
from pathlib import Path

from context.accumulator import ContextAccumulator


class FakeVLM:
    def __init__(self) -> None:
        self.compress_calls: list[tuple[str, str]] = []

    def compress_context(self, existing_summary: str, new_content: str) -> str:
        self.compress_calls.append((existing_summary, new_content))
        return "compressed summary"


class ContextAccumulatorTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name) / "kb.md"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _accumulator(self, **kwargs) -> ContextAccumulator:
        return ContextAccumulator(
            FakeVLM(),
            knowledge_base_path=self.path,
            metadata={"Course URL": "https://lms.example/course"},
            **kwargs,
        )

    async def test_writes_a_knowledge_base_file_on_creation(self) -> None:
        self._accumulator()

        text = self.path.read_text(encoding="utf-8")
        self.assertIn("# trainee Knowledge Base", text)
        self.assertIn("## Run Metadata", text)
        self.assertIn("Course URL: https://lms.example/course", text)
        self.assertIn("- Status: running", text)

    async def test_learnings_section_is_absent_until_set(self) -> None:
        accumulator = self._accumulator()

        self.assertNotIn("Summary of Learnings", self.path.read_text(encoding="utf-8"))
        self.assertFalse(accumulator.has_content)

    async def test_learnings_are_written_above_the_quiz_context(self) -> None:
        accumulator = self._accumulator()

        accumulator.set_learnings("- Export control applies to technology, not paper.\n")

        text = self.path.read_text(encoding="utf-8")
        self.assertIn("## Summary of Learnings", text)
        self.assertIn("Export control applies to technology", text)
        self.assertLess(
            text.index("## Summary of Learnings"),
            text.index("## Compressed Course Summary"),
        )

    async def test_knowledge_base_has_no_quiz_section(self) -> None:
        accumulator = self._accumulator()
        accumulator.set_learnings("- Something worth remembering.")
        accumulator.mark_finished("finished")

        text = self.path.read_text(encoding="utf-8")

        self.assertNotIn("Quiz Context", text)
        self.assertNotIn("quiz", text.lower())

    async def test_mark_finished_records_the_status(self) -> None:
        accumulator = self._accumulator()

        accumulator.mark_finished("finished from the browser")

        self.assertIn(
            "- Status: finished from the browser",
            self.path.read_text(encoding="utf-8"),
        )

    async def test_has_content_tracks_frames_and_transcripts(self) -> None:
        accumulator = self._accumulator()
        loop = asyncio.get_running_loop()

        self.assertFalse(accumulator.has_content)
        await accumulator.add_frame("A slide about export control.", loop)
        self.assertTrue(accumulator.has_content)

    async def test_transcripts_alone_count_as_content(self) -> None:
        accumulator = self._accumulator()

        accumulator.add_transcript("Narration about licensing.")

        self.assertTrue(accumulator.has_content)

    async def test_no_file_written_when_path_is_none(self) -> None:
        accumulator = ContextAccumulator(FakeVLM())

        accumulator.set_learnings("something")
        accumulator.mark_finished("done")

        self.assertIsNone(accumulator.knowledge_base_path)


if __name__ == "__main__":
    unittest.main()
