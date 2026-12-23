"""client/agent/minecraft_pack.py - Minecraft Java's pack on the player's PC. Its tools are pc_read.py (reads),
changes.py (install, set_aside, set_option, set_launcher_ram) and launch_check.py (open to the menu, close); this
file fits them into pc_base.PcPack. Arguments are exactly the contract's (server/agent_contract.py): install {slug},
set_aside {name} (a name installed_list returned), set_option {key, value}, set_launcher_ram {gb}; reads take none.
install looks the file up on Modrinth here (changes.resolve_slug) and re-checks it like any plan; an optional
`file` the server already resolved is used instead.
"""
from __future__ import annotations

from pathlib import Path

from client.agent import changes, launch_check, look_around, pc_read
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
    reads = ("game_info", "installed_list", "crash_summary", "pc_specs", "list_files", "read_file", "search_files",
             "game_running")
    changes = ("install", "set_aside", "set_option", "set_launcher_ram", "repair_version", "edit_settings", "use_download",
               "put_back", "copy_worlds")

    def running(self, root):
        return pc_read.minecraft_running()

    def clear_leftovers(self, launcher=False):
        pc_read.close_error_windows()
        if launcher:
            pc_read.close_official_launcher()

    def read(self, tool, root, ctx):
        check = ctx.get("running_check")
        if tool == "game_running":  # Combo waits for the gamer to close the game before applying (owner, 2026-12-20)
            game, launcher = check() if check else pc_read.minecraft_running()
            return {"running": bool(game), "launcher_open": bool(launcher)}
        if tool == "game_info":
            return pc_read.game_info(root, ctx.get("launcher_dir"), running=check() if check else None)
        if tool == "pc_specs":
            return pc_read.pc_specs()
        if tool in look_around.TOOLS:
            return look_around.call(tool, root, ctx.get("args"))
        return getattr(pc_read, tool)(root)

    def change(self, tool, journal, args, ctx):
        check = ctx.get("running_check")
        if tool == "copy_worlds":
            return changes.copy_worlds(journal)
        if tool == "set_aside":
            return changes.set_aside(journal, "mods", _mod_file(journal.roots["game"], str(args.get("name") or "")))
        if tool == "set_option":
            return changes.set_option(journal, str(args.get("key")), args.get("value"))
        if tool == "edit_settings":
            return changes.edit_settings(journal, str(args.get("path") or ""), args.get("changes"))
        if tool == "put_back":
            return changes.put_back(journal, str(args.get("name") or ""))
        if tool == "use_download":
            info = pc_read.game_info(journal.roots["game"], ctx.get("launcher_dir"), running=check() if check else None)
            return changes.use_download(journal, str(args.get("file") or ""), str(info.get("version") or ""),
                                        str(info.get("loader") or "fabric"), cheats=args.get("cheats") or (),
                                        downloads=ctx.get("downloads"), scan=ctx.get("scan"))
        if tool in ("set_launcher_ram", "repair_version") and check is None:
            self.clear_leftovers(launcher=True)  # it would write its own copy back; open_check opens it again
            if pc_read.official_launcher_up():
                raise Refused("launcher_open")
        if tool == "repair_version":
            return changes.repair_version(journal)
        if tool == "set_launcher_ram":
            return changes.set_launcher_ram(journal, args.get("gb"))
        if "bundle" in args:
            bundle = args["bundle"]
            info = pc_read.game_info(journal.roots["game"], ctx.get("launcher_dir"), running=check() if check else None)
            if info.get("loader") not in ("fabric", "neoforge") or (
                    info.get("version"), info["loader"]) != (bundle.get("game_version"), bundle.get("loader")):
                raise ValueError("game changed since approval")
            return changes.install_bundle(journal, bundle, fetch=ctx.get("fetch"))
        f = args.get("file")
        if f is None:  # the contract's step is install {slug}: the PC finds the file
            info = pc_read.game_info(journal.roots["game"], ctx.get("launcher_dir"), running=check() if check else None)
            if info.get("loader") not in changes.INSTALL_LOADERS:
                raise Refused("loader")
            f = changes.resolve_slug(journal, str(args.get("slug") or ""), str(info.get("version") or ""), api=ctx.get("api"),
                                     loader=str(info.get("loader")))
        if args.get("project_id") and (not isinstance(f, dict) or f.get("project_id") != args["project_id"]):
            raise ValueError("the selected project changed")
        if not isinstance(f, dict):
            raise Refused("plan", "file")
        return changes.install(journal, {"files": [f]}, fetch=ctx.get("fetch"))

    def open_check(self, root, args, ctx):
        check = ctx.get("running_check")
        lk = dict(ctx.get("launch_kwargs") or {})
        if args.get("shader"):
            lk["shader"] = args["shader"]
        wrote = _options(root)
        opener = lk.pop("open_launcher", None)  # a harness's; never the real launcher under a fake PC
        res = launch_check.launch_check(root, announce=ctx["announce"], language=ctx["language"],
                                        launcher_dir=ctx.get("launcher_dir"), running_check=check,
                                        look=args.get("look") == 1, journal=ctx.get("journal"), **lk)
        if isinstance(res, dict) and res.get("main_menu") is True:
            now = _options(root)
            ours = changes.PRESET_KEYS | set(pc_read.OPTION_RULES)   # never another line: some hold server names
            reset = {k: now.get(k, "")[:40] for k, v in wrote.items() if k in ours and now.get(k) != v}
            if reset:  # the game put its own value back: never "Pronto" over that
                res = {**res, "options_reset": reset}
        if args.get("reopen") and isinstance(res, dict) and res.get("main_menu") is True:
            # the repair worked: the gamer gets their launcher back, ready to play (owner, 2026-12-18)
            if opener is None and check is None:
                opener = launch_check.open_launcher
            res = {**res, "reopened": bool(opener and opener())}
        return res


def _options(root) -> dict:
    try:
        text = (Path(root) / "options.txt").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    return dict(ln.split(":", 1) for ln in text.splitlines() if ":" in ln)


PACK = Minecraft()
