"""client/pending_writes.py - a kept yes that waits for the Minecraft Launcher
to close, written down so closing Ombri doesn't drop it (owner, 2026-12-03).

Three kinds, one job each (the newest yes wins):
  * "skin"   - the skin to put in the launcher's skin library (the 64x64 PNG
               as base64, its name, model and the launcher's thumbnail);
  * "fabric" - the Fabric profile to add to launcher_profiles.json (the game
               folder and the Minecraft version), after the mods went in.
  * "mods_update" - "atualiza meus mods" said with the game open: the game folder
               and the update plan; the files wait in mods/.ombri-update and are
               swapped in when the GAME closes (client/main._mods_update_keep).

The file sits next to the settings, on this PC only. It holds no tester id
and no question: only what the write needs. `at` is when the yes was given
(wall clock), so a restart keeps the same 6 h limit (skin_install.WAIT_MAX_S).
The folder always comes from the caller at call time - no path at import.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

FILE_NAME = "pending_writes.json"
KINDS = ("skin", "fabric", "mods_update")
MAX_BYTES = 256 * 1024  # a skin is a few KB; anything bigger is not ours


def _path(folder: Path) -> Path:
    return Path(folder) / FILE_NAME


def load(folder: Path) -> dict[str, dict]:
    """{kind: job} for the kinds we know, each with its `at`; {} when there is
    no file or it can't be read (a broken file is dropped, never trusted)."""
    p = _path(folder)
    try:
        if not p.is_file() or p.stat().st_size > MAX_BYTES:
            return {}
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}
    for kind in KINDS:
        job = data.get(kind)
        if isinstance(job, dict) and isinstance(job.get("at"), (int, float)):
            out[kind] = job
    return out


def _write(folder: Path, jobs: dict[str, dict]) -> None:
    p = _path(folder)
    if not jobs:
        try:
            p.unlink()
        except FileNotFoundError:
            pass
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(FILE_NAME + ".tmp")
    tmp.write_text(json.dumps(jobs), encoding="utf-8")
    os.replace(tmp, p)


def put(folder: Path, kind: str, job: dict, now: float | None = None) -> None:
    """Keep `job` for `kind` (replacing an older one of the same kind)."""
    if kind not in KINDS:
        raise ValueError(kind)
    jobs = load(folder)
    jobs[kind] = {**job, "at": time.time() if now is None else now}
    _write(folder, jobs)


def drop(folder: Path, kind: str) -> None:
    """The job of `kind` is done, cancelled or expired: forget it."""
    jobs = load(folder)
    if jobs.pop(kind, None) is not None:
        _write(folder, jobs)


def age(job: dict, now: float | None = None) -> float:
    """Seconds since the yes."""
    return max(0.0, (time.time() if now is None else now) - float(job.get("at") or 0))
