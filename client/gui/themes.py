"""client/gui/themes.py - the window's themes (0.3.0; Harry, 2026-12-24).

A theme is a signature that recalls a kind of game, never a copy of one game's art, logos or
fonts: a family of background (plain, pixels, lines of light), for some a place drawn for Ombri
(`scene`: a canyon of blocks, a boulevard at dusk, never a game's own picture), and a few colours. It changes
the accent (a bar's fill, a switch that is on, the main button), the wall's colour set against
it, and the window's background. The cards stay dark and let the background show through, and
the words keep their colours, so a theme can never make an answer hard to read.

The colours live in `client/gui/tokens.py` (`ACCENT`, `WALL`, `ACCENT_INK`, `BASE`): `apply`
writes them there and tells the window. So a colour a theme changes is read when it is used
(`tokens.ACCENT` in paint code, a style sheet rebuilt on `bus().changed`), never kept from
import time: eval/themes_harness.py looks for the old accent left on the screen.

No Qt at import: `bus()` makes its QObject the first time a window asks for it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace

from client.gui import tokens

DEFAULT = "ombri"


@dataclass(frozen=True)
class Theme:
    key: str
    family: str      # the background: "plain", "pixels" or "light"
    base: str        # the window behind the cards
    accent: str
    wall: str        # set against the accent: what a bar can never reach
    ink: str         # words on the accent (the main button)
    scene: str = ""  # a place behind the window: a picture of client/gui/assets/scenes/ (in pixel art: tools/make_theme_scene.py; one that moves: tools/make_living_place.py)


LIBRARY: dict[str, Theme] = {t.key: t for t in (
    Theme("ombri", "plain", tokens.BG, "#FF6B4A", "#5B7CFF", "#14161C"),
    Theme("graphite", "plain", "#0F0F10", "#C9CDD4", "#6F7682", "#14161C"),
    Theme("pixels_grass", "pixels", "#0A0F0B", "#6FCB4F", "#C98A4B", "#0C1209", scene="pixels_canyon"),   # a canyon of blocks that moves: Minecraft's (owner, 2026-12-26)
    Theme("pixels_pond", "pixels", "#0A0F0B", "#6FCB4F", "#C98A4B", "#0C1209", scene="pixels_pond"),       # the pond in pixel art of 2026-12-24: Stardew's (owner, 2026-12-26)
    Theme("pixels_cave", "pixels", "#0D0B12", "#B48CFF", "#5FCF9A", "#120D1C"),
    Theme("neon_city", "pixels", "#0B0714", "#FF4FA3", "#3FD0E0", "#1A0612", scene="neon_boulevard"),   # a boulevard at dusk that moves: GTA's (owner, 2026-12-26; "neon_city" is the city in pixel art of 2026-12-25, still a file of the app)
    Theme("light_gold", "light", "#0A0C15", "#E8C36A", "#7FD6E0", "#15120A"),
    Theme("light_rail", "light", "#090B14", "#8FB4FF", "#F0C36A", "#0A1020"),
)}

# The game in front -> its family's theme. Matched on the game's name as the window shows it,
# lower case; a game nobody listed keeps Ombri's own theme.
# A game here is a game Ombri really supports: its own theme is the sign of it (Harry, 2026-12-25; `learning.md`).
# The list grows game after game; a game without real support stays out and keeps the plain theme.
GAMES: tuple[tuple[str, str], ...] = (
    ("minecraft", "pixels_grass"), ("stardew", "pixels_pond"), ("terraria", "pixels_cave"),
    ("grand theft auto", "neon_city"), ("gta", "neon_city"),
    ("genshin", "light_gold"), ("honkai", "light_rail"), ("zenless", "light_rail"), ("wuthering", "light_rail"),
)

# The player's own accent (the "Aparência" page): a closed list, each light enough for the dark ink on it and
# clear on every theme's background (eval/appearance_harness.py measures both). "" is the theme's own.
ACCENTS: tuple[str, ...] = ("#FF6B4A", "#E8C36A", "#6FCB4F", "#5FCF9A", "#8FB4FF", "#B48CFF", "#E25DD0")
ACCENT_INK = LIBRARY[DEFAULT].ink   # the dark ink of Ombri's own theme
PREFS = {"follow": True, "theme": DEFAULT, "accent": "", "place": True}

_current = DEFAULT
_shown: Theme | None = None   # the theme as it is on screen: the player's accent on it, its place taken away
_prefs = dict(PREFS)
_game: str | None = None
_bus = None
_styled: list = []   # (weak widget, make): style sheets that hold a theme's colour


def styled(widget, make) -> None:
    """`widget.setStyleSheet(make())` now, and again each time a theme is applied: for a style sheet that
    holds a colour a theme changes. `make` reads `tokens` when called."""
    import weakref
    widget.setStyleSheet(make())
    _styled.append((weakref.ref(widget), make))
    if len(_styled) % 64 == 0:   # a session with one theme never calls apply(): forget dead widgets as the list grows
        import shiboken6
        _styled[:] = [(r, m) for r, m in _styled if r() is not None and shiboken6.isValid(r())]


def _restyle() -> None:
    import shiboken6
    alive = []
    for ref, make in _styled:
        w = ref()
        if w is not None and shiboken6.isValid(w):
            sheet = make()
            if sheet != w.styleSheet():   # the same sheet set again still goes through every widget under it
                w.setStyleSheet(sheet)
            alive.append((ref, make))
    _styled[:] = alive


def get(key: str | None) -> Theme:
    """The theme called `key`; Ombri's own for a name nobody knows (a settings file from another version)."""
    return LIBRARY.get(key or "", LIBRARY[DEFAULT])


