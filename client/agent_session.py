"""client/agent_session.py - the app's side of a level-3 agent task (W4, docs/agentic/BUILD_ARCHITECTURE.md).

No Qt here: this runs in main.py's process. The card itself is drawn by client/gui/agent_card.py in the UI
process, from the snapshot this module sends (HudClient.agent_card). Pieces:

  SocketTap / attach()  - sees every `agent_*` message the server sends, inside a turn (client/net.py's pump
                          ignores unknown types, so they are taken off the socket one level below it) and
                          between turns (an idle reader runs only while a task is in flight).
  CardModel             - the card's state: steps with their reasons, ticks, the result, the buttons.
  AgentVoice            - one worker thread that speaks the progress lines, the pitch and the result line
                          (never a line per step: the player is playing). Source order: audio the server
                          attached, a baked clip for the line's key, the player's own voice key; else the
                          line is only shown (the card and the tray say it).
  AgentSession          - ties them: agent_pc_call -> client/agent/dispatch.PcCallRunner (off the UI and
                          audio threads) -> agent_pc_result; clicks and spoken replies -> agent_reply /
                          agent_cancel / agent_undo; Desfazer runs the task's journal on this PC.

Player rules (all code, never a model judgment): nothing changes before the yes (the Journal exists only
after it); "só os mods" only when the plan mixes kinds; a spoken word is a reply only when it is on the
closed lists below (anything else is a normal question and the plan keeps waiting); the in-game pane opens
only for a step that carries pictures (D5) - a lag or crash task never opens it.
"""
from __future__ import annotations

import base64
import json
import queue
import re
import threading
import time
import uuid
from collections import deque

# ---- the closed reply lists (copied from server/agent_contract.py; eval/agent_card_harness.py checks they
# match, so the app and the server always read a spoken reply the same way) ---------------------------------
YES = {"sim", "pode", "pode sim", "pode fazer", "faz", "faz tudo", "tudo", "manda ver", "bora", "claro",
       "ok", "beleza", "quero", "isso", "vai", "pode ir",
       "yes", "yeah", "yep", "sure", "go ahead", "do it", "all", "everything",
       "sí", "si", "dale", "hazlo", "todo", "claro que sí", "vale", "adelante"}
ONLY_MODS = {"só os mods", "so os mods", "só mods", "so mods", "apenas os mods", "só mod",
             "only the mods", "just the mods", "mods only", "only mods",
             "solo los mods", "sólo los mods", "solo mods"}
# "no" / "cancel" words: a plan waiting -> agent_reply "no"; a task running -> agent_cancel.
STOP = {"não", "nao", "cancelar", "cancela", "cancele", "para", "pare", "parar", "chega", "deixa", "deixa pra lá",
        "agora não", "no", "nope", "cancel", "stop", "never mind", "not now",
        "cancela todo", "detente", "déjalo", "ahora no"}
CLICKS = ("yes", "only_mods", "no", "cancel", "undo")
# "desfaz", said while the card shows Desfazer (owner, 2026-12-22: the button is not the only way). Whole lines only:
# "volta" or "como desfazer?" alone may be about the game, so they stay questions.
_UNDO_WORDS = {
    "desfaz", "desfaça", "desfaca", "desfazer", "volta tudo", "volta como estava", "volta como era", "volta ao que era",
    "volta tudo como estava", "deixa como estava", "bota como estava", "coloca como estava",
    "volta do jeito que estava", "deixa do jeito que estava",
    "undo", "revert", "put it back", "put it back how it was", "put everything back", "change it back",
    "deshaz", "deshacer", "deshazlo", "vuelve como estaba", "déjalo como estaba", "dejalo como estaba",
    "deja todo como estaba", "ponlo como estaba"}
_UNDO_BEFORE = ("pode", "quero", "quero que você", "agora", "não gostei", "nao gostei", "então", "you can", "please",
                "i want to", "i didn't like it", "now", "puedes", "quiero", "ahora", "no me gustó", "no me gusto")
_UNDO_AFTER = ("isso", "tudo", "tudo isso", "aí", "ai", "pra mim", "agora", "essa mudança", "essas mudanças", "a mudança",
               "as mudanças", "o que você fez", "o que vc fez", "it", "that", "this", "it all", "everything", "all of it",
               "the change", "the changes", "what you did", "for me", "now", "eso", "esto", "todo", "el cambio",
               "los cambios", "lo que hiciste", "ahora")

PCM_BYTES_S = 48_000  # 24 kHz mono s16le
PROGRESS_KEYS = ("looking", "pc_specs", "installed_list", "game_info", "crash_summary", "curated_search",
                 "curated_versions", "still", "wait_close", "opening", "opening_2")


def _norm(text: str) -> str:
    t = re.sub(r"[.!?,;:]+", " ", (text or "").strip().lower())
    t = re.sub(r"^(ei|hey|oi|ok)?\s*ombri\s+", "", t.strip())
    return re.sub(r"\s+", " ", t).strip()


def classify(text: str) -> str | None:
    """'yes' | 'only_mods' | 'no' for a reply on the closed lists, None for anything else."""
    t = _norm(text)
    if t in YES:
        return "yes"
    if t in ONLY_MODS:
        return "only_mods"
    if t in STOP:
        return "no"
    return _said_together(t)


