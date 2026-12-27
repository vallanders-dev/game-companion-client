"""client/gui/settings_panel.py — the Configurações view of the main window
(docs/agentic_chat.md, phase 1, 2026-11-21; a dashboard since painting.md §4/§5,
2026-12-02).

The same fields the settings window has (client/gui/token_dialog.py with
`--reason settings`): language, voice and "Ouvir", the token (empty = keep the
saved one), the games named by voice and "Esquecer", the game's volume while
Ombri talks, recordings, the follow-up window, voice commands, the play
history (saved only when changed here), and the own keys (Avançado). The
words come from the dialog's own table (token_dialog.UI) where it has them, so
the two never say different things; the save is client/gui/settings_save.submit(),
the same function the dialog calls.

Look (painting.md §4): a dark scroll view over one warm coral glow at the top
left, and rounded cards, one per group (Voz e idioma, Jogo, Privacidade,
Conta). Each row is 48 px - a status dot (blue on, grey off, coral needs
attention; the value text always beside it), the title, the value, a
chevron - and opens in place to show its real control (one open at a time).
The game volume is a scale with a raised badge and the month's activity grid
(§5), the same 1..8 contract as the old slider.

Nothing is written until "Salvar" (principle 3: a silent wrong write is worse
than a missed one). Every change shows on the plan card that rises from the
bottom: "Voz: Rigel -> Mira", "Manter" / "Desfazer" per change, "Manter
todas", and the light "Salvar" pill. Desfazer puts the old value back at once.
(Until 2026-12-02 a picked voice was saved on the spot - owner, 2026-11-23,
"Coffee was picked but the app stayed Altair" - the plan card now says plainly
that the pick is not saved yet, and Salvar saves it.) "Esquecer" (games named
by voice) is an action, not a setting: it still happens on the click.

What happens after a save is what happened after the dialog closed: nothing is
sent to client/main.py. The running copy reads the file between turns; a new
token applies at the next start. The panel reloads its fields from the file
each time the view opens (`reload()`).
"""
from __future__ import annotations

import html
import threading
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QRadialGradient
from PySide6.QtWidgets import (
    QAbstractButton, QCheckBox, QComboBox, QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLineEdit, QPushButton,
    QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from client import capture, ducking, music, voices
from client.config import (
    _read_user_settings, load_client_settings, load_duck_settings, load_follow_up_seconds, load_saved_token,
    load_saved_voice, load_show_in_recordings, load_spotify_connected, load_voice_commands, save_user_settings,
)
from client.gui.plain import PlainLabel, plain_tip
from client.gui import motion, themes, tokens
from client.gui.connections_panel import MoreButton, ServiceBody, ServiceIcon, YouTubeBody
from client.gui.fonts import BODY_FAMILY
from client.gui.own_keys_panel import AdvancedSection
from client.gui.progress import DotBar
from client.gui.settings_save import clean_token, submit
from client.gui.theme import DARK_THEME as T
from client.gui.token_dialog import UI as FORM_UI
from client.gui.ui_texts import ui
from client.gui.working import WorkingLine
from client.updater import local_version
from client.gui.widgets import (
    ALERT, CONTROL, CREAM, rgba as widgets_rgba, KEEP_BLUE, OK_GREEN, TEXT, TEXT_2, TEXT_3, _label, line_icon,
)

POLL_MS = 100
OPEN_MS = motion.SETTING_ROW
HAIR = QColor(255, 255, 255, tokens.HAIR_ALPHA)
CARD_FILL = tokens.PANEL
VOL_CARD = "#121316"
DUCK_MIN, DUCK_MAX = 1, 8     # 10% .. 80%, steps of 10 (the old slider's range)


class CheckRow(QCheckBox):
    """A checkbox whose text wraps: QCheckBox draws its own text on one line,
    too wide for a 440 px window, so the text is a wrapped label beside an
    empty box; clicking the label toggles the box. `text()`/`setText()` keep
    working on the label's words."""

    def __init__(self) -> None:
        super().__init__()
        self.label = _label(size=14)
        self.label.setWordWrap(True)
        self.label.setCursor(Qt.CursorShape.PointingHandCursor)
        self.label.mousePressEvent = lambda _event: self.toggle()  # type: ignore[method-assign]

    def setText(self, text: str) -> None:  # noqa: N802 - Qt's name
        self.label.setText(text)

    def text(self) -> str:
        return self.label.text()

    def row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(self, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(self.label, 1)
        return row


# ---------------------------------------------------------------------- the game volume (§5)
class VolumeWall(QWidget):
    """The wall at the end of the volume's bar: the last 20%, which nobody can set. Not a bar of dots:
    small bricks in the wall's colour (`tokens.WALL`) that close up towards the right, so it reads as a wall
    and never as an empty part of the bar that could be filled (Harry, 2026-12-24)."""

    BRICK = 4   # px, with a 1 px joint
    RADIUS = 6  # the bar's own frame (progress.SIZES["card"])

    def __init__(self, height: int) -> None:
        super().__init__()
        self.setFixedHeight(height)

    @property
    def color(self) -> str:
        return tokens.WALL

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)   # for the rounded ends only: the bricks sit on whole pixels
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(self.rect()), self.RADIUS, self.RADIUS)
        p.setClipPath(clip)
        s, cols = self.BRICK, max(1, self.width() // self.BRICK)
        for iy in range(self.height() // s):
            for ix in range(cols + 1):
                k = ix / cols                       # 0 at the bar, 1 at the far end
                solid = (ix + iy) % 2 == 0          # a brick of the checker; the others fill in towards the right
                if not solid and k < 0.45:
                    continue
                c = QColor(self.color)
                c.setAlphaF(0.30 + 0.65 * k if solid else 0.85 * (k - 0.45) / 0.55)
                p.fillRect(QRectF(ix * s, iy * s, s - 1, s - 1), c)


class VolumeScale(QWidget):
    """The game's volume while Ombri talks. It is a progress bar, so it is the app's one dotted bar
    (`progress.DotBar`) in the theme's colour, with the percentage beside it (Harry, 2026-12-24); the line and
    badge it had of its own are gone. The same 1..8 contract as the old QSlider (`value()`, `setValue()`,
    `valueChanged`), so settings_save is unchanged. A click or a drag on the bar, the wheel and Left/Right
    set it. Dragged, the fill stays under the pointer (no easing, no steps) and settles on the nearest 10% when
    let go. The game never goes over 80%: the bar ends there, full, against a wall, a second bar of a
    contrasting colour that holds the last 20% for good (Harry, 2026-12-24)."""

    valueChanged = Signal(int)
    H = 32   # the target to click; the bar in it is the "card" size

    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(self.H)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._value = 3
        self.texts = {"last": "", "when": "", "min": "", "max": ""}
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(tokens.S3)
        self._dragging = False
        self.ring = False   # the keyboard's ring: only when Tab brought the focus, never after a click
        both = QHBoxLayout()
        both.setSpacing(3)
        self.bar = DotBar("card")
        self.wall = VolumeWall(self.bar.bar_h)    # the 20% nobody can set
        for w, share in ((self.bar, DUCK_MAX), (self.wall, 10 - DUCK_MAX)):
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)   # the clicks are this widget's
            w.setMinimumWidth(0)
            both.addWidget(w, share)
        row.addLayout(both, 1)
        self.percent = _label("", size=13, weight=600, color=TEXT)
        self.percent.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.percent.setFixedWidth(40)   # "80%" at 13 px, so the bar never changes length
        self.percent.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.addWidget(self.percent)
        self._show()

    # -- the QSlider-like contract -------------------------------------------
    def value(self) -> int:
        return self._value

    def setValue(self, v: int) -> None:  # noqa: N802
        v = max(DUCK_MIN, min(DUCK_MAX, int(v)))
        if v == self._value:
            return
        self._value = v
        self._show()
        self.valueChanged.emit(v)

    def minimum(self) -> int:
        return DUCK_MIN

    def maximum(self) -> int:
        return DUCK_MAX

    def set_texts(self, **kw) -> None:
        """The words the old card drew round its line: now what the bar says when pointed at."""
        self.texts.update(kw)
        t = self.texts
        parts = [f"{t['last']}: {t['when']}"] if t["last"] and t["when"] else []
        if t["min"] and t["max"]:
            parts.append(f"{t['min']} {DUCK_MIN * 10}% · {t['max']} {DUCK_MAX * 10}%")
        self.setToolTip(" · ".join(parts))

    def _show(self) -> None:
        if not self._dragging:   # dragged, the fill is the pointer's
            self.bar.set_level(self._value / DUCK_MAX)
        self.percent.setText(f"{self._value * 10}%")

    def _along(self, x: float) -> float:
        """Where a point `x` of this widget falls along the bar, 0..1 (1 = the wall, 80%)."""
        return (x - self.bar.x()) / max(1.0, float(self.bar.width()))

    def value_at(self, x: float) -> int:
        return max(DUCK_MIN, min(DUCK_MAX, round(self._along(x) * DUCK_MAX)))

    # -- input ------------------------------------------------------------------
    def _follow(self, x: float) -> None:
        self.bar.jump(max(DUCK_MIN / DUCK_MAX, min(1.0, self._along(x))))
        self.setValue(self.value_at(x))

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self._dragging = True
            self._follow(event.position().x())

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._dragging:
            self._follow(event.position().x())

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self._show()   # settles on the step

    def wheelEvent(self, event) -> None:  # noqa: N802
        if not self.hasFocus():
            event.ignore()   # the wheel scrolls the page; it sets the volume only once the bar was picked
            return
        self.setValue(self._value + (1 if event.angleDelta().y() > 0 else -1))
        event.accept()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Down):
            self.setValue(self._value - 1)
        elif event.key() in (Qt.Key.Key_Right, Qt.Key.Key_Up):
            self.setValue(self._value + 1)
        else:
            super().keyPressEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802
        self.ring = event.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason)
        self.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self.ring = False
        self.update()
        super().focusOutEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        if not self.ring:
            return   # a click leaves no line round the bar (Harry, 2026-12-24: it looked poorly made)
        p = QPainter(self)   # the keyboard's ring: where the arrows will act
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(TEXT_3), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        r = QRectF(self.bar.geometry()).adjusted(0.5, -3.5, -0.5, 3.5)
        p.drawRoundedRect(r, tokens.R_SM, tokens.R_SM)
        p.end()