def for_game(name: str | None) -> str:
    low = name.lower() if isinstance(name, str) else ""
    # a word of three letters or fewer ("gta") must stand alone: "Vegtables Tycoon" is not GTA
    return next((key for word, key in GAMES if (re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", low) if len(word) <= 3 else word in low)), DEFAULT)


def page_bg() -> str:
    """The colour behind the conversation now: for what must cover what scrolls under it (a hint's strip).
    Over a theme's background that is the chat panel's own colour (client/gui/backdrop.py), without its glass."""
    if current().family == "plain":
        return tokens.CHAT_BG
    from client.gui.backdrop import panel_colour
    return panel_colour().name()


def current() -> Theme:
    """The theme on screen, as the player set it: with their accent, and plain when they turned the place off."""
    return _shown if _shown is not None else LIBRARY[_current]


def clean_prefs(data) -> dict:
    """The player's choices out of anything read from a file: a value that is not what it should be is the default."""
    data = data if isinstance(data, dict) else {}
    return {"follow": data.get("follow") is not False,
            "theme": data["theme"] if isinstance(data.get("theme"), str) and data["theme"] in LIBRARY else DEFAULT,
            "accent": data["accent"] if isinstance(data.get("accent"), str) and data["accent"] in ACCENTS else "",
            "place": data.get("place") is not False}


def prefs() -> dict:
    return dict(_prefs)


def wanted(game: str | None = None, choices: dict | None = None) -> str:
    """The theme for this game with these choices: the game's own when the player lets the window follow the
    game and Ombri has one for it, else the theme they picked."""
    choices = choices if choices is not None else _prefs
    own = for_game(game if game is not None else _game)
    return own if choices["follow"] and own != DEFAULT else choices["theme"]


def set_prefs(data) -> Theme:
    """The player's choices (the "Aparência" page, or the file at start), on screen at once."""
    global _prefs
    _prefs = clean_prefs(data)
    return apply(wanted())


def set_game(name: str | None) -> Theme:
    """The game in front: it picks the theme, unless the player said otherwise."""
    global _game
    _game = name
    return apply(wanted())


def _dress(theme: Theme) -> Theme:
    if _prefs["accent"]:
        theme = replace(theme, accent=_prefs["accent"], ink=ACCENT_INK)
    if not _prefs["place"]:
        theme = replace(theme, family="plain", scene="")
    return theme


def bus():
    """The object that says a theme was applied (`.changed`), made on first use."""
    global _bus
    if _bus is None:
        from PySide6.QtCore import QObject, Signal

        class _Bus(QObject):
            changed = Signal()
        _bus = _Bus()
    return _bus


def apply(key: str | None) -> Theme:
    """Makes `key` the theme: writes its colours in tokens, tells the window, repaints what is on screen.
    Applying the theme already on does nothing."""
    global _current, _shown
    theme = _dress(get(key))
    if theme == _shown and tokens.ACCENT == theme.accent:
        return theme
    _current, _shown = theme.key, theme
    tokens.ACCENT, tokens.WALL, tokens.ACCENT_INK, tokens.BASE = theme.accent, theme.wall, theme.ink, theme.base
    if _bus is not None:
        _bus.changed.emit()
    try:
        _restyle()
        from PySide6.QtWidgets import QApplication
        if QApplication.instance() is not None:
            for w in QApplication.allWidgets():
                w.update()   # paint code reads tokens when it paints
    except ImportError:
        pass
    return theme
