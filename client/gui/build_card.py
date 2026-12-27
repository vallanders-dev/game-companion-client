"""client/gui/build_card.py - the build guide as one live card in the chat.

Owner 2026-12-01 (picked "A" of three mock-ups): the main window shows no
pane; everything visual Ombri shows lives in the chat, like Claude Code's own
chat. While a guide is open (or its list of builds), this card sits pinned
between the conversation and the input box and changes in place at every
layer: the build's name, "3 / 8" and a progress bar, the owner's real
screenshot of the step (the layer grid when the step has none), the step's
hint, this layer's materials, and back / next / close. The list page shows
the builds to click.

Pure view: the state is `build_pane.GuideKeeper`'s (one state, shared with
the in-game pane); the card only reads it on `view_changed` and calls its
`step` / `close_guide` / `request_open`.
"""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QFrame, QHBoxLayout, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from client.gui.plain import PlainLabel
from client.gui import motion
from client.gui.build_pane import (ASSETS, LayerGrid, GuideKeeper, _alpha, _BuildRow, _ElideLabel, block_colors,
                                   fit_icon)
from client.gui.fonts import HEADING_FAMILY
from client.gui.progress import DotBar
from client.gui.ui_texts import ui
from client.gui import themes, tokens
from client.gui.widgets import ALERT, TEXT, TEXT_2, TEXT_3, _label
from client.gui.working import WorkingLine

FILL = tokens.PANEL      # the chat's panel colour
SHOT_H = 150            # the step's picture, cropped to the card's width
MAX_ROWS = 3            # materials shown; the rest are said by voice ("quanto falta de vidro?")
ROW_H = 26
ICON = 18


