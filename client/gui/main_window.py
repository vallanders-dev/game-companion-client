"""client/gui/main_window.py — Ombri's desktop window (the 0.3.0 window since 2026-12-24).

One window, resizable, frameless, with its own top bar (`shell_window.ShellWindow`, the frame
in `shell.py`): a sidebar that is the game's, and one column. `MainWindow` is what the
interface's process talks to (`set_state`, `set_game`, `chat_answer`, the signals...); it is
not a widget itself: the window the player sees is `self.frame`.

The sidebar (its parts are in `frame_window.py`): the game in focus heads it, with "Trocar";
under it the rows: Conversa, Links, Histórico (the chat's three pages), Notas (when the server
offers notes), Construir (when it offers the build guide: it opens the list in the chat, it is
not a page), and Configurações at the foot. The foot says the connection, what Ombri is doing,
the uses left today, which key does what now, and the keys. Combo's switch is in the question
box (chat_view.ModeSwitch), when the server offers Combo. The orb is not in the window: it belongs in the game.

The column's pages: the chat (`chat_view.ChatView`), "Minhas notas", the settings
(`settings_panel.SettingsPanel`), and the first-open page, shown until a game is known or the
player goes to the chat. `view` ("ombri" / "notes" / "settings") is the one truth of which
page is up; `_refresh` puts the frame on it, so the tray's "Configurações" and a row's click
end the same.

Pure view: it never talks to the voice loop itself. ui_process.py feeds it and relays its
buttons as commands. Closing hides it to the tray: Ombri keeps running.

The Minecraft build guide (server/build_guide.py) is a live card pinned in the chat
(client/gui/build_card.py); `self.guide` is the state's keeper (build_pane.GuideKeeper, in
memory), and the window re-emits it (`guide_state_changed`) for main.py's next turn_start.
Its keys (arrows, Home / End, 1-9, Esc) work on the chat page.

Contextual hints (client/gui/hints.py): the window owns the shared `coach` (one hints.json
with the in-game pane) and lends it to the chat. Its own moments, along the bottom of the
conversation, one at a time: the first game known at "Pronto" (`ask_screen`), then the
controller's combo (`pad_ask`); the first word of a question by voice (`ask_again`, the
chat's); "Minhas notas" with notes in it (`note_recall`). None is counted while nobody can
see it.

The window before 0.3.0 (a 440 px home column with the orb, the chat opening beside it) was
removed on 2026-12-24, with its switch. Gone with it, see RELEASE.md: the Minecraft pixel sky
behind the orb, the brewing strip on the home column (the recipe is in the chat's turn), the
"Dicas" disclosure, the voice's name on the home column.
"""
from __future__ import annotations

import html

from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QPushButton, QScrollArea, QStackedWidget, QVBoxLayout, QWidget

from client.gui import hints as hints_mod, indicator, motion, pane_store, recipe_strip, tokens
from client.gui import themes
from client.gui.build_pane import GuideKeeper
from client.gui.chat_view import ChatView
from client.gui.fonts import ensure_fonts_loaded
from client.gui.frame_window import CHAT_ROWS, FirstOpen, GameHead, SideFoot
from client.gui.news_panel import NewsPanel
from client.gui.settings_panel import SettingsPanel
from client.gui.settings_sheet import SettingsSheet
from client.gui.shell_window import WINDOW_NAME, ShellWindow
from client.gui.ui_texts import UI, ui
from client.gui.working import WorkingLine
from client.gui.widgets import TEXT_2, _label, initial_icon, line_icon


def _fmt_date(iso: str, lang: str) -> str:
    """2026-10-31 -> 31/10/2026 (pt, es) / 10/31/2026 (en); anything else as is."""
    parts = (iso or "").split("-")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return iso or ""
    y, m, d = parts
    return f"{m}/{d}/{y}" if lang == "en" else f"{d}/{m}/{y}"  # pt and es: day first


