"""The app's side of `agent_pc_call` (server/agent_contract.py, W1): one tool call from the server
in, one `agent_pc_result` body out. The caller (W4 / the session wiring) owns the socket, the
Journal for the task (created with accepted=True only once the player's yes reached the app) and
the announce callback that speaks / shows the launch-check line.

  call(tool, args, *, game_dir, journal, announce, language, task_id, call_id)
      -> {task_id, call_id, "ok": True, "result": ...} | {task_id, call_id, "ok": False, "error": "network" | "refused", "reason"}

error "network" = a lookup or download failed; "failed" = any other failure of a step (a locked jar, the
antivirus, a bad reply) - for both, EVERY change of this task was already rolled back. "rollback_incomplete"
= a step failed AND part of the task could not be put back: never say the game is as before.
Which tools exist, what they take and what they may touch is the game's pack (client/agent/packs.py). This file
holds what no pack can skip: nothing changes without the player's yes, a game with no pack has no change and is
never started, and neither is a game with an anti-cheat (client/anticheat_games.py), pack or not.
"""
from __future__ import annotations

from pathlib import Path

from client.agent import packs, pc_base
from client.agent.journal import Journal, Refused, TaskFailed

def call(tool: str, args: dict | None, *, game_dir: str | Path, journal: Journal | None = None,
         announce=None, language: str = "pt", launcher_dir: str | Path | None = None, fetch=None, api=None,
         running_check=None, launch_kwargs: dict | None = None, task_id: str | None = None,
         call_id: str | None = None, close_errors=None, game: str = "") -> dict:
    """`game`: the call's own ("" = the default pack's, client/agent/packs.py)."""
    ids = {k: v for k, v in (("task_id", task_id), ("call_id", call_id)) if v is not None}
    ctx = {"language": language, "launcher_dir": launcher_dir, "fetch": fetch, "api": api,
           "running_check": running_check, "launch_kwargs": launch_kwargs, "close_errors": close_errors}
    return {**ids, **_call(tool, args, Path(game_dir), journal, announce, ctx, game)}


def _call(tool, args, root, journal, announce, ctx, game) -> dict:
    pack = packs.get(game)
    args = dict(args or {})
    try:
        if tool == "undo_all":
            # Combo's "Não consegui" (0.2.3): the server asks for everything back before it says so. The same journal
            # and the same walls as the Desfazer button: not forced, so an open game or launcher refuses it and the
            # gamer gets the button instead.
            if journal is None or not journal.accepted:
                raise Refused("no_yes")
            res = journal.undo()
            return {"ok": True, "result": {"complete": bool(res.get("complete")), "undone": int(res.get("undone") or 0)}}
        if tool in pack.reads:
            return {"ok": True, "result": pack.read(tool, root, {**ctx, "args": args})}
        if tool in pack.changes:
            if journal is None:
                raise Refused("no_yes")
            if journal.pack.key != pack.key:
                raise Refused("game")  # the yes was for another game
            if journal.accepted:
                _clear_leftovers(pack, ctx)
            journal.guard()  # the yes, a pack, no anti-cheat, the game closed: before any pack's own code
            return {"ok": True, "result": pack.change(tool, journal, args, ctx)}
        if tool == "launch_check" and pack.changes:
            if announce is None:
                raise Refused("announce")  # a window never opens unannounced
            if pc_base.anticheat_in(root):
                raise Refused("anticheat")
            _clear_leftovers(pack, ctx)
            return {"ok": True, "result": pack.open_check(root, args, {**ctx, "announce": announce, "journal": journal})}
        raise Refused("tool", str(tool)[:40])
    except TaskFailed as e:
        return _failed(e.kind, e.rollback)
    except Refused as e:
        return {"ok": False, "error": "refused", "reason": e.code}
    except Exception:  # noqa: BLE001 - the server always gets an answer
        if tool in pack.changes and journal is not None:
            return _failed("failed", journal.rollback())
        return {"ok": False, "error": "failed"}


def _clear_leftovers(pack, ctx: dict) -> None:
    """What is left of a crash (an error window) is closed before a change or the launch check: it holds the
    game's files and the gamer asked for the fix, not for a step (owner, 2026-12-18). A harness's fake PC
    (`running_check`) is left alone unless it gives its own `close_errors`."""
    if ctx.get("close_errors") is not None:
        ctx["close_errors"]()
    elif ctx.get("running_check") is None:
        pack.clear_leftovers()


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
        pool = self._reads if tool in packs.get(str(msg.get("game") or "")).reads else self._steps

        def run():
            body = call(tool, msg.get("args"), task_id=msg.get("task_id"), call_id=msg.get("call_id"),
                        game=str(msg.get("game") or ""), **kwargs)
            try:
                self._reply(body)
            except Exception:  # noqa: BLE001 - a socket slip must not kill the worker
                pass
            return body
        return pool.submit(run)

    def close(self) -> None:
        self._reads.shutdown(wait=False, cancel_futures=True)
        self._steps.shutdown(wait=False, cancel_futures=True)