class PickList(QComboBox):
    """A list that sits on its row all the time. The wheel changes it only once it was picked (click or Tab):
    over a list nobody picked, the wheel scrolls the page, it does not change the language."""

    def __init__(self) -> None:
        super().__init__()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        # as wide as its longest name, but NOT with AdjustToContents: 20 ms after its names change, that one
        # resizes the list to its whole width whatever room its row has, and a frame drawn before the layout
        # puts it back shows it past the window's edge (2026-12-25). See `fit`.
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContentsOnFirstShow)

    def fit(self) -> None:
        """Its names changed: the width it asks its row for is measured again (picking the policy anew is
        what makes Qt forget the old width)."""
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContentsOnFirstShow)

    def wheelEvent(self, event) -> None:  # noqa: N802
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()


class Switch(QAbstractButton):
    """A row's ONE control when the setting is on or off (the references' rows). It shows and turns the row's
    check box, which stays the value the panel reads, compares and saves: nothing about saving changes.
    A 36 x 20 track in a 36 x 32 target, so the track ends where the row's buttons end. On, it takes the theme's
    colour, the one the bars and the main button take (Harry, 2026-12-24)."""

    def __init__(self, box: QCheckBox) -> None:
        super().__init__()
        self.box = box
        self.ripple_shape = (0, None)   # fully round, like the track (motion.button_shape)
        self.setCheckable(True)
        self.setChecked(box.isChecked())
        self._k = 1.0 if box.isChecked() else 0.0   # the knob: 0 off .. 1 on
        self._anim = None
        self.setFixedSize(36, 32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.toggled.connect(self._slide)
        self.clicked.connect(lambda: box.setChecked(self.isChecked()))
        box.toggled.connect(self.setChecked)

    def _slide(self, on: bool) -> None:
        def step(v: float) -> None:
            self._k = float(v)
            self.update()
        if self._anim is not None:
            try:
                self._anim.stop()
            except RuntimeError:
                pass
        self._anim = motion.tween(self, self._k, 1.0 if on else 0.0, motion.SWITCH if self.isVisible() else 0, step)

    def focusInEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().focusOutEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.4)
        k = max(0.0, min(1.0, self._k))
        off, on = QColor(CONTROL), QColor(tokens.ACCENT)
        track = QRectF(0, 6, 36, 20)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(*(round(a + (b - a) * k) for a, b in zip(off.getRgb()[:3], on.getRgb()[:3]))))
        p.drawRoundedRect(track, 10, 10)
        dim, lit = QColor(TEXT_2), QColor("#FFFFFF")
        p.setBrush(QColor(*(round(a + (b - a) * k) for a, b in zip(dim.getRgb()[:3], lit.getRgb()[:3]))))
        p.drawEllipse(QPointF(track.left() + 10 + 16 * k, track.center().y()), 7, 7)
        if self.hasFocus():
            p.setPen(QPen(QColor(TEXT_2), 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(track.adjusted(0.5, -2.5, -0.5, 2.5), 12.5, 12.5)
        p.end()


class DuckGrid(QWidget):
    """Card B of §5: 30 pills (10 x 3), one per day, oldest first: cream =
    many times that day, dark with a hairline = a few, near-black = none."""

    MANY = 5
    H = 156

    def __init__(self) -> None:
        super().__init__()
        self.counts: list[int] = [0] * 30
        self.texts = {"title": "", "period": "", "many": "", "few": "", "none": ""}
        self.setFixedHeight(self.H)

    def set_counts(self, counts: list[int]) -> None:
        self.counts = (list(counts) + [0] * 30)[:30]
        self.update()

    def has_data(self) -> bool:
        return any(c > 0 for c in self.counts)

    @staticmethod
    def kind(count: int) -> str:
        return "many" if count >= DuckGrid.MANY else "few" if count > 0 else "none"

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        card = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(HAIR, 1))
        p.setBrush(QColor(VOL_CARD))
        p.drawRoundedRect(card, 18, 18)
        # header: a round dark icon, the title, the period pill
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#1E2027"))
        p.drawEllipse(QPointF(30, 28), 13, 13)
        p.drawPixmap(23, 21, line_icon("speaker", TEXT_2, 14).pixmap(14, 14))
        f = QFont(BODY_FAMILY)
        f.setPixelSize(13)
        f.setWeight(QFont.Weight.DemiBold)
        p.setFont(f)
        p.setPen(QColor(TEXT))
        p.drawText(QRectF(50, 18, self.width() - 150, 20), Qt.AlignmentFlag.AlignVCenter, self.texts["title"])
        sm = QFont(BODY_FAMILY)
        sm.setPixelSize(11)
        p.setFont(sm)
        pw = QFontMetrics(sm).horizontalAdvance(self.texts["period"]) + 20
        pill = QRectF(self.width() - 16 - pw, 18, pw, 20)
        p.setPen(QPen(HAIR, 1))
        p.setBrush(QColor("#1E2027"))
        p.drawRoundedRect(pill, 10, 10)
        p.setPen(QColor(TEXT_2))
        p.drawText(pill, Qt.AlignmentFlag.AlignCenter, self.texts["period"])
        # the grid
        cols, gap = 10, 6
        left, top = 16.0, 52.0
        cw = (self.width() - 2 * left - (cols - 1) * gap) / cols
        ch = 16.0
        for i, n in enumerate(self.counts):
            r, c = divmod(i, cols)
            cell = QRectF(left + c * (cw + gap), top + r * (ch + gap), cw, ch)
            k = self.kind(n)
            if k == "many":
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(CREAM))
            elif k == "few":
                p.setPen(QPen(QColor("#3A3D44"), 1))
                p.setBrush(QColor("#2A2C31"))
            else:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor("#18191D"))
            p.drawRoundedRect(cell.adjusted(0.5, 0.5, -0.5, -0.5), ch / 2, ch / 2)
        # the legend
        y = top + 3 * (ch + gap) + 6
        x = left
        p.setFont(sm)
        for key, fill, edge in (("many", CREAM, None), ("few", "#2A2C31", "#3A3D44"), ("none", "#18191D", None)):
            p.setPen(QColor(TEXT_3))
            text = self.texts[key]
            tw = QFontMetrics(sm).horizontalAdvance(text)
            p.drawText(QRectF(x, y, tw + 2, 16), Qt.AlignmentFlag.AlignVCenter, text)
            x += tw + 6
            p.setPen(QPen(QColor(edge), 1) if edge else Qt.PenStyle.NoPen)
            p.setBrush(QColor(fill))
            p.drawRoundedRect(QRectF(x, y + 4, 14, 8), 4, 4)
            x += 26
        p.end()