class NoteCard(QFrame):
    """One note on the "Minhas notas" page: date · game, the text, and a
    delete that asks first (docs/player_notes.md, rule 4: delete only)."""
    delete_requested = Signal(str)

    def __init__(self, note: dict, lang: str) -> None:
        super().__init__()
        self.setObjectName("card")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.note_id = str(note.get("id", ""))
        self.lang = lang
        col = QVBoxLayout(self)
        col.setContentsMargins(14, 12, 14, 10)
        col.setSpacing(6)
        head = [_fmt_date(str(note.get("created", "")), lang), str(note.get("game", ""))]
        if note.get("source") == "recap":
            head.append(ui(lang, "notes_recap"))
        caps = _label(" · ".join(h for h in head if h), name="caps")
        col.addWidget(caps)
        text = _label(str(note.get("note", "")), size=14)
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        col.addWidget(text)
        self.row = QHBoxLayout()
        self.row.setSpacing(8)
        col.addLayout(self.row)
        self._idle()

    def _clear_row(self) -> None:
        while self.row.count():
            widget = self.row.takeAt(0).widget()
            if widget is not None:
                widget.setParent(None)  # gone now, not only when the event loop gets to deleteLater
                widget.deleteLater()

    def _button(self, key: str, name: str = "small") -> QPushButton:
        b = QPushButton(ui(self.lang, key))
        b.setObjectName(name)
        b.setFixedHeight(30)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        return b

    def _idle(self) -> None:
        self._clear_row()
        self.row.addStretch(1)
        delete = self._button("notes_delete")
        delete.clicked.connect(self._ask)
        self.row.addWidget(delete)

    def _ask(self) -> None:
        self._clear_row()
        question = _label(ui(self.lang, "notes_confirm"), name="sub")
        self.row.addWidget(question, 1)
        yes = self._button("notes_yes", "danger")
        no = self._button("notes_no")
        yes.clicked.connect(self._confirm)
        no.clicked.connect(self._idle)
        self.row.addWidget(yes)
        self.row.addWidget(no)

    def _confirm(self) -> None:
        self._clear_row()
        self.row.addStretch(1)
        line = WorkingLine(size=13, color=TEXT_2)
        line.set_text(ui(self.lang, "notes_deleting"), True)
        self.row.addWidget(line)
        self.delete_requested.emit(self.note_id)


VIEWS = ("ombri", "notes", "settings")  # "ombri": the chat's pages, or the first-open page before a game
CHAT_PAGE, NOTES_PAGE, FIRST_OPEN_PAGE = range(3)   # the column's pages, in the frame (the settings are a sheet over them)


