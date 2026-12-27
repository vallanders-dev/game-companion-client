"""client/agent/pc_base.py - the app's tools that work for any game (owner, 2026-12-18: one base, one pack per
game). No game's name lives here: eval/auto_checks.py checks it.

  find_game_folder   from the exe that ran to the folder that holds the game's marks
  read_logs          the newest log or crash report, its end, scrubbed
  windows_titled / close_windows   a leftover error window, closed as its own X does
  open_and_check     start the game, watch its log for "it opened" or "it failed", close it
  anticheat_in       a game folder Ombri never changes or starts, pack or not (client/anticheat_games.py)
  scrub, pc_specs    what leaves this PC about it

Moving a file aside and putting it back is client/agent/journal.py. `PcPack` is what a game adds; as it is (a game
with no pack) it reads and has no change at all. Nothing binds a folder at import.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from client import unelevated
from client.agent.hide_secrets import hide
from client.anticheat_games import ANTICHEAT_EXE_STEMS
from client.proc import NO_WINDOW, OWN_GAMES

MAX_TEXT_READ = 4 * 1024 * 1024  # the end of a log or report read at most
SUMMARY_LINES = 60
SUMMARY_CHARS = 4000
LINE_CHARS = 4000  # of one line, before it is scrubbed
CLOSE_WAIT_S = 30

# the user's folder runs to the next separator, spaces included ("C:\\Users\\John Smith\\...");
# at the end of a line it may take trailing words too - more scrubbed, never less
_SEG = r"(?:<nome>|[^\\/\r\n\"'<>|*?]+)"
_USER_PATH_RES = (
    re.compile(r"(?i)\b[A-Z]:[\\/]+(?:Users|Documents and Settings)[\\/]+" + _SEG),
    re.compile(r"(?i)(?<![\w.])[\\/]+(?:c[\\/]+)?Users[\\/]+" + _SEG),
    re.compile(r"(?i)(?<![\w.])/home/" + _SEG),
)
_SECRET_RES = (
    # a JWT (a session token) wherever it sits, whatever names it: "eyJ" is base64 for '{"'
    (re.compile(r"\beyJ[\w-]{4,}\.[\w-]+\.[\w-]*"), "<oculto>"),
    # JSON: "accessToken": "..." - the quote after the word hid it from the rule below (audit, 2026-12-23)
    (re.compile(r"""(?i)(["'][\w.-]*(?:token|password|passwd|secret|session[_-]?id)["']\s*:\s*)(?:"[^"\r\n]*"|'[^'\r\n]*')"""),
     r'\1"<oculto>"'),
    (re.compile(r"(?i)\b((?:access|refresh|id|client)[_ ]?token|password|passwd)\s*[:=]\s*\S+"), r"\1: <oculto>"),
    # a server's login typed in chat (command_history.txt): the command stays, what follows it never leaves
    # (the whole rest of the line: a quoted password too). The long names anywhere a command can start, the ones
    # Brazilian servers use included; the short ones only at the start of a line, so "-cp /cp libs" keeps its end
    (re.compile(r"(?im)(^|[\s\"'\[,])(/(?:login|logar|register|registrar|changepassword|changepass|unregister|senha|pin|authme))"
                r"[ \t]+[^\r\n]+"), r"\1\2 <oculto>"),
    (re.compile(r"(?im)^([ \t]*)(/(?:l|log|reg|cp|unreg))[ \t]+[^\r\n]+"), r"\1\2 <oculto>"),
    (re.compile(r"(?i)(--(?:accessToken|uuid|xuid|clientId|username)\s+)\S+"), r"\1<oculto>"),
    (re.compile(r"(?i)\b(session(?:\s*id)?|token|access[_ ]?token)\s*[:=]\s*\S+"), r"\1: <oculto>"),
    (re.compile(r"(?i)\bSetting user:\s*\S+"), "Setting user: <nome>"),
    (re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"), "<id>"),
    (re.compile(r"\b[0-9a-fA-F]{32}\b"), "<id>"),
    (re.compile(r"[\w.+-]{1,64}@[\w-]{1,100}\.[\w.-]+"), "<email>"),  # bounded: a long unbroken run took minutes
)
_IP_RE = re.compile(r"(?<![\w.+-])(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?(?![\w.+-])")


def windows_names() -> set[str]:
    """The Windows user, the user folder's name and the computer: never leave this PC. Read now."""
    names = {os.environ[v] for v in ("USERNAME", "USER", "COMPUTERNAME", "USERDOMAIN") if os.environ.get(v)}
    names |= {Path(os.environ[v]).name for v in ("USERPROFILE", "HOME") if os.environ.get(v)}
    return {n.strip() for n in names if len(n.strip()) >= 3}


def scrub(text: str, names: set[str] | None = None, ips: bool = True) -> str:
    """`text` with user folders, private names, tokens, ids, e-mails and (free text only: `ips`)
    IP addresses replaced. Lists of names and versions pass ips=False: "1.2.3.4" is a mod version."""
    # names first (a name with a space or an accent is whole here), then folders, then secrets
    for name in sorted(names or (), key=len, reverse=True):
        text = re.sub(r"(?i)(?<!\w)" + re.escape(name) + r"(?!\w)", "<nome>", text)
    for rx in _USER_PATH_RES:
        text = rx.sub("<pasta do usuário>", text)
    text = hide(text)  # first: the rules below end a value at its first space
    for rx, repl in _SECRET_RES:
        text = rx.sub(repl, text)
    if ips:
        text = _IP_RE.sub("<ip>", text)
    return text


def _scrub_value(value, names) -> Any:
    if isinstance(value, str):
        return scrub(value, names, ips=False)
    if isinstance(value, list):
        return [_scrub_value(v, names) for v in value]
    if isinstance(value, dict):
        return {k: _scrub_value(v, names) for k, v in value.items()}
    return value


# ---- windows and processes ------------------------------------------------------------------------
def _windows_processes() -> list[tuple[str, str]]:
    """(exe name lower-case, window title) for every visible top-level window; [] off Windows."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    found: list[tuple[str, str]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        handle = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION only
        exe = ""
        if handle:
            try:
                size = wintypes.DWORD(1024)
                path = ctypes.create_unicode_buffer(1024)
                if kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
                    exe = path.value.replace("\\", "/").rsplit("/", 1)[-1].lower()
            finally:
                kernel32.CloseHandle(handle)
        found.append((exe, buf.value))
        return True

    user32.EnumWindows(each, 0)
    return found


def windows_titled(title_start: str, exes) -> dict[int, int]:
    """hwnd -> pid of every visible window of `exes` whose title starts with `title_start` (Windows only)."""
    if sys.platform != "win32":
        return {}
    import ctypes
    from ctypes import wintypes
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    found: dict[int, int] = {}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        if not buf.value.startswith(title_start):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        handle = kernel32.OpenProcess(0x1000, False, pid.value)
        exe = ""
        if handle:
            try:
                size = wintypes.DWORD(1024)
                path = ctypes.create_unicode_buffer(1024)
                if kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
                    exe = path.value.replace("\\", "/").rsplit("/", 1)[-1].lower()
            finally:
                kernel32.CloseHandle(handle)
        if exe in exes:
            found[int(hwnd)] = int(pid.value)
        return True

    user32.EnumWindows(each, 0)
    return found


def close_windows(title_start: str, exes) -> int:
    """WM_CLOSE, as the window's own X, to every window windows_titled() finds; how many."""
    found = windows_titled(title_start, exes)
    if found:
        import ctypes
        for hwnd in found:
            ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
    return len(found)


def _close_windows_of(pid: int) -> bool:
    """WM_CLOSE to every top-level window of `pid` (the game saves and exits); False off Windows."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    hit = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _lparam):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd):
            user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
            hit.append(hwnd)
        return True

    user32.EnumWindows(each, 0)
    return bool(hit)


def close_game(proc, wait_s: float = CLOSE_WAIT_S) -> str:
    """"closed" (its window), "terminated" or "killed"; "gone" when it had already exited."""
    if proc.poll() is not None:
        return "gone"
    if _close_windows_of(proc.pid):
        try:
            proc.wait(timeout=wait_s)
            return "closed"
        except subprocess.TimeoutExpired:
            pass
    proc.terminate()
    try:
        proc.wait(timeout=10)
        return "terminated"
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)
        return "killed"


# client/gamepad.py sets these for Ombri's own process (a controller needs no window). A game may run on SDL
# too (found 2026-12): with the "dummy" video driver inherited it can't open a window, and a good repair read as a failed one.
_OWN_ENV = ("SDL_VIDEODRIVER", "SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", "PYGAME_HIDE_SUPPORT_PROMPT")


def _game_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k.upper() not in _OWN_ENV}


def _spawn(argv: list[str], cwd: Path):
    proc = unelevated.popen(argv, cwd=str(cwd), env=_game_env(), creationflags=NO_WINDOW)  # never as administrator
    OWN_GAMES.add(proc.pid)
    return proc


# ---- the game's folder ------------------------------------------------------------------------------
EXE_DEPTH, EXE_ENTRIES = 5, 6000


def exes_in(root: Path) -> set[str]:
    """The exe names (lower case, no ".exe") in a game's folder, nearest first, a bounded look."""
    found, level, seen = set(), [Path(root)], 0
    for _ in range(EXE_DEPTH):
        below = []
        for folder in level:
            try:
                with os.scandir(folder) as it:
                    for e in it:
                        seen += 1
                        if seen > EXE_ENTRIES:
                            return found
                        if e.is_dir(follow_symlinks=False):
                            below.append(Path(e.path))
                        elif e.name.lower().endswith(".exe"):
                            found.add(e.name[:-4].lower())
            except OSError:
                continue
        level = below
    return found


def anticheat_in(root: Path) -> bool:
    """This folder is a game with an anti-cheat: Ombri changes nothing in it and never starts it."""
    return bool(exes_in(root) & ANTICHEAT_EXE_STEMS)


def find_game_folder(exe: str | Path, marks: tuple[str, ...]) -> Path | None:
    """The folder that holds the game: from the exe that ran, up to the first one with any of `marks`."""
    for folder in list(Path(exe).resolve().parents)[:EXE_DEPTH]:
        if folder == Path(folder.anchor) or folder == Path.home().resolve():
            return None
        if any((folder / m).exists() for m in marks):
            return folder
    return None


# ---- logs ---------------------------------------------------------------------------------------------
def _tail_text(path: Path) -> str:
    with open(path, "rb") as f:
        size = path.stat().st_size
        if size > MAX_TEXT_READ:
            f.seek(size - MAX_TEXT_READ)
        return f.read().decode("utf-8", errors="replace")


def log_since(path: Path, start: float) -> str:
    """The log, when this run wrote it (`start`: wall time); "" for the run before's."""
    try:
        return _tail_text(path) if path.stat().st_mtime >= start - 1 else ""
    except OSError:
        return ""


def read_logs(root: Path, patterns: tuple[str, ...], names: set[str] | None = None, now: float | None = None) -> dict:
    """{"found", "source", "minutes_ago", "text"}: the newest file that matches, its last lines, scrubbed."""
    files = [p for pat in patterns for p in Path(root).glob(pat) if p.is_file()]
    for path in sorted(files, key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            lines = [ln.rstrip() for ln in _tail_text(path).splitlines() if ln.strip()]
        except OSError:
            continue
        if lines:
            now_ = time.time() if now is None else now
            text = scrub("\n".join(ln[-LINE_CHARS:] for ln in lines[-SUMMARY_LINES:]), (names or set()) | windows_names())
            return {"found": True, "source": path.name, "minutes_ago": max(0, int((now_ - path.stat().st_mtime) // 60)),
                    "text": text[-SUMMARY_CHARS:]}
    return {"found": False}


# ---- open the game, watch, close ------------------------------------------------------------------------
def open_and_check(argv: list[str], cwd: Path, log: Path, opened: tuple[str, ...], failed: tuple[str, ...], *,
                   timeout_s: float = 120, settle_s: float = 5, poll_s: float = 0.5, spawn=None, close=None,
                   clock=time.monotonic, wall=time.time, sleep=time.sleep) -> dict:
    """{"main_menu": bool, "result": ok | crash | timeout | start_failed, "seconds"}. `opened`: every one of these in
    this run's log, and still running `settle_s` later, is "it opened"; any of `failed`, or the game gone, is a crash."""
    def stamp():
        try:
            st = log.stat()
            return st.st_mtime_ns, st.st_size
        except OSError:
            return None
    started, start_wall, open_at, outcome = clock(), wall(), None, "timeout"
    before = stamp()  # the last run's log may be a second old, with the very error that was just fixed
    try:
        proc = (spawn or _spawn)(argv, cwd)
    except OSError:
        return {"main_menu": False, "result": "start_failed", "seconds": 0}
    try:
        while clock() - started < timeout_s:
            text = log_since(log, start_wall) if stamp() != before else ""
            if any(m in text for m in failed) or proc.poll() is not None:
                outcome = "crash"
                break
            if open_at is None and all(m in text for m in opened):
                open_at = clock()
            if open_at is not None and clock() - open_at >= settle_s:
                outcome = "ok"
                break
            sleep(poll_s)
    finally:
        (close or close_game)(proc)
    return {"main_menu": outcome == "ok", "result": outcome, "seconds": int(clock() - started)}


# ---- this PC ------------------------------------------------------------------------------------------
def ram_gb_from_bytes(total: int) -> int:
    """Whole GB, rounded DOWN: 11.6 GB is 11, so half of it (the RAM cap) is never above half the PC."""
    return int(total // 1024 ** 3)


def _total_ram_gb() -> int | None:
    if sys.platform == "win32":
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            return ram_gb_from_bytes(stat.ullTotalPhys)
        return None
    try:
        return ram_gb_from_bytes(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))
    except (ValueError, OSError, AttributeError):
        return None


def _gpus() -> list[dict]:
    """Display adapters from the registry (name + dedicated memory); [] off Windows."""
    if sys.platform != "win32":
        return []
    import winreg
    base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    out = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as key:
            for i in range(32):
                try:
                    sub = winreg.EnumKey(key, i)
                except OSError:
                    break
                if not sub.isdigit():
                    continue
                try:
                    with winreg.OpenKey(key, sub) as k:
                        name = str(winreg.QueryValueEx(k, "DriverDesc")[0])
                        try:
                            vram = winreg.QueryValueEx(k, "HardwareInformation.qwMemorySize")[0]
                            vram_gb = round(int(vram) / 1024 ** 3, 1) if isinstance(vram, int) else None
                        except OSError:
                            vram_gb = None
                except OSError:
                    continue
                if "basic display" in name.lower() or "basic render" in name.lower():
                    continue
                if not any(g["name"] == name for g in out):
                    out.append({"name": name[:80], "vram_gb": vram_gb})
    except OSError:
        return []
    return out


def pc_specs() -> dict:
    """{"ram_gb": int | None, "gpus": [{name, vram_gb}], "cpu_cores": int | None}"""
    return _scrub_value({"ram_gb": _total_ram_gb(), "gpus": _gpus(), "cpu_cores": os.cpu_count()},
                        windows_names())


# ---- what one game adds ---------------------------------------------------------------------------------
class PcPack:
    """One game on this PC. The defaults read and change nothing. `ctx`: call()'s keyword arguments."""
    key = ""
    name = ""
    marks: tuple[str, ...] = ()                                 # what its folder holds (journal.safe_root)
    reads: tuple[str, ...] = ("game_info", "crash_summary", "pc_specs")
    changes: tuple[str, ...] = ()                               # () = nothing may be written in this game's folder
    logs: tuple[str, ...] = ("*.log", "logs/*.log", "*crash*.txt", "crash*/*.txt")

    def __init__(self, key: str = "", name: str = ""):
        self.key, self.name = key or self.key, name or self.name or key

    def running(self, root: Path | None) -> tuple[bool, bool]:
        """(the game is open, its launcher is open), from the windows on screen."""
        if root is None:
            return False, False
        mine = exes_in(root)
        return any(exe.removesuffix(".exe") in mine for exe, _title in _windows_processes()), False

    def clear_leftovers(self, launcher: bool = False) -> None:
        """Closes what is left of a crash (an error window), never the game itself. `launcher`: the game's launcher
        too, when a change (or its undo) touches a file that launcher keeps open."""

    def covers(self, tool: str, args: dict, journal) -> bool:
        """Whether the gamer's yes covers this change: one of `journal.binds` (the steps they accepted), or a repair
        of what this journal already did. A game's pack says what a repair is; here, only a step of the same tool."""
        return any(b.get("tool") == tool for b in journal.binds or [])

    def read(self, tool: str, root: Path, ctx: dict):
        check = ctx.get("running_check")
        if tool == "pc_specs":
            return pc_specs()
        if tool == "crash_summary":
            return read_logs(root, self.logs)
        return {"game": self.name, "running": (check() if check else self.running(root))[0]}

    def change(self, tool: str, journal, args: dict, ctx: dict) -> dict:
        raise NotImplementedError(tool)

    def open_check(self, root: Path, args: dict, ctx: dict) -> dict:
        raise NotImplementedError("launch_check")
