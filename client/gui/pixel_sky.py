"""gui/pixel_sky.py - Minecraft mode for the main window (owner, 2026-12-02).

While the detected game is Minecraft, a pixel sky sits behind Ombri at the top
of the status view: blocky clouds drifting, a square sun or moon, stars and
fireflies at night, blocky hills, grass and trees. It follows the player's
clock (day 7h-17h, sunset/sunrise in between, night 19h-5h) and fades in and
out when the game changes. Same look as ombriplay.com/minecraft/ (the site's
WorldSky), drawn here at low resolution and scaled up with no smoothing, so
every pixel is a visible block. All art is drawn in code.

Cheap on purpose: a ~90x40 image redrawn 12 times a second, only while the
widget is shown; it never takes the mouse.
"""

from __future__ import annotations

import math
import random
from datetime import datetime

from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter
from PySide6.QtWidgets import QWidget

from client.gui import motion

P = 5  # screen px per sky pixel
FPS = 12
FADE_MS = motion.SKY_FADE


def is_minecraft(game: str | None) -> bool:
    """Java and Bedrock are the one game key "Minecraft" (game_aliases.json,
    client/game_context.py); case, spaces and the old stray "Minecraft." are
    tolerated. Exact, not a prefix: "Minecraft Dungeons" is another game."""
    return bool(game) and game.strip().rstrip(".").strip().lower() == "minecraft"


def night_amount(now: datetime | None = None) -> float:
    """0 = day, 1 = night, in between at dusk (17h-19h) and dawn (5h-7h)."""
    now = now or datetime.now()
    h = now.hour + now.minute / 60
    if 7 <= h < 17:
        return 0.0
    if 17 <= h < 19:
        return (h - 17) / 2
    if 5 <= h < 7:
        return 1 - (h - 5) / 2
    return 1.0


def _hex(h: str) -> tuple[int, int, int]:
    return int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)


def _tri(day: str, dusk: str, night: str, t: float) -> QColor:
    a, b = (_hex(day), _hex(dusk)) if t < 0.5 else (_hex(dusk), _hex(night))
    k = t * 2 if t < 0.5 else (t - 0.5) * 2
    return QColor(*(round(x + (y - x) * k) for x, y in zip(a, b)))


PAL = {
    "top": ("#3f7fe8", "#2c2f7a", "#05060f"),
    "bot": ("#9fcbff", "#ff9a62", "#1b1530"),
    "far": ("#86b6d6", "#8a5c8e", "#120f26"),
    "grass": ("#62bd42", "#5c8f3e", "#1d4430"),
    "dirt": ("#8a5a34", "#6e4529", "#2a1c15"),
    "cloud": ("#ffffff", "#ffd2b4", "#2e2a55"),
    "cloud_sh": ("#d6e6f7", "#e8a07e", "#211d40"),
    "leaf": ("#3f8f2e", "#3d6a2c", "#0f2a1c"),
    "trunk": ("#6b4a2b", "#553a22", "#21170f"),
}


