"""Global hotkey + screenshot capture (Windows-oriented).

Also holds automatic game detection (foreground window/process matched
against ``game_aliases.json``, falling back to the game's own Steam/Epic
launcher metadata via ``launcher_lookup.py`` for anything uncurated) - see
README "Automatic game detection".

The global hotkey uses the ``keyboard`` library. Its low-level hook can miss key
presses while a game runs in *exclusive* fullscreen - run games in "borderless"
/ "windowed fullscreen" mode so the hotkey is seen. See README.md.

**Screen capture privacy (2026-09-24).** ``capture_screenshot_jpeg()`` used
to grab the whole primary monitor unconditionally - sending anything else
on screen (chat, another app, the desktop) to a third-party vision API on
every single turn. ``capture_game_window_jpeg()`` is the real turn-taking
call sites' entry point now: it crops to the foreground window's own
bounds, and ONLY if that window matches a known ``game_aliases.json``
entry (the exact same matching ``detect_game()`` uses, via
``_match_foreground_window()`` - one lookup, not two, so they can never
disagree). If the foreground window isn't a recognized game, it raises
rather than silently falling back to a whole-monitor grab - the caller's
existing "couldn't capture, continue without a scene" handling (never
blocks the turn) is the failure path, matching every other capture
failure. ``capture_screenshot_jpeg()`` itself is unchanged/still available
for anything that genuinely wants the whole monitor (kept for
``eval/capture_sample.py``'s manual sampling).
"""
from __future__ import annotations

import difflib
import io
import json
import os
import re
import sys
import threading
import time
import unicodedata
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from client import launcher_lookup

# 1280 px wide, JPEG q92. Two measurements, which judged DIFFERENT tasks -
# keep both in mind before changing either number:
#
# 2026-09-26 (eval/scene_image_size_timing.py, 6 real game screenshots):
# JPEG q80 at 960 beat PNG at 1280 - ~56 KB vs ~1 MB, median Kimi scene read
# 2.49 s vs 3.57 s, scenes as good or better; 640 px broke the
# one-short-phrase reply on REPO. That task was SCENE description ("where am
# I") in Naruto/REPO/World War Z, and 960 was right for it.
#
# 2026-11-16 (eval/vision_frames_probe.py, the 11 real Minecraft failure
# frames re-cut from the OBS takes at native 1280, 2 interleaved passes,
# scored on vision_frames/labels.json): naming a SMALL HOTBAR ICON is a
# different task and 960 was losing it. The bone: 0/6 correct and 4
# confident wrong names at 960 q80, 3/6 at 1280 q80, 6/6 correct and 0 wrong
# at 1280 q92. Furnace 4/6 -> 6/6. Cost of the move: input tokens 1152 ->
# 1648 ($0.0015 -> $0.0020 a read) and +0.58 s mean latency.
#
# Why q92 and not q80: Kimi counts image tokens by PIXEL DIMENSIONS, not file
# bytes - q80 and q92 at 1280 both cost 1648 tokens. The quality is free
# except for upload bytes (~78 KB -> ~130 KB), and it is where the bone
# result came from. Server cap is MAX_FRAME_BYTES = 6 MB, far above this.
#
# Honest limits of that run: four items did not move at any resolution
# (bee_nest, iron_block, lead, rotten_flesh) and rotten_flesh got MORE
# confidently wrong at q92 ("carne crua" where 1280 q80 hedged "possivelmente
# carne"), so this buys small-icon reads, not accuracy in general. Above 1280
# is still untested: every recording on disk is 1280x720, so it needs a fresh
# native-resolution capture, not another run of the same frames upscaled.
_MAX_WIDTH = 1280
_JPEG_QUALITY = 92

_keyboard_mod = None
_keyboard_probed = False
_dpi_awareness_set = False


def _ensure_dpi_aware() -> None:
    """A Python process is NOT DPI-aware by default on Windows, which means
    win32gui.GetWindowRect() on a scaled display (125%/150%/...) returns
    coordinates pre-scaled to the "96 DPI virtual" space - NOT the true
    physical pixels mss's grab() operates in. Cropping to a window's rect
    without this would silently grab the wrong region on any scaled
    display. Idempotent (guarded), called once before the first window-rect
    lookup rather than at import time, since it must never be the reason
    this module fails to import on a machine where it errors for some
    unrelated reason (old Windows, restricted process, ...)."""
    global _dpi_awareness_set
    if _dpi_awareness_set or sys.platform != "win32":
        return
    _dpi_awareness_set = True
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
    except Exception:  # noqa: BLE001 - older Windows (shcore missing) or already set elsewhere
        try:
            import ctypes

            ctypes.windll.user32.SetProcessDPIAware()  # Vista+ fallback, system-DPI-aware only
        except Exception:  # noqa: BLE001
            pass


class HotkeyUnavailable(RuntimeError):
    """The ``keyboard`` library could not be imported / initialised."""


def _keyboard():
    """Import ``keyboard`` lazily; return the module or ``None``.

    Importing can fail (not installed) or raise at import time on some
    platforms (needs root on Linux), so this never raises.
    """
    global _keyboard_mod, _keyboard_probed
    if not _keyboard_probed:
        _keyboard_probed = True
        try:
            import keyboard as mod

            _keyboard_mod = mod
        except Exception:  # noqa: BLE001 - ImportError or OS-level hook failure
            _keyboard_mod = None
    return _keyboard_mod


# --------------------------------------------------------------------------- #
# Screenshot
# --------------------------------------------------------------------------- #
def capture_screenshot_jpeg(max_width: int = _MAX_WIDTH, region: dict | None = None,
                            not_own: frozenset[int] = frozenset()) -> bytes:
    """Grab ``region`` (an mss-style ``{"left", "top", "width", "height"}``
    dict) if given, else the whole primary monitor, and return downscaled
    JPEG bytes. The real turn-taking code calls `capture_game_window_jpeg()`
    instead (see module docstring); this stays available - with its
    original whole-monitor default - for anything that genuinely wants
    that."""
    import mss
    from PIL import Image

    with mss.mss() as sct:
        # monitors[0] is the whole virtual desktop; [1] is the primary monitor.
        area = region if region is not None else sct.monitors[1]
        raw = sct.grab(area)

    img = Image.frombytes("RGB", raw.size, raw.rgb)
    _mask_own_windows(img, area, own_window_rects(not_own) if not_own else None)
    if img.width > max_width:
        height = round(img.height * max_width / img.width)
        resample = getattr(Image, "Resampling", Image).LANCZOS
        img = img.resize((max_width, height), resample)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=_JPEG_QUALITY, optimize=True)
    return buf.getvalue()


# Ombri's own windows (the orb, the status window, notices) are blacked out of
# every screenshot sent to Kimi. Until 2026-10-13 the orb hid itself from ALL
# capture (WDA_EXCLUDEFROMCAPTURE), which also hid it from OBS, Game Bar and
# Discord - demos and streams couldn't show Ombri working. Now it's visible
# in recordings (setting, default on) and our own screenshot paints the same
# black patch the exclusion used to leave, at capture time (no stale
# position, no flicker on stream). client.main adds the UI process's pid.
OWN_WINDOW_PIDS: set[int] = set()


def _is_video_window(hwnd) -> bool:
    """The in-game pane's YouTube player (client/video_player.py): an Edge
    window, another process - psutil is not in the client's requirements, so
    it is found by its own title, not as a child of the UI process. A video
    frame must never reach the model as if it were the game."""
    try:
        import win32gui

        if win32gui.GetClassName(hwnd) != "Chrome_WidgetWin_1":
            return False
        title = win32gui.GetWindowText(hwnd)
    except Exception:  # noqa: BLE001
        return False
    return title.startswith("Ombri video") or "ombri-player.html" in title


