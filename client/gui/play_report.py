"""client/gui/play_report.py — the play report card in the chat (painting.md §3,
after the owner's "storage scanner" reference, 2026-12-02).

One wide dotted bar split into a segment per game (its share of the
player's fullest week, or fullest 30 days, in the last two months), a
three-line header, a legend grid and a footer with one action. The numbers
come from client/play_history.py's daily log (what Ombri saw in front, per
day) and are drawn here, on this PC. This module sends nothing and writes
nothing itself: `fetch(days)` and `hide(name)` are given by the caller
(chat_view -> play_history.period_report / hide_game).

Motion: the segments grow to their widths (an ease toward the target each
frame), the big number counts up (900 ms, ease-out); hovering a segment or a
legend item dims the others to 28 % and the header follows that game; a
click selects it for the footer; "Esconder" turns the game's dots into
particles that drift up and fade, the segments right of it slide left, the
counter counts down. The frame timer stops once everything has settled
(the dots' slow twinkle runs only while the card is on screen).
"""
from __future__ import annotations

import math
import random
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from client.gui import motion
from client.gui.ui_texts import ui
from client.gui.widgets import TEXT, TEXT_2, TEXT_3, _label, set_chevron

PITCH, DOT, BAR_H = 4.2, 1.1, 64
CARD_FILL = "#141519"
HAIR = QColor(255, 255, 255, 18)
COLORS = ("#FF6B4A", "#5B7CFF", "#E25DD0", "#3FC6A8", "#F5B841")
OTHERS = "#8A919E"
DIM = 0.28
COUNT_MS = 900
EASE = 0.16


def fmt_minutes(m: float) -> str:
    """95 -> "1 h 35", 120 -> "2 h", 40 -> "40 min"."""
    m = int(round(m))
    h, rest = divmod(m, 60)
    if not h:
        return f"{rest} min"
    return f"{h} h {rest:02d}" if rest else f"{h} h"


def _dot_field(p: QPainter, r: QRectF, color: QColor, alpha: float = 1.0, twinkle: float | None = None) -> None:
    """Dots on a PITCH grid filling `r` (clipped by the caller)."""
    y = r.top() + PITCH / 2
    row = 0
    while y < r.bottom():
        x = r.left() + PITCH / 2
        col = 0
        while x < r.right():
            c = QColor(color)
            a = alpha
            if twinkle is not None:  # a slow shimmer: each dot's own phase
                a *= 0.55 + 0.45 * (0.5 + 0.5 * math.sin(twinkle * 1.3 + (row * 7 + col * 13) % 29))
            c.setAlphaF(max(0.0, min(1.0, c.alphaF() * a)))
            p.fillRect(QRectF(x - DOT / 2, y - DOT / 2, DOT, DOT), c)
            x += PITCH
            col += 1
        y += PITCH
        row += 1


class _Particle:
    __slots__ = ("x", "y", "vx", "vy", "life", "age", "color")

    def __init__(self, x: float, y: float, color: QColor) -> None:
        self.x, self.y, self.color = x, y, color
        self.vx = random.uniform(-0.25, 0.25)
        self.vy = random.uniform(-1.1, -0.35)
        self.life = random.uniform(0.6, 1.2) * 60  # frames
        self.age = 0.0

    def step(self) -> bool:
        self.age += 1
        self.x += self.vx
        self.y += self.vy
        self.vy *= 0.985
        return self.age < self.life

    def paint(self, p: QPainter) -> None:
        c = QColor(self.color)
        c.setAlphaF(max(0.0, 1.0 - self.age / self.life))
        p.fillRect(QRectF(self.x - 0.7, self.y - 0.7, 1.4, 1.4), c)


