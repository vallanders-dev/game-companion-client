"""client/gui/working.py — the one "working" look (0.3.0, 2026-12-23).

The owner's rule: one element, one look, everywhere. Before this the app waited in five ways:
the shimmer on "Pensando…", three dots, a water bar, layer segments, and plain "Carregando…"
text. The look kept is the one the chat already had and the big AI apps share: **a line of
grey text that says what is being done, with a soft light crossing it.** No spinner, no box,
no colour while waiting. A bar is only for a real amount (a download's percent).

Two ways to use it, the same light and the same clock in both:
- `WorkingLine`: a widget, for a layout (the chat's stage, "Carregando…" over a list);
- `paint_text`: for a view that paints its own text (the in-game pane).

It holds still when motion is off (`motion.enabled()`) and while a game is in front or the
window is hidden (`motion.quiet()`): nothing in the app's windows animates during play. Still,
it is the same grey text, so the words alone always say it.

The period is `motion.LOOP_SHIMMER`; nothing is timed here.
"""
from __future__ import annotations

import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QWidget

from client.gui import motion, tokens
from client.gui.fonts import BODY_FAMILY

LIGHT = "#F2F3F5"      # the crossing light's brightest point
BAND = 40              # px from the light's centre to where the text is plain grey again
FRAME_MS = 16          # how often a moving line repaints (a redraw rate, not a duration)
HELD_MS = 1000         # held still (hidden, a game in front, motion off): it only looks again now and then

_T0 = time.monotonic()  # one clock for every line, so two of them on screen move together
_now = time.monotonic   # a test stops the clock here to look at one moment


def light_x(width: float) -> float:
    """Where the light's centre is now on a line `width` px wide: it enters from the left, crosses,
    and is off the right edge for a moment before it comes round again."""
    turn = (_now() - _T0) / motion.LOOP_SHIMMER % 1.0
    return turn * (width * 2.2) - width * 0.6


def paint_text(p: QPainter, rect: QRectF, text: str, font: QFont, *, color: QColor | str = tokens.TEXT_3,
               align=Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, moving: bool = True) -> None:
    """Draw `text` in `rect` as a working line: grey, the light crossing it when `moving`.
    The caller says whether it may move (`motion.enabled() and not motion.quiet(widget)`) and
    repaints itself while it does."""
    p.save()
    p.setFont(font)
    if moving:
        x = rect.left() + light_x(max(1.0, rect.width()))
        grad = QLinearGradient(QPointF(x - BAND, 0), QPointF(x + BAND, 0))
        grad.setColorAt(0.0, QColor(color))
        grad.setColorAt(0.5, QColor(LIGHT))
        grad.setColorAt(1.0, QColor(color))
        p.setPen(QPen(QBrush(grad), 1))
    else:
        p.setPen(QColor(color))
    p.drawText(rect, align, text)
    p.restore()


class WorkingLine(QWidget):
    """A one-line label whose text the light sweeps across while `shimmer` is on (a turn's stage:
    "Pensando…"; a list loading). With `shimmer=False` it is plain still text (the time, later).
    It was `chat_view.ShimmerLabel`, which is still its name there."""

    def __init__(self, size: int = 12, color: str = tokens.TEXT_3, centered: bool = False) -> None:
        super().__init__()
        self._lit = False  # the light is in the last thing painted: one more repaint takes it off
        self.text = ""
        self.shimmer = False
        self.color = QColor(color)
        self._base = color
        self._font = QFont(BODY_FAMILY)
        self._font.setPixelSize(size)
        self._align = Qt.AlignmentFlag.AlignVCenter | (
            Qt.AlignmentFlag.AlignHCenter if centered else Qt.AlignmentFlag.AlignLeft)
        self.setFixedHeight(size + 4)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._fade = 1.0

    def set_text(self, text: str, shimmer: bool) -> None:
        if text != self.text:
            self._fade = 0.0
            motion.tween(self, 0.0, 1.0, motion.SMALL, self._set_fade)
        self.text = text
        self.shimmer = shimmer
        if shimmer and not self._timer.isActive():
            self._timer.start(FRAME_MS)
        elif not shimmer:
            self._timer.stop()
        self.setMinimumWidth(QFontMetrics(self._font).horizontalAdvance(text) + 4)
        self.setAccessibleName(text)  # painted, not a label: a screen reader reads the words from here
        self.update()

    def moving(self) -> bool:
        """True while the light is really crossing: asked to, motion on, and not during play."""
        return self.shimmer and motion.enabled() and not motion.quiet(self)

    def _set_fade(self, v: float) -> None:
        self._fade = v
        self.update()

    def _tick(self) -> None:
        # when it must hold still (a game comes to the front) it goes back to plain grey once, and
        # is not left with the light stopped half across the words
        held = motion.quiet(self)
        if not held or self._lit:
            self.update()
        pace = HELD_MS if held else FRAME_MS
        if self._timer.interval() != pace:
            self._timer.setInterval(pace)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt's name
        super().showEvent(event)
        if self._timer.isActive():
            self._timer.setInterval(FRAME_MS)  # back on screen: do not wait a held beat to move again

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt's name
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        p.setOpacity(self._fade)
        moving = self.moving()
        self._lit = moving
        paint_text(p, QRectF(self.rect()), self.text, self._font, color=self._base if moving else self.color,
                   align=self._align, moving=moving)
        p.end()
