"""client/mod_install.py - carries out a Minecraft install the server planned
(server/mod_install.py, 2026-12-03), only after the player's clear yes (a
spoken "sim" the server confirmed, or the card's own "Instalar" button).

The server sends the plan: each file's Modrinth URL, name, size, SHA-512 and
folder. Nothing in it is trusted as sent - `check_plan()` refuses the whole
plan when any file is not:
  * from https://cdn.modrinth.com/data/ (nothing else is ever downloaded);
  * a plain file name (.jar / .zip, no folder, no "..");
  * for one of the three folders (mods, shaderpacks, resourcepacks);
  * a 128-hex SHA-512 and a size under MAX_FILE_BYTES.
Each download is checked against that SHA-512 and size before it is written.

Where: the running game's own folder (its --gameDir, read on this PC by
client/game_context.py and never sent). Never overwrite, never delete: a file
in the way (an older version of the same project, found by asking Modrinth
which project each file there is, by its hash; or any file with the same name)
is MOVED to `<folder>/.ombri-antigos/`. A dependency already there in any
version stays as it is. The same file already there = nothing to do.

Fabric with no loader yet (`needs_loader: "fabric"`), official launcher only:
what Fabric's own installer does - the profile JSON from meta.fabricmc.net
into versions/<id>/, and a launcher_profiles.json entry (the file is copied
to a .bak first, written to a temp file and swapped in). Any other launcher:
steps in that launcher's own screens, nothing written outside the game folder.

Every path comes from the caller at call time - no path at import (a test
uses a scratch folder; see eval/mod_install_harness.py).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

CDN_PREFIX = "https://cdn.modrinth.com/data/"
API = "https://api.modrinth.com/v2"
FABRIC_META = "https://meta.fabricmc.net/v2"
USER_AGENT = "Ombri/1.0 (ombriplay.com; game companion app)"
FOLDERS = ("mods", "shaderpacks", "resourcepacks")
OLD_DIR = ".ombri-antigos"
MAX_FILE_BYTES = 200 * 1024 * 1024
MAX_FILES = 12
TIMEOUT_S = 20
CHUNK = 256 * 1024
EXISTING_MAX = 400          # files hashed per folder to find older copies (a huge mods folder: the rest by name)
_FILENAME_RE = re.compile(r"^[\w.+\-()\[\] ]{1,128}\.(?:jar|zip)$")
_SHA512_RE = re.compile(r"^[0-9a-f]{128}$")
_VERSION_RE = re.compile(r"^[0-9][0-9A-Za-z._-]{0,31}$")
_LOADER_VERSION_RE = re.compile(r"^[0-9][0-9A-Za-z.+_-]{0,40}$")


class InstallError(Exception):
    """The plan or the folder is not one we write to: nothing was written."""


def check_plan(plan) -> list[dict]:
    """The plan's files, each re-checked; InstallError when any is off."""
    if not isinstance(plan, dict):
        raise InstallError("plan")
    files = plan.get("files")
    if not isinstance(files, list) or len(files) > MAX_FILES:
        raise InstallError("files")
    clean = []
    for f in files:
        if not isinstance(f, dict):
            raise InstallError("file")
        url, name = str(f.get("url") or ""), str(f.get("filename") or "")
        sha512 = str(f.get("sha512") or "").lower()
        folder = f.get("folder")
        try:
            size = int(f.get("size") or 0)
        except (TypeError, ValueError):
            raise InstallError("size") from None
        if (not url.startswith(CDN_PREFIX) or ".." in url or not _FILENAME_RE.match(name) or ".." in name
                or folder not in FOLDERS or not _SHA512_RE.match(sha512) or not 0 < size <= MAX_FILE_BYTES):
            raise InstallError(f"refused: {name[:60]}")
        clean.append({"url": url, "filename": name, "sha512": sha512, "size": size, "folder": folder,
                      "project_id": str(f.get("project_id") or "")[:20], "title": str(f.get("title") or name)[:80],
                      "dependency": bool(f.get("dependency"))})
    game_version = str(plan.get("game_version") or "")
    if plan.get("needs_loader") is not None and (plan.get("needs_loader") != "fabric"
                                                 or not _VERSION_RE.match(game_version)):
        raise InstallError("loader")
    return clean


