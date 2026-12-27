"""client/gui/appearance.py - the "Aparência" page of the settings (0.3.0; Harry, 2026-12-25).

Four choices about the window's look, and nothing else:
  follow  the theme changes by itself with the game in front (a game Ombri has a theme for)
  theme   the theme when no such game is in front, or when the player does not follow the game
  accent  the theme's own accent, or one of `themes.ACCENTS` (a closed list)
  place   the place behind the window, the pixels that light up and the halos: on or off

A choice is on screen at once and kept at once: the player sees a look to pick it, so there is no
"Salvar" here (the other pages keep theirs: they change how Ombri listens and speaks). The file is
`appearance.json` in the pane's folder (%APPDATA%/Parca): four values, nothing about the player or
what they asked. `themes.clean_prefs` reads it: a broken file is the defaults.
"""
from __future__ import annotations

import json
import random
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QAbstractButton, QBoxLayout, QCheckBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from client.gui.plain import PlainLabel
from client.gui import pane_store, themes, tokens
from client.gui.fonts import BODY_FAMILY
from client.gui.ui_texts import ui

FILE_NAME = "appearance.json"
ORDER = ("ombri", "graphite", "pixels_grass", "pixels_pond", "pixels_cave", "neon_city", "light_gold", "light_rail")   # the tiles, in this order
TILE_H = 122
TILE_MIN_W = 110
WIDE = 520          # three tiles a row from this width, two under it

_store: Path | None = None   # the folder a test gave (None: %APPDATA%/Parca, worked out when used)


def path() -> Path:
    return (_store or pane_store.default_dir()) / FILE_NAME


def load() -> dict:
    return themes.clean_prefs(pane_store._read_json(path()))


def save(prefs: dict) -> None:
    try:
        pane_store._write_atomic(path(), json.dumps(themes.clean_prefs(prefs)).encode("utf-8"))
    except OSError:
        pass   # the look stays for this session; next time it is the last one kept


def start(store_dir: Path | None = None) -> None:
    """At the app's start: where the file is, and the look it holds on screen."""
    global _store
    _store = store_dir
    themes.set_prefs(load())


def _text(size: int, color: str, weight: int = 400) -> QLabel:
    lab = PlainLabel()
    lab.setWordWrap(True)
    lab.setStyleSheet(f'color: {color}; font-size: {size}px; font-weight: {weight}; font-family: "{BODY_FAMILY}"; background: transparent;')
    return lab


