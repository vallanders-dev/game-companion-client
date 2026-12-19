"""client/agent/packs.py - the games this app has a pack for (client/agent/pc_base.py says what a pack is).

Adding one: a module here with PACK = a subclass of pc_base.PcPack, and a line in PACKS. The server's side is
server/agent_packs/. Steps: docs/agentic/BUILD_ARCHITECTURE.md, "How to add the next game".
"""
from __future__ import annotations

from client.agent.pc_base import PcPack


def _minecraft() -> PcPack:
    from client.agent import minecraft_pack  # noqa: PLC0415 - written out, so the packaged app carries it
    return minecraft_pack.PACK


PACKS = {"minecraft": _minecraft}
DEFAULT = "minecraft"  # a call that names no game (every server so far) is this one's


def get(game: str = "") -> PcPack:
    """The game's pack; `PcPack` itself (reads, no change) for a game with none."""
    key = " ".join(str(game or DEFAULT).lower().split())
    made = PACKS.get(key)
    return made() if made is not None else PcPack(key, game)