# ---------------------------------------------------------------- the network (stubbed by the harness)

def _open(req, timeout=TIMEOUT_S):
    return urllib.request.urlopen(req, timeout=timeout)  # noqa: S310 - https URLs checked by the callers


def http_json(url: str, body: dict | None = None):
    """GET (or POST `body`) one JSON document from Modrinth's API or Fabric's
    meta - the only two hosts read as JSON."""
    if not (url.startswith(API + "/") or url.startswith(FABRIC_META + "/")):
        raise InstallError("host")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT,
                                                          **({"Content-Type": "application/json"} if data else {})})
    with _open(req) as r:
        return json.loads(r.read(4 * 1024 * 1024).decode("utf-8"))


def download(url: str, to: Path, size: int, sha512: str) -> None:
    """One file from the CDN into `to` (a temp name): the size and the SHA-512
    checked while it streams; a mismatch deletes the temp file and raises."""
    if not url.startswith(CDN_PREFIX):
        raise InstallError("host")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    h = hashlib.sha512()
    got = 0
    try:
        with _open(req) as r, open(to, "wb") as out:
            while True:
                chunk = r.read(CHUNK)
                if not chunk:
                    break
                got += len(chunk)
                if got > size:
                    raise InstallError("size")
                h.update(chunk)
                out.write(chunk)
        if got != size or h.hexdigest() != sha512:
            raise InstallError("hash")
    except BaseException:
        try:
            to.unlink()
        except OSError:
            pass
        raise


# ---------------------------------------------------------------- what is there already

def _sha512_of(path: Path) -> str:
    h = hashlib.sha512()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def existing(folder: Path, api=http_json) -> dict[str, dict]:
    """{file name: {"path", "sha512", "project_id"}} for the .jar/.zip files
    directly in `folder`. The project of each comes from Modrinth by hash
    (POST /version_files); a file Modrinth doesn't know has project_id "".
    No answer from Modrinth = every project_id "" (only names then protect)."""
    out: dict[str, dict] = {}
    if not folder.is_dir():
        return out
    for path in sorted(folder.iterdir())[:EXISTING_MAX]:
        if path.is_file() and path.suffix.lower() in (".jar", ".zip"):
            try:
                out[path.name] = {"path": path, "sha512": _sha512_of(path), "project_id": ""}
            except OSError:
                continue
    hashes = [v["sha512"] for v in out.values()]
    if hashes:
        try:
            found = api(API + "/version_files", {"hashes": hashes, "algorithm": "sha512"})
        except Exception:  # noqa: BLE001 - names still protect every file
            found = {}
        if isinstance(found, dict):
            for v in out.values():
                hit = found.get(v["sha512"])
                if isinstance(hit, dict):
                    v["project_id"] = str(hit.get("project_id") or "")
    return out