class ThemeTile(QAbstractButton):
    """One theme to pick: a small picture of its window (its background, a question box in its accent), its
    name, its two colours. Drawn from the theme itself, so a new theme needs nothing here."""

    def __init__(self, key: str) -> None:
        super().__init__()
        self.key = key
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(TILE_MIN_W)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt's name
        return QSize(200, TILE_H)

    def name_room(self, with_dots: bool) -> int:
        """The width the name has, beside its two colours or alone on its line."""
        return self.width() - 2 - (56 if with_dots else 24)

    def name_whole(self) -> bool:
        font = QFont(BODY_FAMILY)
        font.setPixelSize(13)
        font.setWeight(QFont.Weight.Medium)
        from PySide6.QtGui import QFontMetrics
        return QFontMetrics(font).horizontalAdvance(self.text()) <= self.name_room(with_dots=False)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt's name
        theme = themes.get(self.key)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        card = QPainterPath()
        card.addRoundedRect(r, tokens.R_MD, tokens.R_MD)
        p.fillPath(card, QColor(tokens.PANEL))
        view = QRectF(r.left() + 6, r.top() + 6, r.width() - 12, r.height() - 44)
        clip = QPainterPath()
        clip.addRoundedRect(view, 6, 6)
        p.save()
        p.setClipPath(clip)
        p.fillRect(view, QColor(theme.base))
        self._paint_background(p, theme, view)
        box = QRectF(view.center().x() - min(50.0, view.width() / 2 - 8), view.bottom() - 30, min(100.0, view.width() - 16), 22)
        shape = QPainterPath()
        shape.addRoundedRect(box, 5, 5)
        p.fillPath(shape, QColor(22, 24, 30, 235))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(theme.accent), 1))
        p.drawPath(shape)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.accent))
        p.drawEllipse(QPointF(box.right() - 12, box.center().y()), 6, 6)
        p.restore()
        on = self.isChecked()
        hot = self.underMouse() or self.hasFocus()
        ring = QColor(tokens.ACCENT) if on else QColor(255, 255, 255, 70 if hot else 26)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(ring, 2 if on else 1))
        p.drawPath(card)
        font = QFont(BODY_FAMILY)
        font.setPixelSize(13)
        font.setWeight(QFont.Weight.Medium if on else QFont.Weight.Normal)
        p.setFont(font)
        p.setPen(QColor(tokens.TEXT))
        dots = self.name_room(with_dots=True) >= p.fontMetrics().horizontalAdvance(self.text())
        words = QRectF(r.left() + 12, r.bottom() - 34, self.name_room(with_dots=dots), 30)
        p.drawText(words, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   p.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, int(words.width())))
        p.setPen(Qt.PenStyle.NoPen)
        for k, colour in enumerate((theme.accent, theme.wall) if dots else ()):   # a narrow tile: the name whole, before its two colours
            p.setBrush(QColor(colour))
            p.drawEllipse(QPointF(r.right() - 30 + k * 14, r.bottom() - 19), 5, 5)
        if on:
            c = QPointF(r.right() - 18, r.top() + 18)
            p.setBrush(QColor(tokens.ACCENT))
            p.drawEllipse(c, 9, 9)
            p.setPen(QPen(QColor(tokens.ACCENT_INK), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolyline([c + QPointF(-4, 0), c + QPointF(-1, 3), c + QPointF(4, -3)])
        p.end()

    @staticmethod
    def _paint_background(p: QPainter, theme: themes.Theme, view: QRectF) -> None:
        """The theme's signature, small: its place when it has one, else a few of its pixels or lines of light."""
        from client.gui.backdrop import scene_picture
        picture = scene_picture(theme.scene) if theme.scene else None
        if picture is not None:
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            side = min(picture.width(), picture.height() * view.width() / max(1.0, view.height()))
            p.drawImage(view, picture, QRectF(0, 0, side, side * view.height() / max(1.0, view.width())))
            return
        rnd = random.Random(theme.key)   # the same tile, the same picture
        if theme.family == "pixels":
            for _ in range(46):
                c = QColor(theme.accent if rnd.random() < 0.6 else theme.wall)
                c.setAlphaF(0.15 + 0.5 * rnd.random())
                s = 3 if rnd.random() < 0.85 else 6
                p.fillRect(QRectF(view.left() + int(rnd.random() * view.width() / 3) * 3, view.top() + int(rnd.random() * view.height() / 3) * 3, s, s), c)
        elif theme.family == "light":
            for i in range(5):
                c = QColor(theme.accent if i % 2 else theme.wall)
                c.setAlphaF(0.2 + 0.3 * rnd.random())
                p.setPen(QPen(c, 1))
                y = view.top() + (i + 0.4 + 0.4 * rnd.random()) * view.height() / 4
                p.drawLine(QPointF(view.left(), y), QPointF(view.right(), y - view.width() * 0.32))
            p.setPen(Qt.PenStyle.NoPen)


class Swatch(QAbstractButton):
    """One accent to pick: a disc of the colour, ringed when it is the one."""

    def __init__(self, colour: str) -> None:
        super().__init__()
        self.colour = colour
        self.setCheckable(True)
        self.setFixedSize(28, 30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt's name
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QPointF(self.width() / 2, self.height() / 2)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self.colour))
        p.drawEllipse(c, 10, 10)
        if self.isChecked() or self.hasFocus() or self.underMouse():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(tokens.TEXT if self.isChecked() else tokens.TEXT_2), 2 if self.isChecked() else 1))
            p.drawEllipse(c, 13.5, 13.5)
        p.end()


class ThemeAccent(QAbstractButton):
    """"Do tema": the theme's own accent (no colour of the player's)."""

    def __init__(self) -> None:
        super().__init__()
        self.setCheckable(True)
        self.setFixedHeight(26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def _font(self) -> QFont:
        font = QFont(BODY_FAMILY)
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.Medium)
        return font

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt's name
        from PySide6.QtGui import QFontMetrics
        return QSize(QFontMetrics(self._font()).horizontalAdvance(self.text()) + 24, 26)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt's name
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setBrush(QColor(tokens.CONTROL))
        on = self.isChecked()
        p.setPen(QPen(QColor(tokens.ACCENT) if on else QColor(255, 255, 255, 70 if self.hasFocus() or self.underMouse() else 26), 1.5 if on else 1))
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        p.setFont(self._font())
        p.setPen(QColor(tokens.TEXT if on else tokens.TEXT_2))
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, self.text())
        p.end()


