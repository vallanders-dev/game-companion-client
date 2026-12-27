"""client/news.py - which announcement the news panel shows, if any (0.3.0, 2026-12-25).

The server sends announcements as data in auth_ok (server/news.py). This module, with no Qt in it,
treats them as untrusted, and decides alone, on the player's PC:

- what was already seen stays seen (`news_seen.json` in the settings folder; no tester id, never sent);
- a game's announcement only goes to someone whose PC has seen that game;
- one panel a week at most, and none while a game is running, in front or behind.

"Try now" does one of ACTIONS and nothing else: `prefill` puts a text in the question box (the player
presses Enter), `settings` opens Settings. Design: docs/plans/2026-12-25_news_panel.md.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

LANGS = ("pt", "en", "es")
TITLE_MAX, BODY_MAX, TRY_MAX = 60, 220, 200     # the same three in server/news.py (eval/auto_checks.py)
IMAGE_MAX_BYTES = 300_000
IMAGE_SECONDS = 5.0
WIRE_MAX = 5
ACTIONS = ("prefill", "settings")               # the same list in server/news.py
WEEK_SECONDS = 7 * 24 * 3600
LAST_SHOWN = "_last_shown"                      # news_seen.json: {id: seconds, "_last_shown": seconds}

GAME_MAX = 40
_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,60}")                  # always with fullmatch: "$" lets a final newline by
_IMAGE = re.compile(r"[a-z0-9][a-z0-9_-]{0,60}\.(png|jpg)")
_MAGIC = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")


def _line(value, cap: int) -> str:
    """One clean line, cut to its cap: no newline or control character can reach the question box."""
    if not isinstance(value, str):
        return ""
    text = "".join(" " if ch < " " or ch == "\x7f" else ch for ch in value)
    return " ".join(text.split())[:cap]


def game_key(name) -> str:
    return "".join(ch for ch in str(name or "").casefold() if ch.isalnum())


def clean(raw) -> list[dict]:
    """The server's `news`, made safe: wrong types skip the announcement, unknown keys are dropped,
    an action this app doesn't know becomes None (the panel then shows "Ok" alone)."""
    out = []
    if not isinstance(raw, list):
        return out
    for item in raw[:WIRE_MAX]:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not _ID.fullmatch(item["id"]):
            continue
        texts = {}
        for lang in LANGS:
            src = item.get(lang) if isinstance(item.get(lang), dict) else {}
            texts[lang] = {"title": _line(src.get("title"), TITLE_MAX), "body": _line(src.get("body"), BODY_MAX),
                           "try_text": _line(src.get("try_text"), TRY_MAX)}
        if not any(texts[code]["title"] and texts[code]["body"] for code in ("pt", "en")):
            continue   # nothing complete to fall back on
        action = item.get("action") if item.get("action") in ACTIONS else None
        image = item.get("image") if isinstance(item.get("image"), str) and _IMAGE.fullmatch(item["image"]) else None
        game = _line(item.get("game"), GAME_MAX) or None
        out.append({"id": item["id"], "game": game, "action": action, "image": image, **texts})
    return out


def text_for(item: dict, lang: str) -> dict:
    """{title, body, try_text} in the app's language, pt then en as the fallback, as one set (a title
    in one language never sits over a body in another)."""
    for code in (lang, "pt", "en"):
        texts = item.get(code) or {}
        if texts.get("title") and texts.get("body"):
            return dict(texts)
    return {"title": "", "body": "", "try_text": ""}


def card(item: dict, lang: str) -> dict | None:
    """What the UI process draws: texts in one language and the action it may offer. `prefill` with
    no text to put is no action."""
    texts = text_for(item, lang)
    if not texts["title"]:
        return None
    action = item.get("action")
    if action == "prefill" and not texts["try_text"]:
        action = None
    return {"id": item["id"], "game": item.get("game"), "action": action, **texts}


def seen_path() -> Path:
    from client.config import USER_SETTINGS_DIR   # read at call time: a test points it at a scratch folder

    return USER_SETTINGS_DIR / "news_seen.json"


def load_seen(path: Path | None = None) -> dict:
    try:
        data = json.loads((path or seen_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: float(v) for k, v in data.items() if isinstance(k, str) and isinstance(v, (int, float))}


def mark_seen(news_id: str, now: float | None = None, path: Path | None = None, counts: bool = True) -> dict:
    """This announcement was shown. `counts=False`: reopened from Settings, so the week doesn't restart.
    Never raises; returns what is now known, saved or not."""
    path = path or seen_path()
    now = time.time() if now is None else now
    seen = load_seen(path)
    seen.setdefault(news_id, now)
    if counts:
        seen[LAST_SHOWN] = now
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(seen, sort_keys=True), encoding="utf-8")
    except OSError:
        pass
    return seen


def pick(items: list[dict], seen: dict, played: set[str], now: float, game_running: bool) -> dict | None:
    """The one announcement to show now, or None. `played`: game_key() of each game this PC has seen.
    `game_running`: a game is up, in front or behind (client/main.py `_game_running`)."""
    if game_running:
        return None
    last = seen.get(LAST_SHOWN)
    if last is not None and 0 <= now - last < WEEK_SECONDS:
        return None
    for item in items:   # the server sends the newest first
        if item["id"] in seen:
            continue
        if item.get("game") and game_key(item["game"]) not in played:
            continue
        return item
    return None


def played_games(current: str | None = None) -> set[str]:
    """The games this PC has seen (the local play history, when it is on) plus the one known now."""
    names = [current] if current else []
    try:
        from client import play_history

        names += [g["name"] for g in play_history.seen_games()]
    except Exception:  # noqa: BLE001 - no history: only the current game counts
        pass
    return {game_key(n) for n in names if game_key(n)}


def _http_get(url: str, timeout: float, max_bytes: int) -> bytes | None:
    """One GET with no redirect followed, `timeout` for the whole download (not per read: a server
    sending one byte at a time can't hold the thread), and never more than max_bytes + 1 read."""
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    deadline = time.monotonic() + timeout
    req = urllib.request.Request(url, headers={"User-Agent": "Ombri"})
    with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout) as resp:
        if resp.status != 200:
            return None
        chunks, size = [], 0
        while size <= max_bytes:
            if time.monotonic() > deadline:
                return None
            chunk = resp.read1(min(16384, max_bytes + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        return b"".join(chunks)


def fetch_image(base_url: str, name: str | None, timeout: float = IMAGE_SECONDS,
                max_bytes: int = IMAGE_MAX_BYTES, get=_http_get) -> bytes | None:
    """The announcement's image from our server, or None (the panel then has no image): a plain name,
    in time, small enough, and starting like a PNG or a JPEG. Qt decodes it later, as an image only."""
    if not isinstance(name, str) or not _IMAGE.fullmatch(name) or not base_url.startswith(("https://", "http://")):
        return None
    try:
        data = get(f"{base_url.rstrip('/')}/v1/news/image/{name}", timeout, max_bytes)
    except Exception:  # noqa: BLE001 - any failure is "no image"
        return None
    if not isinstance(data, bytes) or not data or len(data) > max_bytes or not data.startswith(_MAGIC):
        return None
    return data
