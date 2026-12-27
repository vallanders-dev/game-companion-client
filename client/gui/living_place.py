"""A place that moves (Harry, 2026-12-26): the "Néon" theme's boulevard, and the "Pixels" theme's canyon.

The place is one still picture, made for Ombri by an image model from Harry's words (a coastal boulevard at dusk:
palms, a wet road, signs of light that are bars and rings, never a word, a mark or a logo; nothing of it is a
game's art). What moves is drawn over it here, slowly, the way Harry approved it on a page he could play with
(2026-12-26: "leaves gently following the breeze, street lights and traffic lights with a soft glow, twinkling
police lights", at half of the second try):

- the palms: each crown is one soft-edged piece of the picture that turns a little about its heart, with gusts
  that cross the street. Only the dark of a crown moves: the lights behind it (signs, windows, lamps) stay where
  they are (Harry: "the neon light of the building also starts to move"), which `<name>_moves.png` says, pixel by
  pixel (tools/make_living_place.py);
- the lamps, the traffic light, the car's rear lights and the signs: a light added over each, that breathes;
- the patrol car far on the road: blue, then red, with a twinkle;
- the wet road: the lights' reflections come and go.

The canyon (Harry, 2026-12-26, from a picture he brought: "something close to this, not this picture", for the
theme Minecraft brings; "glows, a semblance of the waters and of the waterfall moving, fireflies") is a canyon of
large blocks at the end of the day, a waterfall on its right, still water below, lanterns in the rock. It is made
the same way (an image model, Harry's words, his choice of four, then the waterfall moved to the right edge so
that the chat's panel does not cover it; a canyon of blocks, not a game's blocks or textures). What moves:

- the water: each thin row of it slides a little from side to side, more the nearer it is;
- the waterfall: dashes of light and of shade run down it, only where the picture has the white of falling
  water (`<name>_moves.png` again), and its mist breathes;
- the lanterns and their light on the water: they breathe, like the boulevard's lamps;
- fireflies near the bushes: they wander and light now and then.

Every number of a place is in the picture's own pixels (`Living.size`): the same place fills a window of any
size (it covers it, centred, and keeps its proportions). How fast things go is in client/gui/motion.py.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPixmap, QRadialGradient, QTransform

from client.gui import motion

STILL_FROM, STILL_AT = 120, 170   # a pixel this light (its strongest channel) starts to hold still, and here it does
FROST = 14           # under the chat's panel the place is this soft (it is shrunk by this, then stretched): frosted glass
FROST_DIM = 0.45     # ...and this much darker: the words are read there (eval/themes_harness.py measures them)
SIDE_DIM = 0.36      # under the sidebar and the side panel it stays sharp, this much darker: their grey lines keep 4.5:1 on its lightest pixel (a sign, a sky, a waterfall)
GLOW = ((0.0, 1.0), (0.35, 0.4), (1.0, 0.0))   # a light, from its heart to nothing


@dataclass(frozen=True)
class Living:
    size: tuple        # the picture's size: every number below is in its pixels
    palms: tuple = ()  # (x, y, w, h of the piece that moves, the heart it turns about x, y, how far its tips go, phase, pace)
    lights: tuple = () # (x, y, reach, colour, strength, phase, pace)
    patrol: tuple | None = None   # ((x, y) of the blue light, (x, y) of the red one, reach, how far their light falls around, strength of that)
    road: tuple = ()   # reflections: (x, top, bottom, half width, colour, strength, phase); phase 0 follows the patrol's blue
    water: tuple | None = None    # (the row where the water starts, how far a row slides there, how much farther at the picture's foot, the height of a row)
    falls: tuple = ()  # waterfalls: (x, y, w, h)
    flies: tuple = ()  # fireflies: (x, y it stays about, how far it wanders x, y, phase, pace, its light's phase, its light's pace)
    shade: float = 0.0 # how dark the window's top is made over a light picture (the top bar's buttons are grey lines on it); it fades out below
    hold: float = 0.5  # a window less wide than the picture shows its middle (0.5), or more of its right (towards 1.0)


def _dice(seed: int):
    """The same numbers at every start (and the ones of the page Harry approved)."""
    def roll() -> float:
        nonlocal seed
        seed = seed * 16807 % 2147483647
        return seed / 2147483647
    return roll


def _fireflies(homes: tuple, each: int = 3, seed: int = 7) -> tuple:
    roll = _dice(seed)
    return tuple((x + (roll() - 0.5) * rx, y + (roll() - 0.5) * ry, 14 + roll() * 26, 10 + roll() * 18, roll() * 6.28, 0.25 + roll() * 0.35,
                  roll() * 6.28, 0.5 + roll() * 0.9) for x, y, rx, ry in homes for _ in range(each))


LAMP, RED, PINK, CYAN, BLUE = "#FFB054", "#FF2834", "#FF3CAA", "#3CDCEB", "#4678FF"
LANTERN, MIST, FLY, FLY_HEART = "#FFAA46", "#EBF5FF", "#C8FF78", "#F0FFBE"
DASHES, DASH_LIGHT, DASH_SHADE = 520, (255, 255, 255, 0.75), (70, 95, 125, 0.5)   # a waterfall's dashes: how many, the light ones, the ones of shade
FALL_SHOWS = 0.6     # how much of the dashes shows over the still waterfall
FALL_FAINTER = 0.65  # the dashes run in two sheets: the second is this much fainter (and slower: motion.PLACE_FALL_BEHIND)
FLY_REACH = 13       # a firefly's light, in the picture's pixels
SHADE_WHOLE, SHADE_REACH = 44, 96   # the top's shade is whole down to here (the top bar's height, shell.TOP_H: the harness measures the buttons on it), and gone here
PANEL_ROUND = 24     # the chat's panel has round corners (backdrop.PANEL_RADIUS, 18, which imports this file): a row of water this near its top or foot is drawn whole
PLACES = {
    "neon_boulevard": Living(
        size=(1280, 720),
        palms=((150, 0, 225, 190, 110, 45, 4.0, 0.0, 0.75), (0, 0, 150, 78, 110, 45, 3.0, 0.5, 0.75),
               (195, 175, 135, 125, 258, 235, 2.5, 1.3, 0.9), (0, 262, 175, 125, 95, 320, 2.7, 2.1, 0.82),
               (245, 322, 115, 95, 300, 365, 1.9, 3.0, 1.0), (352, 288, 128, 112, 420, 335, 2.1, 0.6, 0.95),
               (440, 380, 110, 80, 500, 415, 1.2, 1.9, 1.1),
               (935, 0, 345, 240, 1185, 45, 4.2, 2.6, 0.7), (1015, 200, 205, 170, 1118, 285, 2.9, 4.0, 0.86),
               (852, 354, 86, 50, 893, 385, 1.4, 0.9, 1.05), (818, 390, 70, 42, 855, 415, 1.0, 2.4, 1.1),
               (1235, 180, 45, 130, 1280, 240, 1.9, 1.1, 0.8)),
        lights=((374, 404, 46, LAMP, 0.34, 0.0, 0.9), (442, 436, 30, LAMP, 0.30, 1.7, 1.1), (480, 450, 22, LAMP, 0.28, 3.1, 1.0),
                (1014, 374, 52, LAMP, 0.36, 0.8, 0.85), (904, 415, 34, LAMP, 0.32, 2.2, 1.05), (834, 443, 26, LAMP, 0.30, 4.0, 0.95),
                (799, 460, 18, LAMP, 0.26, 5.1, 1.15), (767, 466, 15, LAMP, 0.24, 0.4, 1.2),
                (962, 314, 34, RED, 0.42, 1.0, 0.6), (1057, 553, 40, RED, 0.30, 0.0, 0.5), (1149, 553, 40, RED, 0.30, 0.9, 0.5),
                (150, 190, 70, PINK, 0.16, 2.0, 0.4), (187, 228, 42, PINK, 0.20, 3.3, 0.55), (330, 280, 60, CYAN, 0.14, 1.1, 0.45)),
        patrol=((677, 487), (695, 489), 34, 110, 0.1),
        road=((687, 505, 650, 16, "#7896FF", 0.20, 0), (150, 560, 715, 46, PINK, 0.16, 1), (330, 585, 690, 30, CYAN, 0.14, 2),
              (374, 540, 650, 14, LAMP, 0.14, 3), (1047, 612, 715, 28, RED, 0.18, 4), (1163, 630, 715, 26, RED, 0.16, 5),
              (904, 470, 560, 10, LAMP, 0.12, 6), (1014, 500, 600, 12, LAMP, 0.12, 7)),
    ),
    "pixels_canyon": Living(
        size=(1280, 720),
        lights=((84, 121, 65, LANTERN, 0.47, 0.0, 0.9), (199, 245, 48, LANTERN, 0.36, 1.7, 1.1), (82, 302, 68, LANTERN, 0.50, 3.1, 0.8),
                (335, 333, 51, LANTERN, 0.41, 0.8, 1.0), (218, 436, 57, LANTERN, 0.36, 2.2, 0.95), (297, 462, 37, LANTERN, 0.30, 4.0, 1.15),
                (59, 671, 85, LANTERN, 0.28, 0.0, 0.9), (185, 702, 65, LANTERN, 0.25, 1.7, 1.1), (324, 617, 57, LANTERN, 0.22, 0.8, 1.0),   # their light on the water
                (213, 552, 48, LANTERN, 0.19, 2.2, 0.95), (71, 650, 57, LANTERN, 0.19, 3.1, 0.8), (293, 524, 42, LANTERN, 0.17, 4.0, 1.15),
                (1215, 462, 134, MIST, 0.22, 0.0, 0.56), (1225, 500, 99, MIST, 0.14, 1.0, 0.88)),                                           # the waterfall's mist
        water=(480, 0.6, 3.2, 2),
        shade=0.72,          # its sky and its sunlit rock are light where the window's buttons are
        hold=1.0,            # the waterfall is at its right edge: a narrower window keeps it whole
        falls=((1140, 40, 140, 446),),
        flies=_fireflies(((60, 170, 70, 70), (130, 300, 70, 50), (240, 330, 70, 50), (300, 380, 50, 40), (90, 420, 80, 40), (480, 220, 50, 40),
                          (640, 330, 50, 50), (1120, 300, 50, 60), (1110, 420, 60, 50), (1130, 150, 40, 50), (900, 60, 90, 40), (840, 440, 60, 30))),
    ),
}
_pieces: dict[str, list] = {}
_falls: dict[str, list] = {}


def falls(name: str, moves: QImage | None) -> list:
    """The waterfalls of `name`, made once: for each, where its water is (the white of it in the picture, as
    `moves` says) and the dashes that run down it. No `moves` picture: no waterfall runs."""
    if name not in _falls:
        made = []
        if moves is not None and (moves.width(), moves.height()) == tuple(PLACES[name].size):
            grey = moves.convertToFormat(QImage.Format.Format_Grayscale8)
            for k, (x, y, w, h) in enumerate(PLACES[name].falls):
                where = QImage(w, h, QImage.Format.Format_ARGB32)
                where.fill(Qt.GlobalColor.white)
                where.setAlphaChannel(grey.copy(x, y, w, h))
                dashes = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
                dashes.fill(Qt.GlobalColor.transparent)
                q, roll = QPainter(dashes), _dice(11 + k)
                for _ in range(DASHES):
                    dx, dy, long, wide, light = roll() * w, roll() * h, 14 + roll() * 46, 1.5 + roll() * 3, roll() < 0.55
                    r, g, b, a = DASH_LIGHT if light else DASH_SHADE
                    for top in (dy, dy - h):                     # a dash that runs out at the foot comes back at the head
                        dash = QLinearGradient(QPointF(0, top), QPointF(0, top + long))
                        dash.setColorAt(0.0, QColor(r, g, b, 0))
                        dash.setColorAt(0.5, QColor(r, g, b, round(255 * a)))
                        dash.setColorAt(1.0, QColor(r, g, b, 0))
                        q.fillRect(QRectF(dx, top, wide, long), dash)
                q.end()
                made.append((where.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied), dashes, QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)))
        _falls[name] = made
    return _falls[name]


def pieces(name: str, picture: QImage, moves: QImage | None) -> list:
    """The crowns of `name` as pictures of their own, made once: the part of the place that may move, fading to
    nothing at its edges. No `moves` picture (the file is missing): no crown moves, the rest of the place does."""
    if name not in _pieces:
        made = []
        if moves is not None and moves.size() == picture.size():
            free = picture.convertToFormat(QImage.Format.Format_ARGB32)
            free.setAlphaChannel(moves.convertToFormat(QImage.Format.Format_Grayscale8))   # grey is how freely it moves (as Alpha8, Qt reads it all free)
            for x, y, w, h, *_ in PLACES[name].palms:
                piece = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
                piece.fill(Qt.GlobalColor.transparent)
                q = QPainter(piece)
                q.drawImage(0, 0, free, x, y, w, h)
                q.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
                q.translate(w / 2, h / 2)
                q.scale(w / 2, h / 2)
                edge = QRadialGradient(QPointF(0, 0), 1.0)
                edge.setColorAt(0.0, QColor(0, 0, 0, 255))
                edge.setColorAt(0.55, QColor(0, 0, 0, 255))
                edge.setColorAt(1.0, QColor(0, 0, 0, 0))
                q.fillRect(QRectF(-1, -1, 2, 2), edge)
                q.end()
                made.append(QPixmap.fromImage(piece))
        _pieces[name] = made
    return _pieces[name]


class Place:
    """`name` at a window's size: the still picture, its frosted twin for under the chat's panel, and what moves."""

    def __init__(self, name: str, picture: QImage, moves: QImage | None, w: int, h: int, ratio: float) -> None:
        self.data = PLACES[name]
        sw, sh = self.data.size
        self.scale = max(w / sw, h / sh)                      # screen pixels a pixel of the picture
        self.left, self.top = (sw - w / self.scale) * self.data.hold, (sh - h / self.scale) / 2   # the part of it the window shows starts here
        self.still = QPixmap(QSize(w, h) * ratio)             # the layer's own size in screen pixels (Qt rounds a half up, Python does not)
        self.still.fill(Qt.GlobalColor.black)
        p = QPainter(self.still)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.scale(ratio, ratio)
        p.setTransform(self.to_window(), True)
        p.drawImage(QRectF(0, 0, sw, sh), picture)
        p.end()
        self.still.setDevicePixelRatio(ratio)
        small = self.still.toImage().scaled(max(1, round(w / FROST)), max(1, round(h / FROST)),
                                            Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        self.frosted = QPixmap.fromImage(small.scaled(self.still.size(), Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation))
        p = QPainter(self.frosted)
        p.fillRect(self.frosted.rect(), QColor(0, 0, 0, round(255 * FROST_DIM)))
        p.end()
        self.frosted.setDevicePixelRatio(ratio)
        self.pieces = pieces(name, picture, moves)
        self.falls = falls(name, moves)
        self.ratio = ratio
        self.window = QRectF(0, 0, w, h)

    def shade(self, p: QPainter) -> None:
        """The top's shade, over the place and all that moves in it (a waterfall's white can be under a button)."""
        if self.data.shade <= 0:
            return
        dusk = QLinearGradient(QPointF(0, 0), QPointF(0, SHADE_REACH))
        for at, share in ((0.0, 1.0), (SHADE_WHOLE / SHADE_REACH, 1.0), (1.0, 0.0)):
            dusk.setColorAt(at, QColor(0, 0, 0, round(255 * self.data.shade * share)))
        p.fillRect(QRectF(0, 0, self.window.width(), SHADE_REACH), dusk)

    def to_window(self) -> QTransform:
        """From the picture's pixels to the window's."""
        return QTransform.fromScale(self.scale, self.scale).translate(-self.left, -self.top)

    def at(self, x: float, y: float) -> QPointF:
        return self.to_window().map(QPointF(x, y))

    def _glow(self, p: QPainter, x: float, y: float, reach: float, colour: str, alpha: float) -> None:
        if alpha <= 0.004:
            return
        light = QRadialGradient(QPointF(x, y), reach)
        for at, share in GLOW:
            c = QColor(colour)
            c.setAlphaF(min(1.0, alpha) * share)
            light.setColorAt(at, c)
        p.fillRect(QRectF(x - reach, y - reach, 2 * reach, 2 * reach), light)

    def draw(self, p: QPainter, t: float, hidden: QRectF) -> None:
        """What moves, at `t` seconds of the place's own clock, over the still picture already drawn. `hidden`:
        the chat's panel, in the window's pixels: what lies wholly under it is not drawn (the frosted twin covers it)."""
        d, to_window = self.data, self.to_window()
        p.save()
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.setPen(Qt.PenStyle.NoPen)
        if d.water:
            self._water(p, t, hidden)
        p.setTransform(to_window, True)
        seen = lambda r: (w := to_window.mapRect(r)).intersects(self.window) and not hidden.contains(w)  # noqa: E731
        for (x, y, w, h), (where, dashes, sheet) in zip(d.falls, self.falls):
            if not seen(QRectF(x, y, w, h)):
                continue
            sheet.fill(Qt.GlobalColor.transparent)
            q = QPainter(sheet)
            for pace, shows in ((1.0, 1.0), (motion.PLACE_FALL_BEHIND, FALL_FAINTER)):
                down = (t * motion.PLACE_FALL * pace) % h
                q.setOpacity(shows)
                q.drawImage(QPointF(0, down), dashes)
                q.drawImage(QPointF(0, down - h), dashes)
            q.setOpacity(1.0)
            q.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)   # only where the water is
            q.drawImage(0, 0, where)
            q.end()
            p.setOpacity(FALL_SHOWS)
            p.drawImage(QPointF(x, y), sheet)
            p.setOpacity(1.0)
        for (x, y, w, h, px, py, far, phase, pace), piece in zip(d.palms, self.pieces):
            if not seen(QRectF(x - far, y - far, w + 2 * far, h + 2 * far)):
                continue
            gust = 0.55 + 0.45 * math.sin(t * motion.PLACE_GUST - x * 0.004)       # a gust crosses the street
            sway = ((math.sin(t * pace * motion.PLACE_SWAY + phase) + 0.35 * math.sin(t * pace * motion.PLACE_SWAY * 2.3 + phase * 1.7))
                    * (0.6 + 0.8 * gust) + 0.5 * gust)
            reach = max(abs(x - px), abs(x + w - px), abs(y - py), abs(y + h - py))
            turn = far * sway / reach                              # radians: the tips go `far` pixels
            p.save()
            p.translate(px, py)
            p.rotate(math.degrees(turn))
            p.shear(0.5 * turn * math.sin(t * pace * motion.PLACE_SWAY * 0.8 + phase), 0.0)
            p.drawPixmap(QPointF(x - px, y - py), piece)
            p.restore()
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)       # light adds to light
        beat = t * motion.PLACE_PATROL
        blue, red = max(0.0, math.sin(beat)) ** 2, max(0.0, math.sin(beat + math.pi)) ** 2
        for x, top, bottom, half, colour, strength, phase in d.road:
            if not seen(QRectF(x - half - 3, top, 2 * half + 6, bottom - top)):
                continue
            k = 0.55 + 0.45 * math.sin(t * motion.PLACE_ROAD + phase) * math.sin(t * motion.PLACE_ROAD * 0.41 + phase * 2)
            if phase == 0:
                k = 0.3 + 0.7 * blue
            wet = QLinearGradient(QPointF(0, top), QPointF(0, bottom))
            for at, share in ((0.0, 0.0), (0.3, 1.0), (1.0, 0.0)):
                c = QColor(colour)
                c.setAlphaF(min(1.0, strength * 0.75 * k) * share)
                wet.setColorAt(at, c)
            p.setBrush(wet)
            p.drawEllipse(QPointF(x + 3 * math.sin(t * motion.PLACE_ROAD * 0.67 + phase), (top + bottom) / 2), half, (bottom - top) / 2)
        for x, y, reach, colour, strength, phase, pace in d.lights:
            if not seen(QRectF(x - reach, y - reach, 2 * reach, 2 * reach)):
                continue
            breath = 0.5 + 0.5 * math.sin(t * pace * motion.PLACE_BREATH + phase)
            flicker = 1 + 0.08 * math.sin(t * motion.PLACE_FLICKER + phase * 3) * max(0.0, math.sin(t * motion.PLACE_FLICKER_NOW + phase))
            self._glow(p, x, y, reach * 0.707 * (0.85 + 0.45 * breath), colour, strength * 0.725 * (0.2 + 0.8 * breath) * flicker)
        for x, y, far_x, far_y, phase, pace, glow, glows in d.flies:
            lit = max(0.0, math.sin(t * glows * motion.PLACE_FLY_LIGHT + glow)) ** 1.5
            at = t * pace * motion.PLACE_FLY
            fx = x + far_x * math.sin(at + phase) + 0.3 * far_x * math.sin(at * 2.7 + phase * 2)
            fy = y + far_y * math.sin(at * 0.8 + phase * 1.3) + 0.3 * far_y * math.cos(at * 2.1 + phase)
            if lit < 0.03 or not seen(QRectF(fx - FLY_REACH, fy - FLY_REACH, 2 * FLY_REACH, 2 * FLY_REACH)):
                continue
            self._glow(p, fx, fy, FLY_REACH, FLY, 0.55 * lit)
            heart = QColor(FLY_HEART)
            heart.setAlphaF(min(1.0, 0.9 * lit))
            p.fillRect(QRectF(fx - 1.5, fy - 1.5, 3, 3), heart)
        (bx, by), (rx, ry), reach, around, falls = d.patrol or ((0, 0), (0, 0), 0, 0, 0.0)
        if d.patrol and seen(QRectF(bx - around, by - around, rx - bx + 2 * around, 2 * around)):
            twinkle = 0.75 + 0.25 * math.sin(t * motion.PLACE_TWINKLE)
            self._glow(p, bx, by, reach, BLUE, 0.5 * blue * twinkle)
            self._glow(p, rx, ry, reach, RED, 0.5 * red * twinkle)
            self._glow(p, bx + 3, by, around, BLUE, falls * blue)
            self._glow(p, rx - 3, ry, around, RED, falls * red)
        p.restore()

    def _water(self, p: QPainter, t: float, hidden: QRectF) -> None:
        """The water: each thin row of the still picture, drawn again a little to one side. Rows are whole screen
        pixels high (nothing is resampled from top to bottom), and what the chat's panel covers is not drawn."""
        shore, far, near, high = self.data.water
        w, h, ratio = self.window.width(), self.window.height(), self.ratio
        first = max(0, round((shore - self.top) * self.scale * ratio))          # in the still picture's own (screen) pixels
        step, foot = max(1, round(high * self.scale * ratio)), self.still.height()
        depth = max(1.0, (self.data.size[1] - shore) * self.scale * ratio)
        for row in range(first, foot, step):
            y, tall = row / ratio, min(step, foot - row) / ratio
            in_picture = self.top + y / self.scale                             # the ripples belong to the picture, not to the window's size
            slide = (far + near * (row - first) / depth) * self.scale * (
                math.sin(in_picture * 0.11 + t * motion.PLACE_WATER) + 0.5 * math.sin(in_picture * 0.047 - t * motion.PLACE_SWELL + 1.7))
            covered = hidden.top() + PANEL_ROUND <= y and y + tall <= hidden.bottom() - PANEL_ROUND and hidden.left() < hidden.right()
            for left, right in (((0.0, hidden.left() + 1), (hidden.right() - 1, w)) if covered else ((0.0, w),)):
                # the row is drawn `slide` to one side; where it would need what is beyond the window's edge (a few
                # pixels at most), the still picture under it shows
                left, right = max(0.0, left, slide), min(w, right, w + slide)
                if right - left < 2:
                    continue
                p.drawPixmap(QRectF(left, y, right - left, tall), self.still, QRectF((left - slide) * ratio, row, (right - left) * ratio, tall * ratio))
