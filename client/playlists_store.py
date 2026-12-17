"""client/playlists_store.py - the playlists the player saved in Configurações >
Conexões ("jogo", "boss fight"), kept only on their own PC (phase 1,
docs/plans/2026-12-10_music_connectors.md).

What is kept: the name the player gave, the service, the playlist's id. Never a
tester id. The pasted link is not kept: only an id that passed the check below,
and the address opened is always built from it (`target()`), so nothing but a
Spotify or YouTube Music playlist can ever be opened from this file - not even
one edited by hand.

%APPDATA%/Parca/playlists.json, worked out when a function is called (never at
import); every function takes an explicit `path` so a test can use a scratch one.
"""
from __future__ import annotations

import json
import os
import re
import unicodedata
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

SERVICES = ("spotify", "youtube_music")
MAX_PLAYLISTS = 30
NAME_CHARS = 40
_IDS = {"spotify": re.compile(r"[A-Za-z0-9]{22}"), "youtube_music": re.compile(r"[A-Za-z0-9_-]{2,64}")}
# words around a spoken name: "toca minha playlist DE jogo"
_FILLER = {"de", "do", "da", "dos", "das", "del", "la", "el", "o", "a", "the", "my", "minha", "mi", "of", "for",
           "playlist"}


class PlaylistError(ValueError):
    """`code`: "link" / "name" / "taken" / "full" / "disk" (client/gui/ui_texts.py conn_err_*)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def default_path() -> Path:
    return Path(os.environ.get("APPDATA") or Path.home()) / "Parca" / "playlists.json"


def parse_link(link: str) -> tuple[str, str] | None:
    """(service, playlist id) of a pasted link, or None when it isn't one."""
    link = (link or "").strip()
    if link.startswith("spotify:playlist:"):
        pid = link.removeprefix("spotify:playlist:").split("?")[0]
        return ("spotify", pid) if _IDS["spotify"].fullmatch(pid) else None
    try:
        parts = urlsplit(link if "://" in link else f"https://{link}")
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    if host == "open.spotify.com":
        m = re.fullmatch(r"/(?:intl-[a-z-]+/)?playlist/([A-Za-z0-9]{22})/?", parts.path)
        return ("spotify", m.group(1)) if m else None
    # a playlist copied from YouTube itself is the same list on YouTube Music
    if host in ("music.youtube.com", "www.youtube.com", "youtube.com") and parts.path == "/playlist":
        pid = (parse_qs(parts.query).get("list") or [""])[0]
        return ("youtube_music", pid) if _IDS["youtube_music"].fullmatch(pid) else None
    return None


def target(item: dict, app: bool = True) -> str:
    """The address that opens this playlist; `app` False: in the browser."""
    if item["service"] == "spotify" and not app:
        return f"https://open.spotify.com/playlist/{item['id']}"
    if item["service"] == "spotify":
        return f"spotify:playlist:{item['id']}"
    return f"https://music.youtube.com/playlist?list={item['id']}"


def fold(name: str) -> str:
    text = unicodedata.normalize("NFKD", (name or "").lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^\w]+", " ", text).split())


def _loose(name: str) -> str:
    return " ".join(w for w in fold(name).split() if w not in _FILLER)


def _name(raw) -> str:
    return " ".join(raw.split())[:NAME_CHARS].strip() if isinstance(raw, str) else ""


def load(path: Path | None = None) -> list[dict]:
    """In the order they were saved. A missing or broken file is an empty list."""
    try:
        data = json.loads((path or default_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = data.get("playlists") if isinstance(data, dict) else None
    out: list[dict] = []
    for raw in items if isinstance(items, list) else []:
        if not isinstance(raw, dict):
            continue
        name, service, pid = _name(raw.get("name")), raw.get("service"), raw.get("id")
        if fold(name) and service in SERVICES and isinstance(pid, str) and _IDS[service].fullmatch(pid):
            out.append({"name": name, "service": service, "id": pid})
    return out[:MAX_PLAYLISTS]


def _write(items: list[dict], path: Path) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps({"playlists": items}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        raise PlaylistError("disk") from exc


def _free_name(name: str, items: list[dict]) -> str:
    name = _name(name)
    if not fold(name):
        raise PlaylistError("name")
    if any(fold(i["name"]) == fold(name) for i in items):
        raise PlaylistError("taken")
    return name


def add(name: str, link: str, service: str | None = None, path: Path | None = None) -> list[dict]:
    """Saves one; `service` = the row it was pasted in (another service's link is refused there)."""
    path = path or default_path()
    items = load(path)
    found = parse_link(link)
    if found is None or (service is not None and found[0] != service):
        raise PlaylistError("link")
    if len(items) >= MAX_PLAYLISTS:
        raise PlaylistError("full")
    items.append({"name": _free_name(name, items), "service": found[0], "id": found[1]})
    _write(items, path)
    return items


def rename(old: str, new: str, path: Path | None = None) -> list[dict]:
    path = path or default_path()
    items = load(path)
    for item in items:
        if item["name"] == old:
            item["name"] = _free_name(new, [i for i in items if i is not item])
            _write(items, path)
            break
    return items


def remove(name: str, path: Path | None = None) -> list[dict]:
    path = path or default_path()
    items = load(path)
    kept = [i for i in items if i["name"] != name]
    if len(kept) != len(items):
        _write(kept, path)
    return kept


def find(spoken: str, items: list[dict]) -> dict | None:
    """The playlist the player named, or None - never a guess. No name said
    ("toca minha playlist") = the only one saved."""
    if not fold(spoken):
        return items[0] if len(items) == 1 else None
    exact = [i for i in items if fold(i["name"]) == fold(spoken)]
    if exact:
        return exact[0]
    loose = [i for i in items if _loose(spoken) and _loose(i["name"]) == _loose(spoken)]
    return loose[0] if len(loose) == 1 else None
