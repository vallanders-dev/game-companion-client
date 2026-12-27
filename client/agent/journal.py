"""The undo journal of one agent task (plan item A5; BUILD_ARCHITECTURE.md "Atomic changes").

Every change goes through a Journal, which RECORDS it before it happens and then does it atomically:
  write_file(root, rel, data)   the old bytes are saved first (or "there was no file"), then the new
                                bytes go to a temp file that is renamed over the old one
  place(root, part, rel)        a downloaded temp file renamed into place (nothing was there)
  move_aside(root, rel)         the file moved into <its folder>/.ombri-antigos/ - never deleted
undo() walks the entries backwards and puts every byte back: a rewritten file gets its old bytes,
a moved file comes back, a new file goes to .ombri-antigos/desfeitos/ (never deleted). A file the
game or the player changed after the task is kept aside too before the old bytes go back; once the job
is over, a settings file changed since only loses what the job wrote (client/agent/settings_back.py).

The journal lives in the game folder (`<game>/.ombri-antigos/.journal/<task>/`), so Desfazer still
works after the app restarts (`Journal.latest()`), and nothing about it leaves the PC.

Destructive code only against a real game folder: `safe_root()` refuses a folder that holds .git,
a drive root, the home folder itself, or a folder with none of a game folder's marks. Every path is
given at call time; nothing is bound at import.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from pathlib import Path

from client.agent import settings_back

OLD_DIR = ".ombri-antigos"          # same folder name client/mod_install.py moves old files into
JOURNAL_DIR = ".journal"
UNDONE_DIR = "desfeitos"
GAME_MARKS = ("options.txt", "mods", "versions", "launcher_profiles.json", "saves")


class Refused(Exception):
    """A change the code will not make (the server words it for the player). `code` is short."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


