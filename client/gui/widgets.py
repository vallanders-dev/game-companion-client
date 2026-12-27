"""client/gui/widgets.py — what the main window's views share: the palette,
the window's style sheet, the `_label()` / `_card()` helpers and the small
stroke icons. Split out of main_window.py on 2026-11-21 so the Chat view
(client/gui/chat_view.py) and the settings panel (client/gui/settings_panel.py)
use the same look without importing the window that contains them."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QFrame, QLabel

from client.gui.plain import PlainLabel
from client.gui import anim_icons, tokens
from client.gui.fonts import BODY_FAMILY, CHAT_PX, HEADING_FAMILY
# The palette, spacing and radii live in client/gui/tokens.py since 2026-12-23 (one source);
# they are still exported from here, where every view has always taken them.
from client.gui.tokens import (  # noqa: F401
    BAR, BG, CARD, CHAT_BG, CHIP_TEXT, CONTROL, CREAM, GRAD, HAIRLINE, HAIRLINE_HI, KEEP_BLUE, MAGENTA, MARK_DISC,
    PANEL, R_LG, R_MD, R_PILL, R_SM, RUN_PILL, S1, S2, S3, S4, S5, S6, TEXT, TEXT_2, TEXT_3,
)

RADIUS = 12

ALERT = tokens.ALERT   # failed, an error: never the theme's. The theme's colour is tokens.ACCENT, read when used
OK_GREEN = tokens.BLUE      # connected: the palette's blue (2026-11-19, was green)
WARN_AMBER = tokens.CORAL   # offline: coral (was amber)


def mix(a: str, b: str, k: float):
    """The colour `k` of the way from hex `a` to hex `b` (a QColor)."""
    from PySide6.QtGui import QColor as _Q
    ca, cb = _Q(a), _Q(b)
    k = max(0.0, min(1.0, k))
    return _Q(round(ca.red() + (cb.red() - ca.red()) * k), round(ca.green() + (cb.green() - ca.green()) * k),
              round(ca.blue() + (cb.blue() - ca.blue()) * k))

QSS = f"""
QLabel {{ color: {TEXT}; font-family: "{BODY_FAMILY}"; background: transparent; }}
QPushButton {{ font-family: "{BODY_FAMILY}"; }}
QFrame#card {{ background: {CARD}; border-radius: 10px; }}
QLabel#caps {{ color: {TEXT_3}; font-size: 11px; font-weight: 700; }}
QLabel#sub {{ color: {TEXT_2}; font-size: 13px; }}
QPushButton#winbtn {{ background: transparent; border: none; border-radius: 6px; }}
QPushButton#winbtn:hover {{ background: #1F232B; }}
QPushButton#btn {{ background: {CONTROL}; color: {TEXT}; border: none; border-radius: 8px;
                   font-family: "{BODY_FAMILY}"; font-size: 14px; font-weight: 600; padding: 0 16px; }}
QPushButton#btn:hover {{ background: #2E3340; }}
QPushButton#small {{ background: {CONTROL}; color: {TEXT}; border: none; border-radius: 6px;
                     font-family: "{BODY_FAMILY}"; font-size: 13px; font-weight: 600; padding: 0 12px; }}
QPushButton#small:hover {{ background: #2E3340; }}
QPushButton#danger {{ background: #3A1F19; color: #FF8A6E; border: none; border-radius: 6px;
                      font-family: "{BODY_FAMILY}"; font-size: 13px; font-weight: 600; padding: 0 12px; }}
QPushButton#danger:hover {{ background: #4A261E; }}
QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 6px; margin: 0; }}
QScrollBar::handle:vertical {{ background: rgba(255,255,255,0.10); border-radius: 3px; min-height: 24px; }}
QScrollBar::handle:vertical:hover {{ background: rgba(255,255,255,0.22); }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QWidget#nav {{ background: {BAR}; }}
QPushButton#navbtn {{ background: transparent; color: {TEXT_2}; border: none; border-radius: 8px;
                      font-family: "{BODY_FAMILY}"; font-size: 13px; font-weight: 600; padding: 0 10px; }}
