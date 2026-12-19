"""client/music.py - the player's music while they play (phase 1,
docs/plans/2026-12-10_music_connectors.md): pause, next, what's playing,
quieter / louder, open Spotify or YouTube Music, open a saved playlist, play a
song by name (the server finds its video, this plays it).

The server reads the words and asks for one action from a closed list
(`music` message); `MusicControl.run()` checks it again and does it HERE. The
answer (`music_result`) is how it went, and the song's name only when the
player asked for it.

How: Windows' own list of what is playing (the media box by the volume icon,
GlobalSystemMediaTransportControlsSessionManager). A command goes to ONE chosen
session, never through the plain media keys, which hit whatever played last.

Which session, when nothing in the words named music (a lone "próxima", the
ducker, `turn_start.music`): `pick()`, sure music only.
- Spotify's app, by its app id; the YouTube Music app installed from a browser.
- A browser tab: Windows only says "Chrome" or "Edge" and the title, so a tab
  counts only while one of that browser's windows shows this same song on
  YouTube Music or Spotify (the tab in front in its window). Any other is left alone.
For words that do name music ("pausa a música"): `choose()`. A tab that is paused or
behind another tab shows no song in its window's title (measured 2026-12-16), so there
a browser's session counts too. What can be heard goes first.
- Through Windows, NEVER Ombri's own video player (a hidden Edge, client/video_player.py). That
  Edge starts with its media keys off, so Windows never lists it
  (eval/auto_checks.py keeps it so); and if it ever were listed, its app id
  names its profile folder, and its windows never count as evidence.

"Play X" (2026-12-17) opens YouTube Music's own website in an ordinary Edge window BEHIND the game
(`MusicWindow`), on a profile of its own. It never takes the keyboard, and the player can look at it, click
in it and close it: it is never hidden, moved away or scripted (YouTube's rules, impossible.md). Windows lists
it under an id of its own (`MUSIC_WINDOW`), so every command below works on it as on any music app.
If that window doesn't come up, the song plays in Ombri's in-game player (`PanePlayer`, 2026-12-16).
Windows can't see that one, so the commands reach it directly, by what is heard (`_whose`): a song of
Ombri's that plays goes first; a pause also stops the music app if both play; "volta a música" goes
back to whichever was commanded last. A video in the pane is not music.
Only with neither (no Edge, the UI closed) does the song open on YouTube Music in the browser.

Spotify disconnected in Settings (owner, 2026-12-17): no command picks it, opens it or offers it, and a
browser tab counts only while something says it is not Spotify's (`left_alone`). Only the ducker still
sees it, so Ombri is heard.

Nothing here touches the game's process, the system volume or the internet.
"""
from __future__ import annotations

import asyncio
import os
import re
import subprocess
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from client import playlists_store
from client.proc import NO_WINDOW

OPS = ("pause", "resume", "next", "previous", "now", "volume_down", "volume_up", "open", "playlist",
       "song", "spotify_search")
SERVICES = {"spotify": "spotify:", "spotify_web": "https://open.spotify.com/",
            "youtube_music": "https://music.youtube.com/"}
SONG_URL = "https://music.youtube.com/watch?v="
ACTION_TIMEOUT = 4.0   # one action, all told: the server waits 8 s for the answer
SONG_TIMEOUT = 22.5    # a song with its fallbacks (the server waits 26 s): the window, then the in-game player
MAX_ALTS = 2           # other uploads of the song the in-game player tries when YouTube refuses one
SONG_STARTS = 12.0     # ...of which waiting for it to play
SONG_OTHER_NAME = 6.0  # playing this long after under a title we don't know (translated): it is the song
SONG_HIDDEN = 3.5      # nothing playing this long after opening: the page may be hidden, so show it
PANE_SONG_TIMEOUT = 8.0  # Ombri's own player answers within game_pane SONG_WAIT_S
PANE_STATUSES = ("ok", "loading", "refused", "signin", "failed")
WINDOW_UP = 6.0        # Ombri's music window is on screen within this, or the in-game player takes the song
WINDOW_STILL = 7.0     # ...and this long without playing: one press on play
WINDOW_BEHIND = 4.0    # how long after its start the window is kept under everything else
WINDOW_ADS = 240.0     # signed out, ads come first under their own titles (over 75 s in a row, 2026-12-17)
OWN = "ombri"          # `_last_app` when the last command was on Ombri's own song
LOOK_TIMEOUT = 1.5     # which browser has the music, before opening a page in it
QUICK_TIMEOUT = 0.4    # a look while the ducker waits
TURN_TIMEOUT = 0.2     # ...while the player's question waits to go out
SEEN_FOR = 10.0        # the ducker may use music found this recently when a fresh look is slow
VOLUME_STEP = 0.2
SEARCH_CHARS = 160
NAMES_SENT = 5         # saved playlists named when the one asked for isn't there
VOLUME_MIN = 0.05      # "abaixa a música" never mutes it
YTM_APP_ID = "cinhimbnkkaeohfgghhklpknlkffjgod"  # YouTube Music installed as an app, in the app id
# the word in a browser's app id -> its exe. Firefox's app id is a hash.
BROWSERS = {"msedge": "msedge.exe", "chrome": "chrome.exe", "brave": "brave.exe", "opera": "opera.exe",
            "vivaldi": "vivaldi.exe", "firefox": "firefox.exe", "308046b0af4a39cb": "firefox.exe"}

# a music site installed as an app from Edge: the app id starts with its address
WEB_APPS = ("music.youtube.com", "open.spotify.com")
_YTM_TITLE = re.compile(r"\s[-–|•]\s*youtube music\b")  # "Song - YouTube Music - Google Chrome"
# a window on that site, whatever it plays (paused, YouTube Music's title is only "YouTube Music")
_SITE_TITLE = {"youtube_music": re.compile(r"(?:^|\s[-–|•]\s)youtube music\b(?! - (?:pesquisa|google search|search|buscar))"),
               "spotify": re.compile(r"^spotify [-–] web player\b|\s\| spotify\b")}
_YT_TITLE = re.compile(r"\s[-–|•]\s*youtube\b")  # "Video - YouTube", YouTube Music's too
_HIDDEN = re.compile("[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")  # browsers put them in titles ("Microsoft\u200b Edge")
_COUNT = re.compile(r"^\(\d+\+?\) ")  # YouTube puts the unread notifications first: "(8) Song - YouTube"
OMBRI_PROFILE = re.compile(r"^msedge.*\.player\.")  # Edge ends its app id with the profile folder (seen live, 2026-12-11)


