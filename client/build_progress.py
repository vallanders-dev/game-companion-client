"""client/build_progress.py - where the player stopped in each build, on this PC only.

Owner 2026-12-19: "Imagine I stop at a build and then have to leave the game. Does Ombri pick up
from where I left exactly?" Until then the build and its layer lived in memory and were lost when
the app closed. Now the last layer of each build (at most MAX_BUILDS, the newest kept, none older
than MAX_AGE_DAYS) sits in <folder>/build_progress.json: a build id, a layer, a time. Nothing else -
no tester id, no question - and it never leaves the PC except as the turn's own guide state (the
same way the open build's layer always went), so "continua a construção" and opening the same
build again can start where the player stopped. A build finished (its last layer done) is removed.

The folder is always passed in by the caller (main.py: %APPDATA%/Parca), never worked out here at
import, so a harness points it at a scratch folder.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

NAME = "build_progress.json"
MAX_BUILDS = 10
MAX_AGE_DAYS = 60
_ID = re.compile(r"[a-z0-9_]{1,64}")


def _file(folder: Path) -> Path:
    return Path(folder) / NAME


def load(folder: Path, now: float | None = None) -> dict[str, dict]:
    """{build id: {"layer": int, "at": epoch seconds}}, newest first; {} when there is none or it is
    unreadable (a broken file is just no progress, never an error for the player)."""
    now = time.time() if now is None else now
    try:
        raw = json.loads(_file(folder).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for gid, rec in (raw.items() if isinstance(raw, dict) else []):
        if not (isinstance(gid, str) and _ID.fullmatch(gid) and isinstance(rec, dict)):
            continue
        layer, at = rec.get("layer"), rec.get("at")
        if isinstance(layer, int) and 1 <= layer <= 999 and isinstance(at, (int, float)) \
                and now - at <= MAX_AGE_DAYS * 86400:
            out[gid] = {"layer": layer, "at": float(at)}
    return dict(sorted(out.items(), key=lambda kv: -kv[1]["at"])[:MAX_BUILDS])


def _write(folder: Path, data: dict) -> None:
    path = _file(folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(NAME + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def save(folder: Path, guide_id: str, layer: int, now: float | None = None) -> None:
    """The player is on `layer` of `guide_id` now."""
    if not (isinstance(guide_id, str) and _ID.fullmatch(guide_id)) or not isinstance(layer, int) or layer < 1:
        return
    now = time.time() if now is None else now
    data = load(folder, now)
    if data.get(guide_id, {}).get("layer") == layer:
        return  # nothing new (the state comes back on every pane change)
    data[guide_id] = {"layer": min(layer, 999), "at": now}
    data = dict(sorted(data.items(), key=lambda kv: -kv[1]["at"])[:MAX_BUILDS])
    try:
        _write(folder, data)
    except OSError:
        pass


def forget(folder: Path, guide_id: str) -> None:
    """The build was finished: nothing to resume."""
    data = load(folder)
    if guide_id in data:
        data.pop(guide_id)
        try:
            _write(folder, data)
        except OSError:
            pass


def layer_of(folder: Path, guide_id: str) -> int:
    """Where the player stopped in `guide_id`, 0 = never started (or finished)."""
    return int(load(folder).get(guide_id, {}).get("layer") or 0)


def for_turn(folder: Path) -> dict:
    """What a turn carries (`turn_start.guide.saved`): {build id: layer}, newest first."""
    return {gid: rec["layer"] for gid, rec in load(folder).items()}
