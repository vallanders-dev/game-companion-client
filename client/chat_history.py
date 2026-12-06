"""client/chat_history.py - the chat's History tab: past conversations kept
on the player's own PC (owner, 2026-12-03; the CLAUDE.md exception to "nothing
on disk links a question to a tester": the player's own PC only, no tester id
or token in it, never sent anywhere, can be turned off and cleared).

One session = one sitting with one game: a new one starts when the game
changes or after SESSION_GAP_S with no turn. A restart of Ombri inside that
gap carries on the same session. Each session is one JSON file in
%APPDATA%/Parca/history/ (the folder is always passed in by the caller,
worked out at call time - never at import; a test points it at a scratch
folder). Writes go to a temp file and are swapped in.

What a turn keeps: the question, the answer, its time, the game, the link
cards (as the chat drew them) and a skin's small preview. Never a
screenshot, a tester id, a token or the server's turn id.

Titles are free (no model call): the session's first question, trimmed. The
list shows it with the game and the date.

Limits: the newest MAX_SESSIONS, none older than MAX_DAYS, MAX_TURNS per
session; texts and previews are capped.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

DIR_NAME = "history"
SESSION_GAP_S = 30 * 60
MAX_SESSIONS = 300
MAX_DAYS = 90
MAX_TURNS = 200
MAX_TEXT = 8000
MAX_TITLE = 60
MAX_CARDS = 6
MAX_PREVIEW_B64 = 200_000
MAX_FILE_BYTES = 4 * 1024 * 1024
_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}$")


def folder(base: Path) -> Path:
    """The history folder under the settings folder `base`."""
    return Path(base) / DIR_NAME


def title_of(question: str) -> str:
    text = " ".join(str(question or "").split())
    if len(text) <= MAX_TITLE:
        return text
    cut = text[:MAX_TITLE].rsplit(" ", 1)[0] or text[:MAX_TITLE]
    return cut.rstrip(",.;:!?") + "…"


def _clean_turn(turn: dict, now: float) -> dict | None:
    q = str(turn.get("q") or "")[:MAX_TEXT]
    a = str(turn.get("a") or "")[:MAX_TEXT]
    out: dict = {"q": q, "a": a, "ts": float(turn.get("ts") or now), "game": str(turn.get("game") or "")[:80]}
    cards = turn.get("cards")
    if isinstance(cards, list):
        keep = []
        for c in cards[:MAX_CARDS]:
            if isinstance(c, dict):
                keep.append({k: str(c.get(k) or "")[:500] for k in ("url", "title", "site", "kind", "thumb")
                             if c.get(k)})
        if keep:
            out["cards"] = keep
    skin = turn.get("skin")
    if isinstance(skin, dict) and isinstance(skin.get("preview"), str) and len(skin["preview"]) <= MAX_PREVIEW_B64:
        out["skin"] = {"name": str(skin.get("name") or "skin")[:40], "preview": skin["preview"]}
    if not (q or a or out.get("cards") or out.get("skin")):
        return None
    return out


def _read(path: Path) -> dict | None:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("turns"), list):
        return None
    return data


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _new_id(now: float) -> str:
    return time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + "-" + os.urandom(2).hex()


def _files(base: Path) -> list[Path]:
    d = folder(base)
    if not d.is_dir():
        return []
    return sorted((p for p in d.glob("*.json") if _ID_RE.match(p.stem)), key=lambda p: p.stem, reverse=True)


def add_turn(base: Path, turn: dict, now: float | None = None) -> str | None:
    """Keep `turn` ({q, a, ts, game, cards?, skin?}) in the current session,
    or a new one (another game, or SESSION_GAP_S since the last turn).
    Returns the session id, None when there was nothing to keep."""
    now = time.time() if now is None else now
    clean = _clean_turn(turn, now)
    if clean is None:
        return None
    files = _files(base)
    latest = _read(files[0]) if files else None
    if latest is not None and latest.get("game", "") == clean["game"] \
            and 0 <= now - float(latest.get("updated") or 0) < SESSION_GAP_S and len(latest["turns"]) < MAX_TURNS:
        data, path = latest, files[0]
    else:
        sid = _new_id(now)
        data = {"id": sid, "game": clean["game"], "started": now, "title": "", "turns": []}
        path = folder(base) / f"{sid}.json"
    data["turns"].append(clean)
    data["updated"] = now
    if not data.get("title") and clean["q"]:
        data["title"] = title_of(clean["q"])
    _write(path, data)
    prune(base, now)
    return str(data["id"])


def list_sessions(base: Path) -> list[dict]:
    """Newest first: {id, title, game, started, updated, count}."""
    out = []
    for p in _files(base):
        data = _read(p)
        if data is None:
            continue
        turns = data["turns"]
        title = data.get("title") or (title_of(turns[0].get("a", "")) if turns else "")
        out.append({"id": p.stem, "title": title, "game": data.get("game", ""),
                    "started": float(data.get("started") or 0), "updated": float(data.get("updated") or 0),
                    "count": len(turns)})
    return out


def load(base: Path, session_id: str) -> dict | None:
    """One session, or None (unknown id, a broken file)."""
    if not _ID_RE.match(str(session_id or "")):
        return None
    path = folder(base) / f"{session_id}.json"
    return _read(path) if path.is_file() else None


def prune(base: Path, now: float | None = None) -> int:
    """Drop sessions past MAX_DAYS and beyond the newest MAX_SESSIONS."""
    now = time.time() if now is None else now
    gone = 0
    for i, p in enumerate(_files(base)):
        old = False
        if i >= MAX_SESSIONS:
            old = True
        else:
            try:
                old = now - p.stat().st_mtime > MAX_DAYS * 86400
            except OSError:
                continue
        if old:
            try:
                p.unlink()
                gone += 1
            except OSError:
                pass
    return gone


def clear(base: Path) -> int:
    """"Limpar histórico": every session file goes. Returns how many."""
    n = 0
    for p in _files(base):
        try:
            p.unlink()
            n += 1
        except OSError:
            pass
    return n


def enabled(settings: dict) -> bool:
    """On unless the player turned it off (settings.json "chat_history": false)."""
    return settings.get("chat_history") is not False
