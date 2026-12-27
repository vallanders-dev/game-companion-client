"""client/gui/anim_icons.py — animated stroke icons that move only while the
pointer is over them (owner, 2026-11-28).

The animations are useanimations.com's Lottie files (MIT, see
assets/anim_icons/LICENSE.txt), one JSON per icon under assets/anim_icons/.
Qt widgets have no Lottie player, so this file draws the small part of Lottie
those icons use with QPainter: shape layers (and a precomp around them),
groups, bezier paths, ellipses, rectangles, strokes, fills, trim paths and
animated transforms. That keeps the icons crisp at any size and lets them
take Ombri's colours (every stroke is drawn in the colour asked for).

Rules:
- At rest an icon is its first frame. `HoverPlayer` plays the animation once
  each time the pointer enters the widget; leaving lets it finish (every one
  of these ends where it started), so nothing moves without a hover.
- With motion off (motion.enabled() False) nothing plays.
- A file that is missing, unreadable or uses something this player does not
  draw falls back to the hand-drawn icon in widgets.line_icon - a static
  icon beats a wrong one.
"""
from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QElapsedTimer, QEvent, QObject, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QTransform

_DIR = Path(__file__).parent / "assets" / "anim_icons"

# Ombri's icon kind -> the useanimations file that replaces it. Kinds not here
# (close, window, play, pause, pin) keep their hand-drawn icon. So does "mic":
# both useanimations microphones are mute toggles that end slashed, which on
# the talk button would read as "muted".
FILES = {
    "gear": "settings",
    "chat": "message-square",
    "note": "file-text",
    "cube": "box",
    "power": "power",
    "screen": "monitor",
    "shield": "shield",
    "link": "external-link",
    "copy": "copy",
    "image": "image",
    "check": "checkmark",
    "minus": "minus",
    "chevron_left": "chevron-left",
    "chevron_right": "chevron-right",
    "collapse": "minimize-2",
}

# Kinds that draw themselves in: their first frame is empty. At rest (frame 0) they are their last one.
_DRAWN_IN = {"check"}

# The drawings sit on a 24-unit grid centred in a 32-unit canvas; this square
# is what fills the icon, so a stroke of 2 matches line_icon's 1.4 on 16.
_VIEW = QRectF(4, 4, 24, 24)

_SHAPES = {"gr", "sh", "el", "rc", "st", "fl", "tm", "tr"}


class Unsupported(Exception):
    pass


# ------------------------------------------------------------------ loading
def _check(layers: list, assets: dict) -> None:
    for layer in layers:
        if layer.get("ty") not in (0, 4) or layer.get("hasMask") or layer.get("tt") or layer.get("ddd"):
            raise Unsupported(layer.get("nm"))
        if layer.get("ty") == 0:
            if layer.get("refId") not in assets or layer.get("tm"):
                raise Unsupported(layer.get("nm"))
        else:
            _check_shapes(layer.get("shapes", []))


def _check_shapes(items: list) -> None:
    for it in items:
        if it.get("ty") not in _SHAPES or it.get("hd"):
            raise Unsupported(it.get("ty"))
        if it.get("ty") == "gr":
            _check_shapes(it.get("it", []))


@lru_cache(maxsize=None)
def load(kind: str) -> dict | None:
    """The parsed animation for `kind`, or None (no file, bad file, or one
    that uses something this player does not draw)."""
    name = FILES.get(kind)
    if not name:
        return None
    try:
        data = json.loads((_DIR / f"{name}.json").read_text(encoding="utf-8"))
        assets = {a["id"]: a for a in data.get("assets", []) if "layers" in a}
        _check(data["layers"], assets)
        for a in assets.values():
            _check(a["layers"], assets)
        data["_assets"] = assets
        float(data["fr"]), float(data["op"])
        return data
    except (OSError, ValueError, KeyError, TypeError, Unsupported):
        return None


# ------------------------------------------------------------------ values
def _bezier_y(x: float, x1: float, y1: float, x2: float, y2: float) -> float:
    """A CSS-style cubic-bezier easing: the curve's y where its x is `x`."""
    def at(u, a, b):
        return 3 * a * u * (1 - u) ** 2 + 3 * b * u * u * (1 - u) + u ** 3
    lo, hi = 0.0, 1.0
    for _ in range(24):  # bisection: monotone in x for 0 <= x1, x2 <= 1
        mid = (lo + hi) / 2
        if at(mid, x1, x2) < x:
            lo = mid
        else:
            hi = mid
    return at((lo + hi) / 2, y1, y2)


