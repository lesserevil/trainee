import unittest

from content.playback import ADVANCE, WATCH, playback_progress


class PlaybackProgressTest(unittest.TestCase):
    def test_no_video_advances(self) -> None:
        self.assertEqual(playback_progress(None, None, 0), (ADVANCE, None, 0))

    def test_playing_video_is_watched(self) -> None:
        state = {"paused": False, "ended": False, "currentTime": 12.0}

        self.assertEqual(playback_progress(state, 11.0, 0), (WATCH, 12.0, 0))

    def test_buffering_video_is_watched_not_skipped(self) -> None:
        # Playing but the clock has not moved yet.
        state = {"paused": False, "ended": False, "currentTime": 12.0}

        self.assertEqual(playback_progress(state, 12.0, 0), (WATCH, 12.0, 0))

    def test_paused_video_is_watched_while_the_stall_budget_lasts(self) -> None:
        state = {"paused": True, "ended": False, "currentTime": 30.0}

        action, current, stalled = playback_progress(state, 30.0, 0, max_stalled_rounds=4)

        self.assertEqual((action, current, stalled), (WATCH, 30.0, 1))

    def test_paused_video_eventually_allows_advancing(self) -> None:
        state = {"paused": True, "ended": False, "currentTime": 30.0}

        action, _, stalled = playback_progress(state, 30.0, 3, max_stalled_rounds=4)

        self.assertEqual((action, stalled), (ADVANCE, 0))

    def test_ended_video_advances(self) -> None:
        state = {"paused": True, "ended": True, "currentTime": 549.0}

        self.assertEqual(playback_progress(state, 500.0, 0), (ADVANCE, 549.0, 0))

    def test_progress_resets_the_stall_counter(self) -> None:
        state = {"paused": True, "ended": False, "currentTime": 40.0}

        action, current, stalled = playback_progress(state, 39.0, 3)

        self.assertEqual((action, current, stalled), (WATCH, 40.0, 0))

    def test_missing_current_time_does_not_crash(self) -> None:
        state = {"paused": True, "ended": False}

        action, current, stalled = playback_progress(state, None, 0)

        self.assertEqual((action, current, stalled), (WATCH, None, 1))


if __name__ == "__main__":
    unittest.main()
