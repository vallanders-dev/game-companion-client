"""client/skin_install.py - after a skin is saved (client/skin_save.py), find
the player's Minecraft installs and, on their click, put the skin in the
official launcher's skin library, one click ("Usar") from wearing it.

Plan and what was checked: docs/plans/2026-12-03_skin_add_to_minecraft.md.

- Java, official launcher: `.minecraft/launcher_custom_skins.json`, the
  library its Skins tab shows. Wearing a skin uploads it to the Microsoft
  account: only the player does that (their sign-in), so the add stops at the
  library. A Java skin belongs to the account, so it works in every version.
- The launcher reads that file when it starts and writes all of it when its
  library changes: with the launcher open an outside write can be lost, so
  `add_to_library` is never called then (`launcher_running`).
- Bedrock and TLauncher keep their skins in an account (synced / their
  website): found and named, the steps only.

Every path is an argument (`find_installs(appdata)`), none at import. A
write keeps a backup and reads the result back; any failure puts the backup
back (a silent wrong write is worse than a missed one).
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

LIBRARY = "launcher_custom_skins.json"
BACKUP_SUFFIX = ".ombri-bak"
MAX_LIBRARY_BYTES = 8 * 1024 * 1024   # a library bigger than this is not one we understand
LAUNCHER_EXES = ("minecraft.exe", "minecraftlauncher.exe")   # the Store launcher, the old one
BEDROCK_EXES = ("minecraft.windows.exe",)


class LibraryError(Exception):
    """The library could not be read, written or checked; nothing was changed."""


def find_installs(appdata: Path) -> dict:
    """What is on this PC, from `appdata` (%APPDATA%):
    {"java": bool (the official launcher's folder), "library": Path | None,
     "versions": int, "bedrock": bool, "tlauncher": bool}."""
    appdata = Path(appdata)
    mc = appdata / ".minecraft"
    official = (mc / "launcher_profiles.json").is_file() or (mc / LIBRARY).is_file()
    versions = 0
    if (mc / "versions").is_dir():
        try:
            versions = sum(1 for d in (mc / "versions").iterdir() if (d / f"{d.name}.json").is_file())
        except OSError:
            versions = 0
    return {"java": official, "library": (mc / LIBRARY) if official else None, "versions": versions,
            "bedrock": (appdata / "Minecraft Bedrock").is_dir(),
            "tlauncher": (mc / "TLauncher.exe").is_file() or (appdata / ".tlauncher").is_dir()}


def running_exes() -> set[str]:
    """The lower-case exe names running now (Windows; empty elsewhere)."""
    if sys.platform != "win32":
        return set()
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        return set()
    names: set[str] = set()
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            names.add(entry.szExeFile.lower())
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return names


def launcher_running(exes: set[str] | None = None) -> bool:
    return any(e in (running_exes() if exes is None else exes) for e in LAUNCHER_EXES)


GAME_WINDOW_EXES = ("javaw.exe", "java.exe", "minecraft.windows.exe")


def is_game_window(title: str, exe: str) -> bool:
    """A Minecraft game window (Java "Minecraft 1.21.4 - Singleplayer", Bedrock
    "Minecraft"), not a launcher's ("Minecraft Launcher" runs as Minecraft.exe;
    TLauncher's own window is "TLauncher ...")."""
    return (exe or "").lower() in GAME_WINDOW_EXES and (title or "").strip().lower().startswith("minecraft") \
        and "launcher" not in (title or "").lower()


def minecraft_game_open() -> bool:
    """A Minecraft game window is up now (Windows; False elsewhere or unsure).
    Window titles and exe names only, read on this PC, never sent."""
    if sys.platform != "win32":
        return False
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    k32 = ctypes.WinDLL("kernel32")
    found = [False]
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def exe_of(hwnd) -> str:
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = k32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(520)
            size = wintypes.DWORD(520)
            if not k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return ""
            return buf.value.rsplit("\\", 1)[-1]
        finally:
            k32.CloseHandle(h)

    def each(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        if buf.value.lower().startswith("minecraft") and is_game_window(buf.value, exe_of(hwnd)):
            found[0] = True
            return False
        return True

    try:
        user32.EnumWindows(proto(each), 0)
    except OSError:
        return False
    return found[0]


def _data_uri(png: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def _read(library: Path) -> dict:
    if not library.exists():
        return {"customSkins": {}, "version": 1}
    try:
        if library.stat().st_size > MAX_LIBRARY_BYTES:
            raise LibraryError("library too big")
        data = json.loads(library.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise LibraryError(f"unreadable: {type(exc).__name__}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("customSkins", {}), dict):
        raise LibraryError("not a skin library")
    data.setdefault("customSkins", {})
    return data


def in_library(library: Path, png: bytes) -> bool:
    """This exact skin file is already in the library."""
    uri = _data_uri(png)
    try:
        return any(isinstance(e, dict) and e.get("skinImage") == uri for e in _read(library)["customSkins"].values())
    except LibraryError:
        return False


def add_to_library(library: Path, png: bytes, name: str, slim: bool, model_png: bytes | None = None,
                   now: float | None = None) -> str:
    """Add the skin to the launcher's library. "added" or "already" (that very
    file is there). LibraryError when it could not, with the file as it was.
    Only call with the launcher closed (launcher_running)."""
    library = Path(library)
    data = _read(library)
    skins = data["customSkins"]
    uri = _data_uri(png)
    if any(isinstance(e, dict) and e.get("skinImage") == uri for e in skins.values()):
        return "already"
    n = 1 + max([int(k[5:]) for k in skins if k.startswith("skin_") and k[5:].isdigit()] or [0])
    key = f"skin_{n}"
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now)) + ".000Z"
    skins[key] = {"created": stamp, "id": key,
                  "modelImage": _data_uri(model_png) if model_png else uri,
                  "name": str(name or "Ombri")[:40], "skinImage": uri, "slim": bool(slim),
                  # Mojang gives the real id at upload ("Usar"); a placeholder of the
                  # same shape never matches the skin being worn (docs/plans/...)
                  "textureId": hashlib.sha256(png).hexdigest(), "updated": stamp}
    backup = library.with_name(library.name + BACKUP_SUFFIX)
    existed = library.exists()
    tmp = library.with_name(library.name + ".ombri-tmp")
    try:
        if existed:
            shutil.copy2(library, backup)
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, library)
        back = _read(library)["customSkins"].get(key)
        if not isinstance(back, dict) or back.get("skinImage") != uri:
            raise LibraryError("not there after writing")
    except (OSError, LibraryError) as exc:
        try:
            if existed and backup.exists():
                shutil.copy2(backup, library)
            elif not existed and library.exists():
                library.unlink()
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise LibraryError(f"write failed: {type(exc).__name__}") from exc
    return "added"


# ---------------------------------------------------------------- the waiting yes (owner, 2026-12-03)
WAIT_POLL_S = 2.0          # how often the launcher is looked for
WAIT_SETTLE_S = 2.0        # closed, then still closed this long later: it is not restarting
WAIT_MAX_S = 6 * 3600      # a yes older than this is not used: the player asks again


class WaitForLauncher:
    """One "Colocar" said while the launcher is open: kept, and done the moment
    the launcher is closed (checked twice, `settle` apart). `run()` blocks and
    returns "done" (`act` was called), "cancelled" or "expired"; `act` is never
    called after `cancel()`. One job per yes; the caller keeps at most one."""

    def __init__(self, act, running=None, poll: float = WAIT_POLL_S, settle: float = WAIT_SETTLE_S,
                 max_wait: float = WAIT_MAX_S, clock=time.monotonic) -> None:
        import threading
        self.act = act
        self.running = running or launcher_running
        self.poll, self.settle, self.max_wait, self.clock = poll, settle, max_wait, clock
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def run(self) -> str:
        start = self.clock()
        while not self._cancel.is_set():
            if self.clock() - start > self.max_wait:
                return "expired"
            if not self.running():
                if self._cancel.wait(self.settle):
                    break
                if not self.running():
                    self.act()
                    return "done"
            if self._cancel.wait(self.poll):
                break
        return "cancelled"


# ---------------------------------------------------------------- what the chat says
TEXTS = {
    "pt": {"looking": "Procurando seu Minecraft…",
           "found_java": "Minecraft Java (launcher oficial{versions})",
           "versions": ", {n} versões", "bedrock": "Bedrock", "tlauncher": "TLauncher",
           "offer": "Achei: {found}. Coloco a skin na biblioteca de skins do launcher?",
           "add": "Colocar", "skip": "Agora não",
           "none": "Não achei o launcher oficial do Minecraft Java neste PC.",
           "wait": "O launcher do Minecraft está aberto, e ele escreveria por cima. Coloco a skin assim que você fechar o launcher; o jogo pode continuar.",
           "waiting": "Esperando o launcher fechar…", "cancel": "Cancelar",
           "wait_cancelled": "Cancelei; não mexi no launcher. O arquivo continua salvo.",
           "wait_expired": "O launcher ficou aberto e eu não coloquei a skin. O arquivo continua salvo. Coloco quando ele fechar?",
           "added": "Coloquei \"{name}\" na biblioteca do launcher. Abre o launcher, Skins, clica nela e em Usar. Vale em todas as suas versões do Java; se o jogo estiver aberto, sai e entra de novo pra ver.",
           "already": "Essa skin já está na biblioteca do launcher: Skins, clica nela e em Usar.",
           "failed": "Não consegui colocar no launcher; deixei tudo como estava. O arquivo continua salvo.",
           "skipped": "Tudo bem; o arquivo continua salvo.",
           "bedrock_steps": "No Bedrock: Vestiário, Editar Personagem, a aba Aparências Clássicas, Importar, Escolher nova aparência, e escolhe o arquivo.",
           "remind": "Lembrete: fecha o launcher do Minecraft e eu coloco a skin \"{name}\" na biblioteca dele (aberto, ele escreveria por cima).",
           "remind_expired": "O launcher do Minecraft ficou aberto e eu não coloquei a skin \"{name}\". O arquivo continua salvo; é só me pedir de novo.",
           "tlauncher_steps": "No TLauncher a skin fica na sua conta do site do TLauncher: entra lá e envia o arquivo."},
    "en": {"looking": "Looking for your Minecraft…",
           "found_java": "Minecraft Java (official launcher{versions})",
           "versions": ", {n} versions", "bedrock": "Bedrock", "tlauncher": "TLauncher",
           "offer": "Found: {found}. Should I put the skin in the launcher's skin library?",
           "add": "Add it", "skip": "Not now",
           "none": "I didn't find the official Minecraft Java launcher on this PC.",
           "wait": "The Minecraft launcher is open, and it would write over the library. I'll add the skin as soon as you close the launcher; the game can keep running.",
           "waiting": "Waiting for the launcher to close…", "cancel": "Cancel",
           "wait_cancelled": "Cancelled; I didn't touch the launcher. The file is still saved.",
           "wait_expired": "The launcher stayed open and I didn't add the skin. The file is still saved. Add it when it closes?",
           "added": "I put \"{name}\" in the launcher's library. Open the launcher, Skins, click it and Use. It works in all your Java versions; if the game is open, leave and rejoin to see it.",
           "already": "That skin is already in the launcher's library: Skins, click it and Use.",
           "failed": "I couldn't add it to the launcher; I left everything as it was. The file is still saved.",
           "skipped": "Okay; the file is still saved.",
           "bedrock_steps": "On Bedrock: Dressing Room, Edit Character, the Classic Skins tab, Import, Choose New Skin, and pick the file.",
           "remind": "Reminder: close the Minecraft Launcher and I'll put the skin \"{name}\" in its library (open, it would write over it).",
           "remind_expired": "The Minecraft Launcher stayed open, so I didn't add the skin \"{name}\". The file is still saved; just ask me again.",
           "tlauncher_steps": "On TLauncher the skin lives in your TLauncher website account: sign in there and upload the file."},
    "es": {"looking": "Buscando tu Minecraft…",
           "found_java": "Minecraft Java (launcher oficial{versions})",
           "versions": ", {n} versiones", "bedrock": "Bedrock", "tlauncher": "TLauncher",
           "offer": "Encontré: {found}. ¿Pongo la skin en la biblioteca de skins del launcher?",
           "add": "Ponerla", "skip": "Ahora no",
           "none": "No encontré el launcher oficial de Minecraft Java en esta PC.",
           "wait": "El launcher de Minecraft está abierto, y escribiría encima. Pongo la skin en cuanto cierres el launcher; el juego puede seguir.",
           "waiting": "Esperando que se cierre el launcher…", "cancel": "Cancelar",
           "wait_cancelled": "Cancelado; no toqué el launcher. El archivo sigue guardado.",
           "wait_expired": "El launcher siguió abierto y no puse la skin. El archivo sigue guardado. ¿La pongo cuando se cierre?",
           "added": "Puse \"{name}\" en la biblioteca del launcher. Abre el launcher, Skins, haz clic en ella y en Usar. Sirve en todas tus versiones de Java; si el juego está abierto, sal y vuelve a entrar para verla.",
           "already": "Esa skin ya está en la biblioteca del launcher: Skins, haz clic en ella y en Usar.",
           "failed": "No pude ponerla en el launcher; dejé todo como estaba. El archivo sigue guardado.",
           "skipped": "Está bien; el archivo sigue guardado.",
           "bedrock_steps": "En Bedrock: Vestidor, Editar personaje, la pestaña Aspectos clásicos, Importar, Elegir nuevo aspecto, y elige el archivo.",
           "remind": "Recordatorio: cierra el launcher de Minecraft y pongo la skin \"{name}\" en su biblioteca (abierto, la sobrescribiría).",
           "remind_expired": "El launcher de Minecraft siguió abierto y no puse la skin \"{name}\". El archivo sigue guardado; pídemelo de nuevo.",
           "tlauncher_steps": "En TLauncher la skin va en tu cuenta del sitio de TLauncher: entra ahí y sube el archivo."},
}


# ---------------------------------------------------------------- where the player plays (owner, 2026-12-03)
# A Java skin belongs to the Microsoft account: worn once (the official launcher's "Usar", the
# Minecraft site, or a launcher's own skins page), every launcher that signs in with that
# account shows it. TLauncher and SKLauncher also have their own skin systems. So the offer
# leads with the launcher the game was started from (client/game_context.minecraft_front).
LAUNCHER_NAMES = {"tlauncher": "TLauncher", "sklauncher": "SKLauncher", "prism": "Prism Launcher",
                  "multimc": "MultiMC", "modrinth": "Modrinth App", "curseforge": "CurseForge",
                  "atlauncher": "ATLauncher", "gdlauncher": "GDLauncher", "lunar": "Lunar Client"}
OWN_SKINS = ("tlauncher", "sklauncher")          # a skin system of their own as well
FRONT_TEXTS = {
    "pt": {"front_bedrock": "Você está jogando no Bedrock.",
           "front_tlauncher": "Você está jogando pelo TLauncher.",
           "front_own": "Você está jogando pelo {name}, que tem o próprio sistema de skins: envia o arquivo por lá. Se você entra nele com conta Microsoft, a skin da conta também aparece.",
           "front_account": "Você está jogando pelo {name}. Ele usa a skin da sua conta Microsoft: vestindo uma vez, ela aparece lá também (sai e entra no mundo).",
           "front_other": "Você está jogando por outro launcher. Se ele entra com sua conta Microsoft, a skin da conta aparece lá também; se não, é pelo sistema de skins dele.",
           "front_modrinth": "Também dá pra vestir pela página Skins do Modrinth App.",
           "front_prism": "Também dá pra vestir pelo Manage Skins do Prism.",
           "own_too": "Se você entra com conta Microsoft, a skin da conta também aparece lá.",
           "offer_account": "Do launcher oficial você veste ela na sua conta num clique: coloco a skin na biblioteca dele?",
           "web_steps": "Sem o launcher oficial: entra no minecraft.net com sua conta, abre o Java Edition no seu perfil, troca a skin, escolhe o modelo ({model}) e envia o arquivo."},
    "en": {"front_bedrock": "You're playing Bedrock.",
           "front_tlauncher": "You're playing through TLauncher.",
           "front_own": "You're playing through {name}, which has its own skin system: upload the file there. If you sign in to it with a Microsoft account, the account's skin shows up too.",
           "front_account": "You're playing through {name}. It uses your Microsoft account's skin: wear it once and it shows up there too (leave and rejoin the world).",
           "front_other": "You're playing through another launcher. If it signs in with your Microsoft account, the account's skin shows up there too; if not, it's through its own skin system.",
           "front_modrinth": "You can also wear it from the Modrinth App's Skins page.",
           "front_prism": "You can also wear it from Prism's Manage Skins.",
           "own_too": "If you sign in with a Microsoft account, the account's skin shows up there too.",
           "offer_account": "From the official launcher you wear it on your account in one click: should I put the skin in its library?",
           "web_steps": "Without the official launcher: sign in at minecraft.net, open Java Edition on your profile, change the skin, pick the model ({model}) and upload the file."},
    "es": {"front_bedrock": "Estás jugando Bedrock.",
           "front_tlauncher": "Estás jugando con TLauncher.",
           "front_own": "Estás jugando con {name}, que tiene su propio sistema de skins: sube el archivo ahí. Si entras con una cuenta Microsoft, la skin de la cuenta también aparece.",
           "front_account": "Estás jugando con {name}. Usa la skin de tu cuenta Microsoft: póntela una vez y aparece ahí también (sal y vuelve a entrar al mundo).",
           "front_other": "Estás jugando con otro launcher. Si entra con tu cuenta Microsoft, la skin de la cuenta aparece ahí también; si no, es con su propio sistema de skins.",
           "front_modrinth": "También puedes ponértela desde la página Skins de Modrinth App.",
           "front_prism": "También puedes ponértela desde Manage Skins de Prism.",
           "own_too": "Si entras con una cuenta Microsoft, la skin de la cuenta también aparece ahí.",
           "offer_account": "Desde el launcher oficial te la pones en tu cuenta con un clic: ¿pongo la skin en su biblioteca?",
           "web_steps": "Sin el launcher oficial: entra en minecraft.net con tu cuenta, abre Java Edition en tu perfil, cambia la skin, elige el modelo ({model}) y sube el archivo."},
}


def front_line(front: str | None, language: str) -> str:
    """The first paragraph: where the player plays and what that means for the
    skin, with that launcher's own steps. "" for the official launcher or unknown."""
    t, f = texts(language), FRONT_TEXTS.get(language) or FRONT_TEXTS["pt"]
    if front == "bedrock":
        return f["front_bedrock"] + "\n" + t["bedrock_steps"]
    if front == "tlauncher":
        return f["front_tlauncher"] + "\n" + t["tlauncher_steps"] + " " + f["own_too"]
    if front in OWN_SKINS:
        return f["front_own"].format(name=LAUNCHER_NAMES[front])
    if front in LAUNCHER_NAMES:
        extra = f.get(f"front_{front}", "")
        return f["front_account"].format(name=LAUNCHER_NAMES[front]) + ("\n" + extra if extra else "")
    if front == "other":
        return f["front_other"]
    return ""


def offer_text(found: dict, front: str | None, language: str) -> str:
    """The offer, the launcher in front first (its own paragraph), then what
    was found and the question about the official library."""
    t, f = texts(language), FRONT_TEXTS.get(language) or FRONT_TEXTS["pt"]
    lead = front_line(front, language)
    if not lead:
        return t["offer"].format(found=found_line(found, language))
    if front == "bedrock":  # the Java library is a second thing for a Bedrock player
        return lead + "\n" + t["offer"].format(found=found_line(found, language))
    found_part = t["offer"].format(found=found_line(found, language)).split(". ")[0] + "."
    return lead + "\n" + found_part + " " + f["offer_account"]


def no_library_text(found: dict, front: str | None, model: str, language: str) -> str:
    """No official launcher on this PC: the launcher in front, then the
    Minecraft site (any launcher with a Microsoft account), then the rest."""
    t, f = texts(language), FRONT_TEXTS.get(language) or FRONT_TEXTS["pt"]
    parts = [front_line(front, language)]
    if front != "bedrock":
        parts.append(f["web_steps"].format(model="Slim" if model == "slim" else "Classic"))
    parts.append(other_steps(found, language, skip=front))
    return "\n".join(p for p in parts if p)


def texts(language: str) -> dict:
    return TEXTS.get(language) or TEXTS["pt"]


def found_line(found: dict, language: str) -> str:
    """"Minecraft Java (launcher oficial, 5 versões), Bedrock e TLauncher"."""
    t = texts(language)
    parts = []
    if found.get("java"):
        n = int(found.get("versions") or 0)
        parts.append(t["found_java"].format(versions=t["versions"].format(n=n) if n > 1 else ""))
    if found.get("bedrock"):
        parts.append(t["bedrock"])
    if found.get("tlauncher"):
        parts.append(t["tlauncher"])
    joiner = {"pt": " e ", "es": " y "}.get(language, " and ")
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + joiner + parts[-1] if parts else ""


def other_steps(found: dict, language: str, skip: str | None = None) -> str:
    """The steps for what Ombri cannot add itself, one line each. `skip`: the
    one in front, already said first."""
    t = texts(language)
    return "\n".join(t[k] for k, on in (("bedrock_steps", found.get("bedrock") and skip != "bedrock"),
                                         ("tlauncher_steps", found.get("tlauncher") and skip != "tlauncher")) if on)
