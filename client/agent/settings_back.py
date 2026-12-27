"""Desfazer on a settings file somebody else wrote since (owner, 2026-12-23): only what the job changed goes back.

The game rewrites options.txt every time it closes and the launcher its profiles, so days after a job the file holds
the player's own later changes too: a key, the volume, a new launcher profile. Putting the job's old copy back lost
them. Here the job's own change is the difference between the copy from before it and what it wrote; that difference is
taken out of the file as it is now, and everything else in it stays.

put_back() answers None whenever that can't be done for certain (a file it can't read, a key written twice, a kind it
doesn't know): the caller then puts the whole old copy back, as before, and keeps the newer file aside.
"""
from __future__ import annotations

import json
import re

_LINES = (".txt", ".properties", ".cfg", ".toml")
_KV = re.compile(rb"^\s*(?P<key>[^\s:=#;\[{}][^:=]*?)\s*[:=]")
_SECTION = re.compile(rb"^\s*(\[.*\])\s*(?:#.*)?$")
_BOM = b"\xef\xbb\xbf"
_GONE = object()


def mergeable(rel: str) -> bool:
    """Whether put_back() knows this file. Never a version file (versions/*.json): that one is right only whole."""
    low = rel.replace("\\", "/").lower()
    return low == "launcher_profiles.json" or (low == "options.txt" or low.startswith("config/")) and low.endswith((".json", *_LINES))


def put_back(rel: str, before: bytes, after: bytes, now: bytes) -> bytes | None:
    """`now` without what changed from `before` to `after`; None = not for certain."""
    if not mergeable(rel):
        return None
    try:
        if rel.lower().endswith(".json"):
            return _json(before, after, now)
        return _by_line(rel, before, after, now)
    except (ValueError, KeyError, TypeError, RecursionError):
        return None


# ---- one setting a line (options.txt, .properties, .cfg, .toml) ----------------------------------------------
def _read(data: bytes) -> tuple[list[bytes], dict]:
    """The lines, and (section, key) -> the line's index. ValueError for a key written twice: which one counts is a guess."""
    lines, at, section = data.removeprefix(_BOM).split(b"\n"), {}, b""
    for i, line in enumerate(lines):
        head = _SECTION.match(line)
        if head:
            section = head.group(1)
            continue
        m = _KV.match(line)
        if m:
            key = (section, m.group("key").strip(b' "'))
            if key in at:
                raise ValueError("a key written twice")
            at[key] = i
    return lines, at


def _apply(data: bytes, back: dict) -> bytes:
    """`data` with each key's line as in `back` (None = the line goes), its own line ends kept."""
    lines, at = _read(data)
    drop = set()
    for key, line in back.items():
        i = at.get(key)
        if i is None:
            continue  # the game or the player took that line out since: nothing of the job is left in it
        if line is None:
            drop.add(i)
        else:
            lines[i] = line + (b"\r" if lines[i].endswith(b"\r") else b"")
    out = b"\n".join(ln for i, ln in enumerate(lines) if i not in drop)
    return (_BOM if data.startswith(_BOM) else b"") + out


def _by_line(rel: str, before: bytes, after: bytes, now: bytes) -> bytes | None:
    (old, old_at), (new, new_at) = _read(before), _read(after)
    back = {}
    for key, i in new_at.items():
        was = old[old_at[key]].rstrip(b"\r") if key in old_at else None
        if was != new[i].rstrip(b"\r"):
            back[key] = was
    if [x.rstrip() for x in _apply(after, back).split(b"\n") if x.strip()] != [x.rstrip() for x in before.split(b"\n") if x.strip()]:
        return None  # the job changed something these lines don't show
    if rel.lower() == "options.txt":
        _keep_custom(back, old, old_at, now)
    out = _apply(now, back)
    if rel.lower().endswith(".toml"):
        import tomllib  # noqa: PLC0415
        tomllib.loads(out.decode("utf-8-sig"))
    return out


def _keep_custom(back: dict, old: list[bytes], old_at: dict, now: bytes) -> None:
    """The preset the job moved to "custom" stays there when the player changed another setting it owns since: the old
    preset would write over that one at the game's next start."""
    from client.agent.changes import PRESET_KEYS  # noqa: PLC0415
    preset = (b"", b"graphicsPreset")
    if preset not in back:
        return
    lines, at = _read(now)
    for name in PRESET_KEYS:
        key = (b"", name.encode("ascii"))
        if key not in back and key in at and key in old_at and lines[at[key]].rstrip(b"\r") != old[old_at[key]].rstrip(b"\r"):
            del back[preset]
            return


# ---- JSON ------------------------------------------------------------------------------------------------------
def _changes(old, new, path=()) -> dict:
    """path -> the old value (_GONE = it wasn't there), for each value that differs. A list counts as one value."""
    if not (isinstance(old, dict) and isinstance(new, dict)):
        return {} if type(old) is type(new) and old == new else {path: old}
    if set(old) - set(new):
        raise ValueError("a key taken out")
    out = {}
    for k, v in new.items():
        out.update(_changes(old[k], v, (*path, k)) if k in old else {(*path, k): _GONE})
    return out


def _json(before: bytes, after: bytes, now: bytes) -> bytes | None:
    old, new, doc = (json.loads(d.decode("utf-8-sig")) for d in (before, after, now))
    if not (isinstance(old, dict) and isinstance(new, dict) and isinstance(doc, dict)):
        return None
    for path, value in _changes(old, new).items():
        node = doc
        for part in path[:-1]:
            node = node.get(part) if isinstance(node, dict) else None
        if not isinstance(node, dict) or path[-1] not in node:
            continue  # gone since, with the profile or section it was in
        if value is _GONE:
            del node[path[-1]]
        else:
            node[path[-1]] = value
    text = now.decode("utf-8-sig")
    indent = next((len(ln) - len(ln.lstrip(" ")) for ln in text.splitlines()[1:] if ln.strip()), 0) or None
    out = json.dumps(doc, indent=indent, ensure_ascii=False).encode("utf-8")
    if now.endswith(b"\n"):
        out += b"\n"
    if b"\r\n" in now:
        out = out.replace(b"\n", b"\r\n")
    return (_BOM if now.startswith(_BOM) else b"") + out