def undo_said(text: str) -> bool:
    """The whole line asks to undo ("desfaz isso, por favor"). Closed lists: one word outside them = not an undo.
    "Desfaz?" is a question, like "sim?" is."""
    if "?" in (text or ""):
        return False
    t = _norm(text)
    for polite in _POLITE:
        t = re.sub(rf"^{polite}\b|\b{polite}$", "", t).strip()
    for before in sorted(_UNDO_BEFORE, key=len, reverse=True):
        if t.startswith(before + " "):
            t = t[len(before) + 1:]
            break
    if t in _UNDO_WORDS:
        return True
    return any(t.endswith(" " + after) and t[:-len(after) - 1] in _UNDO_WORDS for after in _UNDO_AFTER)


_POLITE = ("por favor", "please", "obrigado", "obrigada", "gracias", "thanks")


def _said_together(t: str) -> str | None:
    """Several reply words in one breath ("sim, pode fazer", "sim, só os mods, por favor"): a reply only when EVERY
    word belongs to a list. Any no wins, then "only the mods". One word outside ("sim, mas e a memória?") = None."""
    words, kinds, i = re.sub(r"[^\w\s']", " ", t).split(), set(), 0
    while i < len(words):
        for n in range(min(4, len(words) - i), 0, -1):
            part = " ".join(words[i:i + n])
            kind = ("no" if part in STOP else "only_mods" if part in ONLY_MODS else "yes" if part in YES
                    else "" if part in _POLITE else None)
            if kind is not None:
                kinds.add(kind)
                i += n
                break
        else:
            return None
    return next((k for k in ("no", "only_mods", "yes") if k in kinds), None)


# ---- the card ----------------------------------------------------------------------------------------------
class CardModel:
    """One task's card. Phases: looking -> plan -> running -> result (-> undoing -> undone). `snapshot()` is
    what the UI draws, whole, every time something changes (a lost message can't leave it half-updated)."""

    def __init__(self, task_id: str, job: str = "", lang: str = "pt") -> None:
        self.task_id = task_id
        self.job = job
        self.lang = lang
        self.phase = "looking"
        self.progress = ""
        self.steps: list[dict] = []
        self.choices: list[str] = []
        self.pitch = ""
        self.reply = ""          # what the player chose: yes | only_mods | no
        self.cancelling = False
        self.result: dict | None = None
        self.note = ""           # a line the app itself adds (Desfazer's outcome, a lost connection)
        self.undo_offered = False
        self.closed = False      # the server's agent_result (or a lost connection) ended the task

    def mixed(self) -> bool:
        kinds = {s.get("kind") for s in self.steps}
        return "mod" in kinds and len(kinds) > 1

    def buttons(self) -> list[str]:
        if self.phase == "looking":
            return [] if self.cancelling else ["cancel"]
        if self.phase == "plan":
            return ["yes", "only_mods", "no"] if ("only_mods" in self.choices and self.mixed()) else ["yes", "no"]
        if self.phase == "running":
            return [] if self.cancelling else ["cancel"]
        if self.phase == "result" and self.undo_offered:
            return ["undo"]
        return []  # "ending" (a "no" sent, the server's line on its way), "undoing", "undone"

    def snapshot(self) -> dict:
        return {"task_id": self.task_id, "job": self.job, "lang": self.lang, "phase": self.phase,
                "progress": self.progress, "pitch": self.pitch, "reply": self.reply,
                "cancelling": self.cancelling, "note": self.note,
                "steps": [dict(s) for s in self.steps], "result": dict(self.result) if self.result else None,
                "buttons": self.buttons()}


# ---- the voice -----------------------------------------------------------------------------------------------
class LineStream:
    """One line's audio as the server sends it (`agent_audio` pieces): taken in `seq` order, each handed out as
    soon as it is the next one, without waiting for `last`."""

    WAIT = 8.0   # no piece for this long (a typed question has no audio, a lost link): the line ends
    MAX = 400    # ~200 s of speech: anything past it is not one of our lines

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._pieces: dict[int, bytes] = {}
        self._next = 0
        self._last: int | None = None
        self.closed = False   # played, cut, or spoken another way: later pieces are dropped
        self.started = False  # something of it was handed to the speakers

    def put(self, seq, pcm: bytes, last: bool) -> None:
        with self._cond:
            if self.closed or not isinstance(seq, int) or not self._next <= seq < self.MAX:
                return
            self._pieces.setdefault(seq, pcm)
            if last:
                self._last = seq
            self._cond.notify_all()

    def close(self) -> None:
        with self._cond:
            self.closed = True
            self._pieces.clear()
            self._cond.notify_all()

    def complete(self) -> bool:
        """Nothing more will come for it (or nobody wants it)."""
        with self._cond:
            return self.closed or (self._last is not None
                                   and all(n in self._pieces for n in range(self._next, self._last + 1)))

    def first(self) -> bool:
        """Waits for the first piece; False when the line has no audio."""
        with self._cond:
            self._cond.wait_for(lambda: self.closed or self._next in self._pieces, self.WAIT)
            return not self.closed and bool(self._pieces.get(self._next))

    def pieces(self):
        while True:
            with self._cond:
                if not self._cond.wait_for(lambda: self.closed or self._next in self._pieces, self.WAIT) or self.closed:
                    return
                n, self._next = self._next, self._next + 1
                pcm = self._pieces.pop(n)
                end = n == self._last
            if pcm:
                self.started = True
                yield pcm
            if end:
                return


