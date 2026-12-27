"""client/gui/shell_window.py — the window that carries the 0.3.0 frame (2026-12-23).

The app's window since 2026-12-24 (wired in `main_window.py`). The owner's requirement, 2026-12-23:

1. The window resizes from every edge and corner, maximizes, and snaps like any Windows app.
   It moves by the empty part of its top bar; a double click there maximizes or restores.
2. First open: a size that suits the screen. After that: the player's own size and place,
   unless that screen is gone.
3. It never opens larger than the free area of its screen.
4. Moving to another monitor, or changing Windows' zoom, re-fits it.

How: the window stays frameless (our own title bar, like today's), and hands the drag to
Windows with Qt's `startSystemResize` / `startSystemMove`. Windows snaps only a window that has a
sizing border, so it gets one (`allow_snap`) and `nativeEvent` gives that border's room back to the
page: nothing of it is drawn. What it keeps is `window.json` in %APPDATA%/Parca: {"rect": [x, y, w, h],
"maximized": bool, "folded": bool}: a size and two switches, nothing about the player.

The decisions are plain functions (`edge_at`, `opening_geometry`, `load_window`,
`save_window`): a test needs no window. **What only a real screen can show is not proven
here**: that Windows snaps and maximizes a frameless window without covering the taskbar, two
monitors with different zoom, and the feel of the 6 px grip. `eval/shell_harness.py` says so.
"""
from __future__ import annotations

import json
import sys
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from client.gui import pane_store, shell
from client.gui.fonts import ensure_fonts_loaded
from client.gui import themes
from client.gui.widgets import qss

WINDOW_NAME = "window.json"
GRIP = 6            # px from an edge where the pointer resizes
SAVE_AFTER_MS = 400  # a resize is written once the dragging has stopped (not a motion timing)

_EDGES = {"l": Qt.Edge.LeftEdge, "r": Qt.Edge.RightEdge, "t": Qt.Edge.TopEdge, "b": Qt.Edge.BottomEdge}
_CURSORS = {"l": Qt.CursorShape.SizeHorCursor, "r": Qt.CursorShape.SizeHorCursor,
            "t": Qt.CursorShape.SizeVerCursor, "b": Qt.CursorShape.SizeVerCursor,
            "tl": Qt.CursorShape.SizeFDiagCursor, "br": Qt.CursorShape.SizeFDiagCursor,
            "tr": Qt.CursorShape.SizeBDiagCursor, "bl": Qt.CursorShape.SizeBDiagCursor}


def edge_at(x: int, y: int, w: int, h: int, grip: int = GRIP) -> str:
    """Which edge or corner of a `w` x `h` window the point (x, y) is on: "" for none, else
    "l", "r", "t", "b" or a corner "tl", "tr", "bl", "br". Outside the window is none."""
    if not (0 <= x < w and 0 <= y < h):
        return ""
    vert = "t" if y < grip else "b" if y >= h - grip else ""
    horz = "l" if x < grip else "r" if x >= w - grip else ""
    return vert + horz


def load_window(path: Path | None = None) -> dict:
    """{"rect": (x, y, w, h) or None, "maximized": bool, "folded": bool}. A missing or broken
    file, or a rect that is not four whole numbers with a real size, is "nothing saved"."""
    data = pane_store._read_json(path or pane_store.default_dir() / WINDOW_NAME)
    rect = data.get("rect")
    ok = (isinstance(rect, list) and len(rect) == 4 and all(type(v) is int and abs(v) < 100_000 for v in rect)
          and rect[2] > 0 and rect[3] > 0)
    return {"rect": tuple(rect) if ok else None, "maximized": data.get("maximized") is True,
            "folded": data.get("folded") is True}


def save_window(path: Path | None, rect: tuple[int, int, int, int], *, maximized: bool, folded: bool) -> None:
    body = {"rect": [int(v) for v in rect], "maximized": bool(maximized), "folded": bool(folded)}
    pane_store._write_atomic(path or pane_store.default_dir() / WINDOW_NAME,
                             json.dumps(body).encode("utf-8"))


def opening_geometry(saved: tuple[int, int, int, int] | None,
                     screens: list[tuple[int, int, int, int]]) -> tuple[int, int, int, int]:
    """Where the window opens. `screens` are the free areas (x, y, w, h) of the monitors there
    are now, the main one first. With nothing saved: the first size, centred on the main one.
    With a saved place: on the monitor that holds its centre, or on the main one when that
    monitor is gone; and made to fit that monitor's free area either way."""
    main = screens[0]
    if saved is None:
        w, h = shell.first_size(main[2], main[3])
        return main[0] + (main[2] - w) // 2, main[1] + (main[3] - h) // 2, w, h
    cx, cy = saved[0] + saved[2] // 2, saved[1] + saved[3] // 2
    home = next((s for s in screens if s[0] <= cx < s[0] + s[2] and s[1] <= cy < s[1] + s[3]), None)
    if home is None:   # that monitor is gone: keep the size, centre it on the main one
        x, y = main[0] + (main[2] - saved[2]) // 2, main[1] + (main[3] - saved[3]) // 2
        return shell.clamp_geometry(x, y, saved[2], saved[3], *main)
    return shell.clamp_geometry(*saved, *home)


