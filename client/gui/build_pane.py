"""client/gui/build_pane.py — the build guide's shared parts: its state keeper
and the pieces both of its views draw with (server/build_guide.py; the
owner's idea and Claude's brief, docs/agents/arena_handoff.md, 2026-11-22).

What is here
- `GuideKeeper`: the guide's one state (the open build, the layer, the list).
  Since 2026-12-01 (owner) the main window shows NO pane: the guide is a live
  card in the chat (client/gui/build_card.py) and, over the game, the in-game
  pane (client/gui/game_pane.py); both follow the keeper. The window's old
  Build pane (`BuildPane`, `GuideMorph` and its orb-to-pane morph) is gone.
- `LayerGrid` (rows back to front, this layer's blocks lit, the layer below
  as a dim footprint), the material helpers (`merge_materials`,
  `card_order`, `block_colors`), the shared picture and icon cache `ASSETS`,
  `RoundButton` / `_RippleLayer` (the in-game pane's), and the morph timing
  functions the in-game pane's harness still checks.

The state lives here, in memory: the open build (the whole JSON the server
sent in the `guide` message - client/ is public, the builds are not), the
layer, whether the list is showing. Every change is reported upward
(`state_changed`) so main.py's next `turn_start.guide` says where the pane
is. Nothing is written anywhere.

2026-11-24 (the in-game pane, client/gui/game_pane.py): the morph's timing
is the module functions `morph_progress()`, `content_opacity()` and
`face_opacity()`; since 2026-12-01 only the in-game pane uses them (the
window's morph is gone).

2026-11-24 (PR 3b, the real screenshots): every step shows the owner's own
game screenshot of the build up to that layer (`_Shot`, above the grid), and
the chips carry the block's icon (crops of the owner's inventory). Both come
from the server only (server/build_shots.py): the `guide` message brings the
step's `shot` when a voice command moves the pane; main.py fetches the rest
after an `open` and sends them as `guide_assets` messages; `ASSETS` keeps
them here for the run, shared with the in-game pane. A step without its
picture (a new build before its shots exist, an old server) shows the grid
alone, as before; a block without its icon shows its colour square. When
the last layer is done, `finished` carries the build so the in-game pane
can show the finished house (its front shot).
"""
from __future__ import annotations

import math
import os
import sys
import time

import base64

from PySide6.QtCore import QObject, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame, QGraphicsOpacityEffect, QHBoxLayout, QPushButton, QSizePolicy,
    QToolTip, QVBoxLayout, QWidget,
)

from client.build_assets import block_id, valid_shot
from client.gui.plain import PlainLabel, plain_tip
from client.gui import anim_icons, motion
from client.gui.shadow import BLUE, CORAL, MAGENTA
from client.gui.ui_texts import ui
from client.gui import themes, tokens
from client.gui.widgets import ALERT, TEXT, TEXT_2, TEXT_3, _label, line_icon

# Timing (ms). The orb's own family: the shadow's state changes settle in ~0.3 s.
OPEN_MS = motion.MORPH_OPEN        # the drop swells 0-90, stretches 90-560, the content fades in 520-700
CLOSE_MS = motion.MORPH_CLOSE      # content fades out 0-140, shape pulls back 120-540, one breath to 660
FACE_MS = motion.MORPH_FACE        # Ombri's face melts into the drop as it forms (and comes back as it settles)
FADE_MS = motion.PANE_FADE         # reduced motion: the plain fade, both ways
LAYER_MS = motion.LAYER_RIPPLE     # a layer change ripples out from the grid's centre
RIPPLE_MS = motion.PANE_RIPPLE     # a voice command's ring from the small orb across the pane
FRAME_MS = 33        # ~30 fps, the orb's own rate
SHIMMER_MS = 66      # the grid's caustic shimmer, ~15 fps: faint and slow, so it stays cheap

PANE_MARGIN = 12
PANE_RADIUS = 24
GLASS = "#141821"          # the pane's body (the head is BODY, near black: the fill moves between the two)
CELL_MAX = 28
_OUTLINE_POINTS = 160


def reduced_motion() -> bool:
    """Windows' "Show animations" off (SPI_GETCLIENTAREAANIMATION), or
    OMBRI_REDUCED_MOTION=1 for a test: every move becomes a plain fade."""
    if os.environ.get("OMBRI_REDUCED_MOTION", "").strip() in ("1", "true", "yes"):
        return True
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        flag = ctypes.c_int(1)
        ok = ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(flag), 0)  # SPI_GETCLIENTAREAANIMATION
        return bool(ok) and not flag.value
    except Exception:  # noqa: BLE001 - no user32, odd Windows: assume animations are fine
        return False


# --------------------------------------------------------------------------- #
# Shape maths
# --------------------------------------------------------------------------- #
def _clamp(u: float) -> float:
    return 0.0 if u < 0.0 else 1.0 if u > 1.0 else u


def _ease_out(u: float) -> float:
    u = _clamp(u)
    return 1.0 - (1.0 - u) ** 3


def _smooth(u: float) -> float:
    u = _clamp(u)
    return u * u * (3.0 - 2.0 * u)


def _rounded_rect_points(rect: QRectF, radius: float, n: int) -> list[QPointF]:
    """`n` points along a rounded rectangle's outline, evenly spaced by arc
    length, clockwise on screen from the top-left corner's end."""
    r = max(0.0, min(radius, rect.width() / 2, rect.height() / 2))
    w, h = rect.width() - 2 * r, rect.height() - 2 * r
    arc = math.pi * r / 2
    x0, y0, x1, y1 = rect.left(), rect.top(), rect.right(), rect.bottom()
    # (kind, length, data): straight edges and quarter arcs, clockwise.
    segments = (
        ("line", w, (QPointF(x0 + r, y0), QPointF(1, 0))),
        ("arc", arc, (QPointF(x1 - r, y0 + r), -90.0)),
        ("line", h, (QPointF(x1, y0 + r), QPointF(0, 1))),
        ("arc", arc, (QPointF(x1 - r, y1 - r), 0.0)),
        ("line", w, (QPointF(x1 - r, y1), QPointF(-1, 0))),
        ("arc", arc, (QPointF(x0 + r, y1 - r), 90.0)),
        ("line", h, (QPointF(x0, y1 - r), QPointF(0, -1))),
        ("arc", arc, (QPointF(x0 + r, y0 + r), 180.0)),
    )
    total = 2 * w + 2 * h + 4 * arc
    points: list[QPointF] = []
    seg = 0
    seg_start = 0.0
    for i in range(n):
        d = total * i / n
        while seg < len(segments) - 1 and d > seg_start + segments[seg][1]:
            seg_start += segments[seg][1]
            seg += 1
        kind, length, data = segments[seg]
        local = d - seg_start
        if kind == "line":
            start, direction = data
            points.append(QPointF(start.x() + direction.x() * local, start.y() + direction.y() * local))
        else:
            centre, a0 = data
            a = math.radians(a0 + 90.0 * (local / length if length else 0.0))
            points.append(QPointF(centre.x() + r * math.cos(a), centre.y() + r * math.sin(a)))
    return points


