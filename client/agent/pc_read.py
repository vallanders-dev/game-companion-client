"""Read tools the agent runs on the player's PC (plan item A4). Pure reads: nothing is written,
nothing is stored, and every result is scrubbed of user folders, the Windows user name, the
computer name, the player's Minecraft name(s), tokens, ids and IP addresses before it is returned
(it is sent to the server as an `agent_pc_result`).

  game_info(game_dir, launcher_dir)   loader, version, running?, launcher kind, closed-list options,
                                      launcher RAM of the profile the player last used
  installed_list(game_dir)            mods (id, version, side, dependencies), shader and resource packs
  crash_summary(game_dir)             the newest crash report or a failed load in logs/latest.log
  pc_specs()                          RAM, GPU(s), CPU cores

One action lives here too, for the change phase only: close_error_windows() closes Fabric's own error window
(what is left of a crash) before a repair (owner, 2026-12-18: results first).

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
from client.agent import pc_base
from client.agent.pc_base import (  # noqa: F401 - the base's, used here and by the harnesses under these names
    MAX_TEXT_READ, _gpus, _scrub_value, _tail_text, _total_ram_gb, _windows_processes, pc_specs, ram_gb_from_bytes, scrub)

FOLDERS = ("mods", "shaderpacks", "resourcepacks")
# The loaders this app can enable a shader pack on (changes.SHADER_CONFIG has each one's settings file). The server
# reads it in game_info: an app that does not say "forge" keeps the Fabric-or-NeoForge wall there (2026-12-24).
SHADER_LOADERS = ("fabric", "neoforge", "forge")
# Old Forge ports of Sodium, by the id inside the jar. Embeddium takes their place and the two together stop the game
# (live, 2026-12-27). They only draw the game (no block, item or world data), but their file says "both sides", so
# changes.set_aside knows them by name. game_info tells the server this app can (`swaps_renderers`).
SWAPPED_RENDERERS = frozenset({"rubidium", "magnesium"})
MAX_LISTED = 400                 # files per folder (a bigger folder: the rest are counted, not read)
MAX_MOD_JSON = 256 * 1024        # fabric.mod.json is a few KB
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
OFFICIAL_LAUNCHER_EXES, OFFICIAL_LAUNCHER_TITLE = ("minecraftlauncher.exe", "minecraft.exe"), "Minecraft Launcher"
LAUNCHER_EXES = ("minecraftlauncher.exe", "minecraft.exe", "tlauncher.exe")
ACCOUNT_FILES = ("launcher_accounts.json", "launcher_accounts_microsoft_store.json", "TlauncherProfiles.json",
                 "tlauncher_profiles.json", "launcher_msa_credentials.bin", "launcher_msa_credentials_microsoft_store.bin",
                 "launcher_entitlements.json", "launcher_entitlements_microsoft_store.json")
_ACCOUNT_KEYS = {"".join(c for c in n.lower() if c.isalnum()) for n in ACCOUNT_FILES}


def is_account_file(name: str) -> bool:
    """`name` is one of the launchers' account files, whatever its case, "_" or "-" (TlauncherProfiles.json is also
    written tlauncher_profiles.json) and whatever Windows ignores at the end of a name (dots, spaces, ":stream")."""
    base = str(name).split(":", 1)[0].rstrip(". ")
    return "".join(c for c in base.lower() if c.isalnum()) in _ACCOUNT_KEYS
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
    names: set[str] = pc_base.windows_names()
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


# --------------------------------------------------------------------------- running?


ERROR_TITLE = "Fabric Loader"  # Fabric's own error window ("Incompatible mods found!"): the game crashed


def is_error_window(exe: str, title: str) -> bool:
    return exe in GAME_EXES and title.startswith(ERROR_TITLE)


def only_error_window(processes=None) -> bool:
    """Fabric's error window is up and no real game window is: the game already crashed, and that window is
    what is left of it (owner, 2026-12-17: the repair refused while it was open). `processes` as below."""
    procs = _windows_processes() if processes is None else processes
    return (any(is_error_window(exe, title) for exe, title in procs)
            and not any(exe in GAME_EXES and title.startswith("Minecraft") for exe, title in procs))


def close_error_windows(wait_s: float = 15.0, *, processes=None, close=None, sleep=time.sleep,
                        clock=time.monotonic) -> bool:
    """Closes Fabric's error window the way its Exit does (WM_CLOSE), when it is ALL that is left of the game,
    and waits for the crashed Java to let go of the mods. A real game window is never touched. True when no
    game is up any more (nothing was there counts too). `processes` (a callable giving (exe, title) pairs) and
    `close` (called once) are for a harness. Needs no yes: it blocks the fix and is only the crash's leftover."""
    look = processes or _windows_processes
    if not only_error_window(look()):
        return not minecraft_running(look())[0]
    if close is not None:
        close()
    elif sys.platform == "win32":
        pc_base.close_windows(ERROR_TITLE, GAME_EXES)  # as its X / Exit
    end = clock() + wait_s
    while clock() < end:
        if not minecraft_running(look())[0]:
            # Fabric's forked window quits first; the game's own Java (no window, it holds the jars) right after
            while processes is None and clock() < end and _fabric_java_alive():
                sleep(0.25)
            return True
        sleep(0.25)
    return False


