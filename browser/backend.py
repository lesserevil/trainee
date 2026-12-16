"""Driver-neutral interface for the page trainee is watching.

Two implementations exist:

* ``playwright`` — drives a browser trainee launches itself, over CDP;
* ``extension`` — drives an already-running managed browser through a local
  WebSocket to an installed extension.

The rest of the pipeline depends only on this interface, so the driver can be
changed with ``--driver`` without touching the model, audio, or context code.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class PageBackend(Protocol):
    """Everything the run loop needs to know about the page under observation."""

    async def start(self, url: str) -> None:
        """Prepare the backend and make the page available."""

    async def stop(self) -> None:
        """Release browser resources."""

    async def bring_to_front(self) -> None:
        """Raise the observed window or tab."""

    async def capture_jpeg(self, quality: int = 75) -> str | None:
        """Return a base64 JPEG of the visible page, or None when unavailable."""

    async def detect_quiz(self) -> dict | None:
        """Return detection metadata when quiz controls are present."""

    async def extract_quiz(self, question_type: str = "multiple_choice") -> dict:
        """Return {questionText, options} for the most recently detected quiz."""

    async def video_state(self) -> dict | None:
        """Return the state of the primary video element, or None."""

    async def advance(self) -> bool:
        """Click the page's next/continue control and report success."""

    async def click_option(self, option: dict) -> None:
        """Select one quiz answer option."""

    async def type_answer(self, option: dict, text: str) -> None:
        """Enter free-text answer in the given input."""

    async def submit(self) -> bool:
        """Click the quiz submit/check control and report success."""

    async def select_target(self, url: str) -> None:
        """Optional hint about which page to watch."""


def create_backend(config, on_stop=None) -> PageBackend:
    """Build the backend selected by ``config.driver``.

    ``on_stop`` is called with a human-readable reason when the page driver
    itself asks to finish the run (the extension popup's "Finish run" button).
    """
    driver = getattr(config, "driver", "playwright")
    if driver == "extension":
        from browser.extension_backend import ExtensionBackend

        return ExtensionBackend(config, on_stop=on_stop)
    if driver == "playwright":
        from browser.playwright_backend import PlaywrightBackend

        return PlaywrightBackend(config)
    raise ValueError(f"unknown driver: {driver}")


def quiz_options(quiz_data: dict | None) -> list[dict[str, Any]]:
    """Return the option list from an extraction result, tolerating None."""
    if not quiz_data:
        return []
    options = quiz_data.get("options")
    return options if isinstance(options, list) else []
