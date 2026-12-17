"""Read tools the agent runs on the player's PC (plan item A4). Pure reads: nothing is written,
nothing is stored, and every result is scrubbed of user folders, the Windows user name, the
computer name, the player's Minecraft name(s), tokens, ids and IP addresses before it is returned
(it is sent to the server as an `agent_pc_result`).

  game_info(game_dir, launcher_dir)   loader, version, running?, launcher kind, closed-list options,
                                      launcher RAM of the profile the player last used
  installed_list(game_dir)            mods (id, version, side, dependencies), shader and resource packs
  crash_summary(game_dir)             the newest crash report or a failed load in logs/latest.log
  pc_specs()                          RAM, GPU(s), CPU cores

No folder is bound at import: `default_game_dir()` / `default_launcher_dir()` read the environment
when they are called (CLAUDE.md: no import-time path defaults; a harness sets a scratch APPDATA).
Results carry names and short values, never a path.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

from client import game_context, last_played

FOLDERS = ("mods", "shaderpacks", "resourcepacks")
MAX_LISTED = 400                 # files per folder (a bigger folder: the rest are counted, not read)
MAX_MOD_JSON = 256 * 1024        # fabric.mod.json is a few KB
MAX_TEXT_READ = 4 * 1024 * 1024  # a crash report / latest.log tail read at most
SUMMARY_LINES = 60
SUMMARY_CHARS = 4000

# options.txt keys the agent may read and change, with their ranges (changes.set_option checks them).
# ("int", lo, hi) | ("float", lo, hi) | ("bool",). graphicsMode: 0 fast, 1 fancy, 2 fabulous.
OPTION_RULES: dict[str, tuple] = {
    "renderDistance": ("int", 2, 32),
    "simulationDistance": ("int", 5, 32),
    "graphicsMode": ("int", 0, 2),
    "maxFps": ("int", 10, 260),
    "enableVsync": ("bool",),
    "entityShadows": ("bool",),
    "particles": ("int", 0, 2),
    "biomeBlendRadius": ("int", 0, 7),
    "mipmapLevels": ("int", 0, 4),
    "entityDistanceScaling": ("float", 0.5, 5.0),
}
# what changes how the game looks (the plan marks those steps kind=look, "só os mods" skips them)
LOOK_OPTIONS = frozenset({"renderDistance", "graphicsMode", "entityShadows", "particles", "biomeBlendRadius",
                          "mipmapLevels", "entityDistanceScaling"})
LAUNCHER_DEFAULT_RAM_GB = 2      # the official launcher's -Xmx when a profile sets no javaArgs

GAME_EXES = ("javaw.exe", "java.exe")
LAUNCHER_EXES = ("minecraftlauncher.exe", "minecraft.exe", "tlauncher.exe")
ACCOUNT_FILES = ("launcher_accounts.json", "launcher_accounts_microsoft_store.json", "TlauncherProfiles.json")
ACCOUNT_KEYS = {"name", "username", "displayName", "gamerTag", "userName", "playerName"}


# --------------------------------------------------------------------------- where (call time only)

def default_launcher_dir() -> Path:
    """%APPDATA%\\.minecraft: where the official launcher keeps launcher_profiles.json, read now."""
    return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / ".minecraft"


def default_game_dir() -> Path:
    """The folder of the Java game last seen running (client/game_context.py), else the launcher's."""
    game_dir, _launcher = game_context.java_install_target()
    return Path(game_dir) if game_dir else default_launcher_dir()


# --------------------------------------------------------------------------- scrub

