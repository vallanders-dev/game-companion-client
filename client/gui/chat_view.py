"""client/gui/chat_view.py — the chat beside the home column of the main window
(docs/chat_redesign.md, 2026-11-23; phase 1 of docs/agentic_chat.md before it).

The window widens to the right and this panel opens next to the unchanged
home column (the mascot never moves). Three tabs: **Conversa** (this run's
turns), **Links** (every link Ombri sent, kept on this PC by
client/links_store.py) and **Histórico** (past conversations, kept on this PC
by client/chat_history.py through ui_process - this module itself writes
nothing: it says a turn ended with `turn_recorded`).

Look (owner, 2026-11-23): solid and dark, no gradients. Panels are near-black
with a 1 px light hairline and a soft shadow. The player's messages are flat
rows; Ombri's are panels. Only the newest Ombri panel moves: a faint,
diffused magenta glow (client/gui/motion.py GLOW_*), painted by the list host
behind it so it can spread past the panel's edge.

A turn's life:
  1. the player types and sends (`send_requested`) -> the question row and a
     thinking row appear at once; or F8: "ouvindo" opens a pending row whose
     question fills in when `turn_meta` arrives (`add_question`).
  2. the thinking row: the mini mascot in its thinking pose with a circling
     arc, a shimmering stage label that only says what is really happening
     (screen / pensando / pesquisando, the server's own turn states). Its
     three step dots went on 2026-12-23: the label already says the stage.
  3. `append_answer` pieces stream in, each fading in; then cards
     (`set_cards`), one after another.

The turns themselves live in memory; the History copy is the player's own,
on their PC (CLAUDE.md's exception, owner 2026-12-03), never sent. Cards open only on a left click, only http(s), through `open_url()`
(module-level so a test can replace it).

Three contextual hints (client/gui/hints.py, the app-wide pass of
2026-11-25) along the bottom of the conversation, over the last panel and
above the input: `chat_links` when the first link card lands, `chat_repeat`
when a spoken answer ends, `note_recall` when a note is kept. `coach` is the
window's shared Hints (one hints.json); on its own the view counts in memory.
"""
from __future__ import annotations

import base64
import html
import time
import webbrowser
from datetime import date, datetime
from urllib.parse import urlsplit

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush, QColor, QFont, QFontMetrics, QGuiApplication, QImage, QLinearGradient, QPainter, QPainterPath, QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QBoxLayout, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QScrollArea,
    QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from client.gui.plain import PlainLabel, plain_tip
from client.gui import hints as hints_mod, motion
from client.gui.fonts import BODY_FAMILY, CHAT_PX
from client.gui.ui_texts import MODE_NAME, ui
from client.gui import anim_icons
from client.gui.build_card import BuildCard
from client.gui import themes, tokens
from client.gui.working import WorkingLine
from client.gui.widgets import ALERT, CARD_ALPHA, CONTROL, CREAM, OK_GREEN, TEXT, TEXT_2, TEXT_3, _label, line_icon, mix, set_chevron

MAX_TURNS = 200
MAX_CARDS_PER_TURN = 6
CARD_COLUMNS = 1
TITLE_MAX = 90
CARD_KINDS = ("video", "link", "image")
MESSAGE_MAX = 500        # characters a typed message may have (docs/chat_redesign.md)
CHAT_W = 460             # the panel's width beside the 440 px home column

CHAT_BG = tokens.CHAT_BG
PANEL = tokens.PANEL
SIDE = 16                # the chat's side margins (painting.md §7)
TURN_GAP = 24            # between turns
PANEL_HOVER = tokens.CARD
HAIR = QColor(255, 255, 255, tokens.HAIR_ALPHA)
HAIR_HOVER = QColor(255, 255, 255, tokens.HAIR_HOVER_ALPHA)
MAGENTA = tokens.MAGENTA
PANEL_RADIUS = 12
SHADOW_PAD = 6           # room around a panel for its own soft shadow

STAGES = ("listening", "screen", "pensando", "pesquisando")


# A typed question asking for the play report (painting.md §3): a closed list, checked in
# code (principle 1). Anything else goes to the server as before.
REPORT_PHRASES = (
    "relatorio do meu jogo", "relatorio dos meus jogos", "relatorio detalhado", "meu relatorio de jogo",
    "quanto eu joguei", "quanto joguei", "quantas horas eu joguei", "quantas horas joguei",
    "my play report", "my gaming report", "how much did i play", "how long did i play", "how many hours did i play",
    "mi informe de juego", "informe de mis juegos", "cuanto he jugado", "cuanto jugue", "cuantas horas jugue",
    "cuantas horas he jugado",
)


def asks_for_report(text: str) -> bool:
    import unicodedata
    plain = unicodedata.normalize("NFKD", text.lower())
    plain = " ".join("".join(ch for ch in plain if not unicodedata.combining(ch)).replace("?", " ").split())
    return any(p in plain for p in REPORT_PHRASES)


def open_url(url: str) -> bool:
    """A card's click: the player's default browser. Module-level on purpose -
    eval/client_ui_harness.py replaces it and proves nothing opens by itself."""
    return webbrowser.open(url)


def clean_card(raw) -> dict | None:
    """The card as rendered, or None when it must not be: not a dict, no title,
    or a URL that isn't plain http(s) (nothing else ever reaches the browser)."""
    if not isinstance(raw, dict):
        return None
    url = str(raw.get("url") or "").strip()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc or any(ch.isspace() for ch in url):
        return None
    title = " ".join(str(raw.get("title") or "").split())
    if not title:
        return None
    kind = str(raw.get("kind") or "link").strip().lower()
    site = " ".join(str(raw.get("site") or "").split()) or parts.netloc.removeprefix("www.")
    thumb = str(raw.get("thumb") or "").strip()
    return {"kind": kind if kind in CARD_KINDS else "link", "url": url, "title": title, "site": site,
            "thumb": thumb if urlsplit(thumb).scheme in ("http", "https") else ""}


def visual_card(item: dict) -> dict:
    """The chat's card for a picture the in-game pane showed (client/gui/game_pane.py
    `visual_shown`): kind "image", the title, the site and creator as the
    meta line, the source page as the URL when it is http(s) - an item with
    no source page is a card that opens nothing (the thumbnail is the point)."""
    url = str(item.get("source_url") or "").strip()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        url = ""
    site = " ".join(str(item.get("site") or "").split())
    author = " ".join(str(item.get("author") or "").split())
    meta = " · ".join(x for x in (site, author) if x)
    title = " ".join(str(item.get("title") or "").split()) or "…"
    view = " ".join(str(item.get("view") or "").split())  # one angle of a build with real shots: "casa inicial · frente"
    if view:
        title += f" · {view}"
    return {"kind": "image", "url": url, "title": title, "site": meta, "thumb": ""}


# ---------------------------------------------------------------------- painting
def paint_panel(p: QPainter, rect: QRectF, *, fill: str = PANEL, hair: QColor = HAIR,
                radius: float = PANEL_RADIUS, shadow: float = 1.0) -> None:
    """The panel look: a soft dark drop shadow (a few widening rings, cheap),
    the near-black fill, the light hairline."""
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(Qt.BrushStyle.NoBrush)
    if shadow > 0:
        for i in range(1, SHADOW_PAD + 1):
            a = int(46 * shadow * (1 - i / (SHADOW_PAD + 1)) ** 2)
            p.setPen(QPen(QColor(0, 0, 0, a), 1.0))
            p.drawRoundedRect(rect.adjusted(-i + 0.5, -i + 2.5, i - 0.5, i + 1.5), radius + i, radius + i)
    p.setPen(QPen(hair, 1.0))
    p.setBrush(QColor(fill))
    p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)


def card_shadow() -> float:
    """How much of its shadow a card at rest has: none in Ombri's own themes (the window as it was), all of it
    over a theme's background, where every card and box floats over the place (Harry, 2026-12-24)."""
    return 0.0 if themes.current().family == "plain" else 1.0


def paint_glow(p: QPainter, rect: QRectF, level: float, radius: float = PANEL_RADIUS) -> None:
    """The diffused magenta glow around `rect`: rings fading outwards with a
    squared falloff, so there is no visible edge (owner: less conspicuous)."""
    if level <= 0.001:
        return
    r, g, b = motion.GLOW_RGB
    spread = motion.GLOW_SPREAD
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(Qt.BrushStyle.NoBrush)
    for i in range(1, spread + 1, 2):
        a = int(255 * level * (1 - i / (spread + 1)) ** 2)
        if a <= 0:
            continue
        p.setPen(QPen(QColor(r, g, b, a), 2.0))
        p.drawRoundedRect(rect.adjusted(-i, -i, i, i), radius + i, radius + i)


class Panel(QFrame):
    """A frame painted as a panel. `hover` lifts it 1 px and brightens the
    hairline (animated); used by Ombri's rows, cards, link rows, the input."""

    def __init__(self, hover: bool = False, fill: str = PANEL, radius: int = PANEL_RADIUS) -> None:
        super().__init__()
        self._hover_enabled = hover
        self._fill = fill
        self._radius = radius
        self._lift = 0.0  # 0..1
        self._hair = QColor(HAIR)
        self._press = 0.0
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, hover)
        self.setContentsMargins(SHADOW_PAD, SHADOW_PAD - 2, SHADOW_PAD, SHADOW_PAD + 2)

    def set_hair(self, color: QColor) -> None:
        self._hair = QColor(color)
        self.update()

    def _animate_lift(self, to: float) -> None:
        start = self._lift

        def step(v: float) -> None:
            self._lift = v
            self.update()
        motion.tween(self, start, to, motion.FAST, step)

    def enterEvent(self, event) -> None:  # noqa: N802
        if self._hover_enabled:
            self._animate_lift(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self._hover_enabled:
            self._animate_lift(0.0)
            self._press = 0.0
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if self._hover_enabled and event.button() == Qt.MouseButton.LeftButton:
            self._press = 1.0
            self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._press:
            self._press = 0.0
            self.update()
        super().mouseReleaseEvent(event)

    def panel_rect(self) -> QRectF:
        return QRectF(self.rect()).adjusted(SHADOW_PAD, SHADOW_PAD - 2, -SHADOW_PAD, -SHADOW_PAD - 2)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        rect = self.panel_rect().translated(0, -1.0 * self._lift)
        if self._press:
            k = 0.01  # the press: 98-99 % of the size, around the centre
            rect = rect.adjusted(rect.width() * k, rect.height() * k, -rect.width() * k, -rect.height() * k)
        hair = QColor(self._hair)
        if self._lift:
            hair.setAlpha(int(hair.alpha() + (HAIR_HOVER.alpha() - HAIR.alpha()) * self._lift))
        fill = QColor(self._fill)
        if self._lift:
            hov = QColor(PANEL_HOVER)
            fill = QColor(int(fill.red() + (hov.red() - fill.red()) * self._lift),
                          int(fill.green() + (hov.green() - fill.green()) * self._lift),
                          int(fill.blue() + (hov.blue() - fill.blue()) * self._lift))
        # the shadow: on hover only in Ombri's own themes; over a theme's background every card has it (Harry, 2026-12-24)
        paint_panel(p, rect, fill=fill.name(), hair=hair, radius=self._radius, shadow=max(self._lift, card_shadow()))
        p.end()


# ---------------------------------------------------------------------- small animated pieces
class MiniOmbri(QWidget):
    """Ombri's mark beside an answer (painting.md §0, owner 2026-12-02 round 2):
    a dark disc with a 1.5 px ring in the palette gradient (blue -> magenta ->
    coral, conic). While Ombri thinks the ring spins, one turn per 1.6 s; at
    rest it holds still. No orb face, no pulse, no glow. Its timer runs only
    while it thinks and the window is on screen (motion.quiet)."""

    DISC = QColor("#14161C")
    TURN_S = motion.LOOP_RING

    def __init__(self, size: int = 22) -> None:
        super().__init__()
        self.setFixedSize(size, size)
        self.thinking = False
        self._t0 = time.monotonic()
        self._angle = 90.0  # the gradient's start, degrees; frozen where it stopped
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._tick)

    def set_thinking(self, on: bool) -> None:
        self.thinking = on
        if on and not self._timer.isActive():
            self._t0 = time.monotonic() - (90.0 - self._angle) / 360.0 * self.TURN_S
            self._timer.start(16)
        elif not on:
            self._timer.stop()
        self.update()

    def angle(self) -> float:
        return self._angle

    def _tick(self) -> None:
        self._angle = (90.0 - (time.monotonic() - self._t0) * 360.0 / self.TURN_S) % 360.0
        if motion.quiet(self) or not motion.enabled():
            return
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        from PySide6.QtGui import QConicalGradient
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QPointF(self.width() / 2, self.height() / 2)
        r = self.width() / 2 - 1.5
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self.DISC)
        p.drawEllipse(c, r, r)
        grad = QConicalGradient(c, self._angle)
        for stop, col in ((0.0, OK_GREEN), (0.33, MAGENTA), (0.66, tokens.CORAL), (1.0, OK_GREEN)):
            grad.setColorAt(stop, QColor(col))
        p.setPen(QPen(QBrush(grad), 1.5))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(c, r, r)
        p.end()


# The light crossing a line of text lives in client/gui/working.py since 2026-12-23: it is the
# app's one "working" look, used outside the chat too. The chat still calls it ShimmerLabel.
ShimmerLabel = WorkingLine


class IconButton(QPushButton):
    """A small icon button with an animated hover (the icon brightens) and a
    check-morph for "Copiar" (`flash_check`)."""

    def __init__(self, icon: str, tip: str = "", size: int = 26, icon_size: int = 15) -> None:
        super().__init__()
        self._icon_name = icon
        self._icon_size = icon_size
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tip)
        self.setObjectName("iconbtn")
        self._color = TEXT_3
        self.rest = TEXT_3  # the colour it goes back to (a 👍 stays green)
        self._shown = icon
        # the icon animates once per hover (client/gui/anim_icons.py)
        self._player = anim_icons.HoverPlayer(self, icon, lambda: self._set_icon(self._color, self._shown))
        self._set_icon(TEXT_3)

    def _set_icon(self, color: str, name: str | None = None) -> None:
        self._color, self._shown = color, name or self._icon_name
        self._player.set_kind(self._shown)
        self.setIcon(line_icon(self._shown, color, self._icon_size, self._player.frame))
        self.setIconSize(QSize(self._icon_size, self._icon_size))

    def enterEvent(self, event) -> None:  # noqa: N802
        self._set_icon(TEXT, self._shown)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._set_icon(self.rest, self._shown)
        super().leaveEvent(event)

    def set_rest(self, color: str) -> None:
        self.rest = color
        self._set_icon(color, self._shown)

    def flash_check(self) -> None:
        self._set_icon(OK_GREEN, "check")
        QTimer.singleShot(1200, self, lambda: self._set_icon(self.rest))


# ---------------------------------------------------------------------- cards
class _TwoLines(QObject):
    """A wrapped title at most two lines tall, ending in "…" when it is longer: a third line was
    cut at the top of the card (2026-12-09: YouTube titles showed only their middle line)."""

    def __init__(self, label: QLabel, text: str) -> None:
        super().__init__(label)
        self.label, self.text = label, text

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Resize:
            self.fit()
        return False

    def fit(self) -> None:
        w = self.label.width()
        if w <= 0:
            return
        self.label.ensurePolished()  # the size and weight come from the stylesheet
        fm = self.label.fontMetrics()
        flags = int(Qt.TextFlag.TextWordWrap)
        two = fm.lineSpacing() * 2

        def fits(t: str) -> bool:
            return fm.boundingRect(0, 0, w, 10000, flags, t).height() <= two

        if fits(self.text):
            shown = self.text
        else:
            lo, hi = 0, len(self.text)
            while lo < hi:  # the longest start that fits with the "…"
                mid = (lo + hi + 1) // 2
                if fits(self.text[:mid].rstrip() + "…"):
                    lo = mid
                else:
                    hi = mid - 1
            shown = self.text[:lo].rstrip() + "…"
        if self.label.text() != shown:
            self.label.setText(shown)
        # exactly the lines it shows: the card's layout squeezed it to 25 px for two 15 px lines,
        # which cut the first line in half (2026-12-09)
        need = fm.boundingRect(0, 0, w, 10000, flags, shown).height() + 2
        if self.label.minimumHeight() != need:
            self.label.setFixedHeight(need)
            # set inside the layout's own pass: the layout kept the old height and laid the site line
            # over the second title line - lay it out again once this pass is over
            box = self.label.parentWidget()
            if box is not None and box.layout() is not None:
                QTimer.singleShot(0, box.layout().activate)