def blob_path(orb_centre: QPointF, rx: float, ry: float, pane: QRectF, radius: float, e: float,
              wobble: float, t: float, swell: float = 1.0) -> QPainterPath:
    """The one shape between the orb's ellipse (`e` = 0) and the pane's rounded
    rectangle (`e` = 1). Each outline point of the rectangle is paired with the
    ellipse point at the same angle from the pane's centre and moved between
    the two; `swell` scales the ellipse (the drop fills out before it
    stretches); `wobble` (0..1, zero at both ends of a move) adds a few
    low-frequency waves along the outline - the drop's liquid edge."""
    if e >= 1.0 and wobble <= 0.0:
        path = QPainterPath()
        path.addRoundedRect(pane, radius, radius)
        return path
    rect_pts = _rounded_rect_points(pane, radius, _OUTLINE_POINTS)
    pc = pane.center()
    diag = math.hypot(pane.width(), pane.height())
    size = 2 * min(rx, ry) * swell + (diag - 2 * min(rx, ry) * swell) * e  # how big the shape is now
    amp = 0.03 * size * wobble
    path = QPainterPath()
    for i, rp in enumerate(rect_pts):
        phi = math.atan2(rp.y() - pc.y(), rp.x() - pc.x())
        ox = orb_centre.x() + swell * rx * math.cos(phi)
        oy = orb_centre.y() + swell * ry * math.sin(phi)
        x = ox + (rp.x() - ox) * e
        y = oy + (rp.y() - oy) * e
        if amp > 0.0:
            wave = math.sin(3 * phi + 6.0 * t) + 0.6 * math.sin(5 * phi - 9.0 * t + 1.7) + 0.35 * math.sin(2 * phi + 4.0 * t)
            cx = pc.x() + (orb_centre.x() - pc.x()) * (1.0 - e)
            cy = pc.y() + (orb_centre.y() - pc.y()) * (1.0 - e)
            dx, dy = x - cx, y - cy
            dist = math.hypot(dx, dy) or 1.0
            x += dx / dist * amp * wave
            y += dy / dist * amp * wave
        if i == 0:
            path.moveTo(x, y)
        else:
            path.lineTo(x, y)
    path.closeSubpath()
    return path


def _rim(rect: QRectF) -> QLinearGradient:
    """The shadow head's neon rim (blue -> magenta -> coral) across a shape."""
    g = QLinearGradient(rect.topLeft(), rect.bottomRight())
    g.setColorAt(0.0, QColor(BLUE))
    g.setColorAt(0.5, QColor(MAGENTA))
    g.setColorAt(1.0, QColor(CORAL))
    return g


def _mix(a: str, b: str, u: float) -> QColor:
    ca, cb = QColor(a), QColor(b)
    u = _clamp(u)
    return QColor(round(ca.red() + (cb.red() - ca.red()) * u), round(ca.green() + (cb.green() - ca.green()) * u),
                  round(ca.blue() + (cb.blue() - ca.blue()) * u))


def _alpha(color: QColor | str, a: float) -> QColor:
    c = QColor(color)
    c.setAlphaF(_clamp(a))
    return c


def paint_glass(p: QPainter, path: QPainterPath, bright: float, fill: QColor, opacity: float = 1.0,
                s: float = 110.0) -> None:
    """A shape in Ombri's own language: the neon glow outside (the shadow
    head's three soft strokes, `shadow._glow`'s widths), a dark body, a glass
    highlight and a soft inner glow at the edges, a thin lit rim. `s` is the
    glow's scale (the head's own, so the pane's halo matches the orb's);
    `opacity` fades the whole (reduced motion)."""
    rect = path.boundingRect()
    brush = _rim(rect)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(Qt.BrushStyle.NoBrush)
    for width, alpha in ((0.13, 0.06), (0.085, 0.11), (0.05, 0.20)):
        p.setOpacity(_clamp(alpha * bright * opacity))
        pen = QPen(brush, max(1.2, width * s))
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.drawPath(path)
    p.setOpacity(_clamp(opacity))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(fill))
    p.drawPath(path)
    p.save()
    p.setClipPath(path)
    sheen = QLinearGradient(rect.topLeft(), rect.bottomLeft())
    sheen.setColorAt(0.0, _alpha("#FFFFFF", 0.07))
    sheen.setColorAt(0.30, _alpha("#FFFFFF", 0.0))
    sheen.setColorAt(1.0, _alpha(BLUE, 0.05))
    p.fillRect(rect, sheen)
    p.setOpacity(_clamp(0.11 * bright * opacity))
    p.setPen(QPen(brush, 16.0))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(path)
    p.restore()
    p.setOpacity(_clamp((0.35 + 0.5 * bright) * opacity))
    p.setPen(QPen(brush, 1.5))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(path)
    p.setOpacity(1.0)