class _CoverShot(QWidget):
    """The step's screenshot, cropped to fill the card's width at SHOT_H."""

    RADIUS = 12

    def __init__(self) -> None:
        super().__init__()
        self.image = QImage()
        self._scaled: QPixmap | None = None
        self._for = QSize()
        self.setFixedHeight(SHOT_H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_image(self, image: QImage | None) -> None:
        self.image = image if image is not None else QImage()
        self._scaled = None
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        if self.image.isNull():
            return
        box = self.rect()
        if self._scaled is None or self._for != box.size():
            self._scaled = QPixmap.fromImage(self.image.scaled(
                box.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation))
            self._for = box.size()
        pm = self._scaled
        sx, sy = (pm.width() - box.width()) // 2, (pm.height() - box.height()) // 2
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(box), self.RADIUS, self.RADIUS)
        p.setClipPath(path)
        p.drawPixmap(box, pm, box.translated(sx, sy))
        p.setClipping(False)
        p.setPen(QPen(_alpha("#FFFFFF", 0.10), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(box).adjusted(0.5, 0.5, -0.5, -0.5), self.RADIUS, self.RADIUS)
        p.end()


class _Row(QWidget):
    """One material: icon (or colour), name, this layer's count, what is left."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(ROW_H)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.icon = PlainLabel()
        self.icon.setFixedSize(ICON, ICON)
        self.icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self.icon)
        self.name = _ElideLabel(13, 400)
        row.addWidget(self.name, 1)
        self.here = _label()
        themes.styled(self.here, lambda: f"font-size: 13px; font-weight: 700; color: {tokens.ACCENT};")
        row.addWidget(self.here)
        self.left = _label(size=12, color=TEXT_3)
        self.left.setMinimumWidth(96)
        self.left.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.left)

    def set_material(self, m: dict, color: QColor, lang: str) -> None:
        here, left, total = int(m.get("layer") or 0), int(m.get("left") or 0), int(m.get("total") or 0)
        self.name.set_full(str(m.get("name") or m.get("block") or m.get("char") or ""))
        self.here.setText(str(here))
        self.left.setText(ui(lang, "guide_all_placed", total=total) if left <= 0
                          else ui(lang, "guide_left", left=left, total=total))
        icon = ASSETS.icon(str(m.get("block") or ""))
        if icon is not None:
            self.icon.setStyleSheet("background: transparent; border: none;")
            self.icon.setPixmap(fit_icon(icon, ICON, self.devicePixelRatioF()))
        else:
            self.icon.setPixmap(QPixmap())
            self.icon.setStyleSheet(f"background: {color.name()}; border-radius: 4px; margin: 3px;")


def _button(text: str, primary: bool = False, square: bool = False) -> QPushButton:
    b = QPushButton(text)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setFixedHeight(38)
    if square:
        b.setFixedWidth(42)
    def css() -> str:   # the main button takes the theme's colour (client/gui/themes.py)
        fg, bg, hover = ((tokens.ACCENT_INK, tokens.ACCENT, QColor(tokens.ACCENT).lighter(112).name()) if primary
                         else (TEXT if not square else TEXT_2, "#262A33", "#30343E"))
        return (f"QPushButton {{ font-size: 13px; font-weight: 700; color: {fg}; background: {bg};"
                f" border: none; border-radius: 10px; padding: 0 12px; }}"
                f" QPushButton:hover {{ background: {hover}; }}"
                f" QPushButton:disabled {{ color: {TEXT_3}; background: #1E2128; }}")
    themes.styled(b, css) if primary else b.setStyleSheet(css())
    return b


class BuildCard(QFrame):
    """The live card. `follow(keeper)` once; it redraws itself from then on."""

    shown = Signal(bool)  # the card appeared / went away: the chat gives it the suggestions' room

    def __init__(self) -> None:
        super().__init__()
        self.lang = "pt"
        self.keys = {"ask": "F8"}
        self.keeper: GuideKeeper | None = None
        self._colors: dict = {}
        self._build_for: object = None
        self._flash = 0.0
        # Fixed height: the card keeps all of it; the conversation above shrinks and scrolls
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        col = QVBoxLayout(self)
        col.setContentsMargins(14, 12, 14, 12)
        col.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(10)
        names = QVBoxLayout()
        names.setSpacing(0)
        self.caps = _label(size=10, weight=700, color=TEXT_2)
        self.title = _ElideLabel(17, 700)
        self.title.setStyleSheet(f'font-family: "{HEADING_FAMILY}"; font-size: 17px; font-weight: 700; color: {TEXT};')
        names.addWidget(self.caps)
        names.addWidget(self.title)
        top.addLayout(names, 1)
        self.number = PlainLabel()
        self.number.setTextFormat(Qt.TextFormat.RichText)
        themes.styled(self.number, lambda: f"color: {tokens.ACCENT};")   # the layer's number: the theme's colour, now
        top.addWidget(self.number, 0, Qt.AlignmentFlag.AlignBottom)
        self.close_btn = _button("×", square=True)
        self.close_btn.clicked.connect(lambda: self.keeper and self.keeper.close_guide(False))
        top.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        col.addLayout(top)

        self.progress = DotBar("small")   # the one progress bar, cut in a piece per layer (progress.py)
        col.addWidget(self.progress)
        self.shot = _CoverShot()
        col.addWidget(self.shot)
        self.grid = LayerGrid()
        col.addWidget(self.grid, 0, Qt.AlignmentFlag.AlignHCenter)
        self.hint = _label(size=13, color=TEXT_2)
        self.hint.setWordWrap(True)
        col.addWidget(self.hint)
        self.rows = [_Row() for _ in range(MAX_ROWS)]
        for r in self.rows:
            col.addWidget(r)
        self.more = _label(size=12, color=TEXT_3)
        col.addWidget(self.more)

        self.list_host = QWidget()
        lc = QVBoxLayout(self.list_host)
        lc.setContentsMargins(0, 0, 0, 0)
        lc.setSpacing(6)
        self.list_col = lc
        col.addWidget(self.list_host)
        self.status = _label(size=12, color=TEXT_2)
        self.status.setWordWrap(True)
        col.addWidget(self.status)
        # a build on its way: the app's one working look, in the status line's place
        self.working = WorkingLine(size=12, color=TEXT_2)
        self.working.hide()
        col.addWidget(self.working, 0, Qt.AlignmentFlag.AlignLeft)  # as wide as its words: the light stays on them

        nav = QHBoxLayout()
        nav.setSpacing(8)
        self.back_btn = _button("")
        self.back_btn.clicked.connect(lambda: self.keeper and self.keeper.step(-1))
        self.next_btn = _button("", primary=True)
        self.next_btn.clicked.connect(lambda: self.keeper and self.keeper.step(1))
        nav.addWidget(self.back_btn, 1)
        nav.addWidget(self.next_btn, 2)
        self.nav = QWidget()
        self.nav.setLayout(nav)
        nav.setContentsMargins(0, 2, 0, 0)
        col.addWidget(self.nav)
        self.voice = _label(size=11, color=TEXT_3)
        self.voice.setWordWrap(True)
        col.addWidget(self.voice)
        self.hide()

    # ---- wiring ---------------------------------------------------------
    def follow(self, keeper: GuideKeeper) -> None:
        self.keeper = keeper
        keeper.view_changed.connect(self.render)
        keeper.spoken.connect(self.pulse)
        self.render()

    def set_language(self, lang: str, keys: dict) -> None:
        self.lang, self.keys = lang, dict(keys)
        self.render()

    # ---- drawing --------------------------------------------------------
    def render(self) -> None:
        k = self.keeper
        if k is None or not k.active:
            self._set_status("")
            if not self.isHidden():
                self.hide()
                self.shown.emit(False)
            return
        L = self.lang
        building = k.build is not None
        self.caps.setText(ui(L, "guide_caps"))
        for w in (self.progress, self.hint, self.more, self.nav):
            w.setVisible(building)
        self.list_host.setVisible(not building)
        if building:
            self._render_build(k)
        else:
            self._render_list(k)
        self.voice.setText(ui(L, "guide_voice_hint", ask=self.keys.get("ask", "F8")) if building
                           else ui(L, "guide_list_hint", ask=self.keys.get("ask", "F8")))
        if self.isHidden():
            self.show()
            motion.fade_in(self, ms=motion.SMALL, rise=0)
            self.shown.emit(True)
        # all of its content, always: the chat's layout would squeeze it otherwise
        lay = self.layout()
        lay.activate()
        width = self.width() if self.width() > 100 else 444
        self.setFixedHeight(lay.totalHeightForWidth(width) if lay.hasHeightForWidth() else lay.sizeHint().height())

    def _set_status(self, text: str, waiting: bool = False) -> None:
        """The line under the list. While waiting the working line shows it; `status` keeps the words."""
        self.status.setText(text)
        self.status.setVisible(bool(text) and not waiting)
        self.working.setVisible(waiting)
        self.working.set_text(text if waiting else "", waiting)

    def _render_build(self, k: GuideKeeper) -> None:
        L = self.lang
        if self._build_for is not k.build:
            self._build_for = k.build
            self._colors = block_colors((k.build or {}).get("palette") or {})
            self.grid.set_build(k.build or {}, 300, L)
            # no taller than the picture it stands in for: a tall grid pushed the card over the input
            g = self.grid
            if g._rows * g._cell + 16 > SHOT_H:
                cell = max(4, (SHOT_H - 16) // max(1, g._rows))  # a deep build (19 rows) gets cells under 8 px here
                g.set_build(k.build or {}, 16 + g._cols * cell, L, min_cell=cell)
        self.title.set_full(k.name)
        self.number.setText(f"<span style='font-family:\"{HEADING_FAMILY}\"; font-size:26px; font-weight:700;'>"
                            f"{k.layer}</span>"
                            f"<span style='font-family:\"{HEADING_FAMILY}\"; font-size:15px; color:{TEXT_2}'>"
                            f" / {k.total}</span>")
        self.progress.set_steps(k.layer, k.total)
        self.progress.setAccessibleName(f"{k.layer} / {k.total}")
        shot = k.shot()
        has_shot = shot is not None and not shot.isNull()
        self.shot.set_image(shot if has_shot else None)
        self.shot.setVisible(has_shot)
        self.grid.setVisible(not has_shot)
        if not has_shot:
            self.grid.set_layer(k.layer, animate=True)
        hint = k.hint()
        self.hint.setText(hint)
        self.hint.setVisible(bool(hint))
        rows = [m for m in k.materials() if int(m.get("layer") or 0) > 0] or k.materials()[:1]
        for i, r in enumerate(self.rows):
            if i < len(rows):
                m = rows[i]
                r.set_material(m, self._colors.get(str(m.get("char")), QColor(TEXT_3)), L)
                r.show()
            else:
                r.hide()
        extra = len(rows) - MAX_ROWS
        self.more.setText(f"+{extra}" if extra > 0 else "")
        self.more.setVisible(extra > 0)
        self.back_btn.setText("‹  " + ui(L, "guide_back"))
        self.back_btn.setEnabled(k.layer > 1)
        self.next_btn.setText(ui(L, "guide_finish" if k.layer >= k.total else "guide_next") + "  ›")
        self.close_btn.setToolTip(ui(L, "guide_close"))
        self._set_status(k.error)

    def _render_list(self, k: GuideKeeper) -> None:
        L = self.lang
        self._build_for = None
        self.title.set_full(ui(L, "guide_list_title"))
        self.number.setText("")
        self.shot.hide()
        self.grid.hide()
        for r in self.rows:
            r.hide()
        while self.list_col.count():
            item = self.list_col.takeAt(0)
            row = item.widget()
            if row is not None:  # (item.widget() is None once the row has no parent)
                row.setParent(None)
                row.deleteLater()
        for b in k.builds:
            row = _BuildRow(b, L)
            row.clicked.connect(lambda _=False, gid=row.guide_id: k.request_open(gid))
            self.list_col.addWidget(row)
            row.show()  # counted in the card's height now: a click redraws the list, and the card shrank over it
        if k.error:
            text = ui(L, "guide_list_error", error=k.error)
        elif k.loading:
            text = ui(L, "guide_loading")
        elif not k.builds:
            text = ui(L, "guide_list_empty", game=k.game) if k.game else ui(L, "guide_list_empty_nogame")
        else:
            text = ""
        self._set_status(text, waiting=bool(k.loading and not k.error))
        self.close_btn.setToolTip(ui(L, "guide_close"))

    def refresh(self) -> None:
        """Icons or a shot landed (the keeper says so through view_changed too)."""
        self.render()

    def pulse(self) -> None:
        """A voice command moved the guide: the card's rim glows coral once."""
        def step(v: float) -> None:
            self._flash = v
            self.update()
        motion.tween(self, 1.0, 0.0, motion.FLASH, step)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setBrush(QBrush(QColor(FILL)))
        rim = QColor(tokens.ACCENT)
        rim.setAlphaF(0.30 + 0.55 * self._flash)
        p.setPen(QPen(rim, 1.0 + self._flash))
        p.drawRoundedRect(rect, 14, 14)
        p.end()
