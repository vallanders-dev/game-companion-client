"""client/gui/plan_grid.py - the measured plan ("Planta") of one build layer, in Ombri's window.

Owner 2026-12-19: "I don't have a measure of how many blocks in length or breadth, so I do not
really know, for the first layer, how many blocks I have to put." The layer's photo is taken at an
angle and same-looking blocks can't be counted, so next to it (a Foto | Planta switch) the window
shows the layer from above: one square per block with its real icon, numbered rulers that count the
house from 1 (the server's `plan` box, server/build_guide.py plan_box()), the size and the height on
top, the front marked under it. From layer 2 up, what is already built below shows as a striped
outline ("don't place anything here"), and only this layer's blocks are in colour.

`plan_cells()` is the whole layout as data (no Qt), for the harness; `PlanGrid` paints it.
"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QToolTip, QWidget

from client.gui.plain import plain_tip
from client.gui.build_pane import ASSETS, _alpha, block_colors, layer_rows
from client.gui.fonts import BODY_FAMILY
from client.gui.ui_texts import ui
from client.gui.widgets import TEXT, TEXT_2, TEXT_3

RULER_W = 22   # the left ruler's column
RULER_H = 16   # the top ruler's row
HEAD_H = 22    # the size line
FOOT_LINE = 15  # one line under the grid (the front, then the notes)
FOOT_PAD = 4
RULER_MIN = 10  # px a ruler's number needs: smaller squares show every second or third one, never one over the other
CELL_MAX = 34


def whole_box(layers: list[list[str]]) -> list[int]:
    cells = [(r, c) for rows in layers for r, row in enumerate(rows) for c, ch in enumerate(row) if ch != "."]
    if not cells:
        return [0, 0, 0, 0]
    return [min(r for r, _ in cells), max(r for r, _ in cells), min(c for _, c in cells), max(c for _, c in cells)]


def plan_cells(build: dict, plan: dict | None, layer: int) -> dict:
    """The plan of `layer` (1-based) as data:
    `rows` x `cols` (the drawn area: the whole footprint, so nothing is cut off),
    `cells` [(row, col, "block" | "below" | "air", char)], the rulers' labels (`col_labels`,
    `row_labels`: "" outside the box, "1".."N" inside), `length`, `width`, `height`, `layer`,
    and `far` (how many blocks the farthest one sits outside the numbered box, 0 = none)."""
    layers = layer_rows(build)
    total = len(layers)
    layer = max(1, min(int(layer or 1), total)) if total else 1
    whole = whole_box(layers)
    box = plan.get("box") if isinstance(plan, dict) else None
    if not (isinstance(box, list) and len(box) == 4 and all(isinstance(v, int) for v in box)):
        box = whole  # an older server: the whole footprint, all numbered
    r0, r1, c0, c1 = box
    wr0, wr1, wc0, wc1 = whole
    top, bottom, left, right = min(wr0, r0), max(wr1, r1), min(wc0, c0), max(wc1, c1)

    def at(n: int, r: int, c: int) -> str:
        rows = layers[n - 1] if 1 <= n <= total else []
        return rows[r][c] if 0 <= r < len(rows) and 0 <= c < len(rows[r]) else "."

    cells = []
    far = 0
    for r in range(top, bottom + 1):
        for c in range(left, right + 1):
            ch, below = at(layer, r, c), at(layer - 1, r, c)
            if ch != ".":
                cells.append((r - top, c - left, "block", ch))
                far = max(far, r0 - r, r - r1, c0 - c, c - c1)
            elif below != ".":
                cells.append((r - top, c - left, "below", below))
            else:
                cells.append((r - top, c - left, "air", "."))
    return {"rows": bottom - top + 1, "cols": right - left + 1, "cells": cells,
            "col_labels": [str(c - c0 + 1) if c0 <= c <= c1 else "" for c in range(left, right + 1)],
            "row_labels": [str(r - r0 + 1) if r0 <= r <= r1 else "" for r in range(top, bottom + 1)],
            "length": c1 - c0 + 1, "width": r1 - r0 + 1, "height": total, "layer": layer, "far": max(0, far)}


class PlanGrid(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setMouseTracking(True)
        self.build: dict | None = None
        self.plan: dict | None = None
        self.lang = "pt"
        self.layer = 1
        self.data: dict = {}
        self._colors: dict[str, QColor] = {}
        self._names: dict[str, str] = {}
        self._blocks: dict[str, str] = {}

    def set_build(self, build: dict, plan: dict | None, lang: str) -> None:
        self.build, self.plan, self.lang = build, plan, lang
        self._colors = block_colors(build.get("palette") or {})
        self._names, self._blocks = {}, {}
        for ch, spec in (build.get("palette") or {}).items():
            if isinstance(spec, dict):
                forms = (spec.get("names") or {}).get(lang) or (spec.get("names") or {}).get("en") or []
                self._names[str(ch)] = str(forms[0] if forms else spec.get("block") or ch)
                self._blocks[str(ch)] = str(spec.get("block") or "")
        self.set_layer(self.layer)

    def set_layer(self, layer: int) -> None:
        self.layer = layer
        self.data = plan_cells(self.build, self.plan, layer) if self.build else {}
        self.update()

    # -- geometry -------------------------------------------------------------------------
    def _cell(self) -> float:
        d = self.data
        if not d:
            return 0.0
        return max(6.0, min(CELL_MAX, (self.width() - RULER_W - 4) / d["cols"],
                            (self.height() - HEAD_H - RULER_H - FOOT_PAD - FOOT_LINE * len(self.foot_lines())) / d["rows"]))

    def _wide(self, text: str, px: int) -> int:
        f = QFont(self.font())
        f.setFamily(BODY_FAMILY)
        f.setPixelSize(px)
        return QFontMetrics(f).horizontalAdvance(text)

    def _origin(self) -> QPointF:
        cell = self._cell()
        grid_w = cell * self.data["cols"]
        x = RULER_W + max(0.0, (self.width() - RULER_W - grid_w) / 2)
        return QPointF(x, HEAD_H + RULER_H)

    def _text(self, key: str, **kw) -> str:
        return ui(self.lang, key, **kw)

    def head_line(self) -> str:
        """The size line, in fewer words when the window is narrow (it was cut mid-word, 2026-12-27)."""
        d = self.data
        if not d:
            return ""
        said = [self._text(key, l=d["length"], w=d["width"], n=d["layer"], h=d["height"]) for key in ("plan_size", "plan_size_short")]
        return said[0] if self._wide(said[0], 13) <= self.width() else said[1]

    def foot_lines(self) -> list[str]:
        d = self.data
        if not d:
            return []
        lines = [self._text("plan_front")]
        notes = []
        if d["far"] == 1:
            notes.append(self._text("plan_outside_one"))
        elif d["far"] > 1:
            notes.append(self._text("plan_outside", n=d["far"]))
        if any(kind == "below" for _, _, kind, _ in d["cells"]):
            notes.append(self._text("plan_below"))
        if notes:
            one = " · ".join(notes)
            lines += [one] if self._wide(one, 11) <= self.width() else notes
        return lines

    def cell_name(self, pos) -> str:
        d = self.data
        cell = self._cell()
        if not d or cell <= 0:
            return ""
        o = self._origin()
        c, r = int((pos.x() - o.x()) // cell), int((pos.y() - o.y()) // cell)
        for rr, cc, kind, ch in d["cells"]:
            if rr == r and cc == c and kind != "air":
                name = self._names.get(ch, "")
                return name if kind == "block" else self._text("plan_below_cell", name=name)
        return ""

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        name = self.cell_name(event.position())
        if name:
            QToolTip.showText(event.globalPosition().toPoint(), plain_tip(name), self)
        else:
            QToolTip.hideText()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        QToolTip.hideText()
        super().leaveEvent(event)

    # -- painting -------------------------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        d = self.data
        if not d:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cell = self._cell()
        o = self._origin()
        gap = max(1.0, cell * 0.07)
        f = p.font()
        f.setFamily(BODY_FAMILY)
        f.setPixelSize(13)
        p.setFont(f)
        p.setPen(QColor(TEXT))
        p.drawText(QRectF(0, 0, self.width(), HEAD_H), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   self.head_line())
        # rulers: the box's numbers bright, every one shown (the player counts along them)
        f.setPixelSize(max(8, min(11, int(cell * 0.42))))
        step = max(1, math.ceil(RULER_MIN / cell))
        for i, label in enumerate(d["col_labels"]):
            if label and (int(label) - 1) % step == 0:
                f.setBold(True)
                p.setFont(f)
                p.setPen(QColor(TEXT))
                p.drawText(QRectF(o.x() + i * cell, HEAD_H, cell, RULER_H), Qt.AlignmentFlag.AlignCenter, label)
        for i, label in enumerate(d["row_labels"]):
            if label and (int(label) - 1) % step == 0:
                f.setBold(True)
                p.setFont(f)
                p.setPen(QColor(TEXT))
                p.drawText(QRectF(o.x() - RULER_W, o.y() + i * cell, RULER_W - 4, cell),
                           Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, label)
        f.setBold(False)
        p.setFont(f)
        radius = max(1.5, cell * 0.12)
        for r, c, kind, ch in d["cells"]:
            rect = QRectF(o.x() + c * cell + gap / 2, o.y() + r * cell + gap / 2, cell - gap, cell - gap)
            if kind == "block":
                icon = ASSETS.icon(self._blocks.get(ch, ""))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(self._colors.get(ch, QColor(TEXT_3))))
                p.drawRoundedRect(rect, radius, radius)
                if icon is not None and not icon.isNull():
                    p.save()
                    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
                    p.drawPixmap(rect.toRect(), icon)
                    p.restore()
                p.setPen(QPen(_alpha("#000000", 0.35), 1.0))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(rect, radius, radius)
            elif kind == "below":  # built already: a striped outline, nothing to place
                p.setPen(QPen(_alpha("#FFFFFF", 0.30), 1.0))
                p.setBrush(QBrush(_alpha("#FFFFFF", 0.10), Qt.BrushStyle.BDiagPattern))
                p.drawRoundedRect(rect, radius, radius)
            else:
                p.setPen(QPen(_alpha("#FFFFFF", 0.07), 1.0))
                p.setBrush(QBrush(_alpha("#FFFFFF", 0.035)))
                p.drawRoundedRect(rect, radius, radius)
        f.setPixelSize(11)
        p.setFont(f)
        y = o.y() + d["rows"] * cell + FOOT_PAD
        for i, line in enumerate(self.foot_lines()):
            p.setPen(QColor(TEXT_2 if i == 0 else TEXT_3))
            p.drawText(QRectF(0, y + i * FOOT_LINE, self.width(), FOOT_LINE), Qt.AlignmentFlag.AlignHCenter, line)
        p.end()

