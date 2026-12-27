"""client/gui/connections_panel.py - one service's row in Configurações > Conexões
(docs/plans/2026-12-10_music_connectors.md, phase 1).

Zero setup (owner, 2026-12-11): the row says what Ombri found and what to say;
nothing has to be filled in. Saved playlists sit behind a small "Adicionar uma
playlist", folded by default: each with its name (type over it to rename) and
"Remover", and the two fields that add another. Saved at once, only on this PC
(client/playlists_store.py): the plan card's "Salvar" is for the settings file,
and this isn't in it.
"""
from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QHBoxLayout, QLineEdit, QPushButton, QVBoxLayout, QWidget

from client import playlists_store
from client.gui.ui_texts import ui
from client.gui.widgets import ALERT, TEXT, TEXT_2, TEXT_3, _label
from client.gui.working import WorkingLine


def _small() -> QPushButton:
    b = QPushButton()
    b.setObjectName("small")
    b.setFixedHeight(34)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    return b


def read_mark(file: Path) -> list[tuple[QColor, QPainterPath]]:
    """The shapes of one of our SVGs (assets/services): absolute M, L, C and Z only. Qt's own SVG
    reader is not in the installed app (tools/build_installer.py leaves QtSvg out)."""
    out = []
    for color, d in re.findall(r'<path fill="(#\w{6})" d="([^"]+)"', file.read_text(encoding="utf-8")):
        path = QPainterPath()
        for op, rest in re.findall(r"([MLCZ])([^MLCZ]*)", d):
            n = [float(v) for v in rest.split()]
            {"M": path.moveTo, "L": path.lineTo, "C": path.cubicTo, "Z": path.closeSubpath}[op](*n)
        out.append((QColor(color), path))
    return out


class ServiceIcon(QWidget):
    """The service's own mark, drawn as shapes, so it is sharp at 150 % too."""

    def __init__(self, name: str) -> None:
        super().__init__()
        self.setFixedSize(28, 28)
        self._mark = read_mark(Path(__file__).parent / "assets" / "services" / f"{name}.svg")

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(self.width() / 24, self.height() / 24)
        for color, path in self._mark:
            p.fillPath(path, color)
        p.end()


class MoreButton(QPushButton):
    """"...": opens the rest of a service's row."""

    ripple_shape = (0, 8)

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(32, 32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)  # the focus ring is for the keyboard, not a click
        self.angle = 0.0  # SettingRow turns its chevron as it opens: here, open keeps the button lit

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(TEXT_2), 1) if self.hasFocus() else Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 22 if self.underMouse() or self.angle else 0))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(TEXT_2))
        for dx in (-5, 0, 5):
            p.drawEllipse(QPointF(16 + dx, 16), 1.6, 1.6)
        p.end()


