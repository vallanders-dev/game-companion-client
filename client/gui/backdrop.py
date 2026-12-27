"""The theme's background (0.3.0; Harry, 2026-12-24): one layer under the whole window.

A theme recalls a kind of game by a SIGNATURE, never by the game's art: small squares that light
up and fade for the block games ("pixels"), thin slanted lines with a gleam running along them and
small four-point sparks for the games of light ("light"). Ombri's own themes are "plain": no layer
at all, the window as it always was.

A theme can have a PLACE (`Theme.scene`; Harry, 2026-12-24, from the pictures he brought: "the
background is too discreet"): a picture drawn for Ombri (tools/make_theme_scene.py, a pond at dusk
in pixel art), one of its pixels a square of screen pixels, over the whole window. Then the place
is the signature, and what twinkles is its fireflies. The picture is only shown here, never drawn:
drawing it takes over a second.

A place can also MOVE (Harry, 2026-12-26; client/gui/living_place.py): then it is a picture as large as a
window, shown whole and sharp, with its own slow motion drawn over it (the pond's fireflies and squares are not
drawn over it: a place that moves has its own lights). Since 2026-12-26 two places move: Minecraft's canyon and
GTA's boulevard (the owner's yes of that day). The pond in pixel art is Stardew's place and stays still; the city in
pixel art is no theme's place and stays a file of the app. Under the chat's panel
it is frosted (soft and darker) and still: the words are read there.

Over it, the chat's PANEL (Harry, 2026-12-24): one sheet of dark glass behind everything the column
shows, so the words are read on a quiet ground while the place keeps its colours around it. It is
the sidebar's glass, darker (`PANEL_ALPHA`, `PANEL_DARKER`), with rounded top corners,
a thin light border and the cards' shadow. It starts under the top bar (the window's own buttons are
never under it) and runs out of the window at the bottom: no bottom edge is ever seen. When the
window leaves no room beside the column, it takes the whole width, square.

Around the question box, two HALOS (Harry, 2026-12-24, from a picture he brought): the accent at its
top left, the wall's colour at its bottom right, each a soft light with the theme's small squares
dissolving in it. Their colours are the theme's, so they follow the game. They are drawn on the
panel and stay inside it; the box throws the big shadow of a card.

Rules it keeps:
- calm where the words are: almost nothing is drawn in the middle of the column (`set_calm`);
- still while the player plays, or the window is hidden or minimised (`motion.quiet`): the same
  rule as Ombri's face. Slow on purpose (`motion.BACKDROP_FRAME`): it is a mood, not a show;
- every colour is the theme's (`tokens.BASE`, `tokens.ACCENT`, `tokens.WALL`), read when painted.
"""
from __future__ import annotations

import math
import random
import time

from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import QWidget

from client.gui import living_place, motion, themes, tokens

CELL = 12            # a pixel of the "pixels" family, in screen pixels
CALM = 0.0           # how much of the signature is left in the middle of the column
LINE_SLOPE = -0.32   # the lines of light lean this much
SCENES = Path(__file__).parent / "assets" / "scenes"
SCENE_CELL = 6       # a pixel of a place's picture, in screen pixels (larger on a window the picture cannot fill)
SCENE_BLUR = 3       # how soft the place is, in screen pixels (0: sharp pixels). Harry, 2026-12-25: slightly soft,
                     # the eye stays on the chat; the pixels can still be read
