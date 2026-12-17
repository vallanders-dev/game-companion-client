"""client/skin_save.py - writes the skin Ombri drew (server/skins.py) to the
player's Pictures\\Ombri\\skins folder, only on their "Salvar" / "salva a
skin", and says how to use it. Ombri cannot put it on the account (that
needs the player's own Microsoft sign-in), so the steps are the launcher's.

The PNG is checked before it is written: a real PNG, exactly 64x64. A file
of the same name is never overwritten ("Cavaleiro (2).png"). The folder comes
from Windows' own Pictures location at call time (no path at import).
"""
from __future__ import annotations

import base64
import ctypes
import io
import os
import re
from pathlib import Path

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
MAX_PNG_BYTES = 64 * 1024
_FOLDERID_PICTURES = "{33E28130-4E1E-4676-835A-98395C3BC3BB}"


def pictures_dir() -> Path:
    """Windows' Pictures folder (OneDrive-redirected too), else ~/Pictures."""
    try:
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                        ("Data4", ctypes.c_ubyte * 8)]
        guid = GUID()
        ctypes.oledll.ole32.CLSIDFromString(_FOLDERID_PICTURES, ctypes.byref(guid))
        out = ctypes.c_wchar_p()
        ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(out))
        path = Path(out.value)
        ctypes.windll.ole32.CoTaskMemFree(out)
        if path.is_dir():
            return path
    except Exception:  # noqa: BLE001 - not Windows, or the call failed: the usual place
        pass
    return Path(os.path.expanduser("~")) / "Pictures"


def check_png(png_b64: str) -> bytes:
    """The skin's bytes, or ValueError: base64 of a 64x64 PNG, small."""
    data = base64.b64decode(png_b64 or "", validate=True)
    if not data.startswith(PNG_MAGIC) or len(data) > MAX_PNG_BYTES:
        raise ValueError("not a skin png")
    from PIL import Image
    with Image.open(io.BytesIO(data)) as img:
        if img.size != (64, 64) or img.format != "PNG":
            raise ValueError("not 64x64")
    return data


def safe_name(name: str) -> str:
    name = re.sub(r"[^\w\- ]", "", str(name or ""), flags=re.UNICODE).strip()[:40]
    return name or "skin"


def save(png_b64: str, name: str, folder: Path | None = None) -> Path:
    """Write the skin; the path written. ValueError on a bad PNG."""
    data = check_png(png_b64)
    folder = Path(folder) if folder is not None else pictures_dir() / "Ombri" / "skins"
    folder.mkdir(parents=True, exist_ok=True)
    base = safe_name(name)
    path = folder / f"{base}.png"
    n = 2
    while path.exists():
        path = folder / f"{base} ({n}).png"
        n += 1
    with open(path, "xb") as f:  # "x": never over a file that appeared meanwhile
        f.write(data)
    return path


def steps(path: Path, model: str, language: str) -> str:
    """The manual steps, one paragraph per edition (no launcher was found to add it to)."""
    t = TEXTS.get(language) or TEXTS["pt"]
    return t["java"].format(model=t["slim"] if model == "slim" else t["classic"]) + "\n" + t["bedrock"]


def saved_line(path: Path, language: str) -> str:
    return (TEXTS.get(language) or TEXTS["pt"])["saved"].format(path=str(path))


def reveal(path) -> bool:
    """Explorer, on the file itself (selected). Only a file that exists; never a shell."""
    import subprocess

    from client.proc import NO_WINDOW

    p = Path(str(path or ""))
    if os.name != "nt" or not p.is_file():
        return False
    try:
        subprocess.Popen(f'explorer /select,"{p}"', creationflags=NO_WINDOW)
        return True
    except OSError:
        return False


TEXTS = {
    "pt": {"saved": "Salvei em {path}.",
           "java": "No Java: abre o launcher, Skins, Nova skin, Procurar, escolhe esse arquivo, marca o modelo {model} e salva.",
           "bedrock": "No Bedrock: Vestiário, Editar Personagem, a aba Aparências Clássicas, Importar, Escolher nova aparência.",
           "classic": "de braços largos", "slim": "de braços finos",
           "failed": "Não consegui salvar a skin."},
    "en": {"saved": "Saved to {path}.",
           "java": "On Java: open the launcher, Skins, New skin, Browse, pick that file, choose the {model} model and save.",
           "bedrock": "On Bedrock: Dressing Room, Edit Character, the Classic Skins tab, Import, Choose New Skin.",
           "classic": "Classic (wide arms)", "slim": "Slim (narrow arms)",
           "failed": "I couldn't save the skin."},
    "es": {"saved": "La guardé en {path}.",
           "java": "En Java: abre el launcher, Skins, Nueva skin, Examinar, elige ese archivo, marca el modelo {model} y guarda.",
           "bedrock": "En Bedrock: Vestidor, Editar personaje, la pestaña Aspectos clásicos, Importar, Elegir nuevo aspecto.",
           "classic": "de brazos anchos", "slim": "de brazos delgados",
           "failed": "No pude guardar la skin."},
}