def own_window_rects(exclude: frozenset[int] = frozenset()) -> list[dict]:
    """Screen rects of every visible, non-minimized top-level window of
    Ombri's own processes. `exclude`: a child that is not Ombri (the game Ombri
    opened for a check is a child too: live 2026-12-19, its picture came out black)."""
    pids = OWN_WINDOW_PIDS | {os.getpid()}
    try:  # a venv's pythonw.exe is a launcher: the real UI interpreter is its child
        import psutil

        for pid in list(pids):
            try:
                pids |= {c.pid for c in psutil.Process(pid).children(recursive=True)}
            except psutil.Error:
                pass
    except ImportError:
        pass
    pids -= set(exclude)
    rects: list[dict] = []
    try:
        import win32gui
        import win32process

        def visit(hwnd, _):
            if win32gui.IsWindowVisible(hwnd) and not win32gui.IsIconic(hwnd):
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                if pid in pids or _is_video_window(hwnd):
                    r = _window_bounds(hwnd)
                    if r:
                        rects.append(r)
            return True

        win32gui.EnumWindows(visit, None)
    except Exception:  # noqa: BLE001 - no pywin32: nothing to mask
        pass
    return rects


def _mask_own_windows(img, area: dict, rects: list[dict] | None = None) -> int:
    """Paint each of Ombri's windows overlapping `area` black, in place.
    Returns how many were painted."""
    from PIL import ImageDraw

    rects = own_window_rects() if rects is None else rects
    draw, n = None, 0
    for r in rects:
        x0, y0 = r["left"] - area["left"], r["top"] - area["top"]
        x1, y1 = x0 + r["width"], y0 + r["height"]
        if x1 <= 0 or y1 <= 0 or x0 >= img.width or y0 >= img.height:
            continue
        draw = draw or ImageDraw.Draw(img)
        draw.rectangle([max(0, x0), max(0, y0), min(img.width, x1) - 1, min(img.height, y1) - 1], fill=(0, 0, 0))
        n += 1
    return n


# --------------------------------------------------------------------------- #
# Hotkey management
# --------------------------------------------------------------------------- #
def normalize_hotkey(hotkey: str) -> str:
    return hotkey.strip().lower()


def looks_layout_fragile(hotkey: str) -> bool:
    """True for an unmodified single punctuation/symbol key.

    Heuristic (see README): no ``+`` in the combo (i.e. no modifier) AND the sole
    token is a single character that is not a letter or digit. This flags keys
    like ``\\ [ ] ; ' ``` `` whose position shifts between keyboard layouts
    (confirmed to bite on Brazilian ABNT2). Named keys (``f8``, ``space``,
    ``enter``) and plain letters/digits are not flagged.
    """
    combo = normalize_hotkey(hotkey)
    if combo == "+":  # the literal "+" key, alone
        return True
    if not combo or "+" in combo:
        return False
    return len(combo) == 1 and not combo.isalnum()


def read_new_hotkey() -> str:
    """Block until the user presses a key/combo; return e.g. ``"ctrl+shift+s"``."""
    kb = _keyboard()
    if kb is None:
        raise HotkeyUnavailable("a biblioteca 'keyboard' não está disponível")
    return normalize_hotkey(kb.read_hotkey())


# Hotkey self-heal (2026-10-13). On 2026-10-09 F8/F6 (and Wispr Flow's keys)
# went dead in GTA V Enhanced although the game was NOT elevated, while a
# fresh process's hook AND a GetAsyncKeyState poll both saw every press
# (tools/hotkey_isolation_test.py); restarting fixed it. Likely Windows
# silently removing a low-level hook that answered too slowly while the game
# loaded (LowLevelHooksTimeout) - unproven. So a single-key hotkey also has a
# poller (gui.global_keys.AsyncKeyPoller, no hook to lose) watching the same
# key: if the poller sees a press the hook didn't report within
# HOOK_GRACE_SECONDS, the press still counts (that much late) and from then on
# the poller fires at once, until the hook reports a press again. Either
# source firing within DEDUPE_SECONDS of the other is the same press.
#
# Poll first (2026-11-20, anti-cheat): that self-heal is gone. When the key
# can be polled - every key on Windows except odd names - there is NO hook at
# all, so there is no hook to lose either; the `keyboard` hook is only the
# fallback for a key the poller can't name, and for non-Windows. See
# gui/global_keys.py for why a global keyboard hook is what anti-cheat flags.
DEDUPE_SECONDS = 0.4
POLL_SECONDS = 0.02


def _default_poller(key: str):
    if sys.platform != "win32":
        return None
    try:
        from client.gui.global_keys import AsyncKeyPoller

        return AsyncKeyPoller(key)
    except Exception:  # noqa: BLE001 - ValueError (a name it can't poll) or an import problem
        return None


class HotkeyManager:
    """Owns the currently-registered global hotkey and its 'pressed' flag.

    ``mode`` is "poll" (GetAsyncKeyState, no hook), "hook" (the `keyboard`
    library, only for a key the poller can't name) or "" (neither works:
    ``available`` is False, ``pressed()`` is always False, and only manual
    scene entry works).
    """

    def __init__(self, hotkey: str, poller_factory: Callable | None = None) -> None:
        self._kb = None
        self._event = threading.Event()
        self._handle = None
        self._poller = None
        self._hotkey = normalize_hotkey(hotkey)
        self._lock = threading.Lock()
        self._last_fire = float("-inf")  # when the last accepted press happened
        self._poller_factory = poller_factory or _default_poller
        self._stop = threading.Event()
        self._watching = False
        self._poller = self._poller_factory(self._hotkey)
        if self._poller is None:
            self._kb = _keyboard()
            if self._kb is not None:
                try:
                    self._handle = self._kb.add_hotkey(self._hotkey, self._on_hook)
                except Exception as exc:  # noqa: BLE001
                    print(f"  (não consegui registrar o hotkey '{self._hotkey}': {exc})")
        if self._poller is not None or self._handle is not None:
            self._start_watch()

    @property
    def available(self) -> bool:
        return self._poller is not None or self._handle is not None

    @property
    def mode(self) -> str:
        return "poll" if self._poller is not None else ("hook" if self._handle is not None else "")

    def _start_watch(self) -> None:
        if not self._watching:
            self._watching = True
            threading.Thread(target=self._watch, name="hotkey-watch", daemon=True).start()

    def _accept(self, at: float) -> None:
        """Called with the lock held: count the press made at `at` (when the
        key went down, not when it was noticed) unless it's a duplicate."""
        if at - self._last_fire >= DEDUPE_SECONDS:
            self._last_fire = at
            self._event.set()

    def _on_hook(self) -> None:
        with self._lock:
            self._accept(time.monotonic())

    def _watch(self) -> None:
        """Poll mode: the only press source. Hook mode: nothing to poll (the
        poller couldn't name this key), so it just idles until a rebind."""
        while not self._stop.wait(POLL_SECONDS):
            poller = self._poller
            if poller is not None and poller.pressed():
                with self._lock:
                    if poller is self._poller:  # not swapped by try_rebind() meanwhile
                        self._accept(time.monotonic())

    def stop(self) -> None:
        self._stop.set()

    @property
    def hotkey(self) -> str:
        return self._hotkey

    def clear(self) -> None:
        self._event.clear()

    def pressed(self) -> bool:
        return self._event.is_set()

    def try_rebind(self, hotkey: str) -> tuple[bool, str]:
        """Register ``hotkey`` now. On failure the previous binding stays active.

        Returns ``(ok, error_message)``.
        """
        combo = normalize_hotkey(hotkey)
        new_poller, new_handle = self._poller_factory(combo), None
        if new_poller is None:
            if self._kb is None:
                self._kb = _keyboard()
            if self._kb is None:
                return False, "a biblioteca 'keyboard' não está disponível"
            try:
                new_handle = self._kb.add_hotkey(combo, self._on_hook)
            except Exception as exc:  # noqa: BLE001
                return False, str(exc)
        if self._handle is not None and self._kb is not None:
            try:
                self._kb.remove_hotkey(self._handle)
            except (KeyError, ValueError):
                pass
        with self._lock:
            self._poller, self._handle, self._hotkey = new_poller, new_handle, combo
        self._start_watch()
        return True, ""