QPushButton#navbtn:hover {{ color: {TEXT}; background: #15181F; }}
QPushButton#navbtn:checked {{ background: {CARD}; color: {TEXT}; }}
QPushButton#primary {{ background: {tokens.CORAL}; color: #14161C; border: none; border-radius: 8px;
                       font-family: "{BODY_FAMILY}"; font-size: 14px; font-weight: 700; padding: 0 18px; }}
QPushButton#primary:hover {{ background: #FF8062; }}
QPushButton#primary:disabled {{ background: {CONTROL}; color: {TEXT_3}; }}
QLineEdit, QComboBox {{ background: {CONTROL}; color: {TEXT}; border: 1px solid #343946; border-radius: 8px;
                        padding: 7px 10px; font-family: "{BODY_FAMILY}"; font-size: 14px;
                        selection-background-color: {tokens.CORAL}; }}
QLineEdit:focus, QComboBox:focus {{ border: 1px solid {tokens.CORAL}; }}
QComboBox::drop-down {{ border: none; width: 24px; }}
QComboBox QAbstractItemView {{ background: {CARD}; color: {TEXT}; border: 1px solid #343946;
                               selection-background-color: {tokens.CORAL}; selection-color: #14161C; outline: 0; }}
QCheckBox {{ color: {TEXT}; spacing: 10px; font-family: "{BODY_FAMILY}"; font-size: 14px; }}
QCheckBox:disabled {{ color: {TEXT_3}; }}
QCheckBox::indicator {{ width: 18px; height: 18px; border-radius: 5px; border: 1px solid #3A3F4B; background: {CONTROL}; }}
QCheckBox::indicator:checked {{ background: {tokens.CORAL}; border: 1px solid {tokens.CORAL}; }}
QSlider::groove:horizontal {{ height: 4px; background: {CONTROL}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {tokens.CORAL}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {TEXT}; width: 14px; margin: -6px 0; border-radius: 7px; }}
QSlider::sub-page:horizontal:disabled {{ background: #3A3F4B; }}
QSlider::handle:horizontal:disabled {{ background: #4A4F5B; }}
QFrame#bubble {{ background: {CONTROL}; border-radius: 12px; }}
QFrame#chatcard {{ background: #20242D; border-radius: 10px; border: 1px solid #2A2E38; }}
QFrame#chatcard:hover {{ background: #262B35; border: 1px solid #3A3F4B; }}
QFrame#thumb {{ background: #14161C; border-radius: 8px; }}
QWidget#chatroot {{ background: #0E0F13; border-bottom-right-radius: {RADIUS}px; }}
QPushButton#tabbtn {{ background: transparent; color: {TEXT_3}; border: none; border-radius: 15px;
                      font-family: "{BODY_FAMILY}"; font-size: 13px; font-weight: 600; padding: 0 14px; }}
QPushButton#tabbtn:hover {{ color: {TEXT_2}; }}
QPushButton#tabbtn[on="true"] {{ color: {TEXT}; }}
QPushButton#iconbtn {{ background: transparent; border: none; border-radius: 6px; }}
QPushButton#iconbtn:hover {{ background: #1F232B; }}
QPushButton#chatchip {{ background: #16181E; color: {CHIP_TEXT}; border: 1px solid rgba(255,255,255,0.08);
                        border-radius: 14px; font-family: "{BODY_FAMILY}"; font-size: 12px; padding: 0 11px; }}
QPushButton#chatchip:hover {{ background: #1F232B; border: 1px solid rgba(255,255,255,0.14); }}
QPushButton#chatchip:checked {{ background: {OK_GREEN}; color: #14161C; border: 1px solid {OK_GREEN}; }}
QPlainTextEdit#chatedit {{ background: transparent; color: {TEXT}; border: none; font-family: "{BODY_FAMILY}";
                           font-size: {CHAT_PX}px; selection-background-color: {tokens.CORAL}; }}
QLineEdit#chatsearch, QComboBox#chatcombo {{ background: #16181E; border: 1px solid rgba(255,255,255,0.08);
                                             font-size: 13px; padding: 6px 10px; }}