# Ombri's own music window: Edge started with --app, on the profile folder "music". A tab of any Edge,
# whatever its profile, is plain "MSEdge": it could be the player's (learning.md, 2026-12-17)
MUSIC_WINDOW = re.compile(r"^msedge\..*\.music\.default$")


@dataclass(frozen=True)
class AllBut:
    """The processes to leave alone, when only a few may be touched."""
    these: frozenset[int]

    def __contains__(self, pid: int) -> bool:
        return pid not in self.these


@dataclass(frozen=True)
class Media:
    """One entry of Windows' list."""
    app_id: str
    title: str = ""
    artist: str = ""
    playing: bool = False
    raw: object = None
    album: str = ""                      # YouTube Music names one; YouTube and Spotify's page don't (2026-12-16)
    can: frozenset[str] | None = None    # "next" / "previous" when the player has them; None = not said
    current: bool = False                # the one Windows itself would command


@dataclass(frozen=True)
class Window:
    """A titled window of a browser. `ombri`: of one of Ombri's own Edges."""
    exe: str
    title: str
    ombri: bool = False


def plain(text: str) -> str:
    """A title to compare: lower case, ordinary spaces (YouTube Music writes its name
    with a no-break space, Edge hides a zero-width one in its own)."""
    return _COUNT.sub("", " ".join(_HIDDEN.sub("", text or "").split()).lower())


def is_window(media: Media) -> bool:
    """Ombri's own music window."""
    return bool(MUSIC_WINDOW.match(media.app_id.lower()))


def exe_of(app_id: str) -> str | None:
    """The process a session's sound comes from."""
    app = app_id.lower()
    if app.startswith("spotify"):  # Spotify.exe, or SpotifyAB.SpotifyMusic_... from the Store
        return "spotify.exe"
    if app.startswith(WEB_APPS):
        return "msedge.exe"
    return next((exe for word, exe in BROWSERS.items() if word in app), None)


def is_music(media: Media, windows: list[Window]) -> bool:
    """Surely the player's music, and surely not Ombri's own video."""
    app = media.app_id.lower()
    if OMBRI_PROFILE.match(app):
        return False
    if is_window(media) or app.startswith(("spotify", *WEB_APPS)) or YTM_APP_ID in app:
        return True
    exe = exe_of(media.app_id)
    if exe is None:
        return False
    title, artist = plain(media.title), plain(media.artist)
    for w in windows:
        if w.ombri or w.exe.lower() != exe:
            continue
        text = plain(w.title)
        # the window must be showing THIS song: a search for "spotify premium", or YouTube
        # Music in one window and a stream playing in another, proves nothing
        if not title or not text.startswith(title):
            continue
        rest = text[len(title):]
        if _YTM_TITLE.search(rest) or (artist and rest.startswith(f" • {artist}")):
            return True  # (Spotify's web player titles its tab "song • artist" while it plays)
    return False


def left_alone(media: Media, windows: list[Window]) -> str:
    """With Spotify disconnected: "spotify" (its app, its page, or a browser with its page in front), "unsure" (a browser tab that may be
    its page: Windows doesn't say the site) or "" (surely not Spotify). Neither of the first two is touched."""
    app = media.app_id.lower()
    if app.startswith(("spotify", "open.spotify.com")):
        return "spotify"
    if is_window(media) or app.startswith("music.youtube.com") or YTM_APP_ID in app:
        return ""
    exe, title, artist = exe_of(media.app_id), plain(media.title), plain(media.artist)
    if exe is None:
        return ""  # no music app Ombri knows: `rank` never takes it
    shown = [text[len(title):] for w in windows if not w.ombri and w.exe.lower() == exe
             and (text := plain(w.title)).startswith(title)] if title else []
    if artist and any(rest.startswith(f" • {artist}") for rest in shown):
        return "spotify"
    # YouTube Music names the album; Spotify's page doesn't (measured 2026-12-16)
    return "" if media.album.strip() or any(_YT_TITLE.search(rest) for rest in shown) else \
        "spotify" if "spotify" in sites_of(exe, windows) else "unsure"


def pick(media: list[Media], windows: list[Window], last_app: str = "") -> Media | None:
    """The one session a command goes to: what is playing, then the one last
    commanded ("volta a música" after "pausa a música"), then Spotify's app."""
    mine = [m for m in media if is_music(m, windows)]
    if not mine:
        return None
    return max(mine, key=lambda m: (m.playing, m.app_id == last_app, m.app_id.lower().startswith("spotify")))


def sites_of(exe: str, windows: list[Window]) -> set[str]:
    """The music sites this browser has in a window's front tab."""
    return {site for w in windows if not w.ombri and w.exe.lower() == exe
            for site, title in _SITE_TITLE.items() if title.search(plain(w.title))}


def rank(media: Media, windows: list[Window]) -> int:
    """3 sure music; 2 a browser with YouTube Music or Spotify in a window, or a song with an album; 1 any other
    browser session (a plain YouTube tab); 0 never: another program, Ombri's own video."""
    if is_music(media, windows):
        return 3
    exe = exe_of(media.app_id)
    if exe is None or OMBRI_PROFILE.match(media.app_id.lower()):
        return 0
    return 2 if media.album.strip() or sites_of(exe, windows) else 1


def choose(media: list[Media], windows: list[Window], last_app: str = "", op: str = "") -> Media | None:
    """The session for a command whose words name music. What is playing goes first, whatever
    its rank: "pausa a música" is about what the player hears, never a paused Spotify behind it.
    "Volta a música" goes back to the one last commanded, and never starts an unsure tab
    while sure music is there. Then Windows' own choice breaks a tie."""
    ranked = [(r, m) for m in media if (r := rank(m, windows))]
    if not ranked:
        return None

    def key(item: tuple[int, Media]) -> tuple:
        r, m = item
        last = bool(last_app) and m.app_id == last_app
        tie = (m.current, m.app_id.lower().startswith("spotify"))
        if op == "resume":
            return (last and not m.playing, r > 1, not m.playing, r, *tie)
        return (m.playing, r, last, *tie)
    return max(ranked, key=key)[1]


def home_browser(site: str, media: list[Media], windows: list[Window]) -> tuple[int, str]:
    """(how sure, exe) of the browser the player uses `site` in: the one to open its pages
    in, as they are signed in there and maybe not in Windows' default browser."""
    best = (0, False, "")
    for exe in dict.fromkeys([exe_of(m.app_id) for m in media] + [w.exe.lower() for w in windows]):
        if exe not in BROWSERS.values():
            continue
        mine = [m for m in media if exe_of(m.app_id) == exe and not OMBRI_PROFILE.match(m.app_id.lower())
                and not is_window(m)]
        sites = sites_of(exe, windows)
        here = site in sites
        if here and any(is_music(m, windows) for m in mine):
            sure = 4  # its window shows the song
        elif site == "youtube_music" and any(m.album.strip() for m in mine):
            sure = 3
        elif here:
            sure = 2
        elif mine and not sites:
            sure = 1
        else:
            sure = 0
        best = max(best, (sure, any(m.playing for m in mine), exe))
    return best[0], best[2] if best[0] else ""