def _fabric_java_alive() -> bool:
    """A Java process of a Fabric game is still running (the crashed one, with no window left)."""
    try:
        import psutil
    except ImportError:
        return False
    for p in psutil.process_iter(["name"]):
        try:
            if (p.info["name"] or "").lower() in GAME_EXES and any(
                    "net.fabricmc.loader" in a for a in p.cmdline()):
                return True
        except Exception:  # noqa: BLE001 - gone / not ours to read
            continue
    return False


def minecraft_running(processes=None) -> tuple[bool, bool]:
    """(the Java game is open, a launcher is open). `processes`: (exe, title) pairs, for a test.
    Fabric's error window counts as the game here (the crashed Java holds the mod jars until it closes);
    `only_error_window` tells the two apart."""
    procs = _windows_processes() if processes is None else processes
    game = any(exe in GAME_EXES and (title.startswith("Minecraft") or title.startswith(ERROR_TITLE))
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


_LIB_LOADERS = (("net.neoforged:neoforge:", "neoforge"), ("net.minecraftforge:forge:", "forge"),
                ("net.fabricmc:fabric-loader:", "fabric"), ("org.quiltmc:quilt-loader:", "quilt"))


def version_facts(launcher_dir: Path, version_id: str) -> tuple[str | None, str | None]:
    """(loader, game version) of a launcher version. The id says it for the usual names ("fabric-loader-0.19.5-26.3",
    "1.21.1-forge-52.0.40"); a renamed one ("ttt", "Mods local": the owner's Forge profiles, 2026-12-20) is read from
    its own JSON: the loader's library ("net.minecraftforge:forge:26.4.1-68.0.1") and inheritsFrom. Loader None =
    vanilla or unknown."""
    loader, version = game_context.loader_from_id(version_id), game_context.java_version_from_id(version_id)
    vid, depth = version_id, 0
    while vid and (loader is None or version is None) and depth < 5:
        if not re.fullmatch(r"[\w.\-+ ]{1,100}", vid):
            break
        try:
            doc = json.loads((launcher_dir / "versions" / vid / f"{vid}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            break
        if not isinstance(doc, dict):
            break
        for lib in doc.get("libraries") or []:
            name = str(lib.get("name") or "") if isinstance(lib, dict) else ""
            for prefix, kind in _LIB_LOADERS:
                if name.startswith(prefix):
                    loader = loader or kind
                    if kind == "forge" and version is None:  # forge:<game>-<forge>[:classifier]
                        version = game_context.java_version_from_id(name[len(prefix):].split(":")[0].split("-")[0])
        parent = doc.get("inheritsFrom")
        if version is None and isinstance(parent, str):
            version = game_context.java_version_from_id(parent)
        vid, depth = parent if isinstance(parent, str) else None, depth + 1
    return loader, version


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


def launcher_clash(launcher_dir: Path, profiles: list[dict]) -> bool:
    """True when the player's last try was in the official launcher and it cannot open that version because
    TLauncher rewrote its file ("Unable to prepare assets for download", 2026-12-17): the argument entries say
    "values" where Mojang has "value", so the official launcher drops the whole version before any mod loads.
    Every check must hold, else False. Nothing is written, and launcher_log.txt is never opened: only its date
    is read, because that file is the official launcher's alone (a TLauncher-only player has the same version
    file, and it works there). `profiles`: read_profiles()'s, with "resolved" filled."""
    if not profiles:
        return False
    last, vid = profiles[0], profiles[0].get("resolved") or ""
    folder = last.get("game_dir")
    if not re.fullmatch(r"[\w.\-+ ]{1,100}", vid) or game_context.loader_from_id(vid) != "fabric":
        return False  # the way out told to the player was only proven for Fabric
    if isinstance(folder, str) and folder.strip() and not last_played._same_dir(folder, launcher_dir):
        return False  # Fabric's installer makes an entry on .minecraft: another folder's worlds would be missing
    tried = last_played._when(last["last_used"])
    version_dir = launcher_dir / "versions" / vid
    try:
        if not tried or (launcher_dir / "launcher_log.txt").stat().st_mtime < tried - last_played.CLOCK_SLACK_S:
            return False  # an entry Fabric's installer dated, or the official launcher not used since
        log = last_played.read_log(launcher_dir)
        if log and log["started"] >= tried:
            return False  # the game did start after that try: this crash is another one
        if not ((version_dir / "TLauncherAdditional.json").is_file()
                or (launcher_dir / "TlauncherProfiles.json").is_file()):
            return False
        args = json.loads((version_dir / f"{vid}.json").read_text(encoding="utf-8")).get("arguments")
    except (OSError, ValueError, AttributeError):
        return False
    return isinstance(args, dict) and any(isinstance(e, dict) and "values" in e and "value" not in e
                                          for part in args.values() if isinstance(part, list) for e in part)


FABRIC_MAVEN = "https://maven.fabricmc.net/"


def clean_version(launcher_dir: Path, vid: str) -> dict | None:
    """The version file as Fabric's installer writes it, made from the copy TLauncher rewrote (owner, 2026-12-18:
    Ombri repairs it). TLauncher merges Minecraft's own file in and spells "value" as "values": what is Minecraft's
    goes out, what is left (Fabric's libraries, the entry's own Java options, like Iris's mods folder) stays, and the
    file inherits from Minecraft's again. No download. None when anything is not exactly as expected."""
    def flat(entries) -> list[str]:
        out: list[str] = []
        for e in entries or []:
            v = e.get("value", e.get("values")) if isinstance(e, dict) else e
            out += [v] if isinstance(v, str) else [str(x) for x in v or []]
        return out
    base = game_context.java_version_from_id(vid)
    if not base or not re.fullmatch(r"[\w.\-+ ]{1,100}", vid):
        return None
    try:
        doc, mc = (json.loads((launcher_dir / "versions" / v / f"{v}.json").read_text(encoding="utf-8")) for v in (vid, base))
        if mc.get("inheritsFrom") or '"values"' in json.dumps(mc["arguments"]) or not mc["libraries"]:
            return None  # Minecraft's own file was rewritten too
        ours = {lib["name"] for lib in mc["libraries"]}
        libs = [{"name": lib["name"], "url": FABRIC_MAVEN} for lib in doc["libraries"]
                if lib["name"] not in ours and lib.get("url") == FABRIC_MAVEN]
        names = " ".join(lib["name"] for lib in libs)
        if "net.fabricmc:fabric-loader:" not in names or "net.fabricmc:sponge-mixin:" not in names \
                or not str(doc["mainClass"]).startswith("net.fabricmc.") or doc.get("id") != vid:
            return None
        args = {}
        for part in ("game", "jvm"):
            known = set(flat(mc["arguments"].get(part)))
            args[part] = [a for a in flat(doc["arguments"].get(part)) if a not in known]
        return {"id": vid, "inheritsFrom": base, "releaseTime": doc["releaseTime"], "time": doc["time"],
                "type": doc.get("type") or "release", "mainClass": doc["mainClass"], "arguments": args, "libraries": libs}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def official_launcher_up(processes=None) -> bool:
    procs = _windows_processes() if processes is None else processes
    return any(exe in OFFICIAL_LAUNCHER_EXES and title.startswith(OFFICIAL_LAUNCHER_TITLE) for exe, title in procs)


def close_official_launcher(wait_s: float = 15.0, *, processes=None, close=None, sleep=time.sleep, clock=time.monotonic) -> bool:
    """The official launcher closed as its own X does: it keeps its files in memory and writes them back when it
    closes. Ombri opens it again after a repair that worked. Never TLauncher, never the game. True when it is gone."""
    look = processes or _windows_processes
    if not official_launcher_up(look()):
        return True
    (close or (lambda: pc_base.close_windows(OFFICIAL_LAUNCHER_TITLE, OFFICIAL_LAUNCHER_EXES)))()
    end = clock() + wait_s
    while clock() < end:
        if not official_launcher_up(look()):
            sleep(1.0)  # its last write
            return True
        sleep(0.3)
    return False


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
    procs = None if running is not None else _windows_processes()
    game_open, launcher_open = running if running is not None else minecraft_running(procs)
    crashed = procs is not None and only_error_window(procs)
    if crashed:
        game_open = False  # Fabric's error window: the game crashed; the repair closes it after the yes
    profiles = read_profiles(ldir)
    for p in profiles:
        p["resolved"] = resolve_version_id(ldir, p)
    current = profiles[0] if profiles else None
    version_id = current["resolved"] if current else ""
    options = read_options(root)
    mods_dir = root / "mods"
    kind = launcher_kind(root)
    ram = (ram_gb_of(current["java_args"]) or default_ram_gb(ldir, version_id)) if current else None
    loader, game_version = version_facts(ldir, version_id) if version_id else (None, None)
    info = {
        "edition": "java",
        "found": root.is_dir() and ((root / "options.txt").is_file() or (root / "versions").is_dir()),
        "launchers_found": launchers_found(root),
        "loader": loader or ("vanilla" if version_id else None),
        "version": game_version,
        "shader_loaders": list(SHADER_LOADERS),
        "swaps_renderers": True,
        "running": bool(game_open),
        "launcher_open": bool(launcher_open),
        **({"error_window": True} if crashed else {}),
        "options": {k: options[k] for k in OPTION_RULES if k in options},
        "profile": profile_handle(current["key"]) if current else None,
        "launcher_ram_gb": ram,
        # the effective -Xmx only (the contract's card line reads it); never the raw javaArgs (paths)
        "java_args": f"-Xmx{int(ram)}G" if ram and float(ram).is_integer() else None,
        "launcher_ram_set": bool(current and ram_gb_of(current["java_args"])),
        "profiles": [{"profile": profile_handle(p["key"]),
                      "loader": version_facts(ldir, p["resolved"])[0] or ("vanilla" if p["resolved"] else None),
                      "version": version_facts(ldir, p["resolved"])[1],
                      "ram_gb": ram_gb_of(p["java_args"]) or default_ram_gb(ldir, p["resolved"])}
                     for p in profiles[:5]],
        "mod_count": sum(1 for _ in mods_dir.glob("*.jar")) if mods_dir.is_dir() else 0,
    }
    if launcher_clash(ldir, profiles):
        info["launcher_clash"] = True  # only when sure
        if clean_version(ldir, profiles[0]["resolved"]) is not None:
            info["launcher_clash_fix"] = True  # Ombri can repair it (repair_version); else the server says the way out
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


def _forge_toml(text: str) -> dict:
    """id, version, side, depends and the minecraft range of a Forge/NeoForge mods.toml; {} when it won't parse."""
    import tomllib  # noqa: PLC0415
    try:
        doc = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, ValueError):
        return {}
    mods = doc.get("mods") if isinstance(doc.get("mods"), list) else []
    first = mods[0] if mods and isinstance(mods[0], dict) else {}
    mod_id = first.get("modId") if isinstance(first.get("modId"), str) else None
    deps = (doc.get("dependencies") or {}).get(mod_id, []) if isinstance(doc.get("dependencies"), dict) else []
    deps = [d for d in deps if isinstance(d, dict)] if isinstance(deps, list) else []
    mc = next((d.get("versionRange") for d in deps if d.get("modId") == "minecraft"), None)
    need = [str(d.get("modId")) for d in deps if d.get("modId") not in ("minecraft", "forge", "neoforge", None)
            and (d.get("mandatory") is True or str(d.get("type", "")).lower() == "required")]
    sides = {str(d.get("side", "")).upper() for d in deps if d.get("modId") in ("minecraft", "forge", "neoforge")}
    version = first.get("version") if isinstance(first.get("version"), str) else None
    return {"id": mod_id, "version": None if version and "${" in version else version,
            "side": "client" if sides == {"CLIENT"} else ("server" if sides == {"SERVER"} else "both"),
            "depends": sorted(need)[:20], "minecraft": mc if isinstance(mc, str) else None}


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
            for member, loader in (("META-INF/neoforge.mods.toml", "neoforge"), ("META-INF/mods.toml", "forge")):
                if member in names:
                    info["loader"] = loader
                    if z.getinfo(member).file_size <= MAX_MOD_JSON:
                        info.update(_forge_toml(z.read(member).decode("utf-8", errors="replace")))
                    return info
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
                   "Exception in thread \"main\"", "Failed to start Minecraft", "Could not execute entrypoint",
                   # Forge / NeoForge (real Forge 26.3, 2026-12-20): a missing mod, then its own crash report
                   "Missing or unsupported mandatory dependencies", "Mod Loading has failed")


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


READ_TOOLS = {"game_info": game_info, "installed_list": installed_list, "crash_summary": crash_summary,
              "pc_specs": pc_specs}