class YouTubeBody(QWidget):
    """The in-game player's YouTube account and the music window's: two Edges, so two sign-ins, one button
    that opens them one after the other (client/video_player.py sign_in; sign_out empties both). The state is
    only whether videos play: Ombri never reads the profile to learn more, and says when it can't tell."""

    def __init__(self) -> None:
        super().__init__()
        self.lang = "pt"
        self.player = None  # client/video_player.py VideoPlayer (ui_process gives the pane's)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(8)
        self.line = _label(size=13, color=TEXT)
        self.private = _label(size=12, color=TEXT_3)
        self.sure = _label(size=13, color=ALERT)
        self.enter, self.out, self.yes, self.no = _small(), _small(), _small(), _small()
        row = QHBoxLayout()
        row.setSpacing(8)
        for b in (self.enter, self.out, self.yes, self.no):
            row.addWidget(b)
        row.addStretch(1)
        for w in (self.line, self.private, self.sure):
            w.setWordWrap(True)
            col.addWidget(w)
        self.working = WorkingLine(size=13, color=TEXT_2)  # in `line`'s place
        self.working.hide()
        col.insertWidget(0, self.working, 0, Qt.AlignmentFlag.AlignLeft)
        col.addLayout(row)
        self.enter.clicked.connect(self.sign_in)
        self.out.clicked.connect(lambda: self._ask(True))
        self.yes.clicked.connect(lambda: self._do("sign_out"))
        self.no.clicked.connect(lambda: self._ask(False))
        self.asking = False

    def state(self) -> str:
        return self.player.youtube_state() if self.player is not None else ""

    def signed_in(self) -> bool:
        return self.player is not None and self.player.signed_in()

    def shown(self) -> str:
        """The state whose words are shown. "new": a sign-in page was open, and nothing played since."""
        state = self.state()
        return "new" if state == "" and self.signed_in() else state

    def row_signs_in(self) -> bool:
        """"Sign in" is the next thing to do: on the row itself. Otherwise it waits behind "..."."""
        return self.shown() in ("wall", "")

    def _ask(self, on: bool) -> None:
        self.asking = on
        self.reload(self.lang)

    def _do(self, what: str) -> None:
        if self.player is not None:
            getattr(self.player, what)()
        self._ask(False)

    def sign_in(self) -> None:
        if self.player is not None:
            self.player.sign_in(music=True)
        self._ask(False)

    def reload(self, lang: str) -> None:
        self.lang = lang
        state = self.state()
        free = self.player is not None and state in ("plays", "wall", "")
        signed = self.signed_in()
        self.line.setText(ui(lang, f"conn_yt_{self.shown()}"))
        waiting = state == "closing"  # the player reopening
        self.line.setVisible(not waiting)
        self.working.setVisible(waiting)
        self.working.set_text(self.line.text() if waiting else "", waiting)
        self.private.setText(ui(lang, "conn_yt_private"))
        self.sure.setText(ui(lang, "conn_yt_sure"))
        for b, key in ((self.enter, "in"), (self.yes, "yes"), (self.no, "no")):
            b.setText(ui(lang, f"conn_yt_{key}"))
        self.out.setText(ui(lang, "conn_disconnect"))
        self.out.setEnabled(signed)  # nothing of the player's to forget until a sign-in page was open
        why = "" if signed else ui(lang, "conn_yt_out_off")
        self.out.setToolTip(why)
        self.out.setAccessibleDescription(why)
        asking = self.asking and free and signed
        self.private.setVisible(state in ("plays", "wall", "", "signing", "signing_music") and not asking)
        self.sure.setVisible(asking)
        self.yes.setVisible(asking)
        self.no.setVisible(asking)
        self.enter.setVisible(free and not self.row_signs_in() and not asking)
        self.out.setVisible(free and not asking)