QLineEdit#chatsearch:focus, QComboBox#chatcombo:focus {{ border: 1px solid rgba(255,107,74,0.55); }}
QPushButton#run {{ background: {RUN_PILL}; color: #14161C; border: none; border-radius: 14px;
                   font-family: "{BODY_FAMILY}"; font-size: 12px; font-weight: 700; padding: 0 13px; }}
QPushButton#run:hover {{ background: #FFFFFF; }}
QPushButton#run:disabled {{ background: {CONTROL}; color: {TEXT_3}; }}
QPushButton#textlink {{ background: transparent; color: {TEXT_2}; border: none; font-family: "{BODY_FAMILY}";
                        font-size: 12px; padding: 2px 4px; }}
QPushButton#textlink:hover {{ color: {TEXT}; }}
QPushButton#historyrow {{ background: transparent; border: none; border-radius: 12px; text-align: left; }}
QPushButton#historyrow:hover {{ background: {CARD}; }}
QPushButton#newpill {{ background: {CONTROL}; color: {TEXT}; border: 1px solid rgba(255,255,255,0.10);
                       border-radius: 14px; font-family: "{BODY_FAMILY}"; font-size: 12px; font-weight: 600;
                       padding: 6px 14px; }}
QPushButton#newpill:hover {{ background: #343946; }}
"""


def _label(text: str = "", name: str | None = None, size: int | None = None, weight: int | None = None,
           color: str | None = None, heading: bool = False, rich: bool = False) -> QLabel:
    """`rich`: the text is markup, and whatever came from outside in it is already escaped."""
    lab = PlainLabel(text)
    if rich:
        lab.setTextFormat(Qt.TextFormat.RichText)
    if name:
        lab.setObjectName(name)
    style = []
    if heading:
        style.append(f'font-family: "{HEADING_FAMILY}"')
    if size:
        style.append(f"font-size: {size}px")
    if weight:
        style.append(f"font-weight: {weight}")
    if color:
        style.append(f"color: {color}")
    if style:
        lab.setStyleSheet("; ".join(style) + ";")
    if name == "caps":
        f = lab.font()
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.9)
        lab.setFont(f)
    return lab


def _card() -> QFrame:
    frame = QFrame()
    frame.setObjectName("card")
    return frame


def initial_icon(name: str, size: int = 20) -> QIcon:
    """Who is signed in, as the reference apps show it: the name's first letter on a quiet disc."""
    letter = next((c for c in name if c.isalnum()), "?").upper()
    pm = QPixmap(size * 2, size * 2)
    pm.setDevicePixelRatio(2)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(CONTROL))
    p.drawEllipse(QRectF(0, 0, size, size))
    font = QFont(BODY_FAMILY)
    font.setPixelSize(11)
    font.setWeight(QFont.Weight.DemiBold)
    p.setFont(font)
    p.setPen(QColor(TEXT))
    p.drawText(QRectF(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, letter)
    p.end()
    return QIcon(pm)


def line_icon(kind: str, color: str = TEXT, size: int = 16, frame: float = 0.0) -> QIcon:
    """Small stroke icons (title bar, tips, tray menu). Kinds with a
    useanimations animation (client/gui/anim_icons.py) are that icon at
    `frame` (0 = at rest); the rest are the mockup's inline SVGs, redrawn
    with QPainter on a 16-unit grid."""
    animated = anim_icons.render(kind, color, size, frame)
    if animated is not None:
        return QIcon(animated)
    pm = QPixmap(size * 2, size * 2)
    pm.setDevicePixelRatio(2)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size / 16, size / 16)
    pen = QPen(QColor(color), 1.4)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    if kind == "minus":
        p.drawLine(QPointF(3, 8), QPointF(13, 8))
    elif kind == "close":
        p.drawLine(QPointF(4, 4), QPointF(12, 12))
        p.drawLine(QPointF(12, 4), QPointF(4, 12))
    elif kind == "window":
        p.drawRoundedRect(QRectF(2, 3, 12, 10), 1.5, 1.5)
        p.drawLine(QPointF(2, 6), QPointF(14, 6))
    elif kind == "pause":
        p.drawLine(QPointF(5.5, 3), QPointF(5.5, 13))
        p.drawLine(QPointF(10.5, 3), QPointF(10.5, 13))
    elif kind == "play":
        path = QPainterPath(QPointF(5, 3))
        path.lineTo(13, 8)
        path.lineTo(5, 13)
        path.closeSubpath()
        p.drawPath(path)
    elif kind == "gear":
        p.drawEllipse(QPointF(8, 8), 2.2, 2.2)
        for a, b in (((8, 1.8), (8, 3.8)), ((8, 12.2), (8, 14.2)), ((1.8, 8), (3.8, 8)), ((12.2, 8), (14.2, 8)),
                     ((3.6, 3.6), (5, 5)), ((11, 11), (12.4, 12.4)), ((3.6, 12.4), (5, 11)), ((11, 5), (12.4, 3.6))):
            p.drawLine(QPointF(*a), QPointF(*b))
    elif kind == "power":
        p.drawLine(QPointF(8, 2), QPointF(8, 8))
        p.drawArc(QRectF(3, 3.4, 10, 10), 125 * 16, 290 * 16)
    elif kind == "screen":
        p.drawRoundedRect(QRectF(2, 3.2, 12, 8.8), 1.2, 1.2)
        p.drawLine(QPointF(5.6, 14), QPointF(10.4, 14))
    elif kind == "user":   # a head and shoulders: the account
        p.drawEllipse(QPointF(8, 5.6), 2.6, 2.6)
        p.drawArc(QRectF(3, 9.6, 10, 9), 0, 180 * 16)
    elif kind == "shield":
        path = QPainterPath(QPointF(8, 2))
        path.lineTo(12.8, 4)
        path.lineTo(12.8, 7.6)
        path.cubicTo(12.8, 10.8, 10.7, 13, 8, 14)
        path.cubicTo(5.3, 13, 3.2, 10.8, 3.2, 7.6)
        path.lineTo(3.2, 4)
        path.closeSubpath()
        p.drawPath(path)
    elif kind == "mic":
        p.drawRoundedRect(QRectF(5.6, 2, 4.8, 8), 2.4, 2.4)
        p.drawArc(QRectF(3.6, 4, 8.8, 8.8), 180 * 16, 180 * 16)
        p.drawLine(QPointF(8, 12.4), QPointF(8, 14.4))
    elif kind == "note":  # a sheet with three lines ("Minhas notas")
        p.drawRoundedRect(QRectF(3, 2, 10, 12), 1.5, 1.5)
        for y in (5.5, 8, 10.5):
            p.drawLine(QPointF(5.5, y), QPointF(10.5 if y != 10.5 else 8.5, y))
    elif kind == "chat":  # a speech bubble (the Chat view)
        path = QPainterPath(QPointF(2.5, 3.5))
        path.lineTo(13.5, 3.5)
        path.lineTo(13.5, 10.5)
        path.lineTo(7, 10.5)
        path.lineTo(4, 13.2)
        path.lineTo(4, 10.5)
        path.lineTo(2.5, 10.5)
        path.closeSubpath()
        p.drawPath(path)
    elif kind == "history":  # a clock (the chat's History tab)
        p.drawEllipse(QRectF(2.5, 2.5, 11, 11))
        p.drawLine(QPointF(8, 8), QPointF(8, 5))
        p.drawLine(QPointF(8, 8), QPointF(10.4, 9.4))
    elif kind == "link":  # an arrow leaving a box (a card that opens in the browser)
        p.drawLine(QPointF(7, 3), QPointF(3, 3))
        p.drawLine(QPointF(3, 3), QPointF(3, 13))
        p.drawLine(QPointF(3, 13), QPointF(13, 13))
        p.drawLine(QPointF(13, 13), QPointF(13, 9))
        p.drawLine(QPointF(8, 8), QPointF(13.5, 2.5))
        p.drawLine(QPointF(9.5, 2.5), QPointF(13.5, 2.5))
        p.drawLine(QPointF(13.5, 2.5), QPointF(13.5, 6.5))
    elif kind == "image":  # a picture: a frame, a sun, a hill
        p.drawRoundedRect(QRectF(2, 3, 12, 10), 1.5, 1.5)
        p.drawEllipse(QPointF(5.5, 6.5), 1.2, 1.2)
        path = QPainterPath(QPointF(2.5, 12))
        path.lineTo(6.5, 8.5)
        path.lineTo(9, 10.5)
        path.lineTo(11, 8.5)
        path.lineTo(13.5, 11.5)
        p.drawPath(path)
    elif kind == "copy":  # two sheets (the chat's "Copiar")
        p.drawRoundedRect(QRectF(5.5, 5.5, 8, 8.5), 1.5, 1.5)
        p.drawLine(QPointF(10.5, 3.5), QPointF(10.5, 3))
        path = QPainterPath(QPointF(10.5, 3.2))
        path.lineTo(10.5, 2.5)
        path.lineTo(3, 2.5)
        path.lineTo(3, 11)
        path.lineTo(3.8, 11)
        p.drawPath(path)
    elif kind == "check":  # a tick ("Copiado", "Lembrar" on)
        path = QPainterPath(QPointF(3.2, 8.4))
        path.lineTo(6.6, 11.6)
        path.lineTo(12.8, 4.6)
        p.drawPath(path)
    elif kind in ("chevron_left", "chevron_right"):  # the Build pane's back / next
        x0, x1 = (10, 6) if kind == "chevron_left" else (6, 10)
        p.drawLine(QPointF(x0, 4), QPointF(x1, 8))
        p.drawLine(QPointF(x1, 8), QPointF(x0, 12))
    elif kind == "cube":  # a block (the "Construir" button, the Build pane)
        path = QPainterPath(QPointF(8, 2.2))
        path.lineTo(13.4, 5.1)
        path.lineTo(13.4, 10.9)
        path.lineTo(8, 13.8)
        path.lineTo(2.6, 10.9)
        path.lineTo(2.6, 5.1)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(2.6, 5.1), QPointF(8, 8))
        p.drawLine(QPointF(13.4, 5.1), QPointF(8, 8))
        p.drawLine(QPointF(8, 8), QPointF(8, 13.8))
    elif kind == "pin":  # a push pin (the in-game pane's "Fixar esta")
        path = QPainterPath(QPointF(6, 2.5))
        path.lineTo(10, 2.5)
        path.lineTo(10.6, 7.2)
        path.lineTo(12.6, 9.4)
        path.lineTo(3.4, 9.4)
        path.lineTo(5.4, 7.2)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(8, 9.4), QPointF(8, 14))
    elif kind == "plus":
        p.drawLine(QPointF(8, 3), QPointF(8, 13))
        p.drawLine(QPointF(3, 8), QPointF(13, 8))
    elif kind == "camera":
        path = QPainterPath(QPointF(2.5, 5.5))
        for x, y in ((5, 5.5), (6.4, 3.5), (9.6, 3.5), (11, 5.5), (13.5, 5.5), (13.5, 13), (2.5, 13)):
            path.lineTo(x, y)
        path.closeSubpath()
        p.drawPath(path)
        p.drawEllipse(QPointF(8, 9.2), 2.3, 2.3)
    elif kind == "chart":  # bars on a base line (the play report)
        for x, top in ((3.5, 8), (7, 4), (10.5, 9.5)):
            p.drawLine(QPointF(x, 13), QPointF(x, top))
        p.drawLine(QPointF(1.8, 13.4), QPointF(14.2, 13.4))
    elif kind == "retry":  # a circling arrow ("outra resposta", "Atualizar")
        p.drawArc(QRectF(3, 3, 10, 10), 30 * 16, 280 * 16)
        p.drawLine(QPointF(12.3, 3.2), QPointF(12.4, 6.1))
        p.drawLine(QPointF(12.4, 6.1), QPointF(9.5, 6.0))
    elif kind in ("thumb_up", "thumb_down"):
        p.save()
        if kind == "thumb_down":
            p.translate(0, 16)
            p.scale(1, -1)
        p.drawRect(QRectF(2.5, 7.5, 2.5, 6))
        path = QPainterPath(QPointF(5, 7.5))
        for x, y in ((7.6, 2.8), (8.8, 2.8), (9.4, 4), (8.8, 6.8), (12.6, 6.8), (13.4, 8), (12.2, 13.5), (5, 13.5)):
            path.lineTo(x, y)
        p.drawPath(path)
        p.restore()
    elif kind == "speaker":
        path = QPainterPath(QPointF(2.5, 6))
        for x, y in ((5, 6), (8.5, 3), (8.5, 13), (5, 10), (2.5, 10)):
            path.lineTo(x, y)
        path.closeSubpath()
        p.drawPath(path)
        p.drawArc(QRectF(7, 5, 5, 6), -60 * 16, 120 * 16)
    elif kind == "collapse":  # an arrow going back into a small circle (the pane folds into the orb)
        p.drawEllipse(QPointF(11.5, 11.5), 2.2, 2.2)
        p.drawLine(QPointF(9.2, 9.2), QPointF(3.2, 3.2))
        p.drawLine(QPointF(3.2, 3.2), QPointF(3.2, 7.4))
        p.drawLine(QPointF(3.2, 3.2), QPointF(7.4, 3.2))
    p.end()
    return QIcon(pm)


