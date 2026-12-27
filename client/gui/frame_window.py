"""client/gui/frame_window.py — the parts of the 0.3.0 window that are its own (2026-12-24).

The window is `main_window.MainWindow`; the frame is `shell.py` / `shell_window.py`. Here:
the sidebar's head (`GameHead`: Ombri's face and what Ombri is doing, the game in focus, one
button that changes it), its foot (`SideFoot`: the connection, the uses left today, which key does what now, and the keys),
and the first-open page (`FirstOpen`: what the column says until a game is
known: "Abra um jogo", how a game is recognised, the three things to set before playing, and
one button to the chat, which works before a game too).
"""
from __future__ import annotations

import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetrics, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QAbstractButton, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from client.gui.plain import PlainLabel, plain_tip
from client.gui import indicator, motion, shadow, themes, tokens
from client.gui.progress import DotBar
from client.gui.shell import SIDEBAR_W
from client.gui.ui_texts import ui
from client.gui.widgets import OK_GREEN, WARN_AMBER, _card, _label, line_icon, paint_chevron

# sidebar row -> (icon, ui_texts key, the chat's page)
CHAT_ROWS = (("chat", "chat", "chat_tab_talk", 0), ("links", "link", "chat_tab_links", 1),
             ("history", "history", "chat_tab_history", 2))


class _Page(QScrollArea):
    """A page that scrolls when the window is too short for it."""

    def __init__(self, page: QWidget) -> None:
        super().__init__()
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setWidget(page)


class _Elided(PlainLabel):
    """One line that ends in "…" when it is too long for the sidebar, whole in its tooltip."""

    def __init__(self, size: int, color: str, weight: int = 400) -> None:
        super().__init__()
        self._whole = ""
        self.setTextFormat(Qt.TextFormat.PlainText)   # a game's name comes from a window's title: never markup
        self._sheet, self._color = f"font-size: {{size}}px; font-weight: {weight}; color: {{color}};", color
        self._size = self._shown_size = size
        self.setStyleSheet(self._sheet.format(size=size, color=color))
        self.setMinimumWidth(0)

    def set_whole(self, text: str) -> None:
        self._whole = text
        self._fit()

    def whole(self) -> str:
        return self._whole

    def set_color(self, color: str) -> None:
        if color != self._color:
            self._color = color
            self.setStyleSheet(self._sheet.format(size=self._shown_size, color=color))

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt's name
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        # a line a pixel smaller is better than a cut one ("Sem conexão, tentando de novo…" in Inter, 2026-12-25)
        font = QFont(self.font())
        for size in (self._size, self._size - 1):
            font.setPixelSize(size)
            if QFontMetrics(font).horizontalAdvance(self._whole) <= self.width():
                break
        else:
            size = self._size
            font.setPixelSize(size)
        if size != self._shown_size:
            self._shown_size = size
            self.setStyleSheet(self._sheet.format(size=size, color=self._color))
        shown = QFontMetrics(font).elidedText(self._whole, Qt.TextElideMode.ElideRight, max(0, self.width()))
        self.setText(shown)
        self.setAccessibleName(self._whole)   # read whole, not cut
        self.setToolTip(plain_tip(self._whole) if shown != self._whole else "")


class _Wrapped(PlainLabel):
    """A few plain words that wrap inside the sidebar's width, given the height their lines need
    (a wrapped label left to a layout is given one line's room and cut)."""

    WIDTH = SIDEBAR_W - 2 * tokens.S2 - 2 * tokens.S2   # the sidebar, less its padding and the foot's

    def __init__(self, size: int, color: str) -> None:
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.setStyleSheet(f"font-size: {size}px; color: {color};")
        self.setFixedWidth(self.WIDTH)

    def set_words(self, text: str) -> None:
        if text == self.text():
            return
        self.setText(text)
        self.setAccessibleName(text)
        self.setMinimumHeight(0)          # the old height let go: heightForWidth answers within it
        self.setMaximumHeight(16777215)
        self.setFixedHeight(self.heightForWidth(self.WIDTH))

    def showEvent(self, event) -> None:  # noqa: N802 - Qt's name
        super().showEvent(event)          # the font is the style sheet's only once shown
        self.setMinimumHeight(0)
        self.setMaximumHeight(16777215)
        self.setFixedHeight(self.heightForWidth(self.WIDTH))


