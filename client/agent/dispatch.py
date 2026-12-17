"""The app's side of `agent_pc_call` (server/agent_contract.py, W1): one tool call from the server
in, one `agent_pc_result` body out. The caller (W4 / the session wiring) owns the socket, the
Journal for the task (created with accepted=True only once the player's yes reached the app) and
the announce callback that speaks / shows the launch-check line.

  call(tool, args, *, game_dir, journal, announce, language, task_id, call_id)
      -> {task_id, call_id, "ok": True, "result": ...} | {task_id, call_id, "ok": False, "error": "network" | "refused", "reason"}

error "network" = a lookup or download failed; "failed" = any other failure of a step (a locked jar, the
antivirus, a bad reply) - for both, EVERY change of this task was already rolled back. "rollback_incomplete"
= a step failed AND part of the task could not be put back: never say the game is as before.
Arguments are exactly the contract's (server/agent_contract.py 0e4302e): install {slug},
set_aside {name} (a name installed_list returned), set_option {key, value}, set_launcher_ram {gb};
reads and launch_check take none. install looks the file up on Modrinth here (changes.resolve_slug)
and re-checks it like any plan; an optional `file` the server already resolved is used instead.
"""
from __future__ import annotations

from pathlib import Path

from client.agent import changes, launch_check, pc_read
from client.agent.changes import TaskFailed
from client.agent.journal import Journal, Refused

READS = ("game_info", "installed_list", "crash_summary", "pc_specs")
CHANGES = ("install", "set_aside", "set_option", "set_launcher_ram")


def _mod_file(game_dir: Path, name: str) -> str:
    """A mods/ file named exactly `name` (or `name`.jar), else the one jar whose mod id is `name`."""
    mods = game_dir / "mods"
    for cand in (name, f"{name}.jar"):
        if (mods / cand).is_file() and Path(cand).name == cand:
            return cand
    hits = [p.name for p in sorted(mods.glob("*.jar")) if pc_read.jar_info(p).get("id") == name]
    if len(hits) != 1:
        raise Refused("missing", name)
    return hits[0]


def call(tool: str, args: dict | None, *, game_dir: str | Path, journal: Journal | None = None,
         announce=None, language: str = "pt", launcher_dir: str | Path | None = None, fetch=None, api=None,
         running_check=None, launch_kwargs: dict | None = None, task_id: str | None = None,
         call_id: str | None = None) -> dict:
    ids = {k: v for k, v in (("task_id", task_id), ("call_id", call_id)) if v is not None}
    out = _call(tool, args, Path(game_dir), journal, announce, language, launcher_dir, fetch, api,
                running_check, launch_kwargs)
    return {**ids, **out}


def _call(tool, args, root, journal, announce, language, launcher_dir, fetch, api, running_check, launch_kwargs) -> dict:
    args = dict(args or {})
    try:
        if tool in READS:
            if tool == "game_info":
                res = pc_read.game_info(root, launcher_dir,
                                        running=running_check() if running_check else None)
            elif tool == "pc_specs":
                res = pc_read.pc_specs()
            else:
                res = getattr(pc_read, tool)(root)
            return {"ok": True, "result": res}
        if tool in CHANGES:
            if journal is None:
                raise Refused("no_yes")
            if tool == "install":
                f = args.get("file")
                if f is None:  # the contract's step is install {slug}: the PC finds the file
                    info = pc_read.game_info(journal.roots["game"], launcher_dir,
                                             running=running_check() if running_check else None)
                    if info.get("loader") != "fabric":
                        raise Refused("loader")
                    f = changes.resolve_slug(journal, str(args.get("slug") or ""), str(info.get("version") or ""), api=api)
                if not isinstance(f, dict):
                    raise Refused("plan", "file")
                res = changes.install(journal, {"files": [f]}, fetch=fetch)
            elif tool == "set_aside":
                res = changes.set_aside(journal, "mods", _mod_file(journal.roots["game"], str(args.get("name") or "")))
            elif tool == "set_option":
                res = changes.set_option(journal, str(args.get("key")), args.get("value"))
            else:
                res = changes.set_launcher_ram(journal, args.get("gb"))
            return {"ok": True, "result": res}
        if tool == "launch_check":
            if announce is None:
                raise Refused("announce")  # a window never opens unannounced
            res = launch_check.launch_check(root, announce=announce, language=language, launcher_dir=launcher_dir,
                                            running_check=running_check, **(launch_kwargs or {}))
            return {"ok": True, "result": res}
        raise Refused("tool", str(tool)[:40])
    except TaskFailed as e:
        return _failed(e.kind, e.rollback)
    except Refused as e:
        return {"ok": False, "error": "refused", "reason": e.code}
    except Exception:  # noqa: BLE001 - the server always gets an answer
        if tool in CHANGES and journal is not None:
            return _failed("failed", journal.rollback())
        return {"ok": False, "error": "failed"}


def _failed(kind: str, rollback: dict) -> dict:
    """network / failed = the whole task is back as before; rollback_incomplete = it isn't (never
    say "igual a antes" then)."""
    complete = bool(rollback.get("complete", not rollback.get("problems")))
    return {"ok": False, "error": kind if complete else "rollback_incomplete",
            "rollback": {"undone": rollback.get("undone", 0), "not_undone": len(rollback.get("problems") or [])}}


class PcCallRunner:
    """Answers the server's `agent_pc_call`s off the app's UI and audio threads (speed rule 4): the
    reads of a turn run in parallel (READ_WORKERS threads); change steps and the launch check run
    one at a time, in the order they came. `reply(body)` is called from a worker thread with the
    `agent_pc_result` body (task_id and call_id included); the caller sends it on the socket.
    `submit()` never blocks."""

    READ_WORKERS = 4

    def __init__(self, reply):
        from concurrent.futures import ThreadPoolExecutor
        self._reply = reply
        self._reads = ThreadPoolExecutor(self.READ_WORKERS, thread_name_prefix="ombri-agent-read")
        self._steps = ThreadPoolExecutor(1, thread_name_prefix="ombri-agent-step")

    def submit(self, msg: dict, **kwargs):
        """`msg`: {task_id, call_id, tool, phase, args}; kwargs as call() (game_dir, journal, announce...)."""
        tool = str(msg.get("tool") or "")
        pool = self._reads if tool in READS else self._steps

        def run():
            body = call(tool, msg.get("args"), task_id=msg.get("task_id"), call_id=msg.get("call_id"), **kwargs)
            try:
                self._reply(body)
            except Exception:  # noqa: BLE001 - a socket slip must not kill the worker
                pass
            return body
        return pool.submit(run)

    def close(self) -> None:
        self._reads.shutdown(wait=False, cancel_futures=True)
        self._steps.shutdown(wait=False, cancel_futures=True)
