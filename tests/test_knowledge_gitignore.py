"""Generated course knowledge must never enter version control.

`knowledge/` holds per-run learning summaries. They are personal, large, and
regenerated every run, so the directory is ignored and nothing under it may be
tracked. This guards the ignore rule itself, which is easy to break by editing
.gitignore or by force-adding a file.
"""

import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
GENERATED_SAMPLE = "knowledge/trainee-20260101-000000Z.md"


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )


class KnowledgeIsIgnoredTest(unittest.TestCase):
    def setUp(self) -> None:
        if _git("rev-parse", "--git-dir").returncode != 0:
            self.skipTest("not a git checkout")

    def test_generated_knowledge_files_are_ignored(self) -> None:
        result = _git("check-ignore", "-q", GENERATED_SAMPLE)

        self.assertEqual(result.returncode, 0, f"{GENERATED_SAMPLE} is not ignored")

    def test_nothing_under_knowledge_is_tracked(self) -> None:
        result = _git("ls-files", "knowledge/")

        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "", "knowledge/ files are tracked")

    def test_stop_file_is_ignored(self) -> None:
        self.assertEqual(_git("check-ignore", "-q", ".trainee-stop").returncode, 0)

    def test_browser_profile_is_ignored(self) -> None:
        self.assertEqual(_git("check-ignore", "-q", ".browser-profile/x").returncode, 0)


if __name__ == "__main__":
    unittest.main()
