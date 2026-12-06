"""client/task_notices.py - Ombri says when a task it started is done (owner, 2026-12-04).

An install, a Fabric profile or a skin kept for the launcher ends on its own thread
while the player plays, talks to Ombri, or Ombri answers. The finished task posts a
notice here; the voice loop says it (a baked line, client/fixed_lines.py):

- nothing running: at once (the loop's wait duck-types this as a trigger);
- during a turn: right after the answer ends, before the follow-up window;
- cut by the player's key: put back, said again after their question;
- paused from the tray: held.

Nothing here drops a notice: `clear()` does nothing (the loop clears its triggers
before each wait) and only `take()` removes one. Docs: docs/plans/2026-12-04_task_done_notices.md.
No Qt imports.
"""
from __future__ import annotations

import threading
from collections import deque
from typing import Callable

# the baked lines (client/fixed_lines.py TEXTS), one per kind of ending
LINES = ("task_install_done", "task_install_already", "task_reinstall_done", "task_install_failed", "task_fabric_added", "task_skin_added",
         "task_launcher_failed")
QUEUE_MAX = 8  # far more than real use; past it the oldest goes (the chat cards still show every one)


class TaskNotices:
    def __init__(self, hold: Callable[[], bool] | None = None) -> None:
        self.name = "task_notices"
        self.hotkey = "task_notices"
        self._hold = hold
        self._queue: deque[str] = deque()
        self._lock = threading.Lock()

    def post(self, line: str) -> None:
        """A task ended (any thread)."""
        if line not in LINES:
            return
        with self._lock:
            if self._queue and self._queue[-1] == line:
                return  # the same news twice in a row is said once
            self._queue.append(line)
            while len(self._queue) > QUEUE_MAX:
                self._queue.popleft()

    # -- the trigger side (capture.prompt_scene) ----------------------------
    def pressed(self) -> bool:
        if self._hold is not None and self._hold():
            return False
        with self._lock:
            return bool(self._queue)

    def clear(self) -> None:
        """Not a reset: a notice is only ever removed by take()."""

    # -- the voice loop ------------------------------------------------------
    def take(self) -> str | None:
        with self._lock:
            return self._queue.popleft() if self._queue else None

    def put_back(self, line: str) -> None:
        """Cut by the player's key: said first, after their question."""
        with self._lock:
            if line in LINES and line not in self._queue:
                self._queue.appendleft(line)

    def waiting(self) -> list[str]:
        with self._lock:
            return list(self._queue)
