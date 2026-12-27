"""client/gui/agent_card.py - the level-3 agent task card in the chat (W4, plan item A10).

A card under the answer in the main window's chat (never a side pane: owner, 2026-12-01). It draws the
snapshot client/agent_session.py's CardModel sends ({"type": "agent_card", "card": {...}}), whole, every
time: the steps with each one's reason and a tick as it runs, the progress line while Ombri looks, the result
line, and the buttons the model says belong to this moment - Fazer tudo / Só os mods (only when the plan
mixes mods with look/PC changes) / Cancelar, then Desfazer after the result. A click emits
"agent:<action>:<task_id>" (action yes | only_mods | no | cancel | undo); main.py turns it into
agent_reply / agent_cancel / agent_undo. The in-game pane is not this card's business: only a step that
carries pictures opens it, through the existing `visual` path (D5).
"""
from __future__ import annotations

import html

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from client.gui.plain import PlainLabel
from client.gui.ui_texts import ui
from client.gui.widgets import ALERT, OK_GREEN, TEXT, TEXT_2, TEXT_3, _label

BUTTON_KEYS = {"yes": "agent_btn_yes", "only_mods": "agent_btn_only_mods", "no": "agent_btn_cancel",
               "cancel": "agent_btn_cancel", "undo": "agent_btn_undo"}
# a step's mark: (glyph, color)
MARKS = {"": ("○", TEXT_3), "running": ("●", ALERT), "done": ("✓", OK_GREEN), "failed": ("✕", ALERT),
         "skipped": ("–", TEXT_3), "undone": ("↺", TEXT_2)}


def _esc(text) -> str:
    return html.escape(str(text or ""))


class AgentCard(QWidget):
    answered = Signal(str)   # "agent:<action>:<task_id>"

    def __init__(self, lang: str = "pt") -> None:
        super().__init__()
        self.lang = lang
        self.snap: dict = {}
        self.setObjectName("agentCard")
        self.setStyleSheet("#agentCard { background: #1C1F27; border: 1px solid #2E3340; border-radius: 10px; }")
        self._col = QVBoxLayout(self)
        self._col.setContentsMargins(14, 12, 14, 12)
        self._col.setSpacing(6)

    # -- what the harness and the chat read ----------------------------------------------------------
    def buttons(self) -> list[QPushButton]:
        return [b for b in self.findChildren(QPushButton) if b.isVisibleTo(self)]

    def text(self) -> str:
        """Every word on the card, in order (the harness reads the card this way)."""
        return "\n".join(lab.text() for lab in self.findChildren(QLabel) if lab.text())

    # -- drawing ----------------------------------------------------------------------------------
    def _clear(self) -> None:
        while self._col.count():
            item = self._col.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

    def set_snapshot(self, snap: dict) -> None:
        self.snap = dict(snap)
        self.lang = str(snap.get("lang") or self.lang)
        self._clear()
        lang = self.lang
        phase = str(snap.get("phase") or "looking")
        job = str(snap.get("job") or "")
        title = ui(lang, "agent_title_crash" if job == "crash" else "agent_title_lag" if job == "lag" else "agent_title")
        if (snap.get("result") or {}).get("outcome") != "restored":  # an earlier job brought back to undo: nothing
            self._col.addWidget(_label(title, size=12, weight=600, color=TEXT_3))  # is being fixed now

        if phase == "looking":
            line = snap.get("progress") or ui(lang, "agent_looking")
            lab = _label(f"<span style='color:{ALERT}'>●</span> {_esc(line)}", size=13, color=TEXT_2, rich=True)
            lab.setWordWrap(True)
            self._col.addWidget(lab)
            if snap.get("cancelling"):
                self._col.addWidget(_label(ui(lang, "agent_cancelling"), size=12, color=TEXT_3))

        for step in snap.get("steps") or []:
            self._col.addWidget(self._step_row(step))

        result = snap.get("result") or None
        if phase == "running" and snap.get("cancelling"):
            self._col.addWidget(_label(ui(lang, "agent_cancelling"), size=12, color=TEXT_3))
        elif phase == "running" and snap.get("reply") == "only_mods":
            self._col.addWidget(_label(ui(lang, "agent_only_mods_chosen"), size=12, color=TEXT_3))
        elif phase == "ending":
            self._col.addWidget(_label(ui(lang, "agent_declining"), size=12, color=TEXT_3))
        elif phase == "plan":
            safe = _label(ui(lang, "agent_safe"), size=12, color=TEXT_3)
            safe.setWordWrap(True)
            self._col.addWidget(safe)
        if result and result.get("say"):
            ok = result.get("outcome") == "verified"
            lab = _label(str(result["say"]), size=13, color=TEXT if ok else TEXT_2)
            lab.setWordWrap(True)
            lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self._col.addWidget(lab)
        if phase == "undoing":
            self._col.addWidget(_label(ui(lang, "agent_undoing"), size=12, color=TEXT_3))
        if snap.get("note"):
            lab = _label(str(snap["note"]), size=12, color=TEXT_2)
            lab.setWordWrap(True)
            self._col.addWidget(lab)

        actions = [a for a in snap.get("buttons") or [] if a in BUTTON_KEYS]
        if actions:
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 4, 0, 0)
            h.setSpacing(8)
            for i, action in enumerate(actions):
                btn = QPushButton(ui(lang, BUTTON_KEYS[action]))
                btn.setObjectName("primary" if i == 0 and action in ("yes", "undo") else "small")
                btn.setFixedHeight(30)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setProperty("action", action)
                btn.clicked.connect(lambda _=False, a=action: self._click(a))
                h.addWidget(btn)
            h.addStretch(1)
            self._col.addWidget(row)

    def _step_row(self, step: dict) -> QWidget:
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        glyph, color = MARKS.get(str(step.get("state") or ""), MARKS[""])
        mark = PlainLabel(f"<span style='color:{color}'>{glyph}</span>")
        mark.setTextFormat(Qt.TextFormat.RichText)
        mark.setFixedWidth(14)
        mark.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        h.addWidget(mark)
        kind = str(step.get("kind") or "")
        tag = ui(self.lang, "agent_kind_" + kind) if kind in ("look", "pc") else ""
        bits = f"<b>{_esc(step.get('say'))}</b>"
        if tag:
            bits += f" <span style='color:{TEXT_3}'>· {_esc(tag)}</span>"
        if step.get("why"):
            bits += f"<br><span style='color:{TEXT_2}'>{_esc(step['why'])}</span>"
        lab = _label(bits, size=13, color=TEXT if step.get("state") != "skipped" else TEXT_3, rich=True)
        lab.setWordWrap(True)
        h.addWidget(lab, 1)
        return row

    def _click(self, action: str) -> None:
        for b in self.findChildren(QPushButton):
            b.setEnabled(False)  # one answer per moment; the next snapshot draws the next buttons
        self.answered.emit(f"agent:{action}:{self.snap.get('task_id', '')}")
