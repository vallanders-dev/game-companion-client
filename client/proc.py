"""client/proc.py - how the app starts other programs without a console window flashing.

Ombri runs with no console (pythonw.exe / Ombri.exe). A console program started from there
without CREATE_NO_WINDOW gets a new console window of its own, which flashes on screen. So every
`subprocess` call under client/ passes one of these (checked by eval/auto_checks.py).
"""
from __future__ import annotations

import os

NO_WINDOW = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW; GUI programs ignore it

OWN_GAMES: set[int] = set()  # games Ombri itself opened to check a job: never a session the gamer played


def own_python_flags() -> int:
    """For a copy of Ombri itself whose output belongs in the console Ombri was started from
    (Parca.cmd, a developer's terminal): that console is kept; with none, no new one opens."""
    if os.name != "nt":
        return 0
    import ctypes

    return 0 if ctypes.windll.kernel32.GetConsoleWindow() else NO_WINDOW
