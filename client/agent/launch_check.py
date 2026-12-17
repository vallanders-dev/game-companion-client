"""Verify (plan item A6): open the game to the main menu, see whether it gets there or crashes,
then close it. Ombri says "pronto" only after this passes.

The game is started the way the official launcher starts it - the version's own JSON (and the one
it inherits from), its libraries, the profile's memory flags, the runtime the launcher downloaded -
but signed in as nobody ("Ombri", an empty token): the title screen comes up without the player's
account, so nothing of the player's session is read or used. It writes the game's normal files
(logs/latest.log, options.txt on exit) like any start would.

  announce(line)   called with a code-made line (pt/en/es) BEFORE any window opens (player rule 7)
  result           {"main_menu": bool, "result": ok | crash | mod_error | timeout | no_version |
                    no_java | game_running | start_failed, "seconds": n, "crash": pc_read summary}

Success = the log shows the game finished loading its resources (the sound engine started and the
block atlas was built - both happen on the way to the title screen), the process is still alive
`settle_s` later, and no load-failure mark appeared. A crash report written during the run, a
process that exits, or Fabric's "Incompatible mods" block = failure. The game is then closed the
polite way (WM_CLOSE to its window, so it saves options as it always does), then terminated.

Everything that touches the system (spawn, close, the clock) is a parameter: the harness drives
this with a fake game on a scratch folder. No path is bound at import.
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

from client.agent import pc_read
from client.proc import NO_WINDOW

ANNOUNCE = {
    "pt": "Vou abrir o Minecraft até o menu pra conferir se tá tudo certo, e fecho sozinho em seguida.",
    "en": "I'll open Minecraft to the main menu to check everything works, then close it myself.",
    "es": "Voy a abrir Minecraft hasta el menú para comprobar que todo funciona y lo cierro yo solo.",
}
MENU_MARKS = ("Sound engine started", "Created: ")  # "Created: 1024x512x4 minecraft:textures/atlas/blocks.png-atlas"
FAIL_MARKS = pc_read._LOG_FAIL_MARKS
OFFLINE_NAME = "Ombri"
TIMEOUT_S = 240
SETTLE_S = 10
CLOSE_WAIT_S = 30
_VAR_RE = re.compile(r"\$\{([a-zA-Z_]+)\}")


# --------------------------------------------------------------------------- the version JSON

def _rule_ok(rules: list | None, features: dict | None = None) -> bool:
    """The launcher's rule check: the last matching rule's action wins; no rules = allowed."""
    if not rules:
        return True
    allowed = False
    os_name = {"win32": "windows", "darwin": "osx"}.get(sys.platform, "linux")
    win_version = tuple(int(x) for x in re.findall(r"\d+", platform.version())[:3]) if os_name == "windows" else ()
    for rule in rules:
        match = True
        o = rule.get("os") or {}
        if o.get("name") and o["name"] != os_name:
            match = False
        if o.get("arch") and o["arch"] == "x86" and sys.maxsize > 2 ** 32:
            match = False
        rng = o.get("versionRange") or {}
        if match and rng and win_version:
            lo = tuple(int(x) for x in re.findall(r"\d+", rng.get("min", "0")))
            hi = tuple(int(x) for x in re.findall(r"\d+", rng.get("max", "999999")))
            match = lo <= win_version and (win_version < hi if "max" in rng else True)
        for feat, want in (rule.get("features") or {}).items():
            if bool((features or {}).get(feat)) != bool(want):
                match = False
        if match:
            allowed = rule.get("action") == "allow"
    return allowed


def _values(entry) -> list[str]:
    """One argument entry: a plain string, or {"rules", "value": str | list} (Mojang), or
    {"rules", "values": [...]} (TLauncher's merged files)."""
    if isinstance(entry, str):
        return [entry]
    if not isinstance(entry, dict) or not _rule_ok(entry.get("rules")):
        return []
    v = entry.get("value", entry.get("values", []))
    return [v] if isinstance(v, str) else [x for x in v if isinstance(x, str)]


def load_version(launcher_dir: Path, version_id: str) -> dict:
    """The version's JSON merged with everything it inherits from (child first, like the launcher)."""
    chain: list[dict] = []
    vid = version_id
    while vid and len(chain) < 5:
        path = launcher_dir / "versions" / vid / f"{vid}.json"
        if not re.fullmatch(r"[\w.\-+ ]{1,100}", vid) or not path.is_file():
            raise FileNotFoundError(vid)
        doc = json.loads(path.read_text(encoding="utf-8"))
        chain.append(doc)
        vid = doc.get("inheritsFrom")
    merged: dict = {"id": version_id, "libraries": [], "arguments": {"game": [], "jvm": [], "default-user-jvm": []}}
    for doc in reversed(chain):  # the root first; children override and append
        for key in ("mainClass", "assetIndex", "assets", "javaVersion", "type", "minecraftArguments"):
            if key in doc:
                merged[key] = doc[key]
        args = doc.get("arguments") or {}
        for key in ("game", "jvm"):
            merged["arguments"][key] = merged["arguments"][key] + list(args.get(key) or [])
        dj = args.get("default-user-jvm") or args.get("default_user_jvm") or doc.get("arguments", {}).get("default_user_jvm")
        if dj:
            merged["arguments"]["default-user-jvm"] = list(dj)
    seen = set()
    for doc in chain:  # child's libraries win over the parent's same group:artifact
        for lib in doc.get("libraries") or []:
            parts = str(lib.get("name", "")).split(":")
            key = (parts[0], parts[1], parts[3] if len(parts) > 3 else "") if len(parts) >= 3 else (lib.get("name"),)
            if key in seen:
                continue
            seen.add(key)
            merged["libraries"].append(lib)
    tl = launcher_dir / "versions" / version_id / "TLauncherAdditional.json"
    jar_id = chain[0].get("jar") or chain[-1].get("id") or version_id
    if (launcher_dir / "versions" / version_id / f"{version_id}.jar").is_file():
        jar_id = version_id
    elif tl.is_file():
        try:
            jar_id = json.loads(tl.read_text(encoding="utf-8")).get("jar") or jar_id
        except ValueError:
            pass
    merged["jar"] = jar_id
    return merged


def _maven_path(name: str) -> str | None:
    parts = name.split(":")
    if len(parts) < 3:
        return None
    group, artifact, version = parts[0], parts[1], parts[2]
    classifier = f"-{parts[3]}" if len(parts) > 3 else ""
    ext = "jar"
    if "@" in version:
        version, ext = version.split("@", 1)
    return f"{group.replace('.', '/')}/{artifact}/{version}/{artifact}-{version}{classifier}.{ext}"


def classpath(launcher_dir: Path, version: dict, natives_dir: Path) -> list[Path]:
    """Every library jar this OS needs, then the game's own jar. Old-style native jars (before 1.19)
    are extracted into `natives_dir`; newer ones sit on the classpath and LWJGL unpacks them."""
    libs = launcher_dir / "libraries"
    out: list[Path] = []
    os_key = {"win32": "windows", "darwin": "osx"}.get(sys.platform, "linux")
    for lib in version["libraries"]:
        if not _rule_ok(lib.get("rules")):
            continue
        downloads = lib.get("downloads") or {}
        natives = (lib.get("natives") or {}).get(os_key)
        if natives:
            classifier = natives.replace("${arch}", "64")
            art = (downloads.get("classifiers") or {}).get(classifier) or {}
            rel = art.get("path") or _maven_path(f"{lib['name']}:{classifier}")
            if rel and (libs / rel).is_file():
                with zipfile.ZipFile(libs / rel) as z:
                    for member in z.namelist():
                        if member.endswith((".dll", ".so", ".dylib", ".jnilib")) and "/" not in member.strip("/"):
                            (natives_dir / Path(member).name).write_bytes(z.read(member))
            if not downloads.get("artifact"):
                continue
        rel = (downloads.get("artifact") or {}).get("path") or _maven_path(str(lib.get("name", "")))
        if rel and (libs / rel).is_file() and (libs / rel) not in out:
            out.append(libs / rel)
    jar = launcher_dir / "versions" / version["jar"] / f"{version['jar']}.jar"
    out.append(jar)
    return out


def find_java(launcher_dir: Path, component: str | None) -> Path | None:
    """The runtime the official launcher downloaded for this version (its own folder or the Store
    launcher's cache); None when it is not there - never a guessed system Java."""
    comp = component or "jre-legacy"
    exe = "javaw.exe" if sys.platform == "win32" else "java"
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    bases = [launcher_dir / "runtime",
             local / "Packages" / "Microsoft.4297127D64EC6_8wekyb3d8bbwe" / "LocalCache" / "Local" / "runtime"]
    for base in bases:
        for cand in sorted(base.glob(f"{comp}/*/{comp}/bin/{exe}")):
            if cand.is_file():
                return cand
    return None


def profile_java_args(launcher_dir: Path, version_id: str) -> str | None:
    """javaArgs of the launcher profile that plays `version_id` (the most recently used one)."""
    for p in pc_read.read_profiles(launcher_dir):
        if pc_read.resolve_version_id(launcher_dir, p) == version_id and p["java_args"]:
            return str(p["java_args"])
    return None


def build_command(game_dir: Path, launcher_dir: Path, version_id: str, natives_dir: Path,
                  java: Path) -> list[str]:
    """The full command line, every ${...} filled; ValueError when one is left."""
    version = load_version(launcher_dir, version_id)
    cp = classpath(launcher_dir, version, natives_dir)
    asset_index = (version.get("assetIndex") or {}).get("id") or version.get("assets") or ""
    values = {
        "auth_player_name": OFFLINE_NAME, "version_name": version_id, "game_directory": str(game_dir),
        "assets_root": str(launcher_dir / "assets"), "game_assets": str(launcher_dir / "assets" / "virtual" / "legacy"),
        "assets_index_name": asset_index, "auth_uuid": "0" * 32, "auth_access_token": "0", "auth_session": "0",
        "clientid": "0", "auth_xuid": "0", "user_type": "msa", "user_properties": "{}",
        "version_type": str(version.get("type") or "release"), "natives_directory": str(natives_dir),
        "launcher_name": "ombri-check", "launcher_version": "1", "classpath": os.pathsep.join(str(p) for p in cp),
        "classpath_separator": os.pathsep, "library_directory": str(launcher_dir / "libraries"),
    }

    def fill(arg: str) -> str:
        return _VAR_RE.sub(lambda m: values.get(m.group(1), m.group(0)), arg)

    args = version.get("arguments") or {}
    memory = profile_java_args(launcher_dir, version_id)
    mem_args = memory.split() if memory else [v for e in args.get("default-user-jvm") or [] for v in _values(e)]
    if not mem_args:
        mem_args = ["-Xmx2G"]
    if args.get("jvm"):
        jvm = [v for e in args["jvm"] for v in _values(e)]
    else:
        jvm = ["-Djava.library.path=${natives_directory}", "-cp", "${classpath}"]
    if args.get("game"):
        game = [v for e in args["game"] for v in _values(e)]
    else:
        game = str(version.get("minecraftArguments") or "").split()
    argv = [str(java), *mem_args, *(fill(a) for a in jvm), str(version["mainClass"]), *(fill(a) for a in game)]
    left = [a for a in argv if _VAR_RE.search(a)]
    if left:
        raise ValueError(f"unfilled: {left[:3]}")
    return argv


# --------------------------------------------------------------------------- run, watch, close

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


# client/gamepad.py sets these for Ombri's own process (a controller needs no window). Minecraft 26.3+ runs on SDL
# too: with the "dummy" video driver inherited it can't open a window, and a good repair read as a failed one.
_OWN_ENV = ("SDL_VIDEODRIVER", "SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", "PYGAME_HIDE_SUPPORT_PROMPT")


def _game_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k.upper() not in _OWN_ENV}