# ---------------------------------------------------------------------- rows and cards (§4)
class StatusDot(QWidget):
    COLORS = {"on": OK_GREEN, "off": "#4A4F5B", "attention": ALERT}

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(8, 8)
        self.state = "off"

    def set_state(self, state: str) -> None:
        self.state = state
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self.COLORS.get(self.state, TEXT_3)))
        p.drawEllipse(QRectF(0, 0, 8, 8))
        p.end()


class _Chevron(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(14, 14)
        self.angle = 0.0

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(7, 7)
        p.rotate(self.angle)
        pen = QPen(QColor(TEXT_3), 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawLine(QPointF(-2, -4), QPointF(2, 0))
        p.drawLine(QPointF(2, 0), QPointF(-2, 4))
        p.end()


class SettingRow(QWidget):
    """A setting, on the model of the references' rows (Harry, 2026-12-24): its title, one grey line that
    explains (`sub`), and ONE control at the right, there at once: nothing to open first, no status dot, no
    arrow. `body` goes under the row: always there (the volume's bar), or `folded` until the row's own button
    opens it in place (the token's field, the own keys; the height 200 ms OutCubic)."""

    toggled = Signal(object, bool)   # (row, open)
    MIN_H = 64

    def __init__(self, body: QWidget | None = None, control: QWidget | None = None, folded: bool = False) -> None:
        super().__init__()
        self.is_open = False
        self.control = control
        self.folded = bool(folded and body is not None)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        self.head = QWidget()
        h = QHBoxLayout(self.head)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(tokens.S3)
        self._fill_head(h)
        col.addWidget(self.head)
        self.clip = QWidget()  # the body's window: its height animates 0 <-> the body's
        c = QVBoxLayout(self.clip)
        c.setContentsMargins(0, 0, 0, 14)
        if body is not None:
            c.addWidget(body)
        self.body = body
        if self.folded:
            self.clip.setMaximumHeight(0)
        if self.folded or body is None:
            self.clip.hide()   # folded: nothing of it is on the page, for the eye or for Tab
        col.addWidget(self.clip)
        self._anim = None

    def _fill_head(self, h: QHBoxLayout) -> None:
        self.head.setMinimumHeight(self.MIN_H)
        words = QVBoxLayout()
        words.setContentsMargins(0, tokens.S3, 0, tokens.S3)
        words.setSpacing(2)
        words.addStretch(1)
        self.title = _label("", size=14, weight=500, color=TEXT)
        self.sub = _label("", size=12, color=TEXT_2)
        self.sub.setWordWrap(True)
        self.sub.hide()
        self.title.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Preferred)   # never cut by its control
        self.sub.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        for w in (self.title, self.sub):
            words.addWidget(w)
        words.addStretch(1)
        h.addLayout(words, 1)
        if self.control is not None:
            h.addWidget(self.control, 0, Qt.AlignmentFlag.AlignVCenter)
        # what the row showed before: kept for what reads them (the token's masked text, its state), never drawn
        self.value, self.dot, self.chev = _label("", size=13, color=TEXT_2), StatusDot(), _Chevron()
        for w in (self.value, self.dot, self.chev):
            w.setParent(self.head)
            w.hide()

    def set_open(self, on: bool, animate: bool = True) -> None:
        if not self.folded:
            return   # nothing folded: the control is on the row
        self.is_open = on
        if on:
            self.clip.show()
        end = self.clip.sizeHint().height() if on else 0
        start = self.clip.maximumHeight() if self.clip.maximumHeight() < 16777215 else self.clip.height()

        def step(v: float) -> None:
            self.clip.setMaximumHeight(int(round(v)))
            k = v / max(1.0, float(self.clip.sizeHint().height()))
            self.chev.angle = 90.0 * max(0.0, min(1.0, k))
            self.chev.update()

        def done() -> None:
            if self.is_open:
                self.clip.setMaximumHeight(16777215)  # grows with its content while open
            else:
                self.clip.hide()
            self.chev.angle = 90.0 if self.is_open else 0.0
            self.chev.update()
        if self._anim is not None:
            try:
                self._anim.stop()
            except RuntimeError:
                pass
        self._anim = motion.tween(self, float(start), float(end), OPEN_MS if animate else 0, step, done,
                                  curve=motion.CURVE)

    def set_texts(self, title: str, value: str, state: str, sub: str | None = None) -> None:
        """`sub`: the grey line (None leaves it as it is). `value` and `state` are no longer drawn."""
        self.title.setText(title)
        self.value.setText(value)
        self.dot.set_state(state)
        if sub is not None:
            self.sub.setText(sub)
            self.sub.setVisible(bool(sub))


class ConnectionRow(SettingRow):
    """A service (owner, 2026-12-17, like Claude's connector list): its icon, its name in bold over one
    grey line that says the state, a button when there is something to do, and "..." for the rest."""

    def __init__(self, icon: str, body: QWidget) -> None:
        self._icon = icon
        super().__init__(body, folded=True)
        self.head.setFixedHeight(60)
        self.head.setCursor(Qt.CursorShape.PointingHandCursor)
        self.head.mouseReleaseEvent = lambda e: (  # type: ignore[method-assign]
            self.toggled.emit(self, not self.is_open) if e.button() == Qt.MouseButton.LeftButton else None)
        self.clip.setEnabled(False)  # closed: Tab goes past what nobody sees

    def _fill_head(self, h: QHBoxLayout) -> None:
        h.setSpacing(12)
        h.addWidget(ServiceIcon(self._icon))
        words = QVBoxLayout()
        words.setSpacing(1)
        words.addStretch(1)
        self.title = _label("", size=14, color=TEXT)
        self.title.setStyleSheet(self.title.styleSheet() + " font-weight: 600;")
        self.value = _label("", size=12, color=TEXT_2)
        for w in (self.title, self.value):
            w.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            words.addWidget(w)
        self.working = WorkingLine(size=12, color=TEXT_2)  # in the value's place
        self.working.hide()
        words.addWidget(self.working, 0, Qt.AlignmentFlag.AlignLeft)
        words.addStretch(1)
        h.addLayout(words, 1)
        self.act = SettingsPanel._button()
        self.act.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.act.hide()
        h.addWidget(self.act)
        self.chev = MoreButton()
        self.chev.clicked.connect(lambda: self.toggled.emit(self, not self.is_open))
        h.addWidget(self.chev)

    def set_open(self, on: bool, animate: bool = True) -> None:
        self.clip.setEnabled(on)
        super().set_open(on, animate)

    def set_texts(self, title: str, value: str, more: str, act: str = "", waiting: bool = False) -> None:
        """`more`: what "..." is called by a screen reader. `act`: the button, "" for none.
        `waiting`: the value is something being done (client/gui/working.py)."""
        self.title.setText(title)
        self.value.setText(value)
        self.value.setVisible(not waiting)
        self.working.setVisible(waiting)
        self.working.set_text(value if waiting else "", waiting)
        self.value.setToolTip(plain_tip(value))
        self.chev.setAccessibleName(f"{title}: {more}")
        self.chev.setAccessibleDescription(value)
        self.chev.setToolTip(more)
        self.act.setText(act)
        self.act.setAccessibleName(f"{title}: {act}")
        self.act.setVisible(bool(act))


class SettingsCard(QFrame):
    """Radius 16, padding 16, a caps title, rows separated by 1 px hairlines."""

    def __init__(self) -> None:
        super().__init__()
        self.col = QVBoxLayout(self)
        self.col.setContentsMargins(16, 14, 16, 2)
        self.col.setSpacing(0)
        self.caps = _label(name="caps")
        self.col.addWidget(self.caps)
        self.col.addSpacing(4)
        self.rows: list[SettingRow] = []
        self.flat = False

    def set_flat(self, on: bool) -> None:
        """In the sheet: no frame and no fill, the rows lie on the panel with their hairlines (few boxes)."""
        self.flat = bool(on)
        self.col.setContentsMargins(0, 0, 0, 0) if on else self.col.setContentsMargins(16, 14, 16, 2)
        self.update()

    def add(self, row: SettingRow) -> SettingRow:
        if self.rows:
            line = QFrame()
            line.setFixedHeight(1)
            line.setStyleSheet("background: rgba(255,255,255,0.07);")
            self.col.addWidget(line)
        self.rows.append(row)
        self.col.addWidget(row)
        return row

    def paintEvent(self, event) -> None:  # noqa: N802
        if self.flat:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(HAIR, 1))
        fill = QColor(CARD_FILL)
        fill.setAlphaF(0.94)
        p.setBrush(fill)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 16, 16)
        p.end()