class _Face(QWidget):
    """Ombri in the sidebar's head: the character the app is set to (client/gui/indicator.py: the
    shadow with its tufts and neon rim). It lives as it did on the old window (owner, 2026-11-19):
    it bobs and blinks, shows what Ombri is doing, and its eyes follow the cursor anywhere on
    screen. With a game in front, the window hidden or animations off it holds still (owner,
    2026-11-05: nothing moves while the player plays): it is looked at again every
    `motion.FACE_WATCH` and moves once that is over."""

    SIZE = 48
    REACH = 250.0   # the eyes are turned all the way with the cursor this far, less closer in
    STILL_T = 1.0   # the moment drawn while it holds still: eyes open, the same picture every time

    def __init__(self) -> None:
        super().__init__()
        self.state = "idle"
        self.setFixedSize(self.SIZE, self.SIZE)
        self._t0 = time.monotonic()
        self._drawn_at = 0.0       # when the last picture was drawn, and whether its eyelids were down
        self._lids_down = False
        self._picture = None       # ...and that picture: the background moving under it asks for the face again and again
        self._frames = QTimer(self)
        self._frames.setTimerType(Qt.TimerType.PreciseTimer)   # the default rounds 33 ms up to ~47 on Windows
        self._frames.setInterval(motion.FACE_FRAME)
        self._frames.timeout.connect(self._frame)
        self._watch = QTimer(self)
        self._watch.setInterval(motion.FACE_WATCH)
        self._watch.timeout.connect(self._wake)

    def set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self.update()

    def moving(self) -> bool:
        return self._frames.isActive()

    def look(self) -> tuple[float, float] | None:
        """Where the cursor is from the face, -1..1 each way; None while the face holds still."""
        if not self.moving():
            return None
        v = self.mapFromGlobal(QCursor.pos()) - self.rect().center()
        dist = max(1.0, (v.x() ** 2 + v.y() ** 2) ** 0.5)
        reach = min(1.0, dist / self.REACH) / dist
        return v.x() * reach, v.y() * reach

    def _wake(self) -> None:
        if motion.quiet(self):
            if self._frames.isActive():
                self._frames.stop()
                self.update()   # one last picture, looking straight ahead
        elif not self._frames.isActive():
            self._frames.start()

    def _frame(self) -> None:
        if motion.quiet(self):
            self._wake()
        elif self._due():
            self.update()

    def _due(self) -> bool:
        """Is a new picture worth drawing now? At once while the mood, the gaze or an eyelid moves; while only the hair
        and the bob sway, `motion.FACE_REST` apart. The cursor is still looked at every frame: the eyes do not wait."""
        now = time.monotonic()
        if indicator.STYLE != "shadow" or (now - self._drawn_at) * 1000 >= motion.FACE_REST - motion.FACE_FRAME / 2:
            return True
        return (shadow.blinking(self.state, now - self._t0) != self._lids_down
                or not shadow.at_rest("head", self.state, self.look()))

    def showEvent(self, event) -> None:  # noqa: N802 - Qt's name
        super().showEvent(event)
        if motion.enabled():   # animations off: nothing will ever let it move, so nothing to watch for
            self._watch.start()
        self._wake()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt's name
        self._watch.stop()
        self._frames.stop()
        super().hideEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt's name
        p = QPainter(self)
        centre = QPointF(self.width() / 2, self.height() / 2)
        if self.moving():   # its own eased motion ("head"): the in-game window's Ombri has another
            ratio = self.devicePixelRatioF()
            if self._picture is None or self._picture.devicePixelRatio() != ratio or self._due():
                self._drawn_at = time.monotonic()
                t = self._drawn_at - self._t0
                self._lids_down = shadow.blinking(self.state, t)
                self._picture = QPixmap(self.size() * ratio)
                self._picture.setDevicePixelRatio(ratio)
                self._picture.fill(Qt.GlobalColor.transparent)
                face = QPainter(self._picture)
                indicator.draw(face, centre, self.SIZE, self.state, t, look=self.look(), key="head")
                face.end()
            p.drawPixmap(0, 0, self._picture)
        else:               # held still: one picture per state, looking straight ahead, whenever it is drawn
            self._picture = None
            indicator.draw(p, centre, self.SIZE, self.state, self.STILL_T, still=True)
        p.end()


