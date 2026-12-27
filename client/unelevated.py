"""client/unelevated.py - Ombri may run as administrator; what it starts does not (audit, 2026-12-27).

A player restarts Ombri as administrator because a game that runs as administrator hides F8 from it. That stays. But
a child process inherits its parent's rights, and the Minecraft that Ombri opens to check a job, the launcher it
reopens and an update (which runs pip) are other people's code: they get the player's ordinary rights, from the token
of the desktop (explorer.exe), which is the player's own and never raised.

  raised()        this Ombri has more rights than the player's desktop
  popen(argv)     subprocess.Popen, or the same with the desktop's rights when raised()

When raised and the desktop's rights can't be had: OSError, nothing is started. Never a silent fall back to admin.
Where the desktop itself is raised (UAC off, the built-in Administrator) there are no lower rights to give: raised()
is False and everything works as before.
"""
from __future__ import annotations

import os
import subprocess

from client.proc import NO_WINDOW

_QUERY_LIMITED = 0x1000
_TOKEN_FOR_START = 0x0001 | 0x0002 | 0x0008 | 0x0080 | 0x0100  # assign, duplicate, query, default, session id
_UNICODE_ENV = 0x00000400
_WAIT_OBJECT_0, _WAIT_TIMEOUT, _INFINITE = 0, 0x102, 0xFFFFFFFF


def _shell_pid() -> int | None:
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetShellWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    hwnd = user32.GetShellWindow()
    pid = wintypes.DWORD()
    if hwnd:
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value or None


def raised() -> bool:
    if os.name != "nt":
        return False
    from client.capture import process_is_elevated
    if process_is_elevated() is not True:
        return False
    pid = _shell_pid()
    return pid is None or process_is_elevated(pid) is not True


def popen(argv: list[str], *, cwd: str | None = None, env: dict[str, str] | None = None, creationflags: int = NO_WINDOW):
    """The program, started with the player's ordinary rights; its output goes nowhere."""
    if raised():
        return _as_desktop(argv, cwd, env, creationflags)
    return subprocess.Popen(argv, cwd=cwd, env=env, creationflags=creationflags or NO_WINDOW, close_fds=True, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class Started:
    """The part of subprocess.Popen the app uses: pid, poll(), wait(), terminate(), kill()."""

    def __init__(self, k32, handle, pid: int, argv: list[str]) -> None:
        self._k32, self._handle, self.pid, self.args, self.returncode = k32, handle, pid, argv, None

    def poll(self) -> int | None:
        if self.returncode is None and self._k32.WaitForSingleObject(self._handle, 0) == _WAIT_OBJECT_0:
            self._ended()
        return self.returncode

    def _ended(self) -> None:
        import ctypes
        from ctypes import wintypes
        code = wintypes.DWORD()
        self._k32.GetExitCodeProcess(self._handle, ctypes.byref(code))
        self.returncode = code.value

    def wait(self, timeout: float | None = None) -> int:
        if self.returncode is None:
            ms = _INFINITE if timeout is None else max(0, int(timeout * 1000))
            if self._k32.WaitForSingleObject(self._handle, ms) == _WAIT_TIMEOUT:
                raise subprocess.TimeoutExpired(self.args, timeout)
            self._ended()
        return self.returncode

    def terminate(self) -> None:
        if self.poll() is None:
            self._k32.TerminateProcess(self._handle, 1)

    kill = terminate

    def __del__(self) -> None:
        try:
            self._k32.CloseHandle(self._handle)
        except Exception:  # noqa: BLE001 - the interpreter is closing
            pass


def _environment(env: dict[str, str] | None):
    """The block CreateProcess reads: NAME=value, each ended by a null, sorted, one more null at the end."""
    import ctypes
    items = sorted((os.environ if env is None else env).items(), key=lambda kv: kv[0].upper())
    return ctypes.create_unicode_buffer("".join(f"{k}={v}\0" for k, v in items) + "\0")


def _as_desktop(argv: list[str], cwd: str | None, env: dict[str, str] | None, flags: int) -> Started:
    import ctypes
    from ctypes import wintypes
    k32, adv = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("advapi32", use_last_error=True)

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                    ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                    ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
                    ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                    ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD), ("lpReserved2", ctypes.c_void_p),
                    ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                    ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]

    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.WaitForSingleObject.restype = wintypes.DWORD
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    adv.DuplicateTokenEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                     ctypes.POINTER(wintypes.HANDLE)]
    adv.CreateProcessWithTokenW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD, ctypes.c_void_p,
        wintypes.LPCWSTR, ctypes.POINTER(STARTUPINFOW), ctypes.POINTER(PROCESS_INFORMATION)]

    def need(ok) -> None:
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())  # an OSError: the callers' "it did not start"

    pid = _shell_pid()
    if pid is None:
        raise OSError("no desktop to take ordinary rights from")
    opened: list = []
    try:
        shell = k32.OpenProcess(_QUERY_LIMITED, False, pid)
        need(shell)
        opened.append(shell)
        token, own = wintypes.HANDLE(), wintypes.HANDLE()
        need(adv.OpenProcessToken(shell, 0x0002, ctypes.byref(token)))  # TOKEN_DUPLICATE
        opened.append(token)
        need(adv.DuplicateTokenEx(token, _TOKEN_FOR_START, None, 2, 1, ctypes.byref(own)))  # a primary token
        opened.append(own)
        info, out = STARTUPINFOW(), PROCESS_INFORMATION()
        info.cb = ctypes.sizeof(info)
        line = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
        need(adv.CreateProcessWithTokenW(own, 0, None, line, flags | _UNICODE_ENV, _environment(env), cwd,
                                         ctypes.byref(info), ctypes.byref(out)))
        k32.CloseHandle(out.hThread)
        return Started(k32, out.hProcess, int(out.dwProcessId), list(argv))
    finally:
        for h in opened:
            k32.CloseHandle(h)
