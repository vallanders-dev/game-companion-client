"""Lower the game's volume while Ombri speaks (owner, 2026-10-09).

Ombri can't play louder than 100% of the system volume (boosting samples
distorts), so the GAME goes down instead, like Discord's attenuation: the
game's own Windows audio session (Core Audio ISimpleAudioVolume via pycaw)
drops to `level` x its volume from Ombri's first spoken sample until shortly
after the last one, then goes back. Nothing inside the game is touched.

Which sessions: every audio session whose process has the same exe name as
the foreground window when Ombri starts speaking - that's the game the
player pressed F8 in. Skipped when the foreground isn't a game (Ombri's own
window, a browser, Discord...: capture._not_a_game_exe) and never Ombri's
own process.

Safety:
- The original volume is written to disk BEFORE ducking
  (%APPDATA%/Parca/ducked.json) and put back at the next start, so a crash or
  the tray's abrupt "Sair" mid-answer never leaves a game quiet.
- If the player moves the game's volume during an answer, it isn't restored
  over their choice (only restored while it still sits where we put it).
- All Core Audio calls run on one worker thread (COM initialised there), so
  the audio path never waits on them; any failure just means no ducking.

The player's music (client/music.py, 2026-12-11) goes down and comes back with
the game (to a share of the game's level: MUSIC_SHARE), by the same rules, and "abaixa a música" moves it through here too
(`music_volume`), so a change said while Ombri talks isn't undone when it stops.
Ombri's own music window is looked for all the time Ombri talks, by its process: "Playing X"
is said right as its first ad or song starts (owner, 2026-12-17: the ad covered Ombri). Any
other music is looked for at the start of each line.

Settings (settings window, %APPDATA%/Parca/settings.json): duck_game (default
on) and duck_level (default 0.3). DUCK_GAME=false in client/.env turns it off.
"""
from __future__ import annotations

import json
import os
import queue
import threading
import time
from pathlib import Path

from client import config

STATE_PATH = config.USER_SETTINGS_DIR / "ducked.json"
# Settings' activity grid (painting.md §5): how many times a day the game went down,
# the last DAYS_KEPT days, and the day duck_level was last saved. Counts only: no game,
# no time of day, no question.
DAYS_NAME = "duck_days.json"
DAYS_KEPT = 30
RESTORE_DELAY_SECONDS = 0.6  # back-to-back lines (filler -> answer -> "Anotado") don't pump the volume
WAITING_SECONDS = 24 * 3600  # a crash's leftover for an app not opened since: kept a day
_TOLERANCE = 0.02  # "still where we put it"
# Music goes down further than the game: at the default 30 % a loud ad was still level with the quietest
# voice (measured 2026-12-17), and it plays all the time, where a game has quiet moments. Half the game's
# level was still a little loud (owner, 2026-12-17): now about 10 %, some 3 dB less
MUSIC_SHARE = 0.35
_WINDOW_EXE = "msedge.exe"  # Ombri's music window is an Edge (client/music.py MusicWindow)
_OWN_EXES = {"python.exe", "pythonw.exe", "ombri.exe"}


class _Backend:
    """The real Core Audio side. Separate so the harness can swap it."""

    def init_thread(self) -> None:
        import comtypes

        comtypes.CoInitialize()

    def sessions(self, exe_name: str) -> list:
        from pycaw.pycaw import AudioUtilities

        out = []
        for s in AudioUtilities.GetAllSessions():
            pid = s.ProcessId
            if not pid or pid == os.getpid():
                continue
            try:
                name = s.Process.name() if s.Process else ""
            except Exception:  # noqa: BLE001 - process gone
                continue
            if name.lower() == exe_name.lower():
                out.append((pid, s.SimpleAudioVolume))
        return out

    def running(self, pid: int) -> bool:
        import psutil

        return psutil.pid_exists(pid)

    def sessions_where(self, mine) -> list:
        """The same for the processes `mine(pid)` says yes to: asked often, so no process name is read."""
        from pycaw.pycaw import AudioUtilities

        return [(s.ProcessId, s.SimpleAudioVolume) for s in AudioUtilities.GetAllSessions()
                if s.ProcessId and mine(s.ProcessId)]

    def foreground_game_exe(self) -> str | None:
        from client import capture

        exe = capture.foreground_exe_path()
        if exe is None or exe.name.lower() in _OWN_EXES or capture._not_a_game_exe(exe):
            return None
        return exe.name


