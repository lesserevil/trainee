# Agent Instructions

These instructions define the baseline rules for agents working in this
repository. Keep project-specific build, test, and release details below this
section.

## Use Makefile Targets

Always use Makefile targets when one exists for the task you are performing.
Before running a raw command, check whether `make help` lists an equivalent
target. Makefile targets encode project-specific flags, setup, and sequencing.

## Documentation Rules

User-facing documentation lives in `docs/`. Design and implementation notes
live in `plans/`. If a doc tells someone what to do with the project, put it
in `docs/`. If it explains how the project works internally or how it might
work in the future, put it in `plans/`.

When creating diagrams in documentation, use Mermaid code blocks.

## Browser Extension Versioning

`extension/` is loaded unpacked in a browser, so the manifest version is the only
signal a human has that they are running the new code. Every change under
`extension/` must bump `version` in `extension/manifest.json` — patch for fixes,
minor for behaviour changes. `scripts/check_extension_version.py` enforces this:
it runs in the pre-commit hook and as `make ext-version-check`.

## Test Coverage Required

Code changes should include focused test coverage. Bug fixes should include a
test that reproduces the failure. Prefer the repository's existing test
patterns and run the relevant Makefile quality gate before handing off.

## Non-Interactive Shell Commands

Use non-interactive command flags in automation so commands do not hang on
prompts. Examples: `cp -f`, `mv -f`, `rm -f`, `rm -rf`, `ssh -o BatchMode=yes`,
and `scp -o BatchMode=yes`.

## Session Completion

When ending a work session, complete all of these steps:

1. Run the relevant quality gates for the code you changed.
2. Push all committed work:
   ```bash
   git pull --rebase
   git push
   git status
   ```
3. Verify `git status` reports the branch is up to date with origin.

Never leave finished work only in a local commit.
