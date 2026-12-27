"""client/gui/shell.py — the 0.3.0 frame: a sidebar, one column, a side panel (2026-12-23).

The app's window since 2026-12-24 (`main_window.py` puts the real pages in it). Before, the main
window (main_window.py) was a 440 px home column with the chat beside it; this frame was built first so its
sizes can be judged on real widgets (`eval/shell_harness.py` renders it with the real ChatView).

What it settles, from the owner's "the UI adapts to every monitor width" (2026-12-23):

- The layout follows the WINDOW's width, never the monitor's (`layout_for`):
    under NARROW (700)   one column; the sidebar is a drawer behind its button
    NARROW to WIDE       sidebar and column; the sidebar folds to an icon rail
    over WIDE (1100)     sidebar, column, and room for a side panel
  At any width the column's content stops growing at COLUMN_MAX and stays centred.
- A first size that suits the screen (`first_size`), and a saved size that never opens larger
  than, or outside, the free area of its screen (`clamp_geometry`).
- Buttons, text and icons keep their size; only the space and the number of columns change.

It is content-agnostic on purpose: the caller gives the destinations, the column's widget and
the panel's widget. What goes in the sidebar (past chats, or one group per game) is not decided.
Resizing a frameless window from its edges, snapping and remembering the size belong to the
window that hosts this (shell_window.py), not to this widget. So do two more things:
- the smallest size: on a screen with less free height than MIN_H a hard minimum here would
  push the window off the screen, so the host sets it, never larger than the free area;
- the window's style sheet (widgets.QSS): the host carries it and this widget keeps only its
  own. Replacing this widget's sheet from outside after it is built leaves the views inside
  with the look they were built with (black text), seen in the first harness, 2026-12-23.

The three sizing functions are plain arithmetic on numbers: a test needs no QApplication.
"""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QFrame, QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from client.gui.plain import plain_tip
from client.gui import themes, tokens
from client.gui.backdrop import PANEL_RADIUS, PANEL_ROOM, Backdrop
from client.gui.widgets import _label, line_icon, rgba

NARROW = 700          # under this: one column
WIDE = 1100           # over this: room for the side panel
SIDEBAR_W = 240
RAIL_W = 56           # the sidebar folded to icons
PANEL_W = 360         # the side panel (Combo's steps, a build, a picture)
COLUMN_MAX = 760      # the chat's text stops growing here
MIN_W, MIN_H = 400, 560
TOP_H = 44            # the column's top bar (the two toggles)
PANEL_OUT = 2         # the chat's panel is this much wider than the content, on each side
ROW_H = 36            # a sidebar row; hit targets are never under 32 (painting.md)
ROW_PAD = 10          # a sidebar row's side padding
EDGE = 24             # the least air kept between a first-open window and its screen's edges


@dataclass(frozen=True)
class Layout:
    mode: str        # "one", "two" or "three" columns: "three" only while the side panel has room
    sidebar: int     # width the sidebar takes from the row: SIDEBAR_W, RAIL_W, or 0 (a drawer)
    panel: int       # width the side panel takes: PANEL_W or 0
    column: int      # what is left for the column


def layout_for(width: int, *, folded: bool = False, panel_wanted: bool = False) -> Layout:
    """How a window `width` px wide is divided. `folded`: the player folded the sidebar to icons.
    `panel_wanted`: there is something to show in the side panel. The panel only gets room over
    WIDE; under it the caller shows that content some other way (in the column)."""
    width = max(0, int(width))
    if width < NARROW:
        return Layout("one", 0, 0, width)
    sidebar = RAIL_W if folded else SIDEBAR_W
    if width > WIDE and panel_wanted:
        return Layout("three", sidebar, PANEL_W, width - sidebar - PANEL_W)
    return Layout("two", sidebar, 0, width - sidebar)


def first_size(avail_w: int, avail_h: int) -> tuple[int, int]:
    """The window's size on its first open, for a screen with `avail_w` x `avail_h` free (the
    numbers Windows gives after its zoom and without the taskbar). Sidebar plus a full column
    when that fits with air around it; never larger than the free area; never under the
    smallest size unless the screen itself is smaller."""
    want_w, want_h = SIDEBAR_W + COLUMN_MAX + 2 * EDGE, 820
    w = min(want_w, avail_w - 2 * EDGE)
    h = min(want_h, avail_h - 2 * EDGE)
    w = min(max(w, MIN_W), avail_w)
    h = min(max(h, MIN_H), avail_h)
    return max(1, w), max(1, h)