class AppearanceCard(QFrame):
    """The page. It has what `settings_panel.SettingsPanel.cards()` asks of a group (`caps`, `rows`, `set_flat`),
    and none of its rows: nothing here goes through "Salvar". The app shows it in the sheet only, where a
    group has no frame: it paints none outside it either."""

    changed = Signal(dict)   # the player's choices, each time one changes (already on screen and kept)

    def __init__(self) -> None:
        super().__init__()
        from client.gui.settings_panel import Switch   # here: settings_panel builds this card
        self.lang = "pt"
        self.rows: list = []
        self.flat = False
        self._loading = False
        self.col = QVBoxLayout(self)
        self.col.setContentsMargins(16, 14, 16, 12)
        self.col.setSpacing(0)
        self.caps = PlainLabel()
        self.caps.setObjectName("caps")
        self.col.addWidget(self.caps)

        self.follow_box, self.place_box = QCheckBox(self), QCheckBox(self)
        for box in (self.follow_box, self.place_box):
            box.hide()
        self.follow_switch, self.place_switch = Switch(self.follow_box), Switch(self.place_box)
        self.follow_title, self.follow_sub = _text(15, tokens.TEXT, 500), _text(12, tokens.TEXT_2)
        self.theme_title, self.theme_sub = _text(15, tokens.TEXT, 500), _text(12, tokens.TEXT_2)
        self.accent_title, self.accent_sub = _text(15, tokens.TEXT, 500), _text(12, tokens.TEXT_2)
        self.place_title, self.place_sub = _text(15, tokens.TEXT, 500), _text(12, tokens.TEXT_2)
        self.note = _text(12, tokens.TEXT_3)

        self.col.addLayout(self._row(self.follow_title, self.follow_sub, self.follow_switch))
        self._line()
        head = QVBoxLayout()
        head.setContentsMargins(0, 12, 0, 8)
        head.setSpacing(2)
        head.addWidget(self.theme_title)
        head.addWidget(self.theme_sub)
        self.col.addLayout(head)
        self.tiles = {key: ThemeTile(key) for key in ORDER if key in themes.LIBRARY}
        self.grid = QGridLayout()
        self.grid.setContentsMargins(0, 0, 0, 12)
        self.grid.setSpacing(10)
        self.col.addLayout(self.grid)
        self._columns = 0
        self._lay_tiles(3)
        for key, tile in self.tiles.items():
            tile.clicked.connect(lambda _=False, k=key, t=tile: self._pick(t, theme=k))
        self._line()
        self.own_accent = ThemeAccent()
        self.swatches = {colour: Swatch(colour) for colour in themes.ACCENTS}
        colours = QHBoxLayout()
        colours.setContentsMargins(0, 0, 0, 0)
        colours.setSpacing(2)
        colours.addWidget(self.own_accent)
        colours.addSpacing(6)
        for colour, swatch in self.swatches.items():
            colours.addWidget(swatch)
            swatch.clicked.connect(lambda _=False, c=colour, s=swatch: self._pick(s, accent=c))
        self.own_accent.clicked.connect(lambda _=False: self._pick(self.own_accent, accent=""))
        self.accent_box = QWidget()
        self.accent_box.setLayout(colours)
        words = QVBoxLayout()
        words.setSpacing(2)
        words.addWidget(self.accent_title)
        words.addWidget(self.accent_sub)
        self.accent_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)   # the colours beside the words; under them in a narrow page
        self.accent_row.setContentsMargins(0, 12, 0, 12)
        self.accent_row.setSpacing(10)
        self.accent_row.addLayout(words, 1)
        self.accent_row.addWidget(self.accent_box, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.col.addLayout(self.accent_row)
        self._line()
        self.col.addLayout(self._row(self.place_title, self.place_sub, self.place_switch))
        self._line()
        self.col.addSpacing(10)
        self.col.addWidget(self.note)
        self.col.addStretch(1)

        self.follow_box.toggled.connect(lambda on: self._pick(self.follow_switch, follow=on))
        self.place_box.toggled.connect(lambda on: self._pick(self.place_switch, place=on))
        themes.bus().changed.connect(self.update)
        self.set_language("pt")
        self.show_prefs(themes.prefs())

    # -- building --------------------------------------------------------------------------
    @staticmethod
    def _row(title: QLabel, sub: QLabel, control: QWidget) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(0, 12, 0, 12)
        row.setSpacing(12)
        words = QVBoxLayout()
        words.setSpacing(2)
        words.addWidget(title)
        words.addWidget(sub)
        row.addLayout(words, 1)
        row.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        return row

    def _line(self) -> None:
        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet("background: rgba(255,255,255,0.07);")
        self.col.addWidget(line)

    def _lay_tiles(self, columns: int) -> None:
        if columns == self._columns:
            return
        self._columns = columns
        for tile in self.tiles.values():
            self.grid.removeWidget(tile)
        for c in range(3):
            self.grid.setColumnStretch(c, 1 if c < columns else 0)
        for i, tile in enumerate(self.tiles.values()):
            self.grid.addWidget(tile, i // columns, i % columns)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt's name
        super().resizeEvent(event)
        wide = self.width() >= WIDE
        self._lay_tiles(3 if wide else 2)
        self.accent_row.setDirection(QBoxLayout.Direction.LeftToRight if wide else QBoxLayout.Direction.TopToBottom)

    def set_flat(self, on: bool) -> None:
        """In the sheet: no frame, the rows lie on the panel (as `SettingsCard.set_flat`)."""
        self.flat = bool(on)
        self.col.setContentsMargins(0, 0, 0, 12) if on else self.col.setContentsMargins(16, 14, 16, 12)

    # -- words -----------------------------------------------------------------------------
    def set_language(self, lang: str) -> None:
        self.lang = lang
        self.caps.setText(ui(lang, "set_card_look").upper())
        for lab, key in ((self.follow_title, "look_follow"), (self.follow_sub, "look_follow_sub"), (self.theme_title, "look_theme"),
                         (self.theme_sub, "look_theme_sub"), (self.accent_title, "look_accent"), (self.accent_sub, "look_accent_sub"),
                         (self.place_title, "look_place"), (self.place_sub, "look_place_sub"), (self.note, "look_note")):
            lab.setText(ui(lang, key))
        for key, tile in self.tiles.items():
            tile.setText(ui(lang, f"look_t_{key}"))
            tile.setAccessibleName(tile.text())
        self.own_accent.setText(ui(lang, "look_accent_theme"))
        self.own_accent.updateGeometry()
        for i, swatch in enumerate(self.swatches.values()):
            swatch.setAccessibleName(f"{ui(lang, 'look_accent')} {i + 1}")
        self.follow_switch.setAccessibleName(ui(lang, "look_follow"))
        self.place_switch.setAccessibleName(ui(lang, "look_place"))

    # -- the choices -----------------------------------------------------------------------
    def values(self) -> dict:
        theme = next((key for key, tile in self.tiles.items() if tile.isChecked()), themes.DEFAULT)
        accent = next((colour for colour, swatch in self.swatches.items() if swatch.isChecked()), "")
        return {"follow": self.follow_box.isChecked(), "theme": theme, "accent": accent, "place": self.place_box.isChecked()}

    def show_prefs(self, prefs: dict) -> None:
        """The controls say these choices (no choice is made: nothing is applied or kept)."""
        prefs = themes.clean_prefs(prefs)
        self._loading = True
        self.follow_box.setChecked(prefs["follow"])
        self.place_box.setChecked(prefs["place"])
        for key, tile in self.tiles.items():
            tile.setChecked(key == prefs["theme"])
        for colour, swatch in self.swatches.items():
            swatch.setChecked(colour == prefs["accent"])
        self.own_accent.setChecked(not prefs["accent"])
        self._loading = False
        self.update()

    def _pick(self, source: QWidget, **choice) -> None:
        """A choice made on `source` (the tile, the colour, the switch): on screen, kept, told."""
        if self._loading:
            return
        prefs = {**self.values(), **choice}
        self.show_prefs(prefs)
        self.repaint()   # the control says the choice before the window stands still to change its look (about 0.15 s)
        from client.gui import theme_wave
        theme_wave.change(source, lambda: themes.set_prefs(prefs))   # the new look spreads from what was clicked
        save(prefs)
        self.changed.emit(themes.prefs())