class AgentVoice:
    """Speaks agent lines on its own thread, in order, never two at once. `say(kind, key, text, audio)`:
    kind "progress" keeps only the NEWEST waiting progress line (a slow clip never builds a backlog) and is
    dropped once a main line is waiting (a "still" filler is spoken only after FILLER_GAP s of silence,
    so it rarely holds the plan back); kind "main" (the pitch, the result, the launch announce) always
    plays. Sources, in order: `audio` (PCM the server attached), play_clip("agent_" + key), own_say(text), then
    `stream` (LineStream: the server's pieces, played as they come). The first that speaks is the only one.
    `log` keeps (asked_at, started_at, key, voiced) for the harness and the telemetry."""

    FILLER_GAP = 2.5  # live run 4 (2026-12-16): two queued fillers made the plan's voice wait 1.7 s

    def __init__(self, play_pcm=None, load_clip=None, own_say=None, clock=time.monotonic,
                 play_stream=None) -> None:
        self._play_stream = play_stream  # (iterator of PCM pieces, cancel Event) -> None, one open output for all
        self._play_pcm = play_pcm      # (pcm, cancel Event) -> None, blocking until played or cancelled
        self._load_clip = load_clip    # name -> PCM | None (a baked line for this voice)
        self._own_say = own_say        # (text, cancel Event) -> bool, blocking; the player's own voice key
        self._clock = clock
        self._lock = threading.Lock()
        self._main: deque = deque()
        self._progress = None
        self._wake = threading.Event()
        self._answer_playing = False
        self._cut = threading.Event()
        self._stream: LineStream | None = None  # the one being spoken
        self.log: list[dict] = []
        self.on_said = None  # (entry) after each line, said or not: the app's own log (a line nobody heard left no trace)
        self.speaking = False
        self._quiet_since: float | None = None  # when the last line ended; None = nothing said yet
        threading.Thread(target=self._run, name="agent-voice", daemon=True).start()

    def say(self, kind: str, key: str, text: str, audio: bytes | None = None, done: threading.Event | None = None,
            stream: LineStream | None = None):
        item = {"kind": kind, "key": key, "text": text or "", "audio": audio, "asked": self._clock(), "done": done,
                "stream": stream}
        with self._lock:
            if kind == "main":
                self._main.append(item)
                self._progress = None
            elif key == "still" and (self.speaking or self._progress is not None or (
                    self._quiet_since is not None and item["asked"] - self._quiet_since < self.FILLER_GAP)):
                if done is not None:
                    done.set()
            elif not self._main:
                self._progress = item
            elif done is not None:
                done.set()
        self._wake.set()

    def stop(self) -> None:
        """The player pressed a key (a new question, a reply): what is playing stops, nothing waiting plays."""
        with self._lock:
            waiting = list(self._main) + ([self._progress] if self._progress else [])
            self._main.clear()
            self._progress = None
            self._cut.set()
            if self._stream is not None:
                self._stream.close()
        for item in waiting:
            if item.get("stream") is not None:
                item["stream"].close()
            if item.get("done") is not None:
                item["done"].set()

    def idle(self) -> bool:
        with self._lock:
            return not self._main and self._progress is None and not self.speaking

    def hold_for_answer(self, playing: bool) -> None:
        """Keep receiving lines while the answer plays. A newer line can still replace waiting progress."""
        with self._lock:
            self._answer_playing = playing
        if not playing:
            self._wake.set()

    def _next(self):
        with self._lock:
            if self._answer_playing:
                return None
            if self._main:
                item = self._main.popleft()
            else:
                item, self._progress = self._progress, None
            if item is not None:
                self._cut.clear()  # under the lock: a stop() right after this one still cuts it
                self._stream = item["stream"]
                self.speaking = True
            return item

    def _run(self) -> None:
        while True:
            self._wake.wait()
            self._wake.clear()
            while True:
                item = self._next()
                if item is None:
                    break
                entry = {"key": item["key"], "kind": item["kind"], "text": item["text"], "asked": item["asked"],
                         "started": self._clock(), "voiced": False}
                try:
                    entry["voiced"] = self._speak(item)
                except Exception:  # noqa: BLE001 - a dead audio device never stops the task
                    entry["voiced"] = False
                finally:
                    if item["stream"] is not None:
                        item["stream"].close()  # said (or cut): its late pieces are never spoken
                    self._stream = None
                    entry["ended"] = self._quiet_since = self._clock()
                    self.speaking = False
                    self.log.append(entry)
                    if self.on_said is not None:
                        try:
                            self.on_said(entry)
                        except Exception:  # noqa: BLE001 - a log line never stops the voice
                            pass
                    if item.get("done") is not None:
                        item["done"].set()

    def _speak(self, item) -> bool:
        pcm = item["audio"]
        if not pcm and self._load_clip is not None and item["key"]:
            pcm = self._load_clip("agent_" + item["key"])
        if pcm and self._play_pcm is not None:
            self._play_pcm(pcm, self._cut)
            return True
        if self._own_say is not None and item["text"] and self._own_say(item["text"], self._cut):
            return True
        stream = item["stream"]
        if stream is None or self._play_stream is None or self._cut.is_set() or not stream.first():
            return False
        self._play_stream(stream.pieces(), self._cut)
        return stream.started


