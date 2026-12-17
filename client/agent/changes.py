"""Change tools the agent runs on the player's PC after the yes (plan item A5). Each goes through a
`journal.Journal` (recorded first, done atomically, undo byte-for-byte) and each refuses by code
what is outside its closed list, even when the plan asks for it:

  install(j, plan)                    only the files a server-validated plan names, re-checked here
                                      by client/mod_install.check_plan() (Modrinth CDN, plain names,
                                      SHA-512 + size, the three folders); all downloads first, then
                                      every file renamed into place; a file in the way is moved aside
  set_aside(j, folder, filename)      into <folder>/.ombri-antigos/, never deleted; a mod only when its
                                      own fabric.mod.json says it is client-side (a content mod taken
                                      out can cost blocks in a world: R1 - the player decides those)
  set_option(j, key, value)           options.txt, keys and ranges from pc_read.OPTION_RULES only
  set_launcher_ram(j, gb, ...)        the profile's -Xmx, 2 GB .. min(8, half the PC's RAM)

A download that fails (the internet drops, a hash mismatch) rolls the WHOLE task back - every
earlier step too - and raises NetworkDown: no half file, the game exactly as before.

Results hold counts and file names, never a folder.
"""
from __future__ import annotations

import hashlib
import json
import re
import urllib.parse
from pathlib import Path

from client import mod_install
from client.agent import pc_read
from client.agent.journal import OLD_DIR, Journal, Refused

FOLDERS = mod_install.FOLDERS
RAM_MIN_GB, RAM_MAX_GB = 2, 8
# what the official launcher runs with when a profile has no javaArgs; kept when only -Xmx is set
LAUNCHER_DEFAULT_ARGS = ("-Xmx{gb}G -XX:+UnlockExperimentalVMOptions -XX:+UseG1GC -XX:G1NewSizePercent=20 "
                         "-XX:G1ReservePercent=20 -XX:MaxGCPauseMillis=50 -XX:G1HeapRegionSize=32M")
_FILENAME_RE = re.compile(r"^[\w.+\-()\[\] ]{1,128}\.(?:jar|zip|jar\.disabled)$")


class TaskFailed(Exception):
    """A change step failed (a locked jar, the antivirus, a disk error, a bad Modrinth reply) and the
    WHOLE task was rolled back before this was raised. `rollback["complete"]` False = some of it
    could not go back: the player must not hear "seu jogo tá igual a antes"."""
    kind = "failed"

    def __init__(self, title: str, rollback: dict):
        super().__init__(title)
        self.title = title
        self.rollback = rollback

    @property
    def complete(self) -> bool:
        return bool(self.rollback.get("complete", not self.rollback.get("problems")))


class NetworkDown(TaskFailed):
    """A download or the Modrinth lookup failed (the internet dropped); task rolled back."""
    kind = "network"


def _abort(j: Journal, cls: type, title: str, err: BaseException):
    raise cls(title, j.rollback()) from err


def _rolls_back(fn):
    """A change tool that leaves no half task: Refused (nothing done by this step) and TaskFailed pass
    through; any other failure rolls the whole task back and becomes TaskFailed."""
    import functools

    @functools.wraps(fn)
    def wrapper(j: Journal, *args, **kwargs):
        try:
            return fn(j, *args, **kwargs)
        except (Refused, TaskFailed):
            raise
        except Exception as err:  # noqa: BLE001 - locked file, antivirus, disk full, a bad reply...
            _abort(j, TaskFailed, fn.__name__, err)
    return wrapper


# --------------------------------------------------------------------------- install

@_rolls_back
def install(j: Journal, plan: dict, *, fetch=None) -> dict:
    """Carry out the install steps of a validated plan. `fetch(url, to, size, sha512)` downloads one
    file (default: client/mod_install.download, read at call time; a harness passes a stub)."""
    j.guard()
    fetch = fetch or mod_install.download
    try:
        files = mod_install.check_plan(plan)
    except mod_install.InstallError as e:
        raise Refused("plan", str(e)) from None
    if plan.get("needs_loader") is not None:
        raise Refused("loader", "the agent installs no loader in the MVP")
    replaces: list[list[str]] = []
    for raw, f in zip(plan.get("files") or [], files):
        names = raw.get("replaces") or []
        if not isinstance(names, list) or not all(isinstance(n, str) and _FILENAME_RE.match(n) for n in names):
            raise Refused("plan", f"replaces of {f['filename']}")
        replaces.append(names)
    root = j.roots["game"]

    # 1. every download into a temp file next to its target: nothing is in place yet
    parts: list[Path] = []
    current = ""
    try:
        for f in files:
            current = f.get("title") or f["filename"]
            folder = root / f["folder"]
            folder.mkdir(exist_ok=True)
            part = folder / f".{f['filename']}.ombri-part"
            parts.append(part)
            fetch(f["url"], part, f["size"], f["sha512"])
    except Exception as err:  # noqa: BLE001 - any failed download: back to exactly before the task
        _drop(parts)
        _abort(j, NetworkDown, current, err)

    # 2. local renames only; any failure (a jar Windows holds, the antivirus): everything back
    written, moved, already = [], [], []
    try:
        _place_all(j, root, files, parts, replaces, written, moved, already)
    except Exception as err:  # noqa: BLE001
        _drop(parts)
        _abort(j, TaskFailed, "install", err)
    return {"ok": True, "tool": "install", "written": written, "moved_aside": moved, "already": already}


