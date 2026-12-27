"""client/gui/motion.py — one motion language for the main window and the chat
(docs/chat_redesign.md, "Motion: every interaction point", 2026-11-23).

Every duration and easing curve in client/gui/ is defined once, here, so the
whole window moves the same way: ease-out cubic, short for small things, longer
for layout. What still bounces uses OVERSHOOT; the 0.3.0 direction is that
nothing does. The two files that keep their own numbers are shadow.py
and orb.py: tools/clips/ loads them beside an older checkout of `client`.
eval/auto_checks.py (motion_in_one_place) keeps durations and curves from being
typed in the other files.

`enabled()` is the single switch: False when Windows' "Show animations in
Windows" is off (SPI_GETCLIENTAREAANIMATION) or OMBRI_NO_MOTION=1 is set (the
harnesses use it so a check never waits on an animation). With motion off
every helper jumps straight to the end value.

`quiet()` is the other gate: True while the window is hidden or minimized or a
recognised game is in front. Continuous effects (the thinking row, the
newest answer's glow) stop their timers then - nothing animates while the
player plays.
"""
from __future__ import annotations

import ctypes
import math
import os
import re
import sys

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QEvent, QObject, QPointF, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QAbstractButton, QApplication, QGraphicsOpacityEffect, QWidget

FAST = 120      # hover, press, icon swaps
SMALL = 180     # a row fading in, a chip toggling
LAYOUT = 300    # the window widening, the tab content, a card collapsing
STAGGER = 60    # cards / link rows appearing one after another
RISE = 6        # px a new row rises while it fades in
LOOP_THINK = 2.4    # s, the thinking row's tilt and breath
LOOP_GLOW = 6.0     # s, the newest answer's glow (slow: owner asked for it diffused and quiet)
LOOP_RING = 1.6     # s, one turn of the ring around Ombri's mark while it thinks
LOOP_SHIMMER = 1.8  # s, the light sweeping across a stage's text ("Pensando…")
LOOP_MIC = 1.4      # s, the mic button's ring while Ombri listens
LOOP_BEAT = 0.55    # s, the canned talking beat in game (the overlay's orb, the pane's small orb)

# Everything below is ms unless it says s. Equal numbers under two names are two
# things that move on their own: change one without the other.

# Shared by several widgets
FLASH = LAYOUT * 2          # a short glow that fades: the Links tab's count, the build card's rim
ROW_STAGGER = STAGGER // 2  # the rows of a long list (Links, History) appearing one after another
RIPPLE_MS = 520             # the ring where a button was pressed

# The chat's tab pill
TAB_LEAD = 180          # the leading edge
TAB_TRAIL = 320         # when the trailing edge lands, its wait included
TAB_TRAIL_WAIT = 60     # the beat before the trailing edge follows
TAB_SQUASH = 160        # the squash on arrival

# The chat's input
TYPE_CHAR = 18          # a suggestion typed into the box: per character...
TYPE_MAX = 400          # ...and at most this for the whole text
PLUS_TURN = 220         # the + turning into an x

# The + menu's pills
MENU_RISE = 260
MENU_SINK = 140
MENU_STAGGER = 35
MENU_FADE_IN = 200
MENU_FADE_OUT = 140

# Settings
SETTING_ROW = 200       # a row opening or closing
SWITCH = 120            # a switch's knob crossing its track
PLAN_RISE = 260         # the "what will change" card coming up
PLAN_SINK = 160

# In game
OVERLAY_FADE = 500      # the orb fading when nothing happens
PANE_OPEN = 180         # the in-game window's scale and fade
PANE_CLOSE = 120
PANE_FADE = 240         # reduced motion: the plain fade, both ways
PANE_RIPPLE = 760       # a voice command's ring from the small orb across the window
LAYER_RIPPLE = 340      # a build's layer change, out from the grid's centre
MORPH_OPEN = 700        # the older drop-shaped open and close (build_pane.morph_progress)
MORPH_CLOSE = 660
MORPH_FACE = 160

# Other things that come and go
HINT_FADE = 600         # a first-run tip leaving
SKY_FADE = 600          # the Minecraft sky
REPORT_COUNT = 900      # the play report's big number counting up
REPORT_PARTICLE = (0.6, 1.2)  # s, shortest and longest life of a hidden game's dots
BAR_FILL = LAYOUT       # a progress bar's fill easing to its new value (client/gui/progress.py)
BAR_TWINKLE = 100       # ms between two frames of a bar's twinkle and light: 10 a second is plenty

FACE_FRAME = 33         # Ombri in the sidebar's head: a picture this often while its mood, its gaze or an eyelid moves
FACE_REST = 100         # ...and this often while only its hair and its bob sway (under 0.2 px between two pictures)
BACKDROP_FRAME = 120    # the theme's background (backdrop.py): slow on purpose, a mood and not a show
BACKDROP_TWINKLE = (0.25, 0.75)   # ...how fast a square or a spark lights and fades (radians a second, slowest and fastest)
BACKDROP_GLEAM = (0.035, 0.065)   # ...and how much of the window's width a line's gleam crosses in a second
# A place that moves (living_place.py; Harry, 2026-12-26, on a page he could play with): slow, like the rest
PLACE_FRAME = 66        # ...a picture this often: about twelve a second on Windows (its timers run some 16 ms late). Measured on a
                        # real screen (1500 x 900 pixels): a picture costs about 14 ms of processor, most of it Qt drawing again what
                        # lies over the layer; twelve a second are 18 % of one core, twenty-four 31 %, the pond's six 10 %. The boulevard's palms
                        # go about a pixel a second: twelve show that whole