# ---------------------------------------------------------------- the chevron (owner, 2026-12-03)
# One arrow for the whole app instead of the platform's triangles and the "▾ ▸" glyphs:
# a short rounded stroke in the site's coral gradient.
_CHEVRON_POINTS = {"down": ((-1, -0.5), (0, 0.5), (1, -0.5)), "up": ((-1, 0.5), (0, -0.5), (1, 0.5)),
                   "right": ((-0.5, -1), (0.5, 0), (-0.5, 1)), "left": ((0.5, -1), (-0.5, 0), (0.5, 1))}


def paint_chevron(p: QPainter, center: QPointF, size: float, direction: str = "down", color: str | None = None,
                  width: float | None = None) -> None:
    """A chevron `size` px wide, centred on `center`. No color: the grey of secondary words. An arrow is quiet,
    never the accent (Harry, 2026-12-24, after the Inspora cards' small arrows)."""
    color = color or TEXT_2
    from PySide6.QtGui import QLinearGradient
    half = size / 2.0
    pts = [QPointF(center.x() + x * half * 0.9, center.y() + y * half * 0.9) for x, y in _CHEVRON_POINTS[direction]]
    path = QPainterPath(pts[0])
    path.lineTo(pts[1])
    path.lineTo(pts[2])
    if color:
        brush = QColor(color)
    else:
        g = QLinearGradient(center.x() - half, center.y() - half, center.x() + half, center.y() + half)
        g.setColorAt(0.0, QColor(GRAD[0]))
        g.setColorAt(0.5, QColor(GRAD[1]))
        g.setColorAt(1.0, QColor(GRAD[2]))
        brush = g
    pen = QPen(brush, width or max(1.5, size * 0.17))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(path)
    p.restore()