def paint_glow(widget: QWidget) -> None:
    """One soft coral glow behind the first card, painted on the whole panel
    (not inside the scroll view, whose inner box cut it into a hard-edged
    rectangle - owner, 2026-12-02). The circle is centred well inside the
    panel and has faded to nothing before it reaches any edge, so no edge
    ever shows. It stays still while the cards scroll over it."""
    w, h = widget.width(), widget.height()
    r = min(w * 0.36, h * 0.45)  # reaches 0 exactly at the left edge, never past it
    c = QPointF(w * 0.36, min(h * 0.5, r + 40.0))
    g = QRadialGradient(c, r)
    for at, alpha in ((0.0, 18), (0.35, 11), (0.65, 4), (0.85, 1), (1.0, 0)):
        g.setColorAt(at, QColor(255, 107, 74, alpha))
    p = QPainter(widget)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.fillRect(widget.rect(), g)
    p.end()


# ---------------------------------------------------------------------- the plan card (§4)
class _Pill(QPushButton):
    def __init__(self, kind: str) -> None:
        super().__init__()
        self.kind = kind
        self.setFixedHeight(22)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if kind == "keep":
            css = f"background: {KEEP_BLUE}; color: #FFFFFF; border: none;"
        else:
            css = f"background: transparent; color: {TEXT_2}; border: 1px solid rgba(255,255,255,0.13);"
        self.setStyleSheet(f"QPushButton {{ {css} border-radius: 11px; font-size: 11px; padding: 0 9px; "
                           f'font-family: "{BODY_FAMILY}"; }}')