class ServiceBody(QWidget):
    changed = Signal()  # a playlist was added, renamed or removed
    switched = Signal(bool)  # Spotify: "Disconnect" (False)

    def __init__(self, service: str) -> None:
        super().__init__()
        self.service = service
        self.lang = "pt"
        self.found = True  # Spotify's app on this PC (the settings panel says)
        self.connected = True  # ...and Ombri may command it (client/config.py load_spotify_connected)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(8)
        self.found_line = _label(size=13, color=TEXT)
        self.found_line.setWordWrap(True)
        col.addWidget(self.found_line)
        self.help = _label(size=13, color=TEXT_2)
        self.help.setWordWrap(True)
        col.addWidget(self.help)
        self.account = _label(size=12, color=TEXT_3)
        self.account.setWordWrap(True)
        self.off = _small()
        self.off.clicked.connect(lambda: self.switched.emit(False))
        if service == "spotify":  # the only one Ombri can leave alone: YouTube's is an account (YouTubeBody)
            col.addWidget(self.account)
            row = QHBoxLayout()
            row.addWidget(self.off)
            row.addStretch(1)
            col.addLayout(row)
        self.more = QPushButton()  # "Adicionar uma playlist": the optional part, folded
        self.more.setObjectName("textlink")
        self.more.setCursor(Qt.CursorShape.PointingHandCursor)
        self.more.clicked.connect(lambda: self.show_playlists(self.extra.isHidden()))
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(self.more)
        top.addStretch(1)
        col.addLayout(top)
        self.extra = QWidget()
        self.extra.hide()
        col.addWidget(self.extra)
        col = QVBoxLayout(self.extra)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(8)
        self.extra_help = _label(size=12, color=TEXT_3)
        self.extra_help.setWordWrap(True)
        col.addWidget(self.extra_help)
        self.list = QVBoxLayout()
        self.list.setSpacing(6)
        col.addLayout(self.list)
        self.name = QLineEdit()
        self.name.setMaxLength(playlists_store.NAME_CHARS)
        col.addWidget(self.name)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.link = QLineEdit()
        self.link.returnPressed.connect(self.add)
        row.addWidget(self.link, 1)
        self.add_btn = _small()
        self.add_btn.clicked.connect(self.add)
        row.addWidget(self.add_btn)
        col.addLayout(row)
        self.status = _label(size=12, color=TEXT_3)
        self.status.setWordWrap(True)
        self.status.hide()
        col.addWidget(self.status)
        self.rows: list[tuple[QLineEdit, QPushButton]] = []

    def items(self) -> list[dict]:
        return [i for i in playlists_store.load() if i["service"] == self.service]

    def show_playlists(self, on: bool) -> None:
        self.extra.setVisible(on)
        self._more_text()
        self.updateGeometry()

    def _more_text(self) -> None:
        # plain text: the app's font has no check marks or triangles
        n = len(self.items())
        if not self.extra.isHidden():
            self.more.setText(ui(self.lang, "conn_hide_playlists"))
        else:
            self.more.setText("+ " + (ui(self.lang, "conn_playlists", n=n) if n else ui(self.lang, "conn_add_playlist")))

    def reload(self, lang: str, found: bool | None = None) -> None:
        self.lang = lang
        if found is not None:
            self.found = found
        state = "off" if not self.connected else "found" if self.found else "web"
        self.found_line.setText(ui(lang, f"conn_{state}_{self.service}"))
        self.help.setText(ui(lang, "conn_say"))
        self.help.setVisible(self.service == "spotify" and self.connected)  # YouTube's line says it all
        if self.service == "spotify":
            self.account.setText(ui(lang, "conn_account_spotify"))
            self.off.setText(ui(lang, "conn_disconnect"))
            self.off.setVisible(self.connected)
        self.extra_help.setText(ui(lang, f"conn_playlist_help_{self.service}"))
        self.name.setPlaceholderText(ui(lang, "conn_name"))
        self.link.setPlaceholderText(ui(lang, "conn_link"))
        self.add_btn.setText(ui(lang, "conn_add"))
        self._say("")
        self._fill()
        self._more_text()

    def _fill(self) -> None:
        for field, _ in self.rows:
            field.blockSignals(True)  # losing the focus on its way out is not a rename
        while self.list.count():
            w = self.list.takeAt(0).widget()
            if w is not None:
                w.hide()
                w.deleteLater()
        self.rows = []
        for item in self.items():
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(8)
            field = QLineEdit(item["name"])
            field.setMaxLength(playlists_store.NAME_CHARS)
            field.setToolTip(ui(self.lang, "conn_rename_tip"))
            field.setAccessibleName(ui(self.lang, "conn_rename_tip"))
            field.setProperty("saved", item["name"])
            field.editingFinished.connect(lambda f=field: self._rename(f))
            h.addWidget(field, 1)
            gone = _small()
            gone.setText(ui(self.lang, "conn_remove"))
            gone.clicked.connect(lambda _=False, f=field: self._remove(f.property("saved")))
            h.addWidget(gone)
            self.list.addWidget(w)
            self.rows.append((field, gone))

    def _say(self, text: str, color: str = TEXT_3) -> None:
        self.status.setText(text)
        self.status.setStyleSheet(f"color: {color};")
        self.status.setVisible(bool(text))

    def _error(self, exc: playlists_store.PlaylistError) -> None:
        key = f"conn_err_link_{self.service}" if exc.code == "link" else f"conn_err_{exc.code}"
        self._say(ui(self.lang, key), ALERT)

    def say_not_saved(self) -> None:
        self._say(ui(self.lang, "conn_err_disk"), ALERT)

    def add(self) -> None:
        try:
            playlists_store.add(self.name.text(), self.link.text(), self.service)
        except playlists_store.PlaylistError as exc:
            self._error(exc)
            return
        said = " ".join(self.name.text().split())
        self.name.clear()
        self.link.clear()
        self._fill()
        self._more_text()
        self._say(ui(self.lang, "conn_added", name=said))
        self.changed.emit()

    def _rename(self, field: QLineEdit) -> None:
        # in place: the click that took the focus may be on this row's own "Remover"
        old = field.property("saved")
        new = " ".join(field.text().split())
        if new == old:
            return
        try:
            playlists_store.rename(old, new)
        except playlists_store.PlaylistError as exc:
            field.blockSignals(True)  # back to the saved name, without another rename
            field.setText(old)
            field.blockSignals(False)
            self._error(exc)
            return
        field.setProperty("saved", new)
        self._say("")
        self.changed.emit()

    def _remove(self, name: str) -> None:
        try:
            playlists_store.remove(name)
        except playlists_store.PlaylistError as exc:
            self._error(exc)
            return
        self._say("")
        self._fill()
        self._more_text()
        self.changed.emit()