def sha256_of(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


class TaskFailed(Exception):
    """A change step failed (a locked file, the antivirus, a disk error, a bad reply) and the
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


def _abort(j: Journal, cls: type, title: str, err: BaseException):
    raise cls(title, j.rollback()) from err


def rolls_back(fn):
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


def safe_root(path: str | Path, marks: tuple[str, ...] = GAME_MARKS) -> Path:
    """`path` resolved, if it is a folder this code may change; Refused otherwise."""
    root = Path(path).resolve()
    if not root.is_dir():
        raise Refused("folder", "not a folder")
    if (root / ".git").exists() or root == Path(root.anchor) or root == Path.home().resolve():
        raise Refused("folder", "not a game folder")
    if not any((root / m).exists() for m in marks):
        raise Refused("folder", "not a game folder")
    return root


def _check_rel(rel: str) -> str:
    """A path under a root, as text. Never rooted: on Windows "/Users/x" is not absolute and has no drive, yet
    `root / rel` drops the root's folders and lands at the top of its drive (audit, 2026-12-23)."""
    rel = str(rel or "")
    p = Path(rel)
    if not rel or rel[0] in "/\\" or p.is_absolute() or ".." in p.parts or p.drive or p.root or p.anchor:
        raise Refused("path", rel[:60])
    return p.as_posix()


def _atomic_write(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.ombri-tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _free_name(folder: Path, name: str) -> Path:
    target = folder / name
    stem, dot, ext = name.rpartition(".")
    n = 1
    while target.exists():
        target = folder / (f"{stem}.{n}.{ext}" if dot else f"{name}.{n}")
        n += 1
    return target


class Journal:
    """One task's changes. `roots`: name -> folder ("game" always; "launcher" when the launcher's
    files live elsewhere). `accepted` must be True (the player's yes reached this PC) before any
    change: the same gate as the server loop, held here too. `running_check` -> (game_open,
    launcher_open), read before each change (default: the real windows, at call time)."""

    def __init__(self, game_dir: str | Path, *, launcher_dir: str | Path | None = None,
                 task_id: str | None = None, accepted: bool = False, running_check=None, game: str = ""):
        from client.agent import packs  # noqa: PLC0415
        self.game_name, self.pack = game, packs.get(game)
        game = safe_root(game_dir, self.pack.marks or GAME_MARKS)
        self._anticheat: bool | None = None
        self.roots: dict[str, Path] = {"game": game}
        if launcher_dir is not None and Path(launcher_dir).resolve() != game:
            self.roots["launcher"] = safe_root(launcher_dir)
        else:
            self.roots["launcher"] = game
        self.task_id = task_id or time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        if not self.task_id.replace("-", "").isalnum():
            raise Refused("task_id")
        self.accepted = accepted
        # What the gamer's yes covers: the binds of the plan steps they accepted (cover()). None = the plan said
        # nothing about what its steps touch (a server from before 2026-12-23): nothing to hold the yes to.
        self.binds: list[dict] | None = None
        self.running_check = running_check
        self.entries: list[dict] = []
        self.undone = False
        self.dir = game / OLD_DIR / JOURNAL_DIR / self.task_id

    # ---- the gate -------------------------------------------------------------------------------
    def guard(self, *, launcher_too: bool = False) -> None:
        self.permit()
        self.check_running(launcher_too=launcher_too)

    def permit(self) -> None:
        """What no pack can skip: every write and move below asks it first."""
        if not self.accepted:
            raise Refused("no_yes", "change before the player's yes")
        if self.undone:
            raise Refused("undone")
        if not self.pack.changes:
            raise Refused("no_pack", "this game has no pack: nothing in its folder is written")
        if self.anticheat():
            raise Refused("anticheat")

    def cover(self, binds) -> None:
        """Set once, at the yes: the binds of the steps the gamer accepted (client/agent_session.py _reply). From then
        on client/agent/dispatch.py refuses any change that is neither one of them nor a repair of what this journal
        did ("needs_yes"). The yes is for the plan on the card, not for whatever the server asks next."""
        self.binds = None if binds is None else [dict(b) for b in binds if isinstance(b, dict)]

    def end_yes(self) -> None:
        """The job ended (its result came, or its connection died): the yes was for that job and ends with it. No
        change, no launch check and no server-asked undo_all after this; undo() - the gamer's own Desfazer, by the
        button or by voice - and the automatic rollback never needed the yes and keep working."""
        self.accepted = False

    def anticheat(self) -> bool:
        if self._anticheat is None:  # looked at once per task
            from client.agent import pc_base  # noqa: PLC0415
            self._anticheat = pc_base.anticheat_in(self.roots["game"])
        return self._anticheat

    def check_running(self, *, launcher_too: bool = False) -> None:
        if self.running_check is None:
            game_open, launcher_open = self.pack.running(self.roots["game"])
        else:
            game_open, launcher_open = self.running_check()
        if game_open:
            raise Refused("game_running")
        if launcher_too and launcher_open:
            raise Refused("launcher_open")  # it writes its own launcher_profiles.json over ours when it closes

    def launcher_at(self, folder: Path) -> str:
        """The root name for the launcher's files at `folder` (a game folder of its own has them elsewhere)."""
        folder = Path(folder).resolve()
        for name in ("launcher", "game"):
            if self.roots[name] == folder:
                return name
        if any(e["root"] == "launcher" for e in self.entries):
            raise Refused("folder", "another launcher folder")
        self.roots["launcher"] = safe_root(folder)
        return "launcher"

    # ---- storage ----------------------------------------------------------------------------------
    def path(self, root: str, rel: str) -> Path:
        """The backstop under every write, move and undo: whatever the caller checked, the path as written stays under
        its root. Links are not followed here: a gamer's own `mods` folder linked to a shared one keeps working, and
        refusing it is the owner's call (audit, 2026-12-23)."""
        base = self.roots[root]
        target = base / _check_rel(rel)
        if base not in target.parents:
            raise Refused("path", str(rel)[:60])
        return target

    def _save(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        doc = {"task_id": self.task_id, "roots": {k: str(v) for k, v in self.roots.items()},
               **({"game": self.game_name} if self.game_name else {}),
               "entries": self.entries, "undone": self.undone, "saved": time.strftime("%Y-%m-%dT%H:%M:%S")}
        _atomic_write(self.dir / "journal.json", json.dumps(doc, ensure_ascii=False, indent=1).encode("utf-8"))

    def _blob(self, data: bytes) -> str:
        name = f"{len(self.entries):03d}-{hashlib.sha256(data).hexdigest()[:16]}.bin"
        self.dir.mkdir(parents=True, exist_ok=True)
        _atomic_write(self.dir / name, data)
        return name

    @classmethod
    def load(cls, game_dir: str | Path, task_id: str, *, running_check=None) -> "Journal":
        game = Path(game_dir).resolve()
        if not task_id.replace("-", "").isalnum():
            raise Refused("task_id")
        doc = json.loads((game / OLD_DIR / JOURNAL_DIR / task_id / "journal.json").read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or not isinstance(doc.get("roots"), dict) or not isinstance(doc.get("entries", []), list):
            raise Refused("journal")
        # Written for THIS folder, on this PC: a game folder copied from someone else (or a ready-made one)
        # brings journals no job here ever wrote, and undoing one would move files this PC never checked.
        try:
            same = Path(str(doc["roots"].get("game") or "")).resolve() == game
        except (OSError, ValueError):
            same = False
        if not same:
            raise Refused("journal")
        launcher = doc.get("roots", {}).get("launcher")
        j = cls(game, launcher_dir=launcher if launcher and Path(launcher).resolve() != game else None,
                task_id=task_id, accepted=False, running_check=running_check, game=str(doc.get("game") or ""))
        # accepted=False: a journal read back from disk can only undo. Its yes was for a job that is over, so no
        # new change may ride on it (build plan 2026-12-23, B3); undo() never needed the yes.
        for e in doc.get("entries", []):
            if not isinstance(e, dict) or e.get("root") not in j.roots or e.get("op") not in ("write", "move"):
                raise Refused("journal")
            for key in ("path", "from", "to"):
                if key in e:
                    _check_rel(e[key])
            # only the shapes this file writes (write_file, place, move_aside, move): undo() acts on them
            if e["op"] == "write":
                if "path" not in e or any(kept is not None and (
                        not isinstance(kept, str) or not kept or kept != Path(kept).name or kept in (".", ".."))
                        for kept in (e.get("before"), e.get("after"))):
                    raise Refused("journal")  # a kept copy is a file of this journal's own folder, by name
            else:
                if "from" not in e or "to" not in e:
                    raise Refused("journal")
                aside = [OLD_DIR in Path(str(e[k])).parts for k in ("from", "to")]
                if aside[0] == aside[1]:
                    raise Refused("journal")  # a job only moves a file into .ombri-antigos, or back out of it
        j.entries = doc.get("entries", [])
        j.undone = bool(doc.get("undone"))
        return j

    @classmethod
    def latest(cls, game_dir: str | Path, *, running_check=None) -> "Journal | None":
        """The newest task's journal in this game folder that still has something to undo."""
        base = Path(game_dir).resolve() / OLD_DIR / JOURNAL_DIR  # load() checks the folder, by its game's marks
        if not base.is_dir():
            return None
        for d in sorted((p for p in base.iterdir() if (p / "journal.json").is_file()), reverse=True):
            j = cls.load(game_dir, d.name, running_check=running_check)
            if not j.undone and j.entries:
                return j
        return None

    # ---- the changes (each recorded BEFORE it happens) --------------------------------------------
    def _record(self, entry: dict, act) -> None:
        """Journal `entry`, then do it. If the act itself fails (a locked file), nothing changed: the
        entry is taken out again so a rollback doesn't look for a move that never happened."""
        self.entries.append(entry)
        self._save()
        try:
            act()
        except BaseException:
            self.entries.pop()
            try:
                self._save()
            except OSError:
                pass
            raise
    def write_file(self, root: str, rel: str, data: bytes) -> dict:
        self.permit()
        target = self.path(root, rel)
        before = target.read_bytes() if target.exists() else None
        entry = {"op": "write", "root": root, "path": _check_rel(rel),
                 "before": self._blob(before) if before is not None else None,
                 "before_sha": hashlib.sha256(before).hexdigest() if before is not None else None,
                 "after_sha": hashlib.sha256(data).hexdigest()}
        if before is not None and settings_back.mergeable(entry["path"]):
            entry["after"] = self._blob(data)  # what the job wrote: a late undo takes only that out
        self._record(entry, lambda: (target.parent.mkdir(parents=True, exist_ok=True), _atomic_write(target, data)))
        return dict(entry)

    def place(self, root: str, part: Path, rel: str) -> dict:
        """A finished temp file (same folder) renamed to `rel`, where nothing is (move it aside first)."""
        self.permit()
        target = self.path(root, rel)
        if target.exists():
            raise Refused("exists", target.name)
        entry = {"op": "write", "root": root, "path": _check_rel(rel), "before": None, "before_sha": None,
                 "after_sha": sha256_of(part)}
        self._record(entry, lambda: os.replace(part, target))
        return dict(entry)

    def move_aside(self, root: str, rel: str) -> dict:
        self.permit()
        src = self.path(root, rel)
        if not src.is_file():
            raise Refused("missing", src.name)
        aside = src.parent / OLD_DIR
        aside.mkdir(exist_ok=True)
        dst = _free_name(aside, src.name)
        entry = {"op": "move", "root": root, "from": _check_rel(rel),
                 "to": dst.relative_to(self.roots[root]).as_posix(), "sha": sha256_of(src)}
        self._record(entry, lambda: os.replace(src, dst))
        return dict(entry)

    def move(self, root: str, src_rel: str, dst_rel: str) -> dict:
        """One file moved to where nothing is (put_back: out of .ombri-antigos); undo moves it back."""
        self.permit()
        src, dst = self.path(root, src_rel), self.path(root, dst_rel)
        if not src.is_file():
            raise Refused("missing", src.name)
        if dst.exists():
            raise Refused("exists", dst.name)
        entry = {"op": "move", "root": root, "from": _check_rel(src_rel), "to": _check_rel(dst_rel), "sha": sha256_of(src)}
        self._record(entry, lambda: os.replace(src, dst))
        return dict(entry)

    # ---- undo -------------------------------------------------------------------------------------
    def _keep_aside(self, path: Path) -> None:
        """A file undo is about to replace or take away: kept in .ombri-antigos/desfeitos, never deleted."""
        folder = self.roots["game"] / OLD_DIR / UNDONE_DIR
        folder.mkdir(parents=True, exist_ok=True)
        os.replace(path, _free_name(folder, path.name))

    def _without_ours(self, e: dict, before: bytes, now: bytes) -> bytes | None:
        """The settings file as it is now, less what this entry wrote; None = put the whole old copy back (a job from
        before this was kept, a lost copy, a file that no longer reads)."""
        try:
            after = (self.dir / e["after"]).read_bytes()
        except (KeyError, TypeError, OSError):
            return None
        return settings_back.put_back(e["path"], before, after, now)

    def undo(self, *, force: bool = False) -> dict:
        """Every change of this task taken back, newest first.
        {"undone": n, "kept_aside": n, "problems": [..], "complete": bool}. `force` (the automatic
        rollback when a step fails mid-task): no running check - the task's own changes go back even
        if the game was opened meanwhile; what can't (a locked jar) is listed and complete=False."""
        if self.undone:
            return {"undone": 0, "kept_aside": 0, "problems": [], "already": True, "complete": True}
        if not force:
            if self.running_check is None:  # a crashed game's error window, or the launcher: Ombri closes them itself
                self.pack.clear_leftovers(launcher=any(
                    e["root"] == "launcher" and not str(e.get("path")).startswith("libraries/") for e in self.entries))
            # the game holds its jars and rewrites options.txt on exit; the launcher rewrites its profiles
            self.check_running(launcher_too=any(e["root"] == "launcher" and e.get("path") == "launcher_profiles.json"
                                                for e in self.entries))
        undone = kept = 0
        aside: set[Path] = set()  # settings files whose newer version is kept already
        problems: list[str] = []
        for e in reversed(self.entries):
            try:
                if e["op"] == "move":
                    src, dst = self.path(e["root"], e["from"]), self.path(e["root"], e["to"])
                    if not dst.exists():
                        problems.append(f"missing {Path(e['to']).name}")
                        continue
                    if src.exists():
                        self._keep_aside(src)
                        kept += 1
                    os.replace(dst, src)
                else:
                    target = self.path(e["root"], e["path"])
                    current = sha256_of(target) if target.exists() else None
                    if e["before"] is None:
                        if target.exists():
                            self._keep_aside(target)
                            kept += 1
                    else:
                        data, want = (self.dir / e["before"]).read_bytes(), e["before_sha"]
                        if current is not None and current not in (e["after_sha"], e["before_sha"]):
                            now = target.read_bytes()
                            # the job is over: what the player changed in this file since is theirs. During the
                            # job (a failed try taken back) only the check's own start wrote it: every byte goes back
                            theirs = None if force or self.accepted else self._without_ours(e, data, now)
                            if theirs is not None:
                                data, want = theirs, hashlib.sha256(theirs).hexdigest()
                            if target not in aside:
                                self._keep_aside(target)  # changed after the task: keep that version too
                                kept += 1
                                aside.add(target)
                        _atomic_write(target, data)
                        if sha256_of(target) != want:
                            problems.append(f"verify {target.name}")
                            continue
                undone += 1
            except (OSError, KeyError, ValueError) as err:
                problems.append(f"{type(err).__name__} {Path(e.get('path') or e.get('from', '')).name}")
        self.undone = not problems
        try:
            self._save()
        except OSError as err:
            problems.append(f"{type(err).__name__} journal")
        return {"undone": undone, "kept_aside": kept, "problems": problems, "complete": not problems}

    def rollback(self) -> dict:
        """A step failed mid-task: the whole task walked back (forced), never raising."""
        try:
            return self.undo(force=True)
        except Exception as err:  # noqa: BLE001 - the caller must still answer the server
            return {"undone": 0, "kept_aside": 0, "problems": [f"{type(err).__name__} rollback"], "complete": False}

    def summary(self) -> dict:
        """What the card / server may know: counts and file names, never a folder."""
        return {"task_id": self.task_id, "changes": len(self.entries), "undone": self.undone,
                "files": sorted({Path(e.get("path") or e.get("from")).name for e in self.entries})}