# the user's folder runs to the next separator, spaces included ("C:\\Users\\John Smith\\...");
# at the end of a line it may take trailing words too - more scrubbed, never less
_SEG = r"(?:<nome>|[^\\/\r\n\"'<>|*?]+)"
_USER_PATH_RES = (
    re.compile(r"(?i)\b[A-Z]:[\\/]+(?:Users|Documents and Settings)[\\/]+" + _SEG),
    re.compile(r"(?i)(?<![\w.])[\\/]+(?:c[\\/]+)?Users[\\/]+" + _SEG),
    re.compile(r"(?i)(?<![\w.])/home/" + _SEG),
)
_SECRET_RES = (
    (re.compile(r"(?i)(--(?:accessToken|uuid|xuid|clientId|username)\s+)\S+"), r"\1<oculto>"),
    (re.compile(r"(?i)\b(session(?:\s*id)?|token|access[_ ]?token)\s*[:=]\s*\S+"), r"\1: <oculto>"),
    (re.compile(r"(?i)\bSetting user:\s*\S+"), "Setting user: <nome>"),
    (re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"), "<id>"),
    (re.compile(r"\b[0-9a-fA-F]{32}\b"), "<id>"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "<email>"),
)
_IP_RE = re.compile(r"(?<![\w.+-])(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?(?![\w.+-])")


def _names_in(data, out: set[str]) -> None:
    if isinstance(data, dict):
        for k, v in data.items():
            if k in ACCOUNT_KEYS and isinstance(v, str):
                out.add(v)
            else:
                _names_in(v, out)
    elif isinstance(data, list):
        for v in data:
            _names_in(v, out)


def private_names(game_dir: Path | None = None, launcher_dir: Path | None = None, extra_text: str = "") -> set[str]:
    """Names that must never leave the PC: the Windows user, the user folder's name, the computer,
    every account name the launchers keep, and a "Setting user: X" in `extra_text`. Read now."""
    names: set[str] = set()
    for var in ("USERNAME", "USER", "COMPUTERNAME", "USERDOMAIN"):
        if os.environ.get(var):
            names.add(os.environ[var])
    for var in ("USERPROFILE", "HOME"):
        if os.environ.get(var):
            names.add(Path(os.environ[var]).name)
    for folder in {p for p in (game_dir, launcher_dir) if p}:
        for fname in ACCOUNT_FILES:
            path = Path(folder) / fname
            try:
                if path.is_file() and path.stat().st_size < MAX_TEXT_READ:
                    _names_in(json.loads(path.read_text(encoding="utf-8", errors="replace")), names)
            except (OSError, ValueError):
                continue
    names.update(re.findall(r"(?i)Setting user:\s*(\S+)", extra_text or ""))
    return {n.strip() for n in names if n and len(n.strip()) >= 3}


def scrub(text: str, names: set[str] | None = None, ips: bool = True) -> str:
    """`text` with user folders, private names, tokens, ids, e-mails and (free text only: `ips`)
    IP addresses replaced. Lists of names and versions pass ips=False: "1.2.3.4" is a mod version."""
    # names first (a name with a space or an accent is whole here), then folders, then secrets
    for name in sorted(names or (), key=len, reverse=True):
        text = re.sub(r"(?i)(?<!\w)" + re.escape(name) + r"(?!\w)", "<nome>", text)
    for rx in _USER_PATH_RES:
        text = rx.sub("<pasta do usuário>", text)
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


# --------------------------------------------------------------------------- running?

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


def minecraft_running(processes=None) -> tuple[bool, bool]:
    """(the Java game is open, a launcher is open). `processes`: (exe, title) pairs, for a test."""
    procs = _windows_processes() if processes is None else processes
    game = any(exe in GAME_EXES and (title.startswith("Minecraft") or title.startswith("Fabric Loader"))
               for exe, title in procs)
    launcher = any(exe in LAUNCHER_EXES or (exe in GAME_EXES and title.lower().startswith("tlauncher"))
                   for exe, title in procs)
    return game, launcher


# --------------------------------------------------------------------------- game_info

def launchers_found(game_dir: Path) -> list[str]:
    """Every launcher that left its files in this game folder (one .minecraft often holds the
    official launcher's AND TLauncher's), in this order; [] when none."""
    found = []
    if (game_dir / "minecraftinstance.json").is_file():
        found.append("curseforge")
    parent = game_dir.parent
    if (parent / "instance.cfg").is_file() or (parent / "mmc-pack.json").is_file():
        found.append("prism")
    if (game_dir / "TlauncherProfiles.json").is_file() or (game_dir / "tlauncher_profiles.json").is_file():
        found.append("tlauncher")
    if (game_dir / "launcher_profiles.json").is_file():
        found.append("official")
    return found


def launcher_kind(game_dir: Path) -> str:
    """The launcher the player uses: the one seen starting the game this session (game_context),
    else the only one whose files are here; "unknown" when several are and none was seen, "other"
    when none. Never a guess between two (the pre-check asks the player instead)."""
    seen = game_context.minecraft_front()
    if not seen:  # closed, and not seen this run: what was played last (client/last_played.py)
        last = last_played.get()
        if last.state == "ok" and Path(last.game_dir or "") == game_dir:
            seen = last.launcher
    found = launchers_found(game_dir)
    if seen and seen != "bedrock" and (seen in found or not found):
        return seen
    if len(found) == 1:
        return found[0]
    return "unknown" if found else "other"


def profile_handle(key: str) -> str:
    """A launcher profile's key as a short opaque handle (a custom key could carry a name)."""
    return "prof_" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]  # noqa: S324 - an id, not security