# --------------------------------------------------------------------------- #
# The morph's timing (shared with client/gui/game_pane.py)
# --------------------------------------------------------------------------- #
def morph_progress(phase: str, ms: float, reduced: bool = False) -> tuple[float, float, float, float]:
    """(e, swell, wobble, opacity) of the glass `ms` into `phase`: e = 0 the
    orb's ellipse (times `swell`), 1 the pane; a negative e is the breath at
    the end of a close (the ellipse a little larger, settling). Reduced
    motion: a plain fade, the pane's full shape from the first frame."""
    if phase == "open":
        return 1.0, 1.0, 0.0, 1.0
    if phase == "closed":
        return 0.0, 1.0, 0.0, 0.0
    if reduced:
        u = _clamp(ms / FADE_MS)
        return 1.0, 1.0, 0.0, (u if phase == "opening" else 1.0 - u)
    if phase == "opening":
        # the drop forms (the head fills out, its edge starts to move), then stretches
        form = _smooth(ms / 90)
        e = _ease_out((ms - 90) / 470) if ms > 90 else 0.0
        swell = 1.0 + 0.45 * form * (1.0 - e)
        wobble = form * (1.0 - _smooth((ms - 380) / 180))
        return e, swell, wobble, 1.0
    # closing: the shape waits for the content to fade, pulls back, then one breath
    v = _clamp((ms - 120) / 420)
    e = 1.0 - _smooth(v)
    if ms <= 540:
        wobble = _smooth((ms - 120) / 120) * (1.0 - _smooth((ms - 460) / 80))
        return e, 1.0 + 0.45 * (1.0 - e) * _smooth(v), wobble, 1.0
    breath = math.sin(math.pi * _clamp((ms - 540) / 120))  # the drop settles: a small overshoot
    return -0.06 * breath, 1.0, 0.0, 1.0


def content_opacity(phase: str, ms: float, reduced: bool = False) -> float:
    """The content inside the glass: fades in over the last 180 ms of an
    open, out over the first 140 ms of a close (with the whole, reduced)."""
    length = OPEN_MS if phase == "opening" else CLOSE_MS
    if reduced:
        u = _clamp(ms / FADE_MS)
        return u if phase == "opening" else 1.0 - u
    if phase == "opening":
        return _smooth((ms - (length - 180)) / 180)
    return 1.0 - _smooth(ms / 140)


def face_opacity(phase: str, ms: float, reduced: bool = False) -> float:
    """How much of Ombri's face still shows on the drop: 1 at the very start
    of an open and the very end of a close, 0 in between."""
    if reduced or phase not in ("opening", "closing"):
        return 0.0
    if phase == "opening":
        return 1.0 - _smooth(ms / FACE_MS)
    return _smooth((ms - (CLOSE_MS - FACE_MS)) / FACE_MS)


# --------------------------------------------------------------------------- #
# The layer grid
# --------------------------------------------------------------------------- #
_FALLBACK_COLORS = ("#8A919E", "#B8945F", "#6B4F2A", "#CFE8F3", "#9C7A45", "#7A8F6B", "#B0646A", "#6F7FB8")


def merge_materials(materials: list) -> list[dict]:
    """The step card's rows, one per block: a guide may list the same block
    under two palette keys with different states (stairs upside down for
    the trim, a top and a bottom slab) and the player buys "12 escadas",
    not 7 and 5 - so rows with the same block id become one, their counts
    added up (the server's build_guide.materials already does this; an
    older server's rows, or a hand-made message, are merged here). A row
    without a block id stays its own. The first row's place and colour."""
    out: list[dict] = []
    by_block: dict[str, dict] = {}
    for m in materials or []:
        if not isinstance(m, dict):
            continue
        bid = block_id(m.get("block")) if m.get("block") else ""
        hit = by_block.get(bid) if bid else None
        if hit is None:
            row = dict(m)
            row["chars"] = [str(c) for c in (m.get("chars") or [m.get("char")]) if c is not None]
            out.append(row)
            if bid:
                by_block[bid] = row
            continue
        for key in ("layer", "total", "placed", "left"):
            try:
                hit[key] = int(hit.get(key) or 0) + int(m.get(key) or 0)
            except (TypeError, ValueError):
                pass
        hit["chars"] += [str(c) for c in (m.get("chars") or [m.get("char")]) if c is not None and str(c) not in hit["chars"]]
    return out


def card_order(rows: list[dict]) -> list[dict]:
    """The step card's order: the blocks this layer needs first, the one
    with the most to place at the top, then the rest - the rows that say
    "0 nesta camada", dimmed - in the server's order (the whole build's
    total). The server keeps its order and the spoken lines; on a late
    layer (the watchtower's 10th) the player would otherwise scroll past
    four finished blocks to find the logs and lanterns. An older server's
    rows without `layer` keep their order."""
    def key(row: dict) -> tuple[int, int]:
        try:
            here = int(row.get("layer") or 0)
        except (TypeError, ValueError):
            here = 0
        return (0, -here) if here > 0 else (1, 0)
    return sorted(rows, key=key)  # a stable sort: ties keep the server's order


def block_colors(palette: dict) -> dict[str, QColor]:
    """char -> colour for every block of a build's palette (air left out). A
    block without a colour in its JSON gets one of a short fixed list, so two
    such blocks still tell apart."""
    colors: dict[str, QColor] = {}
    i = 0
    for ch, spec in sorted(palette.items()):
        if not isinstance(spec, dict):
            continue
        raw = str(spec.get("color") or "")
        c = QColor(raw) if raw else QColor()
        if not c.isValid():
            c = QColor(_FALLBACK_COLORS[i % len(_FALLBACK_COLORS)])
            i += 1
        colors[str(ch)] = c
    return colors


def layer_rows(build: dict) -> list[list[str]]:
    """The layers' rows, bottom-up, each `{"rows": [...], "hint": {...}}` or
    bare rows - the file as the server loaded it (server/build_guide.py)."""
    rows = []
    for layer in build.get("layers") or []:
        raw = layer.get("rows") if isinstance(layer, dict) else layer
        rows.append([str(r) for r in (raw or [])])
    return rows