FLY_AREA = 18000     # one firefly per this many screen pixels
FLY_GLOW = 20        # how far a firefly's light reaches
FLY_LIGHT, FLY_BODY = "#B6F27A", "#E9FFC2"   # the place's own colours, like the picture's: not the theme's
FLIES = {"neon_city": ("#FF8AC2", "#FFE3F0")}   # ...a city's lamps are not a pond's fireflies
# Pixels of the place that light and fade slowly (Harry, 2026-12-25: "pixels lighting and fading slowly"): a square of
# the place takes a lighter shade of its own colour, then goes back to it. At the twinkle's approved speed.
GLINT_AREA = 5200    # one such pixel per this many screen pixels
GLINT_LIGHT = 170    # how much lighter (QColor.lighter) at its peak
GLINT_PEAK = 0.75
# The chat's panel is as opaque as the sidebar's glass (shell.SIDE_ALPHA): Harry chose 0.72 on 2026-12-25, on a
# picture of the real window at 0.87, 0.72 and 0.61. At 0.72 the grey line under an answer is 5.3:1 on the lightest
# place; at 0.61 it is 4.2:1, under what can be read. The shadow is around the panel only, so this is what is seen.
PANEL_ALPHA = 0.72
PANEL_DARKER = 125   # ...and darker than the sidebar's colour, for the words (QColor.darker)
PANEL_RADIUS = 18
PANEL_ROOM = 24      # under this much of the place left on each side, the panel takes the whole width
SHADOW = 34          # how far a big card's shadow reaches
HALO_REACH = 190     # a halo's light, from its heart to nothing
HALO_FLAT = 0.42     # ...flattened: it lies along the box
HALO_LIGHT = (0.47, 0.155)   # its strength at the heart and near half way (Harry, 2026-12-24: 35 % under the first try)
HALO_CELLS = 150     # the small squares dissolving in one halo
HALO_CELL_LIGHT = 0.52
HALO_CELL_CAP = 1.0        # no small square lighter than this (tuned so the words over the box keep 3.5:1 at every window size)
HALO_BREATH = 0.3          # a halo dims by this much of its light, and comes back: it breathes (never above what it was)
HALO_BREATH_SPEED = 0.55   # ...radians a second: one breath in about eleven seconds
HALO_SWAY = 12.0           # ...and its heart slides this far along the box, each way
HALO_SWAY_SPEED = 0.3
HALO_CELL_FADE = 0.8       # a small square of a halo fades by this much, each at its own pace (motion.BACKDROP_TWINKLE)
ASK_LIFT = 22        # the question box sits this much higher over a theme's background: room for the halo under it
_pictures: dict[str, QImage] = {}


def panel_colour() -> QColor:
    """The chat panel's own colour, before it is made glass."""
    return QColor(tokens.BAR).darker(PANEL_DARKER)


def soft_shadow(p: QPainter, rect: QRectF, radius: float, spread: int = SHADOW, drop: float = 12, strength: float = 0.9) -> None:
    """A card's shadow on what is AROUND it: widening rounded shapes, each fainter, thrown a little down. Nothing
    of it under the card itself: a card of glass would be darker than it says."""
    around = QPainterPath()                                # everything but the card: cut once, not at every shape
    around.addRect(rect.adjusted(-2 * spread, -2 * spread, 2 * spread, 2 * spread + drop))
    card = QPainterPath()
    card.addRoundedRect(rect, radius, radius)
    p.save()
    p.setClipPath(around.subtracted(card), Qt.ClipOperation.IntersectClip)
    p.setPen(Qt.PenStyle.NoPen)
    for i in range(spread, 0, -2):
        c = QColor(0, 0, 0)
        c.setAlphaF(strength * (1 - i / spread) ** 2 * 0.22)
        shape = QPainterPath()
        shape.addRoundedRect(rect.adjusted(-i, -i + drop, i, i + drop), radius + i, radius + i)
        p.fillPath(shape, c)
    p.restore()


def scene_picture(name: str) -> QImage | None:
    """The picture of the place called `name`, read once; None when there is none, or the file is missing or
    broken: then the theme falls back to its family's own signature, never to an error."""
    if not name:
        return None
    if name not in _pictures:
        _pictures[name] = QImage(str(SCENES / f"{name}.png"))
        if _pictures[name].isNull():                       # a place as large as a window is a photograph's file
            _pictures[name] = QImage(str(SCENES / f"{name}.jpg"))
    return None if _pictures[name].isNull() else _pictures[name]


def living(name: str) -> bool:
    """Whether the place called `name` is one that moves, and its picture is there."""
    return name in living_place.PLACES and scene_picture(name) is not None


