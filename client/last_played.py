"""Which Minecraft Java the player last played, known with the game CLOSED (owner, 2026-12-16: "unless I
turn on Minecraft and then turn it off, he doesn't know it's Minecraft"). For the mods and repair requests
only: "atualiza meus mods" said with no game open.

`work_out()` takes the newest of what is written down, never a guess between two:
  * what client/game_context.py read while the game ran: this run, or an earlier one (kept in
    %APPDATA%/Parca/last_minecraft.json: version, loader, folder, launcher and when, nothing else);
  * the official launcher's launcher_profiles.json: the profile with the newest lastUsed
    (client/agent/pc_read.py reads it).
Then that folder's logs/latest.log is the witness: the game itself writes "Loading Minecraft 26.3 with
Fabric Loader 0.19.5" when it starts. A start later than the record means another launcher (TLauncher
shares .minecraft) ran something since: the log's version is taken when it says one, else "unsure".

state: "ok" | "none" (no Minecraft Java found) | "unsure" (found, but not which was played last) |
"reading" (Ombri just started). Read by a background thread (`start()`); `get()` is memory only, so a
question never waits for it. The folder never leaves this PC: `field()` is all that is sent.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from calendar import timegm
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from client import game_context

REFRESH_S = 20.0
LAUNCH_SLACK_S = 30 * 60   # the launcher notes lastUsed, then may download for a while before the game logs
CLOCK_SLACK_S = 60
LOG_HEAD_BYTES = 64 * 1024
FILE_NAME = "last_minecraft.json"
_LAUNCHERS = {name for name, _marks in game_context.LAUNCHER_MARKS} | {"official", "other"}

# the game's own first lines: Fabric and Quilt name both; Forge / NeoForge print their arguments
_LOG_LOADER_RE = re.compile(r"Loading Minecraft (\S+) with (Fabric|Quilt) Loader", re.I)
_LOG_FML_RE = re.compile(r"--fml\.mcVersion[,\s]+([0-9][\w.-]*)", re.I)
_LOG_FORGE_RE = re.compile(r"--version[,\s]+([0-9][\w.]*)-(forge|neoforge)-[\w.-]+", re.I)   # Forge 26.3 has no --fml.mcVersion
_LOG_TIME_RE = re.compile(r"^\[(?:\d{1,2}\w{3}\d{4} )?(\d\d):(\d\d):(\d\d)")


@dataclass(frozen=True)
class LastPlayed:
    state: str
    version: str | None = None
    loader: str | None = None      # fabric / quilt / neoforge / forge; None = vanilla
    game_dir: str | None = None    # stays on this PC
    launcher: str | None = None    # a game_context.LAUNCHER_MARKS key, "official" or "other"
    at: float = 0.0

    def same_install(self, other: "LastPlayed") -> bool:
        return (self.state == other.state == "ok" and _same_dir(self.game_dir, other.game_dir)
                and self.version == other.version and self.loader == other.loader)


READING = LastPlayed("reading")
_LOCK = threading.Lock()
_CACHE: dict = {"value": READING}
_STARTED = threading.Event()


def _same_dir(a, b) -> bool:
    return bool(a) and bool(b) and os.path.normcase(os.path.normpath(str(a))) == os.path.normcase(os.path.normpath(str(b)))


# ---------------------------------------------------------------- the sources (each [] / None on any slip)

def _store_path() -> Path:
    """Worked out at call time (a test points APPDATA at a scratch folder)."""
    return Path(os.environ.get("APPDATA") or Path.home()) / "Parca" / FILE_NAME


def _from_run() -> LastPlayed | None:
    t = game_context.java_last_read()
    if not t.get("game_dir") or not t.get("version"):
        return None
    return LastPlayed("ok", t["version"], t.get("loader"), str(t["game_dir"]), t.get("launcher"), float(t["at"]))


def _from_disk() -> LastPlayed | None:
    try:
        raw = json.loads(_store_path().read_text(encoding="utf-8"))
        version, loader, folder = raw.get("version"), raw.get("loader"), raw.get("game_dir")
        if not (isinstance(version, str) and game_context.is_version(version) and isinstance(folder, str)
                and Path(folder).is_dir()):
            return None
        return LastPlayed("ok", version, loader if loader in ("fabric", "quilt", "neoforge", "forge") else None, folder,
                          raw.get("launcher") if raw.get("launcher") in _LAUNCHERS else "other", float(raw.get("at") or 0))
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _remember(value: LastPlayed) -> None:
    """Version, loader, folder, launcher and when. Swapped in whole; a failed write costs nothing."""
    path = _store_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(FILE_NAME + ".tmp")
        tmp.write_text(json.dumps({"version": value.version, "loader": value.loader, "game_dir": value.game_dir,
                                   "launcher": value.launcher, "at": value.at}), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def _when(stamp: str) -> float:
    """The launcher's "2026-12-15T01:24:47.232Z" as epoch seconds; 0 for its 1970 "never" or anything odd."""
    try:
        at = timegm(time.strptime(str(stamp)[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return 0.0
    return float(at) if at > 86400 * 365 else 0.0


def _from_profiles(launcher_dir: Path) -> list[LastPlayed]:
    """The official launcher's most recently used profile; more than one only when they tie."""
    from client.agent import pc_read
    out = []
    try:
        for p in pc_read.read_profiles(launcher_dir):
            at = _when(p["last_used"])
            if not at:
                continue
            vid = pc_read.resolve_version_id(launcher_dir, p)
            folder = p["game_dir"] if isinstance(p["game_dir"], str) and p["game_dir"].strip() else str(launcher_dir)
            # the version's own file too: "neoforge-21.1.268" and a renamed profile name no game version
            loader, version = pc_read.version_facts(launcher_dir, vid)
            out.append(LastPlayed("ok", version, loader, folder, "official", at))
    except Exception:  # noqa: BLE001 - a launcher file in a shape we don't know: no record from it
        return []
    newest = max((p.at for p in out), default=0.0)
    return [p for p in out if p.at == newest]


def read_log(game_dir: str | Path) -> dict | None:
    """{"started", "version", "loader"} of the last start the game logged in this folder, or None. Version
    None = the log doesn't say (plain Minecraft never does)."""
    path = Path(game_dir) / "logs" / "latest.log"
    try:
        ended = path.stat().st_mtime
        with open(path, "rb") as f:
            text = f.read(LOG_HEAD_BYTES).decode("utf-8", "replace")
    except OSError:
        return None
    started = ended
    m = _LOG_TIME_RE.match(text)
    if m:
        # the lines carry the time and no date: the last such time before the file's last write
        day = datetime.fromtimestamp(ended)
        try:
            first = day.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=int(m.group(3)), microsecond=0)
        except ValueError:
            first = day
        started = (first if first <= day else first - timedelta(days=1)).timestamp()
    version = loader = None
    m = _LOG_LOADER_RE.search(text)
    if m:
        version, loader = game_context.java_version_from_id(m.group(1)), m.group(2).lower()
    else:
        m = _LOG_FML_RE.search(text)
        if m:
            version = game_context.java_version_from_id(m.group(1))
            loader = "neoforge" if "neoforge" in text.lower() else "forge"
        elif m := _LOG_FORGE_RE.search(text):
            version, loader = game_context.java_version_from_id(m.group(1)), m.group(2).lower()
    return {"started": started, "version": version, "loader": loader if version else None}


def _launcher_beside(folder: str) -> str:
    """Who else starts games in this folder, when it wasn't the official launcher's profile."""
    from client.agent import pc_read
    found = [name for name in pc_read.launchers_found(Path(folder)) if name != "official"]
    return found[0] if len(found) == 1 else "other"


# ---------------------------------------------------------------- the decision

def work_out(launcher_dir: Path | None = None) -> LastPlayed:
    """Reads the files above now. Not for a question's path: use `get()`."""
    from client.agent import pc_read
    ldir = launcher_dir or pc_read.default_launcher_dir()
    profiles = _from_profiles(ldir)
    seen = [r for r in (_from_run(), _from_disk()) if r is not None]
    remembered = max(seen, key=lambda r: r.at) if seen else None
    if remembered and (not profiles or remembered.at >= profiles[0].at):
        records, slack = [remembered], CLOCK_SLACK_S
    else:
        records, slack = profiles, LAUNCH_SLACK_S
    if not records:
        log = read_log(ldir)
        if log and log["version"]:
            return LastPlayed("ok", log["version"], log["loader"], str(ldir), _launcher_beside(str(ldir)), log["started"])
        there = any((ldir / name).exists() for name in ("options.txt", "saves", "versions", "launcher_profiles.json"))
        return LastPlayed("unsure" if there else "none")
    if len({(os.path.normcase(r.game_dir), r.version, r.loader) for r in records}) > 1:
        return LastPlayed("unsure")  # two profiles with the same time: nothing says which
    best = records[0]
    if not Path(best.game_dir).is_dir():
        return LastPlayed("unsure")
    log = read_log(best.game_dir)
    if not _same_dir(best.game_dir, ldir):
        beside = read_log(ldir)
        if beside and beside["started"] > max(best.at + slack, log["started"] if log else 0.0):
            best, log = LastPlayed("ok", game_dir=str(ldir), at=best.at), beside  # .minecraft was played after it
    if log and log["started"] > best.at + slack:
        # the game started here after the record: another launcher, or Ombri was closed
        if not log["version"]:
            return LastPlayed("unsure")
        launcher = best.launcher if (log["version"], log["loader"]) == (best.version, best.loader) \
            else _launcher_beside(best.game_dir)
        return LastPlayed("ok", log["version"], log["loader"], best.game_dir, launcher, log["started"])
    if log and log["version"] and log["started"] >= best.at - CLOCK_SLACK_S and best is not remembered:
        # this very launch, in the game's own words ("neoforge-21.1.80" names no game version)
        return LastPlayed("ok", log["version"], log["loader"], best.game_dir, best.launcher, best.at)
    return best if best.version else LastPlayed("unsure")


def refresh(launcher_dir: Path | None = None) -> LastPlayed:
    """Work it out again and keep it. Never raises."""
    try:
        run, kept = _from_run(), _from_disk()
        if run is not None and (kept is None or run.at > kept.at):
            _remember(run)
        value = work_out(launcher_dir)
    except Exception:  # noqa: BLE001 - a reader slip: honestly unknown, never a guess
        value = LastPlayed("unsure")
    with _LOCK:
        _CACHE["value"] = value
    return value


def get() -> LastPlayed:
    """What is known now, from memory: no file is read here."""
    run = _from_run()
    with _LOCK:
        value = _CACHE["value"]
    return run if run is not None and (value.state != "ok" or run.at > value.at) else value


def field(value: LastPlayed, mods_read: bool) -> dict:
    """`turn_start.mods.closed`: the game is NOT running; what was played last, for the mods and repair
    requests only. Never the folder. `mods_read`: its mods/ was really looked at, so an empty
    `mod_hashes` means no mods. Older servers drop the key."""
    out: dict = {"state": value.state, "mods_read": bool(mods_read)}
    if value.state == "ok":
        out.update(edition="java", version=value.version, loader=value.loader)
    return out


def start(on_known=None) -> None:
    """The background reader, once per run: every REFRESH_S. `on_known(game_dir)` after each read
    (client/main.py hashes the mods there, so the first question already finds them)."""
    if _STARTED.is_set():
        return
    _STARTED.set()

    def loop() -> None:
        while True:
            value = refresh()
            if on_known is not None and value.state == "ok":
                try:
                    on_known(value.game_dir)
                except Exception:  # noqa: BLE001 - the mods stay "not read yet"
                    pass
            time.sleep(REFRESH_S)

    threading.Thread(target=loop, name="last-played", daemon=True).start()