PLACE_SWAY = 1.0        # a palm's sway, radians a second (each crown has its own pace beside it: one sway in six to nine seconds)
PLACE_GUST = 0.33       # ...the gusts that cross the street
PLACE_BREATH = 1.25     # a lamp's breath
PLACE_FLICKER = 7.0     # ...and the small flicker it has now and then
PLACE_FLICKER_NOW = 0.5   # ...how often "now and then" is
PLACE_PATROL = 2.6      # the patrol car: blue, then red, once in about two and a half seconds
PLACE_TWINKLE = 9.0     # ...and the twinkle of its lights
PLACE_ROAD = 0.9        # the reflections on the wet road
PLACE_WATER = 1.3       # the canyon's water: its rows slide from side to side, radians a second
PLACE_SWELL = 0.8       # ...and a longer, slower swell under that
PLACE_FALL = 170        # its waterfall: the dashes run down this many of the picture's pixels a second
PLACE_FALL_BEHIND = 0.65   # ...and a second sheet of them behind, this much slower
PLACE_FLY = 1.0         # its fireflies wander (each has its own pace beside it: once around in ten to twenty-five seconds)
PLACE_FLY_LIGHT = 1.0   # ...and light now and then (each its own pace: once in four to twelve seconds)
FACE_WATCH = 1000       # ...and how often it is asked whether it still may (a game in front, the window hidden)
THEME_WAVE = 520        # a look picked on the "Aparência" page spreads over the window in small squares (theme_wave.py)

# Ombri's other looks (s)
EYES_BLINK_EVERY = 4.6  # between blinks
EYES_BLINK = 0.14       # the lids stay shut
EYES_PULSE = 1.6        # the open eyes' pulse while listening
ATOM_LAP = 2.3          # the fastest ball's lap...
ATOM_LAP_STEP = 0.28    # ...and how much longer each next one takes
VOICE_RIPPLE = 1.5      # a ring from the voice, from birth to gone

# The glow (owner, 2026-11-23: "less conspicuous, a little more diffused").
GLOW_RGB = (226, 93, 208)   # magenta, the palette's thinking colour
GLOW_SPREAD = 26            # px the glow reaches outside a panel
GLOW_MAX_ALPHA = 0.07       # peak opacity of the glow's innermost ring
GLOW_MIN_ALPHA = 0.02

CURVE = QEasingCurve.Type.OutCubic
# The curves that are not CURVE. The 0.3.0 direction is "no bouncing": to drop the bounce
# everywhere (tab pill, + button and menu, volume badge, plan card), set OVERSHOOT = CURVE.
OVERSHOOT = QEasingCurve.Type.OutBack
LEAVE = QEasingCurve.Type.InCubic           # sinking away: starts slow, gone fast
SLOW_FADE = QEasingCurve.Type.InOutCubic    # the overlay's presence fade
EVEN = QEasingCurve.Type.Linear             # typing, and a move that shapes itself (the tab's squash)
RIPPLE_CURVE = QEasingCurve.Type.OutQuad    # the ring where a button was pressed
THEME_WAVE_CURVE = CURVE                    # the wave of a new look: fast from the click, slow at the window's edges

_cached: bool | None = None


def enabled() -> bool:
    global _cached
    if os.environ.get("OMBRI_NO_MOTION") == "1":
        return False
    if _cached is None:
        _cached = True
        if sys.platform.startswith("win"):
            try:
                value = ctypes.c_int(1)
                SPI_GETCLIENTAREAANIMATION = 0x1042
                if ctypes.windll.user32.SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION, 0,
                                                              ctypes.byref(value), 0):
                    _cached = bool(value.value)
            except Exception:  # noqa: BLE001 - no answer = animate, like Windows' own default
                _cached = True
    return _cached


_quiet_probe = None  # set by ui_process.main (client/gui/game_front.py): a zero-arg callable, True while a game is in front


def set_game_in_front_probe(probe) -> None:
    global _quiet_probe
    _quiet_probe = probe


def game_known() -> bool:
    """Someone told us how to see a game in front. Until then quiet() can't say one is: what sits
    over the game (the in-game window) must hold still."""
    return _quiet_probe is not None


def quiet(widget: QWidget | None = None) -> bool:
    """True when continuous animations must stop."""
    if not enabled():
        return True
    if widget is not None:
        win = widget.window()
        if not widget.isVisible() or win.isMinimized() or not win.isVisible():
            return True
    if _quiet_probe is not None:
        try:
            return bool(_quiet_probe())
        except Exception:  # noqa: BLE001
            return False
    return False