class PlanCard(QWidget):
    """Rises from the bottom of the settings view when something changed:
    "Mudanças" + "não salvas" + "1 de 3 decididas"; one row per change with
    "Manter" / "Desfazer" (after Manter, a "Mantida" chip); "3 mudanças",
    "Manter todas" and the light "Salvar" pill."""

    keep = Signal(str)
    revert_one = Signal(str)
    keep_all = Signal()
    save = Signal()
    SLIDE = 16

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.lang = "pt"
        self.kept: set[str] = set()
        self.changes: list[tuple[str, str, str, str]] = []  # (field, label, old, new)
        self._shown = 0.0
        self.effect = QGraphicsOpacityEffect(self)
        self.effect.setOpacity(0.0)
        self.setGraphicsEffect(self.effect)
        col = QVBoxLayout(self)
        col.setContentsMargins(14, 12, 14, 10)
        col.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(8)
        self.title = _label("", size=13, weight=700)
        head.addWidget(self.title)
        self.chip = _label("", size=10)
        themes.styled(self.chip, lambda: f"font-size: 10px; color: {tokens.ACCENT}; background: {widgets_rgba(tokens.ACCENT, 0.12)}; "
                                         "border-radius: 8px; padding: 1px 7px;")
        head.addWidget(self.chip)
        head.addStretch(1)
        self.count = _label("", size=11, color=TEXT_3)
        head.addWidget(self.count)
        col.addLayout(head)
        self.list_box = QFrame()
        self.list_box.setObjectName("planlist")
        self.list_box.setStyleSheet("QFrame#planlist { background: #111318; border: 1px solid rgba(255,255,255,0.07);"
                                    " border-radius: 10px; }")
        self.list = QVBoxLayout(self.list_box)
        self.list.setContentsMargins(10, 6, 8, 6)
        self.list.setSpacing(2)
        col.addWidget(self.list_box)
        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.total = _label("", size=11, color=TEXT_3)
        foot.addWidget(self.total, 1)
        self.keep_all_btn = QPushButton()
        self.keep_all_btn.setObjectName("textlink")
        self.keep_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.keep_all_btn.clicked.connect(self.keep_all.emit)
        foot.addWidget(self.keep_all_btn)
        self.run = QPushButton()
        self.run.setObjectName("run")
        self.run.setFixedHeight(28)
        self.run.setCursor(Qt.CursorShape.PointingHandCursor)
        self.run.setIcon(_run_glyph())
        self.run.clicked.connect(self.save.emit)
        foot.addWidget(self.run)
        col.addLayout(foot)
        self.hide()

    def set_changes(self, changes: list[tuple[str, str, str, str]]) -> None:
        self.changes = list(changes)
        self.kept &= {c[0] for c in changes}
        while self.list.count():
            w = self.list.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        for field, label, old, new in self.changes:
            row = QWidget()
            r = QHBoxLayout(row)
            r.setContentsMargins(0, 3, 0, 3)
            r.setSpacing(8)
            ic = PlainLabel()
            ic.setPixmap(line_icon("gear", TEXT_3, 13).pixmap(13, 13))
            r.addWidget(ic)
            text = PlainLabel(f"<span style='color:{TEXT_2}'>{html.escape(str(label))}:</span> <span style='color:{TEXT_3}'>{html.escape(str(old))}</span>"
                          f" <span style='color:{TEXT_3}'>→</span> <b style='color:{TEXT}'>{html.escape(str(new))}</b>")
            text.setTextFormat(Qt.TextFormat.RichText)
            text.setStyleSheet("font-size: 12px;")
            text.setWordWrap(True)  # a long value wraps instead of losing its end
            text.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            r.addWidget(text, 1)
            if field in self.kept:
                chip = _label(ui(self.lang, "plan_kept"), size=11, color=OK_GREEN)
                r.addWidget(chip)
            else:
                k = _Pill("keep")
                k.setText("✓ " + ui(self.lang, "plan_keep"))
                k.clicked.connect(lambda _=False, f=field: self.keep.emit(f))
                u = _Pill("undo")
                u.setText("✕ " + ui(self.lang, "plan_undo"))
                u.clicked.connect(lambda _=False, f=field: self.revert_one.emit(f))
                r.addWidget(k)
                r.addWidget(u)
            row.setProperty("field", field)
            self.list.addWidget(row)
        n = len(self.changes)
        self.title.setText(ui(self.lang, "plan_title"))
        self.chip.setText(ui(self.lang, "plan_unsaved"))
        self.count.setText(ui(self.lang, "plan_decided", k=len(self.kept), n=n))
        self.total.setText(ui(self.lang, "plan_one" if n == 1 else "plan_many", n=n))
        self.keep_all_btn.setText(ui(self.lang, "plan_keep_all"))
        self.keep_all_btn.setVisible(len(self.kept) < n)
        self.adjustSize()
        self.set_up(bool(n))

    def rows(self) -> list[QWidget]:
        return [self.list.itemAt(i).widget() for i in range(self.list.count()) if self.list.itemAt(i).widget()]

    def set_up(self, on: bool) -> None:
        """Rise (16 px slide + fade, a spring) or sink away."""
        target = 1.0 if on else 0.0
        if on and not self.isVisible():
            self.show()
            self.raise_()
        if abs(target - self._shown) < 0.01 and (on == self.isVisible()):
            self.place()
            return

        def step(v: float) -> None:
            self._shown = v
            self.effect.setOpacity(max(0.0, min(1.0, v)))
            self.place()
        motion.tween(self, self._shown, target, motion.PLAN_RISE if on else motion.PLAN_SINK, step,
                     (None if on else self.hide), curve=motion.OVERSHOOT if on else motion.LEAVE)

    def card_height(self) -> int:
        """Height at the card's real width: a wrapped change line counts its
        second line, and the header never takes the slack."""
        lay = self.layout()
        w = self.width() if self.width() > 0 else 400
        return lay.heightForWidth(w) if lay.hasHeightForWidth() else self.sizeHint().height()

    def place(self) -> None:
        host = self.parentWidget()
        if host is None:
            return
        w = host.width() - 2 * 16
        self.setFixedWidth(max(200, w))
        h = self.card_height()
        y = host.height() - h - 12 + int(round(self.SLIDE * (1.0 - self._shown)))
        self.setGeometry(16, y, max(200, w), h)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        for i in range(1, 8):  # its own shadow: it floats over the list
            p.setPen(QPen(QColor(0, 0, 0, int(70 * (1 - i / 8) ** 2)), 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(-i + 0.5, -i + 2.5, i - 0.5, i + 1.5), 16 + i, 16 + i)
        p.setPen(QPen(QColor(255, 255, 255, 26), 1))
        p.setBrush(QColor("#1A1D24"))
        p.drawRoundedRect(r, 16, 16)
        p.end()


def _run_glyph():
    """The run pill's small ▶ in the dark ink."""
    from PySide6.QtGui import QIcon, QPixmap
    pm = QPixmap(20, 20)
    pm.setDevicePixelRatio(2)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath(QPointF(2.5, 1.5))
    path.lineTo(8.5, 5)
    path.lineTo(2.5, 8.5)
    path.closeSubpath()
    p.fillPath(path, QColor("#14161C"))
    p.end()
    return QIcon(pm)


# ---------------------------------------------------------------------- the panel
class SettingsPanel(QWidget):
    saved = Signal(str)  # "saved" (voice/options written) or "connected" (a new token accepted and written)
    language_picked = Signal(str)   # the rows were named again, in this language: the sheet's words follow them
    page_wanted = Signal(str)   # in the sheet: a row was opened from outside, show its page (settings_sheet.py)
    news_requested = Signal(str)  # a row of the Novidades card: show that announcement's panel again
    news_listed = Signal(bool)    # there is, or no longer is, an announcement to see again: the sheet shows or hides the page

    def __init__(self) -> None:
        super().__init__()
        self.ui_language = "pt"
        self.saved_token = ""
        self.history_was_on = False
        self.base: dict = {}          # what the file says: the plan card lists what differs from it
        self._result: tuple[str, str] | None = None
        self._worker: threading.Thread | None = None  # not None while a token check is in flight
        self._poll = QTimer(self)
        self._poll.setInterval(POLL_MS)
        self._poll.timeout.connect(self._check_result)
        self._loading = False
        self.in_sheet = False     # shown one group at a time inside the settings sheet
        self.page: str | None = None

        col = QVBoxLayout(self)
        self.col = col
        col.setContentsMargins(20, 6, 20, 0)
        col.setSpacing(6)
        self.title = _label(size=22, weight=600, heading=True)
        head = QHBoxLayout()
        head.addWidget(self.title, 1)
        # the version that is running: read once, an update only goes in when Ombri starts
        self.version = local_version()
        self.version_label = _label(size=13, color=TEXT_2)
        head.addWidget(self.version_label, 0, Qt.AlignmentFlag.AlignVCenter)
        col.addLayout(head)
        if self.version == "0.0.0":  # VERSION not readable: say nothing
            self.version_label.hide()
        self.intro = _label(name="sub")
        self.intro.setWordWrap(True)
        col.addWidget(self.intro)

        scroll = QScrollArea()
        self.scroll = scroll
        scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)   # Tab goes from control to control; the area itself shows no ring
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        host = QWidget()
        self.host = host
        form = QVBoxLayout(host)
        form.setContentsMargins(0, 12, 12, 12)  # 12 px between the cards and the scroll bar
        form.setSpacing(12)
        self.rows: list[SettingRow] = []

        # -- Voz e idioma ----------------------------------------------------------------
        self.card_voice = SettingsCard()
        self.language_box = PickList()
        for code, name in voices.LANGUAGES.items():
            self.language_box.addItem(name, code)
        self.switch_rows: list[tuple[SettingRow, CheckRow]] = []
        self.row_language = self._row(self.card_voice, control=self.language_box)
        voice_body = QWidget()
        vr = QHBoxLayout(voice_body)
        vr.setContentsMargins(0, 0, 0, 0)
        vr.setSpacing(8)
        self.voice_box = PickList()
        for box in (self.language_box, self.voice_box):
            # as wide as its longest name when there is room; in the smallest window it gives way to the row's
            # title, down to 110 px, and the name is cut in the list, not the title
            box.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            box.setMinimumWidth(110)
        self.listen_btn = self._button()
        self.listen_btn.clicked.connect(self._listen)
        vr.addWidget(self.listen_btn)
        vr.addWidget(self.voice_box)
        self.row_voice = self._row(self.card_voice, control=voice_body)
        self.voice_cmd_box = CheckRow()
        self.row_vcmd = self._switch_row(self.card_voice, self.voice_cmd_box)
        form.addWidget(self.card_voice)

        # -- Jogo --------------------------------------------------------------------------
        self.card_game = SettingsCard()
        duck_body = QWidget()
        db = QVBoxLayout(duck_body)
        db.setContentsMargins(0, 0, 0, 0)
        db.setSpacing(10)
        self.duck_box = CheckRow()
        self.duck_value = _label(size=12, color=TEXT_2)  # the sentence, over the bar it speaks of
        self.duck_value.setWordWrap(True)
        db.addWidget(self.duck_value)
        self.duck_slider = VolumeScale()
        db.addWidget(self.duck_slider)
        self.duck_grid = DuckGrid()
        db.addWidget(self.duck_grid)
        self.row_duck = self._switch_row(self.card_game, self.duck_box, duck_body)
        self.follow_box = CheckRow()
        self.row_follow = self._switch_row(self.card_game, self.follow_box)
        form.addWidget(self.card_game)

        # -- Conexões: the player's music (client/music.py) ------------------------------------
        self.card_connections = SettingsCard()
        self.card_connections.setStyleSheet(f"QPushButton#small:focus {{ border: 1px solid {TEXT_2}; }}"
                                            f"QPushButton#textlink:focus {{ color: {TEXT}; }}"
                                            f"QPushButton#small:disabled {{ background: transparent; color: {TEXT_3};"
                                            " border: 1px solid rgba(255,255,255,0.08); }")
        self.services = {s: ServiceBody(s) for s in ("spotify", "youtube_music")}
        self.youtube = YouTubeBody()
        self.youtube.setVisible(False)  # until ui_process gives the player (set_youtube)
        both = QWidget()  # the videos' and the songs' YouTube, one row
        lay = QVBoxLayout(both)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)
        lay.addWidget(self.youtube)
        lay.addWidget(self.services["youtube_music"])
        self.row_youtube = self._add_row(self.card_connections, ConnectionRow("youtube", both))
        self.row_youtube.act.clicked.connect(self._youtube_sign_in)
        self.row_spotify = self._add_row(self.card_connections, ConnectionRow("spotify", self.services["spotify"]))
        self.row_spotify.act.clicked.connect(lambda: self._spotify_connect(True))
        self.services["spotify"].switched.connect(self._spotify_connect)
        self._yt_timer = QTimer(self)  # its state changes by itself (the sign-in window closes)
        self._yt_timer.setInterval(700)
        self._yt_timer.timeout.connect(self._youtube_row)
        form.addWidget(self.card_connections)
        self.spotify_here = False
        for body in self.services.values():
            body.changed.connect(self._row_values)

        # -- Privacidade ---------------------------------------------------------------------
        self.card_privacy = SettingsCard()
        self.history_box = CheckRow()
        self.row_history = self._switch_row(self.card_privacy, self.history_box)
        self.rec_box = CheckRow()
        self.row_rec = self._switch_row(self.card_privacy, self.rec_box)
        # "Share my questions" (server/anon_questions.py): shown only when the server
        # advertises it (store on, privacy text live) - set_share_available().
        self.share_box = CheckRow()
        self.row_share = self._switch_row(self.card_privacy, self.share_box)
        self.row_share.setVisible(False)
        self.forget_btn = self._button()
        self.forget_btn.clicked.connect(self._forget_games)
        self.row_remembered = self._row(self.card_privacy, control=self.forget_btn)
        self.remembered_info = self.row_remembered.sub   # how many games: the row's grey line
        self.remembered_info.show()
        form.addWidget(self.card_privacy)

        # -- Conta -----------------------------------------------------------------------------
        self.card_account = SettingsCard()
        self.field = QLineEdit()
        self.field.returnPressed.connect(self._submit)
        self.token_btn = self._button()
        self.row_token = self._row(self.card_account, self._wrap(self.field), control=self.token_btn, folded=True)
        # Avançado: own keys for Voz / Ouvido, and the Links tab's "Limpar" (2026-11-23)
        self.advanced = AdvancedSection()
        self.keys_btn = self._button()
        self.row_keys = self._row(self.card_account, self.advanced, control=self.keys_btn, folded=True)
        for btn, row in ((self.token_btn, self.row_token), (self.keys_btn, self.row_keys)):
            btn.clicked.connect(lambda _=False, r=row: r.toggled.emit(r, not r.is_open))
        form.addWidget(self.card_account)

        # -- Aparência: the window's look, on screen and kept at once (client/gui/appearance.py) -----
        from client.gui.appearance import AppearanceCard
        self.card_look = AppearanceCard()
        form.addWidget(self.card_look)
        # -- Novidades: the announcements the server still sends, to see one again (client/news.py).
        # Hidden while there is none.
        self.card_news = SettingsCard()
        self.card_news.col.setContentsMargins(16, 14, 16, 10)
        self.news_rows: list[QPushButton] = []
        self.card_news.hide()
        form.addWidget(self.card_news)

        self.status = _label(size=13, color=TEXT_2)
        self.status.setWordWrap(True)
        form.addWidget(self.status)
        self.working = WorkingLine(size=13, color=TEXT_2)  # the token being checked
        self.working.hide()
        form.addWidget(self.working, 0, Qt.AlignmentFlag.AlignLeft)
        self.plan_room = QWidget()  # room under the last card while the plan card is up
        self.plan_room.setFixedHeight(0)
        form.addWidget(self.plan_room)
        form.addStretch(1)
        scroll.setWidget(host)
        col.addWidget(scroll, 1)
        col.addSpacing(12)

        # -- the plan card: floats over the bottom of the view --------------------------------
        self.plan = PlanCard(self)
        self.save_btn = self.plan.run
        self.plan.save.connect(self._submit)
        self.plan.keep.connect(self._keep)
        self.plan.keep_all.connect(self._keep_all)
        self.plan.revert_one.connect(self.revert)

        self.language_box.currentIndexChanged.connect(self._language_changed)
        self.voice_box.currentIndexChanged.connect(lambda _i: self._diff())
        self.field.textChanged.connect(lambda _t: self._diff())
        for box in (self.voice_cmd_box, self.follow_box, self.history_box, self.rec_box, self.share_box):
            box.toggled.connect(lambda _on: self._diff())
        self.duck_box.toggled.connect(self._duck_changed)
        self.duck_slider.valueChanged.connect(self._duck_changed)
        self.reload()

    def set_share_available(self, on: bool) -> None:
        """The server advertises "share_questions" (main_window.set_features)."""
        self.row_share.setVisible(bool(on))

    # ------------------------------------------------------------------ building blocks
    def _row(self, card: SettingsCard, body: QWidget | None = None, control: QWidget | None = None,
             folded: bool = False) -> SettingRow:
        return self._add_row(card, SettingRow(body, control, folded))

    def _switch_row(self, card: SettingsCard, box: CheckRow, body: QWidget | None = None) -> SettingRow:
        """A row whose control is a switch on `box`. The box stays the value (read, compared, saved); it and
        its words are not drawn: the words are the row's grey line."""
        for w in (box, box.label):
            w.setParent(self)
            w.hide()
        row = self._row(card, body, control=Switch(box))
        self.switch_rows.append((row, box))
        return row

    def _add_row(self, card: SettingsCard, row: SettingRow) -> SettingRow:
        card.add(row)
        row.toggled.connect(self._row_toggled)
        self.rows.append(row)
        return row

    @staticmethod
    def _wrap(inner) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        if isinstance(inner, QWidget):
            lay.addWidget(inner)
        else:
            lay.addLayout(inner)
        return w

    @staticmethod
    def _button() -> QPushButton:
        b = QPushButton()
        b.setObjectName("small")
        b.setFixedHeight(34)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        return b

    def set_news(self, items: list) -> None:
        """The Novidades card's rows: [{id, title}], newest first. A click asks for that panel again."""
        for button in self.news_rows:
            self.card_news.col.removeWidget(button)
            button.deleteLater()
        self.news_rows = []
        for item in items or []:
            news_id, title = str(item.get("id", "")), str(item.get("title", ""))
            if not news_id or not title:
                continue
            button = QPushButton(title)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFixedHeight(36)
            themes.styled(button, lambda: (   # the hover is the theme's colour, read when the theme changes
                f"QPushButton {{ text-align: left; background: transparent; border: none; color: {TEXT};"
                f" font-size: 14px; padding: 0; }} QPushButton:hover {{ color: {tokens.ACCENT}; }}"))
            button.clicked.connect(lambda _=False, i=news_id: self.news_requested.emit(i))
            self.card_news.col.addWidget(button)
            self.news_rows.append(button)
        self.card_news.setVisible(bool(self.news_rows) and self.page in (None, "news"))
        self.news_listed.emit(bool(self.news_rows))

    def _row_toggled(self, row: SettingRow, on: bool) -> None:
        """One folded row open at a time. A row with its control on it has nothing to open."""
        if not row.folded:
            return
        for other in self.rows:
            if other is not row and other.is_open:
                other.set_open(False)
        row.set_open(on)
        self._row_values()   # the row's button says what it does now

    def open_row(self, row: SettingRow) -> None:
        if self.in_sheet:
            for key, card in self.cards().items():
                if row in card.rows and key != self.page:
                    self.page_wanted.emit(key)
        self._row_toggled(row, True)

    # ------------------------------------------------------------------ in the sheet
    def cards(self) -> dict:
        """The groups, by the sheet's page keys (client/gui/settings_sheet.PAGES)."""
        return {"voice": self.card_voice, "game": self.card_game, "connections": self.card_connections,
                "privacy": self.card_privacy, "account": self.card_account, "look": self.card_look,
                "news": self.card_news}

    def set_sheet(self, on: bool) -> None:
        """Inside the settings sheet: no title, intro or glow of its own (the sheet names the page),
        and one group at a time (`set_page`)."""
        self.in_sheet = bool(on)
        for w in (self.title, self.intro):
            w.setVisible(not on)
        self.version_label.setVisible(not on and self.version != "0.0.0")
        self.col.setContentsMargins(tokens.S5 if on else 20, 0 if on else 6, tokens.S3 if on else 20, 0)
        for card in self.cards().values():
            card.caps.setVisible(not on)
            card.set_flat(on)
        self.set_page(self.page or "voice" if on else None)

    def set_sheet_tight(self, on: bool) -> None:
        """The sheet in a small window: thinner sides, so the rows keep the width they had as a page."""
        if self.in_sheet:
            self.col.setContentsMargins(tokens.S2 if on else tokens.S5, 0, tokens.S1 if on else tokens.S3, 0)

    def set_page(self, key: str | None) -> None:
        """One group's rows alone (None: all of them, the page the panel was before the sheet)."""
        self.page = key
        for k, card in self.cards().items():
            card.setVisible(key is None or k == key)
        if not self.news_rows:
            self.card_news.hide()   # Novidades with nothing to see again is never shown
        self.scroll.verticalScrollBar().setValue(0)

    # ------------------------------------------------------------------ values
    def show_advanced(self) -> None:
        """Opens "Chaves próprias" and scrolls to it (the own-key notice's "Abrir configurações")."""
        self.open_row(self.row_keys)
        QTimer.singleShot(OPEN_MS + 20, lambda: self.scroll.ensureWidgetVisible(self.advanced, 0, 0))

    def reload(self) -> None:
        """The saved values into the widgets - on build and each time the view
        opens, so a change made elsewhere (the dialog, play_history) shows."""
        self._loading = True
        self.saved_token = load_saved_token()
        start_voice = voices.get(load_saved_voice())
        self.ui_language = start_voice.language
        self.language_box.blockSignals(True)
        self.language_box.setCurrentIndex(max(0, self.language_box.findData(start_voice.language)))
        self.language_box.blockSignals(False)
        self._fill_voices(start_voice.key)
        self.field.setText("")
        duck_on, duck_level = load_duck_settings()
        self.duck_box.setChecked(duck_on)
        self.duck_slider.setValue(max(DUCK_MIN, min(DUCK_MAX, round(duck_level * 10))))
        self.rec_box.setChecked(load_show_in_recordings())
        # The morning report's play history (client/play_history.py). Saved only if
        # changed here: leaving it alone must not read as the player's "no".
        self.history_was_on = _read_user_settings().get("play_history") is True
        self.history_box.setChecked(self.history_was_on)
        # Saved only if changed here, like the play history: leaving it alone is not an answer.
        self.share_was_on = _read_user_settings().get("share_questions") is True
        self.share_box.setChecked(self.share_was_on)
        self.follow_box.setChecked(load_follow_up_seconds() > 0)
        self.voice_cmd_box.setChecked(load_voice_commands())
        self._set_status("")
        self.advanced.reload(self.ui_language)
        self.spotify_here = music.Backend().spotify_installed()
        self.duck_grid.set_counts(ducking.daily_counts(30))
        self._loading = False
        self.base = self._values()
        self.plan.kept.clear()
        self._relabel()

    def _values(self) -> dict:
        return {"language": self.language_box.currentData(), "voice": self.selected_voice(),
                "vcmd": self.voice_cmd_box.isChecked(), "duck_on": self.duck_box.isChecked(),
                "duck_level": self.duck_slider.value(), "follow": self.follow_box.isChecked(),
                "history": self.history_box.isChecked(), "rec": self.rec_box.isChecked(),
                "share": self.share_box.isChecked(),
                "token": bool(clean_token(self.field.text()))}

    def _s(self, key: str, **kw) -> str:
        text = FORM_UI[self.ui_language][key]
        return text.format(**kw) if kw else text

    def _u(self, key: str, **kw) -> str:
        return ui(self.ui_language, key, **kw)

    def _fill_voices(self, select: str | None = None) -> None:
        self.voice_box.blockSignals(True)
        self.voice_box.clear()
        for v in voices.for_language(self.ui_language):
            self.voice_box.addItem(voices.label(v, self.ui_language), v.key)
        idx = self.voice_box.findData(select or voices.DEFAULT_VOICE_FOR[self.ui_language])
        self.voice_box.setCurrentIndex(max(0, idx))
        self.voice_box.blockSignals(False)
        self.voice_box.fit()

    def _onoff(self, on: bool) -> str:
        return self._u("set_on" if on else "set_off")

    def _relabel(self) -> None:
        s, u = self._s, self._u
        self.title.setText(ui(self.ui_language, "nav_settings"))
        self.language_picked.emit(self.ui_language)   # the sheet's words are the rows' language, saved or only picked
        self.version_label.setText(u("set_version", version=self.version))
        self.intro.setText(u("set_intro"))
        self.card_voice.caps.setText(u("set_card_voice").upper())
        self.card_game.caps.setText(u("set_card_game").upper())
        self.card_look.set_language(self.ui_language)
        self.card_connections.caps.setText(u("set_card_connections").upper())
        self.services["spotify"].connected = load_spotify_connected()
        for service, body in self.services.items():
            body.reload(self.ui_language, self.spotify_here if service == "spotify" else True)
        self.youtube.reload(self.ui_language)
        self._youtube_row()
        self.card_privacy.caps.setText(u("set_card_privacy").upper())
        self.card_account.caps.setText(u("set_card_account").upper())
        self.card_news.caps.setText(u("set_card_news").upper())
        self.listen_btn.setText(s("listen"))
        self.save_btn.setText(s("save"))
        self.plan.lang = self.ui_language
        self.field.setPlaceholderText(s("token_keep" if self.saved_token else "token_placeholder"))
        self.forget_btn.setText(s("forget"))
        n = capture.remembered_count()
        self.remembered_info.setText(s("remembered_count", n=n) if n else s("remembered_none"))
        self.forget_btn.setEnabled(n > 0)
        self.duck_box.setText(s("duck_on"))
        self.rec_box.setText(s("rec_on"))
        self.follow_box.setText(s("follow_on"))
        self.voice_cmd_box.setText(s("vcmd_on"))
        self.history_box.setText(s("history_on"))
        self.share_box.setText(s("share_on"))
        self.advanced.relabel(self.ui_language)
        self.duck_grid.texts.update(title=u("duck_grid_title"), period=u("duck_grid_period"),
                                    many=u("duck_many"), few=u("duck_few"), none=u("duck_none"))
        self.duck_grid.setVisible(self.duck_grid.has_data())
        self.duck_grid.update()
        self._duck_changed()

    def set_youtube(self, player) -> None:
        from client import video_player

        if video_player.VIDEO_IN_PANE:
            self.youtube.player = player
            self.youtube.setVisible(True)
            self._youtube_row()
            self._yt_timer.start()

    def _youtube_row(self) -> None:
        u = self._u
        if self.youtube.player is None:  # no player here: YouTube Music in the browser still obeys
            self.row_youtube.set_texts("YouTube", u("conn_value_youtube_music"), u("conn_more"))
            return
        shown = (self.youtube.shown(), self.youtube.signed_in(), self.ui_language)
        if shown != getattr(self, "_yt_shown", None):
            self._yt_shown = shown
            self.youtube.reload(self.ui_language)
            # never "connected": Ombri doesn't look whether someone is signed in
            self.row_youtube.set_texts("YouTube", u(f"conn_yt_value_{shown[0]}"), u("conn_more"),
                                       u("conn_sign_in") if self.youtube.row_signs_in() else "",
                                       waiting=shown[0] == "closing")

    def _youtube_sign_in(self) -> None:
        self.youtube.sign_in()
        self._youtube_row()

    def _spotify_connect(self, on: bool) -> None:
        """At once, not with "Salvar": the next command already follows it (client/music.py)."""
        body = self.services["spotify"]
        try:
            save_user_settings(spotify_connected=on)
        except OSError:
            body.say_not_saved()
            return
        body.connected = on
        body.reload(self.ui_language)
        self._row_values()

    def _row_values(self) -> None:
        """Each row's title, value text and status dot, from the widgets now."""
        u = self._u
        self.row_language.set_texts(u("set_language"), self.language_box.currentText(), "on")
        name = voices.get(self.selected_voice()).name
        self.row_voice.set_texts(u("set_voice"), name, "on")
        self.row_vcmd.set_texts(u("set_vcmd"), self._onoff(self.voice_cmd_box.isChecked()),
                                "on" if self.voice_cmd_box.isChecked() else "off")
        duck = f"{self.duck_slider.value() * 10}%" if self.duck_box.isChecked() else self._onoff(False)
        self.row_duck.setToolTip(u("set_duck"))
        self.row_duck.set_texts(u("set_duck_short"), duck, "on" if self.duck_box.isChecked() else "off")
        self.row_follow.set_texts(u("set_follow"), self._onoff(self.follow_box.isChecked()),
                                  "on" if self.follow_box.isChecked() else "off")
        self.row_history.set_texts(u("set_history"), self._onoff(self.history_box.isChecked()),
                                   "on" if self.history_box.isChecked() else "off")
        self.row_share.set_texts(u("set_share"), self._onoff(self.share_box.isChecked()),
                                 "on" if self.share_box.isChecked() else "off")
        self.row_rec.set_texts(u("set_rec"), u("set_yes" if self.rec_box.isChecked() else "set_no"),
                               "on" if self.rec_box.isChecked() else "off")
        n = capture.remembered_count()
        self.row_remembered.set_texts(u("set_remembered"), str(n) if n else s_none(self), "on" if n else "off")
        if clean_token(self.field.text()):
            tok, state = u("set_token_new"), "attention"
        elif self.saved_token:
            tok, state = "••••" + self.saved_token[-4:], "on"
        else:
            tok, state = u("set_token_none"), "attention"
        self.row_token.set_texts(u("set_token"), tok, state, sub=tok)
        self.row_keys.set_texts(u("set_keys"), "", "off")
        self.token_btn.setText(u("set_close" if self.row_token.is_open else "set_change"))
        self.keys_btn.setText(u("set_close" if self.row_keys.is_open else "set_show"))
        for btn, row in ((self.token_btn, self.row_token), (self.keys_btn, self.row_keys), (self.forget_btn, self.row_remembered)):
            btn.setAccessibleName(f"{row.title.text()}: {btn.text()}")
        for row, box in self.switch_rows:   # the box's sentence is the row's grey line
            row.sub.setText(box.text())
            row.sub.setVisible(bool(box.text()))
            row.control.setAccessibleName(row.title.text())
            row.control.setAccessibleDescription(box.text())
        # what Ombri found: nothing here needs filling in
        on = self.services["spotify"].connected
        self.row_spotify.set_texts("Spotify", u("conn_value_off" if not on else "conn_value_spotify" if self.spotify_here
                                                else "conn_value_web"), u("conn_more"), "" if on else u("conn_connect"))

    def _duck_changed(self, *_args) -> None:
        on = self.duck_box.isChecked()
        self.duck_slider.setEnabled(on)
        self.duck_value.setEnabled(on)
        self.row_duck.clip.setVisible(on)   # off: the row alone, no bar to set
        self.duck_value.setText(self._s("duck_level", n=self.duck_slider.value() * 10))
        self.duck_slider.setAccessibleName(self.duck_value.text())
        when = ducking.last_adjusted()
        self.duck_slider.set_texts(**{"last": self._u("vol_last"),
                                      "when": _ago(when, self.ui_language), "min": self._u("vol_min"),
                                      "max": self._u("vol_max")})
        self._diff()

    def _duck_fields(self) -> dict:
        fields = {"duck_game": self.duck_box.isChecked(), "duck_level": self.duck_slider.value() / 10,
                  "show_in_recordings": self.rec_box.isChecked(), "follow_up": self.follow_box.isChecked(),
                  "voice_commands": self.voice_cmd_box.isChecked()}
        if self.history_box.isChecked() != self.history_was_on:
            fields["play_history"] = self.history_box.isChecked()
        if self.share_box.isChecked() != self.share_was_on:
            fields["share_questions"] = self.share_box.isChecked()
        return fields

    # ------------------------------------------------------------------ the plan card
    def changes(self) -> list[tuple[str, str, str, str]]:
        """(field, label, old, new) for every value that differs from the file."""
        if self._loading or not self.base:
            return []
        now, base, u = self._values(), self.base, self._u
        out = []
        lang_name = {code: name for code, name in voices.LANGUAGES.items()}
        if now["language"] != base["language"]:
            out.append(("language", u("set_language"), lang_name.get(base["language"], ""),
                        lang_name.get(now["language"], "")))
        if now["voice"] != base["voice"]:
            out.append(("voice", u("set_voice"), voices.get(base["voice"]).name, voices.get(now["voice"]).name))
        for key, label, word in (("vcmd", "set_vcmd", self._onoff), ("follow", "set_follow", self._onoff),
                                 ("history", "set_history", self._onoff), ("share", "set_share", self._onoff),
                                 ("rec", "set_rec", lambda on: u("set_yes" if on else "set_no"))):
            if now[key] != base[key]:
                out.append((key, u(label), word(base[key]), word(now[key])))
        if (now["duck_on"], now["duck_level"]) != (base["duck_on"], base["duck_level"]):
            def duck(on: bool, lv: int) -> str:
                return f"{lv * 10}%" if on else self._onoff(False)
            out.append(("duck", u("set_duck_short"), duck(base["duck_on"], base["duck_level"]),
                        duck(now["duck_on"], now["duck_level"])))
        if now["token"]:
            out.append(("token", u("set_token"), "••••" + self.saved_token[-4:] if self.saved_token
                        else u("set_token_none"), u("set_token_new")))
        return out

    def _diff(self) -> None:
        if self._loading:
            return
        self._row_values()
        self.plan.set_changes(self.changes())
        QTimer.singleShot(0, self._make_room)

    def _make_room(self) -> None:
        self.plan.place()
        self.plan_room.setFixedHeight(self.plan.card_height() + 8 if self.plan.changes else 0)

    def _keep(self, field: str) -> None:
        self.plan.kept.add(field)
        self.plan.set_changes(self.changes())

    def _keep_all(self) -> None:
        self.plan.kept |= {c[0] for c in self.plan.changes}
        self.plan.set_changes(self.changes())

    def revert(self, field: str) -> None:
        """"Desfazer": the old value back in its control, at once."""
        b = self.base
        if field == "language":
            self.language_box.setCurrentIndex(max(0, self.language_box.findData(b["language"])))
            i = self.voice_box.findData(b["voice"])
            if i >= 0:
                self.voice_box.setCurrentIndex(i)
        elif field == "voice":
            self.voice_box.setCurrentIndex(max(0, self.voice_box.findData(b["voice"])))
        elif field == "duck":
            self.duck_box.setChecked(b["duck_on"])
            self.duck_slider.setValue(b["duck_level"])
        elif field == "token":
            self.field.setText("")
        else:
            box = {"vcmd": self.voice_cmd_box, "follow": self.follow_box, "history": self.history_box,
                   "rec": self.rec_box, "share": self.share_box}[field]
            box.setChecked(b[field])
        self.plan.kept.discard(field)
        self._diff()

    def paintEvent(self, event) -> None:  # noqa: N802
        if not self.in_sheet:   # the sheet is a plain panel: one surface, no glow under the rows
            paint_glow(self)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.plan.place()

    # ------------------------------------------------------------------ actions
    def _forget_games(self) -> None:
        capture.forget_remembered_games()
        self._relabel()
        self._set_status(self._s("forgotten"), T.states.listening)

    def _language_changed(self) -> None:
        self.ui_language = self.language_box.currentData()
        self._fill_voices()
        self._relabel()
        self._set_status("")

    def selected_voice(self) -> str:
        return self.voice_box.currentData() or voices.DEFAULT_VOICE

    def _listen(self) -> None:
        voice = self.selected_voice()

        def play() -> None:
            try:
                from client.fixed_audio import play_preview

                play_preview("sample", voice)
            except Exception:  # noqa: BLE001 - no audio device: nothing to hear, nothing to break
                pass

        threading.Thread(target=play, daemon=True).start()

    # ------------------------------------------------------------------ saving
    def _set_status(self, text: str, color: str = TEXT_2, waiting: bool = False) -> None:
        """While waiting the working line shows the words; `status` keeps them."""
        self.status.setVisible(not waiting)
        self.working.setVisible(waiting)
        self.working.set_text(text if waiting else "", waiting)
        self.status.setText(text)
        self.status.setStyleSheet(f"font-size: 13px; color: {color};")

    def _submit(self) -> None:
        """settings_save.submit() does the saving (shared with token_dialog); this
        only moves the widgets. A token check's answer lands in `_result` from
        the worker thread and `_poll` reads it on the GUI thread."""
        if self._worker is not None:
            return
        level_changed = bool(self.base) and self.duck_slider.value() != self.base.get("duck_level")
        out = submit(self.field.text(), voice=self.selected_voice(), fields=self._duck_fields(),
                     keep_saved=bool(self.saved_token), server_url=load_client_settings().server_url,
                     done=lambda kind, name: setattr(self, "_result", (kind, name)))
        if out.status == "saved":
            if level_changed:
                ducking.mark_adjusted()
            self._after_save()
            self._set_status(self._s("saved"), T.states.listening)
            self.saved.emit("saved")
            return
        if out.status == "need_token":
            self._set_status(self._s("need_token"), T.states.thinking)
            return
        self._worker = out.worker
        self._level_changed = level_changed
        self.field.setText(clean_token(self.field.text()))
        self.save_btn.setEnabled(False)
        self.field.setEnabled(False)
        self._set_status(self._s("checking"), waiting=True)
        self._poll.start()

    def _check_result(self) -> None:
        if self._result is None:
            return
        self._poll.stop()
        kind, name = self._result
        self._result = None
        self._worker = None
        self.save_btn.setEnabled(True)
        self.field.setEnabled(True)
        if kind == "ok":  # already written by submit()'s worker, token included
            if getattr(self, "_level_changed", False):
                ducking.mark_adjusted()
            self.field.setText("")
            self._after_save()
            self._set_status(self._s("connected", name=name), T.states.listening)
            self.saved.emit("connected")
            return
        if self.isVisible():   # closed meanwhile: the keyboard is the player's, wherever they are typing
            self.field.setFocus()
        if kind == "rejected":
            self._set_status(self._s("rejected_status"), T.accent)
        else:
            self._set_status(self._s("unreachable"), T.states.thinking)

    def _after_save(self) -> None:
        """What the file says now, so the next save starts from it, and the
        plan card goes (nothing left unsaved)."""
        self.saved_token = load_saved_token()
        self.history_was_on = _read_user_settings().get("play_history") is True
        self.share_was_on = _read_user_settings().get("share_questions") is True   # or "off" is not written next time
        self.field.setPlaceholderText(self._s("token_keep" if self.saved_token else "token_placeholder"))
        self.base = self._values()
        self.plan.kept.clear()
        self._duck_changed()


def s_none(panel: SettingsPanel) -> str:
    return panel._s("remembered_none")


def _ago(ts: int, lang: str) -> str:
    """ "hoje", "ontem", "há 3 dias" - the day `ts` was, from today."""
    if not ts:
        return ui(lang, "vol_never")
    days = (time.mktime(time.localtime()[:3] + (12, 0, 0, 0, 0, -1))
            - time.mktime(time.localtime(ts)[:3] + (12, 0, 0, 0, 0, -1))) // 86400
    days = int(round(days))
    if days <= 0:
        return ui(lang, "vol_today")
    if days == 1:
        return ui(lang, "vol_yesterday")
    return ui(lang, "vol_days", n=days)

