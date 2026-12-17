"""Ombri.exe for the old instalar-parca.cmd installs (a .venv, no runtime folder), so Task Manager says
"Ombri" there too (owner, 2026-12-16).

A venv's own pythonw.exe is only a redirector: it starts the base Python's pythonw.exe, so a renamed copy of
it still shows "Python". Ombri.exe is a real interpreter: in .venv/Scripts, next to copies of the base
Python's DLLs, it finds ../pyvenv.cfg by itself and is the venv's Python (same base library, same packages).

The DLLs are copies, so a base Python that gets updated leaves them behind: `heal()` (client/__init__.py,
the first thing every start runs) refreshes them and starts the app again. Only the standard library's
cheapest modules here: it runs before anything else is loaded."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

LAUNCHER_NAME = "Ombri.exe"
SHIPPED = Path(__file__).resolve().parent / "bin" / LAUNCHER_NAME
SHIPPED_DLL = b"python314.dll"  # what the shipped Ombri.exe loads (tools/build_ombri_exe.py)
_HEALED_ENV = "_OMBRI_HEALED"


def base_home(venv: Path) -> Path | None:
    """The folder of the Python the venv was made from (pyvenv.cfg's `home`)."""
    try:
        for line in (venv / "pyvenv.cfg").read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            if key.strip().lower() == "home" and value.strip():
                return Path(value.strip())
    except (OSError, UnicodeDecodeError):
        pass
    return None


def python_dll() -> str:
    return f"python{sys.version_info[0]}{sys.version_info[1]}.dll"


def exe_bytes() -> bytes | None:
    """The shipped Ombri.exe, loading the DLL of the Python this PC has (a tester's may be 3.12 or 3.13: the
    name is the only difference, the same length in the file)."""
    data, want = SHIPPED.read_bytes(), python_dll().encode("ascii")
    if want == SHIPPED_DLL:
        return data
    if len(want) != len(SHIPPED_DLL) or data.count(SHIPPED_DLL) != 1:
        return None
    return data.replace(SHIPPED_DLL, want)


def _stamp(path: Path) -> tuple[int, int]:
    st = path.stat()
    return st.st_size, st.st_mtime_ns


def _put(dest: Path, fill) -> None:
    """`fill(tmp)` writes the new file, which then takes dest's place. A file in use (this very process may be
    running it) can't be replaced but can be renamed."""
    tmp, old = dest.with_name(dest.name + ".new"), dest.with_name(dest.name + ".old")
    fill(tmp)
    try:
        os.replace(tmp, dest)
    except PermissionError:
        old.unlink(missing_ok=True)
        os.rename(dest, old)
        os.replace(tmp, dest)


def _dlls(home: Path) -> list[Path]:
    return [home / python_dll(), home / "python3.dll", *sorted(home.glob("vcruntime140*.dll"))]


def place(venv: Path) -> Path | None:
    """.venv\\Scripts\\Ombri.exe and its DLLs, brought up to date. None when the base Python isn't where the
    venv says, or has no DLLs to copy. Raises OSError when Windows refuses a write."""
    home, scripts = base_home(venv), venv / "Scripts"
    if home is None or not (home / python_dll()).is_file() or not (scripts / "pythonw.exe").is_file():
        return None
    exe = exe_bytes()
    if exe is None:
        return None
    for src in _dlls(home):
        dest = scripts / src.name
        if src.is_file() and (not dest.exists() or _stamp(dest) != _stamp(src)):
            _put(dest, lambda tmp, src=src: shutil.copy2(src, tmp))
        _forget(dest)
    dest = scripts / LAUNCHER_NAME
    if not dest.exists() or dest.read_bytes() != exe:
        _put(dest, lambda tmp: tmp.write_bytes(exe))
    _forget(dest)
    return dest


def _forget(dest: Path) -> None:
    try:
        dest.with_name(dest.name + ".old").unlink(missing_ok=True)
    except OSError:  # still running: the next start removes it
        pass


def signature(launcher: Path) -> str:
    """What was tried: the exe and the DLLs beside it. A different Python is a new try."""
    import hashlib

    h = hashlib.sha256(launcher.read_bytes())
    for dll in _dlls(launcher.parent):
        if dll.is_file():
            h.update(f"{dll.name} {_stamp(dll)}".encode())
    return h.hexdigest()


def heal() -> None:
    """Started as .venv\\Scripts\\Ombri.exe with a base Python updated since: new DLLs, then the same command
    line again. Anything unexpected lets the app go on as it is."""
    try:
        if os.environ.get(_HEALED_ENV) or "client.main" not in sys.orig_argv:
            return
        venv = Path(sys.prefix)
        home, here = base_home(venv), Path(sys.executable).parent / python_dll()
        if home is None or _stamp(home / python_dll()) == _stamp(here):
            return
        if place(venv) is None:
            return
        import subprocess

        subprocess.Popen([sys.executable, *sys.orig_argv[1:]], close_fds=True,
                         env=dict(os.environ, **{_HEALED_ENV: "1"}),
                         creationflags=0x00000008 | 0x00000200)  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    except Exception:  # noqa: BLE001
        return
    os._exit(0)
