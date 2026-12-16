"""Ways for a human to tell trainee that a run is finished.

A run ends when the model has nothing left to watch, so the human needs a way
to say "that's it". Three signals are supported, all landing in one place:

* a line entered in the terminal that started trainee (Enter is enough);
* the "Finish run" button in the browser extension popup;
* creating the stop file (default ``.trainee-stop``) in the working directory.
"""

from __future__ import annotations

import asyncio
import sys
import threading
from pathlib import Path

DEFAULT_STOP_FILE = ".trainee-stop"


class StopSignal:
    """A one-way request to finish the run, with the reason it was made."""

    def __init__(self, stop_file: str | Path | None = DEFAULT_STOP_FILE):
        self.stop_file = Path(stop_file) if stop_file else None
        self.reason = ""
        self._event = asyncio.Event()

    @property
    def requested(self) -> bool:
        return self._event.is_set()

    def request(self, reason: str) -> None:
        """Ask the run to finish. Safe to call from any thread or callback."""
        if self._event.is_set():
            return
        self.reason = reason
        self._event.set()

    async def wait(self, timeout: float) -> bool:
        """Sleep up to ``timeout`` seconds; return True when the run should end."""
        if self.requested:
            return True
        if self._check_stop_file():
            return True
        try:
            await asyncio.wait_for(self._event.wait(), timeout)
            return True
        except asyncio.TimeoutError:
            pass
        return self._check_stop_file()

    def watch_stdin(self, loop: asyncio.AbstractEventLoop) -> threading.Thread | None:
        """Finish the run when a line is entered in an interactive terminal."""
        try:
            if sys.stdin is None or not sys.stdin.isatty():
                return None
        except (AttributeError, ValueError):
            return None

        def _reader() -> None:
            try:
                for _line in sys.stdin:
                    break
            except (OSError, ValueError):
                return
            loop.call_soon_threadsafe(self.request, "finish requested in the terminal")

        thread = threading.Thread(target=_reader, daemon=True, name="trainee-stdin")
        thread.start()
        return thread

    def cleanup(self) -> None:
        """Remove the stop file so the next run is not stopped immediately."""
        if self.stop_file is None:
            return
        try:
            self.stop_file.unlink()
        except OSError:
            pass

    def _check_stop_file(self) -> bool:
        if self.stop_file is None:
            return False
        try:
            exists = self.stop_file.exists()
        except OSError:
            return False
        if exists:
            self.request(f"stop file {self.stop_file} was created")
        return exists