# --------------------------------------------------------------------------- #
# Scene prompt: race the console against every registered trigger
# --------------------------------------------------------------------------- #
# Opt-in instrumentation for the 2026-09-17 "phantom 'jogo' + self-firing F6"
# report (PROJECT_STATUS "Open threads"). Set DEBUG_INPUT_LOG to a file path
# and prompt_scene() appends, per read, every character code msvcrt hands it
# (including the extended-key 0x00/0xe0 lead byte + the second byte it eats),
# which trigger object is pressed when the loop notices, and what it finally
# returns. Off = a single `os.environ.get` per call, no other cost. The point
# is to capture the RAW console byte stream during a real double-F6-during-
# playback repro on the actual machine - the mechanism has to come from that,
# not from a guess (the harness can't reach the keyboard hook, and an
# isolated WriteConsoleInputW probe already showed F-keys act as conhost
# line-edit/history keys: F6 -> ^Z/EOF in a cooked input(), F3/F8 -> history
# recall; the getwch loop below eats F6 as 0x00,'@', so any leaked *text*
# must come from a cooked input() site or console history, not from here).
_DEBUG_INPUT_LOG = os.environ.get("DEBUG_INPUT_LOG", "").strip()


def _dbg(msg: str) -> None:
    if not _DEBUG_INPUT_LOG:
        return
    try:
        with open(_DEBUG_INPUT_LOG, "a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now().isoformat(timespec='milliseconds')} {msg}\n")
    except OSError:
        pass


# Returned as `prompt_scene()`'s `fired` when its `game_changed` callback
# (not a trigger) is what ended the wait - see that parameter's docstring.
# A distinct sentinel object, not a trigger instance, so callers can tell
# it apart from every real trigger with a plain `is` check, same as they
# already do for `remember_manager`/`manager`.
GAME_CHANGED = object()


def prompt_scene(
    triggers: list, prompt: str, *, game_changed: Callable[[], bool] | None = None,
    game_poll_seconds: float = 1.0,
) -> tuple[str, object | None]:
    """Wait for the player to either fire a trigger or type a line.

    ``triggers`` is a list of objects duck-typing ``HotkeyManager`` -
    ``clear()`` and ``pressed()`` - so the keyboard hotkey(s) and the optional
    gamepad combo (``gamepad.GamepadWatcher``) race identically; any one of
    them firing wins. Returns ``(text, fired)``: ``fired`` is whichever
    trigger object won the race (identity-comparable with ``is``, so the
    caller can tell *which* trigger it was - e.g. the ask-hotkey vs. a
    separate remember-hotkey), or ``None`` when the player typed a line
    instead. When a trigger fires, ``text`` is "". On Windows this polls the
    console (``msvcrt``) so a trigger fired from another window (the game) can
    win the race. Elsewhere it falls back to a plain blocking ``input()`` and
    no trigger can interrupt it.

    ``game_changed`` (2026-09-25, optional, Windows-only - the non-Windows
    ``input()`` path below can't poll anything mid-call, same pre-existing
    limitation as it has for triggers): a zero-arg callable the caller
    provides to report "the foreground game is no longer the one this wait
    started with" - typically wrapping ``detect_game()`` against the
    caller's own ``active_game``. Polled at most every ``game_poll_seconds``
    (paced like ``main._wait_for_game_or_trigger()``'s identical poll, not
    every 20ms tick - a miss just re-checks next cycle). On a true result,
    the wait ends immediately with ``("", GAME_CHANGED)``, discarding any
    partially-typed buffer - the same "a real event outranks typed input"
    behavior a trigger firing already has. This exists because this
    function's OWN wait loop was the one place a genuine game switch went
    unnoticed: `main.cmd_ask()`'s top-of-loop `detect_game()` call only
    fires again once THIS wait returns, so a player who quit game A and
    launched game B while sitting idle here got their first question in B
    answered against A's context - `active_game`'s designed miss-tolerance
    (see that variable's comment in cmd_ask()) was never meant to survive
    an indefinite wait with zero re-checks, only a single already-in-
    progress turn. The caller is expected to just re-run its own
    `detect_game()` after this returns - `GAME_CHANGED` only says "look
    again," it doesn't carry the new name, so there's exactly one place
    (the loop's real top-of-iteration check) that ever decides what to
    switch to or how to announce it.
    """
    for t in triggers:
        t.clear()

    if not sys.platform.startswith("win"):
        try:
            return input(prompt).strip(), None
        except EOFError:
            return "", None

    import msvcrt

    _dbg(f"prompt_scene ENTER prompt={prompt!r} pre_pressed="
         f"{[i for i, t in enumerate(triggers) if t.pressed()]}")
    sys.stdout.write(prompt)
    sys.stdout.flush()
    buf: list[str] = []
    last_game_check = time.monotonic()
    while True:
        fired = next((t for t in triggers if t.pressed()), None)
        if fired is not None:
            _dbg(f"prompt_scene FIRED trigger_index={triggers.index(fired)} buf={''.join(buf)!r}")
            sys.stdout.write("\n")
            sys.stdout.flush()
            return "", fired

        if game_changed is not None:
            now = time.monotonic()
            if now - last_game_check >= game_poll_seconds:
                last_game_check = now
                if game_changed():
                    _dbg(f"prompt_scene GAME_CHANGED buf={''.join(buf)!r}")
                    sys.stdout.write("\n")
                    sys.stdout.flush()
                    return "", GAME_CHANGED

        if msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ("\r", "\n"):
                _dbg(f"prompt_scene ENTER-key returns {''.join(buf).strip()!r}")
                sys.stdout.write("\n")
                sys.stdout.flush()
                return "".join(buf).strip(), None
            if ch == "\x03":  # Ctrl+C
                raise KeyboardInterrupt
            if ch in ("\x08", "\x7f"):  # Backspace
                if buf:
                    buf.pop()
                    sys.stdout.write("\b \b")
                    sys.stdout.flush()
                continue
            if ch in ("\x00", "\xe0"):  # function / arrow key: eat the 2nd byte
                second = msvcrt.getwch() if msvcrt.kbhit() else ""
                _dbg(f"prompt_scene ate extended-key lead={hex(ord(ch))} second={second!r}")
                continue
            if ch < " ":  # other control chars (Ctrl+<key>, Tab, ...) — ignore
                _dbg(f"prompt_scene ignored control char {hex(ord(ch))}")
                continue
            buf.append(ch)
            _dbg(f"prompt_scene char {ch!r} ({hex(ord(ch))}) buf={''.join(buf)!r}")
            sys.stdout.write(ch)
            sys.stdout.flush()

        time.sleep(0.02)


