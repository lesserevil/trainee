"""Decide what to do while a video is on the course page.

Splitting this out of the run loop keeps the policy testable: a video that is
playing (or paused mid-lesson) must be watched, not skipped, while a page whose
video never starts must not stall the run forever.
"""

from __future__ import annotations

WATCH = "watch"
ADVANCE = "advance"

# How much currentTime must move before playback counts as progressing.
PROGRESS_EPSILON = 0.05


def playback_progress(
    state: dict | None,
    previous_time: float | None,
    stalled_rounds: int,
    max_stalled_rounds: int = 4,
) -> tuple[str, float | None, int]:
    """Return (action, current_time, stalled_rounds) for this iteration.

    ``action`` is ``WATCH`` to keep capturing frames on this page, or ``ADVANCE``
    to let the caller try the next-page control.
    """
    if not state:
        return ADVANCE, None, 0
    if state.get("ended"):
        return ADVANCE, state.get("currentTime"), 0

    current_time = state.get("currentTime")
    if (
        previous_time is not None
        and current_time is not None
        and current_time > previous_time + PROGRESS_EPSILON
    ):
        return WATCH, current_time, 0

    if not state.get("paused"):
        # Playing but the clock has not moved yet (buffering, seeking).
        return WATCH, current_time, 0

    stalled_rounds += 1
    if stalled_rounds >= max_stalled_rounds:
        # A paused video that never moves is usually a poster or a dead player;
        # stop waiting so the run can make progress.
        return ADVANCE, current_time, 0
    return WATCH, current_time, stalled_rounds