class MainWindow(QObject):
    hidden_to_tray = Signal()
    notes_requested = Signal()  # "Minhas notas" opened or refreshed: fetch the list
    note_delete_requested = Signal(str)  # the player confirmed a delete
    game_pick_requested = Signal()  # "Trocar" on the game's head: open the game picker
    chat_send_requested = Signal(str, bool)  # a typed message (text, remember) -> main.py
    chat_screen_requested = Signal(str)  # the quick menu's "O que tem na minha tela?" -> main.py, with the screen
    chat_mic_requested = Signal()  # the chat's mic button: F8
    chat_confirm_answered = Signal(bool)  # a typed note's "Sim, guardar" / "Não"
    news_wanted = Signal()         # the window came up: is there an announcement to show? (client/news.py)
    news_seen = Signal(str, bool)  # an announcement's panel was closed, either way (id, reopened from Settings)
    news_open_requested = Signal(str)  # Settings' Novidades row: that announcement again
    chat_toggled = Signal(bool)  # the chat was opened by the app, or Links was picked (ui_process reads the links again)
    combo_requested = Signal(bool)
    # The build guide (client/gui/build_pane.py): where it is now (id, layer, listing),
    # a build clicked in its list, the "Construir" row (fetch the list).
    guide_state_changed = Signal(str, int, bool)
    guide_open_requested = Signal(str)
    guide_list_requested = Signal()

    HINT_ROOM = 72   # a hint's two lines and its margins

    def __init__(self, store_dir: Path | None = None) -> None:
        super().__init__()
        ensure_fonts_loaded()
        self.lang = "pt"
        self.keys = {"ask": "F8", "note": "F6", "pad": None}
        self.state = "idle"
        self.conn = "connecting"
        self.game: str | None = None
        self.usage: tuple[int, int] | None = None
        self.notes_enabled = False  # the server listed "notes" (features)
        self.combo_enabled = False
        self.combo_on = False
        self.guide_enabled = False  # the server listed "build_guide" (features): the "Construir" row
        self.view = "ombri"  # one of VIEWS: what the column shows ("settings": the sheet is open over it)
        self._under = "ombri"  # the view the settings sheet was opened over, and goes back to
        self.account = ""      # who the server says is signed in: the sidebar's bottom row; never written to disk
        motion.install_ripples()  # every button: a drop's ring where it's pressed
        self.notes: list[dict] | None = None  # None = loading
        self.notes_error = ""
        # the hints' shared store (client/gui/hints.py): the pane's folder, a scratch one in a test
        self.coach = hints_mod.Hints(store_dir if store_dir is not None else pane_store.default_dir())
        self._taught: set[str] = set()  # the window's own hints offered in this run (once per run)
        self._loose_hint = ""    # a hint put under the empty chat's suggestions, while it is up
        self._first_open_left = False
        self._frame_lang = ""

        self.frame = ShellWindow(store=store_dir / WINDOW_NAME if store_dir else None)
        self.frame.setWindowIcon(indicator.app_icon())
        shell = self.frame.shell
        for key, icon, text_key, _page in CHAT_ROWS:
            shell.add_destination(key, icon, ui(self.lang, text_key))
        shell.add_destination("notes", "note", ui(self.lang, "nav_notes"))
        shell.add_destination("build", "cube", ui(self.lang, "guide_button"))   # opens the list: not a page
        shell.add_destination("settings", "gear", ui(self.lang, "nav_settings"), bottom=True)
        shell.set_current("chat")
        # the sidebar is the game's: the game in focus heads it; the foot says how things stand
        self.side_head = GameHead()
        self.side_head.change_requested.connect(self._change_game)
        shell.add_side_widget(self.side_head)
        self.side_foot = SideFoot()
        shell.add_side_widget(self.side_foot, bottom=True)

        self.settings = SettingsPanel()
        self.settings.news_requested.connect(self.news_open_requested.emit)
        self.news_panel: NewsPanel | None = None
        self.chat = ChatView()
        self.chat.coach = self.coach
        self.chat.input.mode.requested.connect(self.combo_requested.emit)   # normal or Combo, in the question box
        self.chat.send_requested.connect(self.chat_send_requested.emit)
        self.chat.screen_send_requested.connect(self.chat_screen_requested.emit)
        self.chat.mic_requested.connect(self.chat_mic_requested.emit)
        self.settings.advanced.links_cleared.connect(lambda: self.chat.set_links([]))
        self.chat.game_requested.connect(self.game_pick_requested.emit)
        self.chat.confirm_answered.connect(self.chat_confirm_answered.emit)
        self.chat.set_framed(True)   # the sidebar names its pages: no tab bar
        self.chat.setMinimumWidth(0)          # down to the frame's least width,
        self.chat.setMaximumWidth(16777215)   # and up to the column's own limit (shell.COLUMN_MAX)
        # The build guide's state: a live card in the chat (client/gui/build_card.py).
        self.guide = GuideKeeper(self)
        self.guide.state_changed.connect(self.guide_state_changed.emit)
        self.guide.open_requested.connect(self.guide_open_requested.emit)
        self.chat.build_card.follow(self.guide)

        # the column's pages, in the order of CHAT_PAGE .. FIRST_OPEN_PAGE
        self.frame_pages = QStackedWidget()
        self.frame_pages.addWidget(self.chat)
        self.frame_pages.addWidget(self._build_notes())
        # the first-open page: what the column says until a game is known (or the player goes to the chat)
        self.first_open = FirstOpen()
        self.first_open.chat_requested.connect(self.open_chat)
        self.frame_pages.addWidget(self.first_open)
        shell.set_content(self.frame_pages)
        # the settings: a sheet over the window, part of it (client/gui/settings_sheet.py)
        self.sheet = SettingsSheet(shell, self.settings)
        self.sheet.closed.connect(self._sheet_closed)
        self.sheet.window_buttons = [self.frame.min_button, self.frame.max_button, self.frame.close_button]
        self.sheet.drag_bar = shell.top_bar
        self.frame.close_hides = True  # Alt+F4 too only hides to the tray
        shell.destination_picked.connect(self._picked)
        self.frame.installEventFilter(self)
        self.frame.close_requested.connect(self._hide_to_tray)
        self._refresh()   # the rows as they must be before any message: named, and no Notes row until notes are offered

    # ------------------------------------------------------------------ the sidebar
    def _picked(self, key: str) -> None:
        if key == "build":
            self.guide_list_requested.emit()   # the list opens in the chat when the app answers
            self._refresh()                    # the row is not a page: the picked row stays the shown one
        elif key == "notes":
            self.open_notes()      # the page in its loading state, and the app is asked for the notes
        elif key == "settings":
            self.open_settings()   # with the values the file has now
        for row, _icon, _text, page in CHAT_ROWS:
            if row == key:
                self._first_open_left = True
                if key == "links":
                    self.chat_toggled.emit(True)   # the interface's process reads the links again, as on opening
                self.chat.show_page(page)
                self.open_ombri()

    def _account_row(self) -> None:
        """The sidebar's bottom row: the account once the server has named it (its initial on a
        disc, the name; the tooltip says it opens the settings), "Configurações" until then."""
        shell = self.frame.shell
        words = ui(self.lang, "nav_settings")
        if self.account:
            shell.set_destination_label("settings", self.account)
            shell.set_destination_icon("settings", initial_icon(self.account), 20)
            # a name is the server's text: shown as typed, never run as markup
            shell.set_destination_tip("settings", f"<span>{html.escape(self.account)}<br>{html.escape(words)}</span>",
                                      said=f"{self.account}: {words}")
        else:
            shell.set_destination_label("settings", words)
            shell.set_destination_icon("settings", line_icon("gear", tokens.TEXT_2, 16), 16)
            shell.set_destination_tip("settings", "")

    def set_account(self, name: str) -> None:
        name = " ".join(str(name or "").split())[:60]
        if name and name != self.account:
            self.account = name
            self._account_row()

    def _sheet_closed(self) -> None:
        """The player closed the settings (a click outside, Esc, its button): back to what was under."""
        if self.view == "settings":
            self.view = self._under
            self._refresh()

    def show_advanced_settings(self) -> None:
        """The own-key notice's "open settings": the account page, its keys open."""
        self.open_settings()
        self.settings.show_advanced()

    def _change_game(self) -> None:
        self.frame.shell.set_drawer_open(False)   # as a row's click: the drawer does not stay open behind the picker
        self.game_pick_requested.emit()

    def _frame_texts(self) -> None:
        shell = self.frame.shell
        for key, _icon, text_key, _page in CHAT_ROWS:
            shell.set_destination_label(key, ui(self.lang, text_key))
        shell.set_destination_label("notes", ui(self.lang, "nav_notes"))
        self._account_row()
        shell.set_destination_label("build", ui(self.lang, "guide_button"))
        self.frame.close_button.setToolTip(ui(self.lang, "footer"))   # closing hides to the tray: said where one closes

    # ------------------------------------------------------------------ notes
    def _build_notes(self) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(20, 6, 20, 0)
        col.setSpacing(10)
        head = QHBoxLayout()
        self.n_title = _label(size=22, weight=600, heading=True)
        head.addWidget(self.n_title, 1)
        col.addLayout(head)
        self.n_status = _label(name="sub")
        self.n_status.setWordWrap(True)
        col.addWidget(self.n_status)
        # while the notes are on their way: the app's one working look (client/gui/working.py)
        # in the status line's place, at its size and colour
        self.n_working = WorkingLine(size=13, color=TEXT_2)
        self.n_working.hide()
        col.addWidget(self.n_working, 0, Qt.AlignmentFlag.AlignLeft)  # as wide as its words: the light stays on them
        self.n_scroll = QScrollArea()
        self.n_scroll.setWidgetResizable(True)
        self.n_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.n_list_host = QWidget()
        self.n_list = QVBoxLayout(self.n_list_host)
        self.n_list.setContentsMargins(0, 0, 6, 12)
        self.n_list.setSpacing(10)
        self.n_list.addStretch(1)
        self.n_scroll.setWidget(self.n_list_host)
        col.addWidget(self.n_scroll, 1)
        return page

    def _render_notes(self) -> None:
        L = self.lang
        self.n_title.setText(ui(L, "notes_title"))
        while self.n_list.count() > 1:  # keep the trailing stretch
            widget = self.n_list.takeAt(0).widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        loading = self.notes is None and not self.notes_error
        self.n_status.setVisible(not loading)
        self.n_working.setVisible(loading)
        self.n_working.set_text(ui(L, "notes_loading") if loading else "", loading)
        if self.notes_error:
            self.n_status.setText(ui(L, "notes_error"))
            return
        if loading:
            self.n_status.setText(ui(L, "notes_loading"))   # kept in step: the status line is what a reader of the window asks
            return
        if not self.notes:
            self.n_status.setText(ui(L, "notes_empty", note=self.keys["note"]))
            return
        self.n_status.setText(ui(L, "notes_count", n=len(self.notes)))
        for i, note in enumerate(self.notes):
            card = NoteCard(note, L)
            card.delete_requested.connect(self.note_delete_requested.emit)
            self.n_list.insertWidget(i, card)
        if self.view == "notes" and self._on_screen():
            QTimer.singleShot(0, self._teach_notes)  # after the cards are laid out: the hint right under the last one

    def _on_screen(self) -> bool:
        """The player can see the window."""
        return self.frame.isVisible()

    def _teach_notes(self) -> None:
        if self.view != "notes" or not self.notes or not self._on_screen():
            return
        self.n_list.activate()  # the cards' places now, not at the next paint
        last = self.n_list.itemAt(len(self.notes) - 1).widget() if self.n_list.count() > len(self.notes) else None
        top = last.geometry().bottom() + 1 + hints_mod.MARGIN if last is not None else None
        self.coach.show("note_recall", self.n_list_host, self.lang, top=top)

    # ------------------------------------------------------------------ hints and keys
    def _teach(self) -> None:
        """The home column's two hints (`ask_screen` the first time a game is known and Ombri is
        ready, then `pad_ask` when a controller combo is set), each once per run at most, the
        store keeping the budget across runs. In the frame they go along the bottom of the
        conversation, where the chat's own hints go, and only while it is what the player sees."""
        if self.frame_pages.currentIndex() != 0 or self.sheet.open:
            return   # under the settings sheet the conversation is not what the player reads
        shell = self.frame.shell
        if not self.frame.isVisible() or self.frame.isMinimized() or shell.drawer_open:
            return   # a hint nobody can see is not spent
        due = (("ask_screen", bool(self.game) and self.state == "idle"),
               ("pad_ask", bool(self.keys.get("pad"))))
        for hint_id, ready in due:
            if hint_id in self._taught or not ready:
                continue
            if not self.coach.should_show(hint_id):   # seen enough, or ticked off: the next one's turn
                self._taught.add(hint_id)
                continue
            keys = {"ask": self.keys["ask"], "pad": self.keys.get("pad") or ""}
            # a conversation under way: the chat's own way, which keeps its last row clear of the
            # hint; nothing asked yet: the same place, under the suggestions
            if self.chat._teach(hint_id, pad=keys["pad"]):
                self._taught.add(hint_id)
            elif self._room_under_suggestions() and self.coach.show(hint_id, self.chat.body, self.lang, backing=themes.page_bg(), **keys):
                self._taught.add(hint_id)
                self._loose_hint = hint_id   # on the empty chat: watched, see _keep_hint_clear
            return   # one at a time: the next waits for a later refresh

    def _keep_hint_clear(self) -> None:
        """A hint put under the suggestions goes when it would cover one (the window got smaller)
        or when a conversation takes the suggestions' place (the chat did not make room for it)."""
        if self._loose_hint and self.coach.strip(self._loose_hint) is None:
            self._loose_hint = ""
        if self._loose_hint and not self._room_under_suggestions():
            self.coach.hide(self._loose_hint)
            self._loose_hint = ""

    def _fit_foot(self) -> None:
        """On a short screen the sidebar has no room for everything: the foot's two lines about
        the keys step aside (the names of the keys first), before the game's head is squeezed.
        Each measure is taken on layouts brought up to date: left to Qt's next pass, the sidebar
        still gave its height from before the change, so both lines went where one was enough,
        and the head stayed squeezed until that pass (found flaky on a 464 px screen, 2026-12-24)."""
        foot, side = self.side_foot, self.frame.shell.sidebar

        def needed() -> int:
            for widget in (foot, side):
                if widget.layout() is not None:
                    widget.layout().activate()
            return side.minimumSizeHint().height()

        for line in (foot.keys, foot.hint):
            line.setVisible(True)
        for line in (foot.keys, foot.hint):
            if needed() <= self.frame.height():
                break
            line.setVisible(False)
        needed()   # the last change laid out now: the head is not seen squeezed meanwhile

    def _room_under_suggestions(self) -> bool:
        """Nothing asked yet, and the room under the suggestions takes a hint without covering one
        (a short or narrow window stacks them down to the question box: the hint then waits for
        the conversation, where the chat makes room for it)."""
        chat = self.chat
        if chat.visibleRegion().isEmpty() or chat.pages.currentIndex() != 0 or chat.body.currentWidget() is not chat.empty:
            return False
        # measured on layouts brought up to date: a window just resized still has its suggestions side by side
        # for one pass, and that passing measure was enough room for a hint the stacked ones then had no room for
        # (seen with Inter's narrower lines, 2026-12-25)
        chain, w = [], chat.empty
        while w is not None:
            chain.append(w)
            w = w.parentWidget()
        for w in reversed(chain):
            if w.layout() is not None:
                w.layout().activate()
        chat.empty._arrange()
        chat.empty.layout().activate()
        last = max((w.mapTo(chat.body, QPoint(0, w.height())).y() for w in chat.empty.suggestions if w.isVisible()), default=0)
        return chat.body.height() - last >= self.HINT_ROOM

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt's name
        # the build guide's keys (arrows, Home / End, 1-9, Esc): a key nothing in the frame took
        if obj is getattr(self, "frame", None):
            if event.type() == QEvent.Type.Resize:
                QTimer.singleShot(0, self._after_resize)   # once the frame has laid its pages out
            elif event.type() == QEvent.Type.KeyPress:
                shell = self.frame.shell
                if self.sheet.open and event.key() == Qt.Key.Key_Escape:
                    self.sheet.dismiss()   # Esc closes what is on top: the settings first
                    event.accept()
                    return True
                if shell.drawer_open and event.key() == Qt.Key.Key_Escape:
                    shell.set_drawer_open(False)   # Esc closes what is on top: the drawer, before the guide
                    event.accept()
                    return True
                if self.frame_pages.currentIndex() == 0 and not self.sheet.open and self.guide.active and self.guide.handle_key(event):
                    event.accept()
                    return True
        return False

    def _after_resize(self) -> None:
        self._fit_foot()
        self._keep_hint_clear()

    # ------------------------------------------------------------------ updates
    def _refresh(self) -> None:
        """Everything the window says, from its state. Runs on every message from the app."""
        if self.view not in VIEWS or (self.view == "notes" and not self.notes_enabled):
            self.view = "ombri"
        self.guide.set_game(self.game)
        shell = self.frame.shell
        if self.lang != self._frame_lang:   # this runs on every message from the app: name the rows only when it matters
            self._frame_lang = self.lang
            self._frame_texts()
        shell.set_destination_shown("notes", self.notes_enabled)
        shell.set_destination_shown("build", self.guide_enabled)
        self.side_head.set_game(self.lang, self.game)
        self.side_head.set_state(self.lang, self.state)
        self.side_foot.set_status(self.lang, self.conn, self.state, self.keys)
        self.side_foot.set_usage(self.lang, self.usage)
        self.chat.input.set_mode(self.lang, self.combo_enabled, self.combo_on)
        if self.view != "settings":
            self._under = self.view
        elif self._under == "notes" and not self.notes_enabled:
            self._under = "ombri"
        if self.view == "settings" and not self.sheet.open:
            self.coach.hide_all()   # a hint does not stay up, dimmed, under the sheet
        self.chat.covered = self.view == "settings"   # ...and none is spent there (chat_view._teach)
        self.sheet.set_open(self.view == "settings")
        self.frame.shell.backdrop.set_paused(self.view == "settings")   # dimmed under the sheet: it stands still (Harry, 2026-12-24)
        page = NOTES_PAGE if self._under == "notes" else CHAT_PAGE
        if not page and not self.game and not self._first_open_left:
            page = FIRST_OPEN_PAGE
            self.first_open.set_texts(self.lang, self.keys)
            self.first_open.set_status(self.lang, self.conn, self.state)
        arriving = page == FIRST_OPEN_PAGE and self.frame_pages.currentIndex() != page
        self.frame_pages.setCurrentIndex(page)
        if arriving and not self.sheet.open:
            self.first_open.chat.setFocus()   # Enter or Space goes on to the chat: its one button
        self._fit_foot()
        self._keep_hint_clear()
        self._teach()
        # on the first-open page no row is picked: none of them is what is shown
        shell.set_current("settings" if self.view == "settings" else None if page == FIRST_OPEN_PAGE
                          else "notes" if page == NOTES_PAGE else CHAT_ROWS[self.chat.pages.currentIndex()][0])

    def heard(self) -> None:
        """main.py heard the first word of a question by voice (speed step 4a, 2026-11-26): the
        take now waits on the silence, or on a second press of the key, which ends it at once.
        `ask_again` says so under the chat's "Ouvindo…" row. Gone the moment the state leaves
        "ouvindo" (see set_state)."""
        if self.state == "ouvindo":
            self.chat._teach("ask_again")

    def set_state(self, state: str) -> None:
        self.state = state
        self.chat.set_state(state)
        if state != "ouvindo":
            self.coach.hide("ask_again")  # the take ended: pressing the key now would interrupt, not send
        self._refresh()

    def set_connection(self, conn: str) -> None:
        self.conn = conn
        self.chat.set_connection(conn)
        if conn == "offline":
            self.chat.turn_failed()
        self._refresh()

    def set_game(self, name: str | None) -> None:
        if name:  # sticky, like the client's own active_game
            self.game = name
            themes.set_game(name)   # the game in front picks the theme, unless the player said otherwise ("Aparência")
            self.chat.set_game(name)
            self._refresh()

    def set_voice_level(self, level: float) -> None:
        self.chat.set_voice_level(level)

    def set_usage(self, count: int, cap: int) -> None:
        self.usage = (count, cap)
        self._refresh()

    def set_info(self, lang: str, voice_label: str, keys: dict) -> None:
        self.lang = lang if lang in UI else "pt"
        self.keys = {"ask": keys.get("ask", "F8"), "note": keys.get("note", "F6"), "pad": keys.get("pad")}
        self.chat.set_language(self.lang, self.keys)
        self._refresh()

    def set_features(self, features: list) -> None:
        names = {str(f) for f in features}
        self.combo_enabled = "combo" in names
        self.notes_enabled = "notes" in names
        self.guide_enabled = "build_guide" in names
        self.settings.set_share_available("share_questions" in names)
        self._refresh()  # drops the notes view when the feature is gone

    def set_combo(self, on: bool) -> None:
        self.combo_on = on is True
        self._refresh()

    def set_notes(self, items: list[dict], error: str = "") -> None:
        self.notes = [n for n in items if isinstance(n, dict)]
        self.notes_error = error
        self._render_notes()

    # ------------------------------------------------------------------ pages
    def open_notes(self) -> None:
        """The Notas row: show the page in its loading state and ask main.py."""
        if not self.notes_enabled:
            self._refresh()
            return
        self.view = "notes"
        self.notes, self.notes_error = None, ""
        self._render_notes()
        self._refresh()
        self.notes_requested.emit()

    def open_ombri(self) -> None:
        self.view = "ombri"
        self._refresh()

    def open_chat(self, tab: int | None = None) -> None:
        """The chat is always there: only its page is picked."""
        self.chat.show_page(0 if tab is None else tab)
        self._first_open_left = True
        self.open_ombri()   # leaves notes or settings for the chat; _refresh picks the row
        self.chat_toggled.emit(True)
        self.chat.input.edit.setFocus()

    def open_settings(self) -> None:
        """The account's row and the tray: the settings sheet over the window, with the values the
        file has right now, except that edits not saved yet are never thrown away by closing the
        sheet and opening it again. The app opening the chat (a build guide, the tray's undo)
        closes the sheet, and a click outside does: a reload there would lose their edits silently."""
        if self.view != "settings" and not self.settings.changes():
            self.settings.reload()
        self.frame.shell.set_drawer_open(False)   # the sheet is what is on top: no drawer left open over it
        self.view = "settings"
        self._refresh()

    # ------------------------------------------------------------------ the build guide
    def guide_message(self, msg: dict) -> None:
        """A `guide` message from main.py (the server's, or a REST click-open): the keeper
        applies it and the chat's live card shows it. A guide or its list opening brings the
        conversation up (owner 2026-12-01: everything visual is in the chat)."""
        self.guide.apply(msg)
        if str(msg.get("action") or "") in ("open", "list") and self.guide.active:
            self.open_chat(0)

    # ------------------------------------------------------------------ the brewing recipe
    def show_recipe(self, card: dict, icons: dict | None = None) -> None:
        """A `recipe` card from the server (main.py -> ui_process): in the chat's turn, for good.
        `icons` are the PNGs main.py already has; the rest arrive with `recipe_icons`."""
        if icons:
            recipe_strip.set_icons(icons)
        clean = recipe_strip.clean_recipe(card)
        if clean is not None:
            self.chat.set_recipe(clean)

    def recipe_icons(self, icons: dict) -> None:
        """Icons fetched after the recipe was shown: chips become icons in place."""
        if recipe_strip.set_icons(icons):
            self.chat.refresh_recipe_icons()

    # ------------------------------------------------------------------ chat
    def chat_question(self, text: str, game: str | None = None, turn_id: str = "") -> None:
        """A question starts a turn (asked by voice before any game, say): what follows is written
        in the chat, with cards that may wait for a click, so the first-open page gives way to it."""
        if not self._first_open_left:
            self._first_open_left = True
            self._refresh()
        self.chat.add_question(text, game, turn_id)
        self._keep_hint_clear()   # the suggestions are gone: a hint that sat under them goes with them

    def chat_answer(self, piece: str) -> None:
        self.chat.append_answer(piece)

    def chat_cards(self, cards: list) -> None:
        self.chat.set_cards(cards)

    # ------------------------------------------------------------------ window
    def show_and_raise(self) -> None:
        was_away = self.frame.isMinimized() or not self.frame.isVisible()
        if self.frame.isMinimized():   # back as it was before, maximized included
            self.frame.setWindowState(self.frame.windowState() & ~Qt.WindowState.WindowMinimized)
        if not self.frame.isVisible():
            self.frame.open()
        self.frame.raise_()
        self.frame.activateWindow()
        QTimer.singleShot(0, self._teach)   # a hint that waited while the window was away
        if was_away and self.news_panel is None:
            self.news_wanted.emit()   # only when the window opens, never while it is already up

    # ------------------------------------------------------------------ the news panel
    def show_news(self, card: dict, image: bytes | None) -> None:
        """One announcement over the window (client/gui/news_panel.py). One at a time: a second one
        while a panel is up is dropped, and nothing shows on a hidden window."""
        if self.news_panel is not None or not self.frame.isVisible() or not card.get("id"):
            return
        panel = NewsPanel(self.frame.shell, card, image, self.lang)
        self.news_panel = panel
        try_text = str(card.get("try_text") or "")
        action = card.get("action")
        again = card.get("again") is True

        def closed(news_id: str) -> None:
            self.news_panel = None
            self.news_seen.emit(news_id, again)

        def tried(news_id: str) -> None:
            closed(news_id)
            if action == "prefill" and try_text:
                self.open_chat()
                self.chat.input.fill(try_text)   # typed into the box; the player presses Enter
            elif action == "settings":
                self.open_settings()

        panel.dismissed.connect(closed)
        panel.tried.connect(tried)

    def _hide_to_tray(self) -> None:
        self.frame.hide()
        # it comes back on the chat, so the notes are read again at their next opening and the
        # settings show the file's values. Settings with unsaved edits stay up.
        if self.view == "notes" or (self.view == "settings" and not self.settings.changes()):
            self.open_ombri()
        self.hidden_to_tray.emit()
