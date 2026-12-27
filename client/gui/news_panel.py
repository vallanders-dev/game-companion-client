"""client/gui/news_panel.py - the news panel of the 0.3.0 window (2026-12-25).

One announcement, centred over the dimmed window: its image (or none), a label, a title, a body,
"Not now" and, when the app knows the announcement's action, "Try now". An X sits at the top right in
both variants (Harry, 2026-12-25). Which announcement, and when, is client/news.py's business; what
"Try now" does is main_window's. This widget only draws and says which button was pressed, once.

The image arrives as bytes from our server and is untrusted: it is read as a PNG or JPEG of a sane
size or not at all, and a refused image gives the variant without image. Colours, spacing and radii
come from tokens.py. Design: docs/plans/2026-12-25_news_panel.md.
"""
from __future__ import annotations

from PySide6.QtCore import QBuffer, QByteArray, QEvent, QIODevice, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QImage, QImageReader, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication, QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from client.gui.plain import PlainLabel
from client.gui import themes, tokens
from client.gui.fonts import BODY_FAMILY, HEADING_FAMILY, ensure_fonts_loaded
from client.gui.ui_texts import ui

CARD_W = 360
IMAGE_H = 170
IMAGE_SIDE_MAX = 4096       # a larger picture is refused before it is decoded
SCRIM_ALPHA = 178           # 70% black over the window: what is behind (a coral button) must not compete (Harry, 2026-12-25)
X_SIZE = 28
BUTTON_H, BUTTON_R = 38, 10   # the app's buttons (build_card._button): a rounded rectangle, never a pill (Harry, 2026-12-25)


def _qss() -> str:
    """The panel's style sheet, read when called: the main button wears the theme's colour, and follows
    a theme that changes while the panel is up (client/gui/themes.py)."""
    return f"""
QFrame#news_card {{ background: {tokens.PANEL}; border: 1px solid {tokens.HAIRLINE}; border-radius: {tokens.R_LG}px; }}
QLabel#news_label {{ color: {tokens.TEXT_3}; font-family: "{BODY_FAMILY}"; font-size: 11px; letter-spacing: 1px; }}
QLabel#news_title {{ color: {tokens.TEXT}; font-family: "{HEADING_FAMILY}"; font-size: 18px; font-weight: 600; }}
QLabel#news_body {{ color: {tokens.TEXT_2}; font-family: "{BODY_FAMILY}"; font-size: 13px; }}
QPushButton#news_later {{ background: transparent; border: none; color: {tokens.TEXT_2};
    font-family: "{BODY_FAMILY}"; font-size: 13px; font-weight: 600; padding: 0 {tokens.S3}px; border-radius: {BUTTON_R}px; }}
QPushButton#news_later:hover {{ color: {tokens.TEXT}; background: {tokens.CARD}; }}
QPushButton#news_try {{ background: {tokens.ACCENT}; border: none; color: {tokens.ACCENT_INK};
    font-family: "{BODY_FAMILY}"; font-size: 13px; font-weight: 700; padding: 0 {tokens.S4}px; border-radius: {BUTTON_R}px; }}
QPushButton#news_try:hover {{ background: {QColor(tokens.ACCENT).lighter(112).name()}; }}
QPushButton#news_ok {{ background: {tokens.CONTROL}; border: none; color: {tokens.TEXT};
    font-family: "{BODY_FAMILY}"; font-size: 13px; font-weight: 700; padding: 0 {tokens.S4}px; border-radius: {BUTTON_R}px; }}
"""


def decode_image(data: bytes | None) -> QImage | None:
    """The announcement's picture, or None: only PNG or JPEG, no side over IMAGE_SIDE_MAX, and it must
    decode whole. The size is read from the header first, so a huge picture is never unpacked."""
    if not data:
        return None
    buf = QBuffer()
    buf.setData(QByteArray(data))
    if not buf.open(QIODevice.OpenModeFlag.ReadOnly):
        return None
    reader = QImageReader(buf)
    if bytes(reader.format()).lower() not in (b"png", b"jpg", b"jpeg"):
        return None
    size = reader.size()
    if not size.isValid() or size.width() < 8 or size.height() < 8 \
            or max(size.width(), size.height()) > IMAGE_SIDE_MAX:
        return None
    image = reader.read()
    return None if image.isNull() else image


