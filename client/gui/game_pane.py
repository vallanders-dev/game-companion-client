"""client/gui/game_pane.py — the in-game pane: what Ombri answers visually, in
one small window that grows out of the in-game orb, so the player never
leaves the game (the owner's brief, docs/agents/arena_handoff.md 2026-11-24;
visual pane PR 2 of 4).

What is here
- `GamePane`: a second top-level window with exactly the orb's behaviour
  (client/gui/overlay.py: frameless, translucent, topmost, no taskbar entry,
  never activates - WS_EX_NOACTIVATE - click-through with the orb on Scroll
  Lock, the recordings setting, topmost re-asserted every second). Closed, it
  is hidden and the orb is as always. Opening is a quick scale and fade (owner
  2026-11-27, picked from four mock-ups): the whole pane, content and all,
  grows from 94% to full size out of the orb's spot while it fades in,
  OPEN_MS; closing shrinks it to 96% and fades it out, CLOSE_MS, before the
  real orb is shown again (`pane_motion()`; the content is drawn from one
  snapshot while it moves). Flat look (`paint_flat`: one fill, a hairline -
  owner 2026-11-26). The orb window hides the
  moment the drop forms and comes back where the pane's small orb was.
- Picture-in-picture, small: 1/20 of the screen area by default (430x242 on
  1920x1080, 16:9), resized from the corner away from the orb between 1/40
  and 1/8 of the area; dragged exactly like the orb (the orb comes back where
  the pane was left). Size and orb position are remembered on the player's
  PC (client/gui/pane_store.py), nothing else.
- Two contents, what exists today: the layer guide (`_GuideView`: the same
  `LayerGrid` as the window's Build pane, this layer's materials, the hint)
  and a plain picture (`_ImageView`: the image the server sent, filling the
  whole pane, the header's buttons and title floating on it on solid plates,
  the site and creator, a button to the source page). One state: the guide
  here is the window's keeper's - `GuideKeeper` keeps it, this pane
  follows (`follow_guide`), and its own buttons ask the keeper (`guide_step`,
  `guide_close_requested`). The pictures come in a `visual` message (PR 3
  sends it; the shape is in the handoff); "pin" keeps one up while they build
  and after a restart.
- Buttons for when the cursor is free (Esc, the inventory, the click-through
  key): back / next, pin, an arrow back to the orb (the pane folds, its
  content is kept; a click on the orb or "show" brings it back), close.
  Voice is the main control in game: the pane's state goes up to main.py
  (`state_changed` -> "pane_state:" -> turn_start.visual) so the server's
  matcher can act on "outra", "essa", "fecha" with the pane in mind.
- Every picture shown here is also in the chat (`visual_shown` -> a card
  with its thumbnail and source): the pane is a view of the conversation.
- Motion: client/gui/motion.py `enabled()` and build_pane's reduced motion
  (both make every move a plain fade, FADE_MS, at full size); animate only on a change, then stop;
  no timers while idle (the small orb's own timer runs only while it
  listens, thinks or speaks).
- Contextual hints (client/gui/hints.py, owner 2026-11-24): the first time
  pictures open here, the first guide step, the first pin - one text line
  over the content, fading on its own, "não mostrar de novo" tick, at most
  a few times per hint id (remembered in hints.json next to pane.json).
- True exclusive fullscreen hides any window: `fullscreen_exclusive()` asks
  Windows once when the pane opens and the pane says so upward
  (`hidden_by_fullscreen`, once per run) so main.py can tell the player
  instead of failing silently.
- The real screenshots (PR 3b, server/build_shots.py): a guide step whose
  picture the pane has (build_pane.ASSETS, fed by the `guide` message's
  `shot` and main.py's `guide_assets`) shows it where the grid was - the
  small pane has room for one of the two, and the owner's screenshot of the
  layer says more than the grid; the grid stays for a step without one.
  When the last layer is finished (`show_finished`, the keeper's
  `finished`), the pane shows the finished build's front shot as a
  picture ("CONSTRUÇÃO PRONTA"), pinnable like any other. Library pictures
  with real shots come as three items (front, side, back) that share a
  title: the caps line names the angle (`view`).
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import math
import sys
import time
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QCursor, QFont, QFontMetricsF, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton, QStackedWidget, QWidget

from client import video_player
from client.gui.plain import PlainLabel, plain_tip
from client.gui import chat_view, hints as hints_mod, indicator, motion, pane_store, working
from client.gui import overlay as ov
from client.gui.build_pane import (ASSETS, FADE_MS, FRAME_MS, GLASS,
                                   RoundButton, _alpha, _RippleLayer, block_colors, card_order,
                                   layer_rows, merge_materials,
                                   reduced_motion)
from client.gui.fonts import BODY_FAMILY, HEADING_FAMILY
from client.gui.orb import draw_sphere, state_color
from client.gui.plan_grid import PlanGrid
from client.gui.shadow import HEAD_CY, HEAD_RX, HEAD_RY
from client.gui.ui_texts import ui
from client.gui import themes, tokens
from client.gui.widgets import ALERT, TEXT, TEXT_2, TEXT_3, _label, line_icon

DEFAULT_AREA = 1 / 20   # of the screen's area (owner: "we don't want to occupy a large space")
MIN_AREA = 1 / 40
MAX_AREA = 1 / 8
ASPECT = 16 / 9
# What 1/20 of a 1080p screen gives. A smaller screen (1366x768, or 1080p at 150 %) gave 286x160, where a build guide lost
# its layer line, its description and all but one material (2026-12-27): never smaller by itself, and a guide or the list
# of builds not by hand either. A picture can still be dragged down to MIN_AREA.
PANE_FLOOR = QSize(429, 241)
MIN_ASPECT, MAX_ASPECT = 1.0, 2.4
MARGIN = 16        # transparent room around the glass for its glow, inside the window
PAD = 10           # the content's inset from the glass edge
HEADER_H = 36
ORB_SLOT = 28      # the small live orb's box
BTN = 26
GRIP = 18          # the resize corner
RADIUS = 18        # the glass corners (the window's Build pane uses 24 on a bigger shape)
# The flat look (owner 2026-11-26: "no gradients on the buttons and the border", minimal): one
# surface colour, a one-pixel hairline, solid dark plates for what sits on a picture. No glow,
# no sheen, no neon rim on this pane (the window's Build pane keeps paint_glass).
SURFACE = GLASS
HAIRLINE = "#FFFFFF"
HAIRLINE_A = 0.12
PLATE = "#0B0D12"
PLATE_A = 0.72
PLATE_HOVER = "#262A33"
PLATE_R = 8        # a plate's corners (the text plates; the buttons are circles)
PLATE_PAD = 8      # the text's inset inside its plate
# The open / close (owner 2026-11-27: "quick scale and fade", the in-app mock-up's option 2)
OPEN_MS = motion.PANE_OPEN
CLOSE_MS = motion.PANE_CLOSE
OPEN_FROM = 0.94   # the scale an open starts at
CLOSE_TO = 0.96    # the scale a close ends at
# A YouTube video (client/video_player.py; owner 2026-12-03): a 16:9 screen with our controls
# under it - nothing of ours on the player (YouTube's terms), and at least 200 px tall.
VIDEO_MIN_W = 400
VIDEO_MIN_W_PORTRAIT = 280   # a Short (9:16): narrow, but the controls row still fits
VIDEO_PORTRAIT_MAX_H = 0.72  # a portrait pane is at most this share of the screen's height
VIDEO_CONTROLS_H = 34
VIDEO_WARM_MS = 4000  # after the app starts: Edge starts hidden (video_player.warm)
VIDEO_POLL_MS = 250
SONG_WAIT_S = 6.0      # "play X": how long Ombri waits for YouTube to start it before saying it is loading
SONG_CLOSE_MS = 2500   # a song that ended: the pane goes by itself
VOLUME_STEP = 0.2
SEEK_STEP = 10    # the -10 s / +10 s buttons
BUSY_STATES = ("ouvindo", "pensando", "pesquisando", "falando")  # the video waits while Ombri works


def pane_motion(phase: str, ms: float, reduced: bool = False) -> tuple[float, float]:
    """(scale, opacity) of the whole pane `ms` into `phase`, about the orb's
    spot. Open: ease-out from OPEN_FROM and transparent; close: ease-in to
    CLOSE_TO and transparent. Reduced motion: a plain fade at full size."""
    if phase == "open":
        return 1.0, 1.0
    if phase == "closed":
        return 1.0, 0.0
    if reduced:
        u = _clamp(ms / FADE_MS)
        return 1.0, (u if phase == "opening" else 1.0 - u)
    if phase == "opening":
        u = _clamp(ms / OPEN_MS)
        e = 1.0 - (1.0 - u) ** 3  # ease-out: fast start, soft landing
        return OPEN_FROM + (1.0 - OPEN_FROM) * e, e
    u = _clamp(ms / CLOSE_MS)
    e = u * u  # ease-in: leaves gently, gone fast
    return 1.0 - (1.0 - CLOSE_TO) * e, 1.0 - e
QUERY_MAX = 120
STYLE_MAX = 8
MAX_ITEMS = 12
SPIN_STATES = ("ouvindo", "pensando", "pesquisando", "falando")

MAX_ALTS = 4  # other search results a refused video gives way to (results first, 2026-12-18)
_fullscreen_probe = None  # a test sets a callable; None asks Windows
_told_fullscreen = False


# --------------------------------------------------------------------------- #
# Geometry
# --------------------------------------------------------------------------- #
def pane_size_for(screen: QSize, fraction: float = DEFAULT_AREA) -> QSize:
    """A 16:9 pane covering `fraction` of the screen's area."""
    area = max(1, screen.width() * screen.height()) * fraction
    w = math.sqrt(area * ASPECT)
    return with_floor(QSize(int(round(w)), int(round(w / ASPECT))), screen)


def with_floor(size: QSize, screen: QSize) -> QSize:
    """At least PANE_FLOOR, and never past the screen."""
    return size.expandedTo(PANE_FLOOR).boundedTo(QSize(screen.width() - 2 * MARGIN, screen.height() - 2 * MARGIN))


def clamp_pane_size(w: int, h: int, screen: QSize) -> QSize:
    """Between 1/40 and 1/8 of the screen's area, an aspect between 1:1 and
    2.4:1, and inside the screen with the glow's margin."""
    w, h = max(1.0, float(w)), max(1.0, float(h))
    aspect = w / h
    if aspect < MIN_ASPECT * 0.995:
        h = w / MIN_ASPECT
    elif aspect > MAX_ASPECT * 1.005:
        h = w / MAX_ASPECT
    screen_area = max(1, screen.width() * screen.height())
    area = w * h
    lo, hi = screen_area * MIN_AREA, screen_area * MAX_AREA
    if area < lo * 0.995:  # (half a percent of slack: a rounded size clamps to itself)
        k = math.sqrt(lo / area)
        w, h = w * k, h * k
    elif area > hi * 1.005:
        k = math.sqrt(hi / area)
        w, h = w * k, h * k
    w = min(w, screen.width() - 2 * MARGIN)
    h = min(h, screen.height() - 2 * MARGIN)
    return QSize(int(round(w)), int(round(h)))


def fullscreen_exclusive() -> bool:
    """True when a Direct3D exclusive-fullscreen app owns the display
    (SHQueryUserNotificationState == QUNS_RUNNING_D3D_FULL_SCREEN): no window
    of ours can show over it. Borderless and windowed games say BUSY or
    ACCEPTS_NOTIFICATIONS. Anything odd = False (never a false alarm)."""
    if _fullscreen_probe is not None:
        try:
            return bool(_fullscreen_probe())
        except Exception:  # noqa: BLE001
            return False
    if sys.platform != "win32":
        return False
    try:
        state = ctypes.c_int(0)
        if ctypes.WinDLL("shell32").SHQueryUserNotificationState(ctypes.byref(state)) != 0:
            return False
        return state.value == 3  # QUNS_RUNNING_D3D_FULL_SCREEN
    except (OSError, AttributeError, ValueError):
        return False


def _reduced() -> bool:
    return reduced_motion() or not motion.enabled()


def _elide(label: QLabel, text: str) -> None:
    label.setToolTip(plain_tip(text) if len(text) > 24 else "")
    label.setText(label.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, max(20, label.width() - 2)))


# --------------------------------------------------------------------------- #
# The small live orb in the pane's corner
# --------------------------------------------------------------------------- #
class CalmOrb(QWidget):
    """Ombri in the pane's header: the shadow mascot itself (owner, 2026-12-03:
    the mascot, not the gradient disc); the eyes' calm disc or the sphere when
    that is the picked look. Small, in the pane's header. Its timer runs only while Ombri listens, thinks or
    speaks - at rest nothing moves (owner, 2026-11-05)."""

    def __init__(self, box: int = ORB_SLOT) -> None:
        super().__init__()
        self.setFixedSize(box, box)
        self.state = "idle"
        self._t0 = time.monotonic()
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self.update)

    def set_state(self, state: str) -> None:
        self.state = state
        self._sync_timer()
        self.update()

    def _sync_timer(self) -> None:
        if self.state in SPIN_STATES and self.isVisible() and motion.enabled():
            if not self._timer.isActive():
                self._timer.start(FRAME_MS)
        else:
            self._timer.stop()

    def showEvent(self, event) -> None:  # noqa: N802
        self._sync_timer()
        super().showEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def shape(self) -> tuple[QPointF, float, float]:
        """(centre, rx, ry) of the body inside this widget, where a morph ends."""
        c = QPointF(self.width() / 2, self.height() / 2)
        if indicator.STYLE == "shadow":  # the head: draw_shadow() puts it at HEAD_CY * s, s = box * 0.9
            s = self.width() * 0.9
            return QPointF(c.x(), c.y() + HEAD_CY * s), HEAD_RX * s, HEAD_RY * s
        r = 0.36 * self.width() * 0.92  # the eyes' calm disc; the sphere is drawn alike
        return c, r, r

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QPointF(self.width() / 2, self.height() / 2)
        box = self.width() * 0.92
        t = time.monotonic() - self._t0
        level = 0.5 + 0.5 * math.sin(2 * math.pi * t / motion.LOOP_BEAT)
        if indicator.STYLE == "shadow":  # the mascot itself, not the gradient disc (owner, 2026-12-03)
            indicator.draw(p, c, float(self.width()), self.state, t, level=level)
        elif indicator.custom():
            indicator.draw(p, c, box, self.state, t, level=level, calm=True)
        else:
            draw_sphere(p, c, box * 0.36, state_color(self.state), glow=0.8)
        p.end()