class AskDue(threading.Event):
    """Set when a line that asks the player something has been said: the mic then opens for the answer, with no F8
    (owner, 2026-12-18). A trigger of the voice loop (client/capture.prompt_scene) through AgentSession.ask_due."""

    FRESH_S = 10.0  # an older question never opens the mic by surprise

    def __init__(self, clock=time.monotonic) -> None:
        super().__init__()
        self._clock, self.at = clock, 0.0

    def set(self) -> None:
        self.at = self._clock()
        super().set()

    def fresh(self) -> bool:
        return self.is_set() and self._clock() - self.at < self.FRESH_S


class AskTrigger:
    """What the voice loop polls: pressed() once Ombri has finished asking."""
    name = hotkey = "agent_ask"

    def __init__(self, agent) -> None:
        self._agent = agent

    def pressed(self) -> bool:
        return self._agent.ask_waiting()

    def clear(self) -> None:
        """Not a reset: a question is only removed by AgentSession.ask_taken()."""


# ---- the socket ------------------------------------------------------------------------------------------------
class SocketTap:
    """Wraps the session's WebSocket. recv() hands every `agent_*` text message to `sink` and goes on reading,
    so client/net.py's turn pump and live transcript never see one (they'd drop it as unknown). Anything else
    is returned exactly as before. Messages the idle reader took between turns but that belong to the next
    turn are held and returned first, in order."""

    def __init__(self, ws, sink) -> None:
        self._ws = ws
        self._sink = sink
        self._held: deque = deque()

    def __getattr__(self, name):
        return getattr(self._ws, name)

    def _agent(self, raw) -> bool:
        if not isinstance(raw, str) or '"agent_' not in raw[:48]:
            return False
        try:
            msg = json.loads(raw)
        except ValueError:
            return False
        if not isinstance(msg, dict) or not str(msg.get("type", "")).startswith("agent_"):
            return False
        try:
            self._sink(msg)
        except Exception:  # noqa: BLE001 - a bad handler never breaks the turn's socket
            pass
        return True

    def recv(self, timeout=None, **kw):
        if self._held:
            return self._held.popleft()
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            left = None if deadline is None else max(0.0, deadline - time.monotonic())
            raw = self._ws.recv(timeout=left, **kw) if left is not None else self._ws.recv(**kw)
            if not self._agent(raw):
                return raw
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError

    def pump_agent(self, timeout: float) -> None:
        """The idle reader's read: agent messages to the sink, anything else held for the next turn."""
        raw = self._ws.recv(timeout=timeout)
        if not self._agent(raw):
            self._held.append(raw)


def attach(session, sink) -> None:
    """Puts a SocketTap on `session`'s connection now and on every one it makes later (reconnects, the
    keepalive). client/net.py itself is untouched."""
    if getattr(session, "_agent_tap_sink", None) is not None:
        session._agent_tap_sink = sink
        return
    session._agent_tap_sink = sink
    orig = session.connect

    def wrap():
        ws = session._ws
        if ws is not None and not isinstance(ws, SocketTap):
            session._ws = SocketTap(ws, lambda m: session._agent_tap_sink(m))

    def connect(*a, **kw):
        name = orig(*a, **kw)
        wrap()
        return name

    session.connect = connect
    wrap()