def _first(v):
    return v[0] if isinstance(v, list) else v


def _lerp(a, b, p: float):
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a + (b - a) * p
    if isinstance(a, dict) and isinstance(b, dict):  # a path
        return {"c": a.get("c", False),
                **{k: [_lerp(pa, pb, p) for pa, pb in zip(a[k], b[k])] for k in ("i", "o", "v")}}
    if isinstance(a, list) and isinstance(b, list):
        return [_lerp(x, y, p) for x, y in zip(a, b)]
    return a


def value(prop: dict | None, t: float, default=None):
    """A property's value at frame `t` (static, or keyframed with holds and
    bezier easing; spatial tangents are ignored - straight lines)."""
    if prop is None:
        return default
    if not prop.get("a"):
        return prop.get("k", default)
    kfs = prop["k"]
    if not kfs:
        return default
    if t <= kfs[0]["t"] or len(kfs) == 1:
        return kfs[0].get("s", default)
    for a, b in zip(kfs, kfs[1:]):
        if t < b["t"]:
            start = a.get("s")
            if a.get("h"):
                return start
            end = b.get("s", a.get("e", start))
            span = b["t"] - a["t"]
            p = (t - a["t"]) / span if span > 0 else 1.0
            o, i = a.get("o"), a.get("i")
            if o and i:
                p = _bezier_y(p, _first(o["x"]), _first(o["y"]), _first(i["x"]), _first(i["y"]))
            return _lerp(start, end, p)
    last = kfs[-1]
    return last.get("s", kfs[-2].get("e", kfs[-2].get("s", default)))


def _num(v, default=0.0) -> float:
    v = _first(v)
    return float(v) if isinstance(v, (int, float)) else default


def _vec(v, default=(0.0, 0.0)) -> tuple[float, float]:
    if isinstance(v, list) and len(v) >= 2:
        return float(v[0]), float(v[1])
    return default


def _transform(tr: dict, t: float) -> tuple[QTransform, float]:
    """A Lottie transform ('ks' of a layer, 'tr' of a group) and its opacity."""
    px, py = _vec(value(tr.get("p"), t, [0, 0]))
    ax, ay = _vec(value(tr.get("a"), t, [0, 0]))
    sx, sy = _vec(value(tr.get("s"), t, [100, 100]), (100.0, 100.0))
    m = QTransform()
    m.translate(px, py)
    m.rotate(_num(value(tr.get("r"), t, 0)))
    m.scale(sx / 100, sy / 100)
    m.translate(-ax, -ay)
    return m, _num(value(tr.get("o"), t, 100), 100) / 100


# ------------------------------------------------------------------ shapes
def _bezier_path(shape) -> QPainterPath:
    path = QPainterPath()
    if isinstance(shape, list):
        shape = shape[0] if shape else {}
    vs, ins, outs = shape.get("v", []), shape.get("i", []), shape.get("o", [])
    if not vs:
        return path
    path.moveTo(*vs[0][:2])
    n = len(vs)
    for k in range(1, n + (1 if shape.get("c") else 0)):
        a, b = vs[k - 1], vs[k % n]
        oa, ib = outs[k - 1], ins[k % n]
        path.cubicTo(a[0] + oa[0], a[1] + oa[1], b[0] + ib[0], b[1] + ib[1], b[0], b[1])
    if shape.get("c"):
        path.closeSubpath()
    return path


def _primitive(it: dict, t: float) -> QPainterPath | None:
    ty = it["ty"]
    if ty == "sh":
        return _bezier_path(value(it.get("ks"), t, {}))
    path = QPainterPath()
    cx, cy = _vec(value(it.get("p"), t, [0, 0]))
    w, h = _vec(value(it.get("s"), t, [0, 0]))
    if ty == "el":
        path.addEllipse(QPointF(cx, cy), w / 2, h / 2)
    elif ty == "rc":
        r = _num(value(it.get("r"), t, 0))
        path.addRoundedRect(QRectF(cx - w / 2, cy - h / 2, w, h), r, r)
    else:
        return None
    return path


def _polylines(path: QPainterPath) -> list[list[QPointF]]:
    return [list(poly) for poly in path.toSubpathPolygons() if poly.size() > 1]


def _length(line: list[QPointF]) -> float:
    return sum(math.dist((a.x(), a.y()), (b.x(), b.y())) for a, b in zip(line, line[1:]))