def _drop(parts: list[Path]) -> None:
    for part in parts:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass


def _place_all(j, root, files, parts, replaces, written, moved, already) -> None:
    for f, part, names in zip(files, parts, replaces):
        rel_folder = f["folder"]
        final = root / rel_folder / f["filename"]
        if final.exists() and hashlib.sha512(final.read_bytes()).hexdigest() == f["sha512"]:
            part.unlink(missing_ok=True)
            already.append(f["filename"])
            continue
        for name in names:
            if (root / rel_folder / name).is_file() and name != f["filename"]:
                j.move_aside("game", f"{rel_folder}/{name}")
                moved.append(name)
        if final.exists():
            j.move_aside("game", f"{rel_folder}/{f['filename']}")
            moved.append(f["filename"])
        j.place("game", part, f"{rel_folder}/{f['filename']}")
        written.append(f["filename"])


_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


@_rolls_back
def resolve_slug(j: Journal, slug: str, game_version: str, *, api=None) -> dict:
    """The one Modrinth file a contract step `install {slug}` means: the newest release (else the
    newest version) of that project for this game version and Fabric, its primary file; plus the
    older copies of the same mod in mods/ (by the jar's own id) to move aside. The server already
    checked `slug` against the curated list; the file is still re-checked by check_plan().
    A failed lookup is a network failure like a failed download: the task is rolled back."""
    j.guard()
    if not _SLUG_RE.match(slug or "") or not re.match(r"^[0-9][0-9A-Za-z._-]{0,31}$", game_version or ""):
        raise Refused("plan", "slug or game version")
    api = api or mod_install.http_json
    q = urllib.parse.urlencode({"loaders": json.dumps(["fabric"]), "game_versions": json.dumps([game_version])})
    try:
        versions = api(f"{mod_install.API}/project/{slug}/version?{q}")
    except Exception as err:  # noqa: BLE001 - offline / Modrinth down: back to before the task
        _abort(j, NetworkDown, slug, err)
    if not isinstance(versions, list) or not versions:
        raise Refused("no_version", f"{slug} for {game_version}")
    versions = [v for v in versions if isinstance(v, dict)]
    if not versions:
        raise ValueError("Modrinth reply")  # -> TaskFailed, rolled back
    chosen = next((v for v in versions if v.get("version_type") == "release"), versions[0])
    files = chosen.get("files") or []
    f = next((x for x in files if x.get("primary")), files[0] if files else None)
    if not f:
        raise Refused("no_version", slug)
    ids = {slug, slug.replace("-", "")}
    mods = j.roots["game"] / "mods"
    # only jars whose name carries the slug are opened (opening all 300 of a big folder costs seconds)
    keys = {i.lower() for i in ids}
    older = sorted(p.name for p in mods.glob("*.jar") if p.name != f.get("filename")
                   and any(k in p.name.lower().replace("-", "") or k in p.name.lower() for k in keys)
                   and pc_read.jar_info(p).get("id") in ids) if mods.is_dir() else []
    return {"url": f.get("url"), "filename": f.get("filename"), "size": f.get("size"),
            "sha512": (f.get("hashes") or {}).get("sha512"), "folder": "mods",
            "project_id": chosen.get("project_id"), "title": slug, "replaces": older}


# --------------------------------------------------------------------------- set_aside

@_rolls_back
def set_aside(j: Journal, folder: str, filename: str) -> dict:
    """Move one file out of mods / resourcepacks / shaderpacks into its .ombri-antigos."""
    j.guard()
    if folder not in FOLDERS or not _FILENAME_RE.match(filename or "") or ".." in filename:
        raise Refused("set_aside", "folder or name")
    path = j.roots["game"] / folder / filename
    if not path.is_file():
        raise Refused("missing", filename)
    if folder == "mods":
        side = pc_read.jar_info(path).get("side")
        if side != "client":
            raise Refused("not_client_side", f"{filename} is {side or 'unknown'}")
    j.move_aside("game", f"{folder}/{filename}")
    return {"ok": True, "tool": "set_aside", "moved_aside": [filename], "to": OLD_DIR}


# --------------------------------------------------------------------------- set_option

def check_option(key: str, value) -> str:
    """`value` as options.txt writes it, if `key` is on the closed list and `value` in its range."""
    rule = pc_read.OPTION_RULES.get(key)
    if rule is None:
        raise Refused("option", f"{key} is not on the list")
    kind = rule[0]
    text = str(value).strip().lower()
    if kind == "bool":
        if text not in ("true", "false"):
            raise Refused("option", f"{key}={value}")
        return text
    try:
        n = int(text) if kind == "int" else float(text)
    except ValueError:
        raise Refused("option", f"{key}={value}") from None
    if kind == "int" and isinstance(value, float) and not float(value).is_integer():
        raise Refused("option", f"{key}={value}")
    if not rule[1] <= n <= rule[2]:
        raise Refused("option", f"{key}={value} outside {rule[1]}..{rule[2]}")
    return str(n)