class GameDucker:
    def __init__(self, backend=None, state_path: Path = STATE_PATH,
                 settings=config.load_duck_settings, music=None, window=None) -> None:
        """`music()` -> (exe, pids to leave alone) of the music playing, or None
        (client/music.py MusicControl.sound). `window(pid)`: is that process Ombri's own music
        window's (Backend.is_music_pid)."""
        self.backend = backend or _Backend()
        self.state_path = Path(state_path)
        self._settings = settings
        self._q: queue.Queue = queue.Queue()
        self._ducked: list[tuple[int, object, float, float]] = []  # pid, volume iface, original, ducked-to
        self._ducked_exe = ""
        self._music = music
        self._window = window
        self._known: dict[int, bool] = {}  # pid -> `window(pid)`, while Ombri talks
        self._ducked_music: list[tuple[int, object, float, float, str]] = []  # the same, and the exe
        self._talking = False  # from the first line's start until everything is back
        self._level: float | None = None  # how far down, None when the player turned this off
        self._waiting: list[dict] = []  # {"exe", "sessions"} left quiet by a crash, not running since
        self._speaking = 0  # how many AudioOuts are mid-speech
        self._lock = threading.Lock()
        self._restore_at: float | None = None
        threading.Thread(target=self._run, name="game-ducker", daemon=True).start()

    # -- called from any thread (speech.speaking_hook) -------------------------
    def speaking(self, started: bool) -> None:
        with self._lock:
            self._speaking = max(0, self._speaking + (1 if started else -1))
            if started:
                self._restore_at = None
                if self._speaking == 1:
                    self._q.put("duck")
            elif self._speaking == 0:
                self._restore_at = time.monotonic() + RESTORE_DELAY_SECONDS
                self._q.put("tick")

    def restore_leftover(self) -> None:
        """At startup: a game left quiet by a crash/abrupt exit gets its volume back."""
        self._q.put("leftover")

    def restore_now(self, timeout: float = 2.0) -> None:
        """Before exiting: put the game's volume back right away."""
        self._q.put("restore")
        self.flush(timeout)

    def music_volume(self, step: float, sound=None, low: float = 0.05, timeout: float = 2.0) -> bool:
        """The music app's own volume up or down by `step` (0..1). `sound`: the
        (exe, pids to leave alone) the caller already found, so nothing is looked
        up again. False when nothing was moved."""
        done = threading.Event()
        out: list[bool] = []
        self._q.put(("volume", step, low, sound, out, done))
        return done.wait(timeout) and bool(out and out[0])

    def flush(self, timeout: float = 2.0) -> None:
        """Wait until every queued command ran (tests, and before exiting)."""
        done = threading.Event()
        self._q.put(done)
        done.wait(timeout)

    # -- worker ------------------------------------------------------------------
    def _run(self) -> None:
        try:
            self.backend.init_thread()
        except Exception:  # noqa: BLE001 - no COM, no ducking
            pass
        said = ""
        while True:
            try:
                cmd = self._q.get(timeout=0.1)
            except queue.Empty:
                cmd = "tick"
            try:
                if isinstance(cmd, threading.Event):
                    cmd.set()
                elif isinstance(cmd, tuple):
                    _, step, low, sound, out, done = cmd
                    try:
                        out.append(self._move_music(step, low, sound))
                    finally:
                        done.set()
                elif cmd == "duck":
                    self._duck()
                elif cmd == "restore":
                    if self._talking:
                        self._restore()
                elif cmd == "leftover":
                    self._restore_from_file()
                elif cmd == "tick":
                    with self._lock:
                        due = self._restore_at is not None and time.monotonic() >= self._restore_at
                        if due:
                            self._restore_at = None
                    if due:
                        self._restore()
                    else:
                        self._duck_window()
            except Exception as exc:  # noqa: BLE001 - ducking is best-effort
                if str(exc) != said:  # a look every 0.1 s: the same trouble is said once
                    print(f"  (abaixar o jogo: {exc})", flush=True)
                said = str(exc)

    def _duck(self) -> None:
        """One line starts. The game goes down with the first of them; the music may have started since."""
        if not self._talking:
            if self.state_path.exists():
                self._restore_from_file()  # a leftover from a previous run first
            enabled, level = self._settings()
            self._talking, self._level, self._known = True, level if enabled else None, {}
            exe = self.backend.foreground_game_exe() if enabled else None
            if exe:
                targets = self._quieter(self.backend.sessions(exe), level)
                if targets:
                    self._ducked, self._ducked_exe = targets, exe
                    self._write_state()  # on disk BEFORE anything changes
                    for _, vol, _, to in targets:
                        vol.SetMasterVolume(to, None)
                    count_day(self.state_path.with_name(DAYS_NAME))
        if self._level is None:
            return
        # the game first: finding the music asks Windows and may take a moment
        self._duck_window()
        music_exe, sessions = self._music_sessions()
        if not music_exe or music_exe.lower() == self._ducked_exe.lower():
            return
        with self._lock:
            if not self._speaking:
                return  # Ombri finished while Windows answered
        self._lower(music_exe, sessions)

    def _duck_window(self) -> None:
        """Ombri's music window down from its first sound, while Ombri talks: an ad, a song, opened
        before, between two lines or in the middle of one."""
        if not self._talking or self._level is None or self._window is None:
            return

        def mine(pid: int) -> bool:
            if pid not in self._known:
                self._known[pid] = self._window(pid)
            return self._known[pid]
        self._lower(_WINDOW_EXE, self.backend.sessions_where(mine))

    def _lower(self, exe: str, sessions: list) -> None:
        down = {pid for pid, *_ in self._ducked_music}
        sessions = [s for s in sessions if s[0] not in down]
        if not sessions:
            return
        gone = [t for t in self._ducked_music if not self.backend.running(t[0])]  # closed while down
        self._ducked_music = [t for t in self._ducked_music if t not in gone]
        self._waiting = self._waiting + [self._closed(*t) for t in gone]
        targets = [(*t, exe) for t in self._quieter(sessions, self._level * MUSIC_SHARE, exe)]
        self._ducked_music = self._ducked_music + targets
        self._write_state()
        for _, vol, _, to, _ in targets:
            vol.SetMasterVolume(to, None)

    def _quieter(self, sessions, level: float, exe: str = "") -> list[tuple[int, object, float, float]]:
        out = []
        for pid, vol in sessions:
            original = self._before(exe, float(vol.GetMasterVolume()))
            out.append((pid, vol, original, round(original * level, 3)))
        return out

    def _before(self, exe: str, now: float) -> float:
        """Windows starts a program at the level its last run ended with: closed while Ombri talked,
        that is the lowered one, never the player's."""
        for left in self._waiting:
            for e in left["sessions"] if left["exe"] == exe else ():
                if abs(now - e["to"]) <= _TOLERANCE:
                    self._waiting = [w for w in self._waiting if w is not left]
                    return e["original"]
        return now

    @staticmethod
    def _closed(pid: int, vol, original: float, to: float, exe: str) -> dict:
        """An entry of `_waiting`: put back when it opens again."""
        return {"exe": exe, "sessions": [{"original": original, "to": to}], "at": time.time()}

    def _music_sessions(self, found=None) -> tuple[str, list]:
        if found is None:
            found = self._music() if self._music is not None else None
        if found is None:
            return "", []
        exe, leave_alone = found
        return exe, [(pid, vol) for pid, vol in self.backend.sessions(exe) if pid not in leave_alone]

    def _move_music(self, step: float, low: float, sound=None) -> bool:
        _, sessions = self._music_sessions(sound) if sound is not None or not self._ducked_music else ("", [])
        asked = {pid for pid, _ in sessions}
        # down because Ombri is talking: what it goes back to changes
        down = {pid for pid, *_ in self._ducked_music if sound is None or pid in asked}
        if down:
            self._ducked_music = [(pid, vol, self._stepped(original, step, low) if pid in down else original, to, exe)
                                  for pid, vol, original, to, exe in self._ducked_music]
            self._write_state()
        rest = [vol for pid, vol in sessions if pid not in down]
        for vol in rest:
            vol.SetMasterVolume(self._stepped(float(vol.GetMasterVolume()), step, low), None)
        return bool(down or rest)

    @staticmethod
    def _stepped(now: float, step: float, low: float) -> float:
        # already under the floor: "abaixa" doesn't raise it
        return round(max(min(low, now), min(1.0, now + step)), 3)

    def _restore(self) -> None:
        closed = []
        for pid, vol, original, to, exe in [(*t, self._ducked_exe) for t in self._ducked] + self._ducked_music:
            try:
                if not self.backend.running(pid):
                    raise ProcessLookupError
                if abs(float(vol.GetMasterVolume()) - to) <= _TOLERANCE:
                    vol.SetMasterVolume(original, None)
            except Exception:  # noqa: BLE001 - it closed meanwhile, still down
                closed.append(self._closed(pid, vol, original, to, exe))
        self._waiting = (self._waiting + closed)[-5:]
        self._ducked, self._ducked_exe, self._ducked_music, self._talking = [], "", [], False
        self._clear_state()

    def _restore_from_file(self) -> None:
        """Windows remembers an app's volume across launches, so a game left
        quiet stays quiet even after a restart: restore any session of the
        saved exe still sitting where we put it. The file is kept until such
        a session is seen (the game may not be running right now)."""
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict):
            self._waiting = []
            self._clear_state()  # unreadable: dropped, so ducking goes on
            return
        now = time.time()
        # an app left quiet by a crash and not opened since: forgotten WAITING_SECONDS after it was
        # written, or a volume the player sets later could be taken for ours (matched by level, not pid)
        self._waiting = []
        for exe, saved, at in self._leftovers(data, now):
            if now - at >= WAITING_SECONDS:
                continue
            found = self.backend.sessions(exe)
            for _, vol in found:
                cur = float(vol.GetMasterVolume())
                for e in saved:
                    if abs(cur - e["to"]) <= _TOLERANCE:
                        vol.SetMasterVolume(e["original"], None)
                        break
            if not found:
                self._waiting.append({"exe": exe, "sessions": saved, "at": at})
        self._waiting = self._waiting[-5:]
        self._clear_state()

    @staticmethod
    def _leftovers(data: dict, now: float) -> list[tuple[str, list[dict], float]]:
        """(exe, [{"original", "to"}], when written) from the file; anything malformed is skipped,
        never raised: one bad entry must not stop ducking for good (PR #48 review)."""
        def when(raw) -> float:
            try:
                return float(raw)
            except (TypeError, ValueError):
                return now  # written by a version that kept no time
        def rows(raw) -> list[dict]:
            out = []
            for e in raw if isinstance(raw, list) else []:
                try:
                    out.append({"original": float(e["original"]), "to": float(e["to"])})
                except (TypeError, KeyError, ValueError):
                    continue
            return out
        raw = [(data.get("exe"), data.get("sessions"), data.get("at")),
               (data.get("music_exe"), data.get("music_sessions"), data.get("at"))]
        waiting = data.get("waiting")
        raw += [(e.get("exe"), e.get("sessions"), e.get("at"))
                for e in (waiting if isinstance(waiting, list) else []) if isinstance(e, dict)]
        out = []
        for exe, saved, at in raw:
            saved = rows(saved)
            if isinstance(exe, str) and exe and saved:
                out.append((exe, saved, when(at)))
        return out

    def _write_state(self) -> None:
        def rows(items):
            return [{"pid": pid, "original": original, "to": to} for pid, _, original, to, *_ in items]
        now = time.time()  # when: leftovers expire
        data = {"exe": self._ducked_exe, "sessions": rows(self._ducked), "at": now}
        groups = [(exe, rows(t for t in self._ducked_music if t[4] == exe))
                  for exe in dict.fromkeys(t[4] for t in self._ducked_music)]
        if groups:
            data.update(music_exe=groups[0][0], music_sessions=groups[0][1])
        waiting = self._waiting + [{"exe": exe, "sessions": found, "at": now} for exe, found in groups[1:]]
        if waiting:
            data["waiting"] = waiting
        self._save_state(data)

    def _save_state(self, data: dict) -> None:
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            tmp.replace(self.state_path)
        except OSError:
            pass

    def _clear_state(self) -> None:
        if self._waiting:  # an app left quiet that hasn't opened since: its part is kept
            self._save_state({"exe": "", "sessions": [], "waiting": self._waiting})
            return
        try:
            self.state_path.unlink()
        except OSError:
            pass


