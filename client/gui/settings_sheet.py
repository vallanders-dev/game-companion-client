"""client/gui/settings_sheet.py - the settings as a sheet inside the window (0.3.0).

Harry, 2026-12-24, from the reference apps (docs/plans/0.3.0_references.md, part 8): settings
are a panel over the dimmed window and part of it - no title bar, no minimise or resize of its
own - closed by a click outside it, by Esc or by its one close button. The pages are named in a
list at the left; the page's rows are at the right.

The sheet is only the frame: the dim layer, the panel, the list of pages. The fields, the plan
card and the save are client/gui/settings_panel.SettingsPanel, shown one group at a time
(`SettingsPanel.set_page`). Nothing is written by opening, closing or changing page.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from client.gui import tokens
from client.gui.ui_texts import ui
from client.gui.widgets import _label, line_icon

PAGES = (("voice", "mic"), ("game", "screen"), ("connections", "link"), ("privacy", "shield"), ("account", "user"),
         ("look", "window"), ("news", "pin"))   # "news" is in the list only while there is an announcement to see again
MAX_W, MAX_H = 880, 620
NAV_W, NAV_RAIL = 200, 48
NARROW = 600          # a panel narrower than this names its pages by icon alone
SMALL = 520           # a window narrower than this leaves a thinner dimmed edge around the panel
ROW_H = 32
DIM = 150             # how dark what is behind gets (alpha of black)


class SettingsSheet(QWidget):
    """Covers `host` (the window's shell) while open. `closed` is sent when the player closes it."""

    closed = Signal()

    def __init__(self, host: QWidget, panel: QWidget) -> None:
        super().__init__(host)
        self.open = False
        self.page = PAGES[0][0]
        self.lang = "pt"
        self.settings = panel
        self.window_buttons: list[QWidget] = []   # the window's own buttons under the dim layer: a click there is theirs
        self.drag_bar: QWidget | None = None       # ...and the bar the window is moved by
        self._focus_before: QWidget | None = None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.hide()
        host.installEventFilter(self)

        self.panel = QFrame(self)
        self.panel.setObjectName("sheet")
        self.panel.setStyleSheet(
            f"QFrame#sheet {{ background: {tokens.BG}; border: 1px solid rgba(255,255,255,{tokens.HAIR_HOVER_ALPHA / 255:.3f});"
            f" border-radius: {tokens.R_LG}px; }}"
            f"QPushButton#sheet_nav {{ border: none; border-radius: {tokens.R_SM}px; padding: 0 {tokens.S2}px;"
            f" text-align: left; color: {tokens.TEXT_2}; font-size: 13px; background: transparent; }}"
            "QPushButton#sheet_nav[rail=\"true\"] { padding: 0; text-align: center; }"
            f"QPushButton#sheet_nav:hover {{ background: {tokens.CARD}; color: {tokens.TEXT}; }}"
            f"QPushButton#sheet_nav:checked {{ background: {tokens.CONTROL}; color: {tokens.TEXT}; }}"
            f"QPushButton#sheet_nav:focus {{ border: 1px solid {tokens.TEXT_2}; }}"
            f"QPushButton#sheet_close {{ border: none; border-radius: {tokens.R_SM}px; background: transparent; }}"
            f"QPushButton#sheet_close:hover {{ background: {tokens.CARD}; }}"
            f"QPushButton#sheet_close:focus {{ border: 1px solid {tokens.TEXT_2}; }}"
            f"QFrame#sheet_line {{ background: rgba(255,255,255,{tokens.HAIR_ALPHA / 255:.3f}); border: none; }}")
        row = QHBoxLayout(self.panel)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)

        self.nav = QWidget()
        nav = QVBoxLayout(self.nav)
        nav.setContentsMargins(tokens.S2, tokens.S4, tokens.S2, tokens.S3)
        nav.setSpacing(2)
        self.title = _label(size=13, weight=600, color=tokens.TEXT_2)
        self.title.setContentsMargins(tokens.S2, 0, 0, tokens.S2)
        nav.addWidget(self.title)
        self.nav_buttons: dict[str, QPushButton] = {}
        for key, icon in PAGES:
            b = QPushButton()
            b.setObjectName("sheet_nav")
            b.setCheckable(True)
            b.setFixedHeight(ROW_H)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setIcon(line_icon(icon, tokens.TEXT_2, 16))
            b.setIconSize(QSize(16, 16))
            b.setFocusPolicy(Qt.FocusPolicy.TabFocus)   # the ring is for the keyboard: a click does not leave it behind
            b.clicked.connect(lambda _=False, k=key: self.show_page(k))
            nav.addWidget(b)
            self.nav_buttons[key] = b
        nav.addStretch(1)
        self.version = _label(size=12, color=tokens.TEXT_3)
        self.version.setContentsMargins(tokens.S2, 0, 0, 0)
        nav.addWidget(self.version)
        row.addWidget(self.nav)
        line = QFrame()
        line.setObjectName("sheet_line")
        line.setFixedWidth(1)
        row.addWidget(line)

        side = QVBoxLayout()
        side.setContentsMargins(0, tokens.S3, 0, 0)
        side.setSpacing(tokens.S1)
        head = QHBoxLayout()
        self._head = head
        head.setContentsMargins(tokens.S5, 0, tokens.S3, 0)
        self.page_title = _label(size=19, weight=600, heading=True)
        head.addWidget(self.page_title, 1)
        self.close_button = QPushButton()
        self.close_button.setObjectName("sheet_close")
        self.close_button.setFixedSize(32, 32)
        self.close_button.setIcon(line_icon("close", tokens.TEXT_2, 14))
        self.close_button.setIconSize(QSize(14, 14))
        self.close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.close_button.clicked.connect(self.dismiss)
        head.addWidget(self.close_button)
        side.addLayout(head)
        panel.set_sheet(True)
        side.addWidget(panel, 1)
        row.addLayout(side, 1)
        panel.page_wanted.connect(self.show_page)
        self.nav_buttons["news"].hide()
        panel.news_listed.connect(self._news_listed)
        panel.language_picked.connect(self.set_language)   # picked, not saved yet: the rows already speak it
        QApplication.instance().focusChanged.connect(self._keep_focus)
        self.set_language(getattr(panel, "ui_language", "pt"))

    # -- words ------------------------------------------------------------------------------
    def set_language(self, lang: str) -> None:
        self.lang = lang
        self.title.setText(ui(lang, "nav_settings"))
        self.close_button.setAccessibleName(ui(lang, "pane_close"))
        self.close_button.setToolTip(ui(lang, "pane_close"))
        version = getattr(self.settings, "version", "0.0.0")
        self.version.setText(ui(lang, "set_version", version=version))
        self.version.setVisible(version != "0.0.0" and not self._rail())
        self._name_pages()

    def _rail(self) -> bool:
        return self.panel.width() < NARROW

    def _name_pages(self) -> None:
        rail = self._rail()
        self.nav.setFixedWidth(NAV_RAIL if rail else NAV_W)
        self.title.setVisible(not rail)
        self.settings.set_sheet_tight(rail)
        self._head.setContentsMargins(tokens.S2 if rail else tokens.S5, 0, tokens.S1 if rail else tokens.S3, 0)
        self.version.setVisible(not rail and getattr(self.settings, "version", "0.0.0") != "0.0.0")
        for key, b in self.nav_buttons.items():
            name = ui(self.lang, f"set_card_{key}")
            b.setText("" if rail else "  " + name)
            b.setToolTip(name if rail else "")
            b.setAccessibleName(name)
            if bool(b.property("rail")) != rail:
                b.setProperty("rail", rail)
                b.style().unpolish(b)
                b.style().polish(b)
        self.page_title.setText(ui(self.lang, f"set_card_{self.page}"))

    # -- pages ------------------------------------------------------------------------------
    def _news_listed(self, on: bool) -> None:
        """The Novidades page exists only while the server still sends an announcement (client/news.py)."""
        self.nav_buttons["news"].setVisible(bool(on))
        if not on and self.page == "news":
            self.show_page(PAGES[0][0])

    def show_page(self, key: str) -> None:
        if key not in self.nav_buttons or (key == "news" and self.nav_buttons[key].isHidden()):
            return
        self.page = key
        for k, b in self.nav_buttons.items():
            b.setChecked(k == key)
        self.settings.set_page(key)
        self.page_title.setText(ui(self.lang, f"set_card_{key}"))

    # -- open and close -----------------------------------------------------------------------
    def set_open(self, on: bool) -> None:
        on = bool(on)
        if on == self.open:
            return
        self.open = on
        if on:
            self._focus_before = QApplication.focusWidget()
            self._place()
            self.show_page(self.page)
            self.show()
            self.raise_()
            self.setFocus()
        else:
            self.hide()
            back = self._focus_before
            self._focus_before = None
            try:   # the keyboard goes back where it was (the question box, most often)
                if back is not None and back.isVisible() and not self.isAncestorOf(back):
                    back.setFocus()
            except RuntimeError:   # that widget is gone
                pass

    def _keep_focus(self, _old, now) -> None:
        """While the sheet is open the keyboard stays in it: Tab never walks to what is dimmed
        behind (the question box, the window's rows). A popup of the sheet's own (a list) is
        another window and keeps its keys."""
        if not self.open or now is None or now is self or self.isAncestorOf(now) or now.window() is not self.window():
            return
        over = now
        while over is not None:   # a panel shown OVER the sheet (the news panel, reopened from Novidades) keeps its keys
            if getattr(over, "holds_keyboard", False):
                return
            over = over.parentWidget()
        self.nav_buttons[self.page].setFocus()

    def dismiss(self) -> None:
        """The player closes it: outside click, Esc, the close button."""
        if self.open:
            self.set_open(False)
            self.closed.emit()

    def _place(self) -> None:
        host = self.parentWidget()
        self.setGeometry(host.rect())
        gap = tokens.S5 if self.width() >= SMALL else tokens.S3   # a small window keeps its width for the rows
        w = max(200, min(MAX_W, self.width() - 2 * gap))
        h = max(200, min(MAX_H, self.height() - 2 * gap))
        self.panel.setGeometry((self.width() - w) // 2, (self.height() - h) // 2, w, h)
        self._name_pages()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt's name
        if obj is self.parentWidget() and event.type() == QEvent.Type.Resize and self.open:
            self._place()
        return False

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt's name
        pos = event.position().toPoint()
        event.accept()   # never through to what is behind
        if self.panel.geometry().contains(pos):
            return
        for b in self.window_buttons:   # minimise, maximise, close: the window's, sheet or no sheet
            if b.isVisible() and b.rect().contains(b.mapFromGlobal(self.mapToGlobal(pos))):
                b.click()
                return
        bar = self.drag_bar
        if bar is not None and bar.isVisible() and bar.rect().contains(bar.mapFromGlobal(self.mapToGlobal(pos))):
            handle = self.window().windowHandle()
            if handle is not None and event.button() == Qt.MouseButton.LeftButton:
                handle.startSystemMove()   # the window is still moved by its bar
            return
        self.dismiss()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt's name
        if event.key() == Qt.Key.Key_Escape:
            self.dismiss()
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt's name
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0, DIM))
        p.end()
