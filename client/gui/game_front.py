"""client/gui/game_front.py — tells the app's windows when a game is in front (2026-12-23).

The rule: nothing in Ombri's windows animates while the player is playing. `motion.quiet()`
asks a probe whether a game is in front, but until now nothing gave it one
(`motion.set_game_in_front_probe` had no caller), so the rule was not applied.

`motion.quiet()` is asked many times a second, from the paint clock, and looking at the
foreground window costs too much for that. So a small background thread looks once every
CHECK_S and keeps the answer; `in_front()` only reads it.

"A game is in front" starts from the client's own meaning (`capture.detect_game`: the foreground
window is a known game, or one its launcher names), then is stricter: that meaning also takes a
window whose TITLE names a game ("Minecraft Wiki - Google Chrome", ".minecraft - File Explorer",
the Minecraft launcher). Good enough to name the game, wrong for "the player is playing", so a
window of a program that is never a game (`capture._not_a_game_exe`, plus NOT_PLAYING) is not a
game in front. Ombri's own window in front is never a game. When the look fails, the answer is
"no game": the windows animate as before, which is the old behaviour, not a new failure.
"""
from __future__ import annotations

import os
import threading

CHECK_S = 1.0  # how often the foreground window is looked at (a poll rate, not an animation)
# Exe stems (lowercase) whose window names a game in its title but is not the game being played.
NOT_PLAYING = frozenset({"minecraftlauncher"})


def _own_window_in_front() -> bool:
    """Ombri's own process owns the foreground window (the player is looking at Ombri)."""
    try:
        import win32gui
        import win32process

        hwnd = win32gui.GetForegroundWindow()
        return bool(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == os.getpid()
    except Exception:  # noqa: BLE001 - no pywin32, no window: not ours as far as we know
        return False


def _detect() -> bool:
    if _own_window_in_front():
        return False
    from client import capture
    from client.config import load_client_settings

    game = capture.detect_game(load_client_settings().game_aliases_path)
    if game is None:
        return False
    seen = capture.last_game_process()  # the window detect_game just matched
    exe = seen[2] if seen and seen[0] == game else None
    return exe is None or not_playing(exe) is False


def not_playing(exe) -> bool:
    """`exe` (a Path) is a program that is never the game itself: a browser, the file explorer, a
    launcher."""
    from client import capture

    return exe.stem.lower() in NOT_PLAYING or capture._not_a_game_exe(exe)


class GameFrontWatch:
    """`in_front()` is the probe for `motion.set_game_in_front_probe`. `detect` is the look itself
    (a test passes its own)."""

    def __init__(self, detect=_detect, every: float = CHECK_S) -> None:
        self._detect = detect
        self._every = every
        self._in_front = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def in_front(self) -> bool:
        return self._in_front

    def look(self) -> bool:
        """One look now; the answer is kept. A look that fails says "no game"."""
        try:
            self._in_front = bool(self._detect())
        except Exception:  # noqa: BLE001 - unsure: animate, as before this existed
            self._in_front = False
        return self._in_front

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="game-front", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            self.look()
            self._stop.wait(self._every)