def _days_path() -> Path:
    """Resolved at call time (never an import-time default): a harness that
    points the settings folder at a scratch one gets the scratch file."""
    return config.USER_SETTINGS_DIR / DAYS_NAME


_days_lock = threading.Lock()  # the ducker's thread counts, the settings view marks: one writer at a time


def _read_days(path: Path) -> dict:
    try:
        data = json.loads(path.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_days(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        pass


def count_day(path: Path | None = None, now: float | None = None) -> None:
    """One more time the game went down today. Never raises."""
    try:
        path = path or _days_path()
        now = time.time() if now is None else now
        with _days_lock:
            data = _read_days(path)
            days = data.get("days") if isinstance(data.get("days"), dict) else {}
            today = time.strftime("%Y-%m-%d", time.localtime(now))
            days[today] = int(days.get(today, 0)) + 1
            oldest = time.strftime("%Y-%m-%d", time.localtime(now - DAYS_KEPT * 86400))
            data["days"] = {d: n for d, n in days.items() if d > oldest}
            _write_days(path, data)
    except Exception:  # noqa: BLE001 - a missed count is nothing
        pass


def daily_counts(n: int = DAYS_KEPT, path: Path | None = None, now: float | None = None) -> list[int]:
    """The last `n` days' counts, oldest first (today last)."""
    path = path or _days_path()
    now = time.time() if now is None else now
    days = _read_days(path).get("days") or {}
    out = []
    for i in range(n - 1, -1, -1):
        d = time.strftime("%Y-%m-%d", time.localtime(now - i * 86400))
        try:
            out.append(int(days.get(d, 0)))
        except (TypeError, ValueError):
            out.append(0)
    return out


def mark_adjusted(path: Path | None = None, now: float | None = None) -> None:
    """The day the player last saved a new duck level ("Último ajuste")."""
    path = path or _days_path()
    with _days_lock:
        data = _read_days(path)
        data["adjusted"] = int(time.time() if now is None else now)
        _write_days(path, data)


def last_adjusted(path: Path | None = None) -> int:
    try:
        return int(_read_days(path or _days_path()).get("adjusted") or 0)
    except (TypeError, ValueError):
        return 0
