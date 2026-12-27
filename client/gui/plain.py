"""client/gui/plain.py - words from outside (a page's title, a game's name, a mod's) are shown as words, never as markup.

Qt reads any label or tooltip that looks like HTML as HTML: `<img src="file:///...">` in a title opened that file
(audit, 2026-12-27). So every label in client/gui is a PlainLabel, and one that needs bold or a colour says so with
setTextFormat(RichText) (or `_label(..., rich=True)`) and escapes what it puts in. eval/auto_checks.py holds this.
"""
from __future__ import annotations

import html

from PySide6.QtCore import Qt
from PySide6.QtGui import Qt as GuiQt  # the same namespace's text half: mightBeRichText lives only there
from PySide6.QtWidgets import QLabel


class PlainLabel(QLabel):
    def __init__(self, text: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        if text:
            self.setText(text)


def plain_tip(text: str) -> str:
    """A tooltip has no plain mode: words Qt would take for markup are escaped, the rest stay as they are (escaping
    those would show "&amp;" to the player)."""
    text = str(text or "")
    if not GuiQt.mightBeRichText(text):
        return text
    return "<span>" + html.escape(text).replace("\n", "<br>") + "</span>"