# --------------------------------------------------------------------------- #
# The guide content: the layer grid, the materials, the hint
# --------------------------------------------------------------------------- #
class _MaterialList(QWidget):
    """This layer's materials as short rows: a colour dot, the name, the count
    on this layer and what is left of the total - painted, no widgets, so a
    resize costs nothing. Rows that don't fit end in a "+N"."""

    ROW = 18

    def __init__(self) -> None:
        super().__init__()
        self._rows: list[tuple[QColor, str, int, int, int]] = []
        self.setMinimumWidth(60)

    def set_materials(self, materials: list[dict], colors: dict[str, QColor]) -> None:
        self._rows = []
        for m in card_order(merge_materials(materials)):  # one row per block, this layer's blocks first
            name = str(m.get("name") or m.get("block") or m.get("char") or "")
            here, left, total = int(m.get("layer") or 0), int(m.get("left") or 0), int(m.get("total") or 0)
            self._rows.append((colors.get(str(m.get("char")), QColor(TEXT_3)), name, here, left, total))
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        if not self._rows:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        fits = max(1, self.height() // self.ROW)
        shown = self._rows if len(self._rows) <= fits else self._rows[:max(1, fits - 1)]
        fm = p.fontMetrics()
        y = 0
        for color, name, here, left, _total in shown:
            dim = here == 0
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(_alpha(color, 0.45 if dim else 1.0)))
            p.drawEllipse(QPointF(6, y + self.ROW / 2), 4.5, 4.5)
            count = f"{here}"
            rest = f" · {left}" if left > 0 else ""  # this layer's count, then what is left of the total
            w_count, w_rest = fm.horizontalAdvance(count), fm.horizontalAdvance(rest)
            right_w = w_count + w_rest + 4
            p.setPen(QColor(TEXT_3 if dim else TEXT))
            p.drawText(QRectF(16, y, max(10, self.width() - 16 - right_w), self.ROW), Qt.AlignmentFlag.AlignVCenter,
                       fm.elidedText(name, Qt.TextElideMode.ElideRight, max(10, self.width() - 16 - right_w)))
            x0 = self.width() - right_w
            p.setPen(QColor(TEXT_3 if dim else tokens.ACCENT))
            p.drawText(QRectF(x0, y, w_count, self.ROW), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, count)
            if rest:
                p.setPen(QColor(TEXT_3))
                p.drawText(QRectF(x0 + w_count, y, w_rest, self.ROW), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, rest)
            y += self.ROW
        if len(shown) < len(self._rows):
            p.setPen(QColor(TEXT_3))
            p.drawText(QRectF(16, y, self.width() - 16, self.ROW), Qt.AlignmentFlag.AlignVCenter,
                       f"+{len(self._rows) - len(shown)}")
        p.end()


class PaneButton(RoundButton):
    """RoundButton, flat: a solid dark disc and the stroke icon - no rim, no
    gradient. Solid so it reads on any picture under it."""

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        on = self.isEnabled()
        p.setOpacity(1.0 if on else 0.45)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(PLATE_HOVER) if (self._hover and on) else _alpha(PLATE, PLATE_A))
        p.drawEllipse(rect)
        p.setOpacity(1.0 if on else 0.35)
        n = round(rect.width() * 0.46)
        pix = line_icon(self._icon, TEXT, n, self._player.frame).pixmap(n, n)
        p.drawPixmap(QPointF(rect.center().x() - n / 2, rect.center().y() - n / 2), pix)
        p.end()


def paint_flat(p: QPainter, path: QPainterPath, fill: QColor, opacity: float) -> None:
    """The pane's surface, flat: one fill and a one-pixel hairline (the morph
    moves this same shape; no glow, no gradient)."""
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setOpacity(_clamp(opacity))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(fill)
    p.drawPath(path)
    p.setPen(QPen(_alpha(HAIRLINE, HAIRLINE_A), 1.0))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(path)
    p.setOpacity(1.0)


def paint_grip(p: QPainter, g: QRect, flip: bool, on_picture: bool = False) -> None:
    """The resize corner: three short flat strokes (on a picture, each over a
    solid dark stroke so it reads on a bright one)."""
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setOpacity(1.0)
    pens = [QPen(_alpha(PLATE, PLATE_A), 3.2), QPen(_alpha(TEXT, 0.9), 1.2)] if on_picture else [QPen(_alpha(TEXT, 0.55), 1.2)]
    for pen in pens:
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        for i in (5, 9, 13):
            if flip:
                p.drawLine(QPointF(g.left() + 4, g.bottom() - i), QPointF(g.left() + i, g.bottom() - 4))
            else:
                p.drawLine(QPointF(g.right() - i, g.bottom() - 4), QPointF(g.right() - 4, g.bottom() - i))


def _clamp(v: float) -> float:
    return max(0.0, min(1.0, v))


def paint_plate(p: QPainter, rect: QRectF) -> None:
    """A solid dark plate behind text that sits on a picture."""
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_alpha(PLATE, PLATE_A))
    p.drawRoundedRect(rect, PLATE_R, PLATE_R)


class _Titles(QWidget):
    """The header's caps + title. Over a picture (`plate` on) a solid plate
    sits behind just the text, on the orb's side."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.plate = False
        self.right = False
        self.caps: QLabel | None = None
        self.title: QLabel | None = None

    def paintEvent(self, event) -> None:  # noqa: N802
        if not self.plate or self.caps is None or self.title is None:
            return
        text_w = max(self.caps.fontMetrics().horizontalAdvance(self.caps.text()),
                     self.title.fontMetrics().horizontalAdvance(self.title.text()))
        w = min(self.width(), text_w + 2 * PLATE_PAD + 2)
        x = self.width() - w if self.right else 0
        p = QPainter(self)
        paint_plate(p, QRectF(x, 0, w, self.height()))
        p.end()


class _PinButton(PaneButton):
    """The pin, with a lit dot while the picture is pinned."""

    def __init__(self) -> None:
        super().__init__("pin", BTN)
        self.lit = False

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if self.lit:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(tokens.ACCENT))
            p.drawEllipse(QPointF(self.width() - 5.5, 5.5), 3.0, 3.0)
            p.end()


FIT_TOP = 34  # a "fit" picture starts below the floating header (title, buttons)


def paint_fitted(p: QPainter, image: QImage, box: QRect, cache: list, radius: int = 10) -> None:
    """The picture fitted inside `box`, centred, rounded, with a thin light
    rim. `cache` is a two-slot list [QPixmap | None, QSize] the caller keeps,
    so a repaint at the same size scales nothing."""
    if cache[0] is None or cache[1] != box.size():
        cache[0] = QPixmap.fromImage(image.scaled(box.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                                  Qt.TransformationMode.SmoothTransformation))
        cache[1] = box.size()
    pm = cache[0]
    target = QRect(box.x() + (box.width() - pm.width()) // 2, box.y() + (box.height() - pm.height()) // 2,
                   pm.width(), pm.height())
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    path = QPainterPath()
    path.addRoundedRect(QRectF(target), radius, radius)
    p.setClipPath(path)
    p.drawPixmap(target, pm)
    p.setClipping(False)
    p.setPen(QPen(_alpha("#FFFFFF", 0.10), 1.0))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QRectF(target).adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)


def paint_cover(p: QPainter, image: QImage, box: QRect, cache: list, radius: float) -> None:
    """The picture filling all of `box` (cropped to its shape, centred),
    clipped to the box's rounded corners, a flat hairline over its edge.
    `cache` as paint_fitted's."""
    if cache[0] is None or cache[1] != box.size():
        cache[0] = QPixmap.fromImage(image.scaled(box.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                                  Qt.TransformationMode.SmoothTransformation))
        cache[1] = box.size()
    pm = cache[0]
    src = QRect((pm.width() - box.width()) // 2, (pm.height() - box.height()) // 2, box.width(), box.height())
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    path = QPainterPath()
    path.addRoundedRect(QRectF(box), radius, radius)
    p.setClipPath(path)
    p.drawPixmap(box, pm, src)
    p.setClipping(False)
    p.setPen(QPen(_alpha(HAIRLINE, HAIRLINE_A), 1.0))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QRectF(box).adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)


class _WaitClock(QTimer):
    """A view's waiting line (client/gui/working.py): says whether its light may move and repaints the
    view while it does. This window sits over the game, so the line is still grey text unless we know
    no game is in front (motion.game_known). Stopped when the wait ends and while the view is hidden."""

    def __init__(self, view: QWidget) -> None:
        super().__init__(view)
        self._view = view
        self.waiting = False
        self._lit = False  # the last beat had the light: one more repaint takes it off
        self.timeout.connect(self._beat)
        view.installEventFilter(self)

    def moving(self) -> bool:
        return self.waiting and motion.enabled() and motion.game_known() and not motion.quiet(self._view)

    def set_waiting(self, on: bool) -> None:
        self.waiting = on
        self._sync()

    def paint(self, p: QPainter, rect: QRectF, text: str, font: QFont) -> None:
        """`text` centred in `rect`. The light crosses the words, not the whole width of the view."""
        flags = Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap
        words = QFontMetricsF(font).boundingRect(rect, int(flags), text).adjusted(-2, -2, 2, 2)
        working.paint_text(p, words, text, font, color=TEXT_2, moving=self.moving(), align=flags)

    def _sync(self) -> None:
        if self.waiting and self._view.isVisible() and motion.enabled():
            if not self.isActive():
                self.start(working.FRAME_MS)
        else:
            self.stop()

    def _beat(self) -> None:
        moving = self.moving()
        if moving or self._lit:
            self._view.update()
        self._lit = moving
        pace = working.FRAME_MS if moving else VIDEO_POLL_MS  # held still: only look again now and then
        if self.interval() != pace:
            self.setInterval(pace)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() in (QEvent.Type.Show, QEvent.Type.Hide):
            self._sync()
        return False


class _ShotBox(QWidget):
    """A step's real screenshot, fitted in whatever box the view gives it."""

    def __init__(self) -> None:
        super().__init__()
        self.image = QImage()
        self._cache: list = [None, QSize()]
        self.waiting = ""  # no picture yet but one is coming: this line on a soft box, never the old grid
        self.wait_clock = _WaitClock(self)

    def set_image(self, image: QImage | None, waiting: str = "") -> None:
        self.image = image if image is not None else QImage()
        self.waiting = waiting if self.image.isNull() else ""
        self.wait_clock.set_waiting(bool(self.waiting))
        self._cache = [None, QSize()]
        self.update()

    def aspect(self) -> float:
        return self.image.width() / max(1, self.image.height()) if not self.image.isNull() else 16 / 9

    def paintEvent(self, event) -> None:  # noqa: N802
        if self.image.isNull():
            if self.waiting:
                p = QPainter(self)
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(_alpha("#FFFFFF", 0.05))
                p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 10, 10)
                f = p.font()
                f.setPixelSize(12)
                self.wait_clock.paint(p, QRectF(self.rect()), self.waiting, f)
                p.end()
            return
        p = QPainter(self)
        paint_fitted(p, self.image, self.rect(), self._cache)
        p.end()


class PlanSwitch(QWidget):
    """"Foto | Planta" over the layer (owner 2026-12-19): one click flips the view. `toggled`
    gives "photo" or "plan"; hidden when the build has no photos (the plan is all there is)."""

    toggled = Signal(str)
    H = 26

    def __init__(self) -> None:
        super().__init__()
        self.view = "photo"
        self.labels = ("Foto", "Planta")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(self.H)

    def set_texts(self, photo: str, plan: str) -> None:
        self.labels = (photo, plan)
        f = self.font()
        f.setPixelSize(12)
        from PySide6.QtGui import QFontMetrics
        fm = QFontMetrics(f)
        self.setFixedWidth(max(fm.horizontalAdvance(t) for t in self.labels) * 2 + 48)
        self.update()

    def set_view(self, view: str) -> None:
        self.view = "plan" if view == "plan" else "photo"
        self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        view = "photo" if event.position().x() < self.width() / 2 else "plan"
        if view != self.view:
            self.set_view(view)
            self.toggled.emit(view)
        event.accept()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_alpha(PLATE, PLATE_A))
        p.drawRoundedRect(r, 8, 8)
        half = r.width() / 2
        lit = QRectF(r.x() + 3 + (half if self.view == "plan" else 0), r.y() + 3, half - 6, r.height() - 6)
        p.setBrush(QColor(tokens.ACCENT))
        p.drawRoundedRect(lit, 6, 6)
        f = p.font()
        f.setPixelSize(12)
        for i, text in enumerate(self.labels):
            on = (i == 1) == (self.view == "plan")
            f.setBold(on)
            p.setFont(f)
            p.setPen(QColor("#FFFFFF" if on else TEXT_2))
            p.drawText(QRectF(r.x() + i * half, r.y(), half, r.height()), Qt.AlignmentFlag.AlignCenter, text)
        p.end()