def clamp_geometry(x: int, y: int, w: int, h: int, ax: int, ay: int, aw: int, ah: int) -> tuple[int, int, int, int]:
    """A saved window rectangle, made to fit the free area (ax, ay, aw, ah) of the screen it opens
    on: no larger than it, and wholly inside it. Used when the saved size comes from a bigger
    screen, another zoom, or a monitor that is gone."""
    aw, ah = max(1, aw), max(1, ah)   # a screen that reports no free area: still a real size
    w = min(max(w, min(MIN_W, aw)), aw)
    h = min(max(h, min(MIN_H, ah)), ah)
    x = min(max(x, ax), ax + aw - w)
    y = min(max(y, ay), ay + ah - h)
    return x, y, w, h


SIDE_ALPHA = 0.72   # the sidebar and the side panel over a theme's background: dark glass, the signature shows through


def glass(name: str, colour: str, edge: str) -> str:
    """The sheet of the sidebar or the side panel for the theme now: over a theme's background
    (client/gui/backdrop.py) it is glass and lets it show through; in Ombri's own themes nothing, it is solid
    as `QSS` says. Each of the two carries its own (not the frame): a style sheet set again on the frame goes
    through every widget of the window, about 90 ms in which the window stands still (Harry, 2026-12-25)."""
    if themes.current().family == "plain":
        return ""
    return f"QFrame#{name} {{ background: {rgba(colour, SIDE_ALPHA)}; border-{edge}: 1px solid {tokens.HAIRLINE}; }}"


QSS = f"""
QWidget#shell {{ background: {tokens.CHAT_BG}; }}
QFrame#shell_sidebar {{ background: {tokens.BAR}; border-right: 1px solid {tokens.HAIRLINE}; }}
QFrame#shell_panel {{ background: {tokens.BG}; border-left: 1px solid {tokens.HAIRLINE}; }}
QWidget#shell_scrim {{ background: rgba(0, 0, 0, 0.45); }}
QPushButton#shell_row, QPushButton#shell_toggle {{
    background: transparent; border: none; border-radius: {tokens.R_SM}px; color: {tokens.TEXT_2};
    text-align: left; padding: 0 {ROW_PAD}px; font-size: 13px; }}
QPushButton#shell_toggle, QPushButton#shell_row[rail="true"] {{ padding: 0; text-align: center; }}
QPushButton#shell_row:hover, QPushButton#shell_toggle:hover {{ background: {tokens.CARD}; color: {tokens.TEXT}; }}
QPushButton#shell_row:checked {{ background: {tokens.CONTROL}; color: {tokens.TEXT}; }}
"""


def panel_for(column: QRect, height: int) -> tuple[QRectF, bool]:
    """The chat's panel behind the column (client/gui/backdrop.py), and whether it is square. It is as wide as
    the content may grow (COLUMN_MAX) and a hair more, starts under the top bar - the window's own buttons are
    never under it - and runs out of the window at the bottom: its bottom edge is never seen. With too little
    of the place left on each side (backdrop.PANEL_ROOM) it takes the column's whole width, square."""
    wide = min(column.width(), COLUMN_MAX) + 2 * PANEL_OUT
    square = (column.width() - wide) / 2 < PANEL_ROOM
    if square:
        return QRectF(column.left(), TOP_H, column.width(), height), True
    return QRectF(column.left() + (column.width() - wide) / 2, TOP_H, wide, height - TOP_H + 3 * PANEL_RADIUS), False


class _Scrim(QWidget):
    """The dim layer behind the drawer; a click on it closes the drawer."""

    clicked = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("shell_scrim")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt's name
        self.clicked.emit()