class ReportBar(QWidget):
    """The dotted bar. Owned by PlayReport, which feeds it."""

    hovered = Signal(int)   # a segment's index, -1 off them
    clicked = Signal(int)

    def __init__(self, report: "PlayReport") -> None:
        super().__init__()
        self.report = report
        self.setFixedHeight(BAR_H)
        self.setMouseTracking(True)

    def seg_rects(self) -> list[QRectF]:
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        out, x = [], r.left()
        for w in self.report.widths:
            out.append(QRectF(x, r.top(), w, r.height()))
            x += w
        return out

    def _index_at(self, x: float, y: float) -> int:
        for i, seg in enumerate(self.seg_rects()):
            if seg.width() >= 1 and seg.contains(QPointF(x, y)):
                return i
        return -1

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        self.hovered.emit(self._index_at(event.position().x(), event.position().y()))

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.hovered.emit(-1)
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            i = self._index_at(event.position().x(), event.position().y())
            if i >= 0:
                self.clicked.emit(i)

    def paintEvent(self, event) -> None:  # noqa: N802
        rep = self.report
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        frame = QPainterPath()
        frame.addRoundedRect(r, 8, 8)
        p.save()
        p.setClipPath(frame)
        _dot_field(p, r, QColor(255, 255, 255, 30))          # the empty part: what's left to the peak
        t = rep.twinkle_t()
        for i, seg in enumerate(self.seg_rects()):
            g = rep.games[i]
            if seg.width() < 0.5:
                continue
            dim = rep.hover >= 0 and rep.hover != i
            a = DIM if dim else 1.0
            inner = seg.adjusted(1, 1, -1, -1)
            if inner.width() < 1:
                continue
            col = QColor(g["color"])
            clip = QPainterPath()
            clip.addRoundedRect(inner, 6, 6)
            p.save()
            p.setClipPath(clip)
            p.fillRect(inner, QColor(15, 16, 20))           # the empty dots stop at the segment
            tint = QColor(col)
            tint.setAlphaF(0.10 * a)
            p.fillRect(inner, tint)
            _dot_field(p, inner, col, alpha=a, twinkle=t)
            p.restore()
            if not dim:  # the glow: a wider stroke at 25 % (Qt has no shadowBlur)
                glow = QColor(col)
                glow.setAlphaF(0.25)
                p.setPen(QPen(glow, 3.2))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(inner, 6, 6)
            edge = QColor(col)
            edge.setAlphaF(0.85 * a)
            p.setPen(QPen(edge, 1.2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(inner, 6, 6)
        for pt in rep.parts:
            pt.paint(p)
        p.restore()
        p.setPen(QPen(HAIR, 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(r, 8, 8)
        p.end()


class _Swatch(QWidget):
    """A 14 px tinted square with a coloured hairline (the game's icon later)."""

    def __init__(self, color: str) -> None:
        super().__init__()
        self.color = color
        self.alpha = 1.0
        self.setFixedSize(14, 14)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QColor(self.color)
        fill = QColor(c)
        fill.setAlphaF(0.18 * self.alpha)
        c.setAlphaF(0.9 * self.alpha)
        p.setPen(QPen(c, 1))
        p.setBrush(fill)
        p.drawRoundedRect(QRectF(0.5, 0.5, 13, 13), 3.5, 3.5)
        p.end()


class _LegendItem(QWidget):
    entered = Signal(int)
    left = Signal()
    clicked = Signal(int)

    def __init__(self, index: int, name: str, minutes: int, color: str) -> None:
        super().__init__()
        self.index = index
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 3, 0, 3)
        row.setSpacing(8)
        self.swatch = _Swatch(color)
        row.addWidget(self.swatch)
        self.name = _label(name, size=12, color=TEXT)
        row.addWidget(self.name, 1)
        self.hours = _label(fmt_minutes(minutes), size=12, color=TEXT_3)
        row.addWidget(self.hours)

    def set_dim(self, dim: bool) -> None:
        self.swatch.alpha = DIM if dim else 1.0
        self.swatch.update()
        self.name.setStyleSheet(f"font-size: 12px; color: {TEXT_3 if dim else TEXT};")

    def enterEvent(self, event) -> None:  # noqa: N802
        self.entered.emit(self.index)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.left.emit()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.index)


class PlayReport(QWidget):
    """The card. `fetch(days)` -> play_history.period_report's dict; `hide(name)`
    -> True when the game left the report (only the hidden list is written)."""

    hidden = Signal(str)

    def __init__(self, lang: str, fetch, hide, days: int = 7) -> None:
        super().__init__()
        self.lang = lang
        self.fetch = fetch
        self.hide_fn = hide
        self.days = days
        self.games: list[dict] = []
        self.widths: list[float] = []
        self.peak = 1
        self.played = 0
        self.hover = -1
        self.sel = 0
        self.parts: list[_Particle] = []
        self.shown_minutes = 0.0       # the big number, counting
        self._count_from = 0.0
        self._count_to = 0.0
        self._count_t0 = 0.0
        self._t0 = time.monotonic()
        self.clock = QTimer(self)
        self.clock.setTimerType(Qt.TimerType.PreciseTimer)
        self.clock.setInterval(16)
        self.clock.timeout.connect(self._tick)

        col = QVBoxLayout(self)
        col.setContentsMargins(16, 16, 16, 14)
        col.setSpacing(12)
        head = QHBoxLayout()
        head.setSpacing(8)
        left = QVBoxLayout()
        left.setSpacing(2)
        big_row = QHBoxLayout()
        big_row.setSpacing(6)
        self.big = _label("", size=22, weight=700)
        big_row.addWidget(self.big, 0, Qt.AlignmentFlag.AlignBottom)
        self.of = _label("", size=12, color=TEXT_3)
        big_row.addWidget(self.of, 0, Qt.AlignmentFlag.AlignBottom)
        big_row.addStretch(1)
        left.addLayout(big_row)
        self.avail = _label("", size=12, color=TEXT_2)
        self.avail.setWordWrap(True)
        left.addWidget(self.avail)
        head.addLayout(left, 1)
        right = QVBoxLayout()
        right.setSpacing(4)
        self.rescan = self._ghost("rescan")
        self.rescan.clicked.connect(self.refresh)
        self.period = self._ghost("period")
        self.period.clicked.connect(self.toggle_period)
        right.addWidget(self.rescan, 0, Qt.AlignmentFlag.AlignRight)
        right.addWidget(self.period, 0, Qt.AlignmentFlag.AlignRight)
        head.addLayout(right)
        col.addLayout(head)
        self.bar = ReportBar(self)
        self.bar.hovered.connect(self.set_hover)
        self.bar.clicked.connect(self.select)
        col.addWidget(self.bar)
        self.legend_host = QWidget()
        self.legend = QGridLayout(self.legend_host)
        self.legend.setContentsMargins(0, 0, 0, 0)
        self.legend.setHorizontalSpacing(16)
        self.legend.setVerticalSpacing(2)
        col.addWidget(self.legend_host)
        self.foot = QWidget()
        f = QHBoxLayout(self.foot)
        f.setContentsMargins(0, 10, 0, 0)
        f.setSpacing(8)
        self.foot_swatch = _Swatch(COLORS[0])
        f.addWidget(self.foot_swatch)
        self.foot_text = QLabel()
        self.foot_text.setTextFormat(Qt.TextFormat.RichText)
        self.foot_text.setWordWrap(True)
        self.foot_text.setStyleSheet(f"font-size: 12px; color: {TEXT_2};")
        f.addWidget(self.foot_text, 1)
        self.hide_btn = QPushButton()
        self.hide_btn.setObjectName("small")
        self.hide_btn.setFixedHeight(28)
        self.hide_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hide_btn.clicked.connect(lambda: self.hide_game(self.sel))
        f.addWidget(self.hide_btn)
        col.addWidget(self.foot)
        self.empty = _label("", size=12, color=TEXT_3)
        self.empty.setWordWrap(True)
        self.empty.hide()
        col.addWidget(self.empty)
        self.load(animate=True)

    def _ghost(self, key: str) -> QPushButton:
        b = QPushButton()
        b.setObjectName("textlink")
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        return b

    # ------------------------------------------------------------------ data
    def load(self, animate: bool = True) -> None:
        data = self.fetch(self.days) or {}
        self.played = int(data.get("played") or 0)
        self.peak = max(1, int(data.get("peak") or 0), self.played)
        self.games = []
        for i, g in enumerate(data.get("games") or []):
            named = g.get("name")
            self.games.append({"name": named or ui(self.lang, "report_others"), "real": named,
                               "minutes": int(g.get("minutes") or 0), "hidden": False,
                               "color": COLORS[i % len(COLORS)] if named else OTHERS})
        self.widths = [0.0 if animate and motion.enabled() else self._target(i) for i in range(len(self.games))]
        self.hover = -1
        self.sel = next((i for i, g in enumerate(self.games) if g["real"]), 0)
        self._count(0.0 if animate else float(self.played), float(self.played))
        self._rebuild_legend()
        self._texts()
        self._kick()

    def refresh(self) -> None:
        """"Atualizar": the numbers again from the log."""
        self.load(animate=True)

    def toggle_period(self) -> None:
        self.days = 30 if self.days == 7 else 7
        self.load(animate=True)

    def total(self) -> int:
        return sum(g["minutes"] for g in self.games if not g["hidden"])

    def _target(self, i: int) -> float:
        g = self.games[i]
        if g["hidden"]:
            return 0.0
        return g["minutes"] / self.peak * max(1.0, self.bar.width() - 1.0)

    # ------------------------------------------------------------------ motion
    def twinkle_t(self) -> float | None:
        return (time.monotonic() - self._t0) if motion.enabled() else None

    def _count(self, start: float, end: float) -> None:
        self._count_from, self._count_to = start, end
        self._count_t0 = time.monotonic()
        self.shown_minutes = start if motion.enabled() else end

    def _kick(self) -> None:
        if motion.enabled():
            if not self.clock.isActive():
                self.clock.start()
        else:
            self.widths = [self._target(i) for i in range(len(self.games))]
            self.shown_minutes = self._count_to
            self.parts = []
            self._texts()
        self.bar.update()

    def settled(self) -> bool:
        return (not self.parts and abs(self.shown_minutes - self._count_to) < 0.5
                and all(abs(w - self._target(i)) < 0.5 for i, w in enumerate(self.widths)))

    def _tick(self) -> None:
        for i in range(len(self.widths)):
            self.widths[i] += (self._target(i) - self.widths[i]) * EASE
        k = min(1.0, (time.monotonic() - self._count_t0) * 1000.0 / COUNT_MS)
        k = 1 - (1 - k) ** 3
        self.shown_minutes = self._count_from + (self._count_to - self._count_from) * k
        self.parts = [pt for pt in self.parts if pt.step()]
        if self.hover < 0:
            self.big.setText(fmt_minutes(self.shown_minutes))
        if self.settled() and (motion.quiet(self) or not self.isVisible()):
            self.clock.stop()  # the twinkle waits for the next show
        elif self.settled():
            self.clock.setInterval(100)  # only the twinkle left: 10 fps is plenty
        else:
            self.clock.setInterval(16)
        self.bar.update()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._kick()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if not self.clock.isActive():
            self.widths = [self._target(i) for i in range(len(self.games))]

    # ------------------------------------------------------------------ hover, select, hide
    def set_hover(self, i: int) -> None:
        if i >= 0 and (i >= len(self.games) or self.games[i]["hidden"]):
            i = -1
        if i == self.hover:
            return
        self.hover = i
        for item in self.legend_host.findChildren(_LegendItem):
            item.set_dim(i >= 0 and item.index != i)
        self._texts()
        self.bar.update()

    def select(self, i: int) -> None:
        if 0 <= i < len(self.games) and not self.games[i]["hidden"]:
            self.sel = i
            self._texts()

    def hide_game(self, i: int) -> bool:
        """"Esconder": the game's dots go up as particles, the rest close the
        gap, the counter counts down. Only the hidden list is written."""
        if not (0 <= i < len(self.games)) or self.games[i]["hidden"] or not self.games[i]["real"]:
            return False
        g = self.games[i]
        if not self.hide_fn(g["real"]):
            return False
        before = self.total()
        seg = self.bar.seg_rects()[i] if i < len(self.bar.seg_rects()) else QRectF()
        if motion.enabled() and seg.width() > 1:
            col = QColor(g["color"])
            y = seg.top() + PITCH / 2
            while y < seg.bottom():
                x = seg.left() + PITCH / 2
                while x < seg.right():
                    if random.random() < 0.55:
                        self.parts.append(_Particle(x, y, col))
                    x += PITCH
                y += PITCH
        g["hidden"] = True
        self.hover = -1
        self._count(float(before), float(self.total()))
        self.sel = next((j for j, x in enumerate(self.games) if not x["hidden"] and x["real"]), -1)
        self._rebuild_legend()
        self._texts()
        self.hidden.emit(g["real"])
        self._kick()
        return True

    # ------------------------------------------------------------------ texts
    def _rebuild_legend(self) -> None:
        while self.legend.count():
            w = self.legend.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        n = 0
        for i, g in enumerate(self.games):
            if g["hidden"]:
                continue
            item = _LegendItem(i, g["name"], g["minutes"], g["color"])
            item.entered.connect(self.set_hover)
            item.left.connect(lambda: self.set_hover(-1))
            item.clicked.connect(self.select)
            self.legend.addWidget(item, n // 2, n % 2)
            n += 1

    def _texts(self) -> None:
        L = self.lang
        has = any(not g["hidden"] for g in self.games)
        self.bar.setVisible(has)
        self.legend_host.setVisible(has)
        self.foot.setVisible(has and self.sel >= 0)
        self.empty.setVisible(not has)
        self.empty.setText(ui(L, "report_empty", days=self.days))
        self.rescan.setText("↻  " + ui(L, "report_rescan"))
        self.period.setText(ui(L, f"report_last_{self.days}"))
        set_chevron(self.period, "down", 9)
        if self.hover >= 0:
            g = self.games[self.hover]
            share = round(100 * g["minutes"] / max(1, self.total()))
            self.big.setText(fmt_minutes(g["minutes"]))
            self.of.setText(ui(L, "report_share", pct=share))
            self.avail.setText(g["name"])
        else:
            self.big.setText(fmt_minutes(self.shown_minutes))
            self.of.setText(ui(L, "report_of", peak=fmt_minutes(self.peak)))
            gap = max(0, self.peak - self.total())
            self.avail.setText(ui(L, f"report_less_{self.days}", gap=fmt_minutes(gap)) if gap
                               else ui(L, f"report_fullest_{self.days}"))
        if 0 <= self.sel < len(self.games):
            g = self.games[self.sel]
            share = round(100 * g["minutes"] / max(1, self.total()))
            self.foot_swatch.color = g["color"]
            self.foot_swatch.update()
            self.foot_text.setText(ui(L, "report_took", game=f"<b style='color:{TEXT}'>{g['name']}</b>",
                                      time=fmt_minutes(g["minutes"]), pct=share))
            self.hide_btn.setText(ui(L, "report_hide", game=g["name"]))

    def paintEvent(self, event) -> None:  # noqa: N802 - the card: radius 14, #141519, hairline
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(HAIR, 1))
        p.setBrush(QColor(CARD_FILL))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 14, 14)
        p.end()