CHEVRON_GAP = 6  # px between a button's text and its chevron


def chevron_pixmap(direction: str = "down", size: int = 10, color: str | None = None, dpr: float = 2.0,
                   gap: int = 0) -> QPixmap:
    """`gap` px of empty space on the chevron's left (it sits after the text)."""
    px = QPixmap(int((size + gap) * dpr), int(size * dpr))
    px.setDevicePixelRatio(dpr)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    paint_chevron(p, QPointF(gap + size / 2, size / 2), size, direction, color)
    p.end()
    return px


def chevron_icon(direction: str = "down", size: int = 10, color: str | None = None, gap: int = 0) -> QIcon:
    icon = QIcon()
    for dpr in (1.0, 2.0):
        icon.addPixmap(chevron_pixmap(direction, size, color, dpr, gap))
    return icon


# A combo box's arrow comes only from a stylesheet image (the Windows 11 style draws none
# through the app style): assets/chevron/down.png (+ @2x), made by eval/make_chevron_assets.py.
_CHEVRON_DOWN = (Path(__file__).parent / "assets" / "chevron" / "down.png").as_posix()
COMBO_ARROW_QSS = (f"QComboBox::down-arrow {{ image: url({_CHEVRON_DOWN}); width: 10px; height: 10px; }}"
                   " QComboBox::drop-down { border: none; width: 26px; }")