_WORD = re.compile(r"\w+")


def same_song(title: str, expected: str) -> bool:
    """Windows' title ("Monde Nouveau") and the video's ("Oscar Anton - Monde Nouveau")."""
    a, b = set(_WORD.findall(plain(title))), set(_WORD.findall(plain(expected)))
    return bool(a and b) and len(a & b) * 2 >= min(len(a), len(b))


def _show(hwnd: int, how: int) -> None:
    """ShowWindowAsync (pywin32 has only the one that waits for a hung window)."""
    import ctypes

    ctypes.windll.user32.ShowWindowAsync(ctypes.c_void_p(hwnd), how)


def _quietly(call, *args):
    """Moving windows is a courtesy: one that closed or refused never costs the song."""
    try:
        return call(*args)
    except Exception:  # noqa: BLE001
        return 0


class Backend:
    """Windows' side, separate so the harness can swap it. `media()` and
    `command()` run on MusicControl's own thread."""

    async def media(self) -> list[Media]:
        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager as Manager,
            GlobalSystemMediaTransportControlsSessionPlaybackStatus as Status,
        )

        manager = await Manager.request_async()
        out = []
        try:
            current = manager.get_current_session()
            current = current.source_app_user_model_id if current is not None else None
        except Exception:  # noqa: BLE001 - none, or it closed meanwhile
            current = None
        for s in manager.get_sessions():
            title = artist = album = ""
            try:
                props = await s.try_get_media_properties_async()
                title, artist, album = props.title or "", props.artist or "", props.album_title or ""
            except Exception:  # noqa: BLE001 - an app that says nothing about its song
                pass
            try:
                info = s.get_playback_info()
                can = frozenset(op for op, on in (("next", info.controls.is_next_enabled),
                                                  ("previous", info.controls.is_previous_enabled)) if on)
                app = s.source_app_user_model_id or ""
                out.append(Media(app, title, artist, info.playback_status == Status.PLAYING, s, album, can,
                                 bool(app) and app == current))
            except Exception:  # noqa: BLE001 - the app closed meanwhile
                continue
        return out

    async def command(self, media: Media, op: str) -> bool:
        s = media.raw
        call = {"pause": s.try_pause_async, "resume": s.try_play_async, "next": s.try_skip_next_async,
                "previous": s.try_skip_previous_async}[op]
        return bool(await call())

    def windows(self) -> list[Window]:
        import psutil
        import win32gui
        import win32process

        exes = set(BROWSERS.values())
        own = self.ombri_pids()
        names: dict[int, str] = {}
        out: list[Window] = []

        def visit(hwnd, _) -> bool:
            title = win32gui.GetWindowText(hwnd)
            if title and (win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd)):
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                if pid not in names:
                    try:
                        names[pid] = psutil.Process(pid).name().lower()
                    except psutil.Error:
                        names[pid] = ""
                if names[pid] in exes:
                    out.append(Window(names[pid], title, pid in own or title == "Ombri video"))
            return True

        win32gui.EnumWindows(visit, None)
        # its windows are hidden while no video shows: the process alone counts
        if own and not any(w.ombri for w in out):
            out.append(Window("msedge.exe", "", True))
        return out

    def ombri_pids(self) -> set[int]:
        """Ombri's own Edges (the video player, the music window) and everything they started."""
        from client.video_player import music_dir, profile_dir

        return self._edge_pids(profile_dir(), music_dir())

    def music_pids(self) -> set[int]:
        """The music window's Edge alone: what its volume may touch."""
        from client.video_player import music_dir

        return self._edge_pids(music_dir())

    @staticmethod
    def is_music_pid(pid: int) -> bool:
        """One process of the music window's Edge (its sound comes from a process of its own)."""
        import psutil

        from client.video_player import music_dir

        mark = f"--user-data-dir={music_dir()}".lower()
        try:
            p = psutil.Process(pid)
            return p.name().lower() == "msedge.exe" and any(a.strip('"').lower() == mark for a in p.cmdline())
        except psutil.Error:
            return False

    @staticmethod
    def _edge_pids(*profiles: Path) -> set[int]:
        import psutil

        marks = {f"--user-data-dir={p}".lower() for p in profiles}
        out: set[int] = set()
        for p in psutil.process_iter(["name"]):
            if (p.info["name"] or "").lower() != "msedge.exe":
                continue
            try:
                if any(a.strip('"').lower() in marks for a in p.cmdline()):
                    out.add(p.pid)
                    out.update(c.pid for c in p.children(recursive=True))
            except psutil.Error:
                continue
        return out

    # -- Ombri's own music window (MusicWindow) ------------------------------------------
    def music_start(self, address: str) -> bool:
        """`address` in a new window behind everything, without the keyboard. False: no Edge."""
        from client import video_player as vp

        edge = vp.find_edge()
        if edge is None or not address.startswith(SONG_URL):
            return False
        profile = vp.music_dir()
        profile.mkdir(parents=True, exist_ok=True)
        before = set(self._music_hwnds())
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 4  # SW_SHOWNOACTIVATE
        lock = vp._FrontLock()
        if not lock.take():
            print("  (música: o Windows recusou travar o foco)", flush=True)
        try:
            subprocess.Popen([str(edge), f"--user-data-dir={profile}", *vp.MUSIC_FLAGS, f"--app={address}"],
                             startupinfo=startup, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=NO_WINDOW, env=vp._edge_env())
        except OSError:
            lock.free()
            return False

        def keep_behind() -> None:
            import win32con
            import win32gui

            flags = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE
            known: dict[int, bool] = {}
            end = time.monotonic() + WINDOW_BEHIND
            try:
                while time.monotonic() < end:
                    for hwnd in self._music_hwnds(known):
                        if hwnd not in before:
                            _quietly(win32gui.SetWindowPos, hwnd, win32con.HWND_BOTTOM, 0, 0, 0, 0, flags)
                    time.sleep(0.05)
            finally:
                lock.free()
        threading.Thread(target=keep_behind, name="music-window", daemon=True).start()
        return True

    @staticmethod
    def _music_hwnds(known: dict[int, bool] | None = None) -> list[int]:
        """Every titled window of the music profile's Edge, a sign-in one too. `known`: pid -> is it
        that Edge, kept between calls."""
        import psutil
        import win32gui
        import win32process

        from client.video_player import music_dir

        mark, known = f"--user-data-dir={music_dir()}".lower(), {} if known is None else known
        out: list[int] = []

        def visit(hwnd, _) -> bool:
            if not (win32gui.IsWindowVisible(hwnd) and win32gui.GetClassName(hwnd).startswith("Chrome_WidgetWin")
                    and win32gui.GetWindowText(hwnd)):
                return True
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            if pid not in known:
                try:
                    p = psutil.Process(pid)
                    known[pid] = p.name().lower() == "msedge.exe" and any(a.lower() == mark for a in p.cmdline())
                except psutil.Error:
                    known[pid] = False
            if known[pid]:
                out.append(hwnd)
            return True

        win32gui.EnumWindows(visit, None)
        return out

    def music_windows(self) -> dict[int, str]:
        """{window: title} of the music windows up now (minimized too), never the sign-in one: an ordinary window's title
        ends in Edge's name, an --app one's doesn't (both seen live, 2026-12-17)."""
        import win32gui

        titles = {h: plain(win32gui.GetWindowText(h)) for h in self._music_hwnds()}
        return {h: t for h, t in titles.items() if not t.endswith("microsoft edge")}

    def music_signing(self) -> bool:
        """Its profile has an ordinary window open: the sign-in one."""
        return len(self._music_hwnds()) > len(self.music_windows())

    def music_page_signs_in(self, known: dict[int, bool] | None = None) -> bool:
        """The music window's profile shows Google's sign-in, by its windows' titles alone: the ordinary
        window Ombri opens for it, or the music window itself on that page. Google names the page
        "YouTube" in every language (measured 2026-12-17); YouTube Music's own titles all end in its name."""
        import win32gui

        titles = [plain(win32gui.GetWindowText(h)) for h in self._music_hwnds(known)]
        return any(t.endswith("microsoft edge") or t == "youtube" or ("google" in t and "youtube music" not in t)
                   for t in titles)

    def music_close(self, hwnds) -> None:
        """The X of these windows, if they still are music windows."""
        import win32con
        import win32gui

        for hwnd in set(hwnds) & set(self.music_windows()):
            _quietly(win32gui.PostMessage, hwnd, win32con.WM_CLOSE, 0, 0)

    def music_quit(self) -> None:
        """An Edge that showed no window: ended, so it doesn't start playing later over the song that
        plays elsewhere. Left alone while the player has a window of it open (signing in)."""
        from client import video_player as vp

        if not self._music_hwnds():
            vp._close_leftover_edge(vp.music_dir())

    def spotify_installed(self) -> bool:
        """Some app on this PC answers `spotify:` links."""
        if os.name != "nt":
            return False
        import ctypes

        size = ctypes.c_ulong(260)
        buf = ctypes.create_unicode_buffer(size.value)
        is_protocol, friendly_app_name = 0x1000, 4
        hr = ctypes.windll.shlwapi.AssocQueryStringW(is_protocol, friendly_app_name, "spotify", None, buf,
                                                     ctypes.byref(size))
        return hr == 0 and bool(buf.value)

    def open(self, address: str) -> None:
        os.startfile(address)  # noqa: S606 - only ever one of SERVICES, playlists_store.target(), SONG_URL + an id

    def browser_path(self, exe: str) -> str | None:
        """Where `exe` (one of BROWSERS) is: Windows' App Paths, else the one running."""
        import winreg

        import psutil

        if exe not in BROWSERS.values():
            return None
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                path = winreg.QueryValue(root, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}").strip('"')
            except OSError:
                continue
            if os.path.basename(path).lower() == exe and os.path.isfile(path):
                return path
        for p in psutil.process_iter(["name"]):
            try:
                if (p.info["name"] or "").lower() == exe and os.path.isfile(path := p.exe()):
                    return path
            except (psutil.Error, OSError):
                continue
        return None

    def open_in(self, exe: str, address: str) -> bool:
        """`address` in that browser, as a new tab of the running one. False: use the default."""
        path = self.browser_path(exe)
        if path is None or not address.startswith("https://"):
            return False
        try:
            subprocess.Popen([path, address], close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
            return True
        except OSError:
            return False

    def fullscreen_game(self) -> int:
        """The window in front when it fills its screen and is no browser, else 0."""
        import psutil
        import win32api
        import win32gui
        import win32process

        hwnd = win32gui.GetForegroundWindow()
        try:
            if not hwnd or win32gui.GetClassName(hwnd) in ("Progman", "WorkerW"):
                return 0  # the desktop itself
            left, top, right, bottom = win32api.GetMonitorInfo(win32api.MonitorFromWindow(hwnd))["Monitor"]
            x0, y0, x1, y1 = win32gui.GetWindowRect(hwnd)
            if x0 > left or y0 > top or x1 < right or y1 < bottom:
                return 0
            name = psutil.Process(win32process.GetWindowThreadProcessId(hwnd)[1]).name().lower()
            return 0 if name in BROWSERS.values() else hwnd
        except Exception:  # noqa: BLE001 - it closed meanwhile
            return 0

    def show_tab(self, exe: str) -> int:
        """Brings that browser's YouTube Music window into sight WITHOUT giving it the
        keyboard: YouTube plays nothing in a page nobody can see, and a page opened behind
        a game (or any window) never started (live, 2026-12-16). 0: no such window."""
        import psutil
        import win32con
        import win32gui
        import win32process

        found: list[int] = []

        def visit(hwnd, _) -> bool:
            if not found and win32gui.IsWindowVisible(hwnd) \
                    and _SITE_TITLE["youtube_music"].search(plain(win32gui.GetWindowText(hwnd))):
                try:
                    if psutil.Process(win32process.GetWindowThreadProcessId(hwnd)[1]).name().lower() == exe:
                        found.append(hwnd)
                except psutil.Error:
                    pass
            return True

        win32gui.EnumWindows(visit, None)
        if not found:
            return 0
        if win32gui.IsIconic(found[0]):
            _show(found[0], win32con.SW_SHOWNOACTIVATE)
        win32gui.SetWindowPos(found[0], win32con.HWND_TOPMOST, 0, 0, 0, 0,
                              win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE)
        return found[0]

    def unshow_tab(self, hwnd: int, game: int) -> None:
        """Ends `show_tab`: no longer kept on top, and right under the game's window when
        there is one. The song goes on there."""
        import win32con
        import win32gui

        flags = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE
        for after in (win32con.HWND_NOTOPMOST, game):
            if after and win32gui.IsWindow(hwnd) and (after < 0 or win32gui.IsWindow(after)):
                win32gui.SetWindowPos(hwnd, after, 0, 0, 0, 0, flags)

    def back_to(self, hwnd: int) -> bool:
        """The game in front again, after the browser came over it. Windows may refuse
        a program that isn't in front; then the browser's window is minimized instead,
        which hands the screen back, and its music goes on."""
        import psutil
        import win32con
        import win32gui
        import win32process

        front = win32gui.GetForegroundWindow()
        if front == hwnd or not win32gui.IsWindow(hwnd):
            return front == hwnd
        try:
            if win32gui.IsIconic(hwnd):
                _show(hwnd, win32con.SW_RESTORE)
            win32gui.SetForegroundWindow(hwnd)
        except Exception:  # noqa: BLE001 - refused
            pass
        time.sleep(0.15)
        front = win32gui.GetForegroundWindow()
        if front and front != hwnd:
            try:
                if psutil.Process(win32process.GetWindowThreadProcessId(front)[1]).name().lower() in BROWSERS.values():
                    _show(front, win32con.SW_SHOWMINNOACTIVE)
                    time.sleep(0.3)
            except Exception:  # noqa: BLE001 - the player moved on: leave it
                pass
        return win32gui.GetForegroundWindow() == hwnd


class PanePlayer:
    """The song in Ombri's own in-game player (client/gui/game_pane.py), from main.py's side:
    what the pane last said of itself, the song to play, the commands on it."""

    def __init__(self, state, play, command) -> None:
        """`state()` -> the pane's last state; `play(n, video, title)` and `command(op)` send to the UI."""
        self._state, self._play, self._command = state, play, command
        self._lock = threading.Lock()
        self._n = 0
        self._answer: Future | None = None

    def available(self) -> bool:
        s = self._state()
        return s.get("videos") is True and s.get("songs") is True

    def song(self) -> dict | None:
        """{"title", "playing"}: a song up in the pane (or folded with it), else None."""
        s = self._state()
        if s.get("song") is not True or not (s.get("open") or s.get("folded")):
            return None
        return {"title": str(s.get("title") or ""), "playing": s.get("playing") is True}

    def play(self, video: str, title: str) -> str:
        """Plays it there: "ok", "loading", "refused", "signin" or "failed"."""
        with self._lock:
            self._n += 1
            n, answer = self._n, Future()
            self._answer = answer
        self._play(n, video, title)
        try:
            return answer.result(PANE_SONG_TIMEOUT)
        except Exception:  # noqa: BLE001 - the UI never answered
            return "failed"

    def command(self, op: str) -> None:
        self._command(op)

    def result(self, raw) -> None:
        """The UI's "song_result:<json>"."""
        with self._lock:
            if isinstance(raw, dict) and raw.get("n") == self._n and self._answer is not None and not self._answer.done():
                status = raw.get("status")
                self._answer.set_result(status if status in PANE_STATUSES else "failed")


class MusicWindow:
    """The song on YouTube Music's own website, in an ordinary Edge window behind the game. One window at
    a time, never two songs. The window belongs to the player: closed by hand, the music just ends;
    Ombri closed and opened again finds it by its id."""

    def __init__(self, backend: Backend) -> None:
        self.backend = backend
        self.app_id = ""       # as Windows lists it, once seen
        self.listed = False    # it was in Windows' list at the last look
        self._one = asyncio.Lock()  # two quick "play X": one after the other
        self._asked = ""       # the last song asked for...
        self._since = 0.0      # ...when...
        self._explained = False  # ...and whether a title that isn't it has a reason: it was heard, or skipped
        self._named = ""       # the last title that was surely a song's

    async def _media(self) -> list[Media]:
        try:
            media = await self.backend.media()
        except OSError:  # Windows' list fails now and then while windows open and close (live, 2026-12-17)
            await asyncio.sleep(0.2)
            media = await self.backend.media()
        return [m for m in media if is_window(m)]

    async def _silent(self, seconds: float = 1.0) -> bool:
        end = time.monotonic() + seconds
        while any(m.playing for m in await self._media()):
            if time.monotonic() > end:
                return False
            await asyncio.sleep(0.1)
        return True

    async def play(self, video: str, expected: str) -> dict | None:
        """Plays it in a new window, then closes the one before (already paused). None: no window came up."""
        async with self._one:
            return await self._play(video, expected)

    async def _play(self, video: str, expected: str) -> dict | None:
        end = time.monotonic() + SONG_STARTS
        old = await asyncio.to_thread(self.backend.music_windows)
        before = await self._media()
        for m in before:  # whatever Windows says: "playing" comes 0.1 s late after a resume, and a window
            await self.backend.command(m, "pause")  # closed while it plays asks "Leave app?", in front
        if before:
            await asyncio.sleep(0.3)
        if not await self._silent():  # it didn't pause: it goes now, or both would be heard
            await asyncio.to_thread(self.backend.music_close, old)
            await self._silent()
        if not await asyncio.to_thread(self.backend.music_start, SONG_URL + video):
            return None
        self._asked, self._since, self._explained = expected, time.monotonic(), False
        up = pressed = False
        result = {"status": "opened"}
        try:
            while (now := time.monotonic()) < end:
                await asyncio.sleep(0.25)
                waited = now - self._since
                if not up:
                    up = bool(set(await asyncio.to_thread(self.backend.music_windows)) - set(old))
                    if not up and waited > WINDOW_UP:
                        await asyncio.to_thread(self.backend.music_close, old)
                        await asyncio.to_thread(self.backend.music_quit)
                        return None
                    if not up:
                        continue
                found = await self._media()
                both = [m for m in found if m.playing]
                if len(both) > 1:  # the old song came back: never two at once
                    back = next((m for m in both if m.title in [b.title for b in before]), None)
                    if back is not None:
                        await self.backend.command(back, "pause")
                        continue
                if playing := next((m for m in found if m.playing), None):
                    self.app_id = playing.app_id
                    # the title Windows gives now may be an ad's: the song asked for is what is said
                    result = {"status": "ok", "title": expected, "artist": "", "playing": True}
                    break
                if waited > WINDOW_STILL - 1 and old:  # so the press below can't start the old song
                    await asyncio.to_thread(self.backend.music_close, old)
                    old = {}
                elif waited > WINDOW_STILL and found and not pressed:
                    pressed, self.app_id = True, found[0].app_id
                    await self.backend.command(found[0], "resume")
        finally:
            if up and old:
                self.backend.music_close(old)
        if result["status"] == "ok" and self._first():
            result["behind"] = True
        return result

    @staticmethod
    def _first() -> bool:
        """The first song ever in this window: the player hears where it is, once."""
        from client.video_player import music_dir

        told = music_dir().with_name("music_window_told")
        try:
            if told.exists():
                return False
            told.touch()
        except OSError:
            return False
        return True

    def look(self, media: list[Media]) -> None:
        ours = [m for m in media if is_window(m)]
        self.listed = bool(ours)
        if any(self._is_asked(m) for m in ours):
            self._explained = True

    def _is_asked(self, m: Media) -> bool:
        """By the names alone: "(Official Video)" is in an ad's title too."""
        return same_song(*(re.sub(r"[(\[][^)\]]*[)\]]", " ", t) for t in (m.title, self._asked)))

    def skipped(self) -> None:
        self._explained = True

    def now(self, m: Media) -> dict:
        """What's playing there, never an ad's title as the song's. A song has an album, or its name is in the
        window's title while it plays; an ad has neither (live, 2026-12-17)."""
        title = plain(m.title)
        sure = bool(title) and (bool(m.album.strip()) or title == self._named or self._is_asked(m)
                                or any(t.startswith(title) and _YTM_TITLE.search(t[len(title):])
                                       for t in self.backend.music_windows().values()))
        if sure:
            self._named, self._explained = title, True
        elif self._asked and not self._explained and time.monotonic() - self._since < WINDOW_ADS:
            return {"status": "starting" if m.playing else "ok", "title": self._asked, "artist": "", "playing": m.playing}
        return {"status": "ok", "title": m.title if sure else "", "artist": m.artist if sure else "", "playing": m.playing}


class MusicControl:
    def __init__(self, backend: Backend | None = None, volume=None, playlists_path: Path | None = None,
                 pane: PanePlayer | None = None, window: bool = False, spotify=lambda: True) -> None:
        """`volume(step, sound) -> bool`: moves the music app's own volume (GameDucker.music_volume);
        `sound` is the (exe, pids to leave alone) the action already found. `window`: songs play in
        YouTube Music's window behind the game, and in `pane` only when that fails. `spotify()`: False
        while the player has it disconnected (config.load_spotify_connected)."""
        self.backend = backend or Backend()
        self.window = MusicWindow(self.backend) if window else None
        self.volume = volume
        self.pane = pane
        self._playlists_path = playlists_path
        self.spotify = spotify
        self._left_spotify = False  # the last look passed over Spotify, because it is disconnected
        self._last_app = ""
        self._active = False
        self._seen: tuple[float, Media] | None = None  # the last sure music found, and when: for the ducker
        self._sure = False  # what the last look found is surely music
        self._home: dict[str, str] = {}  # site -> the browser it was seen in, this run
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()

    # -- Windows' list wants its own thread (COM) ----------------------------------
    def _submit(self, coro) -> Future:
        with self._lock:
            if self._loop is None:
                self._loop = asyncio.new_event_loop()
                threading.Thread(target=self._loop.run_forever, name="music", daemon=True).start()
            return asyncio.run_coroutine_threadsafe(coro, self._loop)

    def _call(self, coro, timeout: float):
        future = self._submit(coro)
        try:
            return future.result(timeout)
        except BaseException:
            future.cancel()
            raise

    async def _look(self, media: list[Media] | None = None) -> tuple[list[Media], list[Window]]:
        """Windows' list, and the browsers' windows when one of them is in it."""
        media = await self.backend.media() if media is None else media
        # looking at every window is the slow part, and only a browser's tab needs it
        browser = any(exe_of(m.app_id) in BROWSERS.values() and not is_window(m) for m in media)
        windows = await asyncio.to_thread(self.backend.windows) if browser else []
        for site in _SITE_TITLE:
            sure, exe = home_browser(site, media, windows)
            if sure > 1:
                self._home[site] = exe
        return media, windows

    async def _find(self, op: str = "", named: bool = False, heard: bool = False) -> Media | None:
        """`named`: the words said music (`choose`); else sure music only (`pick`). `heard`: for the
        ducker, which lowers a disconnected Spotify too."""
        media = await self.backend.media()
        if self.window is not None:
            self.window.look(media)
        if not media:
            self._seen, self._sure, self._left_spotify = None, False, False  # the music closed: nothing recent
            return None
        if self.window is not None:
            ours = next((m for m in media if is_window(m) and m.playing), None)
            if ours is not None and not named and self._last_app in ("", ours.app_id):
                self._seen, self._sure = (time.monotonic(), ours), True  # no need of the slow look at the browsers' windows
                return ours
        media, windows = await self._look(media)
        everything = media
        if not heard:
            media = self._allowed(media, windows)
        found = choose(media, windows, self._last_app, op) if named else pick(media, windows, self._last_app)
        # the ducker only ever takes sure music from here
        self._sure = found is not None and is_music(found, windows)
        sure = found if self._sure else None if media is everything else pick(everything, windows, self._last_app)
        self._seen = (time.monotonic(), sure) if sure is not None else None
        return found

    def _allowed(self, media: list[Media], windows: list[Window]) -> list[Media]:
        if self.spotify():
            return media
        why = [left_alone(m, windows) for m in media]
        self._left_spotify = "spotify" in why
        return [m for m, reason in zip(media, why) if not reason]

    async def _whose(self, op: str, named: bool) -> tuple[dict | None, Media | None]:
        """(Ombri's own song, the music app) the command goes to; both only to pause both."""
        own = self.pane.song() if self.pane is not None else None
        target = await self._find(op, named)
        if own is None:
            return None, target
        heard = target is not None and target.playing
        if op == "pause":
            if own["playing"]:
                return own, target if heard and self._sure else None
            return (None, target) if heard else (own, None)
        if op != "resume" and own["playing"]:
            return own, None
        if heard or (target is not None and self._last_app not in (OWN, "")):
            return None, target
        return own, None

    async def _find_and(self, op: str, named: bool = False) -> str:
        own, target = await self._whose(op, named)
        if own is not None:
            self._last_app = OWN
            if op in ("next", "previous"):
                return "unsupported"  # one song alone
            if op == "pause" and target is not None:
                await self.backend.command(target, op)
            if op == "pause" and not own["playing"]:
                return "idle"
            self.pane.command("pause" if op == "pause" else "play")
            return "ok"
        if target is None:
            return "none"
        self._last_app = target.app_id
        if op in ("next", "previous") and target.can is not None and op not in target.can:
            return "unsupported"  # one video alone: nothing comes after it
        done = await self.backend.command(target, op)
        if not done:
            return "failed"
        if op in ("next", "previous") and self.window is not None and is_window(target):
            self.window.skipped()
        return "idle" if op == "pause" and not target.playing else "ok"

    # -- "toca <a song>" ---------------------------------------------------------------
    async def _open_site(self, site: str, address: str) -> str:
        """A music site's page, in the browser the player uses it in (they are signed in
        there), else in Windows' default. That browser's exe, "" for the default."""
        exe = ""
        try:
            media, windows = await asyncio.wait_for(self._look(), LOOK_TIMEOUT)
            sure, exe = home_browser(site, media, windows)
            if sure < 2:
                exe = self._home.get(site) or exe
        except Exception:  # noqa: BLE001 - slow or missing: the default browser
            exe = self._home.get(site, "")
        if exe and await asyncio.to_thread(self.backend.open_in, exe, address):
            return exe
        await asyncio.to_thread(self.backend.open, address)
        return ""

    async def _play_song(self, video: str, expected: str, alts=()) -> dict:
        """Results first (owner, 2026-12-18): the music window; nothing started there -> the in-game player; refused
        there -> the song's other uploads. The gamer hears only what plays, or one line that nothing did."""
        started = time.monotonic()
        media, windows = await self._look()
        before = {(m.app_id, plain(m.title)) for m in media}
        heard = [m for m in self._allowed(media, windows) if m.playing and rank(m, windows)]
        for m in heard:  # two songs never play together
            await self.backend.command(m, "pause")
        if self.window is not None:
            own = self.pane.song() if self.pane is not None else None
            if own is not None and own["playing"]:
                self.pane.command("pause")
            result = await self.window.play(video, expected)
            if result is not None and (result["status"] == "ok" or self.pane is None or not self.pane.available()):
                self._last_app = self.window.app_id or self._last_app
                return result
            if result is not None:  # up, and no song started in it: it goes, or two could play
                await asyncio.to_thread(_quietly, self.backend.music_close, await asyncio.to_thread(self.backend.music_windows))
        if self.pane is not None and self.pane.available():
            # in the in-game pane: nothing of the player's comes over the game. Refused there, it is said,
            # with the link in the pane; a browser would pause the game to show the same thing
            status = "failed"
            for vid, title in ((video, expected), *alts):
                if time.monotonic() - started > SONG_TIMEOUT - 2.0:
                    break
                status = await asyncio.to_thread(self.pane.play, vid, title)
                if status in ("ok", "loading"):
                    self._last_app = OWN
                    return {"status": status, "title": title, "artist": "", "playing": True}
                if status == "signin":
                    break  # YouTube's wall is this profile's: another upload meets it too
            for m in heard:
                await self.backend.command(m, "resume")
            return {"status": status}
        if heard:
            await asyncio.sleep(0.3)
        game = await asyncio.to_thread(_quietly, self.backend.fullscreen_game)
        try:
            exe = await self._open_site("youtube_music", SONG_URL + video)
        except Exception:
            for m in heard:
                await self.backend.command(m, "resume")
            raise
        shown: list[int] = []
        try:
            return await self._started(before, expected, exe, shown)
        finally:
            if shown:
                await asyncio.to_thread(_quietly, self.backend.unshow_tab, shown[0], game)
            if game:
                await asyncio.to_thread(_quietly, self.backend.back_to, game)

    async def _started(self, before: set, expected: str, exe: str, shown: list[int]) -> dict:
        """Waits until Windows says the song plays. A browser that blocked it from
        starting by itself gets one press on play."""
        opened = time.monotonic()
        pressed = False
        while (waited := time.monotonic() - opened) < SONG_STARTS:
            await asyncio.sleep(0.25)
            if waited > SONG_HIDDEN and not shown:
                for browser in [exe] if exe else sorted(set(BROWSERS.values())):
                    if hwnd := await asyncio.to_thread(_quietly, self.backend.show_tab, browser):
                        shown.append(hwnd)
                        break
            for m in await self.backend.media():
                if exe_of(m.app_id) not in BROWSERS.values() or OMBRI_PROFILE.match(m.app_id.lower()) \
                        or is_window(m) or not m.title.strip():
                    continue
                new = (m.app_id, plain(m.title)) not in before
                ours = same_song(m.title, expected)
                if m.playing and (ours or (new and waited > SONG_OTHER_NAME)):
                    self._last_app = m.app_id
                    return {"status": "ok", "title": m.title, "artist": m.artist, "playing": True}
                # after the page had its chance to start in sight: what answers may be an old tab of the same song
                if ours and new and not pressed and waited > SONG_HIDDEN + 1.5:
                    pressed = True
                    self._last_app = m.app_id
                    await self.backend.command(m, "resume")
        return {"status": "opened"}

    # -- quick looks -----------------------------------------------------------------
    def current(self, timeout: float = QUICK_TIMEOUT, heard: bool = False) -> Media | None:
        """The music session a command would go to now (`heard`: see `_find`). None on any trouble."""
        try:
            return self._call(self._find(heard=heard), timeout)
        except Exception:  # noqa: BLE001 - slow or missing: no music known
            return None

    def turn_field(self) -> dict:
        """`turn_start.music`: only whether there is music, never what."""
        self._active = self.current(TURN_TIMEOUT) is not None or self._own_song() \
            or (self.window is not None and self.window.listed)  # (the browsers' windows may outlast the wait)
        return {"active": self._active}

    def _own_song(self) -> bool:
        return self.pane is not None and self.pane.song() is not None

    def glance(self) -> dict:
        """The same as last seen, at once, and a fresh look meanwhile: for the
        moment the mic opens, where nothing may wait."""
        async def look() -> None:
            self._active = await self._find() is not None or self._own_song()
        self._submit(look())
        return {"active": self._active}

    # -- an action from the server -----------------------------------------------------
    def run(self, op, arg="", named=False, title="", alts=None) -> dict:
        """Does one action; the `music_result` to send back. Never raises. `named`: the
        player's words said music; `title`: the video's, for a song; `alts`: other uploads of it."""
        try:
            return self._run(op if isinstance(op, str) else "", arg if isinstance(arg, str) else "",
                             named is True, title if isinstance(title, str) else "", alts)
        except Exception as exc:  # noqa: BLE001 - the player hears "não consegui"
            print(f"  (música: {type(exc).__name__})", flush=True)
            return {"status": "failed"}

    def _run(self, op: str, arg: str, named: bool = False, title: str = "", alts=None) -> dict:
        if op not in OPS:
            return {"status": "failed"}
        if op == "open":
            return self._open(arg)
        if op == "playlist":
            return self._playlist(arg)
        if op == "song":
            return self._song(arg, title, alts)
        if op == "spotify_search":
            return self._spotify_search(arg)
        if op == "now":
            own, target = self._call(self._whose(op, named), ACTION_TIMEOUT)
            if own is not None:
                return {"status": "ok", "title": own["title"], "artist": "", "playing": own["playing"]}
            if target is not None and self.window is not None and is_window(target):
                return self.window.now(target)
            return self._none() if target is None else {"status": "ok", "title": target.title, "artist": target.artist,
                                                        "playing": target.playing}
        if op in ("volume_down", "volume_up"):
            own, target = self._call(self._whose(op, named), ACTION_TIMEOUT)
            if own is not None:
                self.pane.command(op)
                return {"status": "ok"}
            sound = self._sound_of(target) if target is not None else None
            if sound is None:
                return self._none()
            # what was just found goes along: a second look (a browser's windows, Ombri's Edge)
            # could outlast the ducker's short wait and move nothing (PR #48 review)
            done = self.volume is not None and self.volume(VOLUME_STEP if op == "volume_up" else -VOLUME_STEP, sound)
            return {"status": "ok" if done else "failed"}
        status = self._call(self._find_and(op, named), ACTION_TIMEOUT)
        return self._none() if status == "none" else {"status": status}

    def _song(self, video: str, title: str, alts=None) -> dict:
        """Only ids ever come from the server; the addresses are built here."""
        from client.video_player import VIDEO_ID

        if not VIDEO_ID.fullmatch(video):
            return {"status": "failed"}
        more = [(str(a.get("id") or ""), str(a.get("title") or "")[:200]) for a in (alts if isinstance(alts, list) else [])
                if isinstance(a, dict) and VIDEO_ID.fullmatch(str(a.get("id") or ""))][:MAX_ALTS]
        return self._call(self._play_song(video, title, more), SONG_TIMEOUT + LOOK_TIMEOUT)

    def _spotify_search(self, words: str) -> dict:
        """Spotify plays nothing for a program without the player's login: its search, opened."""
        words = " ".join(words.split())[:SEARCH_CHARS]
        if not words:
            return {"status": "failed"}
        if not self.spotify():
            return {"status": "disconnected"}
        try:
            if not self.backend.spotify_installed():
                raise OSError
            self.backend.open("spotify:search:" + quote(words, safe=""))
        except OSError:  # no app, or a stale `spotify:` handler
            self._call(self._open_site("spotify", "https://open.spotify.com/search/" + quote(words, safe="")),
                       ACTION_TIMEOUT)
        return {"status": "ok"}

    def _none(self) -> dict:
        if not self.spotify():  # never offered; said only when Spotify is what is open
            return {"status": "disconnected"} if self._left_spotify else {"status": "none", "spotify": False}
        return {"status": "none", "spotify": self.backend.spotify_installed()}

    def _open(self, service: str) -> dict:
        if service not in SERVICES:
            return {"status": "failed"}
        if service != "youtube_music" and not self.spotify():
            return {"status": "disconnected"}
        if service == "spotify" and not self.backend.spotify_installed():
            return {"status": "not_installed"}
        if service != "spotify":
            site = "youtube_music" if service == "youtube_music" else "spotify"
            self._call(self._open_site(site, SERVICES[service]), ACTION_TIMEOUT)
            return {"status": "ok"}
        try:
            self.backend.open(SERVICES[service])
        except OSError:
            # a `spotify:` handler left behind by an uninstall: Windows names the app but can't
            # start it, so the player is offered the website instead of hearing "failed"
            return {"status": "not_installed"}
        return {"status": "ok"}

    def _playlist(self, spoken: str) -> dict:
        items = playlists_store.load(self._playlists_path)
        if not items:
            return {"status": "no_playlists"}
        item = playlists_store.find(spoken, items)
        if item is None:
            return {"status": "no_match", "names": [i["name"] for i in items[:NAMES_SENT]]}
        if item["service"] == "spotify" and not self.spotify():
            return {"status": "disconnected"}
        # no Spotify app: the playlist's own page
        if item["service"] == "spotify" and self.backend.spotify_installed():
            try:
                self.backend.open(playlists_store.target(item, True))
                return {"status": "ok"}
            except OSError:
                pass  # a stale `spotify:` handler: its web page
        self._call(self._open_site(item["service"], playlists_store.target(item, False)), ACTION_TIMEOUT)
        return {"status": "ok"}

    # -- for client/ducking.py ----------------------------------------------------------
    def sound(self) -> tuple[str, set[int]] | None:
        """(the music's exe, processes to leave alone) for Windows' volume
        sessions, or None with no music. The second part is Ombri's own Edges, or for Ombri's
        music window every process but that Edge's: Windows lists one volume per running Edge,
        its sound process's, all under "msedge.exe" (measured 2026-12-17).
        In a browser that is the whole browser: Windows has one volume for it."""
        target = self.current(heard=True)
        if target is None and self._seen is not None and time.monotonic() - self._seen[0] < SEEN_FOR:
            target = self._seen[1]  # the look ran out of time: what the question just found
        return self._sound_of(target) if target is not None else None

    def _sound_of(self, target: Media) -> tuple[str, set[int]] | None:
        exe = exe_of(target.app_id)
        if exe is None:
            return None
        if is_window(target):
            return exe, AllBut(frozenset(self.backend.music_pids()))
        return exe, (self.backend.ombri_pids() if exe == "msedge.exe" else set())


def result_message(turn_id: str, body: dict, control: "MusicControl | None") -> dict:
    """The answer to a `music` message: the action done, its number kept."""
    started = time.monotonic()
    result = control.run(body.get("op"), body.get("arg"), body.get("named"), body.get("title"), body.get("alts")) \
        if control is not None else {"status": "failed"}
    if body.get("pane") is not True:  # a server from before 0.2.0's answers: the words it has
        if result["status"] == "starting":  # the title is the song asked for, not what is heard yet
            result.update(status="ok", title="")
        result["status"] = {"loading": "ok", "refused": "failed", "signin": "failed"}.get(result["status"], result["status"])
    if result["status"] == "disconnected" and body.get("spotify_off") is not True:  # ...and from before 2026-12-17
        result["status"] = "failed" if body.get("op") in ("open", "playlist", "spotify_search") else "none"
    print(f"  [música] {result.get('status')} · {time.monotonic() - started:.2f}s", flush=True)
    return {"type": "music_result", "turn_id": turn_id, "n": body.get("n"), "result": result}
