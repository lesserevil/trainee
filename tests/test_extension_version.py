"""The extension must bump its manifest version whenever it changes.

The extension is loaded unpacked, so the version in chrome://extensions is how a
human knows they reloaded the new code. scripts/check_extension_version.py
enforces that at commit time; these tests cover the rule and the git plumbing.
"""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts.check_extension_version import (
    head_version,
    main,
    requires_bump,
    staged_extension_files,
    working_version,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True)


class RequiresBumpTest(unittest.TestCase):
    def test_no_extension_changes(self) -> None:
        self.assertFalse(requires_bump([], "0.1.0", "0.1.0"))

    def test_version_bumped(self) -> None:
        self.assertFalse(requires_bump(["extension/sw.js"], "0.1.0", "0.2.0"))

    def test_version_not_bumped(self) -> None:
        self.assertTrue(requires_bump(["extension/sw.js"], "0.1.0", "0.1.0"))

    def test_no_baseline_yet(self) -> None:
        self.assertFalse(requires_bump(["extension/sw.js"], None, "0.1.0"))

    def test_missing_version_is_a_failure(self) -> None:
        self.assertTrue(requires_bump(["extension/sw.js"], "0.1.0", None))


class GitPlumbingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.repo = Path(self.temp_dir.name)
        (self.repo / "extension").mkdir()
        self._write_manifest("0.1.0")
        (self.repo / "extension" / "content.js").write_text("// v1\n", encoding="utf-8")
        _git(self.repo, "init", "-q")
        _git(self.repo, "config", "user.email", "test@example.com")
        _git(self.repo, "config", "user.name", "Test")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "initial")

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _write_manifest(self, version: str) -> None:
        (self.repo / "extension" / "manifest.json").write_text(
            json.dumps({"manifest_version": 3, "name": "t", "version": version}, indent=2) + "\n",
            encoding="utf-8",
        )

    def test_reads_versions(self) -> None:
        self.assertEqual(head_version(self.repo), "0.1.0")
        self.assertEqual(working_version(self.repo), "0.1.0")

    def test_staged_extension_files(self) -> None:
        (self.repo / "extension" / "content.js").write_text("// v2\n", encoding="utf-8")
        _git(self.repo, "add", "-A")

        self.assertEqual(staged_extension_files(self.repo), ["extension/content.js"])

    def test_fails_when_extension_changes_without_a_bump(self) -> None:
        (self.repo / "extension" / "content.js").write_text("// v2\n", encoding="utf-8")
        _git(self.repo, "add", "-A")

        self.assertEqual(main(["--repo", str(self.repo)]), 1)

    def test_passes_when_the_version_is_bumped(self) -> None:
        (self.repo / "extension" / "content.js").write_text("// v2\n", encoding="utf-8")
        self._write_manifest("0.1.1")
        _git(self.repo, "add", "-A")

        self.assertEqual(main(["--repo", str(self.repo)]), 0)

    def test_passes_when_nothing_extension_related_is_staged(self) -> None:
        (self.repo / "README.md").write_text("docs\n", encoding="utf-8")
        _git(self.repo, "add", "-A")

        self.assertEqual(main(["--repo", str(self.repo)]), 0)


class RepositoryManifestTest(unittest.TestCase):
    def test_manifest_version_is_present_and_semver_like(self) -> None:
        manifest = json.loads((REPO_ROOT / "extension" / "manifest.json").read_text())

        parts = str(manifest["version"]).split(".")
        self.assertEqual(len(parts), 3, manifest["version"])
        self.assertTrue(all(part.isdigit() for part in parts), manifest["version"])

    def test_popup_displays_the_version(self) -> None:
        popup = (REPO_ROOT / "extension" / "popup.js").read_text(encoding="utf-8")

        self.assertIn("getManifest().version", popup)


if __name__ == "__main__":
    unittest.main()
