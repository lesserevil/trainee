#!/usr/bin/env python3
"""Fail when the browser extension changed without a manifest version bump.

The extension is loaded unpacked in a managed browser, so the only reliable way
for a human to see that it was updated is the version shown in
``chrome://extensions`` and in the popup. This check keeps that honest: if any
file under ``extension/`` is staged and ``extension/manifest.json``'s version is
unchanged from HEAD, the commit is rejected.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

EXTENSION_DIR = "extension"
MANIFEST_PATH = f"{EXTENSION_DIR}/manifest.json"


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=False,
    )


def staged_extension_files(repo: Path) -> list[str]:
    """Return staged paths under extension/ (empty when nothing is staged)."""
    result = _git(repo, "diff", "--cached", "--name-only")
    if result.returncode != 0:
        return []
    return [
        line.strip()
        for line in result.stdout.splitlines()
        if line.strip().startswith(f"{EXTENSION_DIR}/")
    ]


def head_version(repo: Path) -> str | None:
    """Return the manifest version committed at HEAD, or None if unavailable."""
    result = _git(repo, "show", f"HEAD:{MANIFEST_PATH}")
    if result.returncode != 0:
        return None
    try:
        return str(json.loads(result.stdout).get("version") or "")
    except (TypeError, ValueError):
        return None


def working_version(repo: Path) -> str | None:
    """Return the manifest version in the working tree, or None if unreadable."""
    try:
        return str(
            json.loads((repo / MANIFEST_PATH).read_text(encoding="utf-8")).get("version") or ""
        )
    except (OSError, TypeError, ValueError):
        return None


def requires_bump(
    changed_files: list[str], old_version: str | None, new_version: str | None
) -> bool:
    """True when extension files changed but the manifest version did not."""
    if not changed_files:
        return False
    if old_version is None:
        return False  # No baseline yet (first commit, or not a git checkout).
    if not new_version:
        return True
    return new_version == old_version


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".", help="Repository root (default: .)")
    args = parser.parse_args(argv)
    repo = Path(args.repo).resolve()

    changed = staged_extension_files(repo)
    if not changed:
        return 0

    old = head_version(repo)
    new = working_version(repo)
    if not requires_bump(changed, old, new):
        return 0

    print(
        "extension version check: extension/ changed but extension/manifest.json "
        f"still says {new or '(none)'} (HEAD: {old}).\n"
        "Bump the version so the loaded extension is visibly updated, then stage it:\n"
        f"  {MANIFEST_PATH}\n"
        "Changed: " + ", ".join(sorted(changed)),
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
