"""client/agent/minecraft_pack.py - Minecraft Java's pack on the player's PC. Its tools are pc_read.py (reads),
changes.py (install, set_aside, set_option, set_launcher_ram) and launch_check.py (open to the menu, close); this
file fits them into pc_base.PcPack. Arguments are exactly the contract's (server/agent_contract.py): install {slug},
set_aside {name} (a name installed_list returned), set_option {key, value}, set_launcher_ram {gb}; reads take none.
install looks the file up on Modrinth here (changes.resolve_slug) and re-checks it like any plan; an optional
`file` the server already resolved is used instead.
"""
from __future__ import annotations

from pathlib import Path

from client.agent import changes, launch_check, pc_read
from client.agent.journal import GAME_MARKS, Refused
from client.agent.pc_base import PcPack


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


class Minecraft(PcPack):
    key, name = "minecraft", "Minecraft"
    marks = GAME_MARKS
    reads = ("game_info", "installed_list", "crash_summary", "pc_specs")
    changes = ("install", "set_aside", "set_option", "set_launcher_ram", "repair_version")

    def running(self, root):
        return pc_read.minecraft_running()

    def clear_leftovers(self, launcher=False):
        pc_read.close_error_windows()
        if launcher:
            pc_read.close_official_launcher()

    def read(self, tool, root, ctx):
        check = ctx.get("running_check")
        if tool == "game_info":
            return pc_read.game_info(root, ctx.get("launcher_dir"), running=check() if check else None)
        if tool == "pc_specs":
            return pc_read.pc_specs()
        return getattr(pc_read, tool)(root)

    def change(self, tool, journal, args, ctx):
        check = ctx.get("running_check")
        if tool == "set_aside":
            return changes.set_aside(journal, "mods", _mod_file(journal.roots["game"], str(args.get("name") or "")))
        if tool == "set_option":
            return changes.set_option(journal, str(args.get("key")), args.get("value"))
        if tool in ("set_launcher_ram", "repair_version") and check is None:
            self.clear_leftovers(launcher=True)  # it would write its own copy back; open_check opens it again
            if pc_read.official_launcher_up():
                raise Refused("launcher_open")
        if tool == "repair_version":
            return changes.repair_version(journal)
        if tool == "set_launcher_ram":
            return changes.set_launcher_ram(journal, args.get("gb"))
        f = args.get("file")
        if f is None:  # the contract's step is install {slug}: the PC finds the file
            info = pc_read.game_info(journal.roots["game"], ctx.get("launcher_dir"), running=check() if check else None)
            if info.get("loader") != "fabric":
                raise Refused("loader")
            f = changes.resolve_slug(journal, str(args.get("slug") or ""), str(info.get("version") or ""), api=ctx.get("api"))
        if not isinstance(f, dict):
            raise Refused("plan", "file")
        return changes.install(journal, {"files": [f]}, fetch=ctx.get("fetch"))

    def open_check(self, root, args, ctx):
        check = ctx.get("running_check")
        lk = dict(ctx.get("launch_kwargs") or {})
        opener = lk.pop("open_launcher", None)  # a harness's; never the real launcher under a fake PC
        res = launch_check.launch_check(root, announce=ctx["announce"], language=ctx["language"],
                                        launcher_dir=ctx.get("launcher_dir"), running_check=check, **lk)
        if args.get("reopen") and isinstance(res, dict) and res.get("main_menu") is True:
            # the repair worked: the gamer gets their launcher back, ready to play (owner, 2026-12-18)
            if opener is None and check is None:
                opener = launch_check.open_launcher
            res = {**res, "reopened": bool(opener and opener())}
        return res


PACK = Minecraft()