@_rolls_back
def set_option(j: Journal, key: str, value) -> dict:
    """One options.txt line rewritten; every other byte (order, line endings) kept."""
    j.guard()
    new = check_option(key, value)
    path = j.roots["game"] / "options.txt"
    if not path.is_file():
        raise Refused("no_options", "the game never ran in this folder")
    data = path.read_bytes()
    lines = data.split(b"\n")
    prefix = key.encode("ascii") + b":"
    hits = [i for i, ln in enumerate(lines) if ln.startswith(prefix)]
    if not hits:
        raise Refused("option_absent", key)  # this version doesn't have it: never add an unknown key
    i = hits[0]
    old_line = lines[i]
    cr = b"\r" if old_line.endswith(b"\r") else b""
    old = old_line[len(prefix):].rstrip(b"\r").decode("utf-8", errors="replace")
    lines[i] = prefix + new.encode("ascii") + cr
    if old == new:
        return {"ok": True, "tool": "set_option", "key": key, "from": old, "to": new, "unchanged": True}
    j.write_file("game", "options.txt", b"\n".join(lines))
    return {"ok": True, "tool": "set_option", "key": key, "from": old, "to": new}


# --------------------------------------------------------------------------- set_launcher_ram

def ram_ceiling(pc_ram_gb: int | None) -> int:
    """The most the game may get: half the PC's memory, never above 8 GB."""
    if not pc_ram_gb:
        raise Refused("ram_unknown", "the PC's memory could not be read")
    return min(RAM_MAX_GB, int(pc_ram_gb) // 2)


@_rolls_back
def set_launcher_ram(j: Journal, gb, *, profile: str | None = None, pc_ram_gb: int | None = None) -> dict:
    """The -Xmx of one official-launcher profile (`profile`: pc_read's handle; None = the one the
    player used last). `pc_ram_gb`: None reads this PC now."""
    j.guard(launcher_too=True)
    if isinstance(gb, bool) or not isinstance(gb, int):
        raise Refused("ram", f"{gb!r} is not a whole number of GB")
    ceiling = ram_ceiling(pc_ram_gb if pc_ram_gb is not None else pc_read.pc_specs().get("ram_gb"))
    if not RAM_MIN_GB <= gb <= ceiling:
        raise Refused("ram", f"{gb} GB outside {RAM_MIN_GB}..{ceiling} GB")
    path = j.roots["launcher"] / "launcher_profiles.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        profiles = data["profiles"]
    except (OSError, ValueError, KeyError, TypeError):
        raise Refused("no_profiles", "launcher_profiles.json") from None
    ordered = pc_read.read_profiles(j.roots["launcher"])
    if profile is None:
        key = ordered[0]["key"] if ordered else None
    else:
        key = next((p["key"] for p in ordered if pc_read.profile_handle(p["key"]) == profile), None)
    if key is None or not isinstance(profiles.get(key), dict):
        raise Refused("profile", "not found")
    prof = profiles[key]
    old_args = prof.get("javaArgs")
    old_gb = pc_read.ram_gb_of(old_args) or pc_read.default_ram_gb(
        j.roots["launcher"], pc_read.resolve_version_id(j.roots["launcher"], next(p for p in ordered if p["key"] == key)))
    if old_args and re.search(r"-Xmx\S+", old_args):
        new_args = re.sub(r"-Xmx\S+", f"-Xmx{gb}G", old_args, count=1)
    elif old_args:
        new_args = f"-Xmx{gb}G {old_args}"
    else:
        new_args = _default_args(j.roots["launcher"], next(p for p in ordered if p["key"] == key), gb)
    if new_args == old_args:
        return {"ok": True, "tool": "set_launcher_ram", "from_gb": old_gb, "to_gb": gb, "unchanged": True}
    prof["javaArgs"] = new_args
    j.write_file("launcher", "launcher_profiles.json",
                 json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8"))
    return {"ok": True, "tool": "set_launcher_ram", "from_gb": old_gb, "to_gb": gb,
            "profile": pc_read.profile_handle(key)}


def _default_args(launcher_dir: Path, prof: dict, gb: int) -> str:
    """What the launcher would run this profile with (its version's "default-user-jvm" for this OS,
    else the launcher's old defaults), with only -Xmx changed: the rest of its tuning is kept."""
    from client.agent import launch_check
    try:
        version = launch_check.load_version(launcher_dir, pc_read.resolve_version_id(launcher_dir, prof))
        args = [v for e in version["arguments"].get("default-user-jvm") or [] for v in launch_check._values(e)]
    except (FileNotFoundError, ValueError, OSError, KeyError):
        args = []
    if not any(a.startswith("-Xmx") for a in args):
        return LAUNCHER_DEFAULT_ARGS.format(gb=gb)
    return " ".join(f"-Xmx{gb}G" if a.startswith("-Xmx") else a for a in args)


CHANGE_TOOLS = {"install": install, "set_aside": set_aside, "set_option": set_option,
                "set_launcher_ram": set_launcher_ram}