# ---- the task -------------------------------------------------------------------------------------------------
class AgentSession:
    """The app's side of one task at a time. Thread-safe: messages come from the socket's reader (a turn's
    pump or the idle reader), clicks from the UI's reader thread, spoken replies from the voice loop."""

    IDLE_POLL = 0.05
    EXPECT_S = 15.0  # after a turn that started a task: how long to read for its first message

    def __init__(self, *, ui, voice: AgentVoice, send=None, session=None, lang="pt", game_dir=None,
                 running_check=None, runner=None, journal_factory=None, launcher_dir=None, clock=time.monotonic,
                 telemetry=None, call_kwargs: dict | None = None) -> None:
        self.ui = ui
        self.voice = voice
        self.session = session
        self._send_fn = send
        self.lang = lang
        self._game_dir = game_dir              # () -> folder | None, read at each call
        self._running_check = running_check
        self._launcher_dir = launcher_dir
        self._call_kwargs = dict(call_kwargs or {})  # extra dispatch.call() arguments (a harness's stub CDN, fake game)
        self._journal_factory = journal_factory
        self._clock = clock
        self._telemetry = telemetry or (lambda line: None)
        if telemetry is not None:  # the key and whether it was heard, never the words
            self.voice.on_said = lambda e: self._telemetry(
                f"  [agente] fala {e['key']}: {'dita' if e['voiced'] else 'SEM VOZ'} "
                f"(esperou {e['started'] - e['asked']:.1f} s, durou {e['ended'] - e['started']:.1f} s)")
        self._lock = threading.RLock()
        self._ask: AskDue | None = None        # the question being said, or said and not listened for yet
        self._result_at = 0.0                  # when the last job ended: "desfaz" is about the newest change
        self._undo_asked = 0.0                 # when "Quer que eu desfaça?" was said: only then is a "sim" its answer
        self.ask_due = AskTrigger(self)
        self._send_lock = threading.Lock()
        self.card: CardModel | None = None
        self.journal = None
        self._changes: list = []               # this task's change/verify Futures (a lost link waits on them)
        self._streams: dict[str, LineStream] = {}  # this task's lines whose audio may come in pieces
        self._expect_until = 0.0               # a turn just started a task on the server: read for it
        self._ws = None                        # the connection the task runs on (a new one = the task is gone)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self.events: list[tuple[float, str, dict]] = []   # (time, what, detail): the harness's timeline
        self._runner = runner                  # client/agent/dispatch.PcCallRunner, made at the first PC call
        if session is not None:
            attach(session, self.handle)
            threading.Thread(target=self._idle_reader, name="agent-idle-reader", daemon=True).start()

    # -- state -----------------------------------------------------------------------------------
    @property
    def active(self) -> bool:
        c = self.card
        return c is not None and not c.closed

    @property
    def waiting_reply(self) -> bool:
        c = self.card
        return c is not None and c.phase == "plan"

    # -- a question to the player: the mic opens for the answer (client/main.py) ---------------------
    UNDO_ASK_S = 60.0

    def undo_asked(self) -> bool:
        """"Quer que eu desfaça?" was just asked and not answered yet."""
        c = self.card
        return (c is not None and c.phase == "result" and c.undo_offered and bool(self._undo_asked)
                and self._clock() - self._undo_asked < self.UNDO_ASK_S)

    def can_undo(self, newer: float = 0.0) -> bool:
        """The card shows Desfazer, and nothing else changed the game since that job. `newer`: when the last skin or mod
        change outside a job happened (time.monotonic): after one, "desfaz" is not about the old job."""
        c = self.card
        return c is not None and c.phase == "result" and c.undo_offered and self._result_at > newer

    def asking(self) -> bool:
        return self.waiting_reply or self.undo_asked()

    def ask_waiting(self) -> bool:
        ask = self._ask
        return ask is not None and ask.fresh() and self.asking()

    def ask_taken(self) -> None:
        """The mic is opening for it, or the player pressed a key first."""
        self._ask = None

    def _note(self, what: str, **detail) -> None:
        self.events.append((self._clock(), what, detail))

    def _show(self) -> None:
        if self.card is not None:
            snap = self.card.snapshot()
            self._note("card", phase=snap["phase"], buttons=snap["buttons"])
            try:
                self.ui.agent_card(snap)
            except Exception:  # noqa: BLE001 - the UI process may be gone; the task goes on
                pass

    # -- sending ---------------------------------------------------------------------------------
    def send(self, msg: dict) -> bool:
        self._note("sent", type=msg.get("type"), **{k: v for k, v in msg.items() if k in ("reply", "call_id", "error")})
        try:
            with self._send_lock:
                if self._send_fn is not None:
                    self._send_fn(msg)
                    return True
                ws = getattr(self.session, "_ws", None)
                if ws is None:
                    raise ConnectionError("no connection")
                ws.send(json.dumps(msg))
                return True
        except Exception:  # noqa: BLE001 - a dead link: handled as a lost connection
            self._lost()
            return False

    def start(self, job: str) -> str:
        """agent_start (dev/harness only until the server's session.py hook starts tasks from a question)."""
        task_id = uuid.uuid4().hex[:16]
        with self._lock:
            self._begin(task_id, job)
            self._show()  # the card is there before the server's first line
        self.send({"type": "agent_start", "task_id": task_id, "job": job, "lang": self.lang})
        return task_id

    def _begin(self, task_id: str, job: str = "") -> None:
        self.voice.stop()  # an older task's line never talks over this one
        self._streams = {}
        self._expect_until = 0.0
        self.card = CardModel(task_id, job, self.lang)
        self.journal = None
        self._changes = []
        self._ws = getattr(self.session, "_ws", None)
        self._wake.set()

    def expect(self) -> None:
        """A question's turn ended with outcome "agent": the server starts the task now, and its messages come
        after the turn, when nothing else reads the socket."""
        with self._lock:
            if not self.active:
                self._ws = getattr(self.session, "_ws", None)
                self._expect_until = self._clock() + self.EXPECT_S
        self._wake.set()

    def _listening(self) -> bool:
        """The idle reader has something to read for: a task, one about to start, or the result's voice."""
        return (self.active or self._clock() < self._expect_until
                or any(not s.complete() for s in list(self._streams.values())))

    def _drop_streams(self) -> None:
        self._expect_until = 0.0
        for s in self._streams.values():
            s.close()

    def _say_line(self, key: str, text: str, msg: dict, asks: bool = False) -> None:
        """The pitch or the result: with its audio when attached, else its pieces follow (agent_audio)."""
        audio = self._audio(msg)
        stream = None
        if audio is None and text:
            stream = self._streams[key] = LineStream()
        self._ask = AskDue(self._clock) if asks else None
        self.voice.say("main", key, text, audio, done=self._ask, stream=stream)

    def _on_audio(self, msg: dict) -> None:
        stream = self._streams.get(str(msg.get("key") or ""))
        if stream is not None:  # a line never shown, or one that came with its audio: nothing to say
            stream.put(msg.get("seq"), (self._audio(msg) or b""), msg.get("last") is True)

    # -- the server's messages ---------------------------------------------------------------------
    def handle(self, msg: dict) -> bool:
        """One `agent_*` message from the server; True when it was one. Never blocks for long: PC calls go to
        the runner, voice to the voice thread, the card to the UI's queue."""
        mtype = str(msg.get("type", ""))
        if not mtype.startswith("agent_"):
            return False
        task_id = str(msg.get("task_id", ""))
        self._note("recv", type=mtype, key=msg.get("key"), n=msg.get("n"), state=msg.get("state"))
        with self._lock:
            card = self.card
            if card is not None and card.task_id != task_id and card.phase == "plan" and mtype == "agent_result" \
                    and msg.get("outcome") == "limit":
                self._begin(task_id, str(msg.get("job", "")))  # the server dropped that plan for the new words, then hit
                card = self.card                               # the day's limit: a yes to the old card would do nothing
            if card is None or card.task_id != task_id:
                if mtype in ("agent_progress", "agent_plan", "agent_pc_call") or (
                        mtype == "agent_result" and card is None):
                    self._begin(task_id, str(msg.get("job", "")))   # a task the server started from a question
                    card = self.card
                elif mtype == "agent_result" and msg.get("outcome") in ("busy", "limit"):
                    self._not_started(msg)
                    return True
                else:
                    return True  # another task's stray message
            if mtype == "agent_progress":
                self._on_progress(msg)
            elif mtype == "agent_plan":
                self._on_plan(msg)
            elif mtype == "agent_step":
                self._on_step(msg)
            elif mtype == "agent_result":
                self._on_result(msg)
            elif mtype == "agent_undo_said":  # how the spoken undo ended, in the answers' voice
                self.voice.say("main", "undo", str(msg.get("say") or ""), self._audio(msg))
            elif mtype == "agent_audio":
                self._on_audio(msg)
            elif mtype == "agent_pc_call":
                self._on_pc_call(msg)
        return True

    @staticmethod
    def _audio(msg: dict) -> bytes | None:
        """PCM the server may attach to a spoken line (optional `audio`, base64 24 kHz mono s16le)."""
        a = msg.get("audio")
        if not isinstance(a, str) or not a:
            return None
        try:
            return base64.b64decode(a)
        except (ValueError, TypeError):
            return None

    def _on_progress(self, msg: dict) -> None:
        card = self.card
        key = str(msg.get("key") or "still")
        if card.phase != "looking" and not (key in ("wait_close", "opening", "opening_2") and card.phase == "running"):
            return  # a late line after the plan: the card already moved on. Only the yes given while playing
            # (0.2.3) has one: "Combinado. Quando você fechar o jogo, eu aplico e confiro."
        card.progress = str(msg.get("say") or "")
        self._show()
        self.voice.say("progress", key if key in PROGRESS_KEYS else "still", card.progress, self._audio(msg))

    def _not_started(self, msg: dict) -> None:
        """A second job the server didn't start. Always said (owner's trial, 2026-12-22: four requests met silence); the
        card stays the first job's, with its yes or its Desfazer. A plan still waiting: the mic opens for the yes again."""
        card, say = self.card, str(msg.get("say") or "")
        waiting = card.phase == "plan" and msg.get("outcome") == "busy"
        card.note = say
        self._show()
        self._say_line("not_started", say, msg, asks=waiting)
        try:
            self.ui.remind(say)
        except Exception:  # noqa: BLE001
            pass

    def _on_plan(self, msg: dict) -> None:
        card = self.card
        steps = msg.get("steps") if isinstance(msg.get("steps"), list) else []
        card.steps = [{"n": int(s.get("n") or i), "say": str(s.get("say") or ""), "why": str(s.get("why") or ""),
                       "kind": str(s.get("kind") or "mod"), "tool": str(s.get("tool") or ""), "state": "",
                       **({"visual": s["visual"]} if isinstance(s.get("visual"), dict) else {})}
                      for i, s in enumerate(steps, 1) if isinstance(s, dict)]
        card.choices = [str(c) for c in msg.get("choices") or [] if isinstance(c, str)]
        card.pitch = str(msg.get("pitch") or "")
        card.note = str(msg.get("note") or "")  # the mods that could not be checked
        card.phase = "plan"
        card.progress = ""
        if msg.get("job"):
            card.job = str(msg["job"])
        self._show()
        self._say_line("plan", str(msg.get("spoken") or card.pitch), msg, asks=True)  # the short one; the card has it all

    def _on_step(self, msg: dict) -> None:
        card = self.card
        n, state = msg.get("n"), str(msg.get("state") or "")
        if card.phase == "plan":
            card.phase = "running"
        for s in card.steps:
            if s["n"] == n and state in ("running", "done", "failed", "skipped"):
                s["state"] = state
                if state == "running" and isinstance(s.get("visual"), dict):
                    # D5: a step with pictures (a shader choice) is the ONLY way an agent task opens the pane
                    try:
                        self.ui.visual(s["visual"])
                    except Exception:  # noqa: BLE001
                        pass
        self._show()  # a tick on the card; no voice per step while the player plays

    def _on_result(self, msg: dict) -> None:
        card = self.card
        card.result = {"outcome": str(msg.get("outcome") or ""), "verified": msg.get("verified") is True,
                       "done": int(msg.get("done") or 0), "undo_available": msg.get("undo_available") is True,
                       "say": str(msg.get("say") or "")}
        card.phase = "result"
        self._result_at = self._clock()
        self._telemetry(f"  [agente] fim: {card.result['outcome']}")
        card.closed = True
        card.cancelling = False
        card.undo_offered = card.result["undo_available"] and self._undo_source() is not None
        put_back = self.journal is not None and self.journal.undone and card.result["outcome"] == "not_verified"
        for s in card.steps:
            if s["state"] == "":
                s["state"] = "skipped"
            elif put_back and s["state"] == "done":
                s["state"] = "undone"  # the server had it all put back before saying "Não consegui"
        self._show()
        asks = card.result["outcome"] in ("not_verified", "cancelled") and card.undo_offered  # "Quer que eu desfaça?"
        self._undo_asked = self._clock() if asks else 0.0
        self._say_line("result_" + card.result["outcome"], card.result["say"], msg, asks=asks)
        try:
            if card.result["say"]:
                self.ui.remind(card.result["say"])  # the tray says it too: the chat may be hidden
        except Exception:  # noqa: BLE001
            pass

    def _on_pc_call(self, msg: dict) -> None:
        tool = str(msg.get("tool") or "")
        audio = self._audio(msg) if tool == "launch_check" else None
        kwargs = {"game_dir": self._dir(), "journal": self.journal, "announce": lambda line: self._announce(line, audio),
                  "language": self.lang}
        if self._running_check is not None:
            kwargs["running_check"] = self._running_check
        if self._launcher_dir is not None:
            kwargs["launcher_dir"] = self._launcher_dir
        kwargs.update(self._call_kwargs)
        if msg.get("game"):
            # this app only finds the default game's folder: another game's task must never run on it
            kwargs["game_dir"] = None
        if kwargs["game_dir"] is None:
            self.send({"type": "agent_pc_result", "task_id": msg.get("task_id"), "call_id": msg.get("call_id"),
                       "ok": False, "error": "refused", "reason": "no_game_folder"})
            return
        fut = self.runner.submit(msg, **kwargs)  # never blocks: reads on 4 threads, changes one at a time
        if str(msg.get("phase")) in ("change", "verify") or tool == "launch_check":
            self._changes.append(fut)

    @property
    def runner(self):
        """Made at the first agent_pc_call, so an app that never runs a task never imports client/agent/
        (speed rule 1: the question path pays nothing for the agent)."""
        if self._runner is None:
            from client.agent.dispatch import PcCallRunner
            self._runner = PcCallRunner(self._pc_reply)
        return self._runner

    def _pc_reply(self, body: dict) -> None:
        """From a runner worker thread: the agent_pc_result goes out at once."""
        res = body.get("result")
        if isinstance(res, dict) and "main_menu" in res:
            self._telemetry(f"  [agente] jogo aberto pra conferir: {res.get('result')} em {res.get('seconds')} s")
        self.send({"type": "agent_pc_result", **body})

    def _dir(self):
        try:
            return self._game_dir() if callable(self._game_dir) else self._game_dir
        except Exception:  # noqa: BLE001
            return None

    def _announce(self, line: str, audio: bytes | None = None) -> None:
        """client/agent/launch_check.py calls this BEFORE the game window opens: the card says it and the voice
        says it, with the audio the server sent on the call. Waited for while it plays, so the window never
        comes first; with no audio the player's own voice may say it, and a silence is waited 2 s at most."""
        with self._lock:
            if self.card is not None:
                self.card.note = str(line)
                self._show()
        done = threading.Event()
        self.voice.say("main", "launch_check", str(line), audio, done=done)
        done.wait(min(12.0, len(audio) / PCM_BYTES_S + 2.0) if audio else 2.0)

    # -- the player ------------------------------------------------------------------------------
    def click(self, action: str, task_id: str = "") -> None:
        """A card button: yes | only_mods | no | cancel | undo."""
        with self._lock:
            card = self.card
            if card is None or (task_id and task_id != card.task_id) or action not in CLICKS:
                return
            self._note("click", action=action)
            if action == "undo":
                if card.undo_offered and card.phase == "result":
                    self._undo()
                return
            if card.phase == "plan":
                choice = "no" if action == "cancel" else action
                if choice == "only_mods" and "only_mods" not in card.buttons():
                    return
                self._reply(choice)
            elif card.phase in ("looking", "running") and action in ("cancel", "no"):
                self._cancel()

    def heard(self, text: str, newer: float = 0.0) -> str | None:
        """A spoken (or typed) line while a task is on: what it was ("yes" | "only_mods" | "no" for a plan,
        "cancel" for a running task, "undo" after a job; `newer`: see can_undo) when it was a reply and was handled - the loop then starts no question -
        else None. Closed lists only; anything else stays a normal question."""
        if not text:
            return None
        with self._lock:
            card = self.card
            if self.can_undo(newer) and undo_said(text):
                self._undo_asked = 0.0
                self._note("heard", choice="undo")
                self._undo(spoken=True)
                return "undo"
            if self.undo_asked():
                choice = classify(text)
                self._undo_asked = 0.0  # answered, or the talk moved on: a later "sim" is never this one's
                if choice == "yes":
                    self._undo(spoken=True)
                return choice if choice in ("yes", "no") else None
            if card is None or card.phase not in ("looking", "plan", "running"):
                return None
            choice = classify(text)
            if choice is None:
                return None
            self._note("heard", choice=choice)
            if card.phase == "plan":
                self._reply(choice)  # "só os mods" on a plan that doesn't mix: the server reads it (all / none)
                return choice
            if choice == "no":
                self._cancel()
                return "cancel"
            return None  # "sim" while it looks or runs: nothing to answer, a normal question

    def _reply(self, choice: str) -> None:
        card = self.card
        card.reply = choice
        if choice in ("yes", "only_mods"):
            self._open_journal()
        card.phase = "running" if choice in ("yes", "only_mods") else "ending"
        self.voice.stop()  # the pitch stops: the player answered
        self._show()
        self.send({"type": "agent_reply", "task_id": card.task_id, "reply": choice})

    def _open_journal(self) -> None:
        """The yes reached this PC: only now may a change happen (client/agent/journal.py's own gate)."""
        if self.journal is not None:
            return
        root = self._dir()
        if root is None:
            return
        try:
            if self._journal_factory is not None:
                self.journal = self._journal_factory(root)
            else:
                from client.agent.journal import Journal
                kw = {"running_check": self._running_check} if self._running_check is not None else {}
                if self._launcher_dir is not None:
                    kw["launcher_dir"] = self._launcher_dir
                self.journal = Journal(root, accepted=True, **kw)
        except Exception as exc:  # noqa: BLE001 - a folder the journal refuses: every change is refused
            self._telemetry(f"  [agente] diário recusado: {type(exc).__name__}")
            self.journal = None

    def _cancel(self) -> None:
        card = self.card
        if card.cancelling:
            return
        card.cancelling = True
        self.voice.stop()
        self._show()
        self.send({"type": "agent_cancel", "task_id": card.task_id})

    # -- Desfazer ---------------------------------------------------------------------------------
    def _undo_source(self):
        if self.journal is not None:
            return self.journal
        return None

    def _undo(self, spoken: bool = False) -> None:
        """`spoken`: asked by voice, so the outcome is said too (the server has the line's audio), on every outcome."""
        card = self.card
        self.voice.stop()
        journal = self._undo_source()
        card.phase = "undoing"
        card.note = ""
        self._show()
        task_id = card.task_id

        def run():
            from client.gui.ui_texts import ui
            try:
                res = journal.undo()
                complete = bool(res.get("complete"))
                problem = "" if complete else "partial"
            except Exception as exc:  # noqa: BLE001 - journal.Refused("game_running") and the like
                complete, problem = False, getattr(exc, "code", "failed")
            with self._lock:
                if self.card is None or self.card.task_id != task_id:
                    return
                if complete:
                    self.card.phase, self.card.undo_offered = "undone", False
                    self.card.note = ui(self.lang, "agent_undone")
                    for s in self.card.steps:
                        if s["state"] == "done":
                            s["state"] = "undone"
                else:
                    self.card.phase = "result"
                    self.card.note = ui(self.lang, "agent_undo_game_open" if problem in ("game_running", "launcher_open")
                                        else "agent_undo_partial")
                self._show()
                note = self.card.note
            said = "undo_done" if complete else \
                "undo_game_open" if problem in ("game_running", "launcher_open") else "undo_partial"
            if spoken:
                self.expect()  # the job is over, so nobody was reading: the server's line comes back now
            if complete or spoken:
                self.send({"type": "agent_undo", "task_id": task_id, **({"said": said} if spoken else {})})
            if spoken:
                try:
                    self.ui.remind(note)  # the chat may be hidden
                except Exception:  # noqa: BLE001
                    pass
        threading.Thread(target=run, name="agent-undo", daemon=True).start()

    # -- the connection ----------------------------------------------------------------------------
    def _lost(self) -> None:
        """The connection the task ran on is gone (the server's task died with it). Whatever this PC already
        changed goes back once the step in progress has finished whole (player rule 5), then one plain line."""
        with self._lock:
            self._drop_streams()  # no more pieces will come
            card = self.card
            if card is None or not self.active:
                return
            card.phase = "result"
            card.closed = True
            card.cancelling = False
            pending = list(self._changes)
            journal = self.journal
            task_id = card.task_id
            card.result = {"outcome": "lost", "verified": False, "done": 0, "undo_available": False, "say": ""}
            self._show()

        def finish():
            from concurrent.futures import wait
            from client.gui.ui_texts import ui
            wait(pending, timeout=300)
            complete = True
            if journal is not None and journal.entries and not journal.undone:
                complete = bool(journal.rollback().get("complete"))
            with self._lock:
                if self.card is None or self.card.task_id != task_id:
                    return
                key = "agent_lost_nothing" if journal is None or not journal.entries else \
                    "agent_lost_undone" if complete else "agent_lost_incomplete"
                self.card.result["say"] = ui(self.lang, key)
                self.card.undo_offered = not complete
                self._result_at = self._clock()
                self._show()
                say = self.card.result["say"]
            self.voice.say("main", "lost", say)
            try:
                self.ui.remind(say)
            except Exception:  # noqa: BLE001
                pass
        threading.Thread(target=finish, name="agent-lost", daemon=True).start()

    def _idle_reader(self) -> None:
        """Reads the socket between turns while a task is in flight (a turn's own pump reads it otherwise:
        it holds the session's I/O lock for the whole turn). Never touches it when no task runs."""
        s = self.session
        while not self._stop.is_set():
            if not self._listening():
                self._wake.wait(0.5)
                self._wake.clear()
                continue
            if self._ws is not None and s._ws is not None and s._ws is not self._ws:
                self._lost()  # reconnected under the task: the server's side of it is gone
                continue
            if not s._io_lock.acquire(blocking=False):
                self._stop.wait(self.IDLE_POLL)
                continue
            try:
                ws = s._ws
                if ws is None:
                    self._lost()
                elif isinstance(ws, SocketTap):
                    ws.pump_agent(self.IDLE_POLL)
            except TimeoutError:
                pass
            except Exception:  # noqa: BLE001 - the connection dropped
                s.close()
                self._lost()
            finally:
                s._io_lock.release()

    def close(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._runner is not None:
            self._runner.close()