def set_chevron(button, direction: str = "down", size: int = 10, color: str | None = None) -> None:
    """The chevron AFTER the button's text (right-to-left puts the icon on the right)."""
    from PySide6.QtCore import QSize
    button.setIcon(chevron_icon(direction, size, color, CHEVRON_GAP))
    button.setIconSize(QSize(size + CHEVRON_GAP, size))
    button.setLayoutDirection(Qt.LayoutDirection.RightToLeft)


def chevron_style():
    """An app style whose arrows (combo boxes, menus, spin boxes) are the chevron:
    `app.setStyle(chevron_style())` once, before the stylesheets."""
    from PySide6.QtWidgets import QProxyStyle, QStyle
    arrows = {QStyle.PrimitiveElement.PE_IndicatorArrowDown: "down",
              QStyle.PrimitiveElement.PE_IndicatorArrowUp: "up",
              QStyle.PrimitiveElement.PE_IndicatorArrowRight: "right",
              QStyle.PrimitiveElement.PE_IndicatorArrowLeft: "left"}

    class ChevronStyle(QProxyStyle):
        def drawPrimitive(self, element, option, painter, widget=None):  # noqa: N802
            direction = arrows.get(element)
            if direction is None:
                return super().drawPrimitive(element, option, painter, widget)
            r = QRectF(option.rect)
            size = max(6.0, min(10.0, min(r.width(), r.height()) * 0.8))
            paint_chevron(painter, r.center(), size, direction)

    return ChevronStyle()  # wraps the style the app already uses; only the arrows change


QSS += COMBO_ARROW_QSS  # every window styled with QSS gets the chevron in its combo boxes
_QSS_OMBRI = QSS
CARD_ALPHA = 0.86   # a card over a theme's background: dark glass, its words stay easy to read


def rgba(color: str, alpha: float) -> str:
    """`color` at `alpha` (0..1), for a style sheet."""
    c = QColor(color)
    return f"rgba({c.red()},{c.green()},{c.blue()},{alpha})"


def qss() -> str:
    """The window's style sheet in the theme's colours now (client/gui/themes.py): `QSS` is written above in
    Ombri's own coral, and a theme's accent takes its place, in the solid colour and in the faint ones."""
    from client.gui import themes
    a = QColor(tokens.ACCENT)
    sheet = _QSS_OMBRI.replace(tokens.CORAL, tokens.ACCENT).replace("rgba(255,107,74,", f"rgba({a.red()},{a.green()},{a.blue()},")
    if themes.current().family != "plain":   # over a theme's background (backdrop.py): the page is clear, a card is dark glass
        sheet += "QWidget#chatroot { background: transparent; }\n"
    return sheet
