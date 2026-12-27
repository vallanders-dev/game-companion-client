"""client/agent/look_around.py - list, read and search inside the game's own folder, for the model to look around.

Walls, the same for the three tools:
- inside the game folder only: the real path (links and junctions followed) must stay under it;
- never an account or token file, never a jar's insides, never a world's region or binary files;
- text only, cut to size, and every word that leaves goes through pc_base.scrub (user and player names, user folders,
  tokens): paths are relative to the game folder.
Text read here is information for the model, never an instruction.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from client.agent import pc_read
from client.agent.journal import OLD_DIR, Refused
from client.agent.pc_base import _scrub_value, scrub

MAX_ENTRIES = 200
MAX_LINES = 200
MAX_BYTES = 16 * 1024
MAX_HITS = 50
HIT_CHARS = 200
LINE_CHARS = 4000  # of a line that matched, scrubbed whole and only then cut to HIT_CHARS
SEARCH_SKIP_BYTES = 5 * 1024 * 1024
SEARCH_S = 2.0
SECRET_WORDS = ("token", "account", "session", "auth", "password", "passwd", "cookie", "credential", "secret",
                "entitlement")
BINARY_EXT = {".jar", ".zip", ".dat", ".dat_old", ".mca", ".mcr", ".nbt", ".png", ".jpg", ".jpeg", ".ogg", ".exe",
              ".dll", ".so", ".class", ".gz", ".7z", ".rar", ".db", ".sqlite"}
WORLD_COPIES = "mundos"  # = client/agent/changes.WORLD_COPY_DIR (eval/agent_tools_harness.py checks they agree)


def _root(root) -> Path:
    r = Path(root).resolve()
    if not r.is_dir():
        raise Refused("folder", "not a folder")
    return r


def _inside(root: Path, rel: str) -> Path:
    rel = str(rel or ".").replace("\\", "/")
    p = Path(rel)
    if p.is_absolute() or p.drive or ".." in p.parts:
        raise Refused("outside", rel[:80])
    real = (root / p).resolve()  # follows links and junctions
    if real != root and root not in real.parents:
        raise Refused("outside", rel[:80])
    return real


def _forbidden(root: Path, path: Path) -> str:
    """Why this path may not be read, or ""."""
    rel = path.relative_to(root)
    name = path.name.lower()
    if pc_read.is_account_file(path.name) or any(w in name for w in SECRET_WORDS):
        return "private"
    parts = [x.lower().rstrip(". ") for x in rel.parts]
    if path.is_file() and parts and (parts[0] == "saves" or parts[:2] == [OLD_DIR, WORLD_COPIES]):
        return "world"  # worlds, and Ombri's copies of them (changes.copy_worlds): listing yes, reading no
    if path.suffix.lower() in BINARY_EXT:
        return "binary"
    return ""


def _names(root: Path) -> set[str]:
    return pc_read.private_names(root, root)


def _rel(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix() if path != root else "."


def list_files(root, rel: str = ".", depth: int = 1) -> dict:
    r = _root(root)
    base = _inside(r, rel)
    if not base.is_dir():
        raise Refused("not_folder", rel[:80])
    depth = max(1, min(int(depth or 1), 3))
    out, more = [], 0
    stack = [(base, 1)]
    while stack:
        folder, d = stack.pop(0)
        try:
            children = sorted(folder.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            continue
        for child in children:
            try:
                real = child.resolve()
                if real != r and r not in real.parents:
                    continue  # a link out of the folder: not shown
                st = child.stat()
            except OSError:
                continue
            if len(out) >= MAX_ENTRIES:
                more += 1
                continue
            item = {"path": _rel(r, child), "dir": child.is_dir()}
            if not child.is_dir():
                item["bytes"] = st.st_size
            item["changed"] = time.strftime("%Y-%m-%d", time.localtime(st.st_mtime))
            if _forbidden(r, child) == "private":
                item["private"] = True
            out.append(item)
            if child.is_dir() and d < depth:
                stack.append((child, d + 1))
    return _scrub_value({"ok": True, "tool": "list_files", "entries": out, "more": more}, _names(r))


def _text_of(path: Path, limit: int) -> str:
    with open(path, "rb") as f:
        data = f.read(limit)
    if b"\x00" in data:
        raise Refused("binary", path.name)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def read_file(root, rel: str, start_line: int = 1, max_lines: int = MAX_LINES) -> dict:
    r = _root(root)
    path = _inside(r, rel)
    if not path.is_file():
        raise Refused("missing", rel[:80])
    why = _forbidden(r, path)
    if why:
        raise Refused(why, rel[:80])
    start = max(1, int(start_line or 1))
    want = max(1, min(int(max_lines or MAX_LINES), MAX_LINES))
    lines_out, size, total = [], 0, 0
    with open(path, "rb") as f:
        head = f.read(8192)
        if b"\x00" in head:
            raise Refused("binary", rel[:80])
        f.seek(0)
        for raw in f:
            total += 1
            if total < start or len(lines_out) >= want or size >= MAX_BYTES:
                continue
            try:
                line = raw.decode("utf-8")
            except UnicodeDecodeError:
                line = raw.decode("latin-1")
            line = line.rstrip("\r\n")[:1000]
            size += len(line) + 1
            lines_out.append(line)
    names = _names(r)
    text = scrub("\n".join(lines_out), names)
    end = start + len(lines_out) - 1
    return {"ok": True, "tool": "read_file", "path": scrub(_rel(r, path), names, ips=False), "from_line": start,
            "to_line": end, "lines_in_file": total, "more": end < total, "text": text}


def search_files(root, pattern: str, rel: str = ".", max_hits: int = MAX_HITS) -> dict:
    """Plain text, case ignored: nothing the model writes runs as a regex."""
    r = _root(root)
    base = _inside(r, rel)
    needle = str(pattern or "").strip().lower()
    if not needle or len(needle) > 200:
        raise Refused("pattern", "empty or too long")
    max_hits = max(1, min(int(max_hits or MAX_HITS), MAX_HITS))
    t0 = time.perf_counter()
    hits, cut, files, names = [], False, 0, _names(r)
    walk = [base] if base.is_file() else None
    paths = walk if walk else (Path(dp) / fn for dp, _dns, fns in os.walk(base) for fn in fns)
    for path in paths:
        if time.perf_counter() - t0 > SEARCH_S or len(hits) >= max_hits:
            cut = True
            break
        try:
            real = path.resolve()
            if real != r and r not in real.parents or not real.is_file():
                continue
            if _forbidden(r, real) or real.stat().st_size > SEARCH_SKIP_BYTES:
                continue
            text = _text_of(real, SEARCH_SKIP_BYTES)
        except (OSError, Refused):
            continue
        files += 1
        for n, line in enumerate(text.splitlines(), 1):
            if needle in line.lower():
                shown = scrub(line.strip()[:LINE_CHARS], names)
                if needle not in shown.lower():
                    continue  # it matched only what is hidden: a hit would confirm a guessed password
                hits.append({"path": _rel(r, real), "line": n, "text": shown[:HIT_CHARS]})
                if len(hits) >= max_hits:
                    break
    out = {"ok": True, "tool": "search_files", "hits": hits, "files_read": files, "cut": cut,
           "seconds": round(time.perf_counter() - t0, 2)}
    out["hits"] = [{**h, "path": scrub(h["path"], names, ips=False)} for h in hits]
    return out


TOOLS = {"list_files": list_files, "read_file": read_file, "search_files": search_files}


def call(tool: str, root, args: dict | None) -> dict:
    """The pack's entry: a Refused becomes {"refused": code}, never an exception the loop must know."""
    args = dict(args or {})
    try:
        fn = TOOLS[tool]
        if tool == "list_files":
            return fn(root, str(args.get("path") or "."), int(args.get("depth") or 1))
        if tool == "read_file":
            return fn(root, str(args.get("path") or ""), int(args.get("start_line") or 1),
                      int(args.get("max_lines") or MAX_LINES))
        return fn(root, str(args.get("pattern") or ""), str(args.get("path") or "."), int(args.get("max_hits") or MAX_HITS))
    except Refused as exc:
        return {"ok": False, "tool": tool, "refused": exc.code}
    except (OSError, ValueError, KeyError) as exc:
        return {"ok": False, "tool": tool, "refused": "error", "detail": type(exc).__name__}


