"""client/gui/progress.py — the one progress bar (owner, 2026-12-24).

Every bar that shows an **amount** uses the play report's dotted design (`docs/plans/0.3.0_progress_bars.md`,
`painting.md` §3): a rounded frame with a hairline, a field of dim dots for what is left, and a fill set in
by 1 px: a dark base, a tint of the colour, dots in the colour, an edge line with a soft glow.

The look is written here once. `DotBar` is the widget (the sidebar's uses left, a build's layers, later a
download and a Usage page); the play report's own bar (`play_report.ReportBar`, one segment per game) paints
with the same functions. No other file paints a progress bar (auto check `one_progress_bar`).

Waiting with no known amount is not a bar: that is the grey line with the light crossing it
(`client/gui/working.py`).

The dots are the same size and distance at every height; only the number of rows changes:

    size     height  rows  frame radius  fill radius
    large    64      15    8             6             the play report
    card     16      3     6             4             a download, the update window, a Usage page
    small    10      2     4             2             the sidebar, a build's layers
"""
from __future__ import annotations

import math
import time
from functools import lru_cache

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from client.gui import motion, tokens

PITCH, DOT = 4.2, 1.1                       # the report's dots: 1.1 px, 4.2 px apart. Never shrunk
SIZES = {"large": (64, 8, 6), "card": (16, 6, 4), "small": (10, 4, 2)}   # height, frame radius, fill radius
EMPTY = QColor(255, 255, 255, 30)           # a dot of the empty part
BASE = QColor(15, 16, 20)                   # under the fill's dots: the empty dots stop at the fill
TINT, EDGE, GLOW = 0.10, 0.85, 0.25         # the fill's tint, its edge line and the glow around it, of the colour
EDGE_W, GLOW_W = 1.2, 3.2
GLOW_STEPS = True
STEP_GAP, STEP_MIN = 2.0, 12.0              # a build's layers: 2 px apart while a piece is at least 12 px wide


def _centred(start: float, length: float) -> list[float]:
    """Centres of the dots along `length` from `start`: as many as fit PITCH apart, centred."""
    n = int(length / PITCH + 1e-6)   # 63 / 4.2 is 15, not 14.999
    if n < 1:
        return []
    first = start + (length - (n - 1) * PITCH) / 2
    return [first + i * PITCH for i in range(n)]


def dot_rows(frame: QRectF) -> list[float]:
    """The y of each row of dots in a bar's frame: centred in the height, so no row is cut by an edge."""
    return _centred(frame.top(), frame.height())


def dot_columns(frame: QRectF) -> list[float]:
    return _centred(frame.left(), frame.width())


def _from_corner(start: float, end: float) -> list[float]:
    out, v = [], start + PITCH / 2
    while v < end:
        out.append(v)
        v += PITCH
    return out


def dot_points(r: QRectF) -> list[tuple[float, float]]:
    """The centre of each dot of a play report segment `r` (its grid starts half a pitch inside the corner)."""
    xs = _from_corner(r.left(), r.right())
    return [(x, y) for y in _from_corner(r.top(), r.bottom()) for x in xs]


PHASES = 29   # the shimmer: a dot is in one of this many moments of it, (row * 7 + col * 13) % PHASES


@lru_cache(maxsize=64)
def _phase_dots(xs: tuple, ys: tuple) -> tuple:
    """The dots of a grid as squares, one list per moment of the shimmer. Dots of one moment have one colour, so
    a field is painted in 29 strokes, not dot by dot: a play report has over a thousand, ten times a second, and
    one by one they were two thirds of what the window cost to draw (2026-12-25)."""
    groups: list[list[QRectF]] = [[] for _ in range(PHASES)]
    for row, y in enumerate(ys):
        for col, x in enumerate(xs):
            groups[(row * 7 + col * 13) % PHASES].append(QRectF(x - DOT / 2, y - DOT / 2, DOT, DOT))
    return tuple(groups)


# The light that crosses a bar's fill (Harry, 2026-12-25: "pixels moving inside and glowing"). The first try (26 px
# a second, a rest of 150 px, dots lightened only) could not be seen on the sidebar's 10 px bar on a real screen:
# it is now quicker, comes back sooner, turns the dots it passes nearly white and carries a soft glow of the colour.
DRIFT_SPEED = 46.0    # px a second
DRIFT_WIDTH = 30.0    # px: how wide that light is
DRIFT_GAP = 50.0      # px of rest before it comes back in at the left
DRIFT_LIFT = 2.2      # at its heart a dot is this much lighter (QColor.lighter(100 + 60 * this))
DRIFT_GLOW = 0.38     # ...and the fill under it takes this much of the colour, lightened