def ram_gb_of(java_args: str | None) -> float | None:
    m = re.search(r"-Xmx(\d+)([GgMmKk])\b", java_args or "")
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2).lower()
    return round(n if unit == "g" else n / 1024 if unit == "m" else n / 1024 / 1024, 2)


def read_profiles(launcher_dir: Path) -> list[dict]:
    """The official launcher's profiles, most recently used first: key, version id, javaArgs."""
    path = launcher_dir / "launcher_profiles.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for key, prof in (data.get("profiles") or {}).items():
        if not isinstance(prof, dict):
            continue
        out.append({"key": key, "version_id": str(prof.get("lastVersionId") or ""),
                    "java_args": prof.get("javaArgs"), "last_used": str(prof.get("lastUsed") or ""),
                    "game_dir": prof.get("gameDir"), "type": str(prof.get("type") or "")})
    out.sort(key=lambda p: p["last_used"], reverse=True)
    return out


def resolve_version_id(launcher_dir: Path, profile: dict) -> str:
    """The version a profile plays: its lastVersionId, with "latest-release" / "latest-snapshot"
    read from the launcher's own version manifest; "" when unknown."""
    vid = profile.get("version_id") or profile.get("type") or ""
    if vid in ("latest-release", "latest-snapshot"):
        try:
            manifest = json.loads((launcher_dir / "versions" / "version_manifest_v2.json").read_text(encoding="utf-8"))
            return str(manifest["latest"]["release" if vid == "latest-release" else "snapshot"])
        except (OSError, ValueError, KeyError, TypeError):
            return ""
    return vid