class ChatCard(Panel):
    """One card under an answer: the kind's icon, the title and the site. A
    left click opens the URL in the browser; nothing happens before that. A
    single YouTube video also gets "No painel": it plays in the in-game pane
    (client/video_player.py) - `pane_handler(url, title)`, set by ChatView."""

    pane_handler = None

    def __init__(self, card: dict, lang: str, thumb: QImage | None = None) -> None:
        super().__init__(hover=bool(card["url"]), fill=PANEL, radius=10)
        self.setObjectName("chatlink")  # painted by Panel; no style-sheet frame
        self.card = card
        self.url: str = card["url"]
        self.kind: str = card["kind"]
        if self.url:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setToolTip(plain_tip(f"{ui(lang, 'chat_card_open')}\n{self.url}"))
        else:
            self.setToolTip(plain_tip(card["title"]))
        self.setFixedHeight(70 + SHADOW_PAD * 2)  # two title lines + the site line (64 cut them, 2026-12-09)
        row = QHBoxLayout(self)
        row.setContentsMargins(SHADOW_PAD + 10, SHADOW_PAD + 2, SHADOW_PAD + 12, SHADOW_PAD + 2)  # room for 2 title lines
        row.setSpacing(12)
        self.thumb = QFrame()
        self.thumb.setObjectName("thumb")
        self.thumb.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.thumb.setFixedSize(40, 40)
        icon = PlainLabel(parent=self.thumb)
        if thumb is not None and not thumb.isNull():
            # the picture itself (the in-game pane's mirror), cropped to the square, rounded
            side = min(thumb.width(), thumb.height())
            square = thumb.copy((thumb.width() - side) // 2, (thumb.height() - side) // 2, side, side)
            pm = QPixmap.fromImage(square.scaled(80, 80, Qt.AspectRatioMode.IgnoreAspectRatio,
                                                 Qt.TransformationMode.SmoothTransformation))
            rounded = QPixmap(80, 80)
            rounded.fill(Qt.GlobalColor.transparent)
            q = QPainter(rounded)
            q.setRenderHint(QPainter.RenderHint.Antialiasing)
            path = QPainterPath()
            path.addRoundedRect(QRectF(0, 0, 80, 80), 16, 16)
            q.setClipPath(path)
            q.drawPixmap(0, 0, pm)
            q.end()
            rounded.setDevicePixelRatio(2)
            icon.setPixmap(rounded)
            icon.setGeometry(0, 0, 40, 40)
            self.thumb.setStyleSheet("background: transparent;")
        else:
            color = tokens.CORAL if self.kind == "video" else OK_GREEN
            icon.setPixmap(line_icon("play" if self.kind == "video" else self.kind, color, 20).pixmap(20, 20))
            icon.setGeometry(10, 10, 20, 20)
        row.addWidget(self.thumb, 0, Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addStretch(1)
        title = card["title"]
        if len(title) > TITLE_MAX:
            title = title[:TITLE_MAX - 1].rstrip() + "…"
        self.title = _label(title, size=13, weight=600)
        self.title.setWordWrap(True)
        self.title.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.title.installEventFilter(_TwoLines(self.title, title))
        col.addWidget(self.title)
        meta = ui(lang, f"chat_kind_{self.kind}")
        if card["site"]:
            meta = f"{card['site']} · {meta}"
        self.site = _label(meta, size=11, color=TEXT_3)
        col.addWidget(self.site)
        col.addStretch(1)
        row.addLayout(col, 1)
        if self.kind == "video" and ChatCard.pane_handler is not None and _is_youtube_video(self.url):
            pane = QPushButton("  " + ui(lang, "chat_card_pane"))
            pane.setObjectName("cardpane")
            pane.setIcon(line_icon("play", "#14161C", 12))
            pane.setCursor(Qt.CursorShape.PointingHandCursor)
            pane.setToolTip(ui(lang, "chat_card_pane_tip"))
            pane.setFixedHeight(26)
            pane.setStyleSheet(f"QPushButton#cardpane {{ background: {CREAM}; color: #14161C; border: none;"
                               " border-radius: 13px; padding: 0 10px; font-size: 11px; font-weight: 600; }"
                               "QPushButton#cardpane:hover { background: #FFFFFF; }")
            handler = ChatCard.pane_handler
            pane.clicked.connect(lambda *_: handler(self.url, self.card["title"]))
            row.addWidget(pane, 0, Qt.AlignmentFlag.AlignVCenter)
        if self.url:
            ext = PlainLabel()
            ext.setPixmap(line_icon("link", TEXT_3, 14).pixmap(14, 14))
            row.addWidget(ext, 0, Qt.AlignmentFlag.AlignVCenter)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - a plain left click, released on the card
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.activate()
        super().mouseReleaseEvent(event)

    def activate(self) -> None:
        if not self.url:
            return
        try:
            open_url(self.url)
        except Exception as exc:  # noqa: BLE001 - no browser is not a reason to lose the chat
            print(f"[chat] não consegui abrir {self.url!r}: {exc}", flush=True)


def _is_youtube_video(url: str) -> bool:
    from client.video_player import video_id_of

    return video_id_of(url) is not None


# ---------------------------------------------------------------------- one turn
BUBBLE_MAX = 0.78   # the question bubble's widest, a share of the turn (painting.md §7)
ACTIONS_MS = motion.FAST    # the hover actions' fade


class QuestionBubble(QFrame):
    """The player's question: a right-aligned bubble in CONTROL, radius 16
    with the bottom-right corner at 4, padding 10 x 14, the chat's text size."""

    def __init__(self) -> None:
        super().__init__()
        self._box = QVBoxLayout(self)
        self.label = PlainLabel()
        self.label.setWordWrap(True)
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._box.addWidget(self.label)
        themes.bus().changed.connect(self._room)
        self._room()

    def _room(self) -> None:
        """Room under the bubble for its shadow, over a theme's background only."""
        self._box.setContentsMargins(14, 10, 14, 10 + (SHADOW_PAD if card_shadow() else 0))
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        big, small = 16.0, 4.0
        if card_shadow():                                   # a card's shadow, thrown down into the room kept for it
            r.adjust(0, 0, 0, -SHADOW_PAD)
            p.setBrush(Qt.BrushStyle.NoBrush)
            for i in range(1, SHADOW_PAD + 1):
                p.setPen(QPen(QColor(0, 0, 0, int(46 * (1 - i / (SHADOW_PAD + 1)) ** 2)), 1.0))
                p.drawRoundedRect(r.adjusted(1.5, 2.5, -1.5, i), big - 2, big - 2)
        path = QPainterPath()
        path.moveTo(r.left() + big, r.top())
        path.lineTo(r.right() - big, r.top())
        path.quadTo(r.right(), r.top(), r.right(), r.top() + big)
        path.lineTo(r.right(), r.bottom() - small)
        path.quadTo(r.right(), r.bottom(), r.right() - small, r.bottom())
        path.lineTo(r.left() + big, r.bottom())
        path.quadTo(r.left(), r.bottom(), r.left(), r.bottom() - big)
        path.lineTo(r.left(), r.top() + big)
        path.quadTo(r.left(), r.top(), r.left() + big, r.top())
        fill = QColor(CONTROL)
        if themes.current().family != "plain":   # over a theme's background: dark glass (widgets.CARD_ALPHA)
            fill.setAlphaF(CARD_ALPHA)
        p.setPen(QPen(QColor(255, 255, 255, tokens.HAIR_HOVER_ALPHA), 1))   # a card has a thin light border (Harry, 2026-12-24)
        p.setBrush(fill)
        p.drawPath(path)
        p.end()


class _Fader(QWidget):
    """A row that fades in on hover and out after (opacity 0 <-> 1, 120 ms)
    and keeps its room, so nothing jumps when it shows."""

    def __init__(self) -> None:
        super().__init__()
        from PySide6.QtWidgets import QGraphicsOpacityEffect
        self.effect = QGraphicsOpacityEffect(self)
        self.effect.setOpacity(0.0)
        self.setGraphicsEffect(self.effect)
        self.level = 0.0

    def fade_to(self, to: float) -> None:
        def step(v: float) -> None:
            self.level = v
            self.effect.setOpacity(v)
        motion.tween(self, self.level, to, ACTIONS_MS, step)


class AnswerArea(QWidget):
    """Ombri's answer: no box (painting.md §0/§7). The mark at the left
    margin, then the text column. Reports hover so the turn can show its
    actions."""

    hovered = Signal(bool)

    def __init__(self) -> None:
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def enterEvent(self, event) -> None:  # noqa: N802
        self.hovered.emit(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.hovered.emit(False)
        super().leaveEvent(event)


SKIN_PREVIEW_H = 190  # the 3D views and the 64x64 file (server/skins.preview), ~330 px wide
# The work phrases while a skin is drawn (server turn_state.detail): the ring turns and one
# phrase after another says what is really happening (owner, 2026-12-03). ui_texts keys.
WORK_KINDS = ("skin_draw", "skin_review", "skin_edit")
WORK_STEP_MS = 2600


def _esc(text) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _size_text(n_bytes: int, lang: str = "pt") -> str:
    """"1,2 MB" (pt/es) / "1.2 MB" (en), with a no-break space: never split over two lines."""
    mb = n_bytes / (1024 * 1024)
    text = f"{max(1, round(n_bytes / 1024))} KB" if mb < 1 else f"{mb:.1f} MB"
    return text.replace(".", ",") if lang != "en" else text


class ChatTurn(QWidget):
    """One question (a right-aligned bubble; the time and "editar" on hover)
    and Ombri's answer (no box: the mark, the stage while thinking, then the
    streamed text, its cards, and copy / outra resposta / 👍 👎 on hover)."""

    copy_done = Signal()
    confirm = Signal(bool)          # the typed note's "Sim, guardar" / "Não"
    mods_answered = Signal(str)     # "mods_install:<i>" / "mods_cancel" (a Minecraft install card)
    skin_save_requested = Signal()  # the skin card's "Salvar skin"
    skin_add_requested = Signal()   # "Colocar": into the launcher's skin library (client/skin_install.py)
    skin_skip_requested = Signal()  # "Agora não"
    rated = Signal(str, int)  # (turn id, 1 | -1 | 0): the 👍 / 👎, sent to the server (server/feedback.py)
    retry_requested = Signal(str)   # "outra resposta": the same question again
    edit_requested = Signal(str)    # "editar": the question back in the box

    def __init__(self, question: str, game: str | None, lang: str, typed: bool = False) -> None:
        super().__init__()
        self.lang = lang
        self.typed = typed
        self.question_text = question
        self.answer_text = ""
        self.game = game
        self.cards: list[dict] = []
        self.stage = ""          # one of STAGES while thinking, "" once the answer started
        self.finished = False
        self.rating = 0          # 👍 = 1, 👎 = -1, sent with the turn id (server/feedback.py)
        self.turn_id = ""        # the server's turn id (add_question); a turn without one rates locally only
        self.local = False       # drawn on this PC only (the play report): no "outra resposta"
        self._piece_start = 0    # where the newest piece starts in answer_text (for its fade-in)
        self._piece_alpha = 1.0
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(8)   # question -> answer

        # The question: a bubble at the right; its time and "editar" under it on hover.
        self.q_row = QWidget()
        q = QVBoxLayout(self.q_row)
        q.setContentsMargins(0, 0, 0, 0)
        q.setSpacing(3)
        line = QHBoxLayout()
        line.setContentsMargins(0, 0, 0, 0)
        line.addStretch(1)
        self.bubble = QuestionBubble()
        self.question = self.bubble.label
        line.addWidget(self.bubble)
        q.addLayout(line)
        self.q_meta = _Fader()
        meta = QHBoxLayout(self.q_meta)
        meta.setContentsMargins(0, 0, 4, 0)
        meta.setSpacing(6)
        meta.addStretch(1)
        self.q_time = _label(time.strftime("%H:%M"), size=11, color=TEXT_3)
        meta.addWidget(self.q_time)
        self.edit_btn = QPushButton(ui(lang, "chat_edit"))
        self.edit_btn.setObjectName("textlink")
        self.edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.edit_btn.clicked.connect(lambda: self.edit_requested.emit(self.question_text))
        meta.addWidget(self.edit_btn)
        q.addWidget(self.q_meta)
        self.q_row.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.q_row.installEventFilter(self)
        col.addWidget(self.q_row)
        self.set_question(question)

        # Ombri's answer: the mark, then the column.
        self.answer_card = AnswerArea()
        self.answer_card.hovered.connect(self._answer_hover)
        row = QHBoxLayout(self.answer_card)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        self.mini = MiniOmbri(22)
        row.addWidget(self.mini, 0, Qt.AlignmentFlag.AlignTop)
        a = QVBoxLayout()
        a.setContentsMargins(0, 2, 0, 0)
        a.setSpacing(6)
        row.addLayout(a, 1)
        head = QHBoxLayout()
        head.setSpacing(8)
        self.stage_label = ShimmerLabel()
        head.addWidget(self.stage_label)
        head.addStretch(1)
        self.stage_row = QWidget()
        self.stage_row.setLayout(head)
        head.setContentsMargins(0, 1, 0, 0)
        a.addWidget(self.stage_row)
        self.answer = PlainLabel()
        self.answer.setWordWrap(True)
        self.answer.setTextFormat(Qt.TextFormat.RichText)
        self.answer.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.answer.setStyleSheet(f"font-size: {CHAT_PX}px; color: {TEXT};")
        self.answer.hide()
        a.addWidget(self.answer)
        # A long wait after the first words (a skin is drawn for ~40 s after "Vou desenhar…"):
        # the ring keeps turning and phrases of the work go by here (set_work).
        self.work_label = ShimmerLabel()
        self.work_label.hide()
        a.addWidget(self.work_label)
        self._work: list[str] = []
        self._work_i = 0
        self._work_timer = QTimer(self)
        self._work_timer.timeout.connect(self._next_work)
        # the brewing strip (client/gui/recipe_strip.py): part of the answer, it stays here
        self.recipe_host = QWidget()
        self.recipe_row = QHBoxLayout(self.recipe_host)
        self.recipe_row.setContentsMargins(0, 2, 0, 2)
        self.recipe_row.setSpacing(0)
        self.recipe_host.hide()
        self.recipe: dict | None = None
        a.addWidget(self.recipe_host)
        self.cards_host = QWidget()
        self.cards_grid = QGridLayout(self.cards_host)
        self.cards_grid.setContentsMargins(0, 12 - SHADOW_PAD, 0, 0)   # a 12 px gap over the cards
        self.cards_grid.setHorizontalSpacing(0)
        self.cards_grid.setVerticalSpacing(0)
        self.cards_host.hide()
        a.addWidget(self.cards_host)
        self.extra_host = QWidget()   # a local card (the play report), drawn on this PC only
        self.extra_row = QVBoxLayout(self.extra_host)
        self.extra_row.setContentsMargins(0, 4, 0, 0)
        self.extra_host.hide()
        a.addWidget(self.extra_host)
        self.note_row = QWidget()  # the "Guardo?" buttons of a typed note (set_confirm)
        self.note_row.hide()
        a.addWidget(self.note_row)
        self.mods_row = QWidget()  # a Minecraft install: what goes in, "Instalar" / "Agora não" (set_mods)
        self.mods_row.hide()
        a.addWidget(self.mods_row)
        self.skin_row = QWidget()  # a skin Ombri drew: front/back preview and "Salvar skin" (set_skin)
        self.skin_row.hide()
        a.addWidget(self.skin_row)
        self.agent_row = QVBoxLayout()  # a level-3 agent task's card (client/gui/agent_card.py)
        self.agent_row.setContentsMargins(0, 6, 0, 0)
        a.addLayout(self.agent_row)
        # The actions: copy · outra resposta · 👍 👎 (26 px icon buttons), on hover only.
        self.actions = _Fader()
        acts = QHBoxLayout(self.actions)
        acts.setContentsMargins(0, 0, 0, 0)
        acts.setSpacing(2)
        self.copy_btn = IconButton("copy", ui(lang, "chat_copy"))
        self.copy_btn.clicked.connect(self._copy)
        self.retry_btn = IconButton("retry", ui(lang, "chat_retry"))
        self.retry_btn.clicked.connect(lambda: self.retry_requested.emit(self.question_text))
        self.up_btn = IconButton("thumb_up", ui(lang, "chat_good"))
        self.up_btn.clicked.connect(lambda: self._rate(1))
        self.down_btn = IconButton("thumb_down", ui(lang, "chat_bad"))
        self.down_btn.clicked.connect(lambda: self._rate(-1))
        for b in (self.copy_btn, self.retry_btn, self.up_btn, self.down_btn):
            acts.addWidget(b)
        self.time_label = _label("", size=11, color=TEXT_3)
        acts.addSpacing(6)
        acts.addWidget(self.time_label)
        acts.addStretch(1)
        self.actions.hide()
        a.addWidget(self.actions)
        col.addWidget(self.answer_card)
        self.set_stage("pensando" if question else "listening")

    def resizeEvent(self, event) -> None:  # noqa: N802 - the bubble's widest: 78 % of the turn
        self.bubble.setMaximumWidth(max(80, int(self.width() * BUBBLE_MAX)))
        super().resizeEvent(event)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - the question's hover shows its meta line
        if obj is self.q_row and event.type() in (QEvent.Type.HoverEnter, QEvent.Type.HoverLeave):
            self.q_meta.fade_to(1.0 if event.type() == QEvent.Type.HoverEnter and self.question_text else 0.0)
        return super().eventFilter(obj, event)

    def _answer_hover(self, on: bool) -> None:
        self.actions.fade_to(1.0 if on else 0.0)

    def _rate(self, value: int) -> None:
        """👍 / 👎 (a second click takes it back): shown here and sent to the
        server, which marks the exchange for the next answer and keeps the
        rating with no tester id for the fact-check (server/feedback.py)."""
        self.rating = 0 if self.rating == value else value
        self.up_btn.set_rest(OK_GREEN if self.rating == 1 else TEXT_3)
        self.down_btn.set_rest(ALERT if self.rating == -1 else TEXT_3)
        if self.turn_id:
            self.rated.emit(self.turn_id, self.rating)

    # ---------------------------------------------------------------- the question
    def set_question(self, text: str) -> None:
        self.question_text = text
        if text:
            self.question.setText(text)
            self.question.setStyleSheet(f"font-size: {CHAT_PX}px; color: {TEXT};")
        else:  # F8 pressed, the words are still on their way
            self.question.setText(ui(self.lang, "chat_stage_listening"))
            self.question.setStyleSheet(f"font-size: {CHAT_PX}px; color: {TEXT_3};")

    # ---------------------------------------------------------------- thinking
    def set_stage(self, stage: str) -> None:
        if self.answer_text or self.finished or stage not in STAGES:
            return
        self.stage = stage
        # While the player is still talking only their row shows ("Ouvindo…");
        # Ombri's panel fades in once there is something to think about.
        if stage == "listening":
            self.answer_card.hide()
        elif self.answer_card.isHidden():
            self.answer_card.show()
            motion.fade_in(self.answer_card)
        self.stage_label.set_text(ui(self.lang, f"chat_stage_{stage}"), shimmer=True)
        self.mini.set_thinking(True)

    def set_work(self, kind: str) -> None:
        """The phrases of a long job ("skin_draw": "Rascunhando…", "Apagando
        imperfeições…"), one every WORK_STEP_MS, with the ring turning, until
        its result (set_skin) or the end of the turn."""
        if self.finished or kind not in WORK_KINDS:
            return
        self._work = [p for p in ui(self.lang, f"chat_work_{kind}").split("|") if p]
        self._work_i = 0
        if not self._work:
            return
        self.work_label.set_text(self._work[0], shimmer=True)
        if self.work_label.isHidden():
            self.work_label.show()
            motion.fade_in(self.work_label, rise=0)
        self.mini.set_thinking(True)
        self._work_timer.start(WORK_STEP_MS)

    def _next_work(self) -> None:
        if not self._work:
            return
        self._work_i += 1
        if self._work_i >= len(self._work):  # the first phrase opens the job; the rest go round
            self._work_i = 1 if len(self._work) > 1 else 0
        self.work_label.set_text(self._work[self._work_i], shimmer=True)

    def stop_work(self) -> None:
        if not self._work and self.work_label.isHidden():
            return
        self._work = []
        self._work_timer.stop()
        self.work_label.hide()
        if not self.stage:
            self.mini.set_thinking(False)

    @property
    def working(self) -> bool:
        return bool(self._work)

    def _settle(self) -> None:
        self.stage = ""
        self.stop_work()
        self.mini.set_thinking(False)
        self.stage_label.set_text(time.strftime("%H:%M"), shimmer=False)
        self.stage_row.hide()  # the stage was the first line while thinking; the time moves to the actions
        self.time_label.setText(time.strftime("%H:%M"))
        self.copy_btn.setVisible(bool(self.answer_text))
        self.retry_btn.setVisible(not self.local and bool(self.question_text))
        self.actions.setVisible(bool(self.answer_text))

    @property
    def thinking(self) -> bool:
        return bool(self.stage)

    # ---------------------------------------------------------------- the answer
    def append_answer(self, piece: str) -> None:
        first = not self.answer_text
        self._piece_start = len(self.answer_text)
        self.answer_text += piece
        if first:
            self.answer.show()
            self._settle()
        self._piece_alpha = 0.0
        self._render_answer()
        motion.tween(self, 0.0, 1.0, motion.SMALL, self._fade_piece)

    def _fade_piece(self, v: float) -> None:
        self._piece_alpha = v
        self._render_answer()

    def _render_answer(self) -> None:
        old = html.escape(self.answer_text[:self._piece_start])
        new = html.escape(self.answer_text[self._piece_start:])
        if self._piece_alpha >= 0.999 or not new:
            self.answer.setText(f"<div style='line-height:155%'>{old}{new}</div>")
            return
        c = QColor(TEXT)
        self.answer.setText(f"<div style='line-height:155%'>{old}<span style='color: rgba({c.red()},{c.green()},"
                            f"{c.blue()},{self._piece_alpha:.2f})'>{new}</span></div>")

    def finish(self, outcome: str = "") -> None:
        """The turn is over. With no answer at all, the panel eases into a
        short grey line (cancelled / no connection)."""
        if self.finished and not (outcome == "agent" and not self.answer_text):
            return
        self.finished = True
        self.stop_work()
        if not self.answer_text and outcome == "agent":
            # a level-3 task: its card is the answer, and it is drawn inside answer_card (agent_row)
            self.mini.set_thinking(False)
            self.stage = ""
            self.stage_row.hide()
            self.answer_card.show()
        elif not self.answer_text and outcome == "note":
            # a typed note: its result line (show_note_result) is the whole answer
            self.mini.set_thinking(False)
            self.answer_card.hide()
        elif not self.answer_text:
            key = {"failed": "chat_failed", "no_game": "chat_no_game",
                   "cap_reached": "chat_cap"}.get(outcome, "chat_cancelled")
            self.mini.set_thinking(False)
            self.stage = ""
            self.stage_row.show()
            self.stage_label.set_text(ui(self.lang, key), shimmer=False)
        else:
            self._settle()

    # ---------------------------------------------------------------- a typed note's confirmation
    def set_confirm(self, note: str) -> None:
        """"Anotei que …. Guardo?" with two buttons. Nothing is saved without
        the "Sim" (principle 3)."""
        if self.note_row.layout() is None:
            row = QHBoxLayout(self.note_row)
            row.setContentsMargins(0, 4, 0, 0)
            row.setSpacing(8)
        row = self.note_row.layout()
        while row.count():
            w = row.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        yes = QPushButton(ui(self.lang, "chat_confirm_yes"))
        yes.setObjectName("primary")
        no = QPushButton(ui(self.lang, "chat_confirm_no"))
        no.setObjectName("small")
        for b in (yes, no):
            b.setFixedHeight(30)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            row.addWidget(b)
        row.addStretch(1)
        yes.clicked.connect(lambda: self._answer_confirm(True))
        no.clicked.connect(lambda: self._answer_confirm(False))
        if not self.answer_text:
            self.append_answer(note)
        self.note_row.show()
        motion.fade_in(self.note_row)

    def _answer_confirm(self, yes: bool) -> None:
        for b in self.note_row.findChildren(QPushButton):
            b.setEnabled(False)
        self.confirm.emit(yes)

    # ---------------------------------------------------------------- a Minecraft install (client/mod_install.py)
    def _mods_layout(self) -> QVBoxLayout:
        lay = self.mods_row.layout()
        if lay is None:
            lay = QVBoxLayout(self.mods_row)
            lay.setContentsMargins(0, 6, 0, 0)
            lay.setSpacing(6)
        while lay.count():
            item = lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        return lay

    def set_mods(self, op: str, items: list[dict]) -> None:
        """The plan the server found: one line per choice (name, kind, game
        version, files, size), its "Instalar", and "Agora não". Nothing is
        written before a click here or a spoken "sim" (principle 3)."""
        lay = self._mods_layout()
        for i, item in enumerate(items[:3]):
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(8)
            kind = ui(self.lang, "chat_mods_kind_update") if item.get("update") else \
                ui(self.lang, "chat_mods_kind_" + str(item.get("kind") or "mod")) \
                if item.get("kind") in ("mod", "shader", "resourcepack", "loader") else ""
            bits = [f"<b>{_esc(item.get('title') or '')}</b>", kind,
                    f"Minecraft {_esc(item.get('game_version') or '')}"]
            n = int(item.get("files") or 0)
            if n:
                bits.append(ui(self.lang, "chat_mods_files", n=n).replace(" ", " ") + " · "
                            + _size_text(int(item.get("size") or 0), self.lang))
            if item.get("needs_loader"):
                bits.append(ui(self.lang, "chat_mods_fabric"))
            text = _label(" · ".join(b for b in bits if b), size=13, color=TEXT_2, rich=True)
            text.setWordWrap(True)
            h.addWidget(text, 1)
            btn = QPushButton(ui(self.lang, "chat_mods_update" if item.get("update") else "chat_mods_install"))
            btn.setObjectName("primary" if op == "plan" else "small")
            btn.setFixedHeight(30)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, i=i: self._answer_mods(f"mods_install:{i}"))
            h.addWidget(btn)
            lay.addWidget(row)
        no = QPushButton(ui(self.lang, "chat_mods_not_now"))
        no.setObjectName("small")
        no.setFixedHeight(30)
        no.setCursor(Qt.CursorShape.PointingHandCursor)
        no.clicked.connect(lambda: self._answer_mods("mods_cancel"))
        bottom = QWidget()  # every row a widget: the next state clears them all
        bh = QHBoxLayout(bottom)
        bh.setContentsMargins(0, 0, 0, 0)
        bh.addWidget(no)
        bh.addStretch(1)
        lay.addWidget(bottom)
        self.mods_row.show()
        motion.fade_in(self.mods_row)

    def _answer_mods(self, cmd: str) -> None:
        for b in self.mods_row.findChildren(QPushButton):
            b.setEnabled(False)
        self.mods_answered.emit(cmd)

    def set_mods_state(self, state: str, text: str = "") -> None:
        """"installing" (a quiet line), then "done" / "failed" (what happened and
        the steps to play) or "cancelled"."""
        lay = self._mods_layout()
        line = QWidget()
        row = QHBoxLayout(line)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        if state in ("done", "failed", "cancelled"):
            ic = PlainLabel()
            icon = {"done": ("check", OK_GREEN), "failed": ("close", ALERT)}.get(state, ("close", TEXT_3))
            ic.setPixmap(line_icon(icon[0], icon[1], 14).pixmap(14, 14))
            ic.setAlignment(Qt.AlignmentFlag.AlignTop)
            row.addWidget(ic)
        words = text or ui(self.lang, {"installing": "chat_mods_installing", "cancelled": "chat_mods_cancelled"}
                            .get(state, "chat_mods_cancelled"))
        if state == "installing":
            lab = WorkingLine(size=13, color=TEXT_2)
            lab.set_text(words, True)
        else:
            lab = _label(words, size=13, color=TEXT if state == "done" else TEXT_2 if state != "cancelled" else TEXT_3)
            lab.setWordWrap(True)
            lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        if state == "installing":
            row.addWidget(lab, 0, Qt.AlignmentFlag.AlignLeft)  # as wide as its words: the light stays on them
            row.addStretch(1)
        else:
            row.addWidget(lab, 1)
        lay.addWidget(line)
        self.mods_row.show()
        motion.fade_in(self.mods_row, rise=0)

    # ---------------------------------------------------------------- a skin Ombri drew (client/skin_save.py)
    def set_skin(self, name: str, preview: QPixmap) -> None:
        self.stop_work()
        lay = self.skin_row.layout()
        if lay is None:
            lay = QVBoxLayout(self.skin_row)
            lay.setContentsMargins(0, 6, 0, 0)
            lay.setSpacing(6)
        while lay.count():
            w = lay.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self._skin_note = None
        self._skin_offer = None
        pic = PlainLabel()
        if not preview.isNull():
            pic.setPixmap(preview.scaledToHeight(SKIN_PREVIEW_H, Qt.TransformationMode.FastTransformation))
        pic.setStyleSheet(f"background: {CONTROL}; border-radius: 10px; padding: 10px;")
        pic.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        lay.addWidget(pic)
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        h.addWidget(_label(f"<b>{_esc(name)}</b>", size=13, color=TEXT_2, rich=True))
        btn = QPushButton(ui(self.lang, "chat_skin_save"))
        btn.setObjectName("primary")
        btn.setFixedHeight(30)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(self.skin_save_requested.emit)
        h.addWidget(btn)
        self._skin_btn = btn
        h.addStretch(1)
        lay.addWidget(row)
        self.skin_row.show()
        motion.fade_in(self.skin_row)

    def set_skin_state(self, state: str, text: str, path: str = "", buttons: list[str] | None = None) -> None:
        """The card's next step, each its own paragraph (owner, 2026-12-03):
        "saved" (the path a link: Explorer opens on the file), "looking" (a
        passing shimmer line), "offer" (the question + [Colocar] [Agora não]),
        "launcher_open" (said; the buttons stay), "waiting" (a kept yes: the
        reason, a moving "Esperando o launcher fechar…" line, [Cancelar]), "added" / "skipped" /
        "steps" / "result_failed" (the buttons go), "failed". A "\n" in text
        starts a new paragraph."""
        lay = self.skin_row.layout()
        if lay is None:
            return
        btn = getattr(self, "_skin_btn", None)
        if state == "saved" and btn is not None:
            # saved once: the button says so and stops (a second click would write "Nome (2).png")
            btn.setText(ui(self.lang, "chat_skin_saved"))
            btn.setObjectName("")
            btn.setEnabled(False)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        passing = getattr(self, "_skin_note", None)  # "looking" gives way to what comes next
        if passing is not None:
            passing.setParent(None)
            passing.deleteLater()
            self._skin_note = None
        offer = getattr(self, "_skin_offer", None)
        if offer is not None and state not in ("launcher_open",):
            offer.setParent(None)
            offer.deleteLater()
            self._skin_offer = None
        if state == "looking":
            line = ShimmerLabel()
            line.set_text(text, shimmer=True)
            self._skin_note = line
            lay.addWidget(line)
            motion.fade_in(line, rise=0)
            return
        at = lay.indexOf(offer) if offer is not None and state == "launcher_open" else lay.count()
        paras = [p for p in str(text or "").split("\n") if p.strip()]
        wait_line = paras.pop() if state == "waiting" and len(paras) > 1 else ""
        for i, para in enumerate(paras):
            color = ALERT if state in ("failed", "result_failed", "launcher_open") else TEXT if i == 0 else TEXT_2
            if path and str(path) in para:
                body = _esc(para).replace(_esc(path), f"<a href='file' style='color: {TEXT}; text-decoration: underline;'>"
                                                      f"{_esc(path)}</a>")
                note = _label(body, size=13, color=color)
                note.setTextFormat(Qt.TextFormat.RichText)
                note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                             | Qt.TextInteractionFlag.LinksAccessibleByMouse)
                note.setCursor(Qt.CursorShape.PointingHandCursor)
                note.linkActivated.connect(lambda _href, p=str(path): self._reveal(p))
            else:
                note = _label(para, size=13, color=color)
                note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            note.setWordWrap(True)
            note.setContentsMargins(0, 6 if i or lay.count() > 2 else 0, 0, 0)  # a gap: its own paragraph
            lay.insertWidget(at, note)
            at += 1
            motion.fade_in(note, rise=0)
        if wait_line:
            # a kept yes (owner, 2026-12-03): the line moves while Ombri waits for the launcher
            line = ShimmerLabel()
            line.set_text(wait_line, shimmer=True)
            self._skin_note = line
            lay.addWidget(line)
            motion.fade_in(line, rise=0)
        if state in ("offer", "waiting") and buttons:
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 2, 0, 0)
            h.setSpacing(8)
            # offer: [Colocar] [Agora não]; waiting: [Cancelar] alone (the same "not now" signal)
            kinds = ("add", "skip") if state == "offer" else ("skip",)
            for kind, label in zip(kinds, buttons):
                b = QPushButton(label)
                b.setObjectName("primary" if kind == "add" else "small")
                b.setFixedHeight(30)
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.clicked.connect(self.skin_add_requested.emit if kind == "add" else self.skin_skip_requested.emit)
                h.addWidget(b)
            h.addStretch(1)
            self._skin_offer = row
            lay.addWidget(row)
            motion.fade_in(row, rise=0)

    @staticmethod
    def _reveal(path: str) -> None:
        from client import skin_save
        skin_save.reveal(path)

    def show_note_result(self, saved: bool) -> None:
        """The buttons fold into one line with a tick ("Guardado") or a plain "Não guardei"."""
        row = self.note_row.layout()
        if row is None:
            return
        while row.count():
            w = row.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        ic = PlainLabel()
        ic.setPixmap(line_icon("check" if saved else "close", OK_GREEN if saved else TEXT_3, 14).pixmap(14, 14))
        row.addWidget(ic)
        row.addWidget(_label(ui(self.lang, "chat_saved" if saved else "chat_not_saved"), size=13,
                             color=TEXT if saved else TEXT_3))
        row.addStretch(1)
        motion.fade_in(self.note_row, rise=0)

    def _copy(self) -> None:
        QGuiApplication.clipboard().setText(self.answer_text)
        self.copy_btn.flash_check()
        self.copy_done.emit()

    # ---------------------------------------------------------------- cards
    def set_cards(self, cards: list[dict]) -> None:
        while self.cards_grid.count():
            widget = self.cards_grid.takeAt(0).widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self.cards = cards[:MAX_CARDS_PER_TURN]
        for i, card in enumerate(self.cards):
            w = ChatCard(card, self.lang)
            self.cards_grid.addWidget(w, i // CARD_COLUMNS, i % CARD_COLUMNS)
            motion.fade_in(w, delay=i * motion.STAGGER)
        self.cards_host.setVisible(bool(self.cards))

    def add_card(self, card: dict, thumb: QImage | None = None) -> None:
        """One more card under this answer (the in-game pane's mirror of a
        picture it showed), after the ones the server sent."""
        i = len(self.cards)
        self.cards.append(card)
        w = ChatCard(card, self.lang, thumb)
        self.cards_grid.addWidget(w, i // CARD_COLUMNS, i % CARD_COLUMNS)
        motion.fade_in(w)
        self.cards_host.show()
        if self.answer_card.isHidden():
            self.answer_card.show()

    def card_widgets(self) -> list[ChatCard]:
        return [w for w in self.cards_host.findChildren(ChatCard)]

    def set_extra(self, widget: QWidget) -> None:
        """A local card under the answer (the play report)."""
        self.extra_row.addWidget(widget)
        self.extra_host.show()
        motion.fade_in(widget)

    def append_note(self, text: str) -> None:
        note = _label(text, size=12, color=TEXT_3)
        note.setWordWrap(True)
        self.extra_row.addWidget(note)

    def set_recipe(self, card: dict) -> None:
        """The brewing strip under the answer (one per turn; a second card
        replaces the first). The panel shows at once, before the answer's
        first word, as the strip arrives right after the question."""
        from client.gui.recipe_strip import RecipeStrip

        while self.recipe_row.count():
            widget = self.recipe_row.takeAt(0).widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self.recipe = card
        strip = RecipeStrip(card, glass=False, max_w=CHAT_W - 2 * SIDE - 40)
        self.recipe_row.addWidget(strip, 0, Qt.AlignmentFlag.AlignLeft)
        self.recipe_row.addStretch(1)
        self.recipe_host.show()
        if self.answer_card.isHidden():
            self.answer_card.show()
        motion.fade_in(strip)

    def recipe_widget(self):
        from client.gui.recipe_strip import RecipeStrip

        found = self.recipe_host.findChildren(RecipeStrip)
        return found[0] if found else None


# ---------------------------------------------------------------------- the list host (paints the glow)
class _ListHost(QWidget):
    """The scrolling column. It paints the newest Ombri panel's glow behind it
    (a child can't paint outside itself), breathing slowly and quietly."""

    def __init__(self) -> None:
        super().__init__()
        self.target: Panel | None = None
        self._t0 = time.monotonic()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(33)

    def event(self, event) -> bool:
        """Grow before the rows are laid out. A row that joins a full column was laid out in the old height first, and
        everything above it was squeezed for a moment (the plan card's reasons and buttons cut, live 2026-12-25)."""
        if event.type() in (QEvent.Type.LayoutRequest, QEvent.Type.Resize) and self.layout() is not None:
            need = self.layout().totalHeightForWidth(self.width())
            if need >= 0 and need != self.minimumHeight():
                self.setMinimumHeight(need)
        return super().event(event)

    def _tick(self) -> None:
        if self.target is not None and not motion.quiet(self):
            r = self._glow_rect()
            if r is not None:
                pad = motion.GLOW_SPREAD + 2
                self.update(r.adjusted(-pad, -pad, pad, pad).toAlignedRect())

    def _glow_rect(self) -> QRectF | None:
        t = self.target
        if t is None or not t.isVisible():
            return None
        top_left = t.mapTo(self, t.panel_rect().topLeft().toPoint())
        return QRectF(top_left.x(), top_left.y(), t.panel_rect().width(), t.panel_rect().height())

    def level(self) -> float:
        if not motion.enabled():
            return motion.GLOW_MIN_ALPHA
        import math
        phase = ((time.monotonic() - self._t0) % motion.LOOP_GLOW) / motion.LOOP_GLOW
        k = 0.5 - 0.5 * math.cos(phase * 2 * math.pi)
        return motion.GLOW_MIN_ALPHA + (motion.GLOW_MAX_ALPHA - motion.GLOW_MIN_ALPHA) * k

    def paintEvent(self, event) -> None:  # noqa: N802
        r = self._glow_rect()
        if r is not None:
            p = QPainter(self)
            paint_glow(p, r, self.level())
            p.end()


# ---------------------------------------------------------------------- tabs
class TabBar(QWidget):
    """Conversa / Links in a charcoal capsule, the active one under a coral
    blob that moves like a drop of liquid (painting.md §6): its leading edge
    leaves first (180 ms, OutCubic), the trailing edge follows (320 ms,
    OutBack), so it stretches toward the new tab and snaps back into a pill,
    with a small squash on arrival. The "‹" closes the chat."""

    changed = Signal(int)
    close_requested = Signal()
    LEAD_MS, TRAIL_MS, SQUASH_MS = motion.TAB_LEAD, motion.TAB_TRAIL, motion.TAB_SQUASH
    TRAIL_WAIT_MS = motion.TAB_TRAIL_WAIT

    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(52)
        row = QHBoxLayout(self)
        row.setContentsMargins(16, 8, 10, 4)
        row.setSpacing(0)
        self.buttons: list[QPushButton] = []
        for i, icon in enumerate(("chat", "link", "history")):
            b = QPushButton()
            b.setObjectName("tabbtn")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(32)
            b.setIconSize(QSize(16, 16))
            b.setProperty("icon_kind", icon)
            b.clicked.connect(lambda _=False, i=i: self.select(i))
            row.addSpacing(4 if i == 0 else 0)
            row.addWidget(b)
            self.buttons.append(b)
        row.addSpacing(4)
        row.addStretch(1)
        self.close_btn = IconButton("chevron_left", "", 30, 16)
        self.close_btn.clicked.connect(self.close_requested.emit)
        row.addWidget(self.close_btn)
        self.index = 0
        self._l = self._r = 0.0          # the blob's edges (x), each on its own animation
        self._anims: dict[str, object] = {}
        self._placed = False
        self._squash = 0.0               # 0..1..0 on arrival
        self._bump = 0.0
        self.moves: list[tuple[str, float, int]] = []  # (edge, to, ms) of the last move, for the harness

    def set_texts(self, talk: str, links: str, close_tip: str, history: str = "") -> None:
        self.buttons[0].setText(talk)
        self.buttons[1].setText(links)
        self.buttons[2].setText(history or "History")
        self.close_btn.setToolTip(close_tip)
        f = QFont(BODY_FAMILY)
        f.setPixelSize(13)
        f.setWeight(QFont.Weight.DemiBold)
        for b in self.buttons:
            b.setFixedWidth(QFontMetrics(f).horizontalAdvance(b.text()) + 52)
        self._icons()
        QTimer.singleShot(0, self, lambda: self._move_pill(animate=False))

    def _icons(self) -> None:
        for i, b in enumerate(self.buttons):
            b.setIcon(line_icon(b.property("icon_kind"), TEXT if i == self.index else TEXT_3, 16))

    def select(self, index: int, emit: bool = True) -> None:
        self.index = index
        for i, b in enumerate(self.buttons):
            b.setProperty("on", i == index)
            b.style().unpolish(b)
            b.style().polish(b)
        self._icons()
        self._move_pill(animate=True)
        if emit:
            self.changed.emit(index)

    def capsule(self) -> QRectF:
        a, b = self.buttons[0].geometry(), self.buttons[-1].geometry()
        return QRectF(a.left() - 4, a.top() - 4, b.right() - a.left() + 9, a.height() + 8)

    def _anim(self, edge: str, to: float, ms: int, curve, record: bool = True) -> None:
        old = self._anims.pop(edge, None)
        if old is not None:
            try:
                old.stop()
            except RuntimeError:
                pass

        def step(v: float, edge=edge) -> None:
            setattr(self, edge, float(v))
            self.update()
        if record:
            self.moves.append((edge, to, ms))
        a = motion.tween(self, getattr(self, edge), to, ms, step, curve=curve)
        if a is not None:
            self._anims[edge] = a

    def _move_pill(self, animate: bool) -> None:
        target = QRectF(self.buttons[self.index].geometry())
        if not animate or not self._placed:
            self._trail_token = getattr(self, "_trail_token", 0) + 1
            for a in self._anims.values():
                try:
                    a.stop()
                except RuntimeError:
                    pass
            self._anims.clear()
            self._l, self._r = target.left(), target.right()
            self._placed = target.width() > 0
            self.update()
            return
        self.moves = []
        going_right = target.center().x() > (self._l + self._r) / 2
        lead, trail = ("_r", "_l") if going_right else ("_l", "_r")
        end = {"_l": target.left(), "_r": target.right()}
        self._anim(lead, end[lead], self.LEAD_MS, motion.CURVE)
        # the trailing edge waits a beat before it follows (OutBack starts fast: without
        # the wait the two edges move almost together and there is no stretch), and
        # still lands at TRAIL_MS
        self._trail_token = getattr(self, "_trail_token", 0) + 1
        token = self._trail_token
        self.moves.append((trail, end[trail], self.TRAIL_MS))
        old = self._anims.pop(trail, None)
        if old is not None:
            try:
                old.stop()
            except RuntimeError:
                pass

        def follow() -> None:
            if token == self._trail_token:
                self._anim(trail, end[trail], self.TRAIL_MS - self.TRAIL_WAIT_MS, motion.OVERSHOOT,
                           record=False)
        if motion.enabled():
            QTimer.singleShot(self.TRAIL_WAIT_MS, self, follow)
        else:
            follow()
        QTimer.singleShot(self.LEAD_MS if motion.enabled() else 0, self, self._arrive)

    def _arrive(self) -> None:
        """The squash: the blob's height 100 % -> 92 % -> 100 % (160 ms)."""
        def step(v: float) -> None:
            self._squash = 1.0 - abs(1.0 - 2.0 * v)
            self.update()
        motion.tween(self, 0.0, 1.0, self.SQUASH_MS, step, curve=motion.EVEN)

    def blob(self) -> QRectF:
        b = self.buttons[self.index].geometry()
        h = b.height() * (1.0 - 0.08 * self._squash)
        return QRectF(self._l, b.top() + (b.height() - h) / 2, max(0.0, self._r - self._l), h)

    def bump(self) -> None:
        """The Links count just went up: a short coral flash on its tab."""
        def step(v: float) -> None:
            self._bump = v
            self.update()
        motion.tween(self, 1.0, 0.0, motion.FLASH, step)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._move_pill(animate=False)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cap = self.capsule()
        p.setPen(QPen(HAIR, 1))
        p.setBrush(QColor(PANEL))
        p.drawRoundedRect(cap.adjusted(0.5, 0.5, -0.5, -0.5), cap.height() / 2, cap.height() / 2)
        if self._placed:
            r = self.blob()
            fill = QColor(tokens.ACCENT)
            fill.setAlphaF(0.14)
            edge = QColor(tokens.ACCENT)
            edge.setAlphaF(0.55)
            p.setPen(QPen(edge, 1))
            p.setBrush(fill)
            p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), r.height() / 2, r.height() / 2)
        if self._bump > 0.01:
            b = QRectF(self.buttons[1].geometry())
            c = QColor(tokens.ACCENT)
            c.setAlphaF(0.30 * self._bump)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c)
            p.drawRoundedRect(b, b.height() / 2, b.height() / 2)
        p.end()