class _Picture(QWidget):
    """The image, filling the card's top edge to edge (cropped to fit), with the card's top corners."""

    def __init__(self, image: QImage) -> None:
        super().__init__()
        self.setFixedSize(CARD_W - 2, IMAGE_H)   # inside the card's 1 px hairline
        scaled = image.scaled(QSize(CARD_W - 2, IMAGE_H), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                              Qt.TransformationMode.SmoothTransformation)
        x, y = (scaled.width() - (CARD_W - 2)) // 2, (scaled.height() - IMAGE_H) // 2
        self.pixmap = QPixmap.fromImage(scaled.copy(x, y, CARD_W - 2, IMAGE_H))

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt's name
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = tokens.R_LG - 1
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, self.width(), self.height() + r), r, r)   # only the top is round
        p.setClipPath(path)
        p.drawPixmap(0, 0, self.pixmap)


class _CloseButton(QPushButton):
    """The X at the top right. On a picture it sits on a dark disc so it reads on any image."""

    def __init__(self, parent: QWidget, on_picture: bool) -> None:
        super().__init__(parent)
        self.on_picture = on_picture
        self.setFixedSize(X_SIZE, X_SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        hover = self.underMouse() or self.hasFocus()
        if self.on_picture or hover:
            disc = QColor(tokens.MARK_DISC) if self.on_picture else QColor(tokens.CARD)
            disc.setAlpha(230 if hover or not self.on_picture else 190)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(disc)
            p.drawEllipse(QRectF(0, 0, X_SIZE, X_SIZE))
        pen = QPen(QColor(tokens.TEXT if hover else tokens.TEXT_2), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        c, d = X_SIZE / 2, 4.5
        p.drawLine(int(c - d), int(c - d), int(c + d), int(c + d))
        p.drawLine(int(c + d), int(c - d), int(c - d), int(c + d))


class NewsPanel(QWidget):
    """Covers `parent` (the window's shell) and shows one announcement.

    `card`: {id, game, action, title, body, try_text} from client/news.py `card()`.
    `dismissed(id)`: "Not now", the X, Esc, a click outside, or "Ok". `tried(id)`: "Try now".
    Exactly one of the two is emitted, once; the panel then closes itself."""

    holds_keyboard = True   # shown over everything, the settings sheet too: the sheet leaves it the keyboard (settings_sheet._keep_focus)
    dismissed = Signal(str)
    tried = Signal(str)

    def __init__(self, parent: QWidget, card: dict, image: bytes | None, lang: str) -> None:
        super().__init__(parent)
        ensure_fonts_loaded()
        self.news_id = str(card.get("id", ""))
        self.action = card.get("action")
        self._done = False
        themes.styled(self, _qss)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        picture = decode_image(image)
        self.has_image = picture is not None
        self.card = QFrame(self)
        self.card.setObjectName("news_card")
        self.card.setFixedWidth(CARD_W)
        shadow = QGraphicsDropShadowEffect(self.card)   # the 0.3.0 panels' soft shadow
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 6)
        shadow.setColor(QColor(0, 0, 0, 150))
        self.card.setGraphicsEffect(shadow)

        outer = QVBoxLayout(self.card)
        outer.setContentsMargins(1, 1, 1, 1)
        outer.setSpacing(0)
        if picture is not None:
            outer.addWidget(_Picture(picture))
        body = QVBoxLayout()
        body.setContentsMargins(tokens.S4, tokens.S4, tokens.S4, tokens.S4)
        body.setSpacing(tokens.S2)
        outer.addLayout(body)

        game = str(card.get("game") or "").strip()
        label_text = ui(lang, "news_label") + (f" · {game}" if game else "")
        self.label = PlainLabel(label_text.upper())
        self.label.setObjectName("news_label")
        if picture is None:
            self.label.setContentsMargins(0, 0, X_SIZE + tokens.S2, 0)   # the X's room, on the label's line
        self.title = PlainLabel(str(card.get("title", "")))
        self.title.setObjectName("news_title")
        self.text = PlainLabel(str(card.get("body", "")))
        self.text.setObjectName("news_body")
        for lab in (self.label, self.title, self.text):
            lab.setWordWrap(True)
            lab.setTextFormat(Qt.TextFormat.PlainText)   # server text is never read as rich text or a link
            body.addWidget(lab)
        body.addSpacing(tokens.S2)

        row = QHBoxLayout()
        row.setSpacing(tokens.S2)
        row.addStretch(1)
        self.try_button: QPushButton | None = None
        self.later_button: QPushButton | None = None
        if self.action:
            self.later_button = QPushButton(ui(lang, "news_later"))
            self.later_button.setObjectName("news_later")
            self.later_button.clicked.connect(self._dismiss)
            self.try_button = QPushButton(ui(lang, "news_try"))
            self.try_button.setObjectName("news_try")
            self.try_button.clicked.connect(self._try)
            row.addWidget(self.later_button)
            row.addWidget(self.try_button)
        else:   # nothing to try in this app version: one button, and no coral
            self.later_button = QPushButton(ui(lang, "news_ok"))
            self.later_button.setObjectName("news_ok")
            self.later_button.clicked.connect(self._dismiss)
            row.addWidget(self.later_button)
        for button in (self.try_button, self.later_button):
            if button is not None:
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.setFixedHeight(BUTTON_H)   # a set height: the corners stay round at any font and zoom
        body.addLayout(row)

        self.close_button = _CloseButton(self.card, self.has_image)
        self.close_button.setToolTip(ui(lang, "news_close"))
        self.close_button.setAccessibleName(ui(lang, "news_close"))
        self.close_button.clicked.connect(self._dismiss)

        # The panel keeps the keyboard while it is up: Tab goes round its own buttons, and a key aimed
        # at anything behind it in this window (focus moved there by Tab, or by the app opening the
        # chat) is taken by the panel instead. Without this a key pressed "on the panel" could press
        # a hidden button, or type and send in the question box.
        for button in self._buttons():
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        parent.installEventFilter(self)
        self._place()
        self._focus_before = parent.window().focusWidget()   # the keyboard goes back there when the panel closes
        self.show()
        self.raise_()
        self.setFocus()

    def _buttons(self) -> list[QPushButton]:
        return [b for b in (self.try_button, self.later_button, self.close_button) if b is not None]

    def focusNextPrevChild(self, forward: bool) -> bool:  # noqa: N802 - Tab and Shift+Tab stay in the panel
        ring = self._buttons()
        current = self.window().focusWidget()
        index = ring.index(current) if current in ring else (-1 if forward else 0)
        ring[(index + (1 if forward else -1)) % len(ring)].setFocus(Qt.FocusReason.TabFocusReason)
        return True

    def _behind(self, obj) -> bool:
        return (isinstance(obj, QWidget) and obj is not self and not self.isAncestorOf(obj)
                and obj.window() is self.window())

    # -- layout -------------------------------------------------------------------------------
    def _place(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self.setGeometry(parent.rect())
        # a word-wrapped label only knows its height for a given width, and only once its style
        # (font, size) is applied: fix each one's height here, then let the card take what they need
        inner = CARD_W - 2 - 2 * tokens.S4
        for lab in (self.label, self.title, self.text):
            lab.ensurePolished()
            lab.setFixedHeight(lab.heightForWidth(inner))
        self.card.setFixedHeight(self.card.layout().sizeHint().height())
        self.card.move(max(0, (self.width() - self.card.width()) // 2),
                       max(0, (self.height() - self.card.height()) // 2))
        self.close_button.move(self.card.width() - X_SIZE - tokens.S2, tokens.S2)
        self.close_button.raise_()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        kind = event.type()
        if obj is self.parentWidget() and kind == QEvent.Type.Resize:
            self._place()
            return False
        if not self._done and kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease, QEvent.Type.ShortcutOverride) \
                and self._behind(obj):
            if kind == QEvent.Type.KeyPress:   # the key is the panel's: Esc closes, Tab goes round, the rest is dropped
                self.setFocus()
                if event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                    self.focusNextPrevChild(event.key() == Qt.Key.Key_Tab)
                else:
                    self.keyPressEvent(event)
            return True
        return False

    def paintEvent(self, event) -> None:  # noqa: N802
        QPainter(self).fillRect(self.rect(), QColor(0, 0, 0, SCRIM_ALPHA))

    # -- the buttons --------------------------------------------------------------------------
    def mousePressEvent(self, event) -> None:  # noqa: N802 - a click on the dimmed window, outside the card
        if not self.card.geometry().contains(event.position().toPoint()):
            self._dismiss()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self._dismiss()
        elif event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            self.focusNextPrevChild(event.key() == Qt.Key.Key_Tab)
        else:
            event.accept()   # dropped: see eventFilter for keys aimed behind the panel

    def _finish(self) -> bool:
        if self._done:
            return False
        self._done = True
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        parent = self.parentWidget()
        if parent is not None:
            parent.removeEventFilter(self)
        self.hide()
        back, self._focus_before = self._focus_before, None
        try:   # not left on a button nobody sees: back where it was (the question box, a row of the settings)
            if back is not None and back.isVisible():
                back.setFocus()
        except RuntimeError:   # that widget is gone
            pass
        self.deleteLater()
        return True

    def _dismiss(self) -> None:
        if self._finish():
            self.dismissed.emit(self.news_id)

    def _try(self) -> None:
        if self._finish():
            self.tried.emit(self.news_id)