_HALO_CELLS: list | None = None


def _halo_cells() -> list:
    """The small squares of the two halos: (dx, dy from the heart, light, where in its fade, how fast). Made once,
    the same every time: nothing jumps when a halo is drawn again."""
    global _HALO_CELLS
    if _HALO_CELLS is None:
        rnd = random.Random("halo")           # the squares Harry chose (2026-12-24): three numbers a square, as then
        pace = random.Random("halo pace")     # ...and their pace from another source: drawn from the first, it made
        _HALO_CELLS = []                      # 300 other squares, lighter where they pile up (words at 2.7:1)
        for _ in range(2):
            cells = []
            for _ in range(HALO_CELLS):
                dx, dy = rnd.gauss(0, 78), rnd.gauss(0, 30)
                cells.append((dx, dy, max(0.0, 1 - math.hypot(dx / 180, dy / 70)) * rnd.random() * HALO_CELL_LIGHT,
                              pace.random() * 6.283, pace.uniform(*motion.BACKDROP_TWINKLE)))
            _HALO_CELLS.append(cells)
    return _HALO_CELLS


class Backdrop(QWidget):
    """The layer. The frame keeps it under everything and at its own size (client/gui/shell.py)."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.t = 0.0                 # the signature's own clock: it stops when the layer holds still
        self._last = None
        self._calm = QRect()
        self._made_for = None        # (theme, its place, width, height, screen scale): the pieces are made once per size
        self._picture = None         # the layer as drawn at `t`: what is over it repaints often (Ombri's face), it is drawn once a frame
        self._outside_for = self._outside_made = None   # see `_outside`
        self._cells: list = []
        self._lines: list = []
        self._sparks: list = []
        self._flies: list = []
        self._glints: list = []
        self._place = None           # the theme's place at this window's size, or None
        self._living = None          # ...or the place that moves (living_place.Place)
        self._panel = QRectF()       # the chat's panel, in the layer's own coordinates; empty: none
        self._panel_square = False
        self._side = 0               # the sidebar's width when it stands beside the column: its shadow falls on the place
        self._pane = 0               # the side panel's width, on the right: words are read on its glass too
        self._over = None            # what lies over the signature and never moves: the shadows, the panel
        self._ask = None             # the question box (a weak reference): the halos are around it
        self._over_ask = QRectF()    # ...and where it was when `_over` was drawn
        self._top = None             # the question box's shadow, over its halos (they move: drawn every frame)
        self._frames = QTimer(self)
        self._frames.setInterval(motion.BACKDROP_FRAME)
        self._frames.timeout.connect(self._frame)
        self.paused = False
        self._watch = QTimer(self)   # asks now and then whether it may move again
        self._watch.setInterval(motion.FACE_WATCH)
        self._watch.timeout.connect(self._wake)
        themes.bus().changed.connect(self._theme_changed)
        self._theme_changed()

    # ------------------------------------------------------------------ state
    def moving(self) -> bool:
        return self._frames.isActive()

    def set_calm(self, rect: QRect) -> None:
        """The column: the signature thins out towards its middle, where the answers are read."""
        if rect != self._calm:
            self._calm = QRect(rect)
            self._made_for = self._picture = None
            self.update()

    def set_panel(self, rect: QRectF, square: bool = False, side: int = 0, pane: int = 0) -> None:
        """The chat's panel (`rect` may run out of the window at the bottom), whether it is square (the whole
        width), the sidebar's width when it stands beside the column, and the side panel's, on the right."""
        if (rect, square, side, pane) != (self._panel, self._panel_square, self._side, self._pane):
            self._panel, self._panel_square, self._side, self._pane = QRectF(rect), square, side, pane
            self._pace()
            self._over = self._picture = None
            self.update()

    def panel_rect(self) -> QRectF:
        return QRectF(self._panel)

    def follow_ask(self, box: QWidget) -> None:
        """The question box (it has `panel_rect()`): the halos and its shadow go where it is, and leave when it is hidden."""
        import weakref
        if self._ask is None or self._ask() is not box:
            self._ask = weakref.ref(box)
            box.installEventFilter(self)
        self.refresh()

    def refresh(self) -> None:
        """The question box may have moved, come or gone: what lies over the signature is drawn again, but only
        then. This is asked at every layout pass, and most of them move nothing. (A window being resized does
        draw it again at every step: the panel itself changes.)"""
        if self.isVisible() and self.ask_rect() != self._over_ask:
            self._over = self._picture = None
            self.update()

    def ask_rect(self) -> QRectF:
        """Where the question box is, in the layer's own coordinates; empty when it is not on the screen."""
        import shiboken6
        box = self._ask() if self._ask is not None else None
        if box is None or not shiboken6.isValid(box) or not box.isVisible() or box.window() is not self.window():
            return QRectF()
        return box.panel_rect().translated(QPointF(box.mapTo(self.parentWidget(), QPoint(0, 0))) - QPointF(self.pos()))

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt's name
        if event.type() in (QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.Hide):
            QTimer.singleShot(0, self.refresh)             # after the layout has settled
        return False

    def _halos(self, p: QPainter, box: QRectF, t: float | None) -> None:
        """The two lights of the question box, alive (Harry, 2026-12-25): each breathes (it only dims), sways a little
        along the box, and its small squares light and fade one by one. The squares sit on the 6 px grid and never
        pile up on one grid square, so the words over the box keep 3.5:1 wherever the box falls on that grid. `t` is the layer's clock: standing still, it is the same picture again. None
        (animations off): the halos as they were before they moved, at their full light."""
        hearts = ((QColor(tokens.ACCENT), box.left() + box.width() * 0.16, box.top() + 6, 0.0),
                  (QColor(tokens.WALL), box.right() - box.width() * 0.10, box.bottom() - 4, 2.4))
        hidden = self._under_ask()
        p.setPen(Qt.PenStyle.NoPen)
        for (colour, cx, cy, phase), cells in zip(hearts, _halo_cells()):
            breath = 1.0 if t is None else 1.0 - HALO_BREATH * (0.5 - 0.5 * math.sin(phase + t * HALO_BREATH_SPEED))
            cx += 0.0 if t is None else HALO_SWAY * math.sin(phase * 1.7 + t * HALO_SWAY_SPEED)
            light = QRadialGradient(QPointF(cx, cy), HALO_REACH)
            for at, alpha in ((0.0, HALO_LIGHT[0]), (0.45, HALO_LIGHT[1]), (1.0, 0.0)):
                c = QColor(colour)
                c.setAlphaF(alpha * breath)
                light.setColorAt(at, c)
            p.save()
            p.translate(cx, cy)
            p.scale(1.0, HALO_FLAT)
            p.translate(-cx, -cy)
            p.fillRect(QRectF(cx - HALO_REACH, cy - HALO_REACH, 2 * HALO_REACH, 2 * HALO_REACH), light)
            p.restore()
            lit = QColor(colour).lighter(125)
            on: dict = {}       # one light a grid square, the strongest: squares that fall on the same one do not pile up
            for dx, dy, alpha, at, speed in cells:   # (piled, they made a square light enough to bring the words to 2.6:1)
                x, y = int((cx + dx) // SCENE_CELL) * SCENE_CELL, int((cy + dy) // SCENE_CELL) * SCENE_CELL
                a = alpha if t is None else alpha * (1.0 - HALO_CELL_FADE * (0.5 - 0.5 * math.sin(at + t * speed)))
                on[(x, y)] = max(on.get((x, y), 0.0), min(a, HALO_CELL_CAP))
            for (x, y), a in on.items():
                if hidden.contains(QRectF(x, y, SCENE_CELL, SCENE_CELL)):
                    continue
                lit.setAlphaF(a)
                p.fillRect(QRectF(x + 0.5, y + 0.5, SCENE_CELL - 1, SCENE_CELL - 1), lit)

    def _theme_changed(self) -> None:
        on = themes.current().family != "plain"
        self._made_for = self._picture = self._over = None
        self._pace()
        self.setVisible(on)
        if not on:
            self._frames.stop()
            self._watch.stop()
        else:
            self.lower()
            self._wake()
            self.update()

    def _pace(self) -> None:
        """How often a picture is drawn. A place that moves keeps its own pace, on a timer that holds it: Qt's usual
        one gave 7.6 pictures a second where 12 were asked (Windows, 2026-12-26). When the chat's panel takes the
        column's whole width (square: shell.panel_for), the place is seen only behind the top bar and the sidebar's
        glass: then the slow pace of every theme. The sidebar may be open: the panel starts after it, not at 0."""
        covered = not self._panel.isEmpty() and self._panel_square
        fast = living(themes.current().scene) and not covered
        every, kind = (motion.PLACE_FRAME, Qt.TimerType.PreciseTimer) if fast else (motion.BACKDROP_FRAME, Qt.TimerType.CoarseTimer)
        if (self._frames.interval(), self._frames.timerType()) != (every, kind):
            self._frames.setTimerType(kind)
            self._frames.setInterval(every)

    def set_paused(self, on: bool) -> None:
        """The settings are open over the window: the background stands still (it is dimmed and nobody looks at
        it), and moves again when they close. A theme picked meanwhile is still drawn."""
        if bool(on) != self.paused:
            self.paused = bool(on)
            self._wake()

    def _wake(self) -> None:
        if not self.isVisible() or self.paused or motion.quiet(self):
            self._frames.stop()
            self._last = None
        elif not self._frames.isActive():
            self._last = time.monotonic()
            self._frames.start()
        if self.isVisible() and motion.enabled() and not self._watch.isActive():
            self._watch.start()

    def _frame(self) -> None:
        if self.paused or motion.quiet(self):
            self._wake()
            return
        now = time.monotonic()
        self.t += now - (self._last or now)
        self._last = now
        self._picture = None
        self.update()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt's name
        super().showEvent(event)
        self._wake()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt's name
        self._frames.stop()
        self._watch.stop()
        super().hideEvent(event)

    # ------------------------------------------------------------------ the pieces
    def _weight(self, x: float) -> float:
        """How much of the signature is drawn at `x`: all of it beside the column, CALM in its middle."""
        c = self._calm
        if c.width() <= 0 or x < c.left() or x > c.right():
            return 1.0
        k = abs(x - c.center().x()) / (c.width() / 2)          # 0 in the middle, 1 at the column's edge
        return CALM + (1.0 - CALM) * max(0.0, (k - 0.78) / 0.22) ** 2

    def _make(self) -> None:
        theme, w, h = themes.current(), self.width(), self.height()
        family = theme.family
        ratio = self.devicePixelRatioF()
        if self._made_for == (theme.key, theme.scene, w, h, ratio):
            return
        self._made_for = (theme.key, theme.scene, w, h, ratio)
        rnd = random.Random(f"{family}:{w}:{h}")   # the same window, the same picture
        self._cells, self._lines, self._sparks, self._flies, self._glints, self._place, self._living = [], [], [], [], [], None, None
        self._over = None                              # the panel shows the place behind it
        picture = scene_picture(theme.scene)
        if living(theme.scene) and w > 0 and h > 0:
            self._living = living_place.Place(theme.scene, picture, scene_picture(f"{theme.scene}_moves"), w, h, ratio)
        elif picture is not None and w > 0 and h > 0:
            cell = max(SCENE_CELL, math.ceil(w / picture.width()), math.ceil(h / picture.height()))
            part = picture.copy(0, 0, math.ceil(w / cell), math.ceil(h / cell))
            self._place = QPixmap.fromImage(part.scaled(part.width() * cell, part.height() * cell,
                                                        Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation))
            if SCENE_BLUR > 0:   # made once, as the place is: shrunk then stretched, both smoothly
                soft = self._place.scaled(max(1, round(self._place.width() / SCENE_BLUR)), max(1, round(self._place.height() / SCENE_BLUR)),
                                          Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
                self._place = soft.scaled(self._place.size(), Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            for _ in range(int(w * h / FLY_AREA)):
                x, y = rnd.randrange(0, max(1, w // cell)) * cell, rnd.randrange(0, max(1, h // cell)) * cell
                self._flies.append((x, y, cell, 0.5 + 0.5 * rnd.random(), rnd.random() * 6.283, rnd.uniform(*motion.BACKDROP_TWINKLE)))
            for _ in range(int(w * h / GLINT_AREA)):
                cx, cy = rnd.randrange(0, part.width()), rnd.randrange(0, part.height())
                self._glints.append((cx * cell, cy * cell, cell, part.pixelColor(cx, cy).lighter(GLINT_LIGHT),
                                     rnd.random() * 6.283, rnd.uniform(*motion.BACKDROP_TWINKLE)))
        elif family == "pixels":
            for _ in range(int(w * h / 2600)):
                x, y = rnd.randrange(0, max(1, w // CELL)) * CELL, rnd.randrange(0, max(1, h // CELL)) * CELL
                if rnd.random() > self._weight(x + CELL / 2):
                    continue
                size = CELL * (2 if rnd.random() < 0.12 else 1)
                bright = rnd.random() < 0.22
                self._cells.append((x, y, size, 0.62 + 0.3 * rnd.random() if bright else 0.07 + 0.2 * rnd.random(),
                                    rnd.random() * 6.283, rnd.uniform(*motion.BACKDROP_TWINKLE), rnd.random() < 0.18))
        elif family == "light":
            for i in range(max(4, h // 110)):
                y0 = (i + rnd.random() * 0.6) * h / max(4, h // 110) + 60
                self._lines.append((y0, 0.35 + 0.5 * rnd.random(), rnd.random(), rnd.uniform(*motion.BACKDROP_GLEAM), rnd.random() < 0.3))
            for _ in range(int(w * h / 15000)):
                x, y = rnd.random() * w, rnd.random() * h
                if rnd.random() > self._weight(x):
                    continue
                self._sparks.append((x, y, 4.0 + 6.0 * rnd.random(), rnd.random() * 6.283, rnd.uniform(*motion.BACKDROP_TWINKLE), rnd.random() < 0.25))

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt's name
        ratio = self.devicePixelRatioF()
        if self._over is not None and self._over.devicePixelRatio() != ratio:
            self._over = self._picture = None              # the window went to a screen of another scale
        if self._picture is None or self._picture.size() != self.size() * ratio:
            self._picture = QPixmap(self.size() * ratio)
            self._picture.setDevicePixelRatio(ratio)
            self._draw(QPainter(self._picture))
        QPainter(self).drawPixmap(event.rect().topLeft(), self._picture,
                                  QRectF(event.rect().x() * ratio, event.rect().y() * ratio, event.rect().width() * ratio, event.rect().height() * ratio).toRect())

    def _draw_over(self) -> QPixmap:
        """The shadows and the panel, drawn once for a window's size and a theme: every frame only lays it down."""
        ratio = self.devicePixelRatioF()
        over = QPixmap(self.size() * ratio)
        over.setDevicePixelRatio(ratio)
        over.fill(Qt.GlobalColor.transparent)
        p = QPainter(over)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._living is not None:                       # a sharp place is darker under the two glasses with words on them
            self._living.shade(p)                          # ...and, a light one, under the top bar's buttons
            for strip in (QRectF(0, 0, self._side, self.height()), QRectF(self.width() - self._pane, 0, self._pane, self.height())):
                p.fillRect(strip, QColor(0, 0, 0, round(255 * living_place.SIDE_DIM)))
        if self._side > 0:                                 # the sidebar is a card too
            edge = QLinearGradient(QPointF(self._side, 0), QPointF(self._side + 28, 0))
            edge.setColorAt(0.0, QColor(0, 0, 0, 120))
            edge.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.fillRect(QRectF(self._side, 0, 28, self.height()), edge)
        self._top, self._over_ask = None, QRectF()        # no panel: no halo and no shadow of the box either
        if not self._panel.isEmpty():
            radius = 0.0 if self._panel_square else float(PANEL_RADIUS)
            if not self._panel_square:
                soft_shadow(p, self._panel, radius)
            fill = panel_colour()
            fill.setAlphaF(PANEL_ALPHA)
            shape = QPainterPath()
            shape.addRoundedRect(self._panel, radius, radius)
            if self._living is not None:                   # a place that moves is frosted and still under the glass
                p.save()
                p.setClipPath(shape)
                p.drawPixmap(0, 0, self._living.frosted)
                p.restore()
            p.fillPath(shape, fill)
            p.setPen(QPen(QColor(255, 255, 255, tokens.HAIR_ALPHA), 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            if self._panel_square:
                p.drawLine(self._panel.topLeft() + QPointF(0, 0.5), self._panel.topRight() + QPointF(0, 0.5))
            else:
                p.drawRoundedRect(self._panel.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
            box = self._over_ask = self.ask_rect()
            self._top = None
            if not box.isEmpty():                          # the box's shadow lies over its halos, which move: a layer of its own
                self._top = QPixmap(over.size())
                self._top.setDevicePixelRatio(ratio)
                self._top.fill(Qt.GlobalColor.transparent)
                top = QPainter(self._top)
                top.setRenderHint(QPainter.RenderHint.Antialiasing)
                top.setClipPath(shape)
                soft_shadow(top, box, 14.0, spread=30, strength=0.7)
                top.end()
        p.end()
        return over

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt's name
        self._picture = self._over = None
        super().resizeEvent(event)
        self._pace()

    def _under_ask(self) -> QRectF:
        """What the question box hides for good: it is opaque (chat_view.paint_panel), so nothing needs lighting
        there. 12 px in from its edges: its corners are round, and pressed it shrinks a little."""
        box = self._over_ask
        return box.adjusted(12, 12, -12, -12) if box.width() > 24 and box.height() > 24 else QRectF()

    def _outside(self) -> tuple[list, list]:
        """The pixels of the place and the fireflies that are not behind the words: nothing moves or twinkles
        there. Sorted out once for a size and a panel, not at every frame."""
        key = (self._made_for, self._panel.getRect())
        if self._outside_for != key:
            quiet = self._panel.adjusted(-FLY_GLOW, -FLY_GLOW, FLY_GLOW, FLY_GLOW)
            self._outside_for = key
            self._outside_made = (
                [g for g in self._glints if not self._panel.contains(QPointF(g[0] + g[2] / 2, g[1] + g[2] / 2))],
                [f for f in self._flies if not quiet.contains(QPointF(f[0] + f[2] / 2, f[1] + f[2] / 2))])
        return self._outside_made

    def _draw(self, p: QPainter) -> None:
        p.fillRect(self.rect(), QColor(tokens.BASE))
        self._make()
        accent, wall = QColor(tokens.ACCENT), QColor(tokens.WALL)
        t = self.t
        if self._living is not None:
            p.drawPixmap(0, 0, self._living.still)
            self._living.draw(p, t, self._panel)
        if self._place is not None:
            p.drawPixmap(0, 0, self._place)
            p.setPen(Qt.PenStyle.NoPen)
            glints, flies = self._outside()
            for x, y, cell, lit, phase, speed in glints:           # pixels of the place lighting and fading, slowly
                k = max(0.0, math.sin(phase + t * speed)) ** 2     # dark half of the time: it lights, fades, rests
                if k > 0.02:
                    c = QColor(lit)
                    c.setAlphaF(GLINT_PEAK * k)
                    p.fillRect(QRectF(x, y, cell, cell), c)
            fly_light, fly_body = FLIES.get(themes.current().scene, (FLY_LIGHT, FLY_BODY))
            for x, y, cell, peak, phase, speed in flies:           # the place's fireflies: what twinkles
                k = peak * (0.55 + 0.45 * math.sin(phase + t * speed))
                mid = QPointF(x + cell / 2, y + cell / 2)
                light = QRadialGradient(mid, FLY_GLOW)
                c = QColor(fly_light)
                c.setAlphaF(0.30 * k)
                light.setColorAt(0.0, c)
                c = QColor(fly_light)
                c.setAlphaF(0.0)
                light.setColorAt(1.0, c)
                p.fillRect(QRectF(mid.x() - FLY_GLOW, mid.y() - FLY_GLOW, 2 * FLY_GLOW, 2 * FLY_GLOW), light)
                c = QColor(fly_body)
                c.setAlphaF(min(1.0, 0.25 + 0.75 * k))
                p.fillRect(QRectF(x, y, cell, cell), c)
        if self._cells:
            p.setPen(Qt.PenStyle.NoPen)
            for x, y, size, peak, phase, speed, is_wall in self._cells:
                c = QColor(wall if is_wall else accent)
                c.setAlphaF(peak * (0.55 + 0.45 * math.sin(phase + t * speed)))
                p.fillRect(QRectF(x + 1, y + 1, size - 2, size - 2), c)
        if self._lines or self._sparks:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            w = self.width()
            for y0, peak, start, speed, is_wall in self._lines:
                base = QColor(wall if is_wall else accent)
                a, b = QPointF(0, y0), QPointF(w, y0 + LINE_SLOPE * w)
                g = QLinearGradient(a, b)                      # the line fades where the words are
                for k in range(0, 21):
                    c = QColor(base)
                    c.setAlphaF(0.42 * peak * self._weight(w * k / 20))
                    g.setColorAt(k / 20, c)
                p.setPen(QPen(g, 1.0))
                p.drawLine(a, b)
                at = (start + t * speed) % 1.3 - 0.15          # the gleam runs along it, then waits out of sight
                gx = w * at
                gleam = QColor(base)
                gleam.setAlphaF(min(1.0, 0.95 * peak + 0.2) * self._weight(gx))
                clear = QColor(base)
                clear.setAlphaF(0.0)
                gg = QLinearGradient(QPointF(gx - 70, 0), QPointF(gx + 70, 0))
                gg.setColorAt(0.0, clear)
                gg.setColorAt(0.5, gleam)
                gg.setColorAt(1.0, clear)
                p.setPen(QPen(gg, 2.0))
                p.drawLine(QPointF(gx - 70, y0 + LINE_SLOPE * (gx - 70)), QPointF(gx + 70, y0 + LINE_SLOPE * (gx + 70)))
            p.setPen(Qt.PenStyle.NoPen)
            for x, y, r, phase, speed, is_wall in self._sparks:
                c = QColor(wall if is_wall else accent)
                k = 0.5 + 0.5 * math.sin(phase + t * speed)
                c.setAlphaF(0.15 + 0.8 * k)
                r = r * (0.7 + 0.3 * k)
                spark = QPainterPath(QPointF(x, y - r))        # a four-point spark: thin, sharp
                for dx, dy in ((0.22, -0.22), (1, 0), (0.22, 0.22), (0, 1), (-0.22, 0.22), (-1, 0), (-0.22, -0.22)):
                    spark.lineTo(x + dx * r, y + dy * r)
                spark.closeSubpath()
                p.fillPath(spark, c)
        if self._over is None:
            self._over = self._draw_over()
        p.drawPixmap(0, 0, self._over)
        if self._top is not None and not self._over_ask.isEmpty():
            p.save()
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            shape = QPainterPath()
            radius = 0.0 if self._panel_square else float(PANEL_RADIUS)
            shape.addRoundedRect(self._panel, radius, radius)
            p.setClipPath(shape)                           # the halos stay on the panel
            self._halos(p, self._over_ask, self.t if motion.enabled() else None)
            p.restore()
            p.drawPixmap(0, 0, self._top)
        p.end()