# --------------------------------------------------------------------------- #
# Automatic game detection
# --------------------------------------------------------------------------- #
def load_game_aliases(path: Path) -> list[dict]:
    """Load the alias table (see README "Automatic game detection").

    Re-read fresh on every call, not cached - same reasoning as
    ``speech.load_keyterms()``: editing the file takes effect on the very
    next turn, no restart needed. Missing/unreadable/malformed file -> empty
    list, so detection simply never matches rather than crashing - same
    fail-soft contract as everything else in this module.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return data if isinstance(data, list) else []


# Known, closed set of renderer/launcher/platform suffixes real game exes
# ship under (verified real-world case: The Witcher 3's actual GOG/Steam
# build ships BOTH `witcher3.exe` and a separate DX12-renderer
# `witcher3_dx12.exe`; Unreal Engine titles commonly ship
# `<Game>-Win64-Shipping.exe`). Stripped, repeatedly, from a detected
# process name before comparing it to an alias's `process_names` entry -
# see `_normalize_exe_stem()`. Deliberately a closed suffix list stripped
# from the END only, NOT open substring containment: containment would
# make "gow" (God of War 2018's `GoW.exe` stem) match INSIDE "gowr"
# (Ragnarök's own `GoWR.exe` stem) and silently misroute one game's
# detection to the other's alias - the exact collision shape already
# documented below for window-title substrings, now avoided on the exe
# side by construction instead of by list-order luck.
_EXE_NOISE_SUFFIX_RE = re.compile(
    r"[-_](?:dx1[12]|dx9|x64|x86|win64|win32|shipping|steam|epic|gog|launcher)$"
)


def _normalize_exe_stem(name: str) -> str:
    """Lowercase ``name`` with the `.exe` extension and any known noise
    suffix (see `_EXE_NOISE_SUFFIX_RE`) stripped, for exact-equality
    process-name matching in `detect_game()`. Only a RECOGNIZED suffix is
    ever stripped - an unrecognized variant simply doesn't match, which is
    the same safe-failure direction as every other closed list in this
    project (a miss falls through to title matching or no match, never a
    wrong one)."""
    stem = name.strip().lower()
    if stem.endswith(".exe"):
        stem = stem[: -len(".exe")]
    changed = True
    while changed:
        changed = False
        m = _EXE_NOISE_SUFFIX_RE.search(stem)
        if m:
            stem = stem[: m.start()]
            changed = True
    return stem


# --- process lookups (ctypes; pywin32 has no QueryFullProcessImageName) ---
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TOKEN_QUERY = 0x0008
_TOKEN_ELEVATION = 20  # TOKEN_INFORMATION_CLASS.TokenElevation
_win_api = None


def _kernel32_advapi32():
    global _win_api
    if _win_api is None:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        adv.GetTokenInformation.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        _win_api = (ctypes, wintypes, k32, adv)
    return _win_api


def _process_image_path(pid: int) -> Path | None:
    """Full exe path of `pid`, or None. Opens the process with
    PROCESS_QUERY_LIMITED_INFORMATION - the one right Windows grants a normal
    process on an ELEVATED one. The old PROCESS_QUERY_INFORMATION |
    PROCESS_VM_READ open was refused for every game running as administrator,
    so detection found nothing and the client sat silent (measured 2026-09-26:
    all 10 elevated processes in the session refused the old open, all were
    readable this way)."""
    try:
        ctypes, wintypes, k32, _ = _kernel32_advapi32()
        handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return None
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(len(buf))
            if not k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return None
            return Path(buf.value)
        finally:
            k32.CloseHandle(handle)
    except Exception:  # noqa: BLE001 - not Windows, ctypes failure
        return None


def _token_elevated(process_handle) -> bool | None:
    ctypes, wintypes, k32, adv = _kernel32_advapi32()
    token = wintypes.HANDLE()
    if not adv.OpenProcessToken(process_handle, _TOKEN_QUERY, ctypes.byref(token)):
        return None
    try:
        value = wintypes.DWORD()
        size = wintypes.DWORD()
        if not adv.GetTokenInformation(token, _TOKEN_ELEVATION, ctypes.byref(value), 4, ctypes.byref(size)):
            return None
        return bool(value.value)
    finally:
        k32.CloseHandle(token)


def process_is_elevated(pid: int | None = None) -> bool | None:
    """True if `pid` (default: this process) runs as administrator, None if
    Windows won't say."""
    try:
        _, _, k32, _ = _kernel32_advapi32()
        if pid is None:
            return _token_elevated(k32.GetCurrentProcess())
        handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return None
        try:
            return _token_elevated(handle)
        finally:
            k32.CloseHandle(handle)
    except Exception:  # noqa: BLE001
        return None


def foreground_game_needs_admin(aliases_path: Path) -> bool:
    """True when the foreground window is a recognized game running as
    administrator while this client isn't. Windows (UIPI) then hides every
    key press from the client's keyboard hook while the game has focus, so
    F8/F6 silently do nothing - the first live pass lost a session to it.
    False whenever anything can't be determined (never warn on a guess)."""
    match = _match_foreground_window(aliases_path)
    if match is None:
        return False
    try:
        import win32process

        _, pid = win32process.GetWindowThreadProcessId(match[0])
    except Exception:  # noqa: BLE001
        return False
    return process_is_elevated(pid) is True and process_is_elevated() is False


# --- Games no launcher knows (2026-10-06) -----------------------------------
# A game started from an alternative launcher, GOG offline, itch.io, a USB key
# or a plain folder matches neither the alias table nor Steam/Epic metadata
# (Hugario's Dave the Diver sat on "Abra um jogo"). Two more passes, both
# decided in code:
#   4. the player's own earlier answer: when the voice fallback resolved a
#      game, client.main remembers "this exe = that name" in a LOCAL file
#      (this PC only, never game_aliases.json, never the server);
#   5. the window's own title (else the exe's product name), only when
#      the window fills its monitor (fullscreen/borderless, as games run and
#      browsers/chat apps usually don't), the exe is not a known non-game or
#      an Electron app, and the name isn't a generic engine/launcher label.
REMEMBERED_GAMES_PATH = Path(os.environ.get("APPDATA") or Path.home()) / "Parca" / "remembered_games.json"

# Exe stems (lowercase, no .exe) that are never games, however they're shown.
_NOT_GAME_EXES = frozenset({
    "explorer", "chrome", "msedge", "firefox", "opera", "opera_gx", "brave", "vivaldi", "iexplore",
    "discord", "discordptb", "discordcanary", "slack", "teams", "ms-teams", "zoom", "skype", "whatsapp",
    "telegram", "signal", "spotify", "vlc", "mpc-hc", "mpc-hc64", "mpc-be64", "mpv", "potplayermini64",
    "potplayermini", "wmplayer", "video.ui", "applicationframehost", "obs64", "obs32", "streamlabs obs",
    "steam", "steamwebhelper", "epicgameslauncher", "galaxyclient", "eadesktop", "origin", "upc",
    "battle.net", "riotclientservices", "xboxapp", "gamebar", "code", "devenv", "notepad", "notepad++",
    "winword", "excel", "powerpnt", "acrobat", "acrord32", "cmd", "powershell", "pwsh", "windowsterminal",
    "taskmgr", "searchhost", "shellexperiencehost", "startmenuexperiencehost", "lockapp",
    "systemsettings", "python", "pythonw", "ombri", "hydra", "hydralauncher",
    "microsoft.media.player", "microsoft.photos", "photos", "msteams", "olk", "outlook", "onenote",
    "snippingtool", "screenclippinghost", "msedgewebview2", "kodi", "plex", "plexamp", "netflix",
    "stremio", "jellyfinmediaplayer", "kmplayer64", "gom", "smplayer", "anydesk", "teamviewer",
    "parsecd", "moonlight", "rustdesk", "vmware", "virtualboxvm", "obs", "nvidia share",
    "nvcontainer", "radeonsoftware", "amdrsserv",
})
# Product names that say nothing about which game it is (compared folded).
_GENERIC_PRODUCT_NAMES = frozenset({
    "unrealgame", "ue4game", "ue5game", "unreal engine", "unity", "unity player", "unityplayer",
    "godot engine", "godot", "game", "game client", "client", "launcher", "application", "app",
    "microsoft windows operating system", "nw js", "electron", "chromium", "cef", "python",
    "java tm platform se binary", "openjdk platform binary", "java", "javaw", "love", "renpy",
    "loading", "carregando", "splash", "untitled", "default", "window", "main window", "sem titulo",
})
_product_name_cache: dict[str, str | None] = {}


