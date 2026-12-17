"""Ombri.exe: the runtime's pythonw.exe with Ombri's name and icon, so Task
Manager says "Ombri" instead of "Python" (built by tools/build_ombri_exe.py).

Ombri-Setup.exe stays the same file (SmartScreen trust is per file), so it
can't ship here: the update brings client/bin/Ombri.exe, and the first launch
copies it next to runtime\\pythonw.exe - the folder updates never touch,
where it finds python314.dll and python314._pth. It's tried once with a tiny
script before anything uses it; until that passes, everything stays on
pythonw.exe as before. The old instalar-parca.cmd installs (a .venv, no
runtime\\) get theirs in .venv\\Scripts, with the base Python's DLLs beside
it (client/venv_launcher.py)."""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

from client import venv_launcher
from client.config import _read_user_settings, save_user_settings
from client.proc import NO_WINDOW
from client.updater import INSTALL_MARKER, REPO_ROOT

LAUNCHER_NAME = "Ombri.exe"
_RELAUNCHED_ENV = "_OMBRI_EXE"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _place_in_runtime(runtime: Path) -> tuple[Path, str]:
    source, dest = REPO_ROOT / "client" / "bin" / LAUNCHER_NAME, runtime / LAUNCHER_NAME
    if not dest.exists() or _sha256(dest) != _sha256(source):
        shutil.copy2(source, dest)  # refused while it runs: the next launch copies it
    return dest, _sha256(dest)


def _runs(launcher: Path) -> bool:
    """The one try: it starts and loads the app's heaviest libraries. A Windows error box (a missing DLL)
    would wait on the player's screen: the error mode, which the child inherits, keeps it away."""
    import ctypes

    k32 = ctypes.windll.kernel32
    before = k32.SetErrorMode(0x8003)  # FAILCRITICALERRORS | NOGPFAULTERRORBOX | NOOPENFILEERRORBOX
    try:
        return subprocess.run([str(launcher), "-c", "import client.updater, win32api, PySide6.QtWidgets"],
                              cwd=REPO_ROOT, timeout=30, creationflags=NO_WINDOW).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
    finally:
        k32.SetErrorMode(before)


def install_launcher() -> Path | None:
    """Ombri.exe once it's in place and has run: in runtime\\ (Ombri-Setup.exe)
    or .venv\\Scripts (instalar-parca.cmd). None otherwise (not an install,
    nothing shipped yet, or the try failed). Best-effort and silent: a
    failure only means Task Manager keeps saying Python."""
    runtime, venv = REPO_ROOT / "runtime", REPO_ROOT / ".venv"
    if os.name != "nt" or not INSTALL_MARKER.exists() or not (REPO_ROOT / "client" / "bin" / LAUNCHER_NAME).exists():
        return None
    try:
        if (runtime / "pythonw.exe").exists():
            dest, have = _place_in_runtime(runtime)
        elif Path(sys.prefix).resolve() == venv.resolve():  # this process is that venv's Python
            dest = venv_launcher.place(venv)
            if dest is None:
                return None
            have = venv_launcher.signature(dest)
        else:
            return None
    except OSError:
        return None
    if _read_user_settings().get("launcher_ok") == have:
        return dest
    if not _runs(dest):
        return None
    save_user_settings(launcher_ok=have)
    return dest


def windowed_python() -> str:
    """The interpreter to start a windowless copy of the app with: the one
    running it unless that's a console python.exe, then its pythonw.exe."""
    exe = sys.executable
    if os.name == "nt" and Path(exe).name.lower() == "python.exe":
        windowed = Path(exe).with_name("pythonw.exe")
        if windowed.exists():
            return str(windowed)
    return exe


def relaunch_as_ombri(argv: list[str]) -> bool:
    """Started as pythonw.exe (a taskbar pin, the installer's "run now")
    with Ombri.exe ready: start the same command line as Ombri.exe and
    report True so the caller exits. Once only (the env flag), so a broken
    Ombri.exe can't loop."""
    if os.environ.get(_RELAUNCHED_ENV) or Path(sys.executable).name.lower() != "pythonw.exe":
        return False
    launcher = install_launcher()
    if launcher is None:
        return False
    try:
        subprocess.Popen([str(launcher), "-m", "client.main", *argv], cwd=REPO_ROOT,
                         env=dict(os.environ, **{_RELAUNCHED_ENV: "1"}), close_fds=True,
                         creationflags=0x00000008 | 0x00000200)  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    except OSError:
        return False
    return True