# ---------------------------------------------------------------------- the input box
class _Editor(QPlainTextEdit):
    send = Signal()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Enter sends, Shift+Enter is a new line
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (
                event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.send.emit()
            return
        super().keyPressEvent(event)


class Chip(QPushButton):
    """A round chip (the game, "Lembrar"). `checkable` chips fill when on: blue in Ombri's own themes, the
    theme's accent under a theme (Harry, 2026-12-25: "Lembrar" stayed blue over Minecraft's green)."""

    def __init__(self, checkable: bool = False) -> None:
        super().__init__()
        self.setObjectName("chatchip")
        if checkable:
            themes.styled(self, lambda: "" if themes.current().family == "plain" else
                          f"QPushButton#chatchip:checked {{ background: {tokens.ACCENT}; color: {tokens.ACCENT_INK}; "
                          f"border: 1px solid {tokens.ACCENT}; }}")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(28)
        self.setCheckable(checkable)


class ChatInput(Panel):
    """The box: the text, the game chip, "Lembrar", the mic and send. Focus
    brightens the hairline toward coral; the send button turns coral as soon
    as there's text and dims back when empty."""

    send_requested = Signal(str, bool)     # text, remember
    mic_requested = Signal()
    game_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.lang = "pt"
        self.keys = {"ask": "F8"}
        box = QVBoxLayout(self)
        box.setContentsMargins(SHADOW_PAD + 12, SHADOW_PAD + 8, SHADOW_PAD + 10, SHADOW_PAD + 10)
        box.setSpacing(8)
        self.edit = _Editor()
        self.edit.setObjectName("chatedit")
        themes.bus().changed.connect(lambda: self._set_focus(self._focus))   # the border holds the accent: a new theme, a new border
        themes.bus().changed.connect(self._remember_icon)
        self.edit.setTabChangesFocus(True)
        self.edit.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.edit.setFixedHeight(44)
        self.edit.textChanged.connect(self._changed)
        self.edit.send.connect(self.submit)
        self.edit.installEventFilter(self)
        box.addWidget(self.edit)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.plus = PlusButton()   # painting.md §2: the quick menu's +
        row.addWidget(self.plus)
        self._game: str | None = None
        self.game_chip = Chip()
        self.game_chip.clicked.connect(self.game_requested.emit)
        row.addWidget(self.game_chip)
        self.set_game(None)
        self.remember_chip = Chip(checkable=True)
        self.remember_chip.toggled.connect(self._remember_toggled)
        row.addWidget(self.remember_chip)
        self.hint = _label("", size=11, color=TEXT_3)
        row.addWidget(self.hint)
        row.addStretch(1)
        self.mode = ModeSwitch()   # normal or Combo, when the server offers Combo
        row.addWidget(self.mode)
        self.mic = MicButton()
        self.mic.clicked.connect(self.mic_requested.emit)
        row.addWidget(self.mic)
        self.send_btn = SendButton()
        self.send_btn.clicked.connect(self.submit)
        row.addWidget(self.send_btn)
        box.addLayout(row)
        self._focus = 0.0

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt's name
        super().resizeEvent(event)
        self._fit()

    def set_mode(self, lang: str, enabled: bool, on: bool) -> None:
        """Normal or Combo (ModeSwitch), and the row made to fit with or without it."""
        self.mode.set_mode(lang, enabled, on)
        self._fit()

    def _fit(self) -> None:
        """A narrow box has no room for everything: Combo's switch becomes one round button, and with it
        there "Lembrar" keeps its icon and loses its word (the word stays as its tooltip and its name)."""
        narrow = self.width() < ModeSwitch.NARROW
        self.mode.set_compact(narrow)
        word = ui(self.lang, "chat_remember")
        short = narrow and not self.mode.isHidden()
        self.remember_chip.setText("" if short else word)
        self.remember_chip.setToolTip(word if short else "")
        self.remember_chip.setAccessibleName(word)

    def set_language(self, lang: str, keys: dict) -> None:
        self.lang = lang
        self.keys = dict(keys)
        self._fit()   # "Lembrar", whole or icon only
        self.set_game(self._game)
        self._remember_toggled(self.remember_chip.isChecked())
        self.mic.setToolTip(ui(lang, "chat_mic", ask=keys.get("ask", "F8")))
        self.send_btn.setToolTip(ui(lang, "chat_send"))
        self.plus.setToolTip(ui(lang, "quick_tip"))

    def set_game(self, game: str | None) -> None:
        """The chip names the game, or says "Jogo" when none is known yet (never empty)."""
        self._game = game or None
        self.game_chip.setText(game or ui(self.lang, 'chat_game_none'))
        set_chevron(self.game_chip, "down", 9)

    def _remember_toggled(self, on: bool) -> None:
        self.edit.setPlaceholderText(ui(self.lang, "chat_remember_placeholder" if on else "chat_placeholder"))
        self._remember_icon()

    def _remember_icon(self) -> None:
        """An icon is a picture: a new theme, a new one, in its ink."""
        on = self.remember_chip.isChecked()
        self.remember_chip.setIcon(line_icon("check" if on else "note", tokens.ACCENT_INK if on else TEXT_2, 13))

    def _changed(self) -> None:
        text = self.edit.toPlainText()
        if len(text) > MESSAGE_MAX:
            cursor = self.edit.textCursor()
            self.edit.blockSignals(True)
            self.edit.setPlainText(text[:MESSAGE_MAX])
            self.edit.blockSignals(False)
            cursor.setPosition(MESSAGE_MAX)
            self.edit.setTextCursor(cursor)
            text = text[:MESSAGE_MAX]
        self.hint.setText(ui(self.lang, "chat_too_long", n=MESSAGE_MAX) if len(text) >= MESSAGE_MAX - 20 else "")
        self.send_btn.set_ready(bool(text.strip()))
        # Grow with the text, 1 to 5 lines.
        doc_h = int(self.edit.document().size().height() * QFontMetrics(self.edit.font()).lineSpacing()) + 14
        self.edit.setFixedHeight(max(44, min(120, doc_h)))

    def submit(self) -> None:
        text = " ".join(self.edit.toPlainText().split())
        if not text:
            return
        remember = self.remember_chip.isChecked()
        self.send_btn.press()
        self.edit.clear()
        self.remember_chip.setChecked(False)
        self.send_requested.emit(text, remember)

    def fill(self, text: str) -> None:
        """A suggestion clicked: its words typed into the box, fast."""
        self.edit.clear()
        self.edit.setFocus()
        if not motion.enabled():
            self.edit.setPlainText(text)
            self.edit.moveCursor(self.edit.textCursor().MoveOperation.End)
            return

        def step(v: float) -> None:
            self.edit.setPlainText(text[:int(round(v))])
            self.edit.moveCursor(self.edit.textCursor().MoveOperation.End)
        motion.tween(self, 0.0, float(len(text)), min(motion.TYPE_MAX, motion.TYPE_CHAR * len(text)), step,
                     curve=motion.EVEN)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - focus: the hairline warms toward coral
        if obj is self.edit and event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            to = 1.0 if event.type() == QEvent.Type.FocusIn else 0.0
            motion.tween(self, self._focus, to, motion.FAST, self._set_focus)
        return super().eventFilter(obj, event)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        from client.gui.backdrop import Backdrop
        layer = self.window().findChild(Backdrop)          # the theme's background draws the halos around this box
        if layer is not None:
            layer.follow_ask(self)

    def _set_focus(self, v: float) -> None:
        self._focus = v
        c = QColor(tokens.ACCENT)
        base = QColor(HAIR)
        mix = QColor(int(base.red() + (c.red() - base.red()) * v), int(base.green() + (c.green() - base.green()) * v),
                     int(base.blue() + (c.blue() - base.blue()) * v), int(base.alpha() + (80 - base.alpha()) * v))
        self.set_hair(mix)


_DOTS: dict[str, QPixmap] = {}


def dot_field(color: QColor, size: int, pitch: float = 3.2, dot: float = 0.9, dpr: float = 2.0) -> QPixmap:
    """A square of tiny dots (cached per colour and size): the send button's
    perforated face. Drawn once per state, never per frame."""
    key = f"{color.name(QColor.NameFormat.HexArgb)}:{size}:{pitch}:{dot}:{dpr}"
    pm = _DOTS.get(key)
    if pm is None:
        pm = QPixmap(int(size * dpr), int(size * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        q = QPainter(pm)
        q.setRenderHint(QPainter.RenderHint.Antialiasing)
        y = pitch / 2
        while y < size:
            x = pitch / 2
            while x < size:
                q.fillRect(QRectF(x, y, dot, dot), color)
                x += pitch
            y += pitch
        q.end()
        _DOTS[key] = pm
    return pm


class PlusButton(QPushButton):
    """The quick menu's + (32 px, a CONTROL hairline circle). Open, it turns
    45 degrees into an x (`rotate_to`)."""

    ripple_shape = (0, None)

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(32, 32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet("background: transparent; border: none;")
        self.angle = 0.0
        self._hover = 0.0

    def rotate_to(self, deg: float) -> None:
        def step(v: float) -> None:
            self.angle = v
            self.update()
        motion.tween(self, self.angle, float(deg), motion.PLUS_TURN, step, curve=motion.OVERSHOOT)

    def enterEvent(self, event) -> None:  # noqa: N802
        motion.tween(self, self._hover, 1.0, motion.FAST, self._set_hover)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        motion.tween(self, self._hover, 0.0, motion.FAST, self._set_hover)
        super().leaveEvent(event)

    def _set_hover(self, v: float) -> None:
        self._hover = v
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QPointF(self.width() / 2, self.height() / 2)
        edge = QColor(255, 255, 255, int(26 + 20 * self._hover))
        p.setPen(QPen(edge, 1))
        p.setBrush(mix(PANEL, CONTROL, 0.4 + 0.6 * self._hover))
        p.drawEllipse(c, 15.5, 15.5)
        p.translate(c)
        p.rotate(self.angle)
        pen = QPen(QColor(TEXT if self._hover > 0.5 or self.angle > 1 else TEXT_2), 1.8)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawLine(QPointF(0, -6), QPointF(0, 6))
        p.drawLine(QPointF(-6, 0), QPointF(6, 0))
        p.end()


# (icon, ui key, what it does) - a closed list (principle 1): each pill fills or sends a
# fixed text or opens a fixed flow; the model is never asked which one was meant.
QUICK_ACTIONS = (("camera", "quick_screen"), ("cube", "quick_build"), ("note", "quick_note"),
                 ("chart", "quick_report"))
PILL_H, PILL_STEP = 34, 42


class QuickPill(QPushButton):
    """One shortcut above the input: height 34, a pill, #16181E at 92 %, a
    hairline, a 16 px line icon and 13 px text."""

    ripple_shape = (0, None)

    def __init__(self, icon: str, key: str) -> None:
        super().__init__()
        from PySide6.QtWidgets import QGraphicsOpacityEffect
        self.icon_kind, self.key = icon, key
        self.setFixedHeight(PILL_H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet("background: transparent; border: none;")
        self.effect = QGraphicsOpacityEffect(self)
        self.effect.setOpacity(0.0)
        self.setGraphicsEffect(self.effect)
        self.opacity = 0.0
        self._hover = False
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def set_text(self, text: str) -> None:
        self.setText(text)
        f = QFont(BODY_FAMILY)
        f.setPixelSize(13)
        self.setFixedWidth(QFontMetrics(f).horizontalAdvance(text) + 14 + 16 + 8 + 16)

    def fade_to(self, to: float, ms: int) -> None:
        def step(v: float) -> None:
            self.opacity = v
            self.effect.setOpacity(v)
        motion.tween(self, self.opacity, to, ms, step, on_done=(self.hide if to <= 0 else None))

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
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        fill = QColor("#1F232B" if self._hover else PANEL)
        fill.setAlphaF(0.92)
        p.setPen(QPen(HAIR_HOVER if self._hover else HAIR, 1))
        p.setBrush(fill)
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        p.drawPixmap(14, (self.height() - 16) // 2, line_icon(self.icon_kind, TEXT_2, 16).pixmap(16, 16))
        f = QFont(BODY_FAMILY)
        f.setPixelSize(13)
        p.setFont(f)
        p.setPen(QColor(TEXT))
        p.drawText(QRectF(14 + 16 + 8, 0, self.width() - 38, self.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())
        p.end()


class QuickMenu(QObject):
    """The + in the input and the four shortcut pills above it (painting.md §2).
    Open: the + turns into an x and the pills rise in a staggered spring (pill
    i from the + to y = -(i+1)*42, OutBack 260 ms, 35*i ms apart); closing
    goes back with no stagger, 140 ms. Esc and a click outside close it."""

    picked = Signal(str)   # the pill's ui key (QUICK_ACTIONS)

    def __init__(self, host: QWidget, anchor: PlusButton) -> None:
        super().__init__(host)
        self.host, self.anchor = host, anchor
        self.open_ = False
        self.available = lambda key: True   # the view says which pills apply now
        self.pills = [QuickPill(icon, key) for icon, key in QUICK_ACTIONS]
        for pill in self.pills:
            pill.setParent(host)
            pill.hide()
            pill.clicked.connect(lambda _=False, pl=pill: self._pick(pl))
        self.group = None
        anchor.clicked.connect(self.toggle)

    def set_language(self, lang: str) -> None:
        for pill in self.pills:
            pill.set_text(ui(lang, pill.key))

    def visible_pills(self) -> list[QuickPill]:
        return [pl for pl in self.pills if self.available(pl.key)]

    def _base(self) -> QPoint:
        return self.anchor.mapTo(self.host, QPoint(0, 0))

    def slot(self, i: int) -> QPoint:
        base = self._base()
        return QPoint(base.x(), base.y() - 8 - (i + 1) * PILL_STEP + (PILL_STEP - PILL_H))

    def toggle(self) -> None:
        self.set_open(not self.open_)

    def set_open(self, on: bool) -> None:
        from PySide6.QtCore import QParallelAnimationGroup, QPropertyAnimation, QSequentialAnimationGroup
        from PySide6.QtWidgets import QApplication
        if on == self.open_:
            return
        self.open_ = on
        if self.group is not None:
            self.group.stop()
        self.group = QParallelAnimationGroup(self)
        base = self._base()
        base = QPoint(base.x(), base.y() - 2)
        shown = self.visible_pills() if on else [pl for pl in self.pills if pl.isVisible()]
        for i, pill in enumerate(shown):
            end = self.slot(i)
            if not on:
                end = pill.pos()
            if on:
                pill.move(base)
                pill.show()
                pill.raise_()
            if motion.enabled():
                seq = QSequentialAnimationGroup()
                if on and i:
                    seq.addPause(motion.MENU_STAGGER * i)
                a = QPropertyAnimation(pill, b"pos")
                a.setDuration(motion.MENU_RISE if on else motion.MENU_SINK)
                a.setStartValue(base if on else end)
                a.setEndValue(end if on else base)
                a.setEasingCurve(motion.OVERSHOOT if on else motion.LEAVE)
                seq.addAnimation(a)
                self.group.addAnimation(seq)
                if on and i:
                    QTimer.singleShot(motion.MENU_STAGGER * i, pill,
                                      lambda pl=pill: pl.fade_to(1.0, motion.MENU_FADE_IN))
                else:
                    pill.fade_to(1.0 if on else 0.0, motion.MENU_FADE_IN if on else motion.MENU_FADE_OUT)
            else:
                pill.move(end if on else base)
                pill.effect.setOpacity(1.0 if on else 0.0)
                pill.opacity = 1.0 if on else 0.0
                pill.setVisible(on)
        for pill in self.pills:
            if on and pill not in shown:
                pill.hide()
        self.group.start()
        self.anchor.rotate_to(45 if on else 0)
        app = QApplication.instance()
        if app is not None:
            (app.installEventFilter if on else app.removeEventFilter)(self)

    def _pick(self, pill: QuickPill) -> None:
        self.set_open(False)
        self.picked.emit(pill.key)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Esc, or a click outside, closes it
        if not self.open_:
            return False
        t = event.type()
        if t == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self.set_open(False)
            return True
        # any widget's press, as it is first handed to it: a button takes its press and the window
        # takes the top bar's (to move), so neither ever reached the window itself, and the menu
        # stayed open over the page a sidebar row had just brought up
        if t == QEvent.Type.MouseButtonPress and isinstance(obj, QWidget):
            gp = event.globalPosition().toPoint()
            inside = [w for w in self.visible_pills() + [self.anchor]
                      if w.isVisible() and w.rect().contains(w.mapFromGlobal(gp))]
            if not inside:
                self.set_open(False)
        return False


class SendButton(QPushButton):
    """The chat's send (painting.md §1, after the owner's green dotted button):
    a 30 px circle covered in tiny recessed dots. Ready = flat coral, a lighter
    rim, an inner top highlight and bottom shade, a soft coral glow, a dark
    arrow; not ready = the same face in grey, no glow, a grey arrow. `_k`
    (0 -> 1, eased) blends the two; `press()` shrinks it a little."""

    R = 15.0
    ripple_shape = (5, None)

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(40, 40)  # the glow's room around the 30 px face
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._k = 0.0
        self._press = 0.0
        self.setStyleSheet("background: transparent; border: none;")

    def set_ready(self, on: bool) -> None:
        target = 1.0 if on else 0.0
        if abs(target - self._k) < 0.01:
            return
        motion.tween(self, self._k, target, motion.SMALL, self._set_k)

    def _set_k(self, v: float) -> None:
        self._k = v
        self.update()

    def press(self) -> None:
        def step(v: float) -> None:
            self._press = v
            self.update()
        motion.tween(self, 1.0, 0.0, motion.SMALL, step)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        k = self._k
        c = QPointF(self.width() / 2, self.height() / 2)
        r = self.R * (1.0 - 0.06 * self._press)
        if k > 0.01:  # soft glow
            from PySide6.QtGui import QRadialGradient
            g = QRadialGradient(c, r + 6)
            glow = QColor(tokens.ACCENT)
            g.setColorAt(0.6, QColor(glow.red(), glow.green(), glow.blue(), int(140 * k)))
            g.setColorAt(1.0, QColor(glow.red(), glow.green(), glow.blue(), 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(g)
            p.drawEllipse(c, r + 6, r + 6)
        disc = QPainterPath()
        disc.addEllipse(c, r, r)
        p.fillPath(disc, mix(CONTROL, tokens.ACCENT, k))  # flat face, no gradient
        p.save()
        p.setClipPath(disc)
        dot = mix("#1C1F26", "#6E1908", k)
        dot.setAlphaF(0.55)
        side = int(2 * self.R) + 2
        p.drawPixmap(QPointF(c.x() - side / 2, c.y() - side / 2), dot_field(dot, side))
        shade = QLinearGradient(0, c.y() - r, 0, c.y() + r)  # recessed: top highlight, bottom shade
        shade.setColorAt(0, QColor(255, 220, 200, int(70 * k)))
        shade.setColorAt(0.5, QColor(0, 0, 0, 0))
        shade.setColorAt(1, QColor(120, 30, 10, int(90 * k)))
        p.fillPath(disc, shade)
        p.restore()
        p.setPen(QPen(QColor(255, 150, 120, int(90 * k)), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(c, r - 0.5, r - 0.5)
        pen = QPen(mix(TEXT_3, tokens.ACCENT_INK, k), 2.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.drawLine(QPointF(c.x(), c.y() + 6), QPointF(c.x(), c.y() - 6))
        p.drawLine(QPointF(c.x() - 5, c.y() - 1), QPointF(c.x(), c.y() - 6))
        p.drawLine(QPointF(c.x() + 5, c.y() - 1), QPointF(c.x(), c.y() - 6))
        p.end()


class ModeSwitch(QAbstractButton):
    """Normal or Combo, in the question box (Harry, 2026-12-24): one spark for a question and its answer,
    three for Combo, where Ombri does the work. The lit side is the mode now; Combo's is in the accent.
    A click ASKS for the other mode (`requested`): the switch turns only when the app says the mode changed
    (`set_mode`), so it never shows a mode the server did not give. Hidden when the server offers no Combo."""

    requested = Signal(bool)
    ripple_shape = (0, None)   # fully round, like its track (motion.button_shape)
    W, H = 68, 32
    NARROW = 520   # a question box narrower than this has no room for two sides: one round button, the mode now

    def __init__(self) -> None:
        super().__init__()
        self.compact = False
        self.ring = False      # the keyboard's ring: only when Tab brought the focus
        self._hover = False
        self._anim = None
        self.setFixedSize(self.W, self.H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.on = False
        self._k = 0.0          # where the lit side is: 0 normal, 1 Combo
        self.clicked.connect(lambda *_: self.requested.emit(not self.on))
        self.hide()

    def set_mode(self, lang: str, enabled: bool, on: bool) -> None:
        self.setVisible(enabled)
        said = f"{MODE_NAME}: {ui(lang, 'combo_on' if on else 'combo_off')}. {ui(lang, 'combo_tip', name=MODE_NAME)}"
        self.setToolTip(said)
        self.setAccessibleName(said)
        if on != self.on:
            self.on = on
            if self._anim is not None:
                try:
                    self._anim.stop()
                except RuntimeError:
                    pass
            self._anim = motion.tween(self, self._k, 1.0 if on else 0.0, motion.SWITCH if self.isVisible() else 0, self._slide)

    def set_compact(self, on: bool) -> None:
        if on != self.compact:
            self.compact = on
            self.setFixedSize(self.H if on else self.W, self.H)
            self.update()

    def _slide(self, v: float) -> None:
        self._k = float(v)
        self.update()

    def focusInEvent(self, event) -> None:  # noqa: N802
        self.ring = event.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason)
        self.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self.ring = False
        self.update()
        super().focusOutEvent(event)

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self.update()
        super().leaveEvent(event)

    @staticmethod
    def _spark(p: QPainter, x: float, y: float, r: float) -> None:
        path = QPainterPath(QPointF(x, y - r))
        for dx, dy in ((0.25, -0.25), (1, 0), (0.25, 0.25), (0, 1), (-0.25, 0.25), (-1, 0), (-0.25, -0.25)):
            path.lineTo(x + dx * r, y + dy * r)
        path.closeSubpath()
        p.drawPath(path)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if self.ring:
            p.setPen(QPen(QColor(TEXT_2), 1))
        else:
            p.setPen(QPen(QColor(255, 255, 255, tokens.HAIR_HOVER_ALPHA if self._hover else tokens.HAIR_ALPHA), 1))
        p.setBrush(QColor(tokens.CARD))
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        half = self.H - 6 if self.compact else (self.W - 6) / 2
        lit = QRectF(3 + (0 if self.compact else half * self._k), 3, half, self.H - 6)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(mix(CONTROL, tokens.ACCENT, self._k))
        p.drawRoundedRect(lit, lit.height() / 2, lit.height() / 2)
        cy = self.H / 2
        p.setBrush(Qt.BrushStyle.NoBrush)
        sides = ((self._k >= 0.5, self.H / 2),) if self.compact else ((False, 3 + half / 2), (True, 3 + half * 1.5))
        for combo, cx in sides:
            chosen = 1.0 if self.compact else (self._k if combo else 1.0 - self._k)
            ink = mix(TEXT_3, tokens.ACCENT_INK if combo else TEXT, chosen)   # dark words on the accent, as on the main buttons
            p.setPen(QPen(ink, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            if combo:
                for dx, dy, size in ((-3.5, 1.5, 6.0), (5.5, -4.5, 3.6), (5.5, 5.5, 2.8)):
                    self._spark(p, cx + dx, cy + dy, size)
            else:
                self._spark(p, cx, cy, 7.5)


class MicButton(QPushButton):
    """The mic (= F8). While Ombri listens: a blue ring pulses and five bars
    follow the real mic level (`set_level`). Round, like the + and send beside it."""

    ripple_shape = (1, None)

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(32, 32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet("background: transparent; border: none;")
        self.listening = False
        self._level = 0.0
        self._hover = 0.0
        self._t0 = time.monotonic()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

    def set_listening(self, on: bool) -> None:
        self.listening = on
        if on:
            self._timer.start(33)
        else:
            self._timer.stop()
            self._level = 0.0
        self.update()

    def set_level(self, level: float) -> None:
        self._level = max(self._level, max(0.0, min(1.0, level)))

    def _tick(self) -> None:
        self._level *= 0.85
        if not motion.quiet(self):
            self.update()

    def enterEvent(self, event) -> None:  # noqa: N802
        motion.tween(self, self._hover, 1.0, motion.FAST, self._set_hover)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        motion.tween(self, self._hover, 0.0, motion.FAST, self._set_hover)
        super().leaveEvent(event)

    def _set_hover(self, v: float) -> None:
        self._hover = v
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        import math
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QPointF(self.width() / 2, self.height() / 2)
        if self.listening:
            t = time.monotonic() - self._t0
            k = 0.5 - 0.5 * math.cos(t * 2 * math.pi / motion.LOOP_MIC)
            ring = QColor(OK_GREEN)
            ring.setAlphaF(0.25 + 0.35 * k)
            p.setPen(QPen(ring, 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(c, 13 + 2 * k, 13 + 2 * k)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(OK_GREEN))
            for i in range(5):
                wob = 0.35 + 0.65 * abs(math.sin(t * 7 + i * 1.3))
                h = 3 + 12 * self._level * wob
                p.drawRoundedRect(QRectF(c.x() - 9 + i * 4, c.y() - h / 2, 2.4, h), 1.2, 1.2)
        else:
            if self._hover:
                bg = QColor(CONTROL)
                bg.setAlphaF(self._hover)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(bg)
                p.drawEllipse(c, 15, 15)
            p.drawPixmap(8, 8, line_icon("mic", TEXT if self._hover > 0.5 else TEXT_2, 16).pixmap(16, 16))
        p.end()


# ---------------------------------------------------------------------- empty state
class Suggestion(Panel):
    clicked = Signal(str)

    def __init__(self, icon: str) -> None:
        super().__init__(hover=True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        col = QVBoxLayout(self)
        col.setContentsMargins(SHADOW_PAD + 12, SHADOW_PAD + 8, SHADOW_PAD + 10, SHADOW_PAD + 10)
        col.setSpacing(3)
        ic = PlainLabel()
        ic.setPixmap(line_icon(icon, TEXT_3, 16).pixmap(16, 16))
        col.addWidget(ic)
        self.title = _label("", size=13, weight=600)
        self.title.setWordWrap(True)
        col.addWidget(self.title)
        self.sub = _label("", size=12, color=TEXT_3)
        self.sub.setWordWrap(True)
        col.addWidget(self.sub)
        col.addStretch(1)
        self.fill_text = ""

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit(self.fill_text)
        super().mouseReleaseEvent(event)


class EmptyState(QWidget):
    """The empty chat: a question, a line, three suggestions. The suggestions sit side by side,
    and one under another when this is narrower than `stack_under`. Today's chat never is (it is
    440 wide here, three across, as always; the limit sits well under that). In the 0.3.0 frame the window can be made narrow,
    and three across wrapped each title over three or four lines: there `ChatView.set_framed`
    raises the limit to STACK_UNDER_FRAMED."""

    fill_requested = Signal(str)
    STACK_UNDER = 400
    STACK_UNDER_FRAMED = 560

    def __init__(self) -> None:
        super().__init__()
        col = QVBoxLayout(self)
        col.setContentsMargins(18, 0, 18, 0)
        col.setSpacing(8)
        col.addStretch(1)
        self.title = _label("", size=19, weight=600, heading=True)
        self.title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.title.setWordWrap(True)
        col.addWidget(self.title)
        self.sub = _label("", size=13, color=TEXT_2)
        self.sub.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.sub.setWordWrap(True)
        col.addWidget(self.sub)
        col.addSpacing(10)
        grid = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        grid.setSpacing(0)
        self._grid = grid
        self.stack_under = self.STACK_UNDER
        self.suggestions = [Suggestion("chat"), Suggestion("cube"), Suggestion("note")]
        for s in self.suggestions:
            s.clicked.connect(self.fill_requested.emit)
            grid.addWidget(s, 1)
        col.addLayout(grid)
        col.addStretch(2)

    def stacked(self) -> bool:
        return self._grid.direction() == QBoxLayout.Direction.TopToBottom

    def set_stack_under(self, width: int) -> None:
        self.stack_under = width
        self._arrange()

    def _arrange(self) -> None:
        stack = self.width() < self.stack_under
        # one under another needs height too: on a short screen (a small laptop's 464 px) the three
        # were squeezed until their words were cut. Wide enough for three across, they go across.
        # Asked from this size alone, never from the layout as it stands: the same size always
        # gives the same arrangement, whatever it was before.
        if stack and self.width() >= self.STACK_UNDER and self._stacked_height() > self.height():
            stack = False
        want = QBoxLayout.Direction.TopToBottom if stack else QBoxLayout.Direction.LeftToRight
        if want != self._grid.direction():
            self._grid.setDirection(want)

    def _stacked_height(self) -> int:
        """The height the title, the line and the three suggestions one under another need at this width."""
        m = self.layout().contentsMargins()
        w = max(1, self.width() - m.left() - m.right())

        def need(part: QWidget) -> int:
            h = part.heightForWidth(w)
            return h if h >= 0 else part.minimumSizeHint().height()
        return need(self.title) + need(self.sub) + 10 + 3 * self.layout().spacing() + sum(need(s) for s in self.suggestions)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt's name
        super().resizeEvent(event)
        self._arrange()

    def set_texts(self, lang: str, game: str | None) -> None:
        self.title.setText(ui(lang, "chat_empty_title", game=game) if game else ui(lang, "chat_empty_title_nogame"))
        self.sub.setText(ui(lang, "chat_empty_sub"))
        for i, s in enumerate(self.suggestions, 1):
            s.title.setText(ui(lang, f"chat_sug_{i}"))
            s.sub.setText(ui(lang, f"chat_sug_{i}_sub"))
            s.fill_text = ui(lang, f"chat_sug_{i}") + ("" if i == 1 else " ")


# ---------------------------------------------------------------------- links
def _day_label(lang: str, ts: float) -> str:
    d = datetime.fromtimestamp(ts).date()
    today = date.today()
    if d == today:
        return ui(lang, "chat_today")
    if (today - d).days == 1:
        return ui(lang, "chat_yesterday")
    return d.strftime("%m/%d/%Y") if lang == "en" else d.strftime("%d/%m/%Y")


class LinkRow(ChatCard):
    """A saved link: the card look, the game after the site."""

    def __init__(self, link: dict, lang: str) -> None:
        super().__init__(link, lang)
        meta = link.get("site") or ""
        if link.get("game"):
            meta = f"{meta} · {link['game']}" if meta else str(link["game"])
        self.site.setText(meta)
        self.link = link


class LinksView(QWidget):
    """Every link Ombri sent, newest first, grouped by day; a search over the
    title and site, and a game filter. Rows fade in one after another."""

    def __init__(self) -> None:
        super().__init__()
        self.lang = "pt"
        self.links: list[dict] = []
        col = QVBoxLayout(self)
        col.setContentsMargins(14, 6, 14, 0)
        col.setSpacing(8)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.search = QLineEdit()
        self.search.setObjectName("chatsearch")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda _t: self.render())
        top.addWidget(self.search, 1)
        self.game = QComboBox()
        self.game.setObjectName("chatcombo")
        self.game.currentIndexChanged.connect(lambda _i: self.render())
        top.addWidget(self.game)
        col.addLayout(top)
        self.status = _label("", size=13, color=TEXT_2)
        self.status.setWordWrap(True)
        col.addWidget(self.status)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.host = QWidget()
        self.list = QVBoxLayout(self.host)
        self.list.setContentsMargins(0, 0, 4, 12)
        self.list.setSpacing(0)
        self.list.addStretch(1)
        self.scroll.setWidget(self.host)
        col.addWidget(self.scroll, 1)

    def set_language(self, lang: str) -> None:
        self.lang = lang
        self.search.setPlaceholderText(ui(lang, "links_search"))
        self._fill_games()
        self.render()

    def set_links(self, links: list[dict]) -> None:
        self.links = list(links)
        self._fill_games()
        self.render()

    def _fill_games(self) -> None:
        current = self.game.currentData()
        games = sorted({str(l.get("game")) for l in self.links if l.get("game")})
        self.game.blockSignals(True)
        self.game.clear()
        self.game.addItem(ui(self.lang, "links_all_games"), None)
        for g in games:
            self.game.addItem(g, g)
        i = self.game.findData(current)
        self.game.setCurrentIndex(max(0, i))
        self.game.blockSignals(False)

    def shown(self) -> list[dict]:
        q = self.search.text().strip().lower()
        g = self.game.currentData()
        out = []
        for link in self.links:
            if g and link.get("game") != g:
                continue
            if q and q not in f"{link.get('title', '')} {link.get('site', '')}".lower():
                continue
            out.append(link)
        return out

    def render(self) -> None:
        while self.list.count() > 1:
            w = self.list.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        rows = self.shown()
        if not self.links:
            self.status.setText(ui(self.lang, "links_empty"))
        elif not rows:
            self.status.setText(ui(self.lang, "links_none_found"))
        else:
            self.status.setText("")
        self.status.setVisible(bool(self.status.text()))
        last_day = None
        n = 0
        for link in rows:
            clean = clean_card(link)
            if clean is None:
                continue
            clean["game"] = link.get("game") or ""
            day = _day_label(self.lang, float(link.get("ts") or 0))
            if day != last_day:
                caps = _label(day.upper(), name="caps")
                caps.setContentsMargins(SHADOW_PAD + 2, 10 if last_day else 2, 0, 2)
                self.list.insertWidget(self.list.count() - 1, caps)
                last_day = day
            row = LinkRow(clean, self.lang)
            self.list.insertWidget(self.list.count() - 1, row)
            if n < 12:  # the first screenful staggers in; the rest just appear
                motion.fade_in(row, delay=n * motion.ROW_STAGGER)
            n += 1

    def rows(self) -> list[LinkRow]:
        return self.host.findChildren(LinkRow)


# ---------------------------------------------------------------------- History
class HistoryRow(QPushButton):
    """One past session: its title, then the game, the time and how many messages."""

    def __init__(self, session: dict, lang: str) -> None:
        super().__init__()
        self.session_id = str(session.get("id") or "")
        self.setObjectName("historyrow")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(56)
        col = QVBoxLayout(self)
        col.setContentsMargins(SHADOW_PAD + 10, 8, 10, 8)
        col.setSpacing(2)
        title = str(session.get("title") or "") or ui(lang, "history_untitled")
        self.title = _label(title, size=14, weight=600)
        col.addWidget(self.title)
        n = int(session.get("count") or 0)
        count = ui(lang, "history_turn") if n == 1 else ui(lang, "history_turns", n=n)
        when = datetime.fromtimestamp(float(session.get("started") or 0)).strftime("%H:%M")
        meta = " · ".join(x for x in (str(session.get("game") or ""), when, count) if x)
        self.meta = _label(meta, size=12, color=TEXT_3)
        col.addWidget(self.meta)
        for lab in (self.title, self.meta):
            lab.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)


class HistoryView(QWidget):
    """The History tab: past sessions, newest first, grouped by day; a click
    opens one, read-only (Ombri's server does not remember it, so nothing
    there pretends to carry on). `fetch_list`, `fetch_session`, `clear`,
    `set_keep` and `keep` are set by ui_process (client/chat_history.py);
    this view writes nothing itself."""

    def __init__(self) -> None:
        super().__init__()
        self.lang = "pt"
        self.fetch_list = lambda: []
        self.fetch_session = lambda sid: None
        self.clear = lambda: 0
        self.set_keep = lambda on: None
        self.keep = lambda: True
        self.open_id = ""
        self._sure = False
        col = QVBoxLayout(self)
        col.setContentsMargins(14, 6, 14, 6)
        col.setSpacing(8)
        self.pages = QStackedWidget()
        col.addWidget(self.pages, 1)

        # the list
        listing = QWidget()
        lc = QVBoxLayout(listing)
        lc.setContentsMargins(0, 0, 0, 0)
        lc.setSpacing(8)
        self.status = _label("", size=13, color=TEXT_2)
        self.status.setWordWrap(True)
        lc.addWidget(self.status)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.host = QWidget()
        self.list = QVBoxLayout(self.host)
        self.list.setContentsMargins(0, 0, 4, 12)
        self.list.setSpacing(2)
        self.list.addStretch(1)
        self.scroll.setWidget(self.host)
        lc.addWidget(self.scroll, 1)
        # One row in a wide window: the line at the left, the two buttons at the right. Where the three do not fit
        # (a narrow window, a longer language), the line goes above the buttons; and the buttons one above the
        # other if they still do not (`_fit_foot`): never a word cut.
        self.foot = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.foot.setSpacing(10)
        self.local = _label("", size=12, color=TEXT_3)
        self.foot.addWidget(self.local, 1)
        self.foot_btns = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.foot_btns.setSpacing(10)
        self.keep_btn = QPushButton()
        self.keep_btn.setObjectName("textlink")
        self.keep_btn.setCheckable(True)
        self.keep_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.keep_btn.clicked.connect(self._keep_clicked)
        self.foot_btns.addWidget(self.keep_btn, 0, Qt.AlignmentFlag.AlignLeft)
        self.clear_btn = QPushButton()
        self.clear_btn.setObjectName("textlink")
        self.clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_btn.clicked.connect(self._clear_clicked)
        self.foot_btns.addWidget(self.clear_btn, 0, Qt.AlignmentFlag.AlignLeft)
        self.foot.addLayout(self.foot_btns)
        self.foot.setAlignment(self.foot_btns, Qt.AlignmentFlag.AlignLeft)
        lc.addLayout(self.foot)
        self.pages.addWidget(listing)

        # one session, read-only
        one = QWidget()
        oc = QVBoxLayout(one)
        oc.setContentsMargins(0, 0, 0, 0)
        oc.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(8)
        self.back_btn = QPushButton()
        self.back_btn.setObjectName("textlink")
        self.back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_btn.clicked.connect(self.show_list)
        head.addWidget(self.back_btn)
        head.addStretch(1)
        oc.addLayout(head)
        self.s_title = _label("", size=16, weight=600)
        self.s_title.setWordWrap(True)
        oc.addWidget(self.s_title)
        self.s_meta = _label("", size=12, color=TEXT_3)
        oc.addWidget(self.s_meta)
        self.s_scroll = QScrollArea()
        self.s_scroll.setWidgetResizable(True)
        self.s_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.s_host = QWidget()
        self.s_list = QVBoxLayout(self.s_host)
        self.s_list.setContentsMargins(SHADOW_PAD, 8, SHADOW_PAD, 12)
        self.s_list.setSpacing(TURN_GAP)
        self.s_list.addStretch(1)
        self.s_scroll.setWidget(self.s_host)
        oc.addWidget(self.s_scroll, 1)
        self.s_note = _label("", size=12, color=TEXT_3)
        self.s_note.setWordWrap(True)
        oc.addWidget(self.s_note)
        self.pages.addWidget(one)

    def set_language(self, lang: str) -> None:
        self.lang = lang
        self.back_btn.setText(ui(lang, "history_back"))
        set_chevron(self.back_btn, "left", 9)
        self.s_note.setText(ui(lang, "history_readonly"))
        self._foot()
        if self.pages.currentIndex() == 0:
            self.render()

    def _foot(self) -> None:
        on = bool(self.keep())
        self.keep_btn.setChecked(on)
        self.keep_btn.setText(("✓ " if on else "") + ui(self.lang, "history_keep"))
        self.local.setText(ui(self.lang, "history_local"))
        self.clear_btn.setText(ui(self.lang, "history_clear_sure" if self._sure else "history_clear"))
        self._fit_foot()

    def _fit_foot(self) -> None:
        """The foot as one row if its words fit the page, else the line above the buttons, else all three stacked.
        Measured with each button's LONGEST words ("✓ " on, "are you sure?"), whatever it says now: the arrangement
        must not change between the two clicks of "clear", or the button leaves the pointer and the second click
        falls on nothing."""
        def widest(button: QPushButton, text: str) -> int:
            letters = button.fontMetrics()
            return button.sizeHint().width() + max(0, letters.horizontalAdvance(text) - letters.horizontalAdvance(button.text()))

        gap, room = self.foot.spacing(), self.pages.width()
        buttons = (widest(self.keep_btn, "✓ " + ui(self.lang, "history_keep")) + gap
                   + widest(self.clear_btn, ui(self.lang, "history_clear_sure")))
        row = self.local.sizeHint().width() + gap + buttons
        across, down = QBoxLayout.Direction.LeftToRight, QBoxLayout.Direction.TopToBottom
        self.foot.setDirection(across if row <= room else down)
        self.foot_btns.setDirection(across if buttons <= room else down)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt's name
        super().resizeEvent(event)
        self._fit_foot()

    def _keep_clicked(self) -> None:
        self.set_keep(self.keep_btn.isChecked())
        self._foot()
        self.render()

    def _clear_clicked(self) -> None:
        """Two clicks: the first asks, the second (within 4 s) deletes."""
        if not self._sure:
            self._sure = True
            self._foot()
            QTimer.singleShot(4000, self, self._unsure)
            return
        self._sure = False
        self.clear()
        self._foot()
        self.render()
        self.status.setText(ui(self.lang, "history_cleared"))
        self.status.show()

    def _unsure(self) -> None:
        if self._sure:
            self._sure = False
            self._foot()

    def show_list(self) -> None:
        self.open_id = ""
        self.pages.setCurrentIndex(0)
        self.render()

    def render(self) -> None:
        while self.list.count() > 1:
            w = self.list.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        sessions = list(self.fetch_list() or [])
        if not sessions:
            self.status.setText(ui(self.lang, "history_empty" if self.keep() else "history_off"))
        elif not self.keep():
            self.status.setText(ui(self.lang, "history_off"))
        else:
            self.status.setText("")
        self.status.setVisible(bool(self.status.text()))
        last_day = None
        for n, sess in enumerate(sessions):
            day = _day_label(self.lang, float(sess.get("started") or 0))
            if day != last_day:
                caps = _label(day.upper(), name="caps")
                caps.setContentsMargins(SHADOW_PAD + 2, 10 if last_day else 2, 0, 2)
                self.list.insertWidget(self.list.count() - 1, caps)
                last_day = day
            row = HistoryRow(sess, self.lang)
            row.clicked.connect(lambda _=False, sid=row.session_id: self.open_session(sid))
            self.list.insertWidget(self.list.count() - 1, row)
            if n < 12:
                motion.fade_in(row, delay=n * motion.ROW_STAGGER)

    def rows(self) -> list[HistoryRow]:
        return self.host.findChildren(HistoryRow)

    def open_session(self, session_id: str) -> bool:
        data = self.fetch_session(session_id)
        if not data:
            self.render()
            return False
        self.open_id = session_id
        while self.s_list.count() > 1:
            w = self.s_list.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        turns = [t for t in data.get("turns") or [] if isinstance(t, dict)]
        title = str(data.get("title") or "") or ui(self.lang, "history_untitled")
        self.s_title.setText(title)
        started = float(data.get("started") or 0)
        self.s_meta.setText(" · ".join(x for x in (str(data.get("game") or ""), _day_label(self.lang, started),
                                                     datetime.fromtimestamp(started).strftime("%H:%M")) if x))
        for t in turns:
            self.s_list.insertWidget(self.s_list.count() - 1, archived_turn(t, self.lang))
        self.pages.setCurrentIndex(1)
        motion.fade_in(self.pages.currentWidget(), ms=motion.SMALL, rise=0)
        QTimer.singleShot(0, self, lambda: self.s_scroll.verticalScrollBar().setValue(0))
        return True


def archived_turn(t: dict, lang: str) -> "ChatTurn":
    """A saved turn, drawn as the chat drew it, with nothing that acts: no
    editar, no outra resposta, no 👍/👎, no skin buttons (the offers they
    made may be stale); link cards still open."""
    turn = ChatTurn(str(t.get("q") or ""), str(t.get("game") or "") or None, lang)
    turn.local = True
    turn.archived = True
    when = datetime.fromtimestamp(float(t.get("ts") or 0)).strftime("%H:%M")
    turn.q_time.setText(when)
    turn.edit_btn.hide()
    for b in (turn.retry_btn, turn.up_btn, turn.down_btn):
        b.hide()
    if t.get("a"):
        turn.answer_text = str(t["a"])
        turn._piece_start = len(turn.answer_text)
        turn.answer.show()
        turn._render_answer()
    turn.finish("answered" if t.get("a") else "cancelled")
    turn.time_label.setText(when)
    for b in (turn.retry_btn, turn.up_btn, turn.down_btn):
        b.hide()
    cards = [c for c in (clean_card(c) for c in t.get("cards") or []) if c]
    if cards:
        turn.set_cards(cards)
    skin = t.get("skin")
    if isinstance(skin, dict) and skin.get("preview"):
        pm = QPixmap()
        try:
            pm.loadFromData(base64.b64decode(skin["preview"]), "PNG")
        except (ValueError, TypeError):
            pm = QPixmap()
        if not pm.isNull():
            turn.set_skin(str(skin.get("name") or "skin"), pm)
            for b in turn.skin_row.findChildren(QPushButton):
                b.hide()
    return turn


# ---------------------------------------------------------------------- the chat
class _RoomForStrip(QObject):
    """Gives the conversation its bottom margin back when the hint strip hides
    (timed out, ticked off, replaced). Owned by the strip, dies with it."""

    def __init__(self, strip, on_close, on_resize=None) -> None:
        super().__init__(strip)
        self.on_close, self.on_resize = on_close, on_resize

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Hide and obj.isHidden():
            self.on_close()
        elif event.type() == QEvent.Type.Resize and self.on_resize is not None and not obj.isHidden():
            self.on_resize(obj)   # the strip grew or shrank (re-wrapped, or a card under another theme): the room follows
        return False


class ChatView(QWidget):
    """The whole chat: tab bar, the conversation (or its empty state) with the
    input box, and the Links tab. ui_process / main_window feed it."""

    send_requested = Signal(str, bool)     # text, remember -> main.py "chat_send"
    video_to_pane = Signal(str, str)       # a video card's "No painel": (url, title) -> the in-game pane
    screen_send_requested = Signal(str)    # quick action 1: the text, with the screen -> main.py
    mic_requested = Signal()               # the mic button -> main.py "chat_mic" (F8)
    game_requested = Signal()              # the game chip -> the game picker
    close_requested = Signal()
    confirm_answered = Signal(bool)        # a typed note's "Sim, guardar" / "Não"
    mods_answered = Signal(str)            # a Minecraft install card: "mods_install:<i>" / "mods_cancel"
    agent_answered = Signal(str)           # an agent task card: "agent:<yes|only_mods|no|cancel|undo>:<task_id>"
    skin_save_requested = Signal()         # a skin card's "Salvar skin"
    skin_add_requested = Signal()          # its "Colocar" (into the launcher's library)
    skin_skip_requested = Signal()         # its "Agora não"
    answer_rated = Signal(str, int)        # a turn's 👍 / 👎: (turn id, rating)
    turn_recorded = Signal(dict)           # a finished turn for the History (ui_process keeps it on this PC)

    def __init__(self) -> None:
        super().__init__()
        from client.video_player import VIDEO_IN_PANE

        # the video cards' "No painel" - only with the in-game player switched on
        ChatCard.pane_handler = self.video_to_pane.emit if VIDEO_IN_PANE else None
        self.setObjectName("chatroot")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.lang = "pt"
        self.keys = {"ask": "F8", "note": "F6"}
        self.game: str | None = None
        self.turns: list[ChatTurn] = []
        self.agent_cards: dict = {}  # task_id -> AgentCard (client/gui/agent_card.py), newest last
        self._follow = True
        self._links_count = 0
        self.coach = hints_mod.Hints()  # the window swaps in its shared one
        # The play report (painting.md §3): drawn here from play_history's local log.
        # Replaceable, so a harness feeds a scratch log and sees what would be written.
        from client import play_history
        self.report_available = play_history.enabled
        self.report_fetch = lambda days: play_history.period_report(days)
        self.report_hide = play_history.hide_game
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        self.tabs = TabBar()
        self.tabs.changed.connect(self._tab_changed)
        self.tabs.close_requested.connect(self.close_requested.emit)
        col.addWidget(self.tabs)
        self.banner = _label("", size=12, color="#14161C")
        self.banner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.banner.setStyleSheet(f"background: {ALERT}; color: #14161C; font-size: 12px; font-weight: 600;")
        self.banner.setMaximumHeight(0)
        self._banner_target, self._banner_slide = 0, 0
        col.addWidget(self.banner)
        self.pages = QStackedWidget()
        col.addWidget(self.pages, 1)

        # Conversa
        talk = QWidget()
        t = QVBoxLayout(talk)
        self._talk_col = t
        themes.bus().changed.connect(self._ask_room)
        self._ask_room()
        t.setSpacing(4)
        self.body = QStackedWidget()
        self.empty = EmptyState()
        # no height floor from the suggestions: the build card takes their room (_card_shown)
        self.empty.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
        self.body.addWidget(self.empty)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.host = _ListHost()
        self.list = QVBoxLayout(self.host)
        self._list_margins = (SHADOW_PAD, 8, SHADOW_PAD, 12)
        self.list.setContentsMargins(*self._list_margins)
        self.list.setSpacing(TURN_GAP)
        self.list.addStretch(1)
        self.scroll.setWidget(self.host)
        bar = self.scroll.verticalScrollBar()
        bar.rangeChanged.connect(self._range_changed)
        bar.valueChanged.connect(self._value_changed)
        self.body.addWidget(self.scroll)
        t.addWidget(self.body, 1)
        self.new_pill = QPushButton(self.scroll)
        self.new_pill.setObjectName("newpill")
        self.new_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_pill.clicked.connect(self._jump_to_new)
        self.new_pill.hide()
        # the build guide's live card (client/gui/build_card.py, owner 2026-12-01): pinned
        # between the conversation and the input while a guide or its list is open
        self.build_card = BuildCard()
        self.build_card.shown.connect(self._card_shown)
        t.addWidget(self.build_card)
        self.input = ChatInput()
        self.input.send_requested.connect(self._send)
        self.input.mic_requested.connect(self.mic_requested.emit)
        self.input.game_requested.connect(self.game_requested.emit)
        self.empty.fill_requested.connect(self.input.fill)
        t.addWidget(self.input)
        self.pages.addWidget(talk)
        self.quick = QuickMenu(self, self.input.plus)
        self.quick.available = self._quick_available
        self.quick.picked.connect(self._quick_picked)

        # Links
        self.links = LinksView()
        self.pages.addWidget(self.links)
        # Histórico (owner, 2026-12-03)
        self.history = HistoryView()
        self.pages.addWidget(self.history)
        self.set_language("pt", self.keys)

    # ---------------------------------------------------------------- texts
    def set_language(self, lang: str, keys: dict) -> None:
        self.lang = lang
        self.keys = dict(keys)
        self.input.set_language(lang, self.keys)
        self.quick.set_language(lang)
        self.build_card.set_language(lang, self.keys)
        self.links.set_language(lang)
        self.history.set_language(lang)
        self.empty.set_texts(lang, self.game)
        self.new_pill.setText(f"{ui(lang, 'chat_new_answer')}  ↓")
        self.new_pill.adjustSize()
        self._tab_texts()

    def _tab_texts(self) -> None:
        links = ui(self.lang, "chat_tab_links")
        if self._links_count:
            links = f"{links}  {self._links_count}"
        self.tabs.set_texts(ui(self.lang, "chat_tab_talk"), links, ui(self.lang, "chat_close"),
                            ui(self.lang, "chat_tab_history"))

    def set_game(self, game: str | None) -> None:
        self.game = game
        self.input.set_game(game)
        self.empty.set_texts(self.lang, game)

    def set_connection(self, conn: str) -> None:
        """Offline: a slim coral banner slides down under the tabs; back online, it slides away."""
        show = conn == "offline"
        self.banner.setText(ui(self.lang, "chat_offline"))
        target = 24 if show else 0
        if target == self._banner_target:
            return
        # the connection can come back while the banner is still sliding down: only the latest
        # slide moves it (the older one runs out unheard), or the banner would stay up while online
        self._banner_target = target
        self._banner_slide += 1
        slide = self._banner_slide

        def move(v) -> None:
            if slide == self._banner_slide:
                self.banner.setMaximumHeight(int(round(v)))
        motion.tween(self, float(self.banner.maximumHeight()), float(target), motion.SMALL, move)

    # ---------------------------------------------------------------- tabs
    def _tab_changed(self, index: int) -> None:
        if index == 2 and self.pages.currentIndex() != 2:
            self.history.show_list()  # fresh each time it opens
        self.pages.setCurrentIndex(index)
        motion.fade_in(self.pages.currentWidget(), ms=motion.SMALL, rise=0)

    def set_framed(self, on: bool) -> None:
        """Inside the 0.3.0 frame (client/gui/shell.py) the sidebar names the chat's pages and
        the window has its own buttons, so the tab bar and its "‹" go: they would say the same
        thing twice, and the "‹" closes a side chat that no longer exists. The frame's rows call
        `show_page`. Off (today's window): nothing changes."""
        self.tabs.setVisible(not on)
        self.empty.set_stack_under(EmptyState.STACK_UNDER_FRAMED if on else EmptyState.STACK_UNDER)

    def show_page(self, index: int) -> None:
        """Conversa (0), Links (1) or Histórico (2), as a click on its tab would: History is read
        again each time it opens."""
        self.tabs.select(index, emit=False)
        self._tab_changed(index)

    # ---------------------------------------------------------------- links
    def set_links(self, links: list[dict]) -> None:
        grew = len(links) > self._links_count and self._links_count > 0
        self._links_count = len(links)
        self.links.set_links(links)
        self._tab_texts()
        if grew:
            self.tabs.bump()

    # ---------------------------------------------------------------- turns
    def _card_shown(self, on: bool) -> None:
        """The build card takes the room the suggestions had: the conversation
        (it shrinks and scrolls) shows while it is up; the suggestions come
        back when it closes on an empty chat."""
        if on:
            self._show_list()
        elif not self.turns:
            self.body.setCurrentWidget(self.empty)

    def _show_list(self) -> None:
        if self.body.currentWidget() is not self.scroll:
            self.body.setCurrentWidget(self.scroll)
            motion.fade_in(self.scroll, rise=0)

    def _add_turn(self, question: str, game: str | None, typed: bool) -> ChatTurn:
        self.quick.set_open(False)
        turn = ChatTurn(question, game, self.lang, typed=typed)
        turn.confirm.connect(self.confirm_answered.emit)
        turn.mods_answered.connect(self.mods_answered.emit)
        turn.skin_save_requested.connect(self.skin_save_requested.emit)
        turn.skin_add_requested.connect(self.skin_add_requested.emit)
        turn.skin_skip_requested.connect(self.skin_skip_requested.emit)
        turn.rated.connect(self.answer_rated.emit)
        turn.retry_requested.connect(self._retry)
        turn.edit_requested.connect(self.input.fill)
        self.turns.append(turn)
        self.list.addWidget(turn)
        while len(self.turns) > MAX_TURNS:
            old = self.turns.pop(0)
            self.list.removeWidget(old)
            old.setParent(None)
            old.deleteLater()
        self._show_list()
        motion.fade_in(turn)
        self.host.target = None  # the answer has no box now; the glow goes to its newest card
        self._follow = True
        QTimer.singleShot(0, self._scroll_to_bottom)
        return turn

    def _pending(self) -> ChatTurn | None:
        """The newest turn if it's still waiting for its question (F8) or
        for the server's echo of a typed one."""
        if self.turns and not self.turns[-1].finished and not self.turns[-1].answer_text:
            return self.turns[-1]
        return None

    def _send(self, text: str, remember: bool, screen: bool = False) -> None:
        if not remember and not screen and asks_for_report(text):
            self.show_report(text)  # drawn here from the local log; nothing goes to the server
            return
        turn = self._add_turn(text, self.game, typed=True)
        turn.set_stage("pensando")
        if screen:
            self.screen_send_requested.emit(text)
            return
        self.send_requested.emit(text, remember)
        if not remember:  # a typed question goes without the screen (the key and the mic send it); a note needs none
            self._teach("typed_no_screen")

    def _retry(self, question: str) -> None:
        """"Outra resposta": the same question asked again, as a typed one."""
        if question and not self._mid_turn():
            self._send(question, False)

    # ---------------------------------------------------------------- the quick menu (painting.md §2)
    def _quick_available(self, key: str) -> bool:
        if key == "quick_build":
            from client.gui.pixel_sky import is_minecraft
            return is_minecraft(self.game)
        if key == "quick_report":
            try:
                return bool(self.report_available())
            except Exception:  # noqa: BLE001 - unreadable settings: no pill
                return False
        return True

    def _quick_picked(self, key: str) -> None:
        if key == "quick_screen":
            self._send(ui(self.lang, "quick_screen"), False, screen=True)
        elif key == "quick_build":
            self.input.fill(ui(self.lang, "quick_build_fill"))
        elif key == "quick_note":
            self.input.remember_chip.setChecked(True)
            self.input.edit.setFocus()
        elif key == "quick_report":
            self.show_report(ui(self.lang, "quick_report"))

    # ---------------------------------------------------------------- the play report (painting.md §3)
    def show_report(self, question: str) -> ChatTurn:
        """A local turn: the question, then the report card drawn from this
        PC's log - or, with the play history off, the honest line saying so
        and where to turn it on. Nothing is sent to main.py or the server."""
        from client.gui.play_report import PlayReport
        turn = self._add_turn(question, self.game, typed=True)
        turn.local = True
        try:
            on = bool(self.report_available())
        except Exception:  # noqa: BLE001
            on = False
        if on:
            turn.append_answer(ui(self.lang, "report_intro"))
            card = PlayReport(self.lang, self.report_fetch, self.report_hide)
            turn.set_extra(card)
            turn.append_note(ui(self.lang, "report_note"))
        else:
            turn.append_answer(ui(self.lang, "report_off"))
        turn.finish("")
        self._after_growth()
        return turn

    def add_question(self, text: str, game: str | None = None, turn_id: str = "") -> ChatTurn | None:
        """The turn's question from the server (turn_meta). It fills a pending
        row (F8 in progress, or the typed echo) instead of adding a second one."""
        text = " ".join(str(text or "").split())
        if not text:
            return None
        pending = self._pending()
        if pending is not None and (not pending.question_text or pending.question_text == text):
            pending.set_question(text)
            pending.set_stage("pensando")
            pending.turn_id = turn_id or pending.turn_id
            return pending
        turn = self._add_turn(text, game or None, typed=False)
        if turn is not None:
            turn.turn_id = turn_id
        return turn

    def set_state(self, state: str) -> None:
        """The client's own state (the orb's): a press of F8 opens a pending
        row ("Ouvindo…"); pensando / pesquisando move the thinking row on;
        back to idle closes a turn that got nothing."""
        pending = self._pending()
        if state == "ouvindo":
            if pending is None and not self._mid_turn():
                self._add_turn("", self.game, typed=False)
            self.input.mic.set_listening(True)
            return
        self.input.mic.set_listening(False)
        if state in ("pensando", "pesquisando") and pending is not None:
            pending.set_stage(state)
        elif state in ("idle", "pausado") and self.turns:
            last = self.turns[-1]
            if not last.finished and not last.typed:  # a typed turn ends with turn_done (chat_done)
                if not last.question_text and not last.answer_text:
                    self._drop(last)  # F8 with nothing said: the row goes away
                else:
                    last.finish("" if last.answer_text else "cancelled")

    def _mid_turn(self) -> bool:
        return bool(self.turns) and not self.turns[-1].finished and bool(self.turns[-1].answer_text)

    def set_stage(self, stage: str) -> None:
        """Extra stages the client knows (the screenshot was taken: "screen"),
        and the server's work kinds ("skin_draw"), after the first words."""
        if stage in WORK_KINDS:
            if self.turns and not self.turns[-1].finished:
                self.turns[-1].set_work(stage)
                self._after_growth()
            return
        pending = self._pending()
        if pending is not None:
            pending.set_stage(stage)

    def set_voice_level(self, level: float) -> None:
        if self.input.mic.listening:
            self.input.mic.set_level(level)

    def turn_failed(self) -> None:
        if self.turns and not self.turns[-1].finished:
            self.turns[-1].finish("failed")

    def turn_done(self, outcome: str) -> None:
        """main.py says the turn ended. A note's outcome folds its buttons."""
        if not self.turns:
            return
        last = self.turns[-1]
        note = outcome in ("note_saved", "note_discarded", "note_empty")
        if note and last.note_row.layout() is not None:
            last.show_note_result(outcome == "note_saved")
        # a spoken question is closed as "Cancelado" on idle, a moment before main.py says a repair took it over
        if not last.finished or (outcome == "agent" and not last.answer_text):
            last.finish("note" if note and last.note_row.layout() is not None else outcome)
            self._record(last)
        if outcome == "note_saved":
            self._teach("note_recall")
        elif outcome == "answered" and last.answer_text:  # spoken (a typed turn ends answered_no_audio)
            self._teach("chat_repeat")

    def _record(self, turn: "ChatTurn") -> None:
        """A finished turn for the History (not the play report, drawn on this PC)."""
        if turn.local:
            return
        rec = {"q": turn.question_text, "a": turn.answer_text, "ts": time.time(),
               "game": turn.game or self.game or "", "cards": list(turn.cards)}
        if getattr(turn, "skin_record", None):
            rec["skin"] = turn.skin_record
        turn.recorded = True
        self.turn_recorded.emit(rec)

    def ask_mods(self, op: str, items: list[dict]) -> None:
        """A Minecraft install plan (or 2-3 choices) under the newest answer."""
        turn = self._current()
        turn.set_mods(op, [i for i in items if isinstance(i, dict)])
        self._after_growth()

    def mods_state(self, state: str, text: str = "") -> None:
        """The newest install card's next state (the turn that showed it may
        no longer be the newest one: the player asked something meanwhile)."""
        for turn in reversed(self.turns):
            if turn.mods_row.isVisible() or turn.mods_row.layout() is not None:
                turn.set_mods_state(state, text)
                self._after_growth()
                return

    def agent_card(self, snap: dict) -> None:
        """A level-3 agent task's card (client/agent_session.py sends the whole state each time): drawn under
        the newest answer the first time, then redrawn where it is - the player may have asked something
        meanwhile. The in-game pane is never opened from here (D5: only a step with pictures, via `visual`)."""
        from client.gui.agent_card import AgentCard
        tid = str(snap.get("task_id") or "")
        card = self.agent_cards.get(tid)
        if card is None:
            card = AgentCard(self.lang)
            card.answered.connect(self.agent_answered.emit)
            turn = self._current()
            turn.agent_row.addWidget(card)
            turn.answer_card.show()  # agent_row is inside it: hidden until an answer, or after a typed note
            self.agent_cards[tid] = card
            while len(self.agent_cards) > 4:  # only the last few tasks keep a live card object
                self.agent_cards.pop(next(iter(self.agent_cards)))
        card.set_snapshot(snap)
        self._after_growth()

    def show_skin(self, name: str, preview_b64: str) -> None:
        """A skin Ombri drew, under the newest answer (each change is a new card)."""
        pm = QPixmap()
        try:
            pm.loadFromData(base64.b64decode(preview_b64 or ""), "PNG")
        except (ValueError, TypeError):
            pass
        turn = self._current()
        turn.set_skin(name, pm)
        turn.skin_record = {"name": name, "preview": preview_b64}
        if getattr(turn, "recorded", False):  # the skin came after the turn was kept: its own entry
            self.turn_recorded.emit({"q": "", "a": "", "ts": time.time(), "game": turn.game or self.game or "",
                                     "skin": turn.skin_record})
        self._after_growth()

    def skin_state(self, state: str, text: str, path: str = "", buttons: list[str] | None = None) -> None:
        for turn in reversed(self.turns):
            if turn.skin_row.layout() is not None:
                turn.set_skin_state(state, text, path, buttons)
                self._after_growth()
                return

    def ask_confirm(self, note: str) -> None:
        turn = self._current()
        turn.set_confirm(" ".join(str(note or "").split()))
        self._after_growth()

    def _drop(self, turn: ChatTurn) -> None:
        if turn in self.turns:
            self.turns.remove(turn)
        self.list.removeWidget(turn)
        turn.setParent(None)
        turn.deleteLater()
        self._glow_on_newest_card()
        if not self.turns:
            self.body.setCurrentWidget(self.empty)

    def _current(self) -> ChatTurn:
        if not self.turns:
            return self._add_turn("", None, typed=False)
        return self.turns[-1]

    def append_answer(self, piece: str) -> None:
        piece = str(piece or "")
        if not piece:
            return
        self._current().append_answer(piece)
        self._after_growth()

    def set_cards(self, cards: list) -> None:
        clean = [c for c in (clean_card(raw) for raw in (cards or [])) if c is not None]
        if not clean:
            return
        self._current().set_cards(clean)
        self._glow_on_newest_card()
        self._after_growth()
        self._teach("chat_links")

    def _teach(self, hint_id: str, **keys) -> bool:
        """A hint along the bottom of the conversation - only while the
        player can see it (the view shown, the Conversa tab in front). The
        last row is not covered: the list gets the strip's height at its
        bottom while the strip is up (2026-11-26, with `ask_again` over the
        "Ouvindo…" row), and follows to the bottom."""
        # closed, the chat is clipped to nothing beside the home column, not hidden: ask for the region
        if self.visibleRegion().isEmpty() or self.pages.currentIndex() != 0 or self.body.currentWidget() is not self.scroll:
            return False
        if getattr(self, "covered", False):   # the settings sheet is over the conversation (main_window._refresh)
            return False
        if not self.coach.show(hint_id, self.body, self.lang, backing=themes.page_bg(), **{"ask": self.keys.get("ask", ""), **keys}):
            return False
        strip = self.coach.strip(hint_id)
        if strip is not None:
            QTimer.singleShot(0, lambda: self._make_room(strip))  # after the strip's own first placement
        return True

    def _make_room(self, strip) -> None:
        try:
            if strip.isHidden() or strip.leaving:
                return
            self._room_for(strip)
            strip.installEventFilter(_RoomForStrip(strip, self._room_back, self._room_for))
            self._after_growth()
        except RuntimeError:  # the strip already gone
            pass

    def _room_for(self, strip) -> None:
        left, top, right, bottom = self._list_margins
        self.list.setContentsMargins(left, top, right, bottom + strip.height() + hints_mod.MARGIN)

    def _room_back(self) -> None:
        self.list.setContentsMargins(*self._list_margins)

    def add_visual(self, item: dict, image: QImage | None) -> dict:
        """A picture the in-game pane showed (client/gui/game_pane.py): a card
        with its thumbnail and source under the newest answer - the pane is a
        view of the conversation, never a second one. Returns the card."""
        card = visual_card(item)
        self._current().add_card(card, image)
        self._glow_on_newest_card()
        self._after_growth()
        return card

    def set_recipe(self, card: dict) -> None:
        """The brewing strip (a `recipe` card, already cleaned by the window)
        under the newest answer."""
        if not isinstance(card, dict) or not card.get("steps"):
            return
        self._current().set_recipe(card)
        self._after_growth()

    def refresh_recipe_icons(self) -> None:
        for turn in self.turns:
            strip = turn.recipe_widget() if turn.recipe is not None else None
            if strip is not None:
                strip.refresh_icons()

    def _glow_on_newest_card(self) -> None:
        """The panel lift and glow stay (rule zero): with no answer box, the slow
        magenta glow sits behind the newest answer's newest card."""
        cards = self.turns[-1].card_widgets() if self.turns else []
        self.host.target = cards[-1] if cards else None

    def _after_growth(self) -> None:
        if self._follow:
            QTimer.singleShot(0, self._scroll_to_bottom)
        elif self.isVisible():
            self._show_pill()

    # ---------------------------------------------------------------- scrolling
    def _scroll_to_bottom(self, animate: bool = False) -> None:
        bar = self.scroll.verticalScrollBar()
        if animate and motion.enabled():
            motion.tween(self, float(bar.value()), float(bar.maximum()), motion.LAYOUT,
                         lambda v: bar.setValue(int(round(v))))
        else:
            bar.setValue(bar.maximum())

    def _ask_room(self) -> None:
        """Over a theme's background the question box sits a little higher: room for the halo under it (backdrop.py)."""
        from client.gui.backdrop import ASK_LIFT
        self._talk_col.setContentsMargins(SIDE - SHADOW_PAD, 0, SIDE - SHADOW_PAD, 8 + (ASK_LIFT if card_shadow() else 0))

    def _range_changed(self, _lo: int, hi: int) -> None:
        if self._follow:
            self.scroll.verticalScrollBar().setValue(hi)

    def _value_changed(self, value: int) -> None:
        bar = self.scroll.verticalScrollBar()
        self._follow = value >= bar.maximum() - 4
        if self._follow and self.new_pill.isVisible():
            self.new_pill.hide()

    def _show_pill(self) -> None:
        if self.new_pill.isVisible():
            return
        self.new_pill.adjustSize()
        x = (self.scroll.width() - self.new_pill.width()) // 2
        end_y = self.scroll.height() - self.new_pill.height() - 12
        self.new_pill.move(x, end_y + 20)
        self.new_pill.show()
        self.new_pill.raise_()
        motion.tween(self, float(end_y + 20), float(end_y), motion.SMALL,
                     lambda v: self.new_pill.move(x, int(round(v))))

    def _jump_to_new(self) -> None:
        self.new_pill.hide()
        self._follow = True
        self._scroll_to_bottom(animate=True)