def tween(owner: QObject, start, end, ms: int, on_value, on_done=None,
          curve: QEasingCurve.Type = CURVE) -> QVariantAnimation | None:
    """Animate a value from `start` to `end`, calling `on_value(v)` each frame.
    With motion off it calls `on_value(end)` (and `on_done`) at once and
    returns None. The animation is parented to `owner`, so it dies with it."""
    if not enabled() or ms <= 0:
        on_value(end)
        if on_done:
            on_done()
        return None
    anim = QVariantAnimation(owner)
    anim.setStartValue(start)
    anim.setEndValue(end)
    anim.setDuration(ms)
    anim.setEasingCurve(curve)
    anim.valueChanged.connect(on_value)
    if on_done:
        anim.finished.connect(on_done)
    anim.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)
    return anim


def fade_in(widget: QWidget, ms: int = SMALL, rise: int = RISE, delay: int = 0) -> None:
    """A new row: opacity 0 -> 1 while it rises `rise` px (its top margin
    shrinks back to normal). New rows land at the bottom of a column, so the
    few pixels the row gives back never push anything else around. The
    opacity effect is removed at the end - an effect left on a widget costs a
    repaint pass for good."""
    if not enabled():
        return
    effect = QGraphicsOpacityEffect(widget)
    effect.setOpacity(0.0)
    widget.setGraphicsEffect(effect)
    m = widget.contentsMargins()
    top, bottom = m.top(), m.bottom()

    def step(v: float) -> None:
        if widget.graphicsEffect() is effect:
            effect.setOpacity(v)
        off = round(rise * (1.0 - v))
        widget.setContentsMargins(m.left(), top + off, m.right(), bottom)

    def done() -> None:
        widget.setContentsMargins(m.left(), top, m.right(), bottom)
        if widget.graphicsEffect() is effect:
            widget.setGraphicsEffect(None)

    def go() -> None:
        tween(widget, 0.0, 1.0, ms, step, done)

    step(0.0)
    if delay > 0:
        from PySide6.QtCore import QTimer
        QTimer.singleShot(delay, widget, go)
    else:
        go()


_RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")


def _sheet_radius(button: QWidget) -> float | None:
    """The corner radius the nearest style sheet gives this button at rest, or None."""
    want = {"QPushButton", f"QPushButton#{button.objectName()}"}
    w: QWidget | None = button
    while w is not None:
        found = None
        for names, body in _RULE.findall(w.styleSheet()):
            m = re.search(r"border-radius:\s*(\d+)px", body)
            if m and want & {n.strip() for n in names.split(",")}:
                found = float(m[1])
        if found is not None:
            return found
        w = w.parentWidget()
    return None


def button_shape(button: QWidget) -> QPainterPath:
    """The shape a button draws, so its ring stays inside it. A button that paints itself says
    `ripple_shape = (inset, radius)`, radius None = fully round; the others are read from their style sheet."""
    inset, radius = getattr(button, "ripple_shape", None) or (0, _sheet_radius(button) or 6)
    r = QRectF(button.rect())
    if inset:
        r.adjust(inset, inset, -inset, -inset)
    most = min(r.width(), r.height()) / 2
    radius = most if radius is None else min(radius, most)
    path = QPainterPath()
    path.addRoundedRect(r, radius, radius)
    return path


class _Ripple(QWidget):
    """A ring spreading from where a button was pressed, like a drop on water."""

    def __init__(self, button: QWidget, at) -> None:
        super().__init__(button)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setGeometry(button.rect())
        self._at = at
        self._shape = button_shape(button)
        self._t = 0.0
        r = button.rect()
        self._reach = math.hypot(max(at.x(), r.width() - at.x()), max(at.y(), r.height() - at.y()))
        self.show()
        self.raise_()
        tween(self, 0.0, 1.0, RIPPLE_MS, self._step, self.deleteLater, RIPPLE_CURVE)

    def _step(self, v: float) -> None:
        self._t = v
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setClipPath(self._shape)
        rad = 4 + self._reach * self._t
        fade = 1.0 - self._t
        fill = QColor(255, 255, 255, int(34 * fade))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fill)
        p.drawEllipse(QPointF(self._at), rad, rad)
        ring = QColor(255, 255, 255, int(70 * fade))
        p.setPen(QPen(ring, 1.4))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(self._at), rad, rad)
        p.end()


class _RippleFilter(QObject):
    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if (event.type() == QEvent.Type.MouseButtonPress and isinstance(obj, QAbstractButton)
                and obj.isEnabled() and enabled() and obj.width() > 24):
            try:
                _Ripple(obj, event.position().toPoint())
            except Exception:  # noqa: BLE001 - a ripple never breaks a click
                pass
        return False


_ripples: _RippleFilter | None = None


def install_ripples() -> None:
    """Every button in this process ripples when pressed (once per process)."""
    global _ripples
    app = QApplication.instance()
    if _ripples is not None or app is None:
        return
    _ripples = _RippleFilter(app)
    app.installEventFilter(_ripples)