def _free_areas() -> list[tuple[int, int, int, int]]:
    """The monitors' free areas now, the main one first."""
    main = QGuiApplication.primaryScreen()
    rest = [s for s in QGuiApplication.screens() if s is not main]
    return [(g.x(), g.y(), g.width(), g.height()) for g in (s.availableGeometry() for s in [main, *rest])]


def round_corners(window: QWidget) -> bool:
    """Ask Windows to round the window's corners the way it rounds every app's (Harry, 2026-12-25: "the borders of
    the window of the whole app", as the other desktop apps). A frameless window is left square unless it asks:
    DWMWA_WINDOW_CORNER_PREFERENCE = DWMWCP_ROUND, Windows 11's own radius (8 px), its own thin border and shadow,
    square again by itself when the window is maximized or snapped. Windows 10 has no such thing and says no: the
    window stays square there. True when Windows took it."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        value = ctypes.c_int(2)   # DWMWCP_ROUND
        return ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(int(window.winId())), 33, ctypes.byref(value), ctypes.sizeof(value)) == 0
    except Exception:  # noqa: BLE001 - a cosmetic ask: never a reason for the window not to open
        return False


WS_THICKFRAME, SWP_FRAME_ONLY = 0x00040000, 0x0037   # no size, no move, no z-order, no activation, frame changed
WM_NCCALCSIZE = 0x0083


def allow_snap(window: QWidget) -> bool:
    """Give the frameless window Windows' sizing border: without it Win+arrow does nothing and a drag to the screen's
    edge leaves the window half outside (live run, 2026-12-25). True when the window has it."""
    if sys.platform != "win32" or QGuiApplication.platformName() != "windows":
        return False
    try:
        import ctypes
        user32 = ctypes.windll.user32
        hwnd = ctypes.c_void_p(int(window.winId()))
        user32.GetWindowLongPtrW.restype = user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        style = user32.GetWindowLongPtrW(hwnd, -16)
        if not style & WS_THICKFRAME:
            user32.SetWindowLongPtrW(hwnd, -16, ctypes.c_ssize_t(style | WS_THICKFRAME))
            user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, SWP_FRAME_ONLY)
        return bool(user32.GetWindowLongPtrW(hwnd, -16) & WS_THICKFRAME)
    except Exception:  # noqa: BLE001 - a window that does not snap is still a window
        return False


class ShellWindow(QWidget):
    """A frameless, resizable window around a `shell.Shell`. `store` is the file it keeps its
    size in; a test gives a scratch one (None = %APPDATA%/Parca/window.json, worked out when used)."""

    close_requested = Signal()   # the close button: the app hides to the tray, a test or a trial closes
    snaps = False         # it has the border Windows needs to snap it (allow_snap): set at each show
    rounded = False       # Windows rounds its corners (round_corners): set at each show
    close_hides = False   # the app sets it: Alt+F4 and the taskbar's "Close" also only ask (close_requested)

    def __init__(self, store: Path | None = None) -> None:
        super().__init__(None, Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowMinMaxButtonsHint)
        ensure_fonts_loaded()
        self._store = store
        self.setWindowTitle("Ombri")
        themes.styled(self, qss)   # the window carries the app's sheet, in the theme's colours; the frame keeps only its own
        self.setMouseTracking(True)
        self.shell = shell.Shell()
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(self.shell)
        self._edge = ""
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(SAVE_AFTER_MS)
        self._save_timer.timeout.connect(self.save)
        self._normal: tuple[int, int, int, int] | None = None   # the size to come back to from maximized
        self.min_button = self.shell.add_top_button("minus")
        self.max_button = self.shell.add_top_button("window")
        self.close_button = self.shell.add_top_button("close")
        self.min_button.clicked.connect(self.showMinimized)
        self.max_button.clicked.connect(self.toggle_maximized)
        self.close_button.clicked.connect(self.close_requested.emit)

        kept = load_window(self._store)
        self.shell.set_folded(kept["folded"])
        opening = opening_geometry(kept["rect"], _free_areas())
        self._set_minimum(opening)
        self.setGeometry(QRect(*opening))
        self._normal = self._rect()
        self._open_maximized = kept["maximized"]
        QApplication.instance().installEventFilter(self)
        # kept also when nothing moved it: the sidebar folded, and the app leaving without a close
        self.shell.folded_changed.connect(lambda _on: self._save_timer.start())
        QApplication.instance().aboutToQuit.connect(self._save_now)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt's name
        super().showEvent(event)
        self.snaps = allow_snap(self)        # at each show: the native window can be made again
        self.rounded = round_corners(self)

    def nativeEvent(self, kind, message):  # noqa: N802 - Qt's name
        if sys.platform == "win32":
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_NCCALCSIZE and msg.wParam:
                return True, 0   # the whole window is the page: the border takes no room and is never drawn
        return False, 0

    # -- opening, saving ---------------------------------------------------------------------
    def open(self) -> None:
        """Show it the way it was left."""
        if self._open_maximized:
            self._open_maximized = False   # the first opening only: later Qt itself keeps the state while hidden
            self.showMaximized()
        else:
            self.show()
        handle = self.windowHandle()
        if handle is not None:
            handle.screenChanged.connect(self._refit, Qt.ConnectionType.UniqueConnection)
        for screen in QApplication.screens():   # another zoom, or the taskbar moved, on the screen it is on
            screen.availableGeometryChanged.connect(self._refit, Qt.ConnectionType.UniqueConnection)

    def _set_minimum(self, rect: tuple[int, int, int, int]) -> None:
        """The smallest size, never larger than the free area of the screen `rect` is on: on a
        short screen (1366 x 768 at 150 % leaves 464 px) a fixed 560 would hang off the bottom."""
        cx, cy = rect[0] + rect[2] // 2, rect[1] + rect[3] // 2
        areas = _free_areas()
        home = next((a for a in areas if a[0] <= cx < a[0] + a[2] and a[1] <= cy < a[1] + a[3]), areas[0])
        self.setMinimumSize(max(1, min(shell.MIN_W, home[2])), max(1, min(shell.MIN_H, home[3])))

    def _rect(self) -> tuple[int, int, int, int]:
        g = self.geometry()
        return g.x(), g.y(), g.width(), g.height()

    def save(self) -> None:
        """Write the size to come back to: the normal one, even while maximized."""
        if not self.isMaximized():
            self._normal = self._rect()
        save_window(self._store, self._normal or self._rect(), maximized=self.isMaximized(),
                    folded=self.shell.folded)

    def _refit(self, *_args) -> None:
        """Another monitor, or another zoom: never larger than, or outside, the screen it is on."""
        if self.isMaximized() or self.screen() is None:
            return
        g = self.screen().availableGeometry()
        self.setMinimumSize(max(1, min(shell.MIN_W, g.width())), max(1, min(shell.MIN_H, g.height())))
        fitted = shell.clamp_geometry(*self._rect(), g.x(), g.y(), g.width(), g.height())
        if fitted != self._rect():
            self.setGeometry(QRect(*fitted))

    def toggle_maximized(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self._normal = self._rect()
            self.showMaximized()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt's name
        super().resizeEvent(event)
        self._save_timer.start()

    def moveEvent(self, event) -> None:  # noqa: N802
        super().moveEvent(event)
        self._save_timer.start()

    def _save_now(self) -> None:
        if self._save_timer.isActive():
            self._save_timer.stop()
            self.save()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._set_edge("")   # never leave the resize pointer on the rest of the app
        self._save_now()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._save_timer.stop()
        self.save()
        if self.close_hides:   # in the app a close is never for good: it asks, and the app hides to the tray
            event.ignore()
            self.close_requested.emit()
            return
        QApplication.instance().removeEventFilter(self)
        super().closeEvent(event)

    # -- the edges: the pointer's shape, and the drag handed to Windows ------------------------
    def _edge_under(self, global_pos: QPoint) -> str:
        if self.isMaximized():
            return ""
        p = self.mapFromGlobal(global_pos)
        return edge_at(p.x(), p.y(), self.width(), self.height())

    def _begin_resize(self, edge: str) -> bool:
        """Hand the resize to the system (its own outline, snapping and limits)."""
        handle = self.windowHandle()
        if handle is None:
            return False
        edges = Qt.Edge(0)
        for letter in edge:
            edges |= _EDGES[letter]
        return bool(handle.startSystemResize(edges))

    def begin_move(self) -> bool:
        """For the title bar: hand the move to the system, so dragging to a screen edge snaps."""
        handle = self.windowHandle()
        return bool(handle.startSystemMove()) if handle is not None else False

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt's name
        kind = event.type()
        if kind not in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick,
                        QEvent.Type.Leave):
            return False
        if not isinstance(watched, QWidget) or watched.window() is not self or not self.isVisible():
            return False
        if kind == QEvent.Type.Leave:
            if watched is self:
                self._set_edge("")
            return False
        edge = self._edge_under(event.globalPosition().toPoint())
        if kind == QEvent.Type.MouseMove:
            if not event.buttons():
                self._set_edge(edge)
            return False
        if event.button() != Qt.MouseButton.LeftButton:
            return False
        if kind == QEvent.Type.MouseButtonDblClick:
            if watched is self.shell.top_bar:
                self.toggle_maximized()
                return True
            return False
        if edge:
            self._begin_resize(edge)
            return True   # the press was for the edge, not for the button under it
        if watched is self.shell.top_bar:   # its empty part: a press on one of its buttons goes to the button
            self.begin_move()
            return True
        return False

    def _set_edge(self, edge: str) -> None:
        if edge == self._edge:
            return
        if self._edge:
            QApplication.restoreOverrideCursor()
        self._edge = edge
        if edge:
            QApplication.setOverrideCursor(QCursor(_CURSORS[edge]))
