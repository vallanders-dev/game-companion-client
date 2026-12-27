"""client/gui/theme_wave.py - a new look spreads over the window in small squares (Harry, 2026-12-25).

Picking a theme on the "Aparência" page was a cut: the window stood still, then was another window. Harry
chose this on a moving mock-up, from three (a wave of pixels, a fade, a circle): the new look starts at what
was clicked and spreads out in small squares, each lit for a moment in the theme's colour as it turns. It
is Ombri's own way of moving: the pixels of the themes' backgrounds and of the halos.

How: a picture of the window as it was is laid over it (`Wave`), the look changes underneath, and the
picture goes away square by square, the nearest to the click first. So what is under it is the real
window, never a picture of the new one: a click meanwhile lands where it should.

No wave, the look at once, as before: animations off in Windows (`motion.enabled`), a game in front or the
window hidden (`motion.quiet`), or a choice that changes nothing on screen.
"""
from __future__ import annotations

import math
import random

from PySide6.QtCore import QEvent, QPoint, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QWidget

from client.gui import motion, themes, tokens

CELL = 12        # a square of the wave, in screen pixels: a pixel of the themes' backgrounds (backdrop.CELL)
RAGGED = 70      # the front is not a clean circle: a square turns up to this many pixels late
LIT = 40         # a square stays lit over this much of the front's way...
LIT_ALPHA = 0.55  # ...this strongly at first, in the new theme's accent


class Wave(QWidget):
    """The picture of the window as it was, over the window, going away from `origin` outwards. `at` (0..1)
    is how far the wave is: a test sets it, the app lets `motion.tween` run it."""

    def __init__(self, window: QWidget, old: QPixmap, origin: QPoint) -> None:
        super().__init__(window)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setGeometry(window.rect())
        self._old = QPixmap(old.size())   # a picture of a window has no transparency, and Qt gives none to a picture
        self._old.setDevicePixelRatio(old.devicePixelRatio())   # made from an opaque one: it could not go away
        self._old.fill(Qt.GlobalColor.transparent)
        p = QPainter(self._old)
        p.drawPixmap(0, 0, old)
        p.end()
        self.at = 0.0
        rnd = random.Random("wave")   # the same window, the same wave
        w, h = window.width(), window.height()
        self._cells = sorted((math.hypot(x + CELL / 2 - origin.x(), y + CELL / 2 - origin.y()) + rnd.random() * RAGGED, x, y)
                             for x in range(0, w, CELL) for y in range(0, h, CELL))
        self._reach = (self._cells[-1][0] if self._cells else 0.0) + LIT + 1.0   # the last square turned and dark again
        self._turned = 0    # the squares before this one show the new look
        self._dark = 0      # ...and the ones before this one are no longer lit
        self._anim = None
        window.installEventFilter(self)
        self.show()
        self.raise_()

    def run(self) -> None:
        self._anim = motion.tween(self, 0.0, 1.0, motion.THEME_WAVE, self.set_at, self.end, motion.THEME_WAVE_CURVE)

    def set_at(self, at: float) -> None:
        self.at = max(self.at, min(1.0, float(at)))   # a wave never goes back
        front = self.at * self._reach
        p = None
        while self._turned < len(self._cells) and self._cells[self._turned][0] < front:
            if p is None:
                p = QPainter(self._old)
                p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
            _, x, y = self._cells[self._turned]
            p.fillRect(x, y, CELL, CELL, Qt.GlobalColor.transparent)
            self._turned += 1
        if p is not None:
            p.end()
        while self._dark < self._turned and self._cells[self._dark][0] < front - LIT:
            self._dark += 1
        self.update()

    def end(self) -> None:
        """The wave is over, or cut short (the window changed size, another look was picked)."""
        if self._anim is not None:
            anim, self._anim = self._anim, None
            anim.stop()
        self.hide()
        self.setParent(None)
        self.deleteLater()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt's name
        if event.type() == QEvent.Type.Resize:   # the picture is of another size: the new look at once
            self.end()
        return False

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt's name
        p = QPainter(self)
        p.drawPixmap(0, 0, self._old)
        front = self.at * self._reach
        lit = QColor(tokens.ACCENT)
        for d, x, y in self._cells[self._dark:self._turned]:
            lit.setAlphaF(LIT_ALPHA * max(0.0, 1.0 - (front - d) / LIT))
            p.fillRect(QRectF(x + 0.5, y + 0.5, CELL - 1, CELL - 1), lit)
        p.end()


def waves(window: QWidget) -> list[Wave]:
    return [w for w in window.findChildren(Wave, options=Qt.FindChildOption.FindDirectChildrenOnly) if w.isVisible()]


def change(source: QWidget, apply) -> Wave | None:
    """`apply()` changes the look; the new one spreads from `source` (what the player clicked). The wave it
    started, or None when the look changed at once."""
    window = source.window()
    if not motion.enabled() or motion.quiet(source) or window.width() <= 0:
        apply()
        return None
    try:
        old = window.grab()   # with a wave still on its way in it: a second pick goes on from what is on screen
    except Exception:  # noqa: BLE001 - the wave is an ornament: the look still changes
        old = None
    before = (themes.current(), tokens.ACCENT)
    apply()
    if old is None or (themes.current(), tokens.ACCENT) == before:
        return None   # nothing changed on screen (the same tile clicked twice): a wave on its way goes on
    try:
        for wave in waves(window):
            wave.end()
        wave = Wave(window, old, source.mapTo(window, source.rect().center()))
        wave.run()
        return wave
    except Exception:  # noqa: BLE001 - a wave never keeps a choice from being kept (the page saves it after this)
        return None