class _GuideView(QWidget):
    """The layer guide at pane size: on the left the step's real screenshot or its measured plan
    (PlanSwitch over them; the plan alone when the build has no photos - never the old grid), on
    the right the hint and the materials."""

    def __init__(self) -> None:
        super().__init__()
        self.plan_grid = PlanGrid()
        self.plan_grid.setParent(self)
        self.shot = _ShotBox()
        self.shot.setParent(self)
        self.shot.hide()
        self.switch = PlanSwitch()
        self.switch.setParent(self)
        self.switch.toggled.connect(self._switched)
        self.hint = _label(size=12, color=TEXT_2)
        self.hint.setParent(self)
        self.hint.setWordWrap(True)
        self.hint.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.materials = _MaterialList()
        self.materials.setParent(self)
        self.build: dict | None = None
        self.lang = "pt"
        self.view = "photo"  # the player's pick, kept from layer to layer and build to build
        self._colors: dict[str, QColor] = {}
        self._mats: list[dict] = []

    def set_build(self, build: dict, lang: str, plan: dict | None = None) -> None:
        self.build, self.lang = build, lang
        self._colors = block_colors(build.get("palette") or {})
        self.plan_grid.set_build(build, plan, lang)
        self.switch.set_texts(ui(lang, "plan_tab_photo"), ui(lang, "plan_tab_plan"))
        self._place()

    def set_layer(self, layer: int, materials: list[dict], hint: str, animate: bool,
                  shot: QImage | None = None, waiting: str = "") -> None:
        self.plan_grid.set_layer(layer)
        self._mats = list(materials)
        self.materials.set_materials(self._mats, self._colors)
        self.hint.setText(hint)
        self.hint.setVisible(bool(hint))
        self.set_shot(shot, waiting)

    def set_shot(self, shot: QImage | None, waiting: str = "") -> None:
        """The step's screenshot, or `waiting` (the server has it, it is on its way: a waiting box).
        No picture at all: the plan, and no switch."""
        self.shot.set_image(shot, waiting)
        self._apply_view()

    def set_view(self, view: str) -> None:
        """"plan" / "photo": the switch, a click or a spoken "mostra a planta"."""
        self.view = "plan" if view == "plan" else "photo"
        self.switch.set_view(self.view)
        self._apply_view()

    def _switched(self, view: str) -> None:
        self.view = view
        self._apply_view()

    @property
    def photo_possible(self) -> bool:
        return not self.shot.image.isNull() or bool(self.shot.waiting)

    @property
    def showing(self) -> str:
        """What the left side shows now: "photo" or "plan"."""
        return "photo" if self.view == "photo" and self.photo_possible else "plan"

    def _apply_view(self) -> None:
        photo = self.showing == "photo"
        self.shot.setVisible(photo)
        self.plan_grid.setVisible(not photo)
        self.switch.setVisible(self.photo_possible)
        self.switch.set_view(self.showing)
        self._place()

    @property
    def has_shot(self) -> bool:
        return not self.shot.image.isNull()

    @property
    def shows_box(self) -> bool:
        """The picture's box is up: a picture, or the wait for one."""
        return self.showing == "photo"

    def _place(self) -> None:
        top = 0
        if not self.switch.isHidden():
            self.switch.move(0, 0)
            top = PlanSwitch.H + 6
        avail_h = max(20, self.height() - top)
        if self.showing == "photo":
            # the picture: up to 60% of the width, as tall as the pane allows, its own aspect
            sw = min(int(self.width() * 0.60), int(avail_h * self.shot.aspect()))
            sh = int(sw / self.shot.aspect())
            self.shot.setGeometry(0, top + max(0, (avail_h - sh) // 2), max(20, sw), max(12, sh))
            x = self.shot.width() + 10
        else:
            pw = max(120, int(self.width() * 0.60))
            self.plan_grid.setGeometry(0, top, pw, avail_h)
            x = pw + 10
        w = max(20, self.width() - x)
        hint_h = 0
        if self.hint.text() and not self.hint.isHidden():  # (isVisible() is False while the pane is still hidden)
            # whole when three rows of materials still fit under it, else half the height
            room = max(self.height() // 2, self.height() - 3 * _MaterialList.ROW - 6)
            hint_h = min(room, self.hint.heightForWidth(w) or 16)
            self.hint.setGeometry(x, 0, w, hint_h)
        self.materials.setGeometry(x, hint_h + (6 if hint_h else 0), w, max(0, self.height() - hint_h - (6 if hint_h else 0)))

    def resizeEvent(self, event) -> None:  # noqa: N802
        self._place()
        super().resizeEvent(event)


class _GalleryView(QWidget):
    """The builds' list as pictures (owner 2026-12-19, Zoy's log): one build
    at a time, its finished picture filling the pane edge to edge (the header
    floats on it, as on a picture), its name big on a band at the bottom so it
    can be read and said ("quero a casa de cerejeira"), how to pick in small.
    The pane's arrows move; a click on the picture picks it."""
    picked = Signal()

    NAME_H = 28
    HINT_H = 16

    def __init__(self) -> None:
        super().__init__()
        self.image = QImage()
        self._cache: list = [None, QSize()]
        self.waiting = ""  # the line where the picture goes: it is coming, or there is none
        self.wait_clock = _WaitClock(self)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.name = _label(size=19, weight=700, color=TEXT)
        self.name.setParent(self)
        self.name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint = _label(size=11, color=TEXT_2)
        self.hint.setParent(self)
        self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._name_text = ""

    def set_build(self, name: str, image: QImage | None, waiting: str, hint: str, coming: bool) -> None:
        self.image = image if image is not None else QImage()
        self.waiting = waiting if self.image.isNull() else ""
        self.wait_clock.set_waiting(bool(self.waiting) and coming)  # "no picture yet" is not a wait
        self._cache = [None, QSize()]
        self._name_text = name[:1].upper() + name[1:]
        self.hint.setText(hint)
        self._place()
        self.update()

    def band_rect(self) -> QRect:
        h = self.NAME_H + self.HINT_H + PAD + 6
        return QRect(0, self.height() - h, self.width(), h)

    def _place(self) -> None:
        band = self.band_rect()
        self.name.setGeometry(PAD, band.y() + 4, max(20, self.width() - 2 * PAD), self.NAME_H)
        _elide(self.name, self._name_text)
        self.hint.setGeometry(PAD, band.y() + 4 + self.NAME_H, max(20, self.width() - 2 * PAD), self.HINT_H)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and not self.image.isNull():
            self.picked.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        self._place()
        super().resizeEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.image.isNull():
            paint_cover(p, self.image, self.rect(), self._cache, RADIUS)
        elif self.waiting:
            f = p.font()
            f.setPixelSize(13)
            self.wait_clock.paint(p, QRectF(self.rect().adjusted(PAD, FIT_TOP, -PAD, -self.band_rect().height())),
                                  self.waiting, f)
        # the band under the name: dark enough to read white text on any picture
        band = self.band_rect()
        grad = QLinearGradient(0, band.y() - 18, 0, band.bottom())
        grad.setColorAt(0.0, _alpha("#000000", 0.0))
        grad.setColorAt(0.35, _alpha("#000000", 0.62))
        grad.setColorAt(1.0, _alpha("#000000", 0.78))
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), RADIUS, RADIUS)
        p.setClipPath(path)
        p.fillRect(QRect(0, band.y() - 18, self.width(), band.height() + 18), QBrush(grad))
        p.end()


# --------------------------------------------------------------------------- #
# The picture content
# --------------------------------------------------------------------------- #
class _ImageView(QWidget):
    """The picture, filling the whole pane edge to edge (owner 2026-11-26),
    with the credit on a plate at the bottom (the site and the creator) and a
    button to the source page. The player's browser opens only on that click
    (chat_view.open_url, the same door as a card). The pane lays this view
    over all of its glass; the header floats on top."""

    CREDIT_H = 22

    def __init__(self) -> None:
        super().__init__()
        self.image = QImage()
        self._cache: list = [None, QSize()]  # the scaled pixmap and the size it was made for
        self.url = ""
        self.credit = _label(size=11, color=TEXT)
        self.credit.setParent(self)
        self.link = PaneButton("link", BTN)
        self.link.setParent(self)
        self.link.clicked.connect(self._open_source)
        self.link.hide()
        self._credit_text = ""
        self.grip: QRect | None = None
        self.grip_left = False
        self.fit = False  # the item's "fit": the whole picture, letterboxed, never cropped

    def set_item(self, item: dict, image: QImage, lang: str) -> None:
        self.image = image
        self.fit = bool(item.get("fit"))
        self._cache = [None, QSize()]
        self.url = item.get("source_url") or ""
        parts = [item.get("site") or ""]
        if item.get("author"):
            parts.append(ui(lang, "pane_by", author=item["author"]))
        self._credit_text = " · ".join(p for p in parts if p)
        self.link.setVisible(bool(self.url))
        self.link.setToolTip(plain_tip(ui(lang, "pane_source") + (f"\n{self.url}" if self.url else "")))
        self._place()
        self.update()

    def _open_source(self) -> None:
        if not self.url:
            return
        try:
            chat_view.open_url(self.url)
        except Exception as exc:  # noqa: BLE001 - no browser is not a reason to lose the pane
            print(f"[pane] não consegui abrir {self.url!r}: {exc}", flush=True)

    def picture_rect(self) -> QRect:
        return self.rect()

    def _plate_rect(self) -> QRectF:
        w = self.credit.fontMetrics().horizontalAdvance(self.credit.text()) + 2 * PLATE_PAD + 2
        g = self.credit.geometry()
        return QRectF(g.x() - PLATE_PAD, g.y(), min(w, g.width() + 2 * PLATE_PAD), g.height())

    def set_grip(self, grip: QRect | None, left: bool) -> None:
        """The pane's resize corner, in this view's coordinates (None: none
        shown); `left` when it is the bottom-left one. The credit and the
        source button keep clear of it."""
        self.grip, self.grip_left = grip, left
        self._place()
        self.update()

    def _place(self) -> None:
        clear = GRIP + 6 if self.grip is not None else 0
        left = PAD + (clear if self.grip_left else 0)
        right = self.width() - PAD - (0 if self.grip_left else clear)
        y = self.height() - PAD - BTN + (BTN - self.CREDIT_H) // 2
        link_w = BTN + 6 if self.link.isVisible() or self.url else 0
        self.credit.setGeometry(left + PLATE_PAD, y, max(20, right - left - 2 * PLATE_PAD - link_w), self.CREDIT_H)
        _elide(self.credit, self._credit_text)
        self.link.move(right - BTN, self.height() - PAD - BTN)

    def resizeEvent(self, event) -> None:  # noqa: N802
        self._place()
        super().resizeEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        if self.image.isNull():
            return
        p = QPainter(self)
        if self.fit:
            # the header floats over the top edge: keep the picture below it, whole, at any pane size
            box = self.picture_rect().adjusted(PAD, FIT_TOP, -PAD, -PAD)
            if box.width() > 8 and box.height() > 8:
                paint_fitted(p, self.image, box, self._cache)
        else:
            paint_cover(p, self.image, self.picture_rect(), self._cache, RADIUS)
        if self.credit.text():
            paint_plate(p, self._plate_rect())
        if self.grip is not None:
            paint_grip(p, self.grip, self.grip_left, on_picture=True)
        p.end()


def fmt_time(seconds: float) -> str:
    s = max(0, int(seconds))
    h, rest = divmod(s, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def video_pane_height(width: int, ratio: float = 16 / 9) -> int:
    """The pane's height for a video at `width`: header, the screen at the video's
    `ratio` (width / height: 16:9, or 9:16 for a Short), the controls."""
    return 2 * PAD + HEADER_H + 4 + round((width - 2 * PAD) / max(0.2, ratio)) + 6 + VIDEO_CONTROLS_H


def video_ratio(aspect) -> float:
    """ "9:16" / 0.5625 / None -> width / height (16:9 when unknown or odd)."""
    try:
        if isinstance(aspect, str) and ":" in aspect:
            a, b = aspect.split(":", 1)
            r = float(a) / float(b)
        else:
            r = float(aspect) if aspect is not None else 16 / 9
    except (TypeError, ValueError, ZeroDivisionError):
        return 16 / 9
    return r if 0.4 <= r <= 2.5 else 16 / 9


def video_pane_size(width: int, ratio: float, screen: QSize) -> QSize:
    """The pane's size for a video: the width decides, the height follows the video's
    shape. A wide video keeps the pane's usual bounds; a portrait one (a Short) is
    narrow and tall, at most VIDEO_PORTRAIT_MAX_H of the screen's height."""
    if ratio >= 1:
        w = max(VIDEO_MIN_W, width)
        size = clamp_pane_size(w, video_pane_height(w, ratio), screen)
        return QSize(size.width(), video_pane_height(size.width(), ratio))
    chrome = video_pane_height(2 * PAD, ratio)  # everything but the screen
    max_h = max(chrome + 120, int(screen.height() * VIDEO_PORTRAIT_MAX_H))
    w_max = int((max_h - chrome) * ratio) + 2 * PAD
    w = max(VIDEO_MIN_W_PORTRAIT, min(width, w_max, screen.width() - 2 * MARGIN))
    return QSize(w, video_pane_height(w, ratio))


class _TextButton(QPushButton):
    """A small dark plate with text ("-10 s"): the video's own controls."""

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.setFixedHeight(BTN)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setStyleSheet(
            f"QPushButton {{ background: {PLATE}; color: {TEXT}; border: 1px solid rgba(255,255,255,0.10);"
            f" border-radius: {BTN // 2}px; padding: 0 10px; font-size: 12px; font-family: \"{BODY_FAMILY}\"; }}"
            f"QPushButton:hover {{ background: {PLATE_HOVER}; }}")


class _VideoView(QWidget):
    """A YouTube video: the screen (Windows draws Edge's off-screen page on it, see
    client/video_player.py; until it is up, or when the video cannot play
    here, a dark plate with a line says why) and our controls under it:
    -10 s, play / pause, +10 s, the time, "Abrir no YouTube"."""

    seek = Signal(int)
    play_toggled = Signal()
    open_link = Signal()
    sign_in = Signal()
    close_sign_in = Signal()  # the same button while the sign-in window is up
    mouse = Signal(str, float, float)  # down / up / move over the screen, as fractions of it

    def __init__(self) -> None:
        super().__init__()
        self.message = ""
        self.wait_clock = _WaitClock(self)
        self.lang = "pt"
        self.closes = False  # what `sign` does: closes YouTube's window, or opens it
        self.forwarding = False  # the video is on the screen: its clicks go to YouTube's page
        self.setMouseTracking(True)  # YouTube shows its controls when the mouse moves over it
        self.grip_left = False  # the pane's resize corner is bottom-left (the controls start after it)
        self.back = _TextButton("-10 s")
        self.fwd = _TextButton("+10 s")
        self.play = PaneButton("play", BTN)
        self.pause = PaneButton("pause", BTN)
        self.link = PaneButton("link", BTN)
        self.time = _label(size=11, color=TEXT_2)
        for w in (self.back, self.fwd, self.play, self.pause, self.link, self.time):
            w.setParent(self)
        self.back.clicked.connect(lambda *_: self.seek.emit(-SEEK_STEP))
        self.fwd.clicked.connect(lambda *_: self.seek.emit(SEEK_STEP))
        self.play.clicked.connect(lambda *_: self.play_toggled.emit())
        self.pause.clicked.connect(lambda *_: self.play_toggled.emit())
        self.link.clicked.connect(lambda *_: self.open_link.emit())
        self.pause.hide()
        # YouTube wants an account: on the dark plate under the line, only while no video shows
        self.sign = _TextButton("")
        self.sign.setParent(self)
        self.sign.clicked.connect(lambda *_: (self.close_sign_in if self.closes else self.sign_in).emit())
        self.sign.hide()

    def set_texts(self, lang: str) -> None:
        self.lang = lang
        self.back.setToolTip(ui(lang, "pane_video_back"))
        self.fwd.setToolTip(ui(lang, "pane_video_fwd"))
        self.play.setToolTip(ui(lang, "pane_video_play"))
        self.pause.setToolTip(ui(lang, "pane_video_pause"))
        self.link.setToolTip(ui(lang, "pane_video_open"))
        self._place_sign()

    def _place_sign(self) -> None:
        self.sign.setText(ui(self.lang, "pane_video_signing_btn" if self.closes else "pane_video_signin_btn"))
        self.sign.adjustSize()
        r = self.screen_rect()
        self.sign.move(r.center().x() - self.sign.width() // 2, min(r.bottom() - BTN - 10, r.center().y() + 34))

    def screen_rect(self) -> QRect:
        return QRect(0, 0, self.width(), max(10, self.height() - VIDEO_CONTROLS_H - 6))

    # Windows draws the video here (a DWM thumbnail of Edge's off-screen page): the clicks on it
    # are passed to the page; elsewhere (and with no video showing) the pane gets them (drag, resize)
    def _forward(self, kind: str, event) -> bool:
        r = self.screen_rect()
        pos = event.position()
        if not self.forwarding or not r.contains(pos.toPoint()):
            event.ignore()
            return False
        self.mouse.emit(kind, pos.x() / max(1, r.width()), pos.y() / max(1, r.height()))
        event.accept()
        return True

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            event.ignore()
            return
        self._forward("down", event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            event.ignore()
            return
        self._forward("up", event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        self._forward("move", event)

    def set_status(self, snap: "video_player.Snapshot", message: str, sign_in_up: bool = False) -> None:
        playing = snap.playing
        self.play.setVisible(not playing)
        self.pause.setVisible(playing)
        closes = snap.error == "signing" and sign_in_up
        if closes != self.closes:
            self.closes = closes
            self._place_sign()
        shown = snap.status == "blocked" and (snap.error == "signin" or closes)
        if shown == self.sign.isHidden():
            self.sign.setVisible(shown)
            self.update()  # the line moves up for its button
        self.time.setText(f"{fmt_time(snap.time)} / {fmt_time(snap.duration)}" if snap.duration else "")
        waiting = bool(message) and snap.status in ("starting", "idle")  # the other lines say why it can't play
        if message != self.message or waiting != self.wait_clock.waiting:
            self.message = message
            self.wait_clock.set_waiting(waiting)
            self.update()

    def resizeEvent(self, event) -> None:  # noqa: N802
        y = self.height() - VIDEO_CONTROLS_H + (VIDEO_CONTROLS_H - BTN) // 2
        x = GRIP + 6 if self.grip_left else 8  # clear of the pane's resize corner
        for w in (self.back, self.play, self.pause, self.fwd):
            if w is self.pause:
                w.move(self.play.pos())
                continue
            w.adjustSize() if isinstance(w, _TextButton) else None
            w.move(x, y)
            x += (w.width() if isinstance(w, _TextButton) else BTN) + 6
        self.time.setGeometry(x + 4, y, max(10, self.width() - x - 4 - BTN - 8), BTN)
        self._place_sign()
        self.link.move(self.width() - BTN - (8 if self.grip_left else GRIP + 6), y)
        if event is not None:
            super().resizeEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.screen_rect())
        path = QPainterPath()
        path.addRoundedRect(r, 10, 10)
        p.fillPath(path, QColor("#000000"))
        if self.message:
            f = p.font()
            f.setPointSizeF(10)
            lift = BTN + 14 if not self.sign.isHidden() else 0  # the line sits above its button
            self.wait_clock.paint(p, r.adjusted(16, 0, -16, -lift), self.message, f)
        p.end()


# --------------------------------------------------------------------------- #
# The pane
# --------------------------------------------------------------------------- #
class GamePane(QWidget):
    """The in-game pane (module docstring). `orb` is the OverlayWindow it
    grows out of; `store_dir` the folder of pane.json / pin.* (None = the
    player's %APPDATA%/Parca; a test gives a scratch folder)."""

    state_changed = Signal(dict)            # what the next turn_start.visual should say (ui_process -> main.py)
    guide_step = Signal(int)                # back / next clicked here: the window's GuideKeeper (the keeper) moves
    guide_close_requested = Signal()        # the X on a guide: the keeper closes it everywhere
    guide_pick = Signal(str)                # a build clicked in the gallery: the keeper asks main.py to open it
    guide_reopen = Signal(dict)             # the orb put a closed guide / gallery back: a `guide` message, as main.py's
    visual_shown = Signal(dict, object)     # (item meta, QImage): the chat mirrors it
    hidden_by_fullscreen = Signal()         # opened under exclusive fullscreen: say so (once per run)
    song_result = Signal(dict)              # how "play X" went: {"n", "status"} (ui_process -> main.py)
    video_note = Signal(str)                # a line for the chat about a video ("abri no navegador")

    def __init__(self, orb: ov.OverlayWindow, store_dir: Path | None = None) -> None:
        super().__init__(None)
        self.orb = orb
        self.store_dir = store_dir
        self.lang = "pt"
        self.keys = {"ask": "F8", "note": "F6", "pad": None}
        self.phase = "closed"  # closed | opening | open | closing
        self.kind: str | None = None  # guide | image: what the glass shows (or would, folded)
        self.folded = False
        self.side = "right"  # the small orb's side in the header
        self._t0 = 0.0
        self._clock = time.monotonic()
        self._origin = QPointF(0, 0)  # the morph's orb centre, window coordinates
        self._pane_size = QSize(430, 242)
        self._size_loaded = False
        self._native_setup_done = False
        self._click_through = False
        self._drag: tuple[str, QPoint, QRect] | None = None  # (mode, press pos, geometry at press)
        self._pending_show_after_close = False
        # the guide (a mirror of the window's GuideKeeper: it keeps the state)
        self.guide_id: str | None = None
        self.guide_name = ""
        self.guide_layer = 0
        self.guide_total = 0
        self.guide_build: dict | None = None
        self.guide_plan: dict | None = None  # the server's plan numbers (rulers' box, sizes)
        self.materials_by_layer: list[list[dict]] = []
        self.hints: list[str] = []
        self.shots_coming: set[str] = set()  # the open build's shots the server has and that are not here yet
        # the builds' list as pictures (`list` message; owner 2026-12-19)
        self.gallery: list[dict] = []
        self.gallery_index = 0
        # what the X (or "fecha") took away: a plain click on the orb puts it back as it was
        self._last_closed: dict | None = None
        self._gallery_missing: set[str] = set()  # builds whose finished picture will not come
        self.coach = hints_mod.Hints(store_dir if store_dir is not None else pane_store.default_dir())
        # the pictures
        self.items: list[dict] = []
        self.images: list[QImage] = []
        self.index = 0
        self.query = ""
        self.style: list[str] = []
        self.pinned: dict | None = None
        # An "open" with `linger` (the new skin, owner 2026-12-03): the pane goes by
        # itself after that many seconds unless the player touches it first.
        self._linger: object | None = None
        self._mirrored: set = set()
        # a YouTube video (client/video_player.py): what plays, the newest video card of the
        # chat ("toca o vídeo" plays it), and why it is paused
        # the player's worker thread reads this int; winId() is Qt's and only ever called on the GUI
        # thread (2026-12-04: called from the worker while the pane had no native window yet, the
        # warm start hung right after finding Edge's window)
        self._native_hwnd = 0
        self._sent_rect: object = "none"  # the last place() sent to the player
        self.player = video_player.VideoPlayer(owner_hwnd=lambda: self._native_hwnd or None)
        self.video: dict | None = None        # {id, title, url, start}
        self.last_video: dict | None = None   # the chat's newest YouTube card: {id, title, url, start}
        self._user_paused = False             # "pausa" / the pause button: stays paused
        self._held = False                    # paused because Ombri is listening / speaking
        self._busy = False
        self._video_status = video_player.Snapshot()
        self._said_playing = False            # what the last state sent said
        self._song_wait: tuple | None = None  # (n, until): "play X" waits to hear whether YouTube plays it
        self._signing = False                 # YouTube's sign-in window is open: the video comes back after

        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                            | Qt.WindowType.Tool | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        # never active (the game keeps focus), and Qt shows tooltips only on an active window
        # unless told: without this the buttons' tooltips never appeared (live check 2026-11-26)
        self.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)

        # the content, over the glass
        self.body = QWidget(self)
        self.body.setStyleSheet(f'font-family: "{BODY_FAMILY}"; color: {TEXT}; background: transparent;')
        self.body.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._snap: QPixmap | None = None  # the content while the pane moves (one grab, drawn scaled)
        self.header = QWidget(self.body)
        self.small_orb = CalmOrb()
        self.caps = _label(size=10, weight=700, color=TEXT_3)
        self._caps_text = ""
        self.title = _label(size=13, weight=600)
        self.number = PlainLabel()
        self.number.setTextFormat(Qt.TextFormat.RichText)
        themes.styled(self.number, lambda: f"color: {tokens.ACCENT};")   # the layer's number: the theme's colour, now
        self.btn_prev = PaneButton("chevron_left", BTN)
        self.btn_next = PaneButton("chevron_right", BTN)
        self.btn_pin = _PinButton()
        self.btn_fold = PaneButton("collapse", BTN)
        self.btn_close = PaneButton("close", BTN)
        self.btn_prev.clicked.connect(lambda: self._nav(-1))
        self.btn_next.clicked.connect(lambda: self._nav(1))
        # (clicked carries `checked`; it must not land in the slots' `emit`)
        self.btn_pin.clicked.connect(lambda *_: self.toggle_pin())
        self.btn_fold.clicked.connect(lambda *_: self.fold())
        self.btn_close.clicked.connect(lambda *_: self.close_pane())
        row = QHBoxLayout(self.header)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(self.small_orb, 0, Qt.AlignmentFlag.AlignVCenter)
        self.titles = _Titles(self.header)
        self.titles.setMinimumWidth(40)
        row.addWidget(self.titles, 1)
        row.addWidget(self.number, 0, Qt.AlignmentFlag.AlignVCenter)
        # previous / next in their own left-to-right pair: the row turns right-to-left when the
        # pane sits on the right, and the arrows must still read "< >" (2026-11-24 review)
        self.nav = QWidget(self.header)
        nav_row = QHBoxLayout(self.nav)
        nav_row.setContentsMargins(0, 0, 0, 0)
        nav_row.setSpacing(6)
        nav_row.setDirection(QHBoxLayout.Direction.LeftToRight)
        nav_row.addWidget(self.btn_prev, 0, Qt.AlignmentFlag.AlignVCenter)
        nav_row.addWidget(self.btn_next, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.nav, 0, Qt.AlignmentFlag.AlignVCenter)
        for b in (self.btn_pin, self.btn_fold, self.btn_close):
            row.addWidget(b, 0, Qt.AlignmentFlag.AlignVCenter)
        self.row = row
        self.caps.setParent(self.titles)
        self.title.setParent(self.titles)
        self.titles.caps, self.titles.title = self.caps, self.title
        self.pages = QStackedWidget(self.body)
        self.pages.setStyleSheet("background: transparent;")
        self.guide_view = _GuideView()
        self.guide_view.switch.toggled.connect(lambda _view: self._emit_state())  # "mostra a foto" knows the side
        self.image_view = _ImageView()
        self.video_view = _VideoView()
        self.pages.addWidget(self.guide_view)
        self.pages.addWidget(self.image_view)
        self.pages.addWidget(self.video_view)
        self.gallery_view = _GalleryView()
        self.pages.addWidget(self.gallery_view)
        self.gallery_view.picked.connect(self._gallery_pick)
        self.video_view.seek.connect(lambda s: self.video_command({"op": "seek", "seconds": s}))
        self.video_view.play_toggled.connect(self._toggle_play)
        self.video_view.open_link.connect(self._video_in_browser)
        self.video_view.mouse.connect(self._video_mouse)
        self.video_view.sign_in.connect(lambda: self.player.sign_in())
        self.video_view.close_sign_in.connect(lambda: self.player.close_sign_in())
        self.ripple = _RippleLayer(self.body)
        self.body.hide()

        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._tick)
        self._topmost = QTimer(self)
        self._topmost.timeout.connect(self._reassert_topmost)
        self._vtimer = QTimer(self)
        self._vtimer.setInterval(VIDEO_POLL_MS)
        self._vtimer.timeout.connect(self._video_tick)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.player.shutdown)  # Edge closes with the app
        # Edge's start (a CPU burst, its focus grab) happens now, while Ombri starts - never in a
        # game when the first video opens (owner's test 2026-12-04: the PC lagged)
        if video_player.VIDEO_IN_PANE:  # switched off: Edge never starts
            QTimer.singleShot(VIDEO_WARM_MS, self._warm_player)
        self.orb.moved.connect(self._orb_moved)
        self._texts()
        self.hide()

    # ---- the store ----------------------------------------------------------
    @property
    def layout_path(self) -> Path:
        return (self.store_dir or pane_store.default_dir()) / pane_store.LAYOUT_NAME

    def _load_size(self) -> None:
        if self._size_loaded:
            return
        self._size_loaded = True
        screen = self._screen_rect().size()
        self._pane_size = pane_size_for(screen)
        saved = pane_store.load_layout(self.layout_path)["size"]
        if saved:
            self._pane_size = clamp_pane_size(saved[0], saved[1], screen)

    def restore_pinned(self) -> bool:
        """At start (the first real game): the pinned picture comes back up,
        settling without the morph. True when there was one."""
        item = pane_store.load_pin(self.store_dir)
        if item is None:
            return False
        image = QImage.fromData(item["image"])
        if image.isNull():
            pane_store.clear_pin(self.store_dir)
            return False
        self.items, self.images, self.index = [item], [image], 0
        self.query, self.style = "", []
        self.pinned = item
        self.kind = "image"
        self._show_image(mirror=False)
        self._open(animate=False)
        self._emit_state()
        return True

    # ---- texts and state ----------------------------------------------------
    def set_language(self, lang: str, keys: dict | None = None) -> None:
        self.lang = lang
        if keys:
            self.keys = dict(keys)
        self._texts()
        if self.kind == "guide" and self.guide_build is not None:
            self._show_guide_layer(animate=False)
        elif self.kind == "image" and self.items:
            self._show_image(mirror=False)
        elif self.kind == "gallery" and self.gallery:
            self._show_gallery()

    def _texts(self) -> None:
        self.video_view.set_texts(self.lang)
        L = self.lang
        self.btn_prev.setToolTip(ui(L, "pane_prev"))
        self.btn_next.setToolTip(ui(L, "pane_next"))
        self.btn_fold.setToolTip(ui(L, "pane_back"))
        self.btn_close.setToolTip(ui(L, "pane_close"))
        self.btn_pin.setToolTip(ui(L, "pane_unpin" if self.pinned is not None else "pane_pin"))
        self.btn_pin.lit = self.pinned is not None
        self.btn_pin.update()

    def _reassert_topmost(self) -> None:
        """Back on top every second - except while the cursor is on the pane: the
        player is pointing at it (the game is not covering it), and a reassert put
        the pane back over its own buttons' tooltips within a second (live check
        2026-11-26)."""
        if self.frameGeometry().contains(QCursor.pos()):
            return
        ov.reassert_topmost(self)

    def _warm_player(self) -> None:
        if not video_player.VIDEO_IN_PANE:
            return
        warm = getattr(self.player, "warm", None)
        app = QApplication.instance()
        if app is not None and app.platformName() == "offscreen":  # a harness: never a real Edge
            return
        if warm is not None and self.video is None:
            warm()

    def set_state(self, state: str) -> None:
        self.small_orb.set_state(state)
        busy = state in BUSY_STATES
        if busy == self._busy:
            return
        self._busy = busy
        if self.video is None:
            return
        if busy and not self._user_paused and (self._video_status.playing or self._video_status.status == "starting"):
            # the mic must not hear the video, and Ombri must be heard: it waits
            self._held = True
            self.player.pause()
        elif not busy and self._held:
            self._held = False
            if not self._user_paused and self.is_open and self.kind == "video":
                self.player.play()

    def set_click_through(self, enabled: bool) -> None:
        """With the orb: the whole pane lets clicks through to the game (the
        video's Edge window too)."""
        self._click_through = enabled
        self.player.set_click_through(enabled)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, enabled)
        ov.set_native_click_through(self, enabled)
        self.update()

    @property
    def active(self) -> bool:
        return self.phase != "closed"

    @property
    def is_open(self) -> bool:
        return self.phase in ("opening", "open")

    def current_item(self) -> dict | None:
        return self.items[self.index] if 0 <= self.index < len(self.items) else None

    def state(self) -> dict:
        """What main.py mirrors into turn_start.visual: the pane's shape of the
        moment, never the bytes, never a question."""
        item = self.current_item()
        out: dict = {
            "open": self.is_open, "kind": self.kind if self.is_open else None, "folded": self.folded,
            "index": self.index if self.items else 0, "count": len(self.items),
            "pinned": self.pinned is not None, "title": item["title"] if item else "",
            "query": self.query, "style": list(self.style),
        }
        if self.guide_id:
            out["guide"] = {"id": self.guide_id, "layer": self.guide_layer, "view": self.guide_view.showing}
        if self.kind == "gallery" and self.gallery:
            shown = self.gallery[self.gallery_index]
            out["title"] = str(shown.get("name") or "")
            # the one on screen ("quero essa") and the pictures main.py fetches next
            i = self.gallery_index
            out["gallery"] = {"shown": str(shown.get("id") or ""),
                              "want": [str(b.get("id") or "") for b in self.gallery[i:i + 4]],
                              # its neighbours: "próxima" / "anterior" by voice ("" = the end)
                              "next": str(self.gallery[i + 1].get("id") or "") if i + 1 < len(self.gallery) else "",
                              "prev": str(self.gallery[i - 1].get("id") or "") if i > 0 else ""}
        if self.folded and self.kind in ("image", "video"):
            out["folded_kind"] = self.kind  # what "mostra de novo" brings back
        if self.kind == "video" and self.video is not None:
            out["title"] = self.video["title"]
            out["playing"] = self._plays()
            out["song"] = self.video.get("song") is True  # "play X": music, not a video to watch
        out["videos"] = video_player.VIDEO_IN_PANE  # the server plays videos here only when True
        if not video_player.VIDEO_IN_PANE:
            return out
        out["songs"] = self.player.available()  # for main.py: "play X" goes here, not to a browser
        if self.last_video is not None and (self.video is None or self.last_video["id"] != self.video["id"]):
            out["video_card"] = {"title": self.last_video["title"]}  # "toca o vídeo" has one to play
        return out

    def _plays(self) -> bool:
        """It plays, or only waits for Ombri to finish."""
        return not self._user_paused and (self._video_status.playing or (
            self._held and self._video_status.status in ("starting", "paused")))

    def _emit_state(self) -> None:
        self._said_playing = self.video is not None and self._plays()
        self.state_changed.emit(self.state())

    # ---- the guide (the window's GuideKeeper keeps it; this follows) ---------
    def guide_message(self, msg: dict) -> None:
        """Every `guide` message main.py sends the UI, before the window's
        GuideKeeper gets it: `open` brings the build here, `layer` moves it,
        `close` closes it; `list` and `error` are the window's (nothing to
        click in game). `step` is the keeper's (it answers with its state)."""
        action = str(msg.get("action") or "")
        spoken = str(msg.get("command") or "") not in ("", "click")
        if action in ("open", "layer"):
            ASSETS.take_message_shot(msg)  # the step's real screenshot rides with the message
        if action == "open":
            build = msg.get("build")
            if not isinstance(build, dict):
                return
            self.guide_id = str(msg.get("id") or build.get("id") or "")
            self.guide_name = str(msg.get("name") or self.guide_id)
            self.guide_build = build
            by_layer = msg.get("materials_by_layer")
            self.materials_by_layer = [list(m) for m in by_layer] if isinstance(by_layer, list) else []
            hints = msg.get("hints")
            self.hints = [str(h or "") for h in hints] if isinstance(hints, list) else []
            self.guide_total = int(msg.get("layers") or len(layer_rows(build)) or 1)
            self.guide_layer = max(1, min(int(msg.get("layer") or 1), self.guide_total))
            if not self.materials_by_layer and isinstance(msg.get("materials"), list):
                self.materials_by_layer = [list(msg["materials"])] * self.guide_total
            shots = msg.get("shots") if isinstance(msg.get("shots"), dict) else {}
            self.shots_coming = {f"layer_{n}" for n in (shots.get("layers") or []) if isinstance(n, int)
                                 and ASSETS.layer_shot(self.guide_id, n) is None}
            self.gallery, self.gallery_index = [], 0
            self._leave_video()
            self.kind = "guide"
            self.folded = False
            self.guide_plan = msg.get("plan") if isinstance(msg.get("plan"), dict) else None
            self.guide_view.set_build(build, self.lang, self.guide_plan)
            self._show_guide_layer(animate=False)
            self._open(animate=True)
            self.coach.show("pane_step", self.guide_view, self.lang, glass=True)
            if spoken:
                self.pulse()
            self._emit_state()
        elif action == "layer":
            if self.guide_build is None or str(msg.get("id") or self.guide_id) != self.guide_id:
                return
            self.follow_guide(self.guide_id, int(msg.get("layer") or self.guide_layer), False)
            if msg.get("view") in ("plan", "photo"):  # "mostra a planta" / "mostra a foto"
                self.guide_view.set_view(str(msg["view"]))
                self._emit_state()
            if spoken:
                self.pulse()
        elif action == "close":
            if self.guide_build is not None:
                self.follow_guide("", 0, False)
        elif action in ("step", "gallery") and self.kind == "gallery" and self.gallery:
            # the gallery by voice (owner 2026-12-19): "step" = a lone word heard on this PC,
            # "gallery" = the server's "mostra a próxima", naming the build it said
            ids = [str(b.get("id") or "") for b in self.gallery]
            gid = str(msg.get("id") or "")
            try:
                delta = 1 if int(msg.get("delta") or 0) > 0 else -1
            except (TypeError, ValueError):
                delta = 0
            target = ids.index(gid) if action == "gallery" and gid in ids else self.gallery_index + delta
            if target != self.gallery_index and 0 <= target < len(self.gallery):
                self.gallery_index = target
                self._show_gallery()
                self._emit_state()
            if spoken:
                self.pulse()
        elif action == "list":
            builds = [b for b in (msg.get("builds") or []) if isinstance(b, dict) and b.get("id")]
            if not builds or self.kind == "video":  # a video keeps the glass; the chat's card has the list
                return
            self.gallery = builds
            try:
                self.gallery_index = max(0, min(int(msg.get("index") or 0), len(builds) - 1))  # a put-back gallery
            except (TypeError, ValueError):
                self.gallery_index = 0
            self.kind = "gallery"
            self.folded = False
            self._show_gallery()
            self._open(animate=True)
            if spoken:
                self.pulse()
            self._emit_state()

    # ---- the gallery (the builds' list as pictures) ---------------------------
    def _show_gallery(self) -> None:
        L = self.lang
        b = self.gallery[self.gallery_index]
        gid = str(b.get("id") or "")
        raw = ASSETS.shot_bytes(gid, "front")
        image = QImage.fromData(raw) if raw else None
        if image is not None and image.isNull():
            image = None
        coming = b.get("front", True) is not False and gid not in self._gallery_missing
        self.gallery_view.set_build(str(b.get("name") or gid), image, ui(L, "pane_gallery_loading") if coming else
                                    ui(L, "pane_gallery_nopic"), ui(L, "pane_gallery_hint"), coming)
        self._set_caps(ui(L, "pane_gallery_caps") + " · " + ui(L, "pane_of", n=self.gallery_index + 1, m=len(self.gallery)))
        _elide(self.title, ui(L, "pane_gallery_title"))
        self.number.setText("")
        many = len(self.gallery) > 1
        self.btn_prev.setVisible(many)
        self.btn_next.setVisible(many)
        self.nav.setVisible(many)
        self.btn_prev.setEnabled(self.gallery_index > 0)
        self.btn_next.setEnabled(self.gallery_index < len(self.gallery) - 1)
        self.btn_pin.hide()
        self.pages.setCurrentWidget(self.gallery_view)
        self._place_content()

    def _gallery_pick(self) -> None:
        if self.kind == "gallery" and self.gallery:
            self.guide_pick.emit(str(self.gallery[self.gallery_index].get("id") or ""))

    def follow_guide(self, guide_id: str, layer: int, listing: bool) -> None:
        """The keeper's `state_changed`: the same build and layer here. An
        empty id = the guide closed (the window's Esc, the last layer done,
        the X here): this pane closes too when it was showing the guide."""
        if not guide_id:
            if self.kind == "gallery" and not listing and self.gallery:
                # the list closed (the window's Esc, a build picked elsewhere and failed): the gallery goes too
                self._remember_closed()
                self.gallery, self.gallery_index, self.kind = [], 0, None
                self._close(animate=True)
                self._emit_state()
                return
            if self.guide_build is None:
                return
            if self.kind == "guide":
                self._remember_closed()  # the X here, "fecha", the window's Esc: the orb can put it back
            self.guide_id, self.guide_build, self.guide_layer, self.guide_total = None, None, 0, 0
            self.materials_by_layer, self.hints = [], []
            if self.kind == "guide":
                if self.items:
                    self.kind = "image"
                    self._show_image(mirror=False)
                else:
                    self.kind = None
                    self._close(animate=True)
            self._emit_state()
            return
        if guide_id != self.guide_id or self.guide_build is None:
            return  # the build arrives with its `open` message, not here
        layer = max(1, min(int(layer), self.guide_total))
        if layer == self.guide_layer and self.kind == "guide":
            return
        self.guide_layer = layer
        if self.kind == "guide":
            self._show_guide_layer(animate=True)
        self._emit_state()

    def _show_guide_layer(self, animate: bool) -> None:
        L, n, total = self.lang, self.guide_layer, self.guide_total
        materials = self.materials_by_layer[n - 1] if n - 1 < len(self.materials_by_layer) else []
        hint = self.hints[n - 1] if n - 1 < len(self.hints) else ""
        shot = ASSETS.layer_shot(self.guide_id, n)
        waiting = ui(L, "pane_shot_loading") if shot is None and f"layer_{n}" in self.shots_coming else ""
        self.guide_view.set_layer(n, materials, hint, animate and self.is_open, shot, waiting)
        self._set_caps(ui(L, "guide_caps"))
        _elide(self.title, self.guide_name)
        self.number.setText(f"<span style='font-family:\"{HEADING_FAMILY}\"; font-size:22px; font-weight:600;'>"
                            f"{n}</span>"
                            f"<span style='font-family:\"{HEADING_FAMILY}\"; font-size:12px; color:{TEXT_2}'> / {total}</span>")
        self.number.setToolTip(ui(L, "pane_layer_short", n=n, m=total))
        self.btn_prev.setVisible(True)
        self.btn_next.setVisible(True)
        self.nav.setVisible(True)
        self.btn_prev.setEnabled(n > 1)
        self.btn_pin.hide()
        self.pages.setCurrentWidget(self.guide_view)
        self._place_content()

    def guide_assets(self, msg: dict) -> None:
        """A `guide_assets` message (main.py, client/build_assets.py): the
        pictures go into the shared cache (the window's keeper does the
        same; a second put of the same name costs nothing) and the step on
        screen gains its screenshot when it just arrived."""
        ASSETS.put_icons(msg.get("icons") if isinstance(msg.get("icons"), dict) else {})
        gid = str(msg.get("id") or "")
        got = msg.get("shots") if isinstance(msg.get("shots"), dict) else {}
        ASSETS.put_shots(gid, got)
        missing = [m for m in (msg.get("missing") or []) if isinstance(m, str)]
        if "front" in missing:
            self._gallery_missing.add(gid)
        if gid == self.guide_id:
            self.shots_coming -= set(got) | set(missing)
        if self.kind == "gallery" and self.gallery and gid == str(self.gallery[self.gallery_index].get("id") or "") \
                and ("front" in got or "front" in missing):
            self._show_gallery()
            return
        if self.kind != "guide" or self.guide_build is None or gid != self.guide_id or self.guide_view.has_shot:
            return
        name = f"layer_{self.guide_layer}"
        if name in got or name in missing:
            self._show_guide_layer(animate=False)

    def show_finished(self, guide_id: str, name: str) -> None:
        """The keeper's `finished` (the last layer done): the finished build's
        front shot stays up as a picture - the player sees what they built
        next to the real thing - when the pane has it and was showing the
        guide. The keeper's close (`follow_guide("")`) then leaves it be."""
        raw = ASSETS.shot_bytes(guide_id, "front")
        if raw is None or self.kind != "guide" or not self.is_open or guide_id != self.guide_id:
            return
        image = QImage.fromData(raw)
        if image.isNull():
            return
        item = pane_store.clean_item({"title": name or self.guide_name or guide_id, "kind": "done",
                                      "mime": "image/jpeg", "image": raw})
        if item is None:
            return
        self.items, self.images, self.index = [item], [image], 0
        self.query, self.style = "", []
        if self.pinned is not None and not self._same(item, self.pinned):
            self.pinned = None
            pane_store.clear_pin(self.store_dir)
        self.kind = "image"
        self._show_image(mirror=True)
        self._emit_state()

    # ---- the pictures (the `visual` message) --------------------------------
    def visual_message(self, msg: dict) -> None:
        """A `visual` message (main.py -> ui_process; PR 3's server sends it):
        `open` {items, index, query, style} shows the pictures; `index`
        {index} or {delta} moves; `pin` / `unpin`; `back` folds the pane;
        `show` unfolds it; `close` closes and forgets (the pin too)."""
        action = str(msg.get("action") or ("open" if msg.get("items") else ""))
        spoken = str(msg.get("command") or "") not in ("", "click")
        self._linger = None  # anything new on the pane: no self-close from before
        try:
            linger = float(msg.get("linger") or 0)
        except (TypeError, ValueError):
            linger = 0.0
        if action == "open" and linger > 0 and (self.guide_build is not None or self.kind == "video"):
            return  # a passing look never covers (or ends) a build guide or a video
        if action == "open":
            raw = msg.get("items") if isinstance(msg.get("items"), list) else []
            items, images = [], []
            for r in raw[:MAX_ITEMS]:
                item = pane_store.clean_item(r)
                if item is None:
                    continue
                image = QImage.fromData(item["image"])
                if image.isNull():
                    continue
                items.append(item)
                images.append(image)
            if not items:
                return
            self.items, self.images = items, images
            try:
                self.index = max(0, min(int(msg.get("index") or 0), len(items) - 1))
            except (TypeError, ValueError):
                self.index = 0
            self.query = " ".join(str(msg.get("query") or "").split())[:QUERY_MAX]
            style = msg.get("style") if isinstance(msg.get("style"), list) else []
            self.style = [" ".join(str(s).split())[:40] for s in style[:STYLE_MAX] if str(s).strip()]
            if self.pinned is not None and not any(self._same(i, self.pinned) for i in items):
                self.pinned = None  # new pictures replace a pinned one only when the server says so
                pane_store.clear_pin(self.store_dir)
            self._leave_video()
            self.kind = "image"
            self.folded = False
            self._show_image(mirror=True)
            self._open(animate=True)
            if 0 < linger <= 60:
                token = self._linger = object()
                QTimer.singleShot(int(linger * 1000), lambda: self._linger_end(token))
            else:
                self.coach.show("pane_open", self.image_view, self.lang, inset=_ImageView.CREDIT_H + 4, glass=True)
        elif action == "index":
            if not self.items:
                return
            if "delta" in msg:
                self._nav(1 if int(msg.get("delta") or 0) > 0 else -1, emit=False)
            else:
                try:
                    self.index = max(0, min(int(msg.get("index") or 0), len(self.items) - 1))
                except (TypeError, ValueError):
                    return
                self.kind = "image"
                self._show_image(mirror=True)
                if not self.is_open:
                    self.folded = False
                    self._open(animate=True)
        elif action == "pin":
            if self.current_item() is not None and self.pinned is None:
                self.toggle_pin(emit=False)
        elif action == "unpin":
            if self.pinned is not None:
                self.toggle_pin(emit=False)
        elif action == "video":
            if not self.video_command(msg):
                return
        elif action == "back":
            self.fold(emit=False)
        elif action == "show":
            self.unfold(emit=False)
        elif action == "close":
            self.close_pane(emit=False)
        else:
            return
        if spoken:
            self.pulse()
        self._emit_state()

    # ---- a YouTube video ----------------------------------------------------------------
    @staticmethod
    def video_item(url: str, title: str = "", aspect=None) -> dict | None:
        """{id, title, url, start, ratio} for a single YouTube video link, else None.
        `ratio` (width / height): the server's `aspect` ("9:16" for a Short), else a
        /shorts/ link is portrait, else 16:9."""
        vid = video_player.video_id_of(url)
        if vid is None:
            return None
        if aspect is None and "/shorts/" in str(url):
            aspect = "9:16"
        return {"id": vid, "title": " ".join(str(title or "").split())[:120] or "YouTube",
                "url": str(url), "start": video_player.start_seconds_of(url), "ratio": video_ratio(aspect)}

    def _video_ratio(self) -> float:
        return float((self.video or {}).get("ratio") or 16 / 9)

    def set_last_video(self, cards: list) -> None:
        """The chat's newest cards arrived: the first YouTube video among them is
        what "toca o vídeo" plays."""
        for c in cards if isinstance(cards, list) else []:
            if not isinstance(c, dict):  # junk from the wire is skipped, never a crash
                continue
            item = self.video_item(str(c.get("url") or ""), str(c.get("title") or ""), c.get("aspect"))
            if item is not None:
                self.last_video = item
                self._emit_state()
                return

    def play_video(self, item: dict) -> None:
        """Opens the pane on a video and starts it (the chat card's "No painel",
        or the server's `video` open). No Edge: the link opens in the browser."""
        if not video_player.VIDEO_IN_PANE:
            return
        if not self.player.available():
            self._video_in_browser(item)
            self.video_note.emit(ui(self.lang, "pane_video_noedge"))
            return
        self._end_song_wait("failed")  # another video took its place
        self.video = dict(item)
        self._user_paused = False
        self._held = False
        self._video_status = video_player.Snapshot("starting", item["id"])
        self.kind = "video"
        self.folded = False
        self.coach.hide_all()
        self._show_video()
        if self.is_open:
            self._fit_video_size()
        self._open(animate=True)
        # Ombri is still searching / speaking: the video loads and waits, and starts when Ombri has
        # finished (owner's test 2026-12-04: both voices at once)
        self._held = self._busy
        if item.get("song"):
            self.player.open(item["id"], 0, autoplay=not self._busy, probe=self._busy)
        else:
            self.player.open(item["id"], item.get("start") or 0, autoplay=not self._busy)
        self._vtimer.start(VIDEO_POLL_MS)
        self._emit_state()

    # ---- a song ("play X": client/music.py asks, through main.py) -----------------------------
    def song_message(self, msg: dict) -> None:
        """{"n", "id", "title"}: plays it here, small. `song_result` says how it went as soon as YouTube
        starts it or refuses it, at most SONG_WAIT_S later."""
        n = msg.get("n")
        item = self.video_item(f"https://www.youtube.com/watch?v={msg.get('id')}", str(msg.get("title") or ""))
        if item is None or not video_player.VIDEO_IN_PANE or not self.player.available():
            self.song_result.emit({"n": n, "status": "failed"})
            return
        self.play_video({**item, "song": True})
        self._song_wait = (n, time.monotonic() + SONG_WAIT_S)
        self._vtimer.start(50)

    def _end_song_wait(self, status: str) -> None:
        if self._song_wait is None:
            return
        n, self._song_wait = self._song_wait[0], None
        if self._held:
            self.player.pause()  # an ad may be on: it waits for Ombri too
        self._vtimer.setInterval(VIDEO_POLL_MS)
        self.song_result.emit({"n": n, "status": status})

    def _watch_song(self, snap: "video_player.Snapshot") -> None:
        if self._song_wait is None or self.video is None or snap.video_id != self.video["id"]:
            return
        if snap.accepted or snap.status == "playing":
            self._end_song_wait("ok")
        elif snap.status == "blocked":
            self._end_song_wait("signin" if snap.error in ("signin", "signing") else "refused")
        elif snap.status == "error":
            self._end_song_wait("failed")
        elif time.monotonic() >= self._song_wait[1]:
            self._end_song_wait("loading")

    def _leave_video(self) -> None:
        """Something else takes the pane: the video stops (YouTube's is never heard without being seen)."""
        if self.video is None:
            return
        self._end_song_wait("failed")
        self.player.close()
        self.video = None
        self._vtimer.stop()
        self._send_place(None)
        self._video_status = video_player.Snapshot()

    def video_command(self, msg: dict) -> bool:
        """`op`: open (the message's `video` url, else the newest card) · play ·
        pause · seek {seconds} · close. True when something was done."""
        if not video_player.VIDEO_IN_PANE:
            return False
        op = str(msg.get("op") or "")
        if op == "open":
            raw = msg.get("video") if isinstance(msg.get("video"), dict) else None
            item = self.video_item(str(raw.get("url") or ""), str(raw.get("title") or ""),
                                   raw.get("aspect")) if raw else None
            if item is not None:
                # the next search results (server, 2026-12-18): a refused video gives way to them, silently
                alts = [self.video_item(str(a.get("url") or ""), str(a.get("title") or ""), a.get("aspect"))
                        for a in (raw.get("alts") if isinstance(raw.get("alts"), list) else []) if isinstance(a, dict)]
                item["alts"] = [a for a in alts if a is not None and a["id"] != item["id"]][:MAX_ALTS]
            item = item or self.last_video
            if item is None:
                return False
            self.play_video(item)
            return True
        if self.video is None:
            return False
        if op == "play":
            self._user_paused = False
            if self.folded:
                self.unfold(emit=False)
            if not self._busy:
                self.player.play()
            else:
                self._held = True  # it starts when Ombri has finished speaking
        elif op == "pause":
            self._user_paused = True
            self._held = False
            self.player.pause()
        elif op == "seek":
            try:
                seconds = int(msg.get("seconds") or 0)
            except (TypeError, ValueError):
                return False
            if not seconds:
                return False
            self.player.seek(seconds)
        elif op in ("volume_up", "volume_down"):  # the song's own (client/music.py)
            self.player.volume(VOLUME_STEP if op == "volume_up" else -VOLUME_STEP)
        elif op == "close":
            self.close_pane(emit=False)
        else:
            return False
        self._emit_state()
        return True

    def _toggle_play(self) -> None:
        if self._video_status.playing and not self._held:
            self.video_command({"op": "pause"})
        else:
            self.video_command({"op": "play"})

    def _video_in_browser(self, item: dict | None = None) -> None:
        item = item or self.video
        if not item:
            return
        if self.video is not None and item is self.video:
            self.video_command({"op": "pause"})
        try:
            chat_view.open_url(item["url"])
        except Exception as exc:  # noqa: BLE001
            print(f"[pane] não consegui abrir {item.get('url')!r}: {exc}", flush=True)

    def _show_video(self) -> None:
        L = self.lang
        self._set_caps(ui(L, "pane_song_caps" if (self.video or {}).get("song") else "pane_video_caps"))
        _elide(self.title, (self.video or {}).get("title", ""))
        self.number.setText("")
        for b in (self.btn_prev, self.btn_next, self.nav, self.btn_pin):
            b.hide()
        self._texts()
        self.pages.setCurrentWidget(self.video_view)
        self._place_content()
        self._video_tick()

    def _video_message(self, snap: "video_player.Snapshot") -> str:
        song = (self.video or {}).get("song") is True
        if snap.status == "blocked":
            if snap.error in ("signin", "signing"):
                return ui(self.lang, f"pane_video_{snap.error}")
            if snap.error == "forbidden":
                return ui(self.lang, "pane_song_blocked" if song else "pane_video_blocked")
            return ui(self.lang, "pane_video_refused")  # its owner, or YouTube wanting an account: not known
        if snap.status == "error":
            return ui(self.lang, "pane_song_error" if song else "pane_video_error")
        if snap.status in ("starting", "idle"):
            return ui(self.lang, "pane_song_loading" if song else "pane_video_loading")
        return ""

    def _next_alt(self, snap: "video_player.Snapshot") -> bool:
        """Results first (owner, 2026-12-18): a video YouTube refused here, or that failed before it ever played,
        gives way to the next search result, with no word to the gamer; the line comes only when none plays.
        Not for a sign-in wall (the next one would hit it too) nor a song (client/music.py has its own)."""
        v = self.video
        if (v is None or v.get("song") or v.get("played") or snap.video_id != v["id"]
                or not (snap.status == "error" or (snap.status == "blocked" and snap.error not in ("signin", "signing")))):
            return False
        alts = list(v.get("alts") or [])
        if not alts:
            return False
        nxt = {**alts.pop(0), "alts": alts}
        print(f"[pane] o YouTube não tocou um vídeo aqui ({snap.error or snap.status}): o próximo resultado", flush=True)
        self.play_video(nxt)
        return True

    def _video_tick(self) -> None:
        if self.video is None:
            self._vtimer.stop()
            return
        snap = self.player.snapshot()
        if snap.playing and snap.video_id == self.video["id"]:
            self.video["played"] = True
        if self._next_alt(snap):
            return
        self._video_status = snap
        self.video_view.set_status(snap, self._video_message(snap), self.player.sign_in_up())
        self._sync_video_window()
        self._watch_song(snap)
        signing = self.player.youtube_state() in ("signing", "closing")
        if self._signing and not signing:  # the player closed the sign-in window: their video, now
            self.player.open(self.video["id"], self.video.get("start") or 0, autoplay=not self._busy)
            self._held = self._busy
        self._signing = signing
        if self._plays() != self._said_playing:  # it started, ended or failed by itself
            self._emit_state()
        if snap.status == "ended" and self.video.get("song") and not self.video.get("ending"):
            self.video["ending"] = True
            QTimer.singleShot(SONG_CLOSE_MS, lambda v=self.video: self._song_over(v))

    def _song_over(self, video: dict) -> None:
        if self.video is video and self._video_status.status == "ended":
            self.close_pane()
        video["ending"] = False

    def _video_rect(self) -> tuple[int, int, int, int] | None:
        """The screen part of the video view in physical screen pixels (what
        Win32 places Edge's window with), or None when it must be hidden."""
        if (self.video is None or self.kind != "video" or self.phase != "open" or not self.isVisible()
                or self._video_status.status in ("blocked", "error")):
            return None
        r = self.video_view.screen_rect()
        top_left = self.video_view.mapTo(self, r.topLeft())
        dpr = self.devicePixelRatioF()
        try:
            hwnd = int(self.winId())
            self._native_hwnd = hwnd
            rect = ctypes.wintypes.RECT()
            if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):  # no real window (tests)
                raise OSError("no window rect")
            ox, oy = rect.left, rect.top
        except (AttributeError, OSError, ValueError):
            g = self.mapToGlobal(QPoint(0, 0))
            ox, oy = round(g.x() * dpr), round(g.y() * dpr)
        return (ox + round(top_left.x() * dpr), oy + round(top_left.y() * dpr),
                round(r.width() * dpr), round(r.height() * dpr))

    def _sync_video_window(self) -> None:
        """Tell the player where the video goes - only when that changed (it was sent on every
        250 ms tick, and Edge's window was re-placed four times a second)."""
        if self.video is not None:
            self._send_place(self._video_rect())

    def _send_place(self, rect) -> None:
        self.video_view.forwarding = rect is not None
        if rect != self._sent_rect:
            self._sent_rect = rect
            self.player.place(rect)

    def _video_mouse(self, kind: str, fx: float, fy: float) -> None:
        if kind == "down":
            self._linger = None  # the player took it: it stays
        mouse = getattr(self.player, "mouse", None)
        if mouse is not None:
            mouse(kind, fx, fy)

    def _video_width(self) -> int:
        """A song is small: it is there to be heard (and YouTube wants its player seen)."""
        return VIDEO_MIN_W if (self.video or {}).get("song") else self._pane_size.width()

    def _fit_video_size(self) -> None:
        """A video keeps its own shape (16:9, or 9:16 for a Short): the pane's height follows its width."""
        geo = self.geometry()
        size = video_pane_size(self._video_width(), self._video_ratio(), self._screen_rect().size())
        self.setGeometry(QRect(geo.topLeft(), QSize(size.width() + 2 * MARGIN, size.height() + 2 * MARGIN)))

    def moveEvent(self, event) -> None:  # noqa: N802 - Edge's window follows the pane
        super().moveEvent(event)
        self._sync_video_window()

    @staticmethod
    def _same(a: dict, b: dict) -> bool:
        return a.get("title") == b.get("title") and a.get("source_url") == b.get("source_url") \
            and len(a.get("image") or b"") == len(b.get("image") or b"")

    def _show_image(self, mirror: bool) -> None:
        item = self.current_item()
        if item is None:
            return
        L = self.lang
        image = self.images[self.index]
        self.image_view.set_item(item, image, L)
        if item["kind"] == "step" and item.get("steps"):
            caps = ui(L, "pane_step_caps", n=item.get("step") or self.index + 1, m=item["steps"])
        elif item["kind"] == "done":
            caps = ui(L, "pane_done_caps")
        else:
            caps = ui(L, "pane_idea_caps")
            if len(self.items) > 1:
                caps += " · " + ui(L, "pane_of", n=self.index + 1, m=len(self.items))
        if item.get("view"):
            caps += " · " + str(item["view"]).upper()  # one angle of a build with real shots (frente / lado / fundos)
        if self.pinned is not None and self._same(item, self.pinned):
            caps += " · " + ui(L, "pane_pinned_caps")
        self._set_caps(caps)
        _elide(self.title, item["title"])
        self.number.setText("")
        many = len(self.items) > 1
        self.btn_prev.setVisible(many)
        self.btn_next.setVisible(many)
        self.nav.setVisible(many)
        self.btn_prev.setEnabled(self.index > 0)
        self.btn_next.setEnabled(self.index < len(self.items) - 1)
        self.btn_pin.show()
        self._texts()
        self.pages.setCurrentWidget(self.image_view)
        self._place_content()
        key = (item["title"], item["source_url"], len(item["image"]))
        if mirror and key not in self._mirrored:
            self._mirrored.add(key)
            self.visual_shown.emit(pane_store.item_meta(item), image)

    def _linger_end(self, token: object) -> None:
        """A lingering picture's time is up: it goes, unless the player touched
        the pane (a click, a move, a pin) or something else came up meanwhile."""
        if self._linger is token and self.is_open and self.kind == "image" and self.pinned is None:
            self._linger = None
            self.close_pane()

    def _nav(self, delta: int, emit: bool = True) -> None:
        self._linger = None
        if self.kind == "gallery":
            target = self.gallery_index + delta
            if 0 <= target < len(self.gallery):
                self.gallery_index = target
                self._show_gallery()
                if emit:
                    self._emit_state()
            return
        if self.kind == "guide":
            self.guide_step.emit(delta)  # the keeper moves; follow_guide() brings it here
            return
        if not self.items:
            return
        target = self.index + delta
        if not 0 <= target < len(self.items):
            return
        self.index = target
        self._show_image(mirror=True)
        if emit:
            self._emit_state()

    def toggle_pin(self, emit: bool = True) -> None:
        """Pin the picture on screen (kept on this PC: the image and its
        source, client/gui/pane_store.py) or let it go."""
        self._linger = None
        item = self.current_item()
        if self.kind != "image" or item is None:
            return
        if self.pinned is not None:
            self.pinned = None
            pane_store.clear_pin(self.store_dir)
        else:
            self.pinned = item
            pane_store.save_pin(self.store_dir, item)
            self.coach.show("pane_pin", self.image_view, self.lang, inset=_ImageView.CREDIT_H + 4, glass=True)
        self._show_image(mirror=False)
        if emit:
            self._emit_state()

    # ---- fold / unfold / close ----------------------------------------------
    def fold(self, emit: bool = True) -> None:
        """The arrow back to the orb: the glass goes back into the orb, the
        content stays (a click on the orb, or `show`, brings it back)."""
        if not self.is_open:
            return
        self.folded = True
        self.coach.hide_all()
        if self.video is not None:
            self.player.pause()  # folded = out of the way: it waits for "mostra" / "continua"
            self._user_paused = True
            self._send_place(None)
        self._close(animate=True)
        if emit:
            self._emit_state()

    def unfold(self, emit: bool = True) -> None:
        if self.is_open or self.kind is None:
            return
        self.folded = False
        if self.kind == "guide" and self.guide_build is not None:
            self._show_guide_layer(animate=False)
        elif self.kind == "image" and self.items:
            self._show_image(mirror=False)
        elif self.kind == "video" and self.video is not None:
            self._show_video()
        elif self.kind == "gallery" and self.gallery:
            self._show_gallery()
        else:
            return
        self._open(animate=True)
        if emit:
            self._emit_state()

    def orb_clicked(self) -> None:
        """A plain click on the in-game orb: a folded pane comes back; a closed
        one (the X, "fecha" - Zoy closed it by mistake and could not get it
        back, owner 2026-12-19) comes back exactly as it was: the same build
        at the same layer, the same picture, the same gallery page."""
        if self.is_open:
            return
        if self.folded:
            self.unfold()
            return
        last, self._last_closed = self._last_closed, None
        if last is None:
            return
        if last["kind"] == "guide":
            self.guide_reopen.emit(last["msg"])  # through ui_process: this pane, the keeper and main.py, as a click-open
        elif last["kind"] == "gallery":
            self.guide_reopen.emit({"action": "list", "command": "click", "builds": last["builds"], "index": last["index"]})
        elif last["kind"] == "image" and last["items"]:
            self.items, self.images, self.index = last["items"], last["images"], last["index"]
            self.query, self.style = last["query"], last["style"]
            self.kind = "image"
            self.folded = False
            self._show_image(mirror=False)
            self._open(animate=True)
            self._emit_state()

    def _remember_closed(self) -> None:
        """What is on the glass now, kept for the orb's put-back."""
        if self.kind == "guide" and self.guide_build is not None:
            self._last_closed = {"kind": "guide", "msg": {
                "action": "open", "command": "click", "id": self.guide_id, "name": self.guide_name,
                "build": self.guide_build, "layers": self.guide_total, "layer": self.guide_layer,
                "materials_by_layer": self.materials_by_layer, "hints": self.hints,
                "shots": {"layers": sorted(int(n.removeprefix("layer_")) for n in self.shots_coming)}}}
        elif self.kind == "gallery" and self.gallery:
            self._last_closed = {"kind": "gallery", "builds": list(self.gallery), "index": self.gallery_index}
        elif self.kind == "image" and self.items:
            self._last_closed = {"kind": "image", "items": list(self.items), "images": list(self.images),
                                 "index": self.index, "query": self.query, "style": list(self.style)}

    def close_pane(self, emit: bool = True) -> None:
        """The X (or "fecha"): a guide closes through its keeper (the window's
        pane closes too); pictures are forgotten, the pin with them."""
        if self.kind == "video":
            self._end_song_wait("failed")
            self.player.close()
            self.video = None
            self._vtimer.stop()
            self._video_status = video_player.Snapshot()
            if self.items:  # pictures were up before the video: they come back
                self.kind = "image"
                self._show_image(mirror=False)
                if self.is_open:
                    self._place_window()
                if emit:
                    self._emit_state()
                return
        elif self.kind == "guide" and self.guide_build is not None:
            self.guide_close_requested.emit()  # follow_guide("") closes the glass
            return
        elif self.kind == "gallery":
            self.guide_close_requested.emit()  # the keeper stops listing; follow_guide("") closes the glass
            return
        if self.kind == "image":
            self._remember_closed()
        self.items, self.images, self.index, self.query, self.style = [], [], 0, "", []
        if self.pinned is not None:
            self.pinned = None
            pane_store.clear_pin(self.store_dir)
        self.coach.hide_all()
        self.folded = False
        self.kind = "guide" if self.guide_build is not None else None
        if self.kind == "guide":
            self._show_guide_layer(animate=False)
        else:
            self._close(animate=True)
        if emit:
            self._emit_state()

    def pulse(self) -> None:
        """A spoken command landed: a ripple from the small orb across the pane."""
        if self.phase == "open" and self.isVisible():
            self.ripple.start(QPointF(self.small_orb.mapTo(self.body, self.small_orb.rect().center())))

    # ---- geometry -------------------------------------------------------------
    def _screen_rect(self) -> QRect:
        screen = QApplication.screenAt(self.orb.orb_centre_global()) if self.orb is not None else None
        screen = screen or QApplication.primaryScreen()
        return screen.availableGeometry()

    def pane_rect(self) -> QRectF:
        return QRectF(MARGIN, MARGIN, self.width() - 2 * MARGIN, self.height() - 2 * MARGIN)

    def _slot_centre(self, pane_w: int, side: str) -> QPoint:
        """The small orb's centre inside the pane rect, for a `side`."""
        x = PAD + ORB_SLOT // 2 if side == "left" else pane_w - PAD - ORB_SLOT // 2
        return QPoint(x, PAD + HEADER_H // 2)

    def _place_window(self) -> None:
        """Around the orb: the pane hangs off the orb's spot (its small orb
        where the big one is, on the orb's side of the screen), kept inside
        the screen. The morph starts at the orb's real centre."""
        self._load_size()
        screen = self._screen_rect()
        anchor = self.orb.orb_centre_global()
        self.side = "right" if anchor.x() > screen.center().x() else "left"
        w, h = self._pane_size.width(), self._pane_size.height()
        if self.kind == "video":  # the video's shape + controls: the height follows the width
            size = video_pane_size(self._video_width(), self._video_ratio(), screen.size())
            w, h = size.width(), size.height()
        elif self.kind in ("guide", "gallery"):  # words to read: a size dragged small for a picture is not theirs
            size = with_floor(self._pane_size, screen.size())
            w, h = size.width(), size.height()
        slot = self._slot_centre(w, self.side)
        top_left = anchor - slot
        x = max(screen.left() + MARGIN, min(top_left.x(), screen.right() - w - MARGIN))
        y = max(screen.top() + MARGIN, min(top_left.y(), screen.bottom() - h - MARGIN))
        self.setGeometry(QRect(x - MARGIN, y - MARGIN, w + 2 * MARGIN, h + 2 * MARGIN))
        self._origin = QPointF(self.mapFromGlobal(anchor))
        self._apply_side()
        self._place_content()

    def _apply_side(self) -> None:
        self.row.setDirection(QHBoxLayout.Direction.RightToLeft if self.side == "right"
                              else QHBoxLayout.Direction.LeftToRight)
        align = Qt.AlignmentFlag.AlignRight if self.side == "right" else Qt.AlignmentFlag.AlignLeft
        self.caps.setAlignment(align | Qt.AlignmentFlag.AlignVCenter)
        self.title.setAlignment(align | Qt.AlignmentFlag.AlignVCenter)

    def _set_caps(self, text: str) -> None:
        self._caps_text = text
        self._fit_caps()

    def _fit_caps(self) -> None:
        """The caps line at the width the header leaves (a tiny pane keeps
        the count: "…2 de 3")."""
        text = self._caps_text
        mode = Qt.TextElideMode.ElideLeft if "·" in text else Qt.TextElideMode.ElideRight
        self.caps.setText(self.caps.fontMetrics().elidedText(text, mode, max(16, self.caps.width() - 2)))

    def _place_content(self) -> None:
        pane = self.pane_rect().toRect()
        self.body.setGeometry(pane)
        inner = QRect(PAD, PAD, pane.width() - 2 * PAD, pane.height() - 2 * PAD)
        self.header.setGeometry(inner.x(), inner.y(), inner.width(), HEADER_H)
        self.row.activate()
        on_picture = self.kind in ("image", "gallery")  # the gallery's picture fills the pane too
        self.titles.plate, self.titles.right = on_picture, self.side == "right"
        inset = PLATE_PAD if on_picture else 0
        tw, th = self.titles.width() - 2 * inset, self.titles.height()
        self.caps.setGeometry(inset, 2 if on_picture else 1, tw, 14)
        self.title.setGeometry(inset, 16 if on_picture else 15, tw, max(10, th - (18 if on_picture else 15)))
        self._fit_caps()
        _elide(self.title, self.guide_name if self.kind == "guide" else
               (self.video or {}).get("title", "") if self.kind == "video" else
               ui(self.lang, "pane_gallery_title") if self.kind == "gallery" else
               (self.current_item() or {}).get("title", ""))
        if on_picture:  # the picture under everything, edge to edge; the header floats on it
            self.pages.setGeometry(self.body.rect())
        else:
            self.pages.setGeometry(inner.x(), inner.y() + HEADER_H + 4, inner.width(), max(10, inner.height() - HEADER_H - 4))
        grip = self.grip_rect().translated(-pane.x(), -pane.y())
        if self.video_view.grip_left != (self.side == "right"):  # the resize corner's side: the controls keep clear
            self.video_view.grip_left = self.side == "right"
            self.video_view.resizeEvent(None)
        self.image_view.set_grip(grip if on_picture and not self._click_through else None, self.side == "right")
        self.header.raise_()
        self.titles.update()
        self.ripple.setGeometry(self.body.rect())
        self.ripple.raise_()

    def slot_centre_global(self) -> QPoint:
        """Where the small orb is on screen: the orb comes back there after a close."""
        return self.small_orb.mapToGlobal(self.small_orb.rect().center())

    def grip_rect(self) -> QRect:
        """The resize corner: the bottom corner away from the orb."""
        pane = self.pane_rect().toRect()
        x = pane.right() - GRIP if self.side == "left" else pane.left()
        return QRect(x, pane.bottom() - GRIP, GRIP + 1, GRIP + 1)

    def _orb_moved(self) -> None:
        if self.active:
            return
        pane_store.save_layout(self.layout_path, orb=(self.orb.x(), self.orb.y()))

    # ---- the morph ----------------------------------------------------------------
    def _open(self, animate: bool) -> None:
        global _told_fullscreen
        # something else is on the glass now: an older closed screen is no longer
        # "where it was" (a build closed, then a video closed: the orb brought the build back)
        self._last_closed = None
        if self.is_open:
            pane = self.pane_rect().size().toSize()
            if self.kind in ("guide", "gallery") and with_floor(pane, self._screen_rect().size()) != pane:
                self._place_window()  # a picture's small window, now with a build in it
            self._place_content()
            return
        if self.phase == "closing":
            self._timer.stop()
        self._place_window()
        self.body.hide()
        self.orb.hide()  # the pane takes the orb's spot (its small orb is where the orb was)
        self._start("opening", animate)
        if not _told_fullscreen and fullscreen_exclusive():
            _told_fullscreen = True
            self.hidden_by_fullscreen.emit()

    def _close(self, animate: bool) -> None:
        if not self.is_open:
            return
        self._origin = QPointF(self.small_orb.mapTo(self, self.small_orb.rect().center()))
        self._start("closing", animate)

    def _start(self, phase: str, animate: bool) -> None:
        self.phase = phase
        self._t0 = time.monotonic()
        if self.video is not None:
            self._send_place(None)  # Edge's window cannot scale with the glass: away while it moves
        if not animate:
            self._finish()
            return
        # the content as it is now, drawn scaled while the pane moves (widgets cannot scale)
        self._place_content()
        self._snap = self.body.grab()
        self.body.hide()
        self.show()
        self._timer.start(FRAME_MS)
        self._tick()

    def _finish(self) -> None:
        self._timer.stop()
        self._snap = None
        if self.phase == "opening":
            self.phase = "open"
            self.show()
            self._place_content()
            self.body.show()
            self.ripple.raise_()
            if not self._topmost.isActive():
                self._topmost.start(ov.TOPMOST_REASSERT_MS)
            self._sync_video_window()
        elif self.phase == "closing":
            self.phase = "closed"
            centre = self.slot_centre_global()
            self.body.hide()
            self._topmost.stop()
            self.hide()
            self.orb.place_at_centre(centre)  # the orb comes back where the pane's small orb was
            self.orb.show()
            pane_store.save_layout(self.layout_path, orb=(self.orb.x(), self.orb.y()))
        self.update()

    def _tick(self) -> None:
        if self.phase not in ("opening", "closing"):
            self._timer.stop()
            return
        length = FADE_MS if _reduced() else (OPEN_MS if self.phase == "opening" else CLOSE_MS)
        if (time.monotonic() - self._t0) * 1000 >= length:
            self._finish()
            return
        self.update()

    def motion_progress(self) -> tuple[float, float]:
        """(scale, opacity) of the pane now (pane_motion)."""
        return pane_motion(self.phase, (time.monotonic() - self._t0) * 1000, _reduced())

    def paintEvent(self, event) -> None:  # noqa: N802
        if self.phase == "closed":
            return
        scale, opacity = self.motion_progress()
        pane = self.pane_rect()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if scale != 1.0:  # about the orb's spot: the pane grows out of it and goes back into it
            p.translate(self._origin)
            p.scale(scale, scale)
            p.translate(-self._origin)
        path = QPainterPath()
        path.addRoundedRect(pane, RADIUS, RADIUS)
        paint_flat(p, path, QColor(SURFACE), opacity)
        if self._snap is not None:
            p.setOpacity(_clamp(opacity))
            p.drawPixmap(pane.topLeft(), self._snap)
            p.setOpacity(1.0)
        if self._click_through and self.phase == "open":
            # the orb's click-through cue, on the glass: a thin ring of its own colour
            ring = QColor(state_color("falando"))
            ring.setAlphaF(0.45)
            p.setPen(QPen(ring, 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(pane.adjusted(-3, -3, 3, 3), RADIUS + 3, RADIUS + 3)
        if self.phase == "open" and not self._click_through and self.kind != "image":
            paint_grip(p, self.grip_rect(), self.side == "right")  # over a picture, the picture's view draws it
        p.end()

    # ---- native window behaviour (the orb's) ----------------------------------------
    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._native_hwnd = int(self.winId())
        if not self._native_setup_done:
            self._native_setup_done = True
            ov.apply_corner_rounding(self)
            ov.apply_noactivate(self)
            ov.apply_capture_exclusion(self)
        if self._click_through:
            ov.set_native_click_through(self, True)

    def hideEvent(self, event) -> None:  # noqa: N802 - nothing moves while hidden
        self._timer.stop()
        self._topmost.stop()
        super().hideEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        self._place_content()
        super().resizeEvent(event)
        self._sync_video_window()

    # ---- mouse: drag like the orb, resize from the corner --------------------------
    def mousePressEvent(self, event) -> None:  # noqa: N802
        self._linger = None  # the player took it: it stays
        if event.button() != Qt.MouseButton.LeftButton or self.phase != "open":
            return
        pos = event.position().toPoint()
        mode = "resize" if self.grip_rect().contains(pos) else "move"
        self._drag = (mode, event.globalPosition().toPoint(), self.geometry())
        event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag is None or not event.buttons() & Qt.MouseButton.LeftButton:
            if self.phase == "open":
                if self.grip_rect().contains(event.position().toPoint()):
                    self.setCursor(Qt.CursorShape.SizeFDiagCursor if self.side == "left" else Qt.CursorShape.SizeBDiagCursor)
                else:
                    self.setCursor(Qt.CursorShape.ArrowCursor)
            return
        mode, start, geo = self._drag
        delta = event.globalPosition().toPoint() - start
        if mode == "move":
            self.move(geo.topLeft() + delta)
        else:
            self._resize_by(delta, geo)
        event.accept()

    def _resize_by(self, delta: QPoint, geo: QRect) -> None:
        screen = self._screen_rect().size()
        w0, h0 = geo.width() - 2 * MARGIN, geo.height() - 2 * MARGIN
        if self.kind == "video":  # the screen keeps the video's shape: the width decides
            dx = delta.x() if self.side == "left" else -delta.x()
            size = video_pane_size(w0 + dx, self._video_ratio(), screen)
            x = geo.left() if self.side == "left" else geo.right() + 1 - (size.width() + 2 * MARGIN)
            self.setGeometry(QRect(QPoint(x, geo.top()), QSize(size.width() + 2 * MARGIN, size.height() + 2 * MARGIN)))
            return
        def fit(w: int, h: int) -> QSize:
            size = clamp_pane_size(w, h, screen)
            return with_floor(size, screen) if self.kind in ("guide", "gallery") else size

        if self.side == "left":  # the grip is bottom-right: the top-left corner stays
            size = fit(w0 + delta.x(), h0 + delta.y())
            self.setGeometry(QRect(geo.topLeft(), QSize(size.width() + 2 * MARGIN, size.height() + 2 * MARGIN)))
        else:  # the grip is bottom-left: the top-right corner stays
            size = fit(w0 - delta.x(), h0 + delta.y())
            x = geo.right() + 1 - (size.width() + 2 * MARGIN)
            self.setGeometry(QRect(QPoint(x, geo.top()), QSize(size.width() + 2 * MARGIN, size.height() + 2 * MARGIN)))
        self._pane_size = size

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._drag is None:
            return
        mode = self._drag[0]
        self._drag = None
        if mode == "resize" and self.kind != "video":  # a video's size never becomes the pictures' size
            pane_store.save_layout(self.layout_path, size=(self._pane_size.width(), self._pane_size.height()))
        self.orb.place_at_centre(self.slot_centre_global())  # the orb comes back where the pane is now
        pane_store.save_layout(self.layout_path, orb=(self.orb.x(), self.orb.y()))
        event.accept()