class InstalledIndex:
    """What is installed, for `turn_start.mods.installed` (owner, 2026-12-04: "install Sodium"
    a second time must hear "it's already installed", not plan it again). The Modrinth
    project ids of the .jar/.zip files in mods/, shaderpacks/ and resourcepacks/ - ids only,
    no file names. A file is hashed once (cached by name, size and time); Modrinth names the
    projects. `ids()` gives them only while they match the folders as they are now: after a
    change it reads them again, waiting at most `wait` seconds, else [] (unknown: the server
    plans as before, and install() still leaves the same file alone)."""

    def __init__(self, api=None):
        self._api = api or http_json
        self._lock = threading.Lock()
        self._busy = threading.Lock()
        self._hashes: dict[tuple, str] = {}   # (path, size, mtime) -> sha512
        self._known: dict[str, str] = {}      # sha512 -> project id ("" = not on Modrinth)
        self._sig: tuple | None = None
        self._ids: list[str] = []

    @staticmethod
    def _files(root: Path) -> list[tuple]:
        out = []
        for name in FOLDERS:
            folder = root / name
            try:
                paths = sorted(folder.iterdir())[:EXISTING_MAX] if folder.is_dir() else []
            except OSError:
                continue
            for path in paths:
                if path.suffix.lower() in (".jar", ".zip"):
                    try:
                        st = path.stat()
                    except OSError:
                        continue
                    if path.is_file():
                        out.append((str(path), st.st_size, st.st_mtime_ns))
        return out

    def _refresh(self, root: Path, files: list[tuple]) -> None:
        with self._busy:
            sig = (str(root), tuple(files))
            if sig == self._sig:
                return
            hashes = []
            for key in files:
                h = self._hashes.get(key)
                if h is None:
                    try:
                        h = _sha512_of(Path(key[0]))
                    except OSError:
                        continue
                    self._hashes[key] = h
                hashes.append(h)
            unknown = [h for h in hashes if h not in self._known]
            if unknown:
                found = self._api(API + "/version_files", {"hashes": unknown, "algorithm": "sha512"})
                found = found if isinstance(found, dict) else {}
                for h in unknown:
                    hit = found.get(h)
                    self._known[h] = str(hit.get("project_id") or "") if isinstance(hit, dict) else ""
            ids = sorted({self._known[h] for h in hashes if self._known.get(h)})
            with self._lock:
                self._sig, self._ids = sig, ids

    def ids(self, game_dir: str | Path | None, wait: float = 1.5) -> list[str]:
        if not game_dir:
            return []
        root = Path(game_dir)
        files = self._files(root)
        sig = (str(root), tuple(files))
        with self._lock:
            if sig == self._sig:
                return list(self._ids)
        worker = threading.Thread(target=self._safe_refresh, args=(root, files), daemon=True)
        worker.start()
        worker.join(wait)
        with self._lock:
            return list(self._ids) if sig == self._sig else []

    def _safe_refresh(self, root: Path, files: list[tuple]) -> None:
        try:
            self._refresh(root, files)
        except Exception:  # noqa: BLE001 - Modrinth down: unknown, the plan goes as before
            pass


# ---------------------------------------------------------------- the install

@dataclass
class Result:
    written: list[str] = field(default_factory=list)      # titles
    already: list[str] = field(default_factory=list)      # titles: the same file, or a dependency in any version
    reinstalled: list[str] = field(default_factory=list)  # titles: a fresh copy in place of the one there (plan "reinstall")
    moved: list[str] = field(default_factory=list)        # file names moved to .ombri-antigos
    failed: list[tuple[str, str]] = field(default_factory=list)  # (title, reason: "in_use" | "download" | "disk")
    fabric: str | None = None      # the Fabric profile id written (official launcher)
    fabric_steps: bool = False     # Fabric needed, another launcher: the player adds it there
    fabric_wait: bool = False      # official launcher open: the profile waits for it to close (main.py)
    kind: str = ""
    title: str = ""
    game_version: str = ""

    @property
    def ok(self) -> bool:
        return not self.failed


def _move_aside(path: Path) -> str:
    """`path` into <its folder>/.ombri-antigos/, never over anything there."""
    aside = path.parent / OLD_DIR
    aside.mkdir(exist_ok=True)
    target = aside / path.name
    n = 1
    while target.exists():
        target = aside / f"{path.stem}.{n}{path.suffix}"
        n += 1
    os.replace(path, target)
    return path.name


