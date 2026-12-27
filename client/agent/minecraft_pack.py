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
from client.agent.journal import GAME_MARKS, OLD_DIR, Refused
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


def _rel(path) -> str:
    """A path inside the game folder, as both sides compare it: forward slashes, no case (Windows)."""
    return str(path or "").replace("\\", "/").strip("/").lower()  # lower, not casefold: "ﬁ" is not "fi" on disk


def _keys(bind: dict) -> list:
    return [k for k in bind.get("keys") or [] if isinstance(k, str)] if isinstance(bind.get("keys"), list) else []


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

    def covers(self, tool, args, journal):
        """Repair only (owner, 2026-12-23): a step the card named, the same setting changed again, or taking back what
        this job did - a file it placed set aside, a file it moved aside put back. The server keeps the same rule
        (server/agent_contract.py covered); this is the side that holds when the server does not."""
        binds = [b for b in journal.binds or [] if isinstance(b, dict)]
        same = [b for b in binds if b.get("tool") == tool]

        def named(value) -> bool:
            return isinstance(value, str) and bool(value)

        if tool == "install":
            projects = {b["project"] for b in same if named(b.get("project"))}
            if "bundle" in args:  # the server's own file list (a shader with its mods): every project on the card
                files = args["bundle"].get("files") if isinstance(args["bundle"], dict) else None
                return isinstance(files, list) and bool(files) and all(
                    isinstance(f, dict) and named(f.get("project_id")) and f["project_id"] in projects for f in files)
            if "file" in args:  # a file the server picked itself may be any mod and may "replace" any other: the
                return False   # card's install is by name, looked up here (the live server sends no file)
            mine = [b for b in same if named(args.get("slug")) and b.get("slug") == args["slug"]]
            if not mine:
                return False
            want = {b["project"] for b in mine if named(b.get("project"))}
            return "project_id" not in args or (named(args["project_id"]) and (not want or args["project_id"] in want))
        if tool == "use_download":
            return named(args.get("file")) and any(b.get("file") == args["file"] for b in same)
        if tool in ("edit_settings", "set_option"):
            path = _rel(args.get("path")) if tool == "edit_settings" else "options.txt"
            on_card = {k for b in binds if b.get("tool") == "edit_settings" and _rel(b.get("path")) == path
                       for k in _keys(b)}
            if path == "options.txt":  # set_option writes the same file
                on_card |= {k for b in binds if b.get("tool") == "set_option" for k in _keys(b)}
            many = args.get("changes") if tool == "edit_settings" else [args.get("key")]
            return isinstance(many, (dict, list)) and bool(many) and all(named(k) and k in on_card for k in many)
        if tool in ("set_aside", "put_back"):
            name = args.get("name")
            if not named(name):
                return False
            if any(b.get("name") == name for b in same):
                return True
            did = [e for e in journal.entries if e.get("root") == "game"]
            if tool == "put_back":  # the very file this job moved aside: where it went, not only what it was called
                return any(e.get("op") == "move" and _rel(e.get("to")) == _rel(f"{folder}/{OLD_DIR}/{name}")
                           for e in did for folder in changes.FOLDERS)

            def file_of(n):  # the one file a name means here: the list's name, the file's, or the mod's id
                try:
                    return _mod_file(journal.roots["game"], n)
                except Refused:
                    return None
            found = file_of(name)
            if found is None:
                return False
            if any(named(b.get("name")) and file_of(b["name"]) == found for b in same):
                return True  # the card's mod, under another of its names
            target = _rel(f"mods/{found}")
            # a file this job placed (a new file it wrote) or brought back
            return any((e.get("op") == "write" and e.get("before") is None and _rel(e.get("path")) == target)
                       or (e.get("op") == "move" and _rel(e.get("to")) == target) for e in did)
        return bool(same)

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
            if info.get("loader") not in pc_read.SHADER_LOADERS or (
                    info.get("version"), info["loader"]) != (bundle.get("game_version"), bundle.get("loader")):
                raise ValueError("game changed since approval")
            return changes.install_bundle(journal, bundle, fetch=ctx.get("fetch"), lookup=ctx.get("lookup"))
        f = args.get("file")
        own = f is None
        if own:  # the contract's step is install {slug}: the PC finds the file
            info = pc_read.game_info(journal.roots["game"], ctx.get("launcher_dir"), running=check() if check else None)
            if info.get("loader") not in changes.INSTALL_LOADERS:
                raise Refused("loader")
            f = changes.resolve_slug(journal, str(args.get("slug") or ""), str(info.get("version") or ""), api=ctx.get("api"),
                                     loader=str(info.get("loader")))
        if args.get("project_id") and (not isinstance(f, dict) or f.get("project_id") != args["project_id"]):
            raise ValueError("the selected project changed")
        if not isinstance(f, dict):
            raise Refused("plan", "file")
        # the card's project for this mod, when the card names one: the file must be that project's (B2)
        want = {b["project"] for b in journal.binds or [] if isinstance(b, dict) and b.get("tool") == "install"
                and b.get("slug") == args.get("slug") and isinstance(b.get("project"), str) and b["project"]}
        return changes.install(journal, {"files": [f]}, fetch=ctx.get("fetch"), lookup=ctx.get("lookup"),
                               projects=want or None, own_replaces=own)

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