def default_ram_gb(launcher_dir: Path, version_id: str) -> float:
    """What the launcher gives a profile with no javaArgs: the -Xmx of the version's own
    "default-user-jvm" (26.x: 4 GB), else the launcher's old 2 GB."""
    vid, depth = version_id, 0
    while vid and depth < 5:
        try:
            doc = json.loads((launcher_dir / "versions" / vid / f"{vid}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            break
        args = doc.get("arguments") or {}
        for entry in args.get("default-user-jvm") or args.get("default_user_jvm") or []:
            vals = entry.get("value", entry.get("values", [])) if isinstance(entry, dict) else entry
            for v in [vals] if isinstance(vals, str) else vals or []:
                gb = ram_gb_of(str(v))
                if gb:
                    return gb
        vid, depth = doc.get("inheritsFrom"), depth + 1
    return LAUNCHER_DEFAULT_RAM_GB


def read_options(game_dir: Path) -> dict[str, str]:
    """options.txt as key -> value (every key; callers pick the closed list)."""
    try:
        text = (game_dir / "options.txt").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    return dict(line.split(":", 1) for line in text.splitlines() if ":" in line)


def game_info(game_dir: str | Path | None = None, launcher_dir: str | Path | None = None, *,
              running=None) -> dict:
    """What the agent needs to decide before any plan. `running`: a (game, launcher) pair, for a test."""
    root = Path(game_dir) if game_dir else default_game_dir()
    ldir = Path(launcher_dir) if launcher_dir else (root if (root / "launcher_profiles.json").is_file()
                                                     else default_launcher_dir())
    game_open, launcher_open = running if running is not None else minecraft_running()
    profiles = read_profiles(ldir)
    for p in profiles:
        p["resolved"] = resolve_version_id(ldir, p)
    current = profiles[0] if profiles else None
    version_id = current["resolved"] if current else ""
    options = read_options(root)
    mods_dir = root / "mods"
    kind = launcher_kind(root)
    ram = (ram_gb_of(current["java_args"]) or default_ram_gb(ldir, version_id)) if current else None
    info = {
        "edition": "java",
        "found": root.is_dir() and ((root / "options.txt").is_file() or (root / "versions").is_dir()),
        "launchers_found": launchers_found(root),
        "loader": game_context.loader_from_id(version_id) or ("vanilla" if version_id else None),
        "version": game_context.java_version_from_id(version_id),
        "running": bool(game_open),
        "launcher_open": bool(launcher_open),
        "options": {k: options[k] for k in OPTION_RULES if k in options},
        "profile": profile_handle(current["key"]) if current else None,
        "launcher_ram_gb": ram,
        # the effective -Xmx only (the contract's card line reads it); never the raw javaArgs (paths)
        "java_args": f"-Xmx{int(ram)}G" if ram and float(ram).is_integer() else None,
        "launcher_ram_set": bool(current and ram_gb_of(current["java_args"])),
        "profiles": [{"profile": profile_handle(p["key"]),
                      "loader": game_context.loader_from_id(p["resolved"]) or ("vanilla" if p["resolved"] else None),
                      "version": game_context.java_version_from_id(p["resolved"]),
                      "ram_gb": ram_gb_of(p["java_args"]) or default_ram_gb(ldir, p["resolved"])}
                     for p in profiles[:5]],
        "mod_count": sum(1 for _ in mods_dir.glob("*.jar")) if mods_dir.is_dir() else 0,
    }
    if kind not in ("unknown", "other"):
        info["launcher"] = kind  # left out when unknown: the server's pre_check lets a missing one pass
    return _scrub_value(info, private_names(root, ldir))


# --------------------------------------------------------------------------- installed_list

_JAR_CACHE: dict[tuple, dict] = {}
_JAR_LOCK = threading.Lock()
JAR_CACHE_MAX = 4000


def jar_info(path: Path) -> dict:
    """id, version, side (client / server / both / None) and required ids, from the jar's own
    fabric.mod.json / quilt.mod.json; a Forge jar says loader "forge"; unreadable -> nulls.
    Cached by (path, size, mtime): a jar that didn't change is never opened twice (speed rule 4)."""
    try:
        st = path.stat()
        key = (str(path), st.st_size, st.st_mtime_ns)
    except OSError:
        return _jar_info(path)
    with _JAR_LOCK:
        hit = _JAR_CACHE.get(key)
    if hit is not None:
        return dict(hit, depends=list(hit["depends"]))
    info = _jar_info(path)
    with _JAR_LOCK:
        if len(_JAR_CACHE) >= JAR_CACHE_MAX:
            _JAR_CACHE.clear()
        _JAR_CACHE[key] = dict(info, depends=list(info["depends"]))
    return info


def _jar_info(path: Path) -> dict:
    info = {"id": None, "version": None, "side": None, "depends": [], "loader": None}
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            for member, loader in (("fabric.mod.json", "fabric"), ("quilt.mod.json", "quilt")):
                if member in names and z.getinfo(member).file_size <= MAX_MOD_JSON:
                    data = json.loads(z.read(member).decode("utf-8", errors="replace"), strict=False)
                    if loader == "quilt":
                        q = data.get("quilt_loader") or {}
                        info.update(id=q.get("id"), version=q.get("version"), loader="quilt")
                        env = (data.get("minecraft") or {}).get("environment", "*")
                        deps = [d.get("id") if isinstance(d, dict) else d for d in q.get("depends") or []]
                    else:
                        info.update(id=data.get("id"), version=data.get("version"), loader="fabric")
                        env = data.get("environment", "*")
                        deps = list((data.get("depends") or {}).keys())
                    info["side"] = {"client": "client", "server": "server"}.get(env, "both")
                    info["depends"] = sorted(str(d) for d in deps if d and str(d) not in
                                             ("minecraft", "java", "fabricloader", "quilt_loader"))[:20]
                    return info
            if "META-INF/mods.toml" in names or "META-INF/neoforge.mods.toml" in names:
                info["loader"] = "forge"
    except (OSError, zipfile.BadZipFile, ValueError, KeyError, AttributeError):
        pass
    return info


def installed_list(game_dir: str | Path | None = None) -> list[str]:
    """The contract's shape (server/agent_contract.py: set_aside's name must be one of these): the
    enabled mods' file names without ".jar", sorted. The details are installed_detail()."""
    root = Path(game_dir) if game_dir else default_game_dir()
    mods = root / "mods"
    if not mods.is_dir():
        return []
    names = sorted(e.name[:-4] for e in os.scandir(mods) if e.is_file() and e.name.endswith(".jar"))[:MAX_LISTED]
    return _scrub_value(names, private_names(root, root))  # names only: no jar is opened


def installed_detail(game_dir: str | Path | None = None) -> dict:
    """{"mods": [{file, id, version, side, depends, loader, enabled}], "shaderpacks": [...], "resourcepacks": [...]}"""
    root = Path(game_dir) if game_dir else default_game_dir()
    out: dict = {"mods": [], "shaderpacks": [], "resourcepacks": [], "more": 0}
    mods = root / "mods"
    if mods.is_dir():
        files = sorted(p for p in mods.iterdir() if p.is_file() and (p.name.endswith(".jar")
                                                                       or p.name.endswith(".jar.disabled")))
        out["more"] += max(0, len(files) - MAX_LISTED)
        for p in files[:MAX_LISTED]:
            out["mods"].append({"file": p.name, **jar_info(p), "enabled": p.name.endswith(".jar")})
    for folder in ("shaderpacks", "resourcepacks"):
        d = root / folder
        if d.is_dir():
            names = sorted(p.name for p in d.iterdir() if not p.name.startswith("."))
            out[folder] = names[:MAX_LISTED]
            out["more"] += max(0, len(names) - MAX_LISTED)
    return _scrub_value(out, private_names(root, root))


# --------------------------------------------------------------------------- crash_summary

_LOG_FAIL_MARKS = ("Incompatible mods found", "Incompatible mod set", "Mod resolution failed",
                   "Mod resolution encountered", "---- Minecraft Crash Report ----",
                   "Exception in thread \"main\"", "Failed to start Minecraft", "Could not execute entrypoint")


def _tail_text(path: Path) -> str:
    with open(path, "rb") as f:
        size = path.stat().st_size
        if size > MAX_TEXT_READ:
            f.seek(size - MAX_TEXT_READ)
        return f.read().decode("utf-8", errors="replace")


def _report_excerpt(text: str) -> str:
    """The head of a crash report up to its System Details (that block is the PC, the JVM flags and
    paths), plus any "Suspected Mod" lines."""
    head = text.split("-- System Details --", 1)[0]
    lines = [ln.rstrip() for ln in head.splitlines() if ln.strip() and not ln.startswith("// ")]
    suspects = [ln.strip() for ln in text.splitlines() if "Suspected Mod" in ln]
    keep = lines[:SUMMARY_LINES] + [s for s in suspects if s not in lines[:SUMMARY_LINES]]
    return "\n".join(keep)[:SUMMARY_CHARS]


def _log_excerpt(text: str) -> str | None:
    """The block around the LAST load failure in latest.log, or None when it shows none."""
    lines = text.splitlines()
    last = max((i for i, ln in enumerate(lines) if any(m in ln for m in _LOG_FAIL_MARKS)), default=None)
    if last is None:
        return None
    return "\n".join(ln.rstrip() for ln in lines[max(0, last - 3): last + SUMMARY_LINES] if ln.strip())[:SUMMARY_CHARS]


def crash_summary(game_dir: str | Path | None = None, *, now: float | None = None) -> dict:
    """The newest of: a crash report in crash-reports/, a failed load in logs/latest.log.
    {"found": False} when there is none. The text is scrubbed before it is returned."""
    root = Path(game_dir) if game_dir else default_game_dir()
    now = time.time() if now is None else now
    candidates: list[tuple[float, str, Path]] = []
    reports = root / "crash-reports"
    if reports.is_dir():
        candidates += [(p.stat().st_mtime, "crash-report", p) for p in reports.glob("crash-*.txt") if p.is_file()]
    log = root / "logs" / "latest.log"
    if log.is_file():
        candidates.append((log.stat().st_mtime, "latest.log", log))
    for mtime, source, path in sorted(candidates, key=lambda c: c[0], reverse=True):
        try:
            text = _tail_text(path)
        except OSError:
            continue
        excerpt = _report_excerpt(text) if source == "crash-report" else _log_excerpt(text)
        if not excerpt:
            continue
        names = private_names(root, root, extra_text=text)
        return {"found": True, "source": source, "minutes_ago": max(0, int((now - mtime) // 60)),
                "text": scrub(excerpt, names)}
    return {"found": False}


# --------------------------------------------------------------------------- pc_specs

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
                        private_names())


READ_TOOLS = {"game_info": game_info, "installed_list": installed_list, "crash_summary": crash_summary,
              "pc_specs": pc_specs}