def install(plan: dict, game_dir: str | Path, launcher: str | None, *, api=http_json, fetch=download,
            launcher_open: bool = False) -> Result:
    """Carry out `plan` into `game_dir`. InstallError (nothing written) when
    the plan or the folder is refused; otherwise a Result, file by file.
    `launcher_open`: the official launcher is running, and it writes its own
    copy of launcher_profiles.json over ours when it closes - so the Fabric
    profile is not written now (`fabric_wait`); the caller adds it with
    `setup_fabric()` once the launcher is closed (owner, 2026-12-03)."""
    files = check_plan(plan)
    reinstall = plan.get("reinstall") is True  # "reinstala o Sodium": a fresh copy even of the same file
    root = Path(game_dir)
    if not root.is_dir():
        raise InstallError("folder")
    res = Result(kind=str(plan.get("kind") or ""), title=str(plan.get("title") or "")[:80],
                 game_version=str(plan.get("game_version") or ""))
    there: dict[str, dict[str, dict]] = {}
    for f in files:
        folder = root / f["folder"]
        folder.mkdir(exist_ok=True)
        if f["folder"] not in there:
            there[f["folder"]] = existing(folder, api)
        have = there[f["folder"]]
        same = [v for v in have.values() if v["sha512"] == f["sha512"]]
        if same and not (reinstall and not f["dependency"]):
            res.already.append(f["title"])
            continue
        older = [v for v in have.values() if f["project_id"] and v["project_id"] == f["project_id"]]
        if older and f["dependency"]:
            res.already.append(f["title"])  # the player's own version of a library stays
            continue
        in_the_way = older + [v for name, v in have.items() if name == f["filename"] and v not in older]
        if same:
            # a reinstall of the same file: the fresh, checked copy replaces it in place
            # (nothing to move aside - the bytes the player keeps are the same ones)
            in_the_way = [v for v in in_the_way if v not in same]
        part = folder / f".{f['filename']}.ombri-part"
        try:
            fetch(f["url"], part, f["size"], f["sha512"])
        except Exception:  # noqa: BLE001 - one file failing leaves the others
            res.failed.append((f["title"], "download"))
            continue
        try:
            for v in in_the_way:
                res.moved.append(_move_aside(v["path"]))
                have.pop(v["path"].name, None)
            final = same[0]["path"] if same else folder / f["filename"]
            if not same and final.exists():  # appeared meanwhile: never overwrite
                res.moved.append(_move_aside(final))
            os.replace(part, final)
            have[final.name] = {"path": final, "sha512": f["sha512"], "project_id": f["project_id"]}
            (res.reinstalled if reinstall and not f["dependency"] else res.written).append(f["title"])
        except PermissionError:
            res.failed.append((f["title"], "in_use"))  # Windows: the running game holds the old jar
        except OSError:
            res.failed.append((f["title"], "disk"))
        finally:
            if part.exists():
                try:
                    part.unlink()
                except OSError:
                    pass
    if plan.get("needs_loader") == "fabric":
        if launcher == "official" and (root / "launcher_profiles.json").is_file() and launcher_open:
            res.fabric_wait = True
        elif launcher == "official" and (root / "launcher_profiles.json").is_file():
            try:
                res.fabric = setup_fabric(root, res.game_version, api)
            except Exception:  # noqa: BLE001 - the files are in; the steps say how to add Fabric
                res.fabric_steps = True
                res.failed.append(("Fabric", "fabric"))
        else:
            res.fabric_steps = True
    return res