def _cut(line: list[QPointF], start: float, end: float) -> list[QPointF]:
    """The part of a polyline between lengths `start` and `end`."""
    out: list[QPointF] = []
    run = 0.0
    for a, b in zip(line, line[1:]):
        seg = math.dist((a.x(), a.y()), (b.x(), b.y()))
        lo, hi = run, run + seg
        if hi >= start and lo <= end and seg > 0:
            p0 = a + (b - a) * (max(start, lo) - lo) / seg
            p1 = a + (b - a) * (min(end, hi) - lo) / seg
            if not out:
                out.append(p0)
            out.append(p1)
        run = hi
    return out


def _trim(paths: list[QPainterPath], it: dict, t: float) -> list[QPainterPath]:
    s = _num(value(it.get("s"), t, 0)) / 100
    e = _num(value(it.get("e"), t, 100)) / 100
    off = _num(value(it.get("o"), t, 0)) / 360
    if abs(e - s) >= 1:
        return paths
    if s == e:
        return []
    s, e = min(s, e) + off, max(s, e) + off
    shift = math.floor(s)
    s, e = s - shift, e - shift  # 0 <= s < 1, s < e < 2

    def windows(total: float) -> list[tuple[float, float]]:
        if e <= 1:
            return [(s * total, e * total)]
        return [(s * total, total), (0.0, (e - 1) * total)]

    groups = [_polylines(p) for p in paths]
    out: list[QPainterPath] = []
    if it.get("m", 1) == 2:  # one length across every path
        lines = [ln for g in groups for ln in g]
        total = sum(_length(ln) for ln in lines)
        pieces: list[list[QPointF]] = []
        for lo, hi in windows(total):
            base = 0.0
            for ln in lines:
                n = _length(ln)
                if hi > base and lo < base + n:
                    pieces.append(_cut(ln, lo - base, hi - base))
                base += n
        out.append(_from_lines(pieces))
    else:  # each path trimmed on its own
        for g in groups:
            pieces = []
            for ln in g:
                n = _length(ln)
                pieces += [_cut(ln, lo, hi) for lo, hi in windows(n)]
            out.append(_from_lines(pieces))
    return out


def _from_lines(lines: list[list[QPointF]]) -> QPainterPath:
    path = QPainterPath()
    for ln in lines:
        if len(ln) > 1:
            path.addPolygon(QPolygonF(ln))
    return path


_CAPS = {1: Qt.PenCapStyle.FlatCap, 2: Qt.PenCapStyle.RoundCap, 3: Qt.PenCapStyle.SquareCap}
_JOINS = {1: Qt.PenJoinStyle.MiterJoin, 2: Qt.PenJoinStyle.RoundJoin, 3: Qt.PenJoinStyle.BevelJoin}


def _is_cutout(style: dict, t: float) -> bool:
    """A white stroke or fill: the icons draw these in the page colour to cut
    a gap (the slash beside a microphone); on a transparent icon that is an
    erase, not a white line."""
    c = value(style.get("c"), t, [0, 0, 0, 1])
    return isinstance(c, list) and len(c) >= 3 and (0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]) > 0.5


def _group(world: QTransform, items: list, t: float, color: QColor, alpha: float,
           trims: list) -> tuple[list, list[QPainterPath]]:
    """One group: its draw steps (top of the stack first, as in the file) and
    its paths in the parent's space, so a stroke further up applies to them
    too. `trims` are the trim paths of the enclosing groups that sit below
    this group: they shape its paths before its own strokes."""
    tr = next((it for it in items if it["ty"] == "tr"), None)
    m, op = _transform(tr, t) if tr else (QTransform(), 1.0)
    world = m * world
    alpha *= op
    ops: list = []
    paths: list[QPainterPath] = []
    for k, it in enumerate(items):
        ty = it["ty"]
        if ty == "gr":
            below = [x for x in items[k + 1:] if x["ty"] == "tm"]
            sub_ops, sub_paths = _group(world, it.get("it", []), t, color, alpha, below + trims)
            ops += sub_ops
            paths += sub_paths
        elif ty in ("sh", "el", "rc"):
            path = _primitive(it, t)
            if path is not None:
                paths.append(path)
        elif ty == "tm":
            paths = _trim(paths, it, t)
        elif ty in ("st", "fl"):
            drawn = paths
            for tm in trims:
                drawn = _trim(drawn, tm, t)
            c = QColor(color)
            c.setAlphaF(max(0.0, min(1.0, c.alphaF() * alpha * _num(value(it.get("o"), t, 100), 100) / 100)))
            if ty == "st":
                pen = QPen(c, _num(value(it.get("w"), t, 2), 2))
                pen.setCapStyle(_CAPS.get(it.get("lc"), Qt.PenCapStyle.RoundCap))
                pen.setJoinStyle(_JOINS.get(it.get("lj"), Qt.PenJoinStyle.RoundJoin))
                brush = Qt.BrushStyle.NoBrush
            else:
                pen, brush = Qt.PenStyle.NoPen, c
            ops.append((QTransform(world), pen, brush, _is_cutout(it, t), list(drawn)))
    return ops, [m.map(path) for path in paths]