def _fold(text: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", text.lower()).split())


def _is_electron_app(exe_path: Path) -> bool:
    try:
        return (exe_path.parent / "resources" / "app.asar").exists()
    except OSError:
        return False


def _not_a_game_exe(exe_path: Path) -> bool:
    windir = (os.environ.get("SystemRoot") or r"C:\Windows").lower().rstrip("\\") + "\\"
    return (str(exe_path).lower().startswith(windir)
            or _normalize_exe_stem(exe_path.name) in _NOT_GAME_EXES
            or exe_path.stem.lower() in _NOT_GAME_EXES or _is_electron_app(exe_path))


# On `_NOT_GAME_EXES` because their NAME is no game's, but the picture in the window can be one: Windows' frame round
# a Store game (Minecraft Bedrock), a game streamed from another PC. There a title that names a game counts.
_SHOWS_A_GAME_EXES = frozenset({"applicationframehost", "moonlight", "parsecd", "rustdesk", "anydesk", "teamviewer",
                                "vmware", "virtualboxvm"})
_CLOUD_PLAY_TITLES = ("xbox cloud gaming", "geforce now", "amazon luna", "boosteroid")  # played in a browser tab
_LAUNCHER_TITLE_RE = re.compile(r"\blauncher\b", re.IGNORECASE)


def _only_names_a_game(title: str, exe_path: Path | None) -> bool:
    """The title has a game's name, but the window is not the game: its launcher ("Minecraft Launcher"), or a program
    that is never one (a wiki page in the browser, a Discord channel, a folder). Counted as the game, they took the
    real one's place in the recap trigger, and its end was never seen (2026-12-25)."""
    if _LAUNCHER_TITLE_RE.search(title):
        return True
    if exe_path is None or exe_path.stem.lower() in _SHOWS_A_GAME_EXES:
        return False
    if any(service in title.lower() for service in _CLOUD_PLAY_TITLES):
        return False
    return _not_a_game_exe(exe_path)


def clean_product_name(raw: str | None) -> str | None:
    """A product/file-description string as a game name, or None when it's
    empty or generic ("UnrealGame", "Unity Player", a launcher...)."""
    if not raw:
        return None
    name = " ".join(re.sub(r"[\u2122\u00ae\u00a9]", " ", raw).split()).strip(" .-_")
    folded = _fold(name)
    if len(folded) < 2 or folded in _GENERIC_PRODUCT_NAMES:
        return None
    if any(w in folded.split() for w in ("launcher", "setup", "installer", "crashreporter", "updater")):
        return None
    if "microsoft windows" in folded or "sistema operacional" in folded:
        return None   # Windows' own programs, in any display language
    return name


_TITLE_SEPARATORS = re.compile(r"\s+[-|–—:]\s+")
_TITLE_NOISE = re.compile(r"\s*(\(.*?\)|\[.*?\]|\bv?\d+(\.\d+)+\w*|\b(dx1[12]|dx9|vulkan|opengl|64-bit|32-bit)\b)\s*",
                          re.IGNORECASE)


def clean_window_title(title: str | None) -> str | None:
    """A game window's title as a game name: the part before " - " / " | ",
    without versions, renderer tags or bracketed bits; None when generic.
    Games mostly title their window with their own name ("DAVE THE DIVER",
    "Risk of Rain 2") - more reliably than the exe's version resource, which
    Unity players leave empty and Unreal fills with "UE4Game" or a codename
    (measured on the installed REPO, Risk of Rain 2 and Tell Me Why)."""
    if not title:
        return None
    head = _TITLE_SEPARATORS.split(title.strip(), maxsplit=1)[0]
    return clean_product_name(_TITLE_NOISE.sub(" ", head))


def exe_product_name(exe_path: Path) -> str | None:
    """The game's own name from its exe's version resource (ProductName,
    else FileDescription), cleaned; None when missing or generic. Cached."""
    key = str(exe_path).lower()
    if key in _product_name_cache:
        return _product_name_cache[key]
    name = None
    try:
        import win32api

        langs = win32api.GetFileVersionInfo(str(exe_path), "\\VarFileInfo\\Translation") or [(0x0409, 0x04B0)]
        for field in ("ProductName", "FileDescription"):
            for lang, codepage in langs:
                try:
                    value = win32api.GetFileVersionInfo(
                        str(exe_path), f"\\StringFileInfo\\{lang:04x}{codepage:04x}\\{field}")
                except Exception:  # noqa: BLE001 - field missing in this language
                    continue
                name = clean_product_name(value)
                if name:
                    break
            if name:
                break
    except Exception:  # noqa: BLE001 - no version resource, pywin32 missing
        name = None
    _product_name_cache[key] = name
    return name


def _window_fills_monitor(hwnd) -> bool:
    """True when `hwnd` covers its whole monitor (exclusive or borderless
    fullscreen), within 2 px. False on any doubt."""
    try:
        import win32api

        rect = _window_bounds(hwnd)
        if rect is None:
            return False
        monitor = win32api.GetMonitorInfo(win32api.MonitorFromWindow(hwnd, 2))["Monitor"]
        left, top, right, bottom = rect["left"], rect["top"], rect["left"] + rect["width"], rect["top"] + rect["height"]
        return all(abs(a - b) <= 2 for a, b in zip((left, top, right, bottom), monitor))
    except Exception:  # noqa: BLE001
        return False


def _remembered_games() -> dict:
    try:
        data = json.loads(REMEMBERED_GAMES_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def remembered_game_for(exe_path: Path) -> str | None:
    entry = _remembered_games().get(str(exe_path).lower())
    return entry.get("name") if isinstance(entry, dict) and entry.get("name") else None


def remembered_count() -> int:
    return len(_remembered_games())


def forget_remembered_games() -> int:
    """Settings window's "Esquecer": drop every remembered game on this PC.
    Returns how many were forgotten. The app asks for the name again the
    next time such a game is in front (detection re-reads the file)."""
    count = remembered_count()
    try:
        REMEMBERED_GAMES_PATH.unlink(missing_ok=True)
    except OSError:
        return 0
    return count


def foreground_exe_path() -> Path | None:
    try:
        import win32gui
        import win32process

        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return None
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        if pid == os.getpid():
            return None
        return _process_image_path(pid)
    except Exception:  # noqa: BLE001
        return None


def remember_game_for_foreground(name: str) -> Path | None:
    """After the player NAMED the game by voice: remember "the foreground exe
    = name" on this PC, so next time it's detected without asking. Skips
    known non-games and Electron apps (Discord, a launcher...). Returns the
    remembered exe path, or None when nothing was saved."""
    name = (name or "").strip()
    exe_path = foreground_exe_path()
    if not name or exe_path is None or _not_a_game_exe(exe_path):
        return None
    data = _remembered_games()
    data[str(exe_path).lower()] = {"name": name, "exe": exe_path.name,
                                   "saved": time.strftime("%Y-%m-%dT%H:%M:%S")}
    try:
        REMEMBERED_GAMES_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = REMEMBERED_GAMES_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(REMEMBERED_GAMES_PATH)
    except OSError:
        return None
    return exe_path


# The process behind the last matched game window (docs/player_notes.md,
# piece C): the end-of-session recap asks whether that PROCESS is still
# alive - never whether it has focus, so alt-tabbing to Discord or a browser
# mid-play is not "the game is gone". Set by `_match_foreground_window()` on
# every match; read by main.py's recap trigger.
_LAST_GAME_PROCESS: dict = {"game": None, "pid": None, "exe": None, "title": ""}


def _note_game_process(game: str, pid: int, exe_path: Path | None, title: str = "") -> None:
    _LAST_GAME_PROCESS.update(game=game, pid=pid, exe=exe_path, title=title)


def last_game_process() -> tuple[str, int, Path | None] | None:
    """`(game, pid, exe_path)` of the most recently matched game window, or
    None before the first match."""
    g = _LAST_GAME_PROCESS
    return (g["game"], g["pid"], g["exe"]) if g["game"] and g["pid"] else None


def last_game_title() -> str:
    """The window title of that same match ("Minecraft* 26.3 - Singleplayer"):
    the Java game writes its version there, which client/game_context.py uses
    when the process's own command line cannot be read. "" before a match."""
    return _LAST_GAME_PROCESS["title"] or ""


def game_process_alive(pid: int | None, exe_path: Path | None) -> bool:
    """True while `pid` still runs the executable it ran when the game was
    matched (a reused pid with another exe counts as gone). Opens the process
    the same limited way `_process_image_path()` does - works on elevated
    games too. No pid = nothing to watch = never "alive"."""
    if not pid:
        return False
    path = _process_image_path(pid)
    if path is None:
        return False
    return exe_path is None or str(path).lower() == str(exe_path).lower()


def _match_foreground_window(aliases_path: Path) -> tuple[int, str] | None:
    """The shared lookup behind `detect_game()` (name only) and
    `get_foreground_game_window_rect()` (also needs the hwnd, to crop
    capture to it) - single source of truth for the matching logic, so
    the two can never disagree about what counts as "the game". See
    `detect_game()` for the two-pass process-name-then-title rationale;
    unchanged here, just returning `(hwnd, canonical)` instead of only
    `canonical`.
    """
    try:
        import win32gui
        import win32process

        hwnd = win32gui.GetForegroundWindow()
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        if not hwnd or not title:
            return None
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        # 2026-11-17: Windows can refuse the exe path (a packaged or
        # protected process, a race while it is still starting). That used to
        # abort the WHOLE lookup, so a game sitting right there in the
        # foreground went unrecognized - no name, and
        # `capture_game_window_jpeg()` raised, so the turn ran with no
        # screenshot at all. The TITLE pass needs no exe path; only the
        # passes that genuinely do are skipped now.
        exe_path = _process_image_path(pid)
        process_name = exe_path.name.lower() if exe_path is not None else ""
    except Exception:  # noqa: BLE001 - pywin32 missing, no window, ...
        return None

    def hit(matched: str) -> tuple[int, str]:
        # the recap trigger watches this process; game_context reads it (edition, version)
        _note_game_process(matched, pid, exe_path, title)
        return (hwnd, matched)

    aliases = load_game_aliases(aliases_path)
    process_stem = _normalize_exe_stem(process_name)
    title_lower = title.lower()

    if process_stem:
        for entry in aliases:
            canonical = entry.get("canonical_game")
            if not canonical:
                continue
            if any(_normalize_exe_stem(p) == process_stem for p in entry.get("process_names", [])):
                return hit(canonical)

    for entry in aliases:
        canonical = entry.get("canonical_game")
        if not canonical:
            continue
        if any(sub.lower() in title_lower for sub in entry.get("window_title_substrings", [])):
            if _only_names_a_game(title, exe_path):
                # None at once: no later pass may name it after its own title
                return None
            return hit(canonical)

    # Pass 3 (2026-09-24, see launcher_lookup.py): neither a curated exe nor
    # a curated title matched. Before giving up, ask the game's OWN launcher
    # (Steam/Epic) what it's called, from its local install metadata - this
    # is what lets an uncurated game (anything a beta tester or any PC
    # gamer has installed that this project never explicitly aliased) still
    # get a real name instead of no detection at all. Tried LAST,
    # deliberately, so an already-aliased game never pays for this file I/O
    # and a curated match always wins first. The returned name may not be a
    # game_aliases.json canonical string - see detect_game()'s docstring for
    # why that's safe.
    # Passes 3-5 all read the exe; the title pass above did not need it.
    if exe_path is None:
        return None

    launcher_name = launcher_lookup.launcher_game_name(exe_path)
    if launcher_name:
        return hit(launcher_name)

    # Pass 4 (2026-10-06): the name this player gave by voice for this exe.
    remembered = remembered_game_for(exe_path)
    if remembered:
        return hit(remembered)

    # Pass 5 (2026-10-06): the exe's own product name - only for a window
    # that fills its monitor and an exe that isn't a known non-game.
    if not _not_a_game_exe(exe_path) and _window_fills_monitor(hwnd):
        name = clean_window_title(title) or exe_product_name(exe_path)
        if name:
            return hit(name)

    return None


def detect_game(aliases_path: Path) -> str | None:
    """Best-effort: match the foreground window against ``aliases_path``,
    falling back to the game's own launcher metadata (see below).

    For a CURATED game (one in ``aliases_path``), returns the exact
    ``canonical_game`` string from the matched entry - **never** the raw
    detected window title or process name, to avoid recreating the
    game-key-split bug already fixed for Minecraft (a stray "Minecraft."
    vs "Minecraft" game key splitting one game's notes into two
    invisible-to-each-other buckets). Returns ``None`` on any failure or
    total no-match - pywin32 unavailable, no foreground window, nothing
    recognized at all - so the caller can fall back to the manual "Jogo:"
    prompt unconditionally; this must never raise or block normal use for
    an unrecognized game.

    **Three passes, in order, each only tried if the previous ones missed:**

    1. **Process name, GLOBALLY before any title** (2026-09-18, replacing a
       per-entry check that let an EARLIER alias's title substring win over
       a LATER alias's exact process match). An exe name is a stronger
       signal than a window title - a title can carry a loading-screen
       phrase, an appended location, or "(Not Responding)"; an exe name
       essentially never does. Checks every alias's `process_names`
       (normalized via `_normalize_exe_stem()`, so a renderer-suffixed exe
       like `witcher3_dx12.exe` still matches) before pass 2 checks any
       `window_title_substrings` at all.
    2. **Window title substrings** - a same-entry substring check, iterated
       in alias-file order; order-sensitive for genuine substring
       collisions (see the Ragnarök/"God of War" note in
       `game_aliases.json`), left exactly as documented. A launcher, or a
       page about the game, is not the game (`_only_names_a_game()`).
    3. **Launcher metadata** (2026-09-24, see `launcher_lookup.py`) - if
       NEITHER of the above matched anything curated, ask the game's own
       Steam/Epic install metadata what it's called. This is what lets an
       uncurated game - anything a beta tester, or any PC gamer anywhere,
       has installed that was never explicitly aliased - still get a real
       name instead of no detection at all. **The returned name here is
       NOT necessarily a `game_aliases.json` canonical string** - it's a
       real-but-uncurated name, handled exactly like the existing
       free-form voice-detection fallback (session-scoped, never written
       to `game_aliases.json`, honest "sem anotações" disclosure since
       there's no curated content for it - see CLAUDE.md's Principle 2/3).
       This is safe by construction: every caller downstream already
       tolerates "a real game name with zero curated notes" for the exact
       same reason a known-but-content-free curated game already works
       today.
    """
    match = _match_foreground_window(aliases_path)
    return match[1] if match else None


def get_foreground_game_window_rect(aliases_path: Path) -> dict | None:
    """The foreground window's bounds - `{"left", "top", "width", "height"}`,
    mss-ready - IFF it matches a known game alias (`_match_foreground_window()`,
    the SAME matching `detect_game()` uses). `None` on any miss: no match, no
    pywin32, no window, a zero-size rect.

    Uses DWM's DWMWA_EXTENDED_FRAME_BOUNDS, not win32gui.GetWindowRect() -
    confirmed live (2026-09-24) this actually matters, not just theoretical:
    GetWindowRect() on a MAXIMIZED window returned (-8, -8, 1936, 1048) for
    a monitor whose real visible area is 1920x1080 - Windows' invisible
    resize-border padding on a WS_THICKFRAME window, included in
    GetWindowRect() but never actually rendered. DWMWA_EXTENDED_FRAME_BOUNDS
    is DWM's own composited/visual bounds, correct for both maximized and
    normal windows. Falls back to GetWindowRect() only if the DWM call
    itself fails (pre-Windows-8, or DWM off) - still a working crop, just
    with that padding on a maximized window."""
    match = _match_foreground_window(aliases_path)
    if match is None:
        return None
    return _window_bounds(match[0])


def _window_bounds(hwnd) -> dict | None:
    """`{"left", "top", "width", "height"}` of `hwnd` (DWM visual bounds, see
    get_foreground_game_window_rect), or None."""
    try:
        _ensure_dpi_aware()
        import ctypes

        import win32gui

        DWMWA_EXTENDED_FRAME_BOUNDS = 9

        class _Rect(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        rect = _Rect()
        hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            ctypes.c_void_p(hwnd), DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect)
        )
        if hr == 0:
            left, top, right, bottom = rect.left, rect.top, rect.right, rect.bottom
        else:
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    except Exception:  # noqa: BLE001
        return None
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        return None
    return {"left": left, "top": top, "width": width, "height": height}


# Competitive shooters where the screen is never captured (docs/colonel_mode.md
# rule 3; board 2026-11-20): their publishers forbid live help, and the frame
# carries other players' names and chat. A closed list of exe stems, after
# `_normalize_exe_stem()` (so VALORANT-Win64-Shipping.exe -> "valorant"), plus
# the same names on the detected game itself, whichever pass found it. The
# server drops these frames too (server/companion.py NO_SCREEN_GAMES).
NO_CAPTURE_EXE_STEMS = frozenset({"overwatch", "valorant"})
_NO_CAPTURE_NAME_RE = re.compile(r"\b(?:" + "|".join(sorted(NO_CAPTURE_EXE_STEMS)) + r")\b")


def capture_blocked(game_name: str, exe_stem: str) -> bool:
    """True when this game is one Ombri never takes a screenshot of."""
    return exe_stem in NO_CAPTURE_EXE_STEMS or bool(_NO_CAPTURE_NAME_RE.search(game_name.lower()))


class ScreenBlockedGame(RuntimeError):
    """The game in front is on `NO_CAPTURE_EXE_STEMS`: no screenshot, by rule.
    Its own class so the answer can say the true reason ("jogo_competitivo"),
    not "the game wasn't in front"."""


class NoForegroundGame(RuntimeError):
    """`capture_game_window_jpeg()` found no recognized game in front.

    A separate class from every other capture failure (a broken mss grab, no
    display, an encode error) for one reason: the caller can then tell the
    player the TRUE thing - "o jogo nao estava na frente" - instead of a
    generic "nao consegui ver a tela", and the reason travels with the
    question so the ANSWER can say it too (main.py `_capture_for_turn()`,
    server/companion.py `NO_SCREEN_LINES`). Owner, 2026-11-17: a screen
    question answered "I can't read images", which was never true."""


def foreground_window_debug() -> str:
    """One line describing what is actually in front - title, exe, whether it
    fills its monitor - for capture.log. DIAGNOSIS ONLY: nothing decides
    anything from this, and it never raises."""
    try:
        import win32gui
        import win32process

        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return "janela=nenhuma"
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            exe = _process_image_path(pid)
        except Exception:  # noqa: BLE001
            exe = None
        return (f"titulo={title[:80]!r} exe={(exe.name if exe else None)!r} "
                f"tela_cheia={_window_fills_monitor(hwnd)}")
    except Exception as exc:  # noqa: BLE001
        return f"janela=desconhecida ({exc})"


CAPTURE_LOG_PATH = REMEMBERED_GAMES_PATH.parent / "capture.log"
CAPTURE_LOG_MAX_LINES = 200


def log_capture_failure(exc: BaseException) -> None:
    """Append one timestamped line - the error plus what was really in front -
    to %APPDATA%/Parca/capture.log, keeping the last
    CAPTURE_LOG_MAX_LINES.

    Why a file (owner, 2026-11-17): a capture failure existed only as a line
    in a console window the player never looks at, so "Ombri couldn't see my
    screen" left NO evidence behind by the time it was reported - the cause
    had to be read out of the source instead of out of a log. Never raises: a
    log that fails must not break the turn."""
    try:
        line = (f"{time.strftime('%Y-%m-%dT%H:%M:%S')}\t{type(exc).__name__}: {exc}\t"
                f"{foreground_window_debug()}\n")
        CAPTURE_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        old: list[str] = []
        if CAPTURE_LOG_PATH.exists():
            old = CAPTURE_LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
        CAPTURE_LOG_PATH.write_text("".join(old[-(CAPTURE_LOG_MAX_LINES - 1):]) + line, encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def capture_process_window_jpeg(pid: int, max_width: int = 960) -> bytes:
    """The visible top-level window of process `pid` (the game Ombri itself opened for a check, Combo's look), cropped
    to its bounds. Only when that window is in front: anything covering it would be in the picture, so then it raises
    and there is no picture. Ombri's own windows are blacked out as in every capture."""
    import win32gui
    import win32process

    found: list = []

    def visit(hwnd, _):
        if win32gui.IsWindowVisible(hwnd) and not win32gui.IsIconic(hwnd):
            if win32process.GetWindowThreadProcessId(hwnd)[1] == pid and win32gui.GetWindowText(hwnd):
                found.append(hwnd)
        return True

    win32gui.EnumWindows(visit, None)
    if not found:
        raise RuntimeError("no window")
    hwnd = found[0]
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:  # noqa: BLE001 - Windows may refuse; the check below decides
        pass
    time.sleep(0.3)
    if win32gui.GetForegroundWindow() != hwnd:
        raise RuntimeError("not in front")
    rect = _window_bounds(hwnd)
    if rect is None:
        raise RuntimeError("no bounds")
    return capture_screenshot_jpeg(max_width=max_width, region=rect, not_own=frozenset({pid}))


def capture_game_window_jpeg(aliases_path: Path, max_width: int = _MAX_WIDTH) -> bytes:
    """The real turn-taking entry point (see module docstring): screenshots
    ONLY the recognized foreground game window, cropped to its bounds -
    never the whole monitor. Raises RuntimeError if the foreground window
    isn't a recognized game, so the caller's existing try/except (every
    call site already treats a capture failure as "no scene, carry on")
    is the failure path - never a silent whole-monitor fallback."""
    match = _match_foreground_window(aliases_path)
    if match is None:
        raise NoForegroundGame("nenhum jogo reconhecido em primeiro plano — captura pulada")
    hwnd, name = match
    if capture_blocked(name, _foreground_exe_stem(hwnd)):
        raise ScreenBlockedGame(f"{name}: jogo competitivo, a tela nunca é capturada")
    rect = _window_bounds(hwnd)
    if rect is None:
        raise NoForegroundGame("nenhum jogo reconhecido em primeiro plano — captura pulada")
    return capture_screenshot_jpeg(max_width=max_width, region=rect)


def _foreground_exe_stem(hwnd) -> str:
    """The normalized exe stem of ``hwnd``'s process, "" when Windows won't say."""
    try:
        import win32process

        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        path = _process_image_path(pid)
        return _normalize_exe_stem(path.name) if path is not None else ""
    except Exception:  # noqa: BLE001
        return ""


# --------------------------------------------------------------------------- #
# Voice fallback for game detection (README - "Automatic game detection -
# voice fallback"), 2026-09-18
# --------------------------------------------------------------------------- #
def _normalize_game_text(text: str) -> str:
    """Lowercase, accent-stripped, punctuation-collapsed form of a game
    name or a transcribed spoken answer, for `resolve_spoken_game()` -
    same accent-insensitive posture as `companion.classify_confirmation()`
    (Scribe is not reliable about accents/diacritics)."""
    t = unicodedata.normalize("NFKD", text.strip().lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[^\w\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def resolve_spoken_game(transcript: str, candidates: list[str], min_ratio: float) -> str | None:
    """Deterministically match a transcribed spoken answer to one of
    ``candidates`` - real, already-known game names (typically
    ``known_games(chroma_dir)`` unioned with every ``canonical_game`` in
    ``game_aliases.json`` - see README). **Never returns the raw
    transcript** - matched or not, the only possible return values are one
    of ``candidates`` verbatim, or ``None``. This is the same invariant
    `detect_game()` already documents for auto-detected titles/process
    names, applied here to a spoken answer instead (see the historical
    "Minecraft"/"Minecraft." key-split bug in CLAUDE.md - a transcribed
    name becoming its own new key, unmatched against anything real, would
    be exactly that bug class again, just voice-triggered).

    Every candidate gets a score, in three tiers (a candidate never falls
    to a weaker tier than the strongest rule it satisfies):
      2.0  exact match after `_normalize_game_text()`.
      1.0  one normalized string fully CONTAINS the other - handles a
           full spoken sentence ("to jogando o the witcher 3" contains
           "the witcher 3") as well as a short/partial answer ("witcher"
           is contained BY "the witcher 3"). Safe in both directions
           because it is only ever checked against a short, closed
           candidate list, never free text matching free text.
      <1.0 otherwise, a `difflib.SequenceMatcher` ratio, only counted if
           it clears ``min_ratio`` (a closed, code-decided cutoff - see
           `config.DEFAULT_GAME_VOICE_MATCH_MIN_RATIO`, Principle 4's
           "threshold is a safety mechanism, not a tuning knob" posture).

    The highest-scoring candidate wins **only if it is the sole candidate
    at that score** - a tie at ANY tier resolves to no match. This is not
    hypothetical: an unqualified *"god of war"* answer genuinely ties at
    the containment tier between "God of War (2018)" and "God of War
    Ragnarök" - the SAME collision this project already hit and had to
    fix with alias-file ordering on the window-title side (see
    `game_aliases.json`), just reachable here with no "order" to lean on.
    An early version of this function picked whichever candidate came
    first in iteration order for that case - a silent wrong guess -
    caught before shipping by testing exactly that input; tie-detection
    at every tier, not just the fuzzy one, is the fix. Ambiguous is
    exactly a case not to guess on (Principle 3) - it re-asks once
    (`main.resolve_active_game_by_voice()`), same as an outright miss.
    """
    q = _normalize_game_text(transcript)
    if not q or not candidates:
        return None

    scored: list[tuple[str, float]] = []
    for c in candidates:
        c_norm = _normalize_game_text(c)
        if not c_norm:
            continue
        if c_norm == q:
            score = 2.0
        elif c_norm in q or q in c_norm:
            score = 1.0
        else:
            score = difflib.SequenceMatcher(None, q, c_norm).ratio()
            if score < min_ratio:
                continue
        scored.append((c, score))
    if not scored:
        return None

    top = max(s for _c, s in scored)
    winners = [c for c, s in scored if s == top]
    return winners[0] if len(winners) == 1 else None


# Answers to "which game are you playing?" that mean "none" (owner, 2026-11-03:
# say so and Ombri stops asking). Compared whole, after `_normalize_game_text()`
# and the fillers below - never "contains", so "não, tô jogando Minecraft" is
# still a game answer. Every language in one set: Scribe can mislabel the
# language, and no phrase here means anything else in another one.
NO_GAME_ANSWERS = frozenset({
    # pt
    "nao", "nada", "nada nao", "nenhum", "nenhum jogo", "nenhum nao", "sem jogo", "agora nao",
    "nenhum por enquanto", "nada por enquanto", "nao tem jogo", "nao e jogo", "nao e nenhum jogo",
    "to sem jogo", "estou sem jogo",
    "nao to jogando", "nao estou jogando", "nao to jogando nada", "nao estou jogando nada",
    "nao to jogando nenhum", "nao estou jogando nenhum", "nao to jogando nenhum jogo",
    "nao estou jogando nenhum jogo", "nao to jogando agora", "nao estou jogando agora",
    "nao to jogando nada agora", "nao estou jogando nada agora",
    "nao to em jogo nenhum", "nao estou em jogo nenhum", "nao to jogando nenhum jogo agora",
    # en
    "no", "nope", "none", "nothing", "no game", "not now", "not right now", "nothing right now",
    "no game right now", "not playing", "not playing anything", "not playing right now",
    "i m not playing", "im not playing", "i am not playing", "i m not playing anything",
    "im not playing anything", "i am not playing anything", "i m not playing a game",
    "i am not playing a game", "i m not playing any game", "i am not playing any game",
    "i m not playing right now", "i am not playing right now", "i m not playing anything right now",
    # es (neutral + the heard-side regional "ahorita"; "nada" / "no" are shared above)
    "ninguno", "ninguna", "ningun juego", "sin juego", "estoy sin juego", "no hay juego", "no es un juego",
    "no es ningun juego", "no juego nada", "no estoy jugando", "no estoy jugando nada",
    "no estoy jugando a nada", "no estoy jugando ningun juego", "no estoy jugando ahora",
    "no estoy jugando nada ahora", "no estoy jugando ahorita", "no estoy en ningun juego",
    "ahora no", "ahora nada", "ahora mismo no", "ahorita no", "ahorita nada", "nada ahora",
    "por ahora nada", "por ahora ninguno", "ninguno por ahora", "ninguno todavia", "todavia no", "todavia nada",
    "aun no", "aun nada",
})
# Said before or after the answer itself ("Ombri, nenhum", "ah, none", "eu não tô jogando").
_NO_GAME_FILLERS = frozenset({"ombri", "ah", "ahn", "eh", "hm", "hmm", "uh", "um", "olha", "cara", "mano",
                              "eu", "well", "oh", "pues", "bueno", "obrigado", "thanks", "gracias", "che", "oye",
                              "mira"})


def is_no_game_answer(transcript: str) -> bool:
    """True when the spoken answer to the game question means "I'm not
    playing anything" - a closed list, matched whole (Principle 1). Checked
    before `resolve_spoken_game()`, whose containment tier would otherwise
    let a short "nada" match inside a longer candidate name."""
    words = _normalize_game_text(transcript).split()
    while words and words[0] in _NO_GAME_FILLERS:
        words.pop(0)
    while words and words[-1] in _NO_GAME_FILLERS:
        words.pop()
    return " ".join(words) in NO_GAME_ANSWERS