def _spawn(argv: list[str], cwd: Path):
    return subprocess.Popen(argv, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, creationflags=NO_WINDOW, env=_game_env())


def _read_since(path: Path, start: float) -> str:
    try:
        if path.stat().st_mtime < start - 1:
            return ""  # the previous run's log (the game rotates it on start)
        return pc_read._tail_text(path)
    except OSError:
        return ""


def _new_crash_report(game_dir: Path, start: float) -> bool:
    folder = game_dir / "crash-reports"
    return folder.is_dir() and any(p.stat().st_mtime >= start - 1 for p in folder.glob("crash-*.txt"))


def launch_check(game_dir: str | Path, version_id: str | None = None, *, announce, language: str = "pt",
                 launcher_dir: str | Path | None = None, running_check=None, spawn=None, close=None,
                 java: str | Path | None = None, timeout_s: float = TIMEOUT_S, settle_s: float = SETTLE_S,
                 poll_s: float = 0.5, clock=time.monotonic, wall=time.time, sleep=time.sleep) -> dict:
    """Open, watch, close. `version_id`: None = the profile the player used last."""
    root = Path(game_dir).resolve()
    ldir = Path(launcher_dir).resolve() if launcher_dir else (
        root if (root / "launcher_profiles.json").is_file() else pc_read.default_launcher_dir())
    started = clock()

    def result(kind: str, ok: bool = False, crash: dict | None = None) -> dict:
        return {"main_menu": ok, "result": kind, "seconds": int(clock() - started), "crash": crash}

    game_open, _launcher_open = running_check() if running_check else pc_read.minecraft_running()
    if game_open:
        return result("game_running")
    if version_id is None:
        profiles = pc_read.read_profiles(ldir)
        version_id = pc_read.resolve_version_id(ldir, profiles[0]) if profiles else None
    if not version_id:
        return result("no_version")
    try:
        version = load_version(ldir, version_id)
    except (FileNotFoundError, ValueError, OSError):
        return result("no_version")
    java_path = Path(java) if java else find_java(ldir, (version.get("javaVersion") or {}).get("component"))
    if java_path is None:
        return result("no_java")
    natives = Path(tempfile.mkdtemp(prefix="ombri-natives-")).resolve()
    assert Path(tempfile.gettempdir()).resolve() in natives.parents, natives
    try:
        try:
            argv = build_command(root, ldir, version_id, natives, java_path)
        except (ValueError, KeyError, OSError, zipfile.BadZipFile):
            return result("no_version")
        announce(ANNOUNCE.get(language, ANNOUNCE["pt"]))  # before any window opens
        start_wall = wall()
        try:
            proc = (spawn or _spawn)(argv, root)
        except OSError:
            return result("start_failed")
        log = root / "logs" / "latest.log"
        menu_at = None
        outcome = "timeout"
        try:
            while clock() - started < timeout_s:
                text = _read_since(log, start_wall)
                if any(m in text for m in FAIL_MARKS):
                    outcome = "mod_error" if ("Incompatible mod" in text or "Mod resolution" in text) else "crash"
                    break
                if _new_crash_report(root, start_wall):
                    outcome = "crash"
                    break
                if proc.poll() is not None:
                    outcome = "crash"
                    break
                if menu_at is None and all(m in text for m in MENU_MARKS):
                    menu_at = clock()
                if menu_at is not None and clock() - menu_at >= settle_s:
                    outcome = "ok"
                    break
                sleep(poll_s)
        finally:
            (close or close_game)(proc)
        if outcome == "ok":
            return result("ok", ok=True)
        summary = pc_read.crash_summary(root)
        return result(outcome, crash=summary if summary.get("found") else None)
    finally:
        shutil.rmtree(natives, ignore_errors=True)  # our own temp folder, proven above