def _shimmer(twinkle: float | None, phase: int) -> float:
    """How lit the dots of one phase are now: a slow shimmer, or all of it when nothing moves."""
    return 1.0 if twinkle is None else 0.55 + 0.45 * (0.5 + 0.5 * math.sin(twinkle * 1.3 + phase))


def dot_field(p: QPainter, r: QRectF, color: QColor, alpha: float = 1.0, twinkle: float | None = None,
              xs: list[float] | None = None, ys: list[float] | None = None, drift: float | None = None,
              span: QRectF | None = None) -> None:
    """Dots filling `r` (clipped by the caller). `drift` (a clock) sends a light across `span`, the whole bar
    when `r` is one piece of a bar cut in steps: one light crosses all the pieces, not one in each. Without `xs` / `ys` the grid starts half a pitch inside
    `r`'s top left, as the play report draws each game's segment; a bar gives its own centred grid."""
    if ys is None:
        ys = _from_corner(r.top(), r.bottom())
    if xs is None:
        xs = _from_corner(r.left(), r.right())
    base = color.alphaF()
    at = None
    if drift is not None:
        over = span if span is not None else r
        at = over.left() - DRIFT_WIDTH + (drift * DRIFT_SPEED) % (over.width() + DRIFT_GAP + 2 * DRIFT_WIDTH)
        glow = QLinearGradient(at - DRIFT_WIDTH, 0, at + DRIFT_WIDTH, 0)     # the glow the light carries, under the dots
        heart = QColor(color).lighter(150)
        for stop, k in ((0.0, 0.0), (0.5, DRIFT_GLOW), (1.0, 0.0)):
            heart.setAlphaF(base * alpha * k)
            glow.setColorAt(stop, heart)
        p.fillRect(QRectF(at - DRIFT_WIDTH, r.top(), 2 * DRIFT_WIDTH, r.height()).intersected(r), glow)
    if at is None:   # no light crossing: the dots of one moment of the shimmer share a colour
        pen, brush = p.pen(), p.brush()
        p.setPen(Qt.PenStyle.NoPen)
        for phase, dots in enumerate(_phase_dots(tuple(xs), tuple(ys))):
            if dots:
                c = QColor(color)
                c.setAlphaF(max(0.0, min(1.0, base * alpha * _shimmer(twinkle, phase))))
                p.setBrush(c)
                p.drawRects(dots)
        p.setPen(pen)
        p.setBrush(brush)
        return
    for row, y in enumerate(ys):
        for col, x in enumerate(xs):
            a = alpha * _shimmer(twinkle, (row * 7 + col * 13) % PHASES)
            c = QColor(color)
            near = math.exp(-((x - at) / (DRIFT_WIDTH / 2)) ** 2)   # the dots the light passes over glow, then go back
            if near > 0.02:
                c = c.lighter(int(100 + 60 * DRIFT_LIFT * near))
                a = a + (1.0 - a) * near
            c.setAlphaF(max(0.0, min(1.0, base * a)))
            p.fillRect(QRectF(x - DOT / 2, y - DOT / 2, DOT, DOT), c)


def paint_empty(p: QPainter, frame: QRectF, xs: list[float] | None = None, ys: list[float] | None = None) -> None:
    """The empty part: the field of dim dots (the caller clips to the frame)."""
    dot_field(p, frame, EMPTY, xs=xs, ys=ys)


def paint_fill(p: QPainter, inner: QRectF, color: QColor, radius: float, alpha: float = 1.0,
               twinkle: float | None = None, glow: bool = True,
               xs: list[float] | None = None, ys: list[float] | None = None, drift: float | None = None,
               span: QRectF | None = None) -> None:
    """One filled piece in `inner` (already set in from the frame): base, tint, dots, glow and edge."""
    clip = QPainterPath()
    clip.addRoundedRect(inner, radius, radius)
    p.save()
    p.setClipPath(clip)   # in place of the frame's clip, as the report always drew it: the piece is inside the frame
    p.fillRect(inner, BASE)
    tint = QColor(color)
    tint.setAlphaF(TINT * alpha)
    p.fillRect(inner, tint)
    dot_field(p, inner, color, alpha=alpha, twinkle=twinkle, xs=xs, ys=ys, drift=drift, span=span)
    p.restore()
    p.setBrush(Qt.BrushStyle.NoBrush)
    if glow:  # a wider stroke at 25 % (Qt has no shadowBlur)
        soft = QColor(color)
        soft.setAlphaF(GLOW)
        p.setPen(QPen(soft, GLOW_W))
        p.drawRoundedRect(inner, radius, radius)
    edge = QColor(color)
    edge.setAlphaF(EDGE * alpha)
    p.setPen(QPen(edge, EDGE_W))
    p.drawRoundedRect(inner, radius, radius)


