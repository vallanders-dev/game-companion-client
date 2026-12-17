import os as _os
import sys as _sys

# A .venv install running as Ombri.exe: its Python DLLs are copies, checked before anything else loads
# (client/venv_launcher.py).
if _os.name == "nt" and _sys.prefix != _sys.base_prefix and _os.path.basename(_sys.executable).lower() == "ombri.exe":
    from client.venv_launcher import heal as _heal

    _heal()