class Shell(QWidget):
    """The frame. Three children placed by hand in `_place()` (no top-level layout: the drawer
    lies over the column, and later the fold can be animated from one place)."""

    destination_picked = Signal(str)
    layout_changed = Signal(str)   # "one" / "two" / "three", when the mode changes
    panel_fits_changed = Signal(bool)   # the side panel came on screen or left it (see panel_fits)
    folded_changed = Signal(bool)   # the sidebar was folded or unfolded (the window keeps it)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("shell")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setStyleSheet(QSS)   # never set again: what a theme changes is on the sidebar and the side panel (glass)
        self.backdrop = Backdrop(self)   # the theme's background, under everything (backdrop.py)
        self.folded = False          # the player's choice in two / three columns
        self.drawer_open = False     # one column only
        self._mode = ""
        self._fits = False
        self._toggle_icon = ""
        self._rows: dict[str, tuple[QPushButton, str]] = {}
        self._tips: dict[str, str] = {}   # a row's own tooltip, when its name does not say what it does
        self._said: dict[str, str] = {}   # ...and what a screen reader says for it
        self._side_widgets: list[QWidget] = []   # the caller's own pieces of the sidebar (add_side_widget)
        self._content: QWidget | None = None
        self._panel_widget: QWidget | None = None

        # the column: a top bar with the two toggles, then the content, centred
        self.column = QWidget(self)
        col = QVBoxLayout(self.column)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        top = QWidget()
        top.setFixedHeight(TOP_H)
        self.top_bar = top           # the host window drags itself by this bar's empty part
        bar = QHBoxLayout(top)
        bar.setContentsMargins(tokens.S2, 0, tokens.S2, 0)
        self._top_row = bar
        self.sidebar_toggle = self._toggle("chevron_left")
        self.sidebar_toggle.clicked.connect(self.toggle_sidebar)
        self.panel_toggle = self._toggle("window")
        self.panel_toggle.clicked.connect(lambda: self.set_panel_open(not self.panel_open))
        self.panel_toggle.hide()
        bar.addWidget(self.sidebar_toggle)
        bar.addStretch(1)
        bar.addWidget(self.panel_toggle)
        col.addWidget(top)
        self._host = QWidget()
        self._host_row = QHBoxLayout(self._host)
        self._host_row.setContentsMargins(0, 0, 0, 0)
        self._host_row.setSpacing(0)
        col.addWidget(self._host, 1)

        self.panel = QFrame(self)
        self.panel.setObjectName("shell_panel")
        themes.styled(self.panel, lambda: glass("shell_panel", tokens.BG, "left"))
        self._panel_col = QVBoxLayout(self.panel)
        self._panel_col.setContentsMargins(0, 0, 0, 0)
        self.panel_open = True       # shown when there is a widget and the window is wide enough

        self.scrim = _Scrim(self)
        self.scrim.clicked.connect(lambda: self.set_drawer_open(False))
        self.scrim.hide()

        self.sidebar = QFrame(self)
        self.sidebar.setObjectName("shell_sidebar")
        themes.styled(self.sidebar, lambda: glass("shell_sidebar", tokens.BAR, "right"))
        side = QVBoxLayout(self.sidebar)
        side.setContentsMargins(tokens.S2, tokens.S2, tokens.S2, tokens.S2)
        side.setSpacing(2)
        self._side_top = QVBoxLayout()
        self._side_top.setSpacing(2)
        self._side_bottom = QVBoxLayout()
        self._side_bottom.setSpacing(2)
        side.addLayout(self._side_top)
        side.addStretch(1)
        side.addLayout(self._side_bottom)

    # -- what the caller fills in ------------------------------------------------------------
    def _toggle(self, kind: str) -> QPushButton:
        b = QPushButton()
        b.setObjectName("shell_toggle")
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setFixedSize(32, 32)
        b.setIcon(line_icon(kind, tokens.TEXT_2, 16))
        b.setIconSize(QSize(16, 16))
        return b

    def add_top_button(self, icon: str, tip: str = "") -> QPushButton:
        """A small button at the right end of the top bar (the host's minimize, maximize, close)."""
        b = self._toggle(icon)
        b.setToolTip(tip)
        self._top_row.addWidget(b)
        return b

    def add_destination(self, key: str, icon: str, label: str, *, bottom: bool = False) -> QPushButton:
        """A sidebar row: an icon and a name. Folded to the rail it keeps the icon and the name
        becomes its tooltip. `bottom`: with the account and settings, at the foot."""
        if key in self._rows:
            raise ValueError(f"shell: the destination {key!r} is already there")
        b = QPushButton()
        b.setObjectName("shell_row")
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setCheckable(True)
        b.setAutoExclusive(False)
        b.setFixedHeight(ROW_H)
        b.setIcon(line_icon(icon, tokens.TEXT_2, 16))
        b.setIconSize(QSize(16, 16))
        b.clicked.connect(lambda _=False, k=key: self._picked(k))
        (self._side_bottom if bottom else self._side_top).addWidget(b)
        self._rows[key] = (b, label)
        self._label_rows()
        return b

    def add_side_widget(self, widget: QWidget, *, bottom: bool = False) -> None:
        """A piece of the caller's in the sidebar: above the rows (what the rows belong to: the
        game), or with `bottom` above the foot's rows (the state). It is as wide as the rows, and
        it is not there on the icon rail, which has room for icons only: the frame shows and hides
        it, so hide a part inside it, not the widget. A later one goes above an earlier one."""
        self._side_widgets.append(widget)
        (self._side_bottom if bottom else self._side_top).insertWidget(0, widget)
        self._label_rows()

    def set_destination_label(self, key: str, label: str) -> None:
        """A row's name again (the language changed)."""
        self._rows[key] = (self._rows[key][0], label)
        self._label_rows()

    def set_destination_icon(self, key: str, icon, size: int = 16) -> None:
        """A row's picture again (the account's row shows who is signed in)."""
        b = self._rows[key][0]
        b.setIcon(icon)
        b.setIconSize(QSize(size, size))

    def set_destination_tip(self, key: str, tip: str, said: str = "") -> None:
        """What a row does, when its name does not say it (the account's row opens the settings).
        Empty: back to the row's own tooltip (its name, when cut or on the rail)."""
        self._tips[key] = tip
        self._said[key] = said
        self._label_rows()

    def set_destination_shown(self, key: str, on: bool) -> None:
        """A row there or not (a page the server does not offer this player has no row)."""
        self._rows[key][0].setVisible(bool(on))

    def set_current(self, key: str | None) -> None:
        for k, (b, _) in self._rows.items():
            b.setChecked(k == key)

    def set_content(self, widget: QWidget) -> None:
        """The column's widget. It stretches to COLUMN_MAX and is centred beyond that."""
        if self._content is not None:
            self._host_row.removeWidget(self._content)
            self._content.setMaximumWidth(16777215)   # Qt's "no limit": the view leaves as it came
            self._content.setParent(None)
        self._content = widget
        widget.setMaximumWidth(COLUMN_MAX)
        self._host_row.addWidget(widget, 1)
        self._host_row.setAlignment(Qt.AlignmentFlag.AlignHCenter)

    def set_panel(self, widget: QWidget | None) -> None:
        """What the side panel shows, or None for nothing. With a widget set and a window over
        WIDE it takes PANEL_W; under WIDE it stays hidden and `panel_fits()` says so. Something
        new to show opens the panel again, even if the player had closed the last one."""
        if self._panel_widget is not None:
            self._panel_col.removeWidget(self._panel_widget)
            self._panel_widget.setParent(None)
        self._panel_widget = widget
        if widget is not None:
            self._panel_col.addWidget(widget)
            self.panel_open = True
        self._place()

    def set_panel_open(self, on: bool) -> None:
        self.panel_open = bool(on)
        self._place()

    def panel_fits(self) -> bool:
        """True when the side panel is on screen now: the caller puts the panel's content in the
        column instead while this is False. `panel_fits_changed` tells when it flips (the window
        crossed WIDE, the player closed or opened the panel, the content came or went)."""
        return self.current_layout().panel > 0

    # -- the sidebar's three states ---------------------------------------------------------------
    def toggle_sidebar(self) -> None:
        """The top bar's button: fold / unfold in two and three columns, open / close the drawer in one."""
        if self.current_layout().mode == "one":
            self.set_drawer_open(not self.drawer_open)
        else:
            self.set_folded(not self.folded)

    def set_folded(self, on: bool) -> None:
        changed = bool(on) != self.folded
        self.folded = bool(on)
        self._place()
        if changed:
            self.folded_changed.emit(self.folded)

    def set_drawer_open(self, on: bool) -> None:
        self.drawer_open = bool(on)
        self._place()

    def _picked(self, key: str) -> None:
        self.set_current(key)
        if self.drawer_open:
            self.set_drawer_open(False)   # a pick in the drawer shows what was picked
        self.destination_picked.emit(key)

    def _rail(self) -> bool:
        return self.current_layout().sidebar == RAIL_W

    def _label_rows(self) -> None:
        """Names beside the icons, or icons alone on the rail; a name too long for the sidebar is
        cut with "…" and whole in the tooltip (pt-BR and Spanish run longer than English)."""
        rail = self._rail()
        for w in self._side_widgets:
            w.setVisible(not rail)
            w.setFixedWidth(SIDEBAR_W - 2 * tokens.S2)
        for key, (b, label) in self._rows.items():
            fm = QFontMetrics(b.font())
            # the row, less its two paddings, the icon, the gap Qt puts after it, the two spaces
            room = SIDEBAR_W - 2 * tokens.S2 - 2 * ROW_PAD - 16 - 6 - fm.horizontalAdvance("  ") - 2
            text = fm.elidedText(label, Qt.TextElideMode.ElideRight, room)
            b.setText("" if rail else "  " + text.replace("&", "&&"))   # a name's & is a letter, not a shortcut
            b.setToolTip(self._tips.get(key) or (plain_tip(label) if rail or text != label else ""))
            b.setAccessibleName(self._said.get(key) or label)
            b.setFixedWidth(RAIL_W - 2 * tokens.S2 if rail else SIDEBAR_W - 2 * tokens.S2)
            if bool(b.property("rail")) != rail:   # an icon alone sits in the middle; Qt reads the sheet again only if told
                b.setProperty("rail", rail)
                b.style().unpolish(b)
                b.style().polish(b)

    # -- placing ----------------------------------------------------------------------------
    def current_layout(self) -> Layout:
        return layout_for(self.width(), folded=self.folded,
                          panel_wanted=self._panel_widget is not None and self.panel_open)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt's name
        super().resizeEvent(event)
        self._place()

    def _place(self) -> None:
        lay = self.current_layout()
        w, h = self.width(), self.height()
        if lay.mode != "one":
            self.drawer_open = False   # the drawer only exists in one column
        drawer = lay.mode == "one" and self.drawer_open
        side_w = SIDEBAR_W if drawer else lay.sidebar
        self.sidebar.setVisible(side_w > 0)
        self.sidebar.setGeometry(0, 0, min(side_w, w), h)
        self.column.setGeometry(lay.sidebar, 0, lay.column, h)
        self.backdrop.setGeometry(0, 0, w, h)
        self.backdrop.set_calm(self.column.geometry())
        self.backdrop.set_panel(*panel_for(self.column.geometry(), h), side=0 if drawer or side_w <= 0 else min(side_w, w), pane=lay.panel)
        self.backdrop.lower()
        self.backdrop.refresh()   # the question box may have moved with the column: the halos follow it
        self.panel.setVisible(lay.panel > 0)
        self.panel.setGeometry(w - lay.panel, 0, lay.panel, h)
        self.panel_toggle.setVisible(self._panel_widget is not None and w > WIDE)
        self.scrim.setVisible(drawer)
        self.scrim.setGeometry(0, 0, w, h)
        if drawer:
            self.scrim.raise_()
            self.sidebar.raise_()
        self._label_rows()
        icon = "chevron_right" if lay.mode == "one" or self.folded else "chevron_left"
        if icon != self._toggle_icon:
            self._toggle_icon = icon
            self.sidebar_toggle.setIcon(line_icon(icon, tokens.TEXT_2, 16))
        if lay.mode != self._mode:
            self._mode = lay.mode
            self.layout_changed.emit(lay.mode)
        if (lay.panel > 0) != self._fits:
            self._fits = lay.panel > 0
            self.panel_fits_changed.emit(self._fits)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt's name
        super().showEvent(event)
        self._label_rows()   # the names were cut with the font Qt had before the style sheet's

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape and self.drawer_open:
            self.set_drawer_open(False)
            return
        super().keyPressEvent(event)


def placeholder(text: str) -> QWidget:
    """A labelled empty panel, for the harness and for a panel whose content is not built yet."""
    box = QWidget()
    col = QVBoxLayout(box)
    col.setContentsMargins(tokens.S4, tokens.S4, tokens.S4, tokens.S4)
    col.addWidget(_label(text, size=13, color=tokens.TEXT_3))
    col.addStretch(1)
    return box