class LayerGrid(QWidget):
    """One layer of the build seen from above: rows back to front (the front
    row at the bottom). Blocks of this layer are lit in their colour; air over
    a block of the layer below shows that block's dim footprint, so the walls
    are seen while the roof goes on. No letters in the cells (Claude's review
    of PR #27: they read like debug output) - the colour and the chips say the
    block, and hovering a cell names it. A layer change ripples out from the
    centre (~340 ms); a faint slow shimmer plays on the glass while shown."""

    def __init__(self) -> None:
        super().__init__()
        self._layers: list[list[str]] = []
        self._colors: dict[str, QColor] = {}
        self._names: dict[str, str] = {}
        self._lang = "pt"
        self.setMouseTracking(True)
        self._layer = 1
        self._from: int | None = None
        self._t_change = 0.0
        self._cell = CELL_MAX
        self._cols = self._rows = 0
        self._t0 = time.monotonic()
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._tick)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def set_build(self, build: dict, max_width: int, lang: str = "pt", min_cell: int = 8) -> None:
        self._layers = layer_rows(build)
        self._colors = block_colors(build.get("palette") or {})
        self._lang = lang
        self._names = {}
        for ch, spec in (build.get("palette") or {}).items():
            if isinstance(spec, dict):
                forms = (spec.get("names") or {}).get(lang) or (spec.get("names") or {}).get("en") or []
                self._names[str(ch)] = str(forms[0] if forms else spec.get("block") or ch)
        self._rows = max((len(r) for r in self._layers), default=0)
        self._cols = max((len(row) for r in self._layers for row in r), default=0)
        self._cell = max(min_cell, min(CELL_MAX, (max_width - 16) // max(1, self._cols)))
        self.setFixedSize(self._cols * self._cell + 16, self._rows * self._cell + 16)
        self._from = None
        self.update()

    def set_layer(self, layer: int, animate: bool = True) -> None:
        layer = max(1, min(layer, len(self._layers))) if self._layers else 1
        if layer == self._layer:
            return
        if animate and not reduced_motion() and self.isVisible():
            self._from, self._t_change = self._layer, time.monotonic()
            self._timer.start(FRAME_MS)
        else:
            self._from = None
        self._layer = layer
        self.update()

    def showEvent(self, event) -> None:  # noqa: N802 - the shimmer plays only while shown
        if not reduced_motion():
            self._timer.start(SHIMMER_MS)
        super().showEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def _tick(self) -> None:
        if self._from is not None and time.monotonic() - self._t_change > LAYER_MS / 1000 + 0.05:
            self._from = None
            self._timer.start(SHIMMER_MS)  # back to the slow shimmer
        self.update()

    def _cell_at(self, layer: int, r: int, c: int) -> str:
        rows = self._layers[layer - 1] if 1 <= layer <= len(self._layers) else []
        return rows[r][c] if r < len(rows) and c < len(rows[r]) else "."

    def cell_name(self, pos) -> str:
        """The block under `pos` (widget coordinates): this layer's, or the
        layer below's as "<name> (camada N)" where this layer is air."""
        c = int((pos.x() - 8) // self._cell) if self._cell else -1
        r = int((pos.y() - 8) // self._cell) if self._cell else -1
        if not (0 <= r < self._rows and 0 <= c < self._cols):
            return ""
        ch = self._cell_at(self._layer, r, c)
        if ch in self._names:
            return self._names[ch]
        below = self._cell_at(self._layer - 1, r, c)
        if below in self._names and self._layer > 1:
            return f"{self._names[below]} ({ui(self._lang, 'guide_layer_caps').lower()} {self._layer - 1})"
        return ""

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        name = self.cell_name(event.position())
        if name:
            QToolTip.showText(event.globalPosition().toPoint(), plain_tip(name), self)
        else:
            QToolTip.hideText()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        QToolTip.hideText()
        super().leaveEvent(event)

    def _draw_cell(self, p: QPainter, rect: QRectF, ch: str, below: str, alpha: float, shimmer: float) -> None:
        if alpha <= 0.01:
            return
        radius = max(2.0, self._cell * 0.22)
        p.setPen(Qt.PenStyle.NoPen)
        if ch in self._colors:
            col = self._colors[ch].lighter(100 + round(shimmer * 100))
            p.setBrush(QBrush(_alpha(col, 0.28 * alpha)))
            p.drawRoundedRect(rect.adjusted(-2, -2, 2, 2), radius + 2, radius + 2)  # the glow
            p.setBrush(QBrush(_alpha(col, 0.95 * alpha)))
            p.drawRoundedRect(rect, radius, radius)
            top = QLinearGradient(rect.topLeft(), rect.bottomLeft())
            top.setColorAt(0.0, _alpha("#FFFFFF", 0.22 * alpha))
            top.setColorAt(0.5, _alpha("#FFFFFF", 0.0))
            p.setBrush(QBrush(top))
            p.drawRoundedRect(rect, radius, radius)
        elif below in self._colors:
            p.setBrush(QBrush(_alpha(self._colors[below], 0.20 * alpha)))
            p.drawRoundedRect(rect, radius, radius)
        else:
            p.setBrush(QBrush(_alpha("#FFFFFF", (0.028 + 0.02 * shimmer) * alpha)))
            p.drawRoundedRect(rect, radius, radius)

    def paintEvent(self, event) -> None:  # noqa: N802
        if not self._layers:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        t = time.monotonic() - self._t0
        plate = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(_alpha("#FFFFFF", 0.035)))
        p.drawRoundedRect(plate, 14, 14)
        cell = self._cell
        gap = max(1.0, cell * 0.12)
        cx, cy = (self._cols - 1) / 2, (self._rows - 1) / 2
        max_dist = math.hypot(cx, cy) or 1.0
        shimmer_on = self._timer.isActive() and not reduced_motion()
        progress = (time.monotonic() - self._t_change) * 1000 / LAYER_MS if self._from is not None else 1.0
        for r in range(self._rows):
            for c in range(self._cols):
                rect = QRectF(8 + c * cell + gap / 2, 8 + r * cell + gap / 2, cell - gap, cell - gap)
                shimmer = 0.06 * math.sin(1.6 * t + 0.9 * c + 0.6 * r) if shimmer_on else 0.0
                ch, below = self._cell_at(self._layer, r, c), self._cell_at(self._layer - 1, r, c)
                if self._from is None:
                    self._draw_cell(p, rect, ch, below, 1.0, shimmer)
                    continue
                delay = math.hypot(c - cx, r - cy) / max_dist * 0.35  # the ripple: the centre first
                a = _smooth((progress - delay) / 0.65)
                old_ch, old_below = self._cell_at(self._from, r, c), self._cell_at(self._from - 1, r, c)
                self._draw_cell(p, rect, old_ch, old_below, 1.0 - a, shimmer)
                self._draw_cell(p, rect, ch, below, a, shimmer)
        p.end()


# --------------------------------------------------------------------------- #
# Chips, buttons, the ripple layer
# --------------------------------------------------------------------------- #
def _drawn_part(img: QImage) -> QImage:
    """The icon without its transparent margin: the owner's crops are 60x60
    with the block drawn as the inventory shows it - a slab in the lower
    half, a ladder tall and narrow, a torch a few pixels wide. The chip
    draws this part centred, at the size it fits, never stretched."""
    img = img.convertToFormat(QImage.Format.Format_ARGB32)
    w, h = img.width(), img.height()
    if w < 1 or h < 1 or img.bytesPerLine() != w * 4:
        return img
    alpha = bytes(img.constBits())[3::4]  # one byte a pixel, rows end to end
    rows = [y for y in range(h) if max(alpha[y * w:(y + 1) * w]) > 16]
    cols = [x for x in range(w) if max(alpha[x::w]) > 16]
    if not rows or not cols:
        return img
    return img.copy(cols[0], rows[0], cols[-1] - cols[0] + 1, rows[-1] - rows[0] + 1)


def fit_icon(icon: QPixmap, side: int, ratio: float = 1.0) -> QPixmap:
    """`icon` (its drawn part) on a transparent `side` x `side` square, as
    large as it fits with its own proportions, centred - a cube fills the
    square, a slab is a wide bar across its middle, a torch a thin stick.
    Drawn at `ratio` pixels a point so a HiDPI screen gets a sharp one."""
    ratio = max(1.0, float(ratio or 1.0))
    px = max(1, int(round(side * ratio)))
    out = QPixmap(px, px)
    out.fill(Qt.GlobalColor.transparent)
    if not icon.isNull():
        scaled = icon.scaled(px, px, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        p = QPainter(out)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawPixmap((px - scaled.width()) // 2, (px - scaled.height()) // 2, scaled)
        p.end()
    out.setDevicePixelRatio(ratio)
    return out


class _Assets:
    """The Build pane's pictures for the run (client/build_assets.py keeps the
    bytes in main.py; here they are decoded as needed): `icons` block id ->
    QPixmap, `shots` (guide id, name) -> JPEG bytes, decoded into a few
    QImages at a time (a 1280 px picture is ~3.4 MB decoded; the bytes are
    ~120 KB). Shared by the window's pane and the in-game pane. A picture
    that doesn't decode is dropped."""

    ICON_PX = 22
    MAX_SHOTS = 128     # bytes kept: a few builds of 5-12 layers plus their angles, ~16 MB at most
    MAX_DECODED = 6     # QImages kept: the step on screen and its neighbours

    def __init__(self) -> None:
        self.icons: dict[str, QPixmap] = {}
        self.shots: dict[tuple[str, str], bytes] = {}
        self._decoded: dict[tuple[str, str], QImage] = {}

    @staticmethod
    def _bytes(data) -> bytes | None:
        if isinstance(data, str):
            try:
                return base64.b64decode(data, validate=True)
            except (ValueError, TypeError):
                return None
        return bytes(data) if isinstance(data, (bytes, bytearray)) else None

    def put_icons(self, icons: dict) -> list[str]:
        """{block id: base64 PNG} -> the ids that are new here (for a refresh)."""
        done: list[str] = []
        for bid, data in (icons or {}).items():
            if not isinstance(bid, str) or block_id(bid) != bid or bid in self.icons:
                continue
            raw = self._bytes(data)
            if not raw:
                continue
            img = QImage.fromData(raw)
            if img.isNull():
                continue
            self.icons[bid] = QPixmap.fromImage(_drawn_part(img))
            done.append(bid)
        return done

    def put_shots(self, guide_id: str, shots: dict) -> list[str]:
        """{name: base64 JPEG} of one build -> the names that are new here."""
        done: list[str] = []
        if not guide_id:
            return done
        for name, data in (shots or {}).items():
            if not isinstance(name, str) or not valid_shot(guide_id, name) or (guide_id, name) in self.shots:
                continue
            raw = self._bytes(data)
            if not raw or QImage.fromData(raw).isNull():
                continue
            if len(self.shots) >= self.MAX_SHOTS:  # the other builds' shots go first; this build keeps its own
                for key in [k for k in self.shots if k[0] != guide_id]:
                    del self.shots[key]
                    self._decoded.pop(key, None)
                if len(self.shots) >= self.MAX_SHOTS:
                    self.shots.clear()
                    self._decoded.clear()
            self.shots[(guide_id, name)] = raw
            done.append(name)
        return done

    def take_message_shot(self, msg: dict) -> list[str]:
        """The `shot` inside a `guide` message: into the cache before the pane shows the step."""
        shot = msg.get("shot") if isinstance(msg, dict) else None
        if isinstance(shot, dict) and shot.get("image"):
            return self.put_shots(str(msg.get("id") or ""), {str(shot.get("name") or ""): shot["image"]})
        return []

    def icon(self, block) -> QPixmap | None:
        return self.icons.get(block_id(block))

    def shot_bytes(self, guide_id: str | None, name: str) -> bytes | None:
        return self.shots.get((guide_id or "", name)) if guide_id else None

    def shot(self, guide_id: str | None, name: str) -> QImage | None:
        key = (guide_id or "", name)
        raw = self.shots.get(key) if guide_id else None
        if raw is None:
            return None
        img = self._decoded.get(key)
        if img is None:
            img = QImage.fromData(raw)
            if img.isNull():
                self.shots.pop(key, None)
                return None
            if len(self._decoded) >= self.MAX_DECODED:
                self._decoded.clear()
            self._decoded[key] = img
        return img

    def layer_shot(self, guide_id: str | None, layer: int) -> QImage | None:
        return self.shot(guide_id, f"layer_{int(layer)}")

    def clear(self) -> None:
        self.icons.clear()
        self.shots.clear()
        self._decoded.clear()


ASSETS = _Assets()


class _Shot(QWidget):
    """The step's real screenshot: the picture fitted to the pane's width,
    rounded, with a thin light rim - the look of the in-game pane's picture.
    Hidden when the step has none (the grid alone, as before)."""

    RADIUS = 12

    def __init__(self) -> None:
        super().__init__()
        self.image = QImage()
        self._scaled: QPixmap | None = None
        self._scaled_for = QSize()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(10)

    def set_image(self, image: QImage | None) -> None:
        self.image = image if image is not None else QImage()
        self._scaled = None
        self.setVisible(not self.image.isNull())
        self._fit()
        self.update()

    def _fit(self) -> None:
        if self.image.isNull() or self.width() < 20:
            return
        h = int(round(self.width() * self.image.height() / max(1, self.image.width())))
        if h != self.height():
            self.setFixedHeight(max(10, h))

    def resizeEvent(self, event) -> None:  # noqa: N802
        self._fit()
        super().resizeEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        if self.image.isNull():
            return
        box = self.rect()
        if self._scaled is None or self._scaled_for != box.size():
            self._scaled = QPixmap.fromImage(self.image.scaled(box.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                                               Qt.TransformationMode.SmoothTransformation))
            self._scaled_for = box.size()
        pm = self._scaled
        target = QRect(box.x() + (box.width() - pm.width()) // 2, box.y() + (box.height() - pm.height()) // 2,
                       pm.width(), pm.height())
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        path = QPainterPath()
        path.addRoundedRect(QRectF(target), self.RADIUS, self.RADIUS)
        p.setClipPath(path)
        p.drawPixmap(target, pm)
        p.setClipping(False)
        p.setPen(QPen(_alpha("#FFFFFF", 0.10), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(target).adjusted(0.5, 0.5, -0.5, -0.5), self.RADIUS, self.RADIUS)
        p.end()


class _ElideLabel(PlainLabel):
    """A label that shortens its text with an ellipsis instead of widening its
    row (the chips must never push the pane wider than the window)."""

    def __init__(self, size: int, weight: int = 400, color: str = TEXT) -> None:
        super().__init__()
        self._full = ""
        self.setStyleSheet(f"font-size: {size}px; font-weight: {weight}; color: {color};")
        self.setMinimumWidth(24)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    def set_full(self, text: str) -> None:
        self._full = text
        self.setToolTip(plain_tip(text))
        self._elide()

    def resizeEvent(self, event) -> None:  # noqa: N802
        self._elide()
        super().resizeEvent(event)

    def _elide(self) -> None:
        metrics = self.fontMetrics()
        self.setText(metrics.elidedText(self._full, Qt.TextElideMode.ElideRight, max(10, self.width() - 2)))


class _Chip(QFrame):
    """One material, a glass row: the block's icon (the owner's inventory crop,
    server/build_guides/icons) - or its colour while there is none - and its
    name on the left; on the right this layer's count over what is left of
    the total."""

    def __init__(self) -> None:
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setFixedHeight(46)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 5, 14, 5)
        row.setSpacing(10)
        self.swatch = PlainLabel()
        self.swatch.setFixedSize(_Assets.ICON_PX, _Assets.ICON_PX)
        self.swatch.setAlignment(Qt.AlignmentFlag.AlignCenter)  # the icon sits in the middle of its square, its own shape
        row.addWidget(self.swatch, 0, Qt.AlignmentFlag.AlignVCenter)
        self.name = _ElideLabel(13, 600)
        row.addWidget(self.name, 1)
        col = QVBoxLayout()
        col.setSpacing(0)
        self.here = _label(size=12, weight=600)
        themes.styled(self.here, self._here_css)
        self.here.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.left = _label(size=11, color=TEXT_2)
        self.left.setAlignment(Qt.AlignmentFlag.AlignRight)
        col.addWidget(self.here)
        col.addWidget(self.left)
        row.addLayout(col, 0)
        self._color = QColor(TEXT_3)
        self._dim = False
        self.block = ""

    def _here_css(self) -> str:
        return f"font-size: 12px; font-weight: 600; color: {TEXT_3 if getattr(self, '_dim', False) else tokens.ACCENT};"

    def set_material(self, m: dict, color: QColor, lang: str) -> None:
        self._color = color
        here, left, total = int(m.get("layer") or 0), int(m.get("left") or 0), int(m.get("total") or 0)
        self._dim = here == 0
        self.block = str(m.get("block") or "")
        self.name.set_full(str(m.get("name") or m.get("block") or m.get("char") or ""))
        self.here.setText(ui(lang, "guide_this_layer", n=here))
        self.left.setText(ui(lang, "guide_all_placed", total=total) if left <= 0
                          else ui(lang, "guide_left", left=left, total=total))
        self.refresh_icon()
        self.name.setStyleSheet(f"font-size: 13px; font-weight: 600; color: {TEXT_3 if self._dim else TEXT};")
        self.here.setStyleSheet(self._here_css())
        self.left.setStyleSheet(f"font-size: 11px; color: {TEXT_3 if self._dim else TEXT_2};")
        self.update()

    def refresh_icon(self) -> None:
        """The block's icon when the cache has it (now, or once it lands),
        else the colour square - dimmed with the row."""
        icon = ASSETS.icon(self.block)
        if icon is not None:
            self.swatch.setStyleSheet("background: transparent; border: none;")
            self.swatch.setPixmap(fit_icon(icon, _Assets.ICON_PX, self.devicePixelRatioF()))
            effect = QGraphicsOpacityEffect(self.swatch)
            effect.setOpacity(0.45 if self._dim else 1.0)
            self.swatch.setGraphicsEffect(effect)
            return
        self.swatch.setGraphicsEffect(None)
        self.swatch.setPixmap(QPixmap())
        swatch = _alpha(self._color, 0.45 if self._dim else 1.0)
        self.swatch.setStyleSheet(f"background: rgba({swatch.red()}, {swatch.green()}, {swatch.blue()}, {swatch.alphaF():.2f});"
                                  f" border-radius: 5px; border: 1px solid {self._color.lighter(135).name()};"
                                  f" margin: 3px;")

    def paintEvent(self, event) -> None:  # noqa: N802 - a glass chip, no hard border
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(_alpha("#FFFFFF", 0.045)))
        p.drawRoundedRect(rect, 11, 11)
        sheen = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        sheen.setColorAt(0.0, _alpha("#FFFFFF", 0.05))
        sheen.setColorAt(0.6, _alpha("#FFFFFF", 0.0))
        p.setBrush(QBrush(sheen))
        p.drawRoundedRect(rect, 11, 11)
        if not self._dim:
            p.setPen(QPen(QBrush(_alpha(self._color, 0.35)), 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(rect, 11, 11)
        p.end()


class RoundButton(QPushButton):
    """A round glass button with a stroke icon (back / next / close)."""

    ripple_shape = (2, None)

    def __init__(self, icon: str, size: int = 48) -> None:
        super().__init__()
        self._icon = icon
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFlat(True)
        self.setStyleSheet("background: transparent; border: none;")
        self._hover = False
        self._player = anim_icons.HoverPlayer(self, icon, self.update)  # the icon moves once per hover

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        on = self.isEnabled()
        p.setOpacity(1.0 if on else 0.35)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(_alpha("#FFFFFF", 0.10 if (self._hover and on) else 0.06)))
        p.drawEllipse(rect)
        p.setPen(QPen(_rim(rect), 1.3))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setOpacity((0.9 if self._hover else 0.6) if on else 0.25)
        p.drawEllipse(rect)
        p.setOpacity(1.0 if on else 0.4)
        n = round(rect.width() * 0.42)
        pix = line_icon(self._icon, TEXT, n, self._player.frame).pixmap(n, n)
        p.drawPixmap(QPointF(rect.center().x() - n / 2, rect.center().y() - n / 2), pix)
        p.end()


class _RippleLayer(QWidget):
    """Rings that spread from the small orb across the pane when a voice
    command lands - the orb's own ripple, on the glass. Mouse-transparent,
    over the content."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._origin = QPointF(0, 0)
        self._t0: float | None = None
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._tick)

    def start(self, origin: QPointF) -> None:
        if reduced_motion() or not self.isVisible():
            return
        self._origin, self._t0 = origin, time.monotonic()
        self.raise_()
        self._timer.start(FRAME_MS)

    @property
    def alive(self) -> bool:
        return self._t0 is not None

    def _tick(self) -> None:
        if self._t0 is not None and (time.monotonic() - self._t0) * 1000 > RIPPLE_MS:
            self._t0 = None
            self._timer.stop()
        self.update()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._t0 = None
        self._timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        if self._t0 is None:
            return
        u = _clamp((time.monotonic() - self._t0) * 1000 / RIPPLE_MS)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        reach = math.hypot(self.width(), self.height())
        brush = _rim(QRectF(self.rect()))
        p.setBrush(Qt.BrushStyle.NoBrush)
        for lag, weight in ((0.0, 1.0), (0.14, 0.55)):
            v = _clamp((u - lag) / (1.0 - lag))
            if v <= 0.0:
                continue
            r = _ease_out(v) * reach
            pen = QPen(brush, 2.0 + 10.0 * (1.0 - v))
            p.setPen(pen)
            p.setOpacity(0.45 * weight * (1.0 - v))
            p.drawEllipse(self._origin, r, r)
        p.end()


class _BuildRow(QPushButton):
    """One build in the list page: its name and size, a glass row to click."""

    ripple_shape = (0, 14)

    def __init__(self, build: dict, lang: str) -> None:
        super().__init__()
        self.guide_id = str(build.get("id") or "")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(58)
        self.setStyleSheet("background: transparent; border: none; text-align: left;")
        col = QVBoxLayout(self)
        col.setContentsMargins(16, 9, 16, 9)
        col.setSpacing(2)
        name = _label(str(build.get("name") or self.guide_id), size=15, weight=600)
        size = build.get("size") if isinstance(build.get("size"), dict) else {}
        sub = _label(ui(lang, "guide_list_sub", n=int(build.get("layers") or 0), x=size.get("x", "?"),
                        y=size.get("y", "?"), z=size.get("z", "?")), size=12, color=TEXT_2)
        for lab in (name, sub):
            lab.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            col.addWidget(lab)
        self._hover = False

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(_alpha("#FFFFFF", 0.085 if self._hover else 0.05)))
        p.drawRoundedRect(rect, 14, 14)
        p.setOpacity(0.55 if self._hover else 0.25)
        p.setPen(QPen(_rim(rect), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(rect, 14, 14)
        p.setOpacity(1.0)
        n = 14
        p.drawPixmap(QPointF(rect.right() - 26, rect.center().y() - n / 2),
                     line_icon("chevron_right", TEXT_2, n).pixmap(n, n))
        p.end()


# --------------------------------------------------------------------------- #
# The guide's keeper (no widget: the window shows no pane since 2026-12-01)
# --------------------------------------------------------------------------- #
class GuideKeeper(QObject):
    """The build guide's one state (build, layer, listing), in memory.
    `apply()` takes the server's `guide` message; the chat's live build card
    (client/gui/build_card.py) and the in-game pane (client/gui/game_pane.py)
    show it, and their buttons and keys move it without a turn. Owner
    2026-12-01: the main window has no pane - everything visual is in the
    chat - so the morph and the window's BuildPane are gone; the keeper's
    API (state, step, go, close_guide, guide_assets, the signals) is what
    the GuideMorph had."""
    state_changed = Signal(str, int, bool)  # guide id ("" when none), layer, listing
    open_requested = Signal(str)  # a build clicked in the list: main.py fetches it and sends `open`
    closed = Signal(bool)  # the guide closed (True = the last layer was finished)
    finished = Signal(str, str)  # the last layer was finished: guide id, name (the in-game pane shows the front shot)
    view_changed = Signal()  # anything the card shows changed (layer, list, error, an icon or a shot)
    spoken = Signal()  # a voice command moved it (the card's small pulse)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.guide_id: str | None = None
        self.name = ""
        self.layer = 0
        self.total = 0
        self.build: dict | None = None
        self.materials_by_layer: list[list[dict]] = []
        self.hints: list[str] = []
        self.listing = False
        self.builds: list[dict] = []  # the list's builds while listing
        self.error = ""  # the list's fetch error, or a failed open
        self.loading = ""  # the id of a build clicked in the list, until it opens
        self.game = ""

    # ---- state --------------------------------------------------------------
    @property
    def active(self) -> bool:
        """Something to show: a build, or the list."""
        return self.build is not None or self.listing

    def state(self) -> dict:
        """What the next turn_start.guide should say."""
        if self.guide_id and self.build is not None:
            return {"id": self.guide_id, "layer": self.layer}
        if self.listing:
            return {"list": True}
        return {}

    def set_game(self, game: str | None) -> None:
        self.game = game or ""

    def materials(self, layer: int | None = None) -> list[dict]:
        """One row per block for `layer` (default: the one showing), this layer's blocks first."""
        layer = self.layer if layer is None else layer
        rows = self.materials_by_layer[layer - 1] if 0 < layer <= len(self.materials_by_layer) else []
        return card_order(merge_materials(rows))

    def hint(self, layer: int | None = None) -> str:
        layer = self.layer if layer is None else layer
        return self.hints[layer - 1] if 0 < layer <= len(self.hints) else ""

    def shot(self) -> QImage | None:
        return ASSETS.layer_shot(self.guide_id, self.layer) if self.guide_id else None

    def _emit_state(self) -> None:
        self.state_changed.emit(self.guide_id or "", self.layer if self.guide_id else 0,
                                bool(self.listing and not self.guide_id))

    # ---- the guide messages -------------------------------------------------
    def apply(self, msg: dict) -> None:
        """A `guide` message (server/build_guide.py `message()`, or main.py's
        REST click-open in the same shape): open / layer / close / list, plus
        the UI-only `error` and `step` (a word heard on the PC)."""
        action = str(msg.get("action") or "")
        said = str(msg.get("command") or "") not in ("", "click")
        if action in ("open", "layer"):
            ASSETS.take_message_shot(msg)  # the step's real screenshot rides with the message
        if action == "open":
            build = msg.get("build")
            if not isinstance(build, dict):
                return
            self.guide_id = str(msg.get("id") or build.get("id") or "")
            self.name = str(msg.get("name") or self.guide_id)
            self.build = build
            self.listing, self.builds, self.error, self.loading = False, [], "", ""
            by_layer = msg.get("materials_by_layer")
            self.materials_by_layer = [list(m) for m in by_layer] if isinstance(by_layer, list) else []
            hints = msg.get("hints")
            self.hints = [str(h or "") for h in hints] if isinstance(hints, list) else []
            self.total = int(msg.get("layers") or len(layer_rows(build)) or 1)
            self.layer = max(1, min(int(msg.get("layer") or 1), self.total))
            if not self.materials_by_layer and isinstance(msg.get("materials"), list):
                self.materials_by_layer = [list(msg["materials"])] * self.total
        elif action == "layer":
            if self.build is None or str(msg.get("id") or self.guide_id) != self.guide_id:
                return
            self.layer = max(1, min(int(msg.get("layer") or self.layer), self.total))
        elif action == "step":
            # A word heard on the PC (client/voice_commands.py, listening mode
            # on): "próxima" / "volta" said alone - moves as the keys do; `step()`
            # emits the state itself.
            if self.build is None:
                return
            try:
                delta = int(msg.get("delta") or 0)
            except (TypeError, ValueError):
                delta = 0
            if delta:
                self.step(1 if delta > 0 else -1)
            if said:
                self.spoken.emit()
            return
        elif action == "close":
            if self.active:
                self.close_guide(bool(msg.get("done")))  # emits the state itself
            return
        elif action == "list":
            builds = msg.get("builds")
            self.guide_id, self.build, self.layer, self.total = None, None, 0, 0
            self.materials_by_layer, self.hints = [], []
            self.listing, self.loading = True, ""
            self.builds = [b for b in (builds if isinstance(builds, list) else []) if isinstance(b, dict)]
            self.error = str(msg.get("error") or "")
            if msg.get("game"):
                self.game = str(msg["game"])
        elif action == "error":
            self.error, self.loading = str(msg.get("error") or "?"), ""
            self.view_changed.emit()
            return  # nothing moved
        else:
            return
        self.view_changed.emit()
        if said:
            self.spoken.emit()
        self._emit_state()

    def guide_assets(self, msg: dict) -> None:
        """A `guide_assets` message (main.py, client/build_assets.py): icons
        and shots into the shared cache; the card redraws when the step on
        screen gains its picture or an icon."""
        icons = ASSETS.put_icons(msg.get("icons") if isinstance(msg.get("icons"), dict) else {})
        gid = str(msg.get("id") or "")
        shots = ASSETS.put_shots(gid, msg.get("shots") if isinstance(msg.get("shots"), dict) else {})
        if self.build is None:
            return
        if icons or (shots and gid == self.guide_id and f"layer_{self.layer}" in shots):
            self.view_changed.emit()

    def request_open(self, guide_id: str) -> None:
        """A build clicked in the list: main.py fetches it and sends `open`."""
        self.loading, self.error = guide_id, ""
        self.view_changed.emit()
        self.open_requested.emit(guide_id)

    # ---- the buttons and keys ----------------------------------------------
    def step(self, delta: int) -> None:
        """Next / back without a turn. Next on the last layer finishes the
        build and closes the guide, as the server's own rule does."""
        if self.build is None:
            return
        target = self.layer + delta
        if target > self.total:
            self.close_guide(True)
            return
        if target < 1:
            return
        self.layer = target
        self.view_changed.emit()
        self._emit_state()

    def go(self, layer: int) -> None:
        if self.build is None or not 1 <= layer <= self.total:
            return
        self.layer = layer
        self.view_changed.emit()
        self._emit_state()

    def handle_key(self, event) -> bool:
        """The window's keys while the guide is open: arrows / PageUp /
        PageDown move, Home / End jump, 1-9 jump, Esc closes. True when used."""
        if not self.active:
            return False
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.close_guide(False)
            return True
        if self.build is None:
            return False
        if key in (Qt.Key.Key_Right, Qt.Key.Key_PageDown):
            self.step(1)
            return True
        if key in (Qt.Key.Key_Left, Qt.Key.Key_PageUp):
            self.step(-1)
            return True
        if key == Qt.Key.Key_Home:
            self.go(1)
            return True
        if key == Qt.Key.Key_End:
            self.go(self.total)
            return True
        if Qt.Key.Key_1 <= key <= Qt.Key.Key_9:
            self.go(key - Qt.Key.Key_0)
            return True
        return False

    def close_guide(self, done: bool = False) -> None:
        if not self.active:
            return
        if done and self.guide_id:
            self.finished.emit(self.guide_id, self.name)
        self.guide_id, self.build, self.layer, self.total, self.listing = None, None, 0, 0, False
        self.materials_by_layer, self.hints, self.builds, self.error, self.loading = [], [], [], "", ""
        self._emit_state()
        self.view_changed.emit()
        self.closed.emit(done)