class _Arrow(QWidget):
    """The arrow at the name's right: the head opens the choice of game."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(16, 16)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt's name
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_chevron(p, QPointF(8, 8), 9, "right", tokens.TEXT_2, 1.6)
        p.end()


class GameHead(QAbstractButton):
    """The sidebar's head, and one button: Ombri's face with what Ombri is doing beside it, then
    the game its rows belong to and an arrow. A click anywhere on it asks for the choice of game
    (for a game Ombri did not recognise by itself). No game: "Nenhum jogo em foco", in grey."""

    change_requested = Signal()
    INSET = 2

    def __init__(self) -> None:
        super().__init__()
        self.ripple_shape = (self.INSET, tokens.R_MD)   # it paints itself: the click ring follows this shape
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.clicked.connect(self.change_requested.emit)
        col = QVBoxLayout(self)
        col.setContentsMargins(tokens.S2, tokens.S2, tokens.S2, tokens.S2)
        col.setSpacing(tokens.S2)
        top = QHBoxLayout()
        top.setSpacing(tokens.S3)
        self.face = _Face()
        top.addWidget(self.face)
        self.state = _Elided(13, tokens.TEXT_2)   # "Pronto", "Ouvindo…": it was a line of the foot
        top.addWidget(self.state, 1)
        col.addLayout(top)
        line = QHBoxLayout()
        line.setSpacing(tokens.S2)
        self.name = _Elided(16, tokens.TEXT, 600)
        line.addWidget(self.name, 1)
        self.arrow = _Arrow()
        line.addWidget(self.arrow)
        col.addLayout(line)
        for part in (self.face, self.state, self.name, self.arrow):   # the head is the button, not its parts
            part.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt's name
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):   # Qt gives a button Space alone
            self.click()
            return
        super().keyPressEvent(event)

    def set_game(self, lang: str, game: str | None) -> None:
        self.name.set_whole(game or ui(lang, "game_none"))
        self.name.set_color(tokens.TEXT if game else tokens.TEXT_2)
        # the parts let the mouse through, so the name's own tooltip is out of reach: the head says the
        # whole name (a long one ends in "…") and what a click does
        self.setToolTip(plain_tip(f"{game}\n{ui(lang, 'tray_game')}") if game else ui(lang, "game_none_sub"))
        self.setAccessibleName(f"{ui(lang, 'tray_game')}: {self.name.whole()}")

    def set_state(self, lang: str, state: str) -> None:
        self.state.set_whole(ui(lang, f"state_{state}"))
        self.face.set_state(state)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt's name
        lit = self.isDown() or self.underMouse()
        if not lit and not self.hasFocus():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        inset = self.INSET + 0.5   # on the half pixel: a 1 px line stays one pixel wide
        r = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
        # the keyboard's ring is read at a glance (TEXT_2, as the connections' rows); under the mouse
        # the head lifts to PANEL
        p.setPen(QPen(QColor(tokens.TEXT_2), 1) if self.hasFocus() else Qt.PenStyle.NoPen)
        p.setBrush(QColor(tokens.PANEL) if lit else Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(r, tokens.R_MD, tokens.R_MD)
        p.end()


class SideFoot(QWidget):
    """The sidebar's foot, above Settings: the connection, the uses left
    today. (Combo's switch is in the question box: chat_view.ModeSwitch.)"""

    def __init__(self) -> None:
        super().__init__()
        col = QVBoxLayout(self)
        col.setContentsMargins(tokens.S2, tokens.S2, tokens.S2, tokens.S2)
        col.setSpacing(tokens.S2)
        # the words and their bar are one thing: half the foot's spacing between them. It also gives
        # back the room the dotted bar takes (10 px for the old 4), so a 464 px screen still fits
        uses = QVBoxLayout()
        uses.setSpacing(tokens.S1)
        self.usage = _Elided(12, tokens.TEXT_2)
        uses.addWidget(self.usage)
        self.bar = DotBar("small")   # the one progress bar: the play report's dots (progress.py)
        uses.addWidget(self.bar)
        col.addLayout(uses)
        line = QHBoxLayout()
        line.setSpacing(tokens.S2)
        self.dot = PlainLabel()
        self.dot.setFixedSize(8, 8)
        line.addWidget(self.dot)
        self.conn = _Elided(12, tokens.TEXT_2)
        line.addWidget(self.conn, 1)
        col.addLayout(line)
        self.hint = _Wrapped(12, tokens.TEXT_2)     # what the key does now ("Aperte F8 e faça sua pergunta")
        col.addWidget(self.hint)
        self.keys = _Wrapped(12, tokens.TEXT_3)     # the keys: "F8 Perguntar · F6 Anotar"
        col.addWidget(self.keys)

    def set_status(self, lang: str, conn: str, state: str, keys: dict) -> None:
        colour = {"ok": OK_GREEN, "offline": WARN_AMBER}.get(conn, tokens.TEXT_3)
        self.dot.setStyleSheet(f"background: {colour}; border-radius: 4px;")
        self.conn.set_whole(ui(lang, f"conn_{conn}"))
        self.hint.set_words(ui(lang, f"hint_{state}", ask=keys["ask"], note=keys["note"]))
        caps = [(keys["ask"], "key_ask"), (keys["note"], "key_note")]
        if keys.get("pad"):
            caps.append((keys["pad"], "key_pad"))
        self.keys.set_words(" · ".join(f"{cap} {ui(lang, name)}" for cap, name in caps))

    def set_usage(self, lang: str, usage: tuple[int, int] | None) -> None:
        """The same words and the same count as today's card: what is left, of the day's cap."""
        name = ui(lang, "usage").capitalize()   # "Usos hoje": what is counted, and for when
        if not usage:
            self.usage.set_whole(f"{name}: —")
            self.bar.set_level(0.0)
        else:
            count, cap = usage
            left = max(0, cap - count)
            self.usage.set_whole(f"{name}: {left} {ui(lang, 'usage_left', cap=cap)}")
            self.bar.set_level(left / cap if cap else 0.0)
        self.bar.setAccessibleName(self.usage.whole())


class FirstOpen(_Page):
    """What the column says until a game is known: today's waiting page in the frame's terms.
    No orb (it belongs in the game) and no settings button (the sidebar has it). It keeps the
    connection and what Ombri is doing: the sidebar says them too, but not when it is folded to
    the rail or shut in the drawer. It scrolls when the window is too short for it."""

    chat_requested = Signal()
    TIPS = (("screen", "tip_window"), ("shield", "tip_admin"), ("mic", "tip_mic"))
    WIDTH = 460   # the words' measure: wider lines are tiring to read

    def __init__(self) -> None:
        inner = QWidget()
        super().__init__(inner)
        col = QVBoxLayout(inner)
        col.setContentsMargins(tokens.S5, tokens.S6, tokens.S5, tokens.S5)
        col.setSpacing(tokens.S4)
        col.addStretch(1)
        self.title = _label(size=26, weight=600, heading=True)
        self.title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.title.setWordWrap(True)
        col.addWidget(self.title)
        self.body = _label(size=15, color=tokens.TEXT_2)
        self.body.setWordWrap(True)
        self.body.setTextFormat(Qt.TextFormat.PlainText)
        self.body.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        col.addWidget(self.body, 0, Qt.AlignmentFlag.AlignHCenter)
        chip = QHBoxLayout()
        chip.setSpacing(tokens.S2)
        chip.addStretch(1)
        self.dot = PlainLabel()
        self.dot.setFixedSize(8, 8)
        chip.addWidget(self.dot)
        self.status = _label(size=13, color=tokens.TEXT_2)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        chip.addWidget(self.status)
        chip.addStretch(1)
        col.addLayout(chip)
        self._said = None
        tips = self.card = _card()
        tcol = QVBoxLayout(tips)
        tcol.setContentsMargins(18, 18, 18, 18)
        tcol.setSpacing(14)
        self.tips_caps = _label(name="caps")
        tcol.addWidget(self.tips_caps)
        self.tips = []
        self._tip_icons = []
        for icon, _key in self.TIPS:
            row = QHBoxLayout()
            row.setSpacing(12)
            ic = PlainLabel()
            self._tip_icons.append((ic, icon))
            text = PlainLabel()
            text.setWordWrap(True)
            text.setTextFormat(Qt.TextFormat.RichText)
            text.setStyleSheet("font-size: 14px;")
            row.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
            row.addWidget(text, 1)
            tcol.addLayout(row)
            self.tips.append(text)
        col.addWidget(tips, 0, Qt.AlignmentFlag.AlignHCenter)

        def tip_icons() -> None:   # in the theme's colour, now and each time a theme is applied
            import shiboken6
            for ic, icon in self._tip_icons:
                if shiboken6.isValid(ic):
                    ic.setPixmap(line_icon(icon, tokens.ACCENT, 20).pixmap(20, 20))
        tip_icons()
        themes.bus().changed.connect(tip_icons)
        self.chat = QPushButton()   # the chat works before a game too (it asks which one)
        self.chat.setObjectName("primary")
        self.chat.setFixedHeight(44)
        self.chat.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chat.clicked.connect(self.chat_requested.emit)
        col.addWidget(self.chat, 0, Qt.AlignmentFlag.AlignHCenter)
        col.addStretch(2)

    def set_status(self, lang: str, conn: str, state: str) -> None:
        """The connection, and what Ombri is doing when it is doing something."""
        colour = {"ok": OK_GREEN, "offline": WARN_AMBER}.get(conn, tokens.TEXT_3)
        self.dot.setStyleSheet(f"background: {colour}; border-radius: 4px;")
        text = ui(lang, f"conn_{conn}")
        if state != "idle" and conn != "offline":   # offline: its own words fill the line, and say what matters
            text += " · " + ui(lang, f"state_{state}")
        self.status.setText(text)

    def set_texts(self, lang: str, keys: dict) -> None:
        said = (lang, keys.get("ask"), keys.get("note"))
        if said == self._said:   # asked on every message from the app: the words change with the language or a key
            return
        self._said = said
        self.title.setText(ui(lang, "wait_title"))
        self.body.setText(ui(lang, "wait_body", ask=keys["ask"], note=keys["note"]))
        self.tips_caps.setText(ui(lang, "wait_tips"))
        for lab, (_icon, key) in zip(self.tips, self.TIPS):
            lab.setText(f"<span style='font-weight:600'>{ui(lang, key + '_b')}</span> "
                        f"<span style='color:{tokens.TEXT_2}'>{ui(lang, key)}</span>")
        self.chat.setText(ui(lang, "chat_open"))
        self._fit()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt's name
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        """The words get a width (the room there is, up to WIDTH) and each the height its lines
        need at it: a wrapped label left to a centring layout is given one line's room and cut.
        The room is the scroll area's, not the page's own, which these widths would hold open."""
        # (its own width less the bar it may show: the viewport is resized after this event)
        avail = self.width() - 2 * self.frameWidth() - self.verticalScrollBar().sizeHint().width()
        w = max(200, min(self.WIDTH, avail - 2 * tokens.S5))
        self.card.setFixedWidth(w)
        room = w - 2 * 18 - 20 - 12   # the card's paddings, the icon, the gap
        for lab, width in ((self.body, w), *((t, room) for t in self.tips)):
            # a label answers heightForWidth within the size it is held to: the width first, and
            # the old height let go, or it could only ever grow (a narrow window, then a wide one)
            lab.setFixedWidth(width)
            lab.setMinimumHeight(0)
            lab.setMaximumHeight(16777215)
            lab.setFixedHeight(lab.heightForWidth(width))
