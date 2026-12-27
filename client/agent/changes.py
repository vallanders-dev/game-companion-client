"""Change tools the agent runs on the player's PC after the yes (plan item A5). Each goes through a
`journal.Journal` (recorded first, done atomically, undo byte-for-byte) and each refuses by code
what is outside its closed list, even when the plan asks for it:

  install(j, plan)                    only the files a server-validated plan names, re-checked here
                                      by client/mod_install.check_plan() (Modrinth CDN, plain names,
                                      SHA-512 + size, the three folders); all downloads first, then
                                      Modrinth is asked which project the downloaded bytes are (a hash
                                      sent with the address only proves the download): another project,
                                      or a file it does not know, is refused; then every file renamed
                                      into place; a file in the way is moved aside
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
import os
import re
import unicodedata
import urllib.parse
from pathlib import Path

from client import mod_install
from client.agent import pc_read
from client.agent.hide_secrets import HIDDEN, hide, is_secret_name
from client.agent.journal import OLD_DIR, Journal, Refused, TaskFailed, _abort
from client.agent.journal import rolls_back as _rolls_back

FOLDERS = mod_install.FOLDERS
RAM_MIN_GB, RAM_MAX_GB = 2, 8
# what the official launcher runs with when a profile has no javaArgs; kept when only -Xmx is set
LAUNCHER_DEFAULT_ARGS = ("-Xmx{gb}G -XX:+UnlockExperimentalVMOptions -XX:+UseG1GC -XX:G1NewSizePercent=20 "
                         "-XX:G1ReservePercent=20 -XX:MaxGCPauseMillis=50 -XX:G1HeapRegionSize=32M")
_FILENAME_RE = re.compile(r"^[\w.+\-()\[\] ]{1,128}\.(?:jar|zip|jar\.disabled)$")


class NetworkDown(TaskFailed):
    """A download or the Modrinth lookup failed (the internet dropped); task rolled back."""
    kind = "network"


# --------------------------------------------------------------------------- install

@_rolls_back
def install(j: Journal, plan: dict, *, fetch=None, lookup=None, projects=None, own_replaces: bool = False) -> dict:
    """Carry out the install steps of a validated plan. `fetch(url, to, size, sha512)` downloads one
    file (default: client/mod_install.download, read at call time; a harness passes a stub).
    `lookup(hashes)` -> {sha512: project id} is Modrinth's answer for the downloaded bytes (default:
    mod_install.projects_of); `projects`: the only projects this step may place (the card's), None = any the
    file itself names. `own_replaces`: the `replaces` names were worked out on this PC (resolve_slug), not sent."""
    j.guard()
    fetch = fetch or mod_install.download
    lookup = lookup or mod_install.projects_of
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
    made: list[Path] = []  # folders this call made: gone again when nothing lands in them
    current = ""
    try:
        for f in files:
            current = f.get("title") or f["filename"]
            folder = root / f["folder"]
            if not folder.exists():
                folder.mkdir()
                made.append(folder)
            part = folder / f".{f['filename']}.ombri-part"
            parts.append(part)
            fetch(f["url"], part, f["size"], f["sha512"])
    except Exception as err:  # noqa: BLE001 - any failed download: back to exactly before the task
        _drop(parts, made)
        _abort(j, NetworkDown, current, err)

    # 2. which mod each file really is: Modrinth's answer for the bytes on this disk (build plan 2026-12-23, B2)
    try:
        _prove(j, root, files, parts, replaces, lookup, projects, own_replaces)
    except BaseException:
        _drop(parts, made)
        raise

    # 3. local renames only; any failure (a jar Windows holds, the antivirus): everything back
    written, moved, already = [], [], []
    try:
        _place_all(j, root, files, parts, replaces, written, moved, already)
        for f in files:  # what landed is what was proven: the bytes did not change in between
            if f["filename"] in written and mod_install._sha512_of(root / f["folder"] / f["filename"]) != f["sha512"]:
                raise ValueError("placed bytes differ")
    except Exception as err:  # noqa: BLE001
        _drop(parts)
        try:
            _abort(j, TaskFailed, "install", err)
        finally:
            _drop((), made)
    return {"ok": True, "tool": "install", "written": written, "moved_aside": moved, "already": already}


_IRIS = "config/iris.properties"
# The settings file of the mod that runs shader packs, by loader: a closed list, the server never sends a path.
# Oculus is Iris for Forge: same keys, same "Using shaderpack: " log line (its source, read 2026-12-24).
SHADER_CONFIG = {"fabric": _IRIS, "neoforge": _IRIS, "forge": "config/oculus.properties"}
assert set(SHADER_CONFIG) == set(pc_read.SHADER_LOADERS)


def _iris_config(data: bytes, name: str) -> bytes:
    # Iris uses Java Properties. Preserve unrelated lines and reject continued values.
    if len(data) > 1024 * 1024 or any(line.endswith(b"\\") for line in data.splitlines()):
        raise ValueError("unsupported Iris properties")
    lines = [line for line in data.splitlines(keepends=True)
             if not re.match(rb"^\s*(shaderPack|enableShaders)(?:[=:\s]|$)", line)]
    prefix = b"".join(lines)
    return prefix + (b"\n" if prefix and not prefix.endswith(b"\n") else b"") + (
        f"shaderPack={name}\nenableShaders=true\n").encode("ascii")


def shader_on(root: Path, name: str, log: str) -> bool:
    """Require the selection of Iris (or Oculus, on Forge) in this launch as well as its saved settings."""
    try:
        selections = [line.split("Using shaderpack: ", 1)[1].strip() for line in log.splitlines()
                      if "Using shaderpack: " in line]
        if not (selections and selections[-1] == name and (root / "shaderpacks" / name).is_file()):
            return False
        wanted = re.escape(name.encode("ascii"))
    except (OSError, UnicodeError):
        return False
    for config in sorted(set(SHADER_CONFIG.values())):  # the log line is the mod's own word; either file may hold it
        try:
            data = (root / config).read_bytes()
        except OSError:
            continue
        if re.search(rb"(?m)^shaderPack=" + wanted + rb"\r?$", data) and re.search(rb"(?m)^enableShaders=true\r?$", data):
            return True
    return False


@_rolls_back
def install_bundle(j: Journal, bundle: dict, *, fetch=None, lookup=None) -> dict:
    j.guard()
    root = j.roots["game"].resolve()
    files = mod_install.check_plan(bundle)
    shader = bundle.get("shader")
    if not files or bundle.get("update") or bundle.get("needs_loader"):
        raise ValueError("unexpected file list")
    for f in files:
        folder, ext = ("shaderpacks", ".zip") if f["filename"] == shader else ("mods", ".jar")
        path = root / folder / f["filename"]
        if f["folder"] != folder or not f["filename"].endswith(ext) or path.resolve() != path:
            raise ValueError("unexpected target")
    if shader:
        config = SHADER_CONFIG.get(bundle.get("loader"))
        if config is None:
            raise ValueError("unexpected Iris selection")
        path = root / config
        if path.resolve() != path or shader not in [f["filename"] for f in files]:
            raise ValueError("unexpected Iris selection")
        data = _iris_config(path.read_bytes() if path.exists() else b"", shader)
    made = [root / name for name in sorted({f["folder"] for f in files}) if not (root / name).exists()]
    result = install(j, {"files": files}, fetch=fetch, lookup=lookup)
    # The files are in: from here a refusal is no longer "nothing done by this step" (build plan 2026-12-23, B4:
    # the yes can end between the two halves). Any failure puts the whole job back, like install()'s own.
    try:
        for f in files:
            path = root / f["folder"] / f["filename"]
            if hashlib.sha512(path.read_bytes()).hexdigest() != f["sha512"]:
                raise ValueError("installed hash differs")
        # A project slug need not equal its jar ID. Compare only after verifying the installed bytes.
        mods = root / "mods"
        targets = {f["filename"] for f in files if f["folder"] == "mods"}
        ids = {mid for name in targets if isinstance(mid := pc_read.jar_info(mods / name).get("id"), str) and mid}
        if ids:
            for old in mods.glob("*.jar"):
                if old.name in targets or not old.is_file() or old.resolve() != old:
                    continue
                mid = pc_read.jar_info(old).get("id")
                if isinstance(mid, str) and mid in ids:
                    j.move_aside("game", f"mods/{old.name}")
                    result["moved_aside"].append(old.name)
        if shader:
            j.write_file("game", config, data)
            if (root / config).read_bytes() != data:
                raise ValueError("Iris settings differ")
    except TaskFailed:
        raise
    except Exception as err:  # noqa: BLE001 - Refused too
        try:
            _abort(j, TaskFailed, "install_bundle", err)
        finally:
            _drop((), made)  # a folder this step made is gone again once nothing is in it
    return {**result, "checked": [f["sha512"] for f in files], "configured": bool(shader)}


def _prove(j, root, files, parts, replaces, lookup, projects, own_replaces) -> None:
    """Every downloaded file must be the project it is said to be: another project, or a file Modrinth does not know,
    fails the step and rolls the whole task back (TaskFailed, its title starting with the reason). Every file a
    server-sent step would move aside - a name in `replaces`, or a different file already under the name the server
    gave the new one - must be an older copy of that project, or in mods/ a client-side mod (the rule set_aside
    keeps), else Refused. Modrinth not answering (asked twice) is a network failure, the task rolled back: never
    "install anyway"."""
    try:
        shas = [mod_install._sha512_of(part) for part in parts]
    except OSError as err:  # the file is gone or held (the antivirus): this PC's problem, not the internet's
        _abort(j, TaskFailed, "install", err)
    for f, sha in zip(files, shas):
        if sha != f["sha512"]:
            _abort(j, NetworkDown, f.get("title") or f["filename"], ValueError("hash"))
    olds: dict[tuple[str, str], str] = {}  # (folder, name) of a file this step would move aside -> its hash
    if not own_replaces:
        for f, sha, names in zip(files, shas, replaces):
            for name in dict.fromkeys([*names, f["filename"]]):
                path = root / f["folder"] / name
                if path.is_file():
                    try:
                        old = mod_install._sha512_of(path)
                    except OSError:
                        raise Refused("not_client_side" if f["folder"] == "mods" else "replaces_other", name) from None
                    if old != sha:  # the very same file is left where it is (`already`)
                        olds[(f["folder"], name)] = old
    known = None
    for last in (False, True):
        try:
            known = lookup([*shas, *olds.values()])
            if not isinstance(known, dict):
                raise ValueError("Modrinth reply")
            break
        except Exception as err:  # noqa: BLE001 - offline, Modrinth down or answering nonsense
            if last:
                _abort(j, NetworkDown, "modrinth", err)
    for f, sha, names in zip(files, shas, replaces):
        project = known.get(sha)
        if not isinstance(project, str) or not project or not (f["project_id"] or projects):
            # Modrinth does not know these bytes, or nothing says which mod they should be
            _abort(j, TaskFailed, f"unknown_file: {f['filename']}", ValueError("unknown_file"))
        if (f["project_id"] and project != f["project_id"]) or (projects is not None and project not in projects):
            _abort(j, TaskFailed, f"not_that_mod: {f['filename']}", ValueError("not_that_mod"))
        for name in dict.fromkeys([*names, f["filename"]]):
            sha_old = olds.get((f["folder"], name))
            if sha_old is None or known.get(sha_old) == project:
                continue
            if f["folder"] != "mods":
                raise Refused("replaces_other", name)  # the gamer's own pack or shader, of another project
            if pc_read.jar_info(root / "mods" / name).get("side") != "client":
                raise Refused("not_client_side", name)


def _drop(parts, made=()) -> None:
    """Temp files gone; a folder this call made is gone too when nothing is in it."""
    for part in parts:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
    for folder in reversed(list(made)):
        try:
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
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


INSTALL_LOADERS = ("fabric", "forge", "neoforge")  # Combo installs for these (Forge since 2026-12-20)


@_rolls_back
def resolve_slug(j: Journal, slug: str, game_version: str, *, api=None, loader: str = "fabric") -> dict:
    """The one Modrinth file a contract step `install {slug}` means: the newest release (else the
    newest version) of that project for this game version and Fabric, its primary file; plus the
    older copies of the same mod in mods/ (by the jar's own id) to move aside. The server already
    checked `slug` against the curated list; the file is still re-checked by check_plan().
    A failed lookup is a network failure like a failed download: the task is rolled back."""
    j.guard()
    if not _SLUG_RE.match(slug or "") or not re.match(r"^[0-9][0-9A-Za-z._-]{0,31}$", game_version or ""):
        raise Refused("plan", "slug or game version")
    if loader not in INSTALL_LOADERS:
        raise Refused("loader")
    api = api or mod_install.http_json
    q = urllib.parse.urlencode({"loaders": json.dumps([loader]), "game_versions": json.dumps([game_version])})
    try:
        versions = api(f"{mod_install.API}/project/{slug}/version?{q}")
    except Exception as err:  # noqa: BLE001 - offline / Modrinth down: back to before the task
        _abort(j, NetworkDown, slug, err)
    if not isinstance(versions, list) or not versions:
        raise Refused("no_version", f"{slug} for {game_version}")
    versions = [v for v in versions if isinstance(v, dict)]
    if not versions:
        raise ValueError("Modrinth reply")  # -> TaskFailed, rolled back
    versions = [v for v in versions if loader in (v.get("loaders") or [])]  # Modrinth's filter, checked again
    if not versions:
        raise Refused("no_version", f"{slug} for {game_version} {loader}")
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
        info = pc_read.jar_info(path)
        side = info.get("side")
        if side != "client" and info.get("id") not in pc_read.SWAPPED_RENDERERS:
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


# What a ready-made graphics preset ("fancy") writes over at every start (Minecraft 26.3, asked of the game 2026-12-22)
# the `version:` options.txt carries in the oldest game seen with presets (26.3; its jar read, 2026-12-26)
PRESET_SINCE = 5023
PRESET_KEYS = frozenset({
    "renderDistance", "simulationDistance", "biomeBlendRadius", "entityShadows", "entityDistanceScaling", "mipmapLevels",
    "particles", "renderClouds", "cloudRange", "weatherRadius", "prioritizeChunkUpdates", "maxAnisotropyBit",
    "textureFiltering", "improvedTransparency", "ao", "cutoutLeaves", "menuBackgroundBlurriness"})


def _option_line(lines: list[bytes], key: str) -> tuple[int, bytes] | None:
    """(where, what comes before the value) of the one options.txt line for `key`; None = not there. Two lines for one
    key: which one the game obeys is a guess, so nothing is written."""
    prefix, bom = key.encode("utf-8") + b":", b"\xef\xbb\xbf"
    hits = [(i, bom + prefix if i == 0 and ln.startswith(bom) else prefix) for i, ln in enumerate(lines)
            if (ln[len(bom):] if i == 0 and ln.startswith(bom) else ln).startswith(prefix)]
    if len(hits) > 1:
        raise Refused("option_repeated", key[:60])
    return hits[0] if hits else None


def _own_preset(lines: list[bytes], changed) -> bool:
    """A setting the preset owns was changed: the preset goes to "custom", as the game's own menu does, or the game puts
    the old value back when it starts. `changed`: only the keys whose value is new. True when the line changed.
    A game that has presets but no line for one yet starts as if it said "fancy" (live run, 2026-12-25): the line is
    added. An older game never gets a key it does not know."""
    if not PRESET_KEYS.intersection(changed):
        return False
    hit = _option_line(lines, "graphicsPreset")
    if hit is None:
        at = _option_line(lines, "version")
        number = lines[at[0]][len(at[1]):].strip() if at else b""
        if not number.isdigit() or int(number) < PRESET_SINCE:
            return False
        lines.insert(at[0] + 1, b'graphicsPreset:"custom"' + (b"\r" if lines[at[0]].endswith(b"\r") else b""))
        return True
    i, prefix = hit
    new = prefix + b'"custom"' + (b"\r" if lines[i].endswith(b"\r") else b"")
    was, lines[i] = lines[i], new
    return was != new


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
    hit = _option_line(lines, key)
    if hit is None:
        raise Refused("option_absent", key)  # this version doesn't have it: never add an unknown key
    i, prefix = hit
    old_line = lines[i]
    cr = b"\r" if old_line.endswith(b"\r") else b""
    old = old_line[len(prefix):].rstrip(b"\r").decode("utf-8", errors="replace")
    lines[i] = prefix + new.encode("ascii") + cr
    if old == new:
        return {"ok": True, "tool": "set_option", "key": key, "from": old, "to": new, "unchanged": True}
    _own_preset(lines, {key})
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


# --------------------------------------------------------------------------- repair_version

@_rolls_back
def repair_version(j: Journal) -> dict:
    """The Fabric version file TLauncher rewrote, put back so the official launcher reads it (the one the player used
    last). Found and checked again here, whatever the server says; Desfazer brings the old bytes back."""
    j.guard()
    ldir = j.roots["launcher"]
    profiles = pc_read.read_profiles(ldir)
    for p in profiles:
        p["resolved"] = pc_read.resolve_version_id(ldir, p)
    if not pc_read.launcher_clash(ldir, profiles):
        raise Refused("repair_version", "no clash")
    vid = profiles[0]["resolved"]
    doc = pc_read.clean_version(ldir, vid)
    if doc is None:
        raise Refused("repair_version", "not as expected")
    j.write_file("launcher", f"versions/{vid}/{vid}.json", json.dumps(doc, indent=2, ensure_ascii=False).encode("utf-8"))
    return {"ok": True, "tool": "repair_version"}


# --------------------------------------------------------------------------- edit_settings

SETTINGS_EXT = {".json", ".json5", ".toml", ".properties", ".txt", ".cfg"}
NEVER_EXT = {".jar", ".exe", ".dll", ".bat", ".ps1", ".cmd", ".vbs", ".js", ".msi", ".com", ".scr", ".sh", ".py"}
_KV_LINE = re.compile(rb"^(?P<pre>\s*(?P<key>[^\s:=#;][^:=]*?)\s*(?P<sep>[:=])\s*)(?P<val>.*?)(?P<cr>\r?)$")


def _settings_path(j: Journal, rel: str) -> tuple[Path, str]:
    rel = str(rel or "").replace("\\", "/").strip("/")
    p = Path(rel)
    if not rel or p.is_absolute() or p.drive or ".." in p.parts:
        raise Refused("settings_path", rel[:60])
    ext = p.suffix.lower()
    if ext in NEVER_EXT or ext not in SETTINGS_EXT:
        raise Refused("settings_kind", ext or rel[:60])
    low = rel.lower()
    if not (low == "options.txt" or low.startswith("config/")):
        raise Refused("settings_folder", rel[:60])  # options.txt and config/ only: never saves/, never the launcher's
    if pc_read.is_account_file(p.name) or any(w in p.name.lower() for w in ("token", "account", "auth", "password")):
        raise Refused("private", p.name)
    path = j.roots["game"] / rel
    real = path.resolve()
    if j.roots["game"].resolve() not in real.parents:
        raise Refused("settings_path", rel[:60])
    if not real.is_file():
        raise Refused("missing", p.name)  # only a file that already exists: a mod's own, made by the mod
    return real, ext


def _scalar(value) -> str:
    if HIDDEN in str(value):
        raise Refused("settings_value", "a hidden value")  # what the model saw instead of a password: never written
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    # one line, always: "\r", "\x0b", "\x85" or "\u2028" end a line for some reader and would add a key of their own
    if isinstance(value, str) and len(value) <= 200 and not any(
            unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in value):
        return value
    raise Refused("settings_value", str(value)[:40])


def _edit_lines(data: bytes, changes: dict, toml: bool) -> tuple[bytes, dict]:
    lines, done = data.split(b"\n"), {}
    for key, value in changes.items():
        k = str(key).strip().encode("utf-8")
        for i, line in enumerate(lines):
            m = _KV_LINE.match(line)
            if not m or m.group("key").strip().strip(b'"') != k:
                continue
            old = m.group("val")
            comment = b""
            quote = old.strip()[:1] if toml and old.strip()[:1] in (b'"', b"'") else b""
            if quote:  # "value"  # comment: the comment after the closing quote stays
                body = old.strip()
                end = body.find(quote, 1)
                rest = body[end + 1:] if end > 0 else b""
                old, comment = body[:end + 1], (b" " + rest.strip()) if rest.strip() else b""
            elif toml and b"#" in old:
                old, comment = old.split(b"#", 1)[0].rstrip(), b" #" + old.split(b"#", 1)[1]
            new = _scalar(value).encode("utf-8")
            if quote:
                new = quote + new.replace(quote, b"") + quote
            lines[i] = m.group("pre") + new + comment + m.group("cr")
            done[str(key)] = {"from": old.strip().decode("utf-8", "replace")[:80], "to": new.decode("utf-8", "replace")}
            break
        else:
            raise Refused("settings_key", str(key)[:60])  # never a key the file doesn't have
    return b"\n".join(lines), done


def _told(done: dict) -> dict:
    """What leaves this PC about a change: the old value of a password or token never does."""
    def old(key, value):
        return HIDDEN if is_secret_name(key) and not isinstance(value, bool) else hide(value) if isinstance(value, str) else value
    return {k: {**d, "from": old(k, d["from"])} for k, d in done.items()}


@_rolls_back
def edit_settings(j: Journal, rel: str, changes: dict) -> dict:
    """Values changed in a settings file that already exists (options.txt, config/...). The file's own format, order and
    comments are kept; JSON and TOML must still parse after the change, or nothing is written."""
    j.guard()
    if not isinstance(changes, dict) or not changes or len(changes) > 20:
        raise Refused("settings_changes", "1 to 20 keys")
    path, ext = _settings_path(j, rel)
    data = path.read_bytes()
    if len(data) > 512 * 1024 or b"\x00" in data:
        raise Refused("settings_kind", "binary or too big")
    if ext == ".json":
        try:
            doc = json.loads(data.decode("utf-8-sig"))
        except ValueError:
            raise Refused("settings_parse", path.name) from None
        if not isinstance(doc, dict):
            raise Refused("settings_parse", path.name)
        done = {}
        for key, value in changes.items():
            node, parts = doc, str(key).split(".")
            for part in parts[:-1]:
                node = node.get(part) if isinstance(node, dict) else None
            if not isinstance(node, dict) or parts[-1] not in node or isinstance(node[parts[-1]], (dict, list)):
                raise Refused("settings_key", str(key)[:60])
            old = node[parts[-1]]
            if isinstance(old, bool) and not isinstance(value, bool) or (
                    isinstance(old, (int, float)) and not isinstance(old, bool) and not isinstance(value, (int, float))):
                raise Refused("settings_value", f"{key} keeps its type")
            _scalar(value)
            node[parts[-1]] = value
            done[str(key)] = {"from": old, "to": value}
        text = data.decode("utf-8-sig")
        indent = next((len(ln) - len(ln.lstrip(" ")) for ln in text.splitlines()[1:] if ln.strip()), 2) or None
        new = json.dumps(doc, indent=indent, ensure_ascii=False).encode("utf-8")
        if data.endswith(b"\n"):
            new += b"\n"
        if b"\r\n" in data:
            new = new.replace(b"\n", b"\r\n")
    else:
        options = path.name.lower() == "options.txt"
        if options:
            keys = {str(k).strip() for k in changes}
            for k in keys:
                _option_line(data.split(b"\n"), k)   # two lines for one key: refused
            preset = next((str(v).strip().strip('"') for k, v in changes.items() if str(k).strip() == "graphicsPreset"), "custom")
            if preset != "custom" and PRESET_KEYS & keys:
                raise Refused("preset_conflict", preset[:20])   # the game would write the preset over them
        new, done = _edit_lines(data, changes, toml=ext == ".toml")
        if options and new != data:
            lines = new.split(b"\n")
            if _own_preset(lines, {k.strip() for k, d in done.items() if d["from"] != d["to"]}):
                new = b"\n".join(lines)
        if ext == ".toml":
            import tomllib  # noqa: PLC0415
            try:
                tomllib.loads(new.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                raise Refused("settings_parse", path.name) from None
    if new == data:
        return {"ok": True, "tool": "edit_settings", "file": path.name, "changed": _told(done), "unchanged": True}
    j.write_file("game", path.relative_to(j.roots["game"].resolve()).as_posix(), new)
    return {"ok": True, "tool": "edit_settings", "file": path.name, "changed": _told(done)}


# --------------------------------------------------------------------------- use_download

DOWNLOAD_MAX = 50 * 1024 * 1024
DOWNLOAD_DAYS = 7


def downloads_folder() -> Path:
    """The gamer's Downloads folder (the Windows known folder, read now; ~/Downloads elsewhere)."""
    import sys  # noqa: PLC0415
    if sys.platform == "win32":
        import ctypes  # noqa: PLC0415
        from ctypes import wintypes  # noqa: PLC0415
        guid = (ctypes.c_byte * 16).from_buffer_copy(
            bytes.fromhex("90e24d373f126545916439c4925e467b"))  # FOLDERID_Downloads {374DE290-123F-4565-9164-39C4925E467B}
        out = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(out)) == 0:
            try:
                return Path(out.value)
            finally:
                ctypes.windll.ole32.CoTaskMemFree(out)
        _ = wintypes
    return Path.home() / "Downloads"


def _mc_fits(pred, version: str) -> bool:
    """fabric.mod.json's depends.minecraft (a string or a list of them) against the game's version."""
    if pred is None or pred == "*" or not version:
        return True
    if isinstance(pred, list):
        return any(_mc_fits(p, version) for p in pred)

    def parts(v):
        return [int(x) if x.isdigit() else 0 for x in re.split(r"[.\-+]", v.strip()) if x != ""][:3]

    have = parts(version)
    for cond in str(pred).split():
        m = re.match(r"^(>=|<=|>|<|=|~|\^)?(.+)$", cond.strip())
        if not m:
            return False
        op, want = m.group(1) or "=", m.group(2)
        if want.endswith((".x", ".*")):
            if have[:len(parts(want[:-2]))] != parts(want[:-2]):
                return False
            continue
        w = parts(want)
        h = have + [0] * (len(w) - len(have))
        cmp = (h[:len(w)] > w) - (h[:len(w)] < w)
        ok = {">=": cmp >= 0, "<=": cmp <= 0, ">": cmp > 0, "<": cmp < 0, "=": h[:len(w)] == w,
              "~": h[:2] == w[:2] and cmp >= 0, "^": h[:1] == w[:1] and cmp >= 0}[op]
        if not ok:
            return False
    return True


def _maven_fits(rng, version: str) -> bool:
    """A Forge mods.toml versionRange ("[1.21,1.22)", "[26.3,)", "26.3", "[1.20.1]") against the game's version.
    Missing: True (the menu check decides). Unreadable: False."""
    if rng is None or not version or str(rng).strip() in ("", "*"):
        return True

    def parts(v):
        return [int(x) if x.isdigit() else 0 for x in re.split(r"[.\-+]", v.strip()) if x != ""][:4]

    def cmp(a, b):
        n = max(len(a), len(b))
        a, b = a + [0] * (n - len(a)), b + [0] * (n - len(b))
        return (a > b) - (a < b)

    have = parts(version)
    for one in re.findall(r"[\[(][^\])]*[\])]|[^,\s\[\]()]+", str(rng)):
        if one[0] not in "[(":  # a bare version: "at least" in Maven, Forge mods mean it as the minimum
            if cmp(have, parts(one)) >= 0:
                return True
            continue
        lo, _, hi = one[1:-1].partition(",")
        if "," not in one:  # [1.20.1]: exactly
            if cmp(have, parts(lo)) == 0:
                return True
            continue
        ok_lo = not lo.strip() or (cmp(have, parts(lo)) >= (0 if one[0] == "[" else 1))
        ok_hi = not hi.strip() or (cmp(have, parts(hi)) <= (0 if one[-1] == "]" else -1))
        if ok_lo and ok_hi:
            return True
    return False


WORLD_COPY_DIR = "mundos"            # <game>/.ombri-antigos/mundos/<world>-<date>/
WORLD_COPY_MAX = 1536 * 1024 * 1024  # what one task copies at most (1.5 GB): a few seconds on an SSD
WORLD_COPY_COUNT = 3                 # the most recently played worlds
WORLD_COPIES_MAX = 8 * 1024 ** 3     # all of Ombri's copies together: past this, no new copy (none is ever deleted)
WORLD_FREE_SPARE = 2 * 1024 ** 3     # the disk keeps at least this much free after a copy


def _tree_size(folder: Path, stop: int | None = None) -> int:
    total = 0
    for d, _dirs, files in os.walk(folder):
        for n in files:
            try:
                total += (Path(d) / n).stat().st_size
            except OSError:
                pass
            if stop is not None and total > stop:
                return total
    return total


def copy_worlds(j: Journal, *, today: str | None = None, disk_free=None) -> dict:
    """Before the gamer first plays with a new mod (Combo, plan "every mod can be undone, the world is copied"): the
    most recently played worlds copied into <game>/.ombri-antigos/mundos/<world>-<date>/, when their size allows.
    Worlds are only read. A copy is never deleted and is not a journal change (Desfazer takes the mods back and leaves
    the copy). Once a day per world. {"ok", "copied": n, "too_big": n, "already": n, "no_room": bool}"""
    import shutil  # noqa: PLC0415
    import time  # noqa: PLC0415
    j.guard()  # the game closed: a world being written is never copied half-way
    root = j.roots["game"]
    saves = root / "saves"
    out = {"ok": True, "tool": "copy_worlds", "copied": 0, "too_big": 0, "already": 0, "no_room": False}
    if not saves.is_dir():
        return out
    dest_root = root / OLD_DIR / WORLD_COPY_DIR
    if root.resolve() not in dest_root.resolve().parents:
        raise Refused("folder", "copies outside the game folder")  # a check `python -O` keeps, unlike an assert
    worlds = []
    for w in saves.iterdir():
        level = w / "level.dat"
        if w.is_dir() and not w.is_symlink() and level.is_file():
            worlds.append((level.stat().st_mtime, w))
    worlds = [w for _t, w in sorted(worlds, reverse=True)[:WORLD_COPY_COUNT]]
    day = today or time.strftime("%Y-%m-%d")
    used = _tree_size(dest_root) if dest_root.is_dir() else 0
    budget = WORLD_COPY_MAX
    free = (disk_free or (lambda p: shutil.disk_usage(p).free))(root)
    for w in worlds:
        dest = dest_root / f"{w.name}-{day}"
        if dest.exists():
            out["already"] += 1
            continue
        size = _tree_size(w, stop=budget)
        if size > budget:
            out["too_big"] += 1
            continue
        if used + size > WORLD_COPIES_MAX or free - size < WORLD_FREE_SPARE:
            out["no_room"] = True
            break
        part = dest_root / f".{w.name}-{day}.ombri-part"
        if part.exists():
            if dest_root.resolve() not in part.resolve().parents:
                raise Refused("folder", "copy outside the copies folder")
            shutil.rmtree(part)  # our own unfinished copy from a crash, under our own folder
        dest_root.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copytree(w, part, ignore=shutil.ignore_patterns("session.lock"), symlinks=True)
            os.replace(part, dest)
        except OSError:
            if part.exists():
                shutil.rmtree(part, ignore_errors=True)  # our own partial copy; the world was only read
            out["ok"] = False
            break
        out["copied"] += 1
        budget -= size
        used += size
        free -= size
    return out


def scan_file(path: Path, *, run=None) -> str:
    """Windows' own antivirus on one file: "clean", "threat" or "no_antivirus". `run`: a harness's stand-in."""
    import os  # noqa: PLC0415
    import subprocess  # noqa: PLC0415
    exe = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Windows Defender" / "MpCmdRun.exe"
    if run is None:
        if not exe.is_file():
            return "no_antivirus"

        def run(args):
            return subprocess.run(args, capture_output=True, timeout=180,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode
    try:
        code = run([str(exe), "-Scan", "-ScanType", "3", "-File", str(path), "-DisableRemediation"])
    except (OSError, subprocess.SubprocessError):
        return "no_antivirus"
    return {0: "clean", 2: "threat"}.get(code, "no_antivirus")


# Cheat clients never installed from Downloads: the names of server/mod_lists/cheat_clients.json (slugs and titles),
# as _plain() writes them. The server sends no list with the step, so this one is what holds (the harness keeps the
# two the same). Matched whole, against the mod's own id and name: "Impactful Trees" is not "Impact".
CHEAT_CLIENTS = frozenset({"meteor", "meteor client", "wurst", "wurst client", "liquidbounce", "liquidbounce client",
                           "aristois", "aristois client", "impact", "impact client"})


def _plain(name) -> str:
    return " ".join(str(name or "").lower().replace("-", " ").replace("_", " ").split())


@_rolls_back
def use_download(j: Journal, file_name: str, game_version: str, loader: str = "fabric", *, cheats=(),
                 downloads: Path | None = None, scan=None, now: float | None = None) -> dict:
    """A mod the gamer downloaded themselves, copied (never moved) into mods/ after it proves to be a mod for this game,
    is not a cheat client, and Windows' antivirus finds nothing. The file is read ONCE, into a copy of Ombri's own
    beside the game's mods: that copy is what is checked, scanned and placed, so a file changed in Downloads
    meanwhile changes nothing (build plan 2026-12-23, B2)."""
    import time  # noqa: PLC0415
    j.guard()
    name = str(file_name or "")
    if Path(name).name != name or not name.lower().endswith(".jar") or not _FILENAME_RE.match(name):
        raise Refused("download_name", name[:60])
    folder = Path(downloads) if downloads is not None else downloads_folder()
    src = folder / name
    if not src.is_file() or src.resolve().parent != folder.resolve():
        raise Refused("download_missing", name)
    mods = j.roots["game"] / "mods"
    aside = mods / OLD_DIR
    made = [d for d in (mods, aside) if not d.exists()]
    part = aside / f".{name}.ombri-part"
    try:
        try:
            fin = open(src, "rb")  # noqa: SIM115 - closed below
        except OSError:
            raise Refused("download_missing", name) from None
        with fin:
            st = os.fstat(fin.fileno())
            if st.st_size > DOWNLOAD_MAX:
                raise Refused("download_big", name)
            if (now or time.time()) - st.st_mtime > DOWNLOAD_DAYS * 86400:
                raise Refused("download_old", name)
            try:
                aside.mkdir(parents=True, exist_ok=True)
                with open(part, "wb") as fout:
                    copied = 0
                    while chunk := fin.read(1024 * 1024):
                        copied += len(chunk)
                        if copied > DOWNLOAD_MAX:  # it grew while being read
                            raise Refused("download_big", name)
                        fout.write(chunk)
            except OSError:  # Ombri's own copy can't be written (disk full, the folder held): nothing was changed
                raise Refused("download_copy", name) from None
        return _use_copy(j, part, name, game_version, loader, cheats, scan)
    finally:
        try:
            part.unlink(missing_ok=True)
            for d in reversed(made):  # a folder made only for the copy, when nothing was placed
                if not any(d.iterdir()):
                    d.rmdir()
        except OSError:
            pass


def _use_copy(j: Journal, src: Path, name: str, game_version: str, loader: str, cheats, scan) -> dict:
    """use_download's checks and placing, all on Ombri's own copy `src` (never the file in Downloads again)."""
    import zipfile  # noqa: PLC0415
    info = pc_read.jar_info(src)
    if info.get("loader") is None:
        raise Refused("not_a_mod", name)
    if info.get("loader") != loader:
        return {"ok": False, "tool": "use_download", "refused": "not_for_this_game", "made_for": info.get("loader")}
    if loader in ("forge", "neoforge"):
        meta, mc = {"name": info.get("id")}, info.get("minecraft")
        fits = _maven_fits(mc, game_version)
    else:
        try:
            with zipfile.ZipFile(src) as z:
                meta = json.loads(z.read("fabric.mod.json").decode("utf-8", "replace"), strict=False)
        except (OSError, KeyError, ValueError, zipfile.BadZipFile):
            raise Refused("not_a_mod", name) from None
        mc = (meta.get("depends") or {}).get("minecraft")
        fits = _mc_fits(mc, game_version)
    if not fits:
        return {"ok": False, "tool": "use_download", "refused": "not_for_this_game", "made_for": mc}
    blocked = {str(c).lower() for c in cheats or ()}
    words = {str(info.get("id") or "").lower(), str(meta.get("name") or "").lower()}
    if words & blocked or any(b and b in w for b in blocked for w in words) or {_plain(w) for w in words} & CHEAT_CLIENTS:
        raise Refused("cheat", name)
    verdict = scan_file(src, run=scan)
    if verdict != "clean":
        raise Refused("antivirus_" + verdict, name)  # a threat or no antivirus: nothing installed, the file stays
    if (j.roots["game"] / "mods" / name).exists():
        j.move_aside("game", f"mods/{name}")
    j.place("game", src, f"mods/{name}")
    return {"ok": True, "tool": "use_download", "installed": name, "mod": info.get("id"), "scanned": True}


# --------------------------------------------------------------------------- put_back

@_rolls_back
def put_back(j: Journal, name: str) -> dict:
    """A file set aside earlier (in a .ombri-antigos folder) brought back where it was."""
    j.guard()
    name = str(name or "")
    if Path(name).name != name or not _FILENAME_RE.match(name):
        raise Refused("put_back", name[:60])
    for folder in FOLDERS:
        aside = j.roots["game"] / folder / OLD_DIR / name
        if aside.is_file():
            j.move("game", f"{folder}/{OLD_DIR}/{name}", f"{folder}/{name}")
            return {"ok": True, "tool": "put_back", "back": name, "folder": folder}
    raise Refused("missing", name)


CHANGE_TOOLS = {"install": install, "set_aside": set_aside, "set_option": set_option,
                "set_launcher_ram": set_launcher_ram, "repair_version": repair_version}