def _draw(p: QPainter, ops: list) -> None:
    for world, pen, brush, cutout, paths in reversed(ops):  # bottom of the stack first
        p.save()
        p.setWorldTransform(world, True)
        p.setPen(pen)
        p.setBrush(brush)
        if cutout:
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
        for path in paths:
            p.drawPath(path)
        p.restore()


def _layers(p: QPainter, layers: list, assets: dict, t: float, color: QColor) -> None:
    by_ind = {layer.get("ind"): layer for layer in layers}

    def matrix(layer, depth=0) -> tuple[QTransform, float]:
        m, op = _transform(layer.get("ks", {}), t)
        parent = by_ind.get(layer.get("parent"))
        if parent is not None and depth < 16:
            pm, _ = matrix(parent, depth + 1)
            m = m * pm  # own transform first, then the parent's
        return m, op

    for layer in reversed(layers):  # the first layer is on top
        if not (layer.get("ip", 0) <= t < layer.get("op", math.inf)):
            continue
        m, op = matrix(layer)
        p.save()
        p.setTransform(m, True)
        if layer["ty"] == 0:
            c = QColor(color)
            c.setAlphaF(c.alphaF() * op)
            _layers(p, assets[layer["refId"]]["layers"], assets, t - layer.get("st", 0), c)
        else:
            _draw(p, _group(QTransform(), layer.get("shapes", []), t, color, op, [])[0])
        p.restore()


# ------------------------------------------------------------------ public
def frames(kind: str) -> float:
    """How many frames `kind`'s animation has (0 = no animation)."""
    data = load(kind)
    return float(data["op"]) - float(data.get("ip", 0)) if data else 0.0


def render(kind: str, color: str, size: int, frame: float = 0.0, ratio: float = 2.0) -> QPixmap | None:
    """`kind` at `frame` (a frame's number, not a share of the whole) as a `size` x `size`
    pixmap in `color`, or None when there is no animation for it."""
    data = load(kind)
    if data is None:
        return None
    if not frame and kind in _DRAWN_IN:
        frame = frames(kind) - 1
    pm = QPixmap(round(size * ratio), round(size * ratio))
    pm.setDevicePixelRatio(ratio)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size / _VIEW.width(), size / _VIEW.height())
    p.translate(-_VIEW.x(), -_VIEW.y())
    _layers(p, data["layers"], data["_assets"], float(data.get("ip", 0)) + frame, QColor(color))
    p.end()
    return pm


def icon(kind: str, color: str, size: int, frame: float = 0.0) -> QIcon | None:
    pm = render(kind, color, size, frame)
    return QIcon(pm) if pm is not None else None


class HoverPlayer(QObject):
    """Plays `kind` once each time the pointer enters `widget`, calling
    `on_frame()` on every step (and once more at the end, back at rest).
    The owner draws `self.frame`: `anim_icons.render(kind, color, size,
    player.frame)`."""

    def __init__(self, widget, kind: str, on_frame) -> None:
        super().__init__(widget)
        self.kind = kind
        self.frame = 0.0
        self._on_frame = on_frame
        self._clock = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._step)
        widget.installEventFilter(self)

    def set_kind(self, kind: str) -> None:
        if kind != self.kind:
            self.kind = kind
            self.stop()

    def stop(self) -> None:
        self._timer.stop()
        self.frame = 0.0

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Enter and not self._timer.isActive():
            from client.gui import motion
            if motion.enabled() and frames(self.kind) > 0:
                self._clock.start()
                self._timer.start()
        return False

    def _step(self) -> None:
        data = load(self.kind)
        total = frames(self.kind)
        if data is None or total <= 0:
            self.stop()
        else:
            self.frame = self._clock.elapsed() / 1000 * float(data["fr"])
            if self.frame >= total:
                self.stop()
        self._on_frame()