def paint_hairline(p: QPainter, frame: QRectF, radius: float) -> None:
    p.setPen(QPen(QColor(255, 255, 255, tokens.HAIR_ALPHA), 1))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(frame, radius, radius)


class DotBar(QWidget):
    """A progress bar for a real amount. `set_level(0..1)` is one fill; `set_steps(done, total)` is a fill
    cut in steps (a build's layers). The fill eases to a new value; with animations off, the window hidden
    or a game in front it is there at once and nothing runs. Only `large` twinkles: a `small` or `card`
    bar is still once it arrives and has no timer (the sidebar's is on screen all day).

    `color` is a colour of `client/gui/tokens.py`. `forward_only`: a download never moves backwards
    (`reset()` starts it again).

    What is drawn is always `shown`, a share of the whole (0..1), whatever the width: pieces or one fill is
    decided when it paints. (It was once counted in pieces while there were pieces: a card laid out
    narrower after its value was set then drew a full bar. Reviewer, 2026-12-24.)"""

    def __init__(self, size: str = "card", color: str | None = None, forward_only: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.bar_size = size      # "large", "card" or "small" (`size()` is Qt's)
        self.bar_h, self.frame_r, self.fill_r = SIZES[size]
        self._color = color
        self.forward_only = forward_only
        self.level = 0.0          # what was asked for, 0..1
        self.shown = 0.0          # what is drawn now, 0..1: eases to `level`
        self.done, self.total = 0, 0   # steps: total > 0
        self._anim = None
        self._clock = 0.0         # the twinkle's own time: it stops with the timer, so the dots hold their light
        self._last = time.monotonic()
        self._twinkle = QTimer(self)
        self._twinkle.setInterval(motion.BAR_TWINKLE)
        self._twinkle.timeout.connect(self._tick)
        self.setFixedHeight(self.bar_h)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    @property
    def color(self) -> str:
        """The fill's colour now. None is the theme's accent, and "WALL" (a name of client/gui/tokens.py) the
        theme's wall: both are read when asked, so a bar follows the theme (client/gui/themes.py)."""
        c = self._color or "ACCENT"
        return c if c.startswith("#") else getattr(tokens, c)

    # ------------------------------------------------------------------ values
    def set_level(self, level: float) -> None:
        """One fill at `level` (0..1). A value that is not a number changes nothing."""
        if not isinstance(level, (int, float)) or not math.isfinite(level):
            return
        self._set(max(0.0, min(1.0, float(level))), 0, 0)

    def set_steps(self, done: int, total: int) -> None:
        """A fill cut in `total` steps, `done` of them filled."""
        if not isinstance(done, (int, float)) or not isinstance(total, (int, float)) \
                or not math.isfinite(done) or not math.isfinite(total):
            return
        total = max(0, int(total))
        done = max(0, min(int(done), total))
        self._set(done / total if total else 0.0, done, total)

    def _set(self, level: float, done: int, total: int) -> None:
        if self.forward_only and level < self.level:
            return
        same = (level, done, total) == (self.level, self.done, self.total)
        self.level, self.done, self.total = level, done, total
        if same and self._anim is None and abs(self.shown - level) < 1e-9:
            self._watch()   # ...but a bar that went still while a game was in front moves again (it stopped for good)
            return   # asked again for what is already drawn (the sidebar, at every message): no repaint
        self._go(level)

    def jump(self, level: float) -> None:
        """`level` drawn at once, no easing: for a bar the pointer drags, which must stay under the pointer."""
        if not isinstance(level, (int, float)) or not math.isfinite(level):
            return
        self._stop()
        self.level = self.shown = max(0.0, min(1.0, float(level)))
        self.done, self.total = 0, 0
        self._watch()
        self.update()

    def reset(self) -> None:
        self._stop()
        self.level = self.shown = 0.0
        self.done, self.total = 0, 0
        self.update()

    def _stop(self) -> None:
        anim, self._anim = self._anim, None
        if anim is not None:
            anim.stop()

    def _go(self, target: float) -> None:
        self._stop()
        if motion.quiet(self) or abs(target - self.shown) < 1e-9:
            self._land()
        else:
            self._anim = motion.tween(self, self.shown, target, motion.BAR_FILL, self._step, self._arrived)
        self._watch()

    def _step(self, value) -> None:
        if motion.quiet(self):   # a game came in front, or the window went, on the way: no more frames
            self._land()
            return
        self.shown = float(value)
        self._watch()
        self.update()

    def _land(self) -> None:
        self._stop()
        self.shown = self.level
        self._watch()
        self.update()

    def _arrived(self) -> None:
        self._anim = None

    # ------------------------------------------------------------------ the twinkle and the light (every size)
    def _watch(self) -> None:
        on = self.shown > 0 and not motion.quiet(self)   # every size since 2026-12-25 (only "large" before)
        if on and not self._twinkle.isActive():
            self._last = time.monotonic()
            self._twinkle.start()
        elif not on and self._twinkle.isActive():
            self._twinkle.stop()

    def _tick(self) -> None:
        if motion.quiet(self) or self.shown <= 0:
            # a game came in front, or the window went: it waits for the next show or the next time its value
            # is given (the sidebar's is given at every message from the app), as the play report's does. The dots keep the light they had
            self._twinkle.stop()
            return
        now = time.monotonic()
        self._clock += now - self._last
        self._last = now
        self.update()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt's name
        super().showEvent(event)
        self._watch()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt's name
        super().hideEvent(event)
        self._twinkle.stop()
        if self._anim is not None:
            self._land()

    # ------------------------------------------------------------------ geometry
    def _frame(self) -> QRectF:
        return QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)

    def _inner(self) -> QRectF:
        return self._frame().adjusted(1, 1, -1, -1)

    def _piece_rects(self, total: int) -> list[QRectF]:
        inner = self._inner()
        if total < 1:
            return []
        width = (inner.width() - STEP_GAP * (total - 1)) / total
        if width < STEP_MIN:
            return []   # the dots and edges would run together: one fill at done / total instead
        return [QRectF(inner.left() + i * (width + STEP_GAP), inner.top(), width, inner.height()) for i in range(total)]

    def pieces(self) -> list[QRectF]:
        """One rectangle per step when the bar is cut in steps; empty when it draws one fill."""
        return self._piece_rects(self.total)

    def filled_pieces(self) -> int:
        return sum(1 for i in range(len(self.pieces())) if self.shown * self.total - i >= 1 - 1e-9)

    def fill_rect(self) -> QRectF | None:
        """The one fill, for the level drawn now: never narrower than the bar is high, so 1 % still looks
        like a bar; nothing at 0."""
        if self.shown <= 0:
            return None
        inner = self._inner()
        width = min(inner.width(), max(float(self.bar_h), inner.width() * min(1.0, self.shown)))
        return QRectF(inner.left(), inner.top(), width, inner.height())

    # ------------------------------------------------------------------ paint
    def paintEvent(self, event) -> None:  # noqa: N802 - Qt's name
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        frame = self._frame()
        xs, ys = dot_columns(frame), dot_rows(frame)
        clip = QPainterPath()
        clip.addRoundedRect(frame, self.frame_r, self.frame_r)
        p.save()
        p.setClipPath(clip)
        paint_empty(p, frame, xs, ys)   # under the fill too: its base covers them, and the cost is small
        color = QColor(self.color)
        twinkle = self._clock if motion.enabled() else None     # the dots shimmer, and a light crosses the fill
        pieces = self.pieces()
        if pieces:
            for i, piece in enumerate(pieces):
                part = max(0.0, min(1.0, self.shown * self.total - i))   # the newest piece grows from its left
                if part * piece.width() < 1:
                    continue
                # set in by half the edge line on each side: the 2 px between two pieces stay empty
                rect = QRectF(piece.left() + EDGE_W / 2, piece.top(), piece.width() * part - EDGE_W, piece.height())
                paint_fill(p, rect, color, self.fill_r, twinkle=twinkle, glow=GLOW_STEPS,
                           xs=_centred(piece.left(), piece.width()), ys=ys, drift=twinkle, span=self._inner())
        else:
            rect = self.fill_rect()
            if rect is not None:
                paint_fill(p, rect, color, self.fill_r, twinkle=twinkle, xs=xs, ys=ys, drift=twinkle)
        p.restore()
        paint_hairline(p, frame, self.frame_r)
        p.end()