class PixelSky(QWidget):
    def __init__(self, parent: QWidget, fade_to: str) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.fade_to = QColor(fade_to)  # the window background under the sky's bottom edge
        self.active = False
        self.alpha = 0.0
        self.t = night_amount()
        self.clock = 0.0
        self._scene_size = (0, 0)
        self._tick = QTimer(self)
        self._tick.setInterval(1000 // FPS)
        self._tick.timeout.connect(self._step)
        self.hide()

    # ---------------------------------------------------------------- control
    def set_active(self, on: bool) -> None:
        if on == self.active:
            return
        self.active = on
        if on:
            self.t = night_amount()
            self.show()
        if self.isVisible():
            self._tick.start()

    def _step(self) -> None:
        self.clock += 1 / FPS
        target = 1.0 if self.active else 0.0
        step = (1000 / FPS) / FADE_MS
        self.alpha = min(target, self.alpha + step) if target > self.alpha else max(target, self.alpha - step)
        if not self.active and self.alpha <= 0:
            self._tick.stop()
            self.hide()
            return
        self.t = night_amount()  # follows the player's clock (cheap: one datetime.now)
        self.update()

    def showEvent(self, event) -> None:  # noqa: N802 - animate only while shown
        self._tick.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._tick.stop()
        super().hideEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        self._scene_size = (0, 0)  # rebuild the landscape for the new size
        super().resizeEvent(event)

    # ---------------------------------------------------------------- scene
    def _build(self, w: int, h: int) -> None:
        r = random.Random(11)  # the same landscape every run
        self._far, self._near, self._trees = [], [], []
        fy, ny, run = h * 0.66, h * 0.82, 0
        for x in range(w):
            fy += math.sin(x / 7) * 0.5 + (r.random() - 0.5) * 0.8
            fy = max(h * 0.56, min(h * 0.74, fy))
            self._far.append(round(fy))
            if run <= 0:
                ny += round((r.random() - 0.5) * 3)
                ny = max(h * 0.78, min(h * 0.88, ny))
                run = 3 + int(r.random() * 5)
            run -= 1
            self._near.append(round(ny))
            # trees stay out of the middle, where Ombri floats
            if (x < w * 0.28 or x > w * 0.72) and r.random() < 0.12 and all(abs(t - x) > 6 for t in self._trees):
                self._trees.append(x)
        self._stars = [(int(r.random() * w), int(r.random() * h * 0.6), r.random() * 6.3) for _ in range(max(20, w * h // 60))]
        self._clouds = []
        for _ in range(max(3, w // 22)):
            cw, ch = 7 + int(r.random() * 10), 2 + int(r.random() * 2)
            self._clouds.append([r.random() * w, 2 + int(r.random() * h * 0.3), cw, ch, 0.5 + r.random()])
        self._scene_size = (w, h)

    def _render(self, w: int, h: int) -> QImage:
        if self._scene_size != (w, h):
            self._build(w, h)
        t, s = self.t, self.clock
        img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
        q = QPainter(img)
        c = lambda key: _tri(*PAL[key], t)  # noqa: E731
        top, bot = c("top"), c("bot")
        bands = 9
        for i in range(bands):  # the sky in hard bands, like the site
            k = i / (bands - 1)
            q.fillRect(0, i * h // bands, w, h // bands + 1,
                       QColor(round(top.red() + (bot.red() - top.red()) * k), round(top.green() + (bot.green() - top.green()) * k),
                              round(top.blue() + (bot.blue() - top.blue()) * k)))
        if t > 0.35:
            for x, y, p in self._stars:
                a = (t - 0.35) / 0.65 * (0.55 + 0.45 * math.sin(s * 1.6 + p))
                q.fillRect(x, y, 1, 1, QColor(235, 240, 255, max(0, round(255 * a))))
        sx = w - 20
        if t < 0.5:  # square sun, lower as the evening comes
            sy = 5 + round(t * 2 * 10)
            q.fillRect(sx - 2, sy - 2, 12, 12, QColor(255, 230, 120, 56))
            q.fillRect(sx, sy, 8, 8, QColor("#ffe36b"))
            q.fillRect(sx + 2, sy + 2, 4, 4, QColor("#fff6c4"))
        else:  # square moon, higher as the night deepens
            my = 5 + round((1 - t) * 2 * 10)
            q.fillRect(sx - 2, my - 2, 10, 10, QColor(200, 210, 255, 40))
            q.fillRect(sx, my, 6, 6, QColor("#e6ebff"))
            q.fillRect(sx + 1, my + 1, 2, 2, QColor("#b8c0e0"))
            q.fillRect(sx + 4, my + 3, 1, 2, QColor("#b8c0e0"))
        ca, cb = c("cloud"), c("cloud_sh")
        ca.setAlpha(235)
        cb.setAlpha(235)
        for cl in self._clouds:
            cl[0] += cl[4] * 0.35 / FPS * 3
            if cl[0] > w + 2:
                cl[0] = -cl[2] - 2
            x0, y0, cw, ch = round(cl[0]), cl[1], cl[2], cl[3]
            for y in range(ch):
                ins = (ch - 1 - y) * 2
                q.fillRect(x0 + ins, y0 + y, max(1, cw - ins * 2), 1, cb if y == ch - 1 else ca)
        far = c("far")
        for x, y in enumerate(self._far):
            q.fillRect(x, y, 1, h - y, far)
        grass, dirt = c("grass"), c("dirt")
        for x, y in enumerate(self._near):
            q.fillRect(x, y + 2, 1, h - y, dirt)
            q.fillRect(x, y, 1, 2, grass)
        trunk, leaf = c("trunk"), c("leaf")
        for x in self._trees:
            y = self._near[x]
            q.fillRect(x, y - 4, 1, 4, trunk)
            q.fillRect(x - 2, y - 8, 5, 4, leaf)
            q.fillRect(x - 1, y - 9, 3, 1, leaf)
        if t > 0.5:  # fireflies over the grass
            for i in range(6):
                a = (t - 0.5) * 2 * (0.5 + 0.5 * math.sin(s * 3 + i))
                fx = round(w * (0.5 + 0.42 * math.sin(s * 0.2 + i * 1.7)))
                fy = round(h * 0.74 + math.sin(s * 0.7 + i) * 3)
                q.fillRect(fx, fy, 1, 1, QColor(255, 226, 110, max(0, round(255 * a))))
        q.end()
        return img

    def paintEvent(self, event) -> None:  # noqa: N802
        if self.alpha <= 0:
            return
        w, h = math.ceil(self.width() / P), math.ceil(self.height() / P)
        if w <= 0 or h <= 0:
            return
        img = self._render(w, h)
        p = QPainter(self)
        p.setOpacity(self.alpha)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        p.drawImage(QRect(0, 0, w * P, h * P), img)
        # melt the bottom edge into the window so the text under it sits on plain background
        fade = min(28, self.height() // 4)
        g = QLinearGradient(0, self.height() - fade, 0, self.height())
        clear = QColor(self.fade_to)
        clear.setAlpha(0)
        g.setColorAt(0, clear)
        g.setColorAt(1, self.fade_to)
        p.fillRect(0, self.height() - fade, self.width(), fade, g)
        p.end()