def setup_fabric(root: Path, game_version: str, api=http_json) -> str:
    """Fabric for `game_version` in the official launcher at `root`
    (.minecraft): versions/<id>/<id>.json from Fabric's meta, and a profile
    in launcher_profiles.json. Returns the profile's version id."""
    if not _VERSION_RE.match(game_version):
        raise InstallError("version")
    loaders = api(f"{FABRIC_META}/versions/loader/{game_version}")
    stable = [x for x in loaders if isinstance(x, dict) and (x.get("loader") or {}).get("stable")] \
        if isinstance(loaders, list) else []
    pick = (stable or (loaders if isinstance(loaders, list) else []) or [None])[0]
    loader_version = str(((pick or {}).get("loader") or {}).get("version") or "")
    if not _LOADER_VERSION_RE.match(loader_version):
        raise InstallError("no fabric loader")
    profile = api(f"{FABRIC_META}/versions/loader/{game_version}/{loader_version}/profile/json")
    version_id = str((profile or {}).get("id") or "")
    if not re.match(r"^fabric-loader-[0-9A-Za-z.+_-]{1,60}$", version_id):
        raise InstallError("profile")
    vdir = root / "versions" / version_id
    vdir.mkdir(parents=True, exist_ok=True)
    vjson = vdir / f"{version_id}.json"
    if not vjson.exists():
        vjson.write_text(json.dumps(profile, indent=2), encoding="utf-8")
    jar = vdir / f"{version_id}.jar"
    if not jar.exists():
        jar.write_bytes(b"")  # what Fabric's installer leaves too: the launcher expects the file
    profiles_path = root / "launcher_profiles.json"
    data = json.loads(profiles_path.read_text(encoding="utf-8"))
    profiles = data.setdefault("profiles", {})
    if not isinstance(profiles, dict):
        raise InstallError("profiles")
    if not any(isinstance(p, dict) and p.get("lastVersionId") == version_id for p in profiles.values()):
        backup = profiles_path.with_name(f"launcher_profiles.json.ombri-{time.strftime('%Y%m%d-%H%M%S')}.bak")
        shutil.copy2(profiles_path, backup)
        now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        profiles[version_id] = {"name": f"Fabric {game_version}", "type": "custom", "created": now,
                                "lastUsed": now, "icon": "Furnace", "lastVersionId": version_id}
        tmp = profiles_path.with_name("launcher_profiles.json.ombri-tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, profiles_path)
    return version_id


# ---------------------------------------------------------------- what the chat says after

def summary(res: Result, language: str) -> str:
    """The chat's line after an install: what went in, what was there, what
    failed, and the steps to play - in the player's language."""
    t = TEXTS.get(language) or TEXTS["pt"]
    parts = []
    if res.reinstalled:
        parts.append(t["reinstalled"].format(names=", ".join(res.reinstalled)))
    if res.written:
        parts.append(t["written"].format(names=", ".join(res.written)))
    if res.already:
        parts.append(t["already"].format(names=", ".join(res.already)))
    if res.moved:
        parts.append(t["moved"].format(n=len(res.moved), folder=OLD_DIR))
    in_use = [n for n, why in res.failed if why == "in_use"]
    other = [n for n, why in res.failed if why not in ("in_use", "fabric")]
    if in_use:
        parts.append(t["in_use"].format(names=", ".join(in_use)))
    if other:
        parts.append(t["failed"].format(names=", ".join(other)))
    if res.written or res.already or res.reinstalled:
        if res.fabric:
            parts.append(t["steps_fabric_official"].format(mc=res.game_version))
        elif res.fabric_wait:
            parts.append(t["fabric_wait"].format(mc=res.game_version))
        elif res.fabric_steps:
            parts.append(t["steps_fabric_other"].format(mc=res.game_version))
        elif res.kind == "resourcepack":
            parts.append(t["steps_pack"])
        else:
            parts.append(t["steps_restart"])
        if res.kind == "shader":
            parts.append(t["steps_shader"])
    return " ".join(parts)


TEXTS = {
    "pt": {
        "written": "Instalei: {names}.",
        "reinstalled": "Reinstalei: {names} (uma cópia nova, conferida).",
        "already": "Já estava aí: {names}.",
        "moved": "Movi {n} versão(ões) antiga(s) pra pasta {folder}, nada foi apagado.",
        "in_use": "Não consegui trocar {names} com o jogo aberto: fecha o jogo e me pede de novo.",
        "failed": "Não consegui baixar {names}; tenta de novo daqui a pouco.",
        "steps_fabric_official": "Agora fecha o jogo, abre o launcher e escolhe o perfil \"Fabric {mc}\" antes de clicar em Jogar.",
        "fabric_wait": "Falta o perfil do Fabric no launcher, e com o launcher aberto ele escreveria por cima: coloco assim que você fechar o launcher do Minecraft. Depois é só abrir o launcher e escolher \"Fabric {mc}\" antes de Jogar.",
        "fabric_added": "Coloquei o perfil \"Fabric {mc}\" no launcher. Abre o launcher e escolhe ele antes de clicar em Jogar.",
        "fabric_wait_failed": "Não consegui colocar o perfil do Fabric no launcher; deixei o launcher como estava. Os mods já estão na pasta: me pede de novo com o launcher fechado.",
        "fabric_remind": "Lembrete: fecha o launcher do Minecraft e eu coloco o perfil \"Fabric {mc}\" pros seus mods.",
        "fabric_wait_expired": "O launcher ficou aberto e eu não coloquei o perfil do Fabric. Os mods já estão na pasta: me pede de novo com o launcher fechado.",
        "steps_fabric_other": "Falta o Fabric: na tela dessa instância no seu launcher, adiciona o Fabric Loader pro Minecraft {mc} e abre o jogo de novo.",
        "steps_restart": "Fecha o jogo e abre de novo pelo mesmo perfil pra carregar.",
        "steps_pack": "No jogo: Opções, Pacotes de recursos, passa ele pra direita e clica em Concluído.",
        "steps_shader": "Depois, no jogo: Opções, Gráficos, Pacote de sombreadores, e escolhe o shader.",
    },
    "en": {
        "written": "Installed: {names}.",
        "reinstalled": "Reinstalled: {names} (a fresh, checked copy).",
        "already": "Already there: {names}.",
        "moved": "Moved {n} older version(s) to the {folder} folder; nothing was deleted.",
        "in_use": "I couldn't replace {names} with the game open: close the game and ask me again.",
        "failed": "I couldn't download {names}; try again in a bit.",
        "steps_fabric_official": "Now close the game, open the launcher and pick the \"Fabric {mc}\" profile before you click Play.",
        "fabric_wait": "The launcher still needs a Fabric profile, and with the launcher open it would write over it: I'll add it as soon as you close the Minecraft Launcher. Then open the launcher and pick \"Fabric {mc}\" before you click Play.",
        "fabric_added": "I added the \"Fabric {mc}\" profile to the launcher. Open the launcher and pick it before you click Play.",
        "fabric_wait_failed": "I couldn't add the Fabric profile to the launcher; I left the launcher as it was. The mods are already in the folder: ask me again with the launcher closed.",
        "fabric_remind": "Reminder: close the Minecraft Launcher and I'll add the \"Fabric {mc}\" profile for your mods.",
        "fabric_wait_expired": "The launcher stayed open, so I didn't add the Fabric profile. The mods are already in the folder: ask me again with the launcher closed.",
        "steps_fabric_other": "Fabric is still missing: on this instance's screen in your launcher, add Fabric Loader for Minecraft {mc} and start the game again.",
        "steps_restart": "Close the game and start it again from the same profile to load it.",
        "steps_pack": "In the game: Options, Resource Packs, move it to the right and click Done.",
        "steps_shader": "Then, in the game: Options, Video Settings, Shader Packs, and pick the shader.",
    },
    "es": {
        "written": "Instalé: {names}.",
        "reinstalled": "Reinstalé: {names} (una copia nueva, verificada).",
        "already": "Ya estaba: {names}.",
        "moved": "Moví {n} versión(es) antigua(s) a la carpeta {folder}; no se borró nada.",
        "in_use": "No pude cambiar {names} con el juego abierto: cierra el juego y pídemelo de nuevo.",
        "failed": "No pude descargar {names}; inténtalo de nuevo en un rato.",
        "steps_fabric_official": "Ahora cierra el juego, abre el launcher y elige el perfil \"Fabric {mc}\" antes de darle a Jugar.",
        "fabric_wait": "Falta el perfil de Fabric en el launcher, y con el launcher abierto lo sobrescribiría: lo pongo en cuanto cierres el launcher de Minecraft. Después abre el launcher y elige \"Fabric {mc}\" antes de Jugar.",
        "fabric_added": "Puse el perfil \"Fabric {mc}\" en el launcher. Abre el launcher y elígelo antes de darle a Jugar.",
        "fabric_wait_failed": "No pude poner el perfil de Fabric en el launcher; lo dejé como estaba. Los mods ya están en la carpeta: pídemelo de nuevo con el launcher cerrado.",
        "fabric_remind": "Recordatorio: cierra el launcher de Minecraft y pongo el perfil \"Fabric {mc}\" para tus mods.",
        "fabric_wait_expired": "El launcher siguió abierto y no puse el perfil de Fabric. Los mods ya están en la carpeta: pídemelo de nuevo con el launcher cerrado.",
        "steps_fabric_other": "Falta Fabric: en la pantalla de esta instancia en tu launcher, añade Fabric Loader para Minecraft {mc} y abre el juego de nuevo.",
        "steps_restart": "Cierra el juego y ábrelo de nuevo con el mismo perfil para cargarlo.",
        "steps_pack": "En el juego: Opciones, Paquetes de recursos, pásalo a la derecha y haz clic en Hecho (o Aceptar).",
        "steps_shader": "Después, en el juego: Opciones, Gráficos, Shader Packs, y elige el shader.",
    },
}
