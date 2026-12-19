"""client/video_player.py - YouTube videos inside the in-game pane, with no
web engine in the client (owner 2026-12-03; plan:
docs/plans/2026-12-03_video_mods_skins.md section 1).

The client ships `pyside6-essentials` on purpose (the full PySide6 with its
web engine is ~450 MB more on every tester's update). Instead:

- **One tiny page, served by this module on 127.0.0.1** (`PageServer`,
  random port, one path, nothing else answered). It holds YouTube's official
  IFrame player - the player and its ads come from YouTube as YouTube
  serves them; nothing of ours covers it. Because the page is local, our
  server is never told which video plays.
- **Shown in an Edge app window with its own profile**
  (%LOCALAPPDATA%\\Parca\\player - never the player's own Edge profile, its
  sign-ins or history). Edge is part of Windows 10/11. Edge is NEVER started
  with a remote-debugging port: with one open (nothing even connected to it)
  YouTube stopped every video at ~0:45-1:00 with error 5 (owner's tests
  2026-12-04/05; same video, same PC, 3 of 3 runs with the port, 0 of 3
  without; Chrome the same). The page talks to this module through the same
  local server instead (`PageServer`): it posts its state a few times a
  second and long-polls for commands (play, pause, seek, load), both under
  a random key only the page's URL carries. Edge pauses media in windows it
  thinks are hidden, so the throttling switches are off (found 2026-12-03:
  without them the video sat buffering at 0 s).
- **Edge's window never comes on screen**: it stays at OFFSCREEN, with no
  caption, no taskbar entry (WS_EX_TOOLWINDOW), never activated
  (WS_EX_NOACTIVATE) - the game keeps the focus. Windows draws its page into
  the pane's own window through a DWM thumbnail, on the pane's video area
  only: Edge's title bar is left out, the pane's buttons stay uncovered
  (owner's test 2026-12-04: the window over the pane covered them with a dark
  band, a clip region could not hide it), and moving the pane moves nothing
  of Edge's (each move made the video flicker). Edge is resized only when the
  video's size changes. Clicks and mouse moves on the video are posted to
  Edge's page window as Windows mouse messages: YouTube's own controls and
  "Skip ad".
- **Edge never takes the game's focus** (owner's test 2026-12-04: Minecraft
  went to its pause menu, the screen flickered). Edge activates its new
  window by itself; while it starts, `LockSetForegroundWindow` blocks that
  (probe: 2-3 foreground changes a start without it, 0 with it). If one
  slips through anyway, the window is hidden and the focus handed back, and
  it stays hidden until the start is over - showing it again at once made
  Edge take the focus again, 78 times in a row.
- **A video opened while Ombri is busy waits** (cued, not playing) until Ombri
  has finished speaking, so the two voices never mix.
- **Light on the PC** (owner's test 2026-12-04: the PC lagged as the video
  loaded). Edge's start is the heavy part (measured on a 12-core PC: a burst
  of ~22-25 % of the whole CPU, 16 processes, ~560 MB private memory; playing
  after that ~2 %). So: Edge's background services are off (its built-in
  extensions must stay on: see EDGE_FLAGS); every Edge process runs at
  below-normal priority (normal while a video plays) in a
  job object (the game always comes first, and Edge dies with Ombri - an
  orphan Edge holding the profile made the next start fail); and `warm()`
  starts Edge hidden while Ombri itself starts, so the start's burst and its
  focus grab happen before the game, never during it. A leftover Edge from
  an older Ombri on the same profile is closed before a start.
- Windows refuses that lock to Ombri in mid-game; a tiny new process of ours may take it
  (`_FrontLock`, 2026-12-16: 6 of 6 starts behind a game took its focus before, 0 of 4 with it).
- **The page's address says `localhost`, never 127.0.0.1**: the music labels refuse their songs
  (error 150) to a page whose address is a number. Same PC, same minutes, signed in, 2026-12-16:
  0 of 8 songs from 127.0.0.1, 7 of 7 from localhost.
- **YouTube may want the player signed in** ("confirm you're not a bot"): error 150 as well.
  `refusal()` tells the two apart; `sign_in()` opens the same profile as an ordinary Edge window for
  the player to sign in, and starts the hidden one again when they close it. Ombri never reads that
  profile: all it knows is whether videos have played since (`youtube_state()`).
- No Edge on the PC: `available()` is False and the pane offers the link
  in the browser instead (honest degradation).

All of it runs on one worker thread (`VideoPlayer`): the Qt side only
queues commands (`open`, `play`, `pause`, `seek`, `place`, `hide`,
`close`) and reads `snapshot()`. Nothing is written to disk but Edge's own
profile folder.
"""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from client.proc import NO_WINDOW

# THE SWITCH (owner 2026-12-06): 0.1.30 ships WITHOUT the in-game video player. Off = a YouTube
# result is a chat card that opens in the browser (as in 0.1.29): no "No painel" button, no Edge
# started with Ombri or ever, the pane ignores video messages, and the pane state tells the server
# `videos: false` (server/visual_pane.py), so Ombri never says it plays a video in the pane.
# Checked by eval/video_switch_harness.py. Turn back on only after the owner's live player pass.
VIDEO_IN_PANE = True  # on for 0.1.31 (2026-12-09: 5 full plays live, see pending.md)

VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
PAGE_PATH = "/ombri-player.html"
WINDOW_TITLE = "Ombri video"
POLL_S = 0.5            # how often the worker reads the player's state while a video is up
START_POLL_S = 0.1      # ...and while it loads
START_TIMEOUT_S = 12.0  # Edge up and the page's player ready
CMD_WAIT_S = 8.0       # the page's long poll for commands: held this long when there is none
STATE_MAX = 2048        # bytes: the page's state post (a few numbers)
PAGE_ANSWER_S = 5.0     # a page just loaded answers within this (it posts at once)
PAGE_SILENT_S = 8.0     # a page that posted nothing for this long is gone (it posts every 0.4 s)
FOCUS_GUARD_S = 4.0     # after Edge starts: how long the focus stays locked and watched
LOCK_TIMEOUT_S = 3.0    # the tiny process that locks the focus (~0.1 s on a quiet PC)
# where Edge's first window opens: it un-minimizes itself ~0.3 s in and showed at (0, 0), the
# top-left of the screen (owner's test 2026-12-04); far off every monitor it is never seen (the pane
# shows its page through a DWM thumbnail)
OFFSCREEN = -10000
STALL_LOG_S = 2.0       # a buffering stall at least this long is logged (diagnosis: the network, or us)
NORMAL_PRIORITY, BELOW_NORMAL_PRIORITY = 0x20, 0x4000
# a video that already played and then fails (YouTube error 5 at 0:41 while the owner was away from the
# PC, 2026-12-04; the same video played on fine when reloaded) is reloaded where it was, this many times
RECOVER_DELAYS_S = (0.0, 5.0, 15.0)  # one reload per entry: at once (a blip), then later (the network)
RECOVER_MAX = len(RECOVER_DELAYS_S)
ECO_AFTER_S = 5.0  # a video playing smoothly this long: Edge goes into efficiency mode (_eco)
RECOVER_RESET_S = 60.0  # played this long after a reload: the next failure starts the count again
SEEK_MAX_S = 3600
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be",
                 "www.youtube-nocookie.com", "youtube-nocookie.com"}
# YouTube's IFrame API player states, and the two errors that mean "the owner does not allow
# this video outside YouTube" (101 and 150 are the same thing).
STATES = {-1: "unstarted", 0: "ended", 1: "playing", 2: "paused", 3: "buffering", 5: "cued"}
EMBED_BLOCKED = (101, 150, 153)
OEMBED = "https://www.youtube.com/oembed?format=json&url=https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3D"
REASON_WAIT_S = 2.5     # asking YouTube why it refused: never longer (a slow DNS lookup is not the player's problem)
# next to the profile, nothing else in it: "youtube", whether videos play ("plays" | "wall"), and "signin",
# whether a sign-in page was ever opened since the last Disconnect. Never whether someone did sign in.
STATE_NAME = "player_state.json"
# YouTube's own sign-in address (its "Sign in" button goes here), so the account reaches YouTube too
SIGN_IN_URL = ("https://accounts.google.com/ServiceLogin?service=youtube&continue="
               + urllib.parse.quote("https://www.youtube.com/signin?action_handle_signin=true&app=desktop&next=%2F", safe=""))
COOKIES_SAVED_S = 35.0  # Edge writes its cookies to disk every 30 s, and when it quits by itself
EDGE_FLAGS = (
    "--no-first-run", "--no-default-browser-check", "--disable-sync",
    # Edge's background services. Edge's extensions stay on (--disable-extensions and
    # --disable-component-extensions-with-background-pages are not used): with the old debugging port
    # open, turning them off made YouTube stop videos at 0:44/1:00 every run (2026-12-04); the port was
    # the real trigger (2026-12-05), but a browser that looks less ordinary is not worth a few idle
    # processes. The profile is Ombri's own: nothing is installed in it.
    "--disable-component-update",
    "--disable-background-networking", "--disable-default-apps", "--no-pings", "--disable-breakpad",
    "--disable-features=Translate,msEdgeSidebarV2,msUndersideButton,msHubApps,"
    # HardwareMediaKeyHandling off: Windows never lists Ombri's video as something playing, so
    # "pausa a música" and the keyboard's media keys can't reach it (client/music.py, 2026-12-11)
    "msEntityExtraction,SpareRendererForSitePerProcess,CalculateNativeWinOcclusion,HardwareMediaKeyHandling",
    "--autoplay-policy=no-user-gesture-required",
    # the video never goes to a hardware overlay plane: on some graphics cards a captured window
    # (our DWM thumbnail) then shows a black box where the video is (WebView2/OBS reports, 2026-12-04)
    "--disable-direct-composition-video-overlays",
    "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
    "--disable-background-timer-throttling",
)
# "Play X": YouTube Music's website in an ordinary window behind the game (client/music.py MusicWindow).
# Its media keys stay ON: that is how Windows lists it and "pausa a música" reaches it. Windows' "is it
# covered" check off is what lets a page nobody sees start playing (eval/music_behind_probe.py). The
# sign-in window uses the same ones: an Edge already running keeps the switches it was started with.
MUSIC_FLAGS = (
    "--no-first-run", "--no-default-browser-check", "--disable-sync",
    "--autoplay-policy=no-user-gesture-required",
    "--disable-features=msImplicitSignin,msEdgeImplicitSignin,msSeamlessSignIn,CalculateNativeWinOcclusion,Translate",
    "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
    "--disable-background-timer-throttling", "--window-position=120,120", "--window-size=900,640",
)


def _job_for_edge():
    """A Windows job: every Edge process at below-normal priority, all closed
    when Ombri's process ends (its handle closes). None when unavailable."""
    try:
        import win32job

        job = win32job.CreateJobObject(None, "")
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= (win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                                                        | win32job.JOB_OBJECT_LIMIT_PRIORITY_CLASS)
        info["BasicLimitInformation"]["PriorityClass"] = 0x4000  # BELOW_NORMAL_PRIORITY_CLASS
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
        return job
    except Exception:  # noqa: BLE001 - not Windows / no pywin32: Edge runs as before
        return None


def _close_leftover_edge(profile: Path) -> int:
    """Edge processes still running on the player's profile (an older Ombri
    that did not close them): a new start would be handed to them and fail."""
    n = 0
    for p in _profile_edges(profile):
        try:
            p.kill()
            n += 1
        except Exception:  # noqa: BLE001 - gone already / not ours to touch
            continue
    return n


def _profile_edges(profile: Path) -> list:
    """Edge's processes on that profile, and no other Edge."""
    try:
        import psutil
    except ImportError:
        return []
    mark = f"--user-data-dir={profile}".lower()
    out = []
    for p in psutil.process_iter(["name"]):
        try:
            if (p.info["name"] or "").lower() == "msedge.exe" and any(a.lower() == mark for a in p.cmdline()):
                out.append(p)
        except Exception:  # noqa: BLE001 - gone already / not ours to touch
            continue
    return out


def _ask_to_close(pids: set[int]) -> None:
    """WM_CLOSE to every window of these processes, as the X does: Edge saves its cookies and quits."""
    try:
        import win32con
        import win32gui
        import win32process

        def visit(hwnd, _):
            # its browser windows only: the hidden helper ones would be destroyed under it
            if (win32process.GetWindowThreadProcessId(hwnd)[1] in pids
                    and win32gui.GetClassName(hwnd).startswith("Chrome_WidgetWin")):
                win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            return True

        win32gui.EnumWindows(visit, None)
    except Exception:  # noqa: BLE001 - not Windows, or a window went away meanwhile
        pass


def _has_window(pids: set[int]) -> bool:
    """One of these processes has an ordinary window, up or minimized (the hidden player's is a tool window)."""
    import win32con
    import win32gui
    import win32process

    found: list[int] = []

    def visit(hwnd, _):
        if (win32process.GetWindowThreadProcessId(hwnd)[1] in pids and win32gui.IsWindowVisible(hwnd)
                and win32gui.GetClassName(hwnd).startswith("Chrome_WidgetWin")
                and not win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE) & win32con.WS_EX_TOOLWINDOW):
            found.append(hwnd)
        return True

    win32gui.EnumWindows(visit, None)
    return bool(found)


def _in_front(pids: set[int]) -> bool:
    """The window being used right now belongs to one of these processes (True when Windows can't say)."""
    try:
        import win32gui
        import win32process
        return win32process.GetWindowThreadProcessId(win32gui.GetForegroundWindow())[1] in pids
    except Exception:  # noqa: BLE001 - not known: never close it under somebody typing
        return True


def video_id_of(url: str) -> str | None:
    """The 11-character id of a single YouTube video link (watch?v=, youtu.be/,
    /shorts/, /embed/, /live/), else None - a playlist, a channel or any other
    site is not played here."""
    try:
        u = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError:
        return None
    host = (u.hostname or "").lower()
    if u.scheme not in ("http", "https") or host not in YOUTUBE_HOSTS:
        return None
    if host == "youtu.be":
        cand = u.path.strip("/").split("/")[0]
    else:
        parts = [p for p in u.path.split("/") if p]
        if parts[:1] == ["watch"]:
            cand = (urllib.parse.parse_qs(u.query).get("v") or [""])[0]
        elif len(parts) >= 2 and parts[0] in ("shorts", "embed", "live", "v"):
            cand = parts[1]
        else:
            return None
    return cand if VIDEO_ID.match(cand or "") else None


def start_seconds_of(url: str) -> int:
    """A link's start time (t=90, t=1m30s, start=90), else 0."""
    try:
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(str(url or "")).query)
    except ValueError:
        return 0
    raw = (q.get("t") or q.get("start") or [""])[0]
    m = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?", raw or "")
    if not raw or not m:
        return 0
    h, mi, s = (int(g) if g else 0 for g in m.groups())
    return max(0, min(h * 3600 + mi * 60 + s, 24 * 3600))


def _edge_env() -> dict:
    """Ombri's environment without __COMPAT_LAYER. Windows sets it on programs it watches for
    compatibility (an installer, whatever the installer or Explorer opens) and every child inherits it;
    Edge, seeing it, starts itself again as ANOTHER process and quits: the window was then never found,
    so it kept its taskbar button as a program called "Ombri video" (owner, 2026-12-16)."""
    return {k: v for k, v in os.environ.items() if k.upper() != "__COMPAT_LAYER"}


class _Adopted:
    """An Edge browser process this module did not start itself (Edge started itself again): the part of
    Popen the player uses."""

    def __init__(self, pid: int) -> None:
        import win32api

        self.pid = pid
        # SYNCHRONIZE | TERMINATE | SET_QUOTA (the job needs the last two)
        self._handle = win32api.OpenProcess(0x00100000 | 0x0001 | 0x0100, False, pid)

    def poll(self) -> int | None:
        import win32event

        return None if win32event.WaitForSingleObject(self._handle, 0) == win32event.WAIT_TIMEOUT else 0

    def terminate(self) -> None:
        import win32api

        win32api.TerminateProcess(self._handle, 1)


def _relaunched_edge(profile: Path) -> _Adopted | None:
    """The browser process now running on the player's own profile, after the one started here quit."""
    try:
        import psutil
    except ImportError:
        return None
    mark = f"--user-data-dir={profile}".lower()
    for p in psutil.process_iter(["name"]):
        try:
            if (p.info["name"] or "").lower() != "msedge.exe":
                continue
            args = [a.lower() for a in p.cmdline()]
            if mark in args and not any(a.startswith("--type=") for a in args):
                return _Adopted(p.pid)
        except Exception:  # noqa: BLE001 - gone already / not ours to touch
            continue
    return None


def find_edge() -> Path | None:
    """msedge.exe: Windows' App Paths entry first, then the usual folders."""
    try:
        import winreg

        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe") as k:
                    p = Path(winreg.QueryValue(k, None))
                    if p.is_file():
                        return p
            except OSError:
                continue
    except ImportError:  # not Windows
        return None
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if base:
            p = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if p.is_file():
                return p
    return None


def profile_dir() -> Path:
    """Edge's own profile for the player, resolved when asked (never at import)."""
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Parca" / "player"


def music_dir() -> Path:
    """The music window's own profile: the player's Edge above is running with its media keys off, and
    a second start on its profile would join it."""
    return profile_dir().with_name("music")


def ask_oembed(video_id: str) -> str:
    """YouTube's public answer about playing a video outside YouTube: "forbidden" (its owner says
    no), "open", or "" when it can't be known. Asked from the player's PC, without any account."""
    try:
        req = urllib.request.Request(OEMBED + video_id, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=REASON_WAIT_S) as r:  # noqa: S310 - a fixed https address
            return "open" if r.status == 200 else ""
    except urllib.error.HTTPError as exc:
        return "forbidden" if exc.code in (401, 403) else ""
    except Exception:  # noqa: BLE001 - no network, slow: not known
        return ""


def refusal(answer: str, known: str, again: bool) -> str:
    """Why YouTube refused (error 101 / 150 / 153): "forbidden" (the video's owner), "signin" (it wants
    an account), or "refused" when it could be either. `answer`: ask_oembed's. `known`: what this
    profile did last ("plays" | "wall" | ""). `again`: the two videos before were refused too."""
    if answer == "forbidden":
        return "forbidden"
    if answer == "open" and (known != "plays" or again):
        return "signin"
    return "refused"


def clear_profile(folder: Path) -> bool:
    """"Sign out": empties one of Ombri's two profiles. Only ever a folder `profile_dir()` or `music_dir()`
    names right now, a real one, exactly %LOCALAPPDATA%\\Parca\\player or ...\\music; anything else is refused."""
    base = os.environ.get("LOCALAPPDATA") or ""
    folder = Path(folder)
    if not base or not Path(base).is_absolute() or folder not in (profile_dir(), music_dir()) \
            or folder.parts[-2:] not in (("Parca", "player"), ("Parca", "music")) or folder.parent.parent != Path(base):
        return False
    if not folder.exists():
        return True
    if not folder.is_dir() or any(p.is_symlink() or p.is_junction() for p in (folder, folder.parent)):
        return False
    for _ in range(6):  # Edge lets go of its files a moment after it quits
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists():
            return True
        time.sleep(0.5)
    return False


# --------------------------------------------------------------------------- #
# The page
# --------------------------------------------------------------------------- #
PAGE = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>Ombri video</title>
<meta name="referrer" content="strict-origin-when-cross-origin">
<style>html,body{margin:0;height:100%;background:#000;overflow:hidden}#p{width:100%;height:100%;border:0}</style>
</head><body><div id="p"></div>
<script>
(function(){
  var q = new URLSearchParams(location.search);
  var vid = q.get("v") || "", start = parseInt(q.get("t") || "0", 10) || 0;
  var hold = q.get("a") !== "1";  // opened while Ombri is busy: cued, it starts on play()
  // a=2, a song asked for while Ombri is busy: it starts, and stops at its first frame until play(), so
  // Ombri knows whether YouTube plays it before saying so
  var probe = q.get("a") === "2", accepted = false;
  var key = q.get("k") || "", gen = q.get("g") || "0", gone = false;
  var player = null, ready = false, error = null;
  window.ombri = {
    state: function(){
      var s = null, t = 0, d = 0, v = null;
      try { if (player && ready) { s = player.getPlayerState(); t = player.getCurrentTime(); d = player.getDuration(); v = player.getVolume(); } } catch (e) {}
      return JSON.stringify({g: gen, vid: vid, ready: ready, error: error, state: s, time: t, duration: d, hold: hold,
                             probe: probe, accepted: accepted, volume: v, iw: innerWidth, ih: innerHeight, dpr: devicePixelRatio});
    },
    play: function(){ hold = probe = false; if (player && ready) player.playVideo(); },
    pause: function(){ hold = true; probe = false; if (player && ready) player.pauseVideo(); },
    volume: function(step){
      if (!player || !ready) return;
      if (player.isMuted()) player.unMute();
      player.setVolume(Math.max(5, Math.min(100, player.getVolume() + step)));
    },
    seek: function(delta){
      if (!player || !ready) return;
      var d = player.getDuration() || 0, t = player.getCurrentTime() + delta;
      if (d > 0) t = Math.min(t, Math.max(0, d - 1));
      player.seekTo(Math.max(0, t), true);
    }
  };
  // Ombri <-> this page, through the local server that served it (no debugging port: see the module)
  var base = "/ombri/", tail = "?k=" + encodeURIComponent(key) + "&g=" + encodeURIComponent(gen);
  function post(){
    if (gone) return;
    try { fetch(base + "state" + tail, {method: "POST", body: ombri.state(), cache: "no-store"}).catch(function(){}); } catch (e) {}
  }
  function run(c){
    if (c.do === "play") ombri.play();
    else if (c.do === "pause") ombri.pause();
    else if (c.do === "seek") ombri.seek(+c.s || 0);
    else if (c.do === "volume") ombri.volume(+c.s || 0);
    else if (c.do === "go" && typeof c.url === "string" && c.url.indexOf(location.origin + "/") === 0) { gone = true; location.replace(c.url); }
  }
  function listen(){
    if (gone) return;
    fetch(base + "cmd" + tail, {cache: "no-store"}).then(function(r){ return r.ok ? r.json() : []; })
      .then(function(cs){ (cs || []).forEach(run); post(); listen(); })
      .catch(function(){ setTimeout(listen, 1000); });
  }
  setInterval(post, 400);
  addEventListener("resize", post);
  post();
  listen();
  if (!/^[A-Za-z0-9_-]{11}$/.test(vid)) { error = "bad_id"; return; }
  var tag = document.createElement("script");
  tag.src = "https://www.youtube.com/iframe_api";
  tag.onerror = function(){ error = "offline"; };
  document.head.appendChild(tag);
  window.onYouTubeIframeAPIReady = function(){
    player = new YT.Player("p", {videoId: vid, playerVars: {autoplay: hold && !probe ? 0 : 1, playsinline: 1, rel: 0,
      start: start, origin: location.origin}, events: {
        onReady: function(){ ready = true; if (!hold || probe) player.playVideo(); },
        onStateChange: function(e){
          if (e.data === 1 || e.data === 3) accepted = true;
          if (e.data === 1 && probe) { probe = false; player.pauseVideo(); player.seekTo(start, true); }
        },
        onError: function(e){ error = e.data; }
    }});
  };
})();
</script></body></html>
"""


class PageServer:
    """127.0.0.1 only, a random port. Answers the page (`PAGE_PATH`) and, under a random key
    only the page's URL carries, the page's two channels: `POST /ombri/state` (its state, a few
    times a second) and `GET /ombri/cmd` (a long poll: the commands waiting for it). Every page
    load has a generation (`g`): only the latest page's state counts and only it gets commands,
    so a page being replaced can never report the old video's error as the new one's. Every
    other request is a 404. Started once, on demand."""

    def __init__(self) -> None:
        import secrets

        body = PAGE.encode("utf-8")
        self.key = secrets.token_urlsafe(18)
        self.gen = 0
        self._cond = threading.Condition()
        self._cmds: list[dict] = []
        self._state: dict | None = None
        self._seq = 0  # state posts received from the current page
        self._closing = False
        server = self

        class Handler(BaseHTTPRequestHandler):
            def _mine(self) -> int | None:
                """The generation the request names, or None when it does not carry our key."""
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                if (q.get("k") or [""])[0] != server.key:
                    return None
                try:
                    return int((q.get("g") or [""])[0])
                except ValueError:
                    return None

            def _send(self, code: int, data: bytes = b"", kind: str = "application/json") -> None:
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802
                path = urllib.parse.urlsplit(self.path).path
                if path == PAGE_PATH:
                    self._send(200, body, "text/html; charset=utf-8")
                    return
                g = self._mine() if path == "/ombri/cmd" else None
                if g is None:
                    self.send_error(404)
                    return
                self._send(200, json.dumps(server._take(g)).encode("utf-8"))

            def do_POST(self) -> None:  # noqa: N802
                path = urllib.parse.urlsplit(self.path).path
                g = self._mine() if path == "/ombri/state" else None
                n = int(self.headers.get("Content-Length") or 0)
                if g is None or not 0 < n <= STATE_MAX:
                    self.send_error(404)
                    return
                try:
                    d = json.loads(self.rfile.read(n).decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    d = None
                if isinstance(d, dict):
                    server._got(g, d)
                self._send(204)

            def log_message(self, *args) -> None:  # stdout belongs to ui_process's JSON lines
                pass

        class Quiet(ThreadingHTTPServer):
            def handle_error(self, request, client_address) -> None:  # Edge closing a socket mid-request
                pass

        self.httpd = Quiet(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, name="video-page", daemon=True).start()

    def url(self, video_id: str, start: int = 0, autoplay: bool = True, probe: bool = False) -> str:
        """The page for `video_id` ("" = the empty page), as a NEW generation: from now on only
        that page's state counts, and commands queued for the page before are dropped."""
        with self._cond:
            self.gen += 1
            self._cmds = []
            self._state = None
            self._seq = 0
            g = self.gen
        q = {"v": video_id}
        if start:
            q["t"] = str(int(start))
        q["a"] = "1" if autoplay else "2" if probe else "0"
        q["k"], q["g"] = self.key, str(g)
        # localhost by name: the labels refuse their songs to an address that is a number (module docstring)
        return f"http://localhost:{self.port}{PAGE_PATH}?{urllib.parse.urlencode(q)}"

    def go(self, url: str) -> None:
        """The page up now (an older generation) loads `url`, made by `url()` just before."""
        self.command("go", url=url)

    def command(self, do: str, **args) -> None:
        with self._cond:
            self._cmds.append({"do": do, **args})
            self._cond.notify_all()

    def closing(self) -> None:
        """Every waiting long poll returns now (Ombri is closing)."""
        with self._cond:
            self._closing = True
            self._cond.notify_all()

    def state(self) -> tuple[dict | None, int]:
        """The current page's last posted state (None before its first) and how many it posted."""
        with self._cond:
            return self._state, self._seq

    def wait_state(self, after: int, timeout: float) -> bool:
        """True once the current page posted more than `after` states."""
        with self._cond:
            return self._cond.wait_for(lambda: self._seq > after, timeout)

    def _take(self, g: int) -> list[dict]:
        """The commands for page generation `g`: the current page gets everything but "go"; an
        older page (the one being replaced) gets only "go"."""
        def mine() -> list[dict]:
            if g > self.gen:
                return []
            return [c for c in self._cmds if (c["do"] == "go") == (g < self.gen)]

        with self._cond:
            self._cond.wait_for(lambda: self._closing or bool(mine()), CMD_WAIT_S)
            out = [] if self._closing else mine()
            self._cmds = [c for c in self._cmds if c not in out]
            return out

    def _got(self, g: int, d: dict) -> None:
        with self._cond:
            if g == self.gen:
                self._state, self._seq = d, self._seq + 1
                self._cmds = [c for c in self._cmds if c["do"] != "go"]  # it is up: nothing left to replace
                self._cond.notify_all()

    def close(self) -> None:
        self.closing()
        self.httpd.shutdown()
        self.httpd.server_close()


# --------------------------------------------------------------------------- #
# The window (Win32)
# --------------------------------------------------------------------------- #
def _find_window(pid: int) -> int | None:
    """The Edge app window of the browser process `pid` - only its own: a
    title match could take another Edge's window (an older player being
    closed), leaving ours on screen at the top-left (owner's test 2026-12-04)."""
    wins = _edge_windows(pid)
    return wins[0] if wins else None


def _edge_windows(pid: int) -> list[int]:
    """Every titled top-level Chrome_WidgetWin_1 window of the browser process."""
    import win32gui
    import win32process

    out: list[int] = []

    def visit(hwnd, _):
        # the process first: GetWindowText on a window of OUR process sends WM_GETTEXT to its
        # thread (Qt's) and waits - the worker stalled there with the pane open (2026-12-04:
        # the pane said 0:00 while YouTube played, -10/+10 dead)
        if (win32process.GetWindowThreadProcessId(hwnd)[1] == pid
                and win32gui.GetClassName(hwnd) == "Chrome_WidgetWin_1" and win32gui.GetWindowText(hwnd)):
            out.append(hwnd)
        return True

    win32gui.EnumWindows(visit, None)
    return out


def _page_widget(hwnd: int) -> int:
    """Edge's page area inside its window (the child that takes the page's mouse input), or 0."""
    import ctypes
    from ctypes import wintypes

    u = ctypes.windll.user32
    found: list[int] = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def visit(child, _):
        name = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(child, name, 64)
        if name.value == "Chrome_RenderWidgetHostHWND" and u.IsWindowVisible(child):
            found.append(int(child))
            return False
        return True

    u.EnumChildWindows(wintypes.HWND(int(hwnd)), proc(visit), 0)
    return found[0] if found else 0


def _u32():
    """user32 through ctypes, which lets go of Python's GIL during the call. pywin32's
    ShowWindow / SetWindowPos / SetWindowLong keep it while Windows waits on Edge's window
    thread; Edge, starting, sends a message to Ombri's Qt windows, whose thread needs the GIL:
    both waited forever (2026-12-04: the warm start hung after "janela do Edge achada")."""
    global _USER32
    if _USER32 is None:
        import ctypes
        from ctypes import wintypes

        u = ctypes.WinDLL("user32", use_last_error=True)
        H, I, P = wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t
        for name, args, res in (
                ("ShowWindow", (H, I), wintypes.BOOL), ("ShowWindowAsync", (H, I), wintypes.BOOL),
                ("SetWindowPos", (H, H, I, I, I, I, wintypes.UINT), wintypes.BOOL),
                ("GetWindowLongPtrW", (H, I), P), ("SetWindowLongPtrW", (H, I, P), P),
                ("SetForegroundWindow", (H,), wintypes.BOOL),
                ("SetLayeredWindowAttributes", (H, wintypes.DWORD, ctypes.c_ubyte, wintypes.DWORD), wintypes.BOOL)):
            f = getattr(u, name)
            f.argtypes, f.restype = args, res
        _USER32 = u
    return _USER32


_USER32 = None
SWP_ASYNCWINDOWPOS = 0x4000


def _style_window(hwnd: int, owner: int | None) -> None:
    """No caption or frame, no taskbar button, never activated (owned by `owner` if given)."""
    import win32con

    u = _u32()
    style = u.GetWindowLongPtrW(hwnd, win32con.GWL_STYLE)
    style &= ~(win32con.WS_CAPTION | win32con.WS_THICKFRAME | win32con.WS_SYSMENU
               | win32con.WS_MINIMIZEBOX | win32con.WS_MAXIMIZEBOX)
    u.SetWindowLongPtrW(hwnd, win32con.GWL_STYLE, style)
    ex = u.GetWindowLongPtrW(hwnd, win32con.GWL_EXSTYLE)
    ex = (ex | win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_NOACTIVATE) & ~win32con.WS_EX_APPWINDOW
    u.SetWindowLongPtrW(hwnd, win32con.GWL_EXSTYLE, ex)
    if owner:
        u.SetWindowLongPtrW(hwnd, win32con.GWL_HWNDPARENT, int(owner))
    u.SetWindowPos(hwnd, None, 0, 0, 0, 0, win32con.SWP_FRAMECHANGED | win32con.SWP_NOMOVE | win32con.SWP_NOSIZE
                   | win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)


def _click_through(hwnd: int, enabled: bool) -> None:
    """WS_EX_TRANSPARENT (+ WS_EX_LAYERED at full opacity, which TRANSPARENT needs
    to pass clicks through): the orb's click-through mode reaches the video."""
    import win32con

    u = _u32()
    ex = u.GetWindowLongPtrW(hwnd, win32con.GWL_EXSTYLE)
    if enabled:
        u.SetWindowLongPtrW(hwnd, win32con.GWL_EXSTYLE, ex | win32con.WS_EX_TRANSPARENT | win32con.WS_EX_LAYERED)
        u.SetLayeredWindowAttributes(hwnd, 0, 255, win32con.LWA_ALPHA)
    else:
        u.SetWindowLongPtrW(hwnd, win32con.GWL_EXSTYLE, ex & ~win32con.WS_EX_TRANSPARENT)


def _give_focus_back(hwnd: int, previous: int) -> bool:
    """Edge activates its window when it starts, whatever it is asked
    (traced 2026-12-03: foreground at 0.35 s). If it took the foreground,
    hide it at once - Windows then gives the foreground back to the window
    under it, the game - and ask for `previous` explicitly as well. True
    when it had taken it."""
    import win32con
    import win32gui

    if win32gui.GetForegroundWindow() != hwnd:
        return False
    _u32().ShowWindowAsync(hwnd, win32con.SW_HIDE)
    if previous and win32gui.IsWindow(previous) and win32gui.GetForegroundWindow() != previous:
        try:
            _u32().SetForegroundWindow(previous)
        except Exception:  # noqa: BLE001 - Windows may refuse; hiding already released it
            pass
    return True


def _eco_qos(pids: set[int], on: bool = True) -> int:
    """Windows 11 efficiency mode (EcoQoS, the leaf in Task Manager) for these processes: Windows
    runs them on slower clocks and efficient cores, behind the game. Edge does this to its own
    background tabs. Owner, 2026-12-09: the game lagged a little while moving with a video on.
    Priority stays as _set_priority has it (below normal starved the player). Only while a video
    plays smoothly: loading in efficiency mode took 13.5 s once and timed out once. Returns how many took."""
    import ctypes

    class _State(ctypes.Structure):
        _fields_ = [("Version", ctypes.c_ulong), ("ControlMask", ctypes.c_ulong), ("StateMask", ctypes.c_ulong)]

    k = ctypes.windll.kernel32
    state = _State(1, 1, 1 if on else 0)  # PROCESS_POWER_THROTTLING_CURRENT_VERSION, EXECUTION_SPEED
    done = 0
    for pid in pids:
        h = k.OpenProcess(0x0200, False, pid)  # PROCESS_SET_INFORMATION
        if not h:
            continue
        try:
            if k.SetProcessInformation(h, 4, ctypes.byref(state), ctypes.sizeof(state)):  # ProcessPowerThrottling
                done += 1
        finally:
            k.CloseHandle(h)
    return done


def _unminimize(hwnd: int) -> bool:
    """Edge's window minimized (it starts minimized, and Windows can minimize it later): a
    minimized window is not drawn, so the pane showed one frozen frame while YouTube's sound
    and clock went on (2026-12-09, a whole tutorial). Restored where it was, off-screen, WITHOUT
    activation: SetWindowPlacement(SW_SHOWNOACTIVATE) kept the foreground 6 of 6 times, while
    ShowWindow(SW_SHOWNOACTIVATE) and SC_RESTORE handed it to Edge. True when it was minimized."""
    import ctypes
    from ctypes import wintypes

    u = ctypes.windll.user32
    if not u.IsIconic(wintypes.HWND(int(hwnd))):
        return False

    class WP(ctypes.Structure):
        _fields_ = [("length", wintypes.UINT), ("flags", wintypes.UINT), ("showCmd", wintypes.UINT),
                    ("ptMinPosition", wintypes.POINT), ("ptMaxPosition", wintypes.POINT),
                    ("rcNormalPosition", wintypes.RECT)]

    wp = WP()
    wp.length = ctypes.sizeof(WP)
    if not u.GetWindowPlacement(wintypes.HWND(int(hwnd)), ctypes.byref(wp)):
        return False
    wp.flags, wp.showCmd = 0, 4  # SW_SHOWNOACTIVATE
    u.SetWindowPlacement(wintypes.HWND(int(hwnd)), ctypes.byref(wp))
    return True


class _FrontLock:
    """LockSetForegroundWindow: while locked, no other program (Edge) can take the keyboard from
    the game. Windows lifts it by itself when the player presses Alt or clicks another window.

    Windows refuses it to a program behind the game that the player isn't using: Ombri, in mid-game.
    But a program that has just started may do it - the same right Edge's first window used to take the
    keyboard (2026-12-16: 6 of 6 starts took it, and Minecraft paused). So a tiny process of ours asks
    for it and keeps it until `free()`."""

    CODE = ("import ctypes,sys;u=ctypes.windll.user32;u.GetDesktopWindow();"
            "ok=u.LockSetForegroundWindow(1);sys.stdout.write('1' if ok else '0');sys.stdout.flush();"
            "sys.stdin.read();u.LockSetForegroundWindow(2)")

    def __init__(self) -> None:
        self.held = False
        self._proc = None

    def take(self) -> bool:
        self.free()
        if os.name != "nt":
            return False
        try:
            self._proc = subprocess.Popen([sys.executable, "-I", "-S", "-c", self.CODE], stdin=subprocess.PIPE,
                                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                          creationflags=NO_WINDOW, env=_edge_env())
            late = threading.Timer(LOCK_TIMEOUT_S, self._proc.kill)  # one that hangs never holds the video
            late.start()
            self.held = self._proc.stdout.read(1) == b"1"
            late.cancel()
        except OSError:
            self.held = False
        return self.held

    def free(self) -> None:
        proc, self._proc, self.held = self._proc, None, False
        if proc is not None:
            for pipe in (proc.stdin, proc.stdout):
                try:
                    pipe.close()  # its input ends: it unlocks and quits
                except OSError:
                    pass


def offsets_of(window: tuple[int, int, int, int], client_origin: tuple[int, int],
               client_size: tuple[int, int], inner: tuple[float, float], dpr: float):
    """Where Edge's PAGE sits inside its window, in physical pixels: (dx, dy, er, eb) =
    the page's left/top offset from the window's corner and the window's extra right
    and bottom. Edge draws its title bar INSIDE the client area, above the page, and
    sometimes not at all once the frame is removed (seen 2026-12-04: the page then
    sat 30 px higher than the pane's video area and covered its buttons) - so it is
    measured, never assumed: the page is the bottom `inner` part of the client area.
    `window` is (left, top, right, bottom); `inner` the page's CSS innerWidth/Height."""
    try:
        wl, wt, wr, wb = (int(v) for v in window)
        cx, cy = (int(v) for v in client_origin)
        cw, ch = (int(v) for v in client_size)
        iw, ih, dpr = float(inner[0]), float(inner[1]), float(dpr)
    except (TypeError, ValueError, IndexError):
        return None
    if not (0.5 <= dpr <= 5) or iw <= 0 or ih <= 0 or cw <= 0 or ch <= 0:
        return None
    pw, ph = round(iw * dpr), round(ih * dpr)
    cap = ch - ph
    dx, dy = cx - wl, cy + cap - wt
    er, eb = wr - (cx + pw), wb - (cy + ch)
    if cap < 0 or cap > 120 or min(dx, dy, er, eb) < 0 or max(dx, er, eb) > 40:
        return None
    return dx, dy, er, eb


def window_box(rect: tuple[int, int, int, int], frame: tuple[int, int, int, int] | None):
    """Where the Edge window goes so that its PAGE covers `rect`, and the part
    of the window to keep (window coordinates): the title bar and borders fall
    outside the kept part. Without a measured frame: the window is the rect."""
    x, y, w, h = rect
    w, h = max(1, w), max(1, h)
    if not frame:
        return (x, y, w, h), None
    dx, dy, er, eb = frame
    return (x - dx, y - dy, w + dx + er, h + dy + eb), (dx, dy, dx + w, dy + h)


_TNP = None


def _thumb_props_type():
    """DWM_THUMBNAIL_PROPERTIES (dwmapi.h)."""
    global _TNP
    if _TNP is None:
        import ctypes
        from ctypes import wintypes

        class TNP(ctypes.Structure):
            _fields_ = [("dwFlags", wintypes.DWORD), ("rcDestination", wintypes.RECT),
                        ("rcSource", wintypes.RECT), ("opacity", ctypes.c_ubyte),
                        ("fVisible", wintypes.BOOL), ("fSourceClientAreaOnly", wintypes.BOOL)]
        _TNP = TNP
    return _TNP


DWM_TNP_ALL = 0x1 | 0x2 | 0x4 | 0x8 | 0x10  # destination, source, opacity, visible, client-area-only
DWM_TNP_VISIBLE = 0x8


def _window_origin(hwnd: int) -> tuple[int, int]:
    import ctypes
    from ctypes import wintypes

    r = wintypes.RECT()
    ctypes.windll.user32.GetWindowRect(ctypes.c_void_p(int(hwnd)), ctypes.byref(r))
    return r.left, r.top


def _client_geometry(hwnd: int):
    """((left, top, right, bottom) of the window, client origin on screen, client size)."""
    import ctypes
    from ctypes import wintypes

    u = ctypes.windll.user32
    w, c, pt = wintypes.RECT(), wintypes.RECT(), wintypes.POINT(0, 0)
    h = ctypes.c_void_p(int(hwnd))
    u.GetWindowRect(h, ctypes.byref(w))
    u.GetClientRect(h, ctypes.byref(c))
    u.ClientToScreen(h, ctypes.byref(pt))
    return (w.left, w.top, w.right, w.bottom), (pt.x, pt.y), (c.right - c.left, c.bottom - c.top)


# --------------------------------------------------------------------------- #
# The player
# --------------------------------------------------------------------------- #
@dataclass
class Snapshot:
    status: str = "idle"  # idle | starting | playing | paused | buffering | ended | blocked | error | unavailable
    video_id: str = ""
    time: float = 0.0
    duration: float = 0.0
    error: str = ""  # for "blocked": forbidden | signin | refused (see refusal()), or signing (its window is open)
    accepted: bool = False  # YouTube has started it, even if it now waits for Ombri to finish speaking

    @property
    def playing(self) -> bool:
        return self.status in ("playing", "buffering")


@dataclass
class _Shared:
    lock: threading.Lock = field(default_factory=threading.Lock)
    snap: Snapshot = field(default_factory=Snapshot)


class VideoPlayer:
    """See the module docstring. `owner_hwnd()` gives the pane's window
    handle (it can change when the pane is recreated). For tests, `edge`,
    `profile` and `popen` replace the real Edge, folder and launcher."""

    def __init__(self, owner_hwnd=None, edge: Path | None = None, profile: Path | None = None,
                 popen=subprocess.Popen) -> None:
        self.owner_hwnd = owner_hwnd or (lambda: None)
        self.edge = edge
        self.profile = profile
        self.popen = popen
        self._q: "queue.Queue[tuple]" = queue.Queue()
        self._shared = _Shared()
        self._thread: threading.Thread | None = None
        self._proc = None
        self._linked = False  # Edge is up and its page answered (it posts its state to our server)
        self._seen = (0, 0, 0.0)  # (page generation, state posts, when that count last changed)
        self._server: PageServer | None = None
        self._hwnd: int | None = None
        self._rect: tuple[int, int, int, int] | None = None
        self._styled = False
        self._through = False
        self._guard_until = 0.0  # Edge's own activation: watched until then (FOCUS_GUARD_S)
        self._guard_cap = 0.0
        self._guard_prev = 0
        self._front = _FrontLock()  # the game's focus, held while Edge starts
        self._kept_hidden = False # Edge took the focus once: hidden until its start is over
        self._frame: tuple[int, int, int, int] | None = None  # where the page sits in Edge's window
        self._placed: tuple | None = None  # the box last given to Windows (moved only when it changes)
        self._stall_since = 0.0
        self._recoveries = 0
        self._recover_due: tuple | None = None  # (when, video, second, playing): a reload waiting its turn
        self._recover_t = 0.0  # the second the last reload started at
        self._priority = BELOW_NORMAL_PRIORITY
        self._job = None
        self._eco_pids: set[int] = set()  # Edge processes now in efficiency mode
        self._playing_since = 0.0  # when the video last started playing smoothly (0: not playing)
        self._thumb = 0          # the DWM thumbnail drawing Edge's page into the pane's window
        self._thumb_pair = (0, 0)  # (pane window, Edge window) it was made for
        self._thumb_props = None   # (destination, source) last given to Windows
        self._move = None         # the latest mouse move over the video, not yet sent
        self._signing = ""        # "signing" | "closing": the profile is in the player's hands (youtube_state)
        self._signin_seen = False  # its window was up
        self._signin_gone = 0.0    # ...and closed, at
        self._then_music = False   # the music window's sign-in opens when this one closes
        self._music_signing = 0.0  # that one is up, or was asked for at this time
        self._saved: dict | None = None  # STATE_NAME, as last read or written
        self._saved_lock = threading.Lock()  # the worker and Settings both write it
        self._music_look = 0.0    # the next look at the music window's titles (signed_in)
        self._music_pids: dict[int, bool] = {}
        self._refusals = 0        # videos refused in a row with none playing between
        self._why: tuple | None = None  # (video, deadline, [answer]): asking YouTube why it refused
        self._opened = 0.0        # when this video was asked of the page
        self._revived = False     # this video's page went silent once and was started again
        self._log = None          # this video's play log: [last report, stalls, stalled s, reloads, max time]

    # ---- the Qt side ----------------------------------------------------------
    def available(self) -> bool:
        if self.edge is None:
            self.edge = find_edge()
        return self.edge is not None

    def snapshot(self) -> Snapshot:
        with self._shared.lock:
            s = self._shared.snap
            return Snapshot(s.status, s.video_id, s.time, s.duration, s.error, s.accepted)

    def open(self, video_id: str, start: int = 0, autoplay: bool = True, probe: bool = False) -> bool:
        """autoplay False: the video loads and waits (cued) for `play()` - Ombri is speaking.
        `probe` (with autoplay False): it starts and stops at its first frame, so `accepted` says
        whether YouTube plays it."""
        if not VIDEO_ID.match(video_id or "") or not self.available():
            return False
        if self._signing and not self.may_close_sign_in():
            self._set(Snapshot("blocked", video_id, error="signing"))
            return True
        self._set(Snapshot("starting", video_id))
        self._send("open", video_id, int(start), bool(autoplay), bool(probe))
        return True

    # ---- YouTube's sign-in ------------------------------------------------------
    def _folder(self) -> Path:
        return self.profile or profile_dir()

    def _known(self, new: str | None = None) -> str:
        """What this profile did last: "plays" (a video played), "wall" (YouTube wanted an account) or
        "" (nothing tried since the last sign-in or sign-out). `new` writes it. Never which video."""
        return self._state(**({} if new is None else {"youtube": new}))["youtube"]

    def _state(self, **new) -> dict:
        """STATE_NAME, with `new` written in it: each value keeps the other."""
        path = self._folder().parent / STATE_NAME
        with self._saved_lock:
            if self._saved is None:
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    raw = {}
                raw = raw if isinstance(raw, dict) else {}
                self._saved = {"youtube": raw["youtube"] if raw.get("youtube") in ("plays", "wall") else "",
                               "signin": raw.get("signin") is True}
            if any(self._saved[k] != v for k, v in new.items()):
                self._saved = {**self._saved, **new}
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(json.dumps(self._saved), encoding="utf-8")
                except OSError:
                    pass
            return self._saved

    def signed_in(self) -> bool:
        """For Settings' Disconnect: a sign-in page was open since the last one, so there may be an account
        to forget. Nobody looks whether there is. The music window has its own "Sign in", which skips
        Ombri's button: its title tells (Backend.music_page_signs_in), looked at every 2 s until then."""
        if not self._state()["signin"] and self.available() and time.monotonic() >= self._music_look:
            self._music_look = time.monotonic() + 2.0
            try:
                if self._music_page_signs_in():
                    self._state(signin=True)
            except Exception:  # noqa: BLE001 - a window that closed meanwhile: the next look
                pass
        return self._state()["signin"]

    def _music_page_signs_in(self) -> bool:
        from client.music import Backend  # noqa: PLC0415 - music.py reads this module

        return Backend().music_page_signs_in(self._music_pids)

    def youtube_state(self) -> str:
        """For Settings: "noedge" | "signing" (the sign-in window is open) | "closing" (Edge is being
        restarted) | "plays" | "wall" | "" (not tried)."""
        if not self.available():
            return "noedge"
        return self._signing or ("signing_music" if self._music_signing else self._known())

    def sign_in(self, music: bool = False) -> bool:
        """The player asked to sign in to YouTube: an ordinary Edge window, on Ombri's own profile, where
        only they and Google see what is typed. When they close it the hidden player starts again.
        `music`: the music window's sign-in opens right after. Two Edges, so two sign-ins: in one, the
        video and the song share a volume and closing the player ends the song (impossible.md)."""
        if not self.available() or self._signing:
            return False
        # before "signing": the worker may look right now, and no window yet is not a closed one
        self._signin_seen, self._signin_gone = False, time.monotonic()
        self._signing, self._then_music = "signing", music
        self._send("signin")
        return True

    def sign_in_up(self) -> bool:
        """The sign-in window was seen and is still there, maybe minimized: the pane offers to close it."""
        return self._signing == "signing" and self._signin_seen

    def may_close_sign_in(self) -> bool:
        """Ombri closes the sign-in window by itself when a video is asked for and this profile has already
        played videos (owner, 2026-12-18: the window sat minimized and every video waited). Not before that
        proof, nor while that window is the one in front: a password may be half typed there, and the pane's
        button (the gamer's yes) does it instead."""
        return (self._signing == "signing" and self._signin_seen and self._known() == "plays"
                and not _in_front({p.pid for p in _profile_edges(self._folder())}))

    def close_sign_in(self) -> bool:
        """The player's click on the pane's "close the YouTube window": the same as that window's X, so what
        they signed in to is saved and `_signin_tick` goes on from there. Never called without the click:
        a password may be half typed in it."""
        if not self.sign_in_up():
            return False
        self._send("closesignin")
        return True

    def sign_out(self) -> bool:
        """The player asked Ombri's player to forget their account: its own profile folder is emptied."""
        if not self.available() or self._signing:
            return False
        self._signing = "closing"
        self._send("signout")
        return True

    def music_sign_in(self) -> bool:
        """The same for the music window's profile: an ordinary window in front, the player asked for it.
        Nothing here reads what happened in it."""
        if not self.available():
            return False
        folder = music_dir()
        try:
            folder.mkdir(parents=True, exist_ok=True)
            self.popen([str(self.edge), f"--user-data-dir={folder}", *MUSIC_FLAGS, "--new-window", SIGN_IN_URL],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=NO_WINDOW, env=_edge_env())
        except OSError:
            return False
        return True

    def warm(self) -> None:
        """Start Edge now, hidden and idle (no video), so a later video needs no Edge start."""
        if self.available():
            self._send("warm")

    def play(self) -> None:
        self._send("cmd", "play")

    def pause(self) -> None:
        self._send("cmd", "pause")

    def seek(self, seconds: float) -> None:
        s = max(-SEEK_MAX_S, min(float(seconds), SEEK_MAX_S))
        self._send("cmd", "seek", {"s": round(s, 1)})

    def volume(self, step: float) -> None:
        """Louder or quieter: `step` is a fraction of the whole (0.2 = 20 %); never down to silence."""
        self._send("cmd", "volume", {"s": round(max(-1.0, min(float(step), 1.0)) * 100)})

    def place(self, rect: tuple[int, int, int, int] | None) -> None:
        """Physical screen pixels of the video area, or None to hide the window."""
        self._send("place", tuple(int(v) for v in rect) if rect else None)

    def mouse(self, kind: str, fx: float, fy: float) -> None:
        """The player clicked or moved over the pane's video: `kind` down / up / move, at
        (fx, fy) = fractions of the video area. The page gets it (YouTube's own controls,
        "Skip ad"). Moves: only the latest one is sent."""
        if self._thread is None or kind not in ("down", "up", "move"):
            return
        fx, fy = min(max(float(fx), 0.0), 1.0), min(max(float(fy), 0.0), 1.0)
        if kind == "move":
            with self._shared.lock:
                pending, self._move = self._move is not None, (fx, fy)
            if not pending:
                self._send("mouse", "move")
            return
        self._send("mouse", kind, fx, fy)

    def set_click_through(self, enabled: bool) -> None:
        """The orb's click-through (Scroll Lock): clicks pass through the video to the game."""
        if self._thread is None:  # no Edge yet: it starts in this mode
            self._through = bool(enabled)
            return
        self._send("through", bool(enabled))

    def close(self) -> None:
        """Pause and hide; Edge stays up for the next video, on the empty page again
        (no YouTube script left running; Edge keeps the memory it took, ~230 MB, until Ombri closes)."""
        self._send("cmd", "pause")
        self._send("place", None)
        self._send("idle")
        self._set(Snapshot("idle"))

    def shutdown(self) -> None:
        """At the app's exit: Edge closes, the page server stops."""
        self._send("quit")
        if self._thread is not None:
            self._thread.join(timeout=4)

    # ---- the worker -------------------------------------------------------------
    def _send(self, *cmd) -> None:
        if self._thread is None or not self._thread.is_alive():
            if cmd[0] == "quit":
                return
            self._thread = threading.Thread(target=self._run, name="video-player", daemon=True)
            self._thread.start()
        self._q.put(cmd)

    def _set(self, snap: Snapshot) -> None:
        with self._shared.lock:
            self._shared.snap = snap

    def _run(self) -> None:
        next_poll = next_look = 0.0
        while True:
            guarding = time.monotonic() < self._guard_until  # Edge is new: watch the focus closely
            # the state is read every POLL_S whatever comes in: the pane's commands used to keep the
            # queue busy and the poll never ran (2026-12-04: the pane said 0:00 while YouTube played)
            if time.monotonic() >= next_poll:
                try:
                    if time.monotonic() >= next_look:
                        next_look = time.monotonic() + POLL_S
                        if self._signing:
                            self._signin_tick()
                        if self._music_signing:
                            self._music_signin_tick()
                        self._sweep()
                        self._eco()
                    if self._hwnd and self._thumb_props is not None and _unminimize(self._hwnd):
                        # minimized while the video shows (the pane froze on one frame): drawn again
                        print("[vídeo] o Edge foi minimizado durante o vídeo: restaurado (sem foco)", flush=True)
                    self._poll()
                except Exception as exc:  # noqa: BLE001
                    print(f"[vídeo] poll: {exc}", flush=True)
                next_poll = time.monotonic() + (START_POLL_S if self.snapshot().status == "starting" else POLL_S)
            try:
                cmd = self._q.get(timeout=0.015 if guarding else max(0.01, next_poll - time.monotonic()))
            except queue.Empty:
                self._guard()
                continue
            try:
                if cmd[0] == "quit":
                    self._quit()
                    return
                if cmd[0] == "signin":
                    self._open_signin()
                elif cmd[0] == "closesignin":
                    if self._signing == "signing":  # not the hidden player, back by now after a second click
                        _ask_to_close({p.pid for p in _profile_edges(self._folder())})
                elif cmd[0] == "signout":
                    self._clear()
                elif self._signing and cmd[0] in ("open", "warm", "idle"):
                    if cmd[0] == "open":
                        self._signin_in_the_way(cmd[1])
                    # else: Edge is the player's until that window closes
                elif cmd[0] in ("open", "warm") and self._proc is None and self._left_signing_in():
                    if cmd[0] == "open":
                        self._signin_in_the_way(cmd[1])
                elif cmd[0] == "open":
                    self._open(cmd[1], cmd[2], *cmd[3:])
                elif cmd[0] == "idle" and self._linked:
                    self._load("", 0, True, wait=False)
                    self._set_priority(BELOW_NORMAL_PRIORITY)
                    self._trim()
                elif cmd[0] == "warm":
                    t = time.monotonic()
                    self._ensure_edge()
                    self._guard_sleep(1.0)  # the empty page settles, then out of RAM
                    self._trim()
                    print(f"[vídeo] Edge pronto em segundo plano ({time.monotonic() - t:.1f}s)", flush=True)
                elif cmd[0] == "cmd" and self._linked and self._server is not None:
                    self._server.command(cmd[1], **(cmd[2] if len(cmd) > 2 else {}))
                elif cmd[0] == "mouse" and self._linked:
                    self._mouse(*cmd[1:])
                elif cmd[0] == "through":
                    self._through = cmd[1]
                    if self._hwnd:
                        _click_through(self._hwnd, self._through)
                elif cmd[0] == "place":
                    self._rect = cmd[1]
                    self._show()
            except Exception as exc:  # noqa: BLE001 - a broken Edge must never take the pane down
                print(f"[vídeo] {cmd[0]}: {exc}", flush=True)
                if cmd[0] == "open":
                    self._set(Snapshot("error", cmd[1], error=str(exc)[:120]))
                if cmd[0] in ("open", "warm"):
                    self._drop_edge()
                if cmd[0] in ("signin", "signout"):
                    self._signing = ""

    def _release_profile(self) -> None:
        """The hidden Edge quits and nothing is left on its profile: asked first, so what the
        player typed there is saved; ended only if it stays."""
        folder = self._folder()
        _ask_to_close({p.pid for p in _profile_edges(folder)})
        end = time.monotonic() + 4.0
        while time.monotonic() < end and _profile_edges(folder):
            time.sleep(0.1)
        self._drop_edge()
        if _close_leftover_edge(folder):
            time.sleep(0.5)

    def _open_signin(self) -> None:
        """An ordinary window, so Google treats it as the Edge it is: no --app, none of the player's
        switches, and out of our job (closing Ombri must not cut the player's sign-in short)."""
        self._set(Snapshot("blocked", self.snapshot().video_id, error="signing"))
        self._release_profile()
        folder = self._folder()
        folder.mkdir(parents=True, exist_ok=True)
        self._signin_seen, self._signin_gone = False, time.monotonic()
        self.popen([str(self.edge), f"--user-data-dir={folder}", "--no-first-run", "--no-default-browser-check",
                    "--disable-sync", "--new-window", SIGN_IN_URL],
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   creationflags=NO_WINDOW, env=_edge_env())
        print("[vídeo] janela de entrar no YouTube aberta", flush=True)

    def _signin_in_the_way(self, video_id: str) -> None:
        """A video asked for while the sign-in window is up. Proven profile: its X is pressed here (Edge saves
        the cookies and quits, `_signin_tick` restarts the hidden player, the pane opens the video again).
        Else the video waits for the gamer's click on the pane's button."""
        if self.may_close_sign_in():
            print("[vídeo] janela de entrar no YouTube ainda aberta, perfil já tocou vídeos: fechada pelo Ombri", flush=True)
            _ask_to_close({p.pid for p in _profile_edges(self._folder())})
            self._set(Snapshot("starting", video_id))
        else:
            self._set(Snapshot("blocked", video_id, error="signing"))

    def _left_signing_in(self) -> bool:
        """Ombri was closed and opened with the sign-in window still up: it is the player's, not a leftover."""
        pids = {p.pid for p in _profile_edges(self._folder())}
        if not pids or not _has_window(pids):
            return False
        self._signing, self._signin_seen, self._signin_gone = "signing", True, time.monotonic()
        self._state(signin=True)
        return True

    def _signin_tick(self) -> None:
        """Waits for the player to close the sign-in window, then starts the hidden player again."""
        if self._signing != "signing":
            return
        pids = {p.pid for p in _profile_edges(self._folder())}
        now = time.monotonic()
        if pids and _has_window(pids):
            self._signin_seen, self._signin_gone = True, now
            self._state(signin=True)  # now, not when it closes: Ombri may be closed by then
            return
        if pids and not self._signin_seen and now - self._signin_gone < START_TIMEOUT_S:
            return  # still opening
        if pids and self._signin_seen and now - self._signin_gone < COOKIES_SAVED_S:
            _ask_to_close(pids)  # Edge stayed in the background: it may still have the sign-in to write
            return
        if not pids and not self._signin_seen and now - self._signin_gone < 3.0:
            return  # the process is not there yet
        _close_leftover_edge(self._folder())
        self._signing = "closing"
        self._known("")  # nobody looked inside: the next video will tell
        self._refusals = 0
        print("[vídeo] janela de entrar no YouTube fechada", flush=True)
        if self._then_music and self._signin_seen and self.music_sign_in():
            self._music_signing = time.monotonic()
            # up before the hidden player starts: its focus lock would keep this one behind
            while (time.monotonic() - self._music_signing < 5.0 and not self._music_window_up()
                   and ("quit",) not in self._q.queue):
                time.sleep(0.1)
        self._then_music = False
        self._restart_hidden()

    @staticmethod
    def _music_window_up() -> bool:
        from client.music import Backend  # noqa: PLC0415 - music.py reads this module

        return Backend().music_signing()

    def _music_signin_tick(self) -> None:
        up = self._music_window_up()
        if up:
            self._state(signin=True)
        if not self._signing and time.monotonic() - self._music_signing > 5.0 and not up:
            self._music_signing = 0.0

    def _restart_hidden(self) -> None:
        self._set(Snapshot("idle"))
        try:
            self._ensure_edge()
        except Exception as exc:  # noqa: BLE001 - the next video tries again
            print(f"[vídeo] warm: {exc}", flush=True)
            self._drop_edge()
        self._signing = ""

    def _clear(self) -> None:
        self._release_profile()
        done = clear_profile(self._folder())
        if self.profile is None:  # the real one, not a test's: the music window's account goes too
            # ended, not asked: a song playing would answer "Leave app?", and nothing in it is kept
            if _close_leftover_edge(music_dir()):
                time.sleep(0.5)
            done = clear_profile(music_dir()) and done
        print(f"[vídeo] perfil do player limpo: {'sim' if done else 'não'}", flush=True)
        self._state(youtube="", **({"signin": False} if done else {}))  # not cleared: it can be tried again
        self._refusals = 0
        self._restart_hidden()

    def _ensure_edge(self) -> None:
        if self._proc is not None and self._proc.poll() is None and self._linked:
            return
        self._drop_edge()
        if self._server is None:
            self._server = PageServer()
        prof = self._folder()
        prof.mkdir(parents=True, exist_ok=True)
        left = _close_leftover_edge(prof)
        if left:
            print(f"[vídeo] fechei {left} processo(s) do Edge que ficaram de antes", flush=True)
            time.sleep(0.5)
        previous = 0
        try:
            import win32gui

            previous = win32gui.GetForegroundWindow()
        except Exception:  # noqa: BLE001 - not Windows
            pass
        # Edge activates its new window by itself: lock the foreground first (released when the
        # guard ends, in _guard)
        if not self._front.take():
            print("[vídeo] o Windows recusou travar o foco: só a guarda protege o jogo", flush=True)
        self._guard_until = time.monotonic() + START_TIMEOUT_S
        self._guard_prev = previous
        startup = None
        flags, suspended = NO_WINDOW, 0
        if os.name == "nt":
            startup = subprocess.STARTUPINFO()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            # SW_HIDE: Edge's first window is born hidden, so it has no taskbar button even before it is
            # styled (SW_SHOWMINNOACTIVE, until 2026-12-16, showed one for ~50 ms); _apply shows it
            startup.wShowWindow = 0
            if self._job is None:
                self._job = _job_for_edge()
            if self._job is not None:  # suspended until it is in the job: its children are too
                suspended = 0x4  # CREATE_SUSPENDED
                flags |= suspended | BELOW_NORMAL_PRIORITY
        self._proc = self.popen([str(self.edge), f"--user-data-dir={prof}",
                                 *EDGE_FLAGS, "--window-size=480,270", f"--window-position={OFFSCREEN},{OFFSCREEN}",
                                 f"--app={self._server.url('')}"],
                                startupinfo=startup, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=flags, env=_edge_env())
        if suspended:
            self._into_job(self._proc)
        deadline = time.monotonic() + START_TIMEOUT_S
        # the window first, within milliseconds: styled never-activating and hidden before the
        # game can lose its focus for long (a fullscreen game would minimize)
        self._hwnd = None
        while time.monotonic() < deadline and self._hwnd is None and os.name == "nt":
            self._hwnd = _find_window(self._proc.pid)
            if self._hwnd is None:
                if self._proc.poll() is not None:  # Edge started itself again (see _edge_env): that one is ours
                    again = _relaunched_edge(prof)
                    if again is not None:
                        print(f"[vídeo] o Edge se reiniciou: sigo o processo novo ({again.pid})", flush=True)
                        self._proc = again
                        if self._job is not None:
                            self._into_job(again)
                        continue
                time.sleep(0.02)
        if self._hwnd:
            print(f"[vídeo] janela do Edge achada em {time.monotonic() - (deadline - START_TIMEOUT_S):.2f}s", flush=True)
            _style_window(self._hwnd, None)
            _click_through(self._hwnd, self._through)
            self._styled = True
            self._apply(None)
            # Edge activates its new window itself ~0.35-1.2 s in, never-activating style or not
            # (traced 2026-12-03 / 12-04): the lock blocks it; the guard catches a slip
            self._guard_until = time.monotonic() + FOCUS_GUARD_S
            self._guard_cap = self._guard_until + FOCUS_GUARD_S  # never longer: the video must show
            self._guard()
        elif os.name == "nt":  # a window nobody hides would sit in the taskbar: no Edge is better
            raise RuntimeError("Edge's window was not found")
        # the empty page answers through our server (its first state post): Edge is ready
        while time.monotonic() < deadline and not self._server.state()[1]:
            self._guard_sleep(0.1)
        if not self._server.state()[1]:
            raise RuntimeError("Edge's page did not answer")
        self._linked = True
        self._measure_frame()

    def _trim(self) -> None:
        """Edge idle (no video): Windows trims every Edge process's working set (pages come back
        when a video plays). 0 % CPU either way."""
        try:
            import ctypes

            import win32job

            pids = win32job.QueryInformationJobObject(self._job, win32job.JobObjectBasicProcessIdList)
            k, ps = ctypes.windll.kernel32, ctypes.windll.psapi
            for pid in pids:
                h = k.OpenProcess(0x0400 | 0x0100, False, int(pid))  # QUERY_INFORMATION | SET_QUOTA
                if h:
                    ps.EmptyWorkingSet(h)
                    k.CloseHandle(h)
        except Exception:  # noqa: BLE001 - no job (not Windows): nothing to trim
            pass

    def _eco(self) -> None:
        """Efficiency mode for every Edge process while the video has played smoothly for
        ECO_AFTER_S (Edge starts new processes as it needs them: those too); off the moment it
        loads, buffers, pauses or stops, so loading always gets the full machine."""
        if self._job is None or os.name != "nt":
            return
        want = self._playing_since > 0 and time.monotonic() - self._playing_since >= ECO_AFTER_S
        try:
            import win32job

            pids = set(win32job.QueryInformationJobObject(self._job, win32job.JobObjectBasicProcessIdList)) if want else set()
        except Exception:  # noqa: BLE001 - the job going away with Edge
            return
        if want and pids - self._eco_pids:
            _eco_qos(pids - self._eco_pids, True)
        elif not want and self._eco_pids:
            _eco_qos(self._eco_pids, False)
        self._eco_pids = pids if want else set()

    def _set_priority(self, cls: int) -> None:
        """Every Edge process's priority, through the job. Below normal while Edge waits (its start
        and idle never take from the game); normal while a video plays (owner's test 2026-12-04: with
        the game and OBS busy, a below-normal player ran dry and stopped; at 10 of 12 cores busy a
        below-normal Edge got no time at all). Playing costs ~2-4 % of the PC either way."""
        if self._job is None or cls == self._priority:
            return
        try:
            import win32job

            info = win32job.QueryInformationJobObject(self._job, win32job.JobObjectExtendedLimitInformation)
            info["BasicLimitInformation"]["PriorityClass"] = cls
            win32job.SetInformationJobObject(self._job, win32job.JobObjectExtendedLimitInformation, info)
            self._priority = cls
        except Exception as exc:  # noqa: BLE001
            print(f"[vídeo] prioridade: {exc}", flush=True)

    def _into_job(self, proc) -> None:
        """Put the suspended Edge in the job, then let it run (it runs either way)."""
        import ctypes

        handle = int(getattr(proc, "_handle", 0) or 0)
        try:
            import win32job

            win32job.AssignProcessToJobObject(self._job, handle)
        except Exception as exc:  # noqa: BLE001 - Edge still starts, just not in the job
            print(f"[vídeo] Edge fora do job: {exc}", flush=True)
        finally:
            if handle:
                ctypes.windll.ntdll.NtResumeProcess(ctypes.c_void_p(handle))

    def _measure_frame(self) -> bool:
        """Where the page sits in Edge's window now (kept when unreadable). True when it moved."""
        if not self._hwnd or self._server is None or os.name != "nt":
            return False
        try:
            d = self._server.state()[0] or {}
            iw, ih, dpr = float(d["iw"]), float(d["ih"]), float(d["dpr"])
            frame = offsets_of(*_client_geometry(self._hwnd), (iw, ih), dpr)
        except Exception:  # noqa: BLE001
            frame = None
        if frame and frame != self._frame:
            self._frame = frame
            return True
        return False

    def _await_resize(self, before, timeout: float = 0.6) -> None:
        """After Edge's window was resized: until the page posts its new size (it posts on its
        resize event), so the frame is measured on the new size."""
        end = time.monotonic() + timeout
        while self._server is not None and time.monotonic() < end:
            d = self._server.state()[0] or {}
            if (d.get("iw"), d.get("ih")) != before:
                return
            self._server.wait_state(self._server.state()[1], max(0.0, end - time.monotonic()))

    def _apply(self, rect) -> None:
        """Hide the video, or show it on `rect` (screen pixels, inside the pane's window).
        Edge's window never comes on screen: it stays at OFFSCREEN, its page the size of
        `rect`, and Windows draws that page into the pane through a DWM thumbnail (owner's
        test 2026-12-04: Edge's window over the pane covered its top buttons with a dark
        band, a clip region could not remove it, and each move made the video flicker).
        Edge is only resized when the video's SIZE changes; moving the pane changes nothing
        here (the thumbnail sits in the pane's own window)."""
        import win32con
        import win32gui

        u, hwnd = _u32(), self._hwnd
        dest = int(self.owner_hwnd() or 0)
        if rect is None or not dest:
            self._thumb_show(None)
            if win32gui.IsWindowVisible(hwnd):  # hidden, Edge stops drawing frames nobody sees
                u.ShowWindowAsync(hwnd, win32con.SW_HIDE)
            self._placed = None
            return
        if _unminimize(hwnd):
            print("[vídeo] o Edge estava minimizado: restaurado (sem foco)", flush=True)
        for _ in range(2):  # size it, then measure where the page landed; once more if that moved
            box, keep = window_box(rect, self._frame)
            if box[2:] != self._placed or not win32gui.IsWindowVisible(hwnd):
                resized = box[2:] != self._placed
                d = (self._server.state()[0] or {}) if self._server is not None else {}
                u.SetWindowPos(hwnd, None, OFFSCREEN, OFFSCREEN, box[2], box[3],
                               win32con.SWP_NOACTIVATE | win32con.SWP_NOZORDER | win32con.SWP_SHOWWINDOW)
                self._placed = box[2:]
                if resized:
                    self._await_resize((d.get("iw"), d.get("ih")))
            if not self._measure_frame():
                break
        box, keep = window_box(rect, self._frame)
        self._thumb_show(rect, keep or (0, 0, box[2], box[3]), dest)

    def _thumb_show(self, rect, source=None, dest: int = 0) -> None:
        """The thumbnail on `rect` (screen) showing `source` (Edge's window coordinates), or hidden."""
        import ctypes
        from ctypes import wintypes

        dwm = ctypes.windll.dwmapi
        tnp = _thumb_props_type()
        if rect is None:
            if self._thumb and self._thumb_props is not None:
                hide = tnp(DWM_TNP_VISIBLE, wintypes.RECT(), wintypes.RECT(), 255, False, False)
                dwm.DwmUpdateThumbnailProperties(ctypes.c_void_p(self._thumb), ctypes.byref(hide))
            self._thumb_props = None
            return
        if self._thumb and self._thumb_pair != (dest, self._hwnd):  # the pane or Edge got a new window
            self._thumb_drop()
        if not self._thumb:
            h = ctypes.c_void_p()
            hr = dwm.DwmRegisterThumbnail(wintypes.HWND(dest), wintypes.HWND(self._hwnd), ctypes.byref(h))
            if hr != 0 or not h.value:
                print(f"[vídeo] miniatura do Windows recusada (0x{hr & 0xFFFFFFFF:08x})", flush=True)
                return
            self._thumb, self._thumb_pair, self._thumb_props = h.value, (dest, self._hwnd), None
        ox, oy = _window_origin(dest)
        x, y = rect[0] - ox, rect[1] - oy
        props = ((x, y, x + rect[2], y + rect[3]), tuple(source))
        if props == self._thumb_props:
            return
        tp = tnp(DWM_TNP_ALL, wintypes.RECT(*props[0]), wintypes.RECT(*props[1]), 255, True, False)
        hr = dwm.DwmUpdateThumbnailProperties(ctypes.c_void_p(self._thumb), ctypes.byref(tp))
        if hr == 0:
            self._thumb_props = props
        else:
            print(f"[vídeo] miniatura: 0x{hr & 0xFFFFFFFF:08x}", flush=True)
            self._thumb_drop()

    def _thumb_drop(self) -> None:
        if self._thumb:
            try:
                import ctypes

                ctypes.windll.dwmapi.DwmUnregisterThumbnail(ctypes.c_void_p(self._thumb))
            except Exception:  # noqa: BLE001
                pass
        self._thumb, self._thumb_pair, self._thumb_props = 0, (0, 0), None

    def _mouse(self, kind: str, fx: float = 0.0, fy: float = 0.0) -> None:
        """A click or move on the pane's video, posted as a Windows mouse message to Edge's page
        window (Chrome_RenderWidgetHostHWND, the page's own area) at the same fraction of it."""
        if kind == "move":
            with self._shared.lock:
                m, self._move = self._move, None
            if m is None:
                return
            fx, fy = m
        if self._thumb_props is None or not self._hwnd:  # nothing on screen: nothing to click
            return
        import ctypes
        from ctypes import wintypes

        page = _page_widget(self._hwnd)
        if not page:
            return
        u = ctypes.windll.user32
        r = wintypes.RECT()
        u.GetClientRect(wintypes.HWND(page), ctypes.byref(r))
        x = min(max(round(fx * r.right), 0), max(r.right - 1, 0))
        y = min(max(round(fy * r.bottom), 0), max(r.bottom - 1, 0))
        msg, keys = {"down": (0x0201, 0x1), "up": (0x0202, 0), "move": (0x0200, 0)}[kind]  # WM_*, MK_LBUTTON
        u.PostMessageW(wintypes.HWND(page), msg, keys, (y << 16) | x)

    def _sweep(self) -> None:
        """Edge may show another window than the one found first (owner's test 2026-12-04:
        a plain Edge window sat at the screen's top-left while the player held another
        handle). Any titled window of Edge's browser process that is not ours, visible, is
        taken over (styled, placed) when ours is gone, else hidden."""
        if self._proc is None or os.name != "nt":
            return
        try:
            import win32con
            import win32gui

            wins = _edge_windows(self._proc.pid) if self._proc.poll() is None else []
            if (self._hwnd and not win32gui.IsWindow(self._hwnd)) or self._proc.poll() is not None:
                self._hwnd = None
                if not wins:  # closed by hand (or gone): the next video starts Edge again
                    print("[vídeo] a janela do Edge sumiu: abro de novo no próximo vídeo", flush=True)
                    self._drop_edge()
                    self._set(Snapshot("idle"))
                    return
            for hwnd in wins:
                if hwnd == self._hwnd:
                    continue
                if self._hwnd is None:
                    print("[vídeo] outra janela do Edge: agora é ela a do painel", flush=True)
                    self._hwnd = hwnd
                    _style_window(hwnd, None)
                    _click_through(hwnd, self._through)
                    self._styled = True
                    self._placed = None
                    if not self._kept_hidden:
                        self._apply(self._rect)
                elif win32gui.IsWindowVisible(hwnd):
                    print("[vídeo] janela extra do Edge escondida", flush=True)
                    _u32().ShowWindowAsync(hwnd, win32con.SW_HIDE)
        except Exception as exc:  # noqa: BLE001 - a window going away mid-look
            print(f"[vídeo] sweep: {exc}", flush=True)

    def _show(self) -> None:
        """The video in the pane (or hidden) - unless Edge took the focus during its start."""
        self._sweep()
        if not self._hwnd:
            return
        try:
            import win32gui

            if not win32gui.IsWindow(self._hwnd):  # Edge closed by hand: the next video starts it again
                print("[vídeo] a janela do Edge sumiu: abro de novo no próximo vídeo", flush=True)
                self._drop_edge()
                self._set(Snapshot("idle"))
                return
        except ImportError:
            pass
        if self._kept_hidden:
            return
        self._apply(self._rect)

    def _guard(self) -> None:
        """While Edge is new, take back any foreground it grabbed (the game's) and
        keep it hidden until the start is over; then unlock and show it."""
        if time.monotonic() < self._guard_until:
            self._sweep()
            if self._hwnd and _give_focus_back(self._hwnd, self._guard_prev):
                if not self._kept_hidden:
                    print("[vídeo] o Edge pegou o foco: devolvi ao jogo (escondido até o fim da partida)",
                          flush=True)
                self._kept_hidden = True
                # Edge's hidden window can stay the foreground (nothing else takes it): the guard
                # would then go on, and the video stay hidden, forever (seen in the harness 2026-12-04)
                self._guard_until = min(max(self._guard_until, time.monotonic() + 1.0), self._guard_cap)
            return
        self._front.free()
        if self._kept_hidden:
            self._kept_hidden = False
            if self._hwnd:
                self._show()

    def _guard_sleep(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while True:
            self._guard()
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(0.015, left) if time.monotonic() < self._guard_until else left)

    def _open(self, video_id: str, start: int, autoplay: bool = True, probe: bool = False) -> None:
        self._ensure_edge()
        self._why = None
        self._revived = False
        self._stall_since = 0.0
        self._recoveries = 0
        self._recover_due = None
        self._log = [time.monotonic(), 0, 0.0, 0, 0.0]
        self._set_priority(NORMAL_PRIORITY)
        self._load(video_id, start, autoplay, probe=probe)
        self._show()
        self._opened = time.monotonic()
        self._poll()  # then _run, often while it loads: a command (pause, close) never waits for YouTube

    def _load(self, video_id: str, start: int, autoplay: bool, wait: bool = True, probe: bool = False) -> None:
        """The page loads `video_id` ("" = the empty page). With `wait`, until the new page
        answers; a page that never does (Edge hung) gets Edge started again, once."""
        assert self._server is not None
        for attempt in (1, 2):
            self._server.go(self._server.url(video_id, start, autoplay, probe))
            if not wait:
                return
            end = time.monotonic() + PAGE_ANSWER_S
            while time.monotonic() < end and not self._server.state()[1]:
                self._guard_sleep(0.05)
            if self._server.state()[1]:
                return
            if attempt == 1:
                print("[vídeo] a página do Edge não respondeu: abro o Edge de novo", flush=True)
                self._drop_edge()
                self._ensure_edge()
        raise RuntimeError("Edge's page did not answer")

    def _poll(self) -> None:
        if not self._linked or self._server is None:
            return
        vid = self.snapshot().video_id
        if not vid or self.snapshot().status in ("idle", "error", "blocked"):
            return
        d, seq = self._server.state()
        now = time.monotonic()
        if (self._server.gen, seq) != self._seen[:2]:
            self._seen = (self._server.gen, seq, now)
        elif now - self._seen[2] > PAGE_SILENT_S and self._recover_due is None:
            self._silent(vid)
            return
        if not d:
            return
        if d.get("vid", vid) != vid:  # still the page before (the empty one, the last video): not this one's state
            return
        err = d.get("error")
        if err is not None:
            blocked = isinstance(err, int) and err in EMBED_BLOCKED
            if not blocked and self._recover(vid, d):
                return
            reason = self._refused(vid) if blocked else str(err)
            if not reason:
                return  # still asking YouTube why: the pane keeps saying it loads
            # the code and the time only, never the video
            print(f"[vídeo] o YouTube não tocou (erro {err}{' ' + reason if blocked else ''}, "
                  f"aos {float(d.get('time') or 0):.0f}s)", flush=True)
            self._set(Snapshot("blocked" if blocked else "error", vid, error=reason))
            return
        if self._recover_due is not None and self._recover_due[1] == vid:
            self._recover_due = None  # the page plays again by itself: no reload
        starting = now - self._opened < START_TIMEOUT_S
        if not d.get("ready"):
            if not starting and self.snapshot().status == "starting":
                # the page never got YouTube's player (no network, most likely)
                self._set(Snapshot("error", vid, error="timeout"))
            return
        status = STATES.get(d.get("state"), "starting")
        if status in ("unstarted", "cued"):
            # loaded and waiting for Ombri to finish (opened with autoplay off) is a paused video
            # (with its player up and nothing playing for long, YouTube shows something of its own: an ad)
            status = "starting" if d.get("probe") or (starting and not d.get("hold")) else "paused"
        now = time.monotonic()
        if status == "buffering":
            self._stall_since = self._stall_since or now
        elif self._stall_since:
            stalled = now - self._stall_since
            self._stall_since = 0.0
            if stalled >= STALL_LOG_S:  # the time only, never the video
                print(f"[vídeo] carregando por {stalled:.1f}s no meio do vídeo", flush=True)
            if self._log is not None and stalled >= 0.5:
                self._log[1] += 1
                self._log[2] += stalled
        if self._recoveries and status == "playing" and float(d.get("time") or 0) > self._recover_t + RECOVER_RESET_S:
            self._recoveries = 0
        if status != "playing":
            self._playing_since = 0.0
        elif not self._playing_since:
            self._playing_since = now
        if status == "playing":
            self._refusals = 0
            self._known("plays")
        self._set(Snapshot(status, vid, float(d.get("time") or 0), float(d.get("duration") or 0),
                           accepted=d.get("accepted") is True))
        self._play_log(status, float(d.get("time") or 0), float(d.get("duration") or 0))

    def _refused(self, vid: str) -> str:
        """Why YouTube refused this video (refusal()), or "" while its answer is on the way."""
        now = time.monotonic()
        if self._why is None or self._why[0] != vid:
            got: list[str] = []
            threading.Thread(target=lambda: got.append(ask_oembed(vid)), name="video-why", daemon=True).start()
            self._why = (vid, now + REASON_WAIT_S, got)
        _, until, got = self._why
        if not got and now < until:
            return ""
        reason = refusal(got[0] if got else "", self._known(), self._refusals > 1)
        self._why = None
        if reason != "forbidden":  # (that one is about the video, not about this PC)
            self._refusals += 1
        if reason == "signin":
            self._known("wall")
        return reason

    def _silent(self, vid: str) -> None:
        """The page stopped answering in the middle of a video: Edge starts again by itself and the same
        video goes on where it was, once; a second time it is said."""
        last = self.snapshot()
        d = (self._server.state()[0] or {}) if self._server is not None else {}
        print(f"[vídeo] a página do Edge parou de responder ({self._why_silent()})", flush=True)
        if self._revived:
            self._set(Snapshot("error", vid, error="page_silent"))
            self._drop_edge()
            return
        self._revived = True
        playing = last.status in ("playing", "buffering", "starting") and not d.get("hold")
        self._set(Snapshot("starting" if playing else "paused", vid, last.time, last.duration, accepted=last.accepted))
        self._drop_edge()
        try:
            self._ensure_edge()
            self._set_priority(NORMAL_PRIORITY)
            self._load(vid, int(last.time), playing)
            self._opened = time.monotonic()
            self._show()
            print("[vídeo] abri o mesmo vídeo de novo, de onde estava", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[vídeo] de novo: {exc}", flush=True)
            self._set(Snapshot("error", vid, error="page_silent"))
            self._drop_edge()

    def _why_silent(self) -> str:
        """For overlay.log: what Edge was doing (nothing about the video)."""
        try:
            import ctypes

            import psutil

            if self._proc is None or self._proc.poll() is not None:
                return "o Edge fechou"
            kids = psutil.Process(self._proc.pid).children(recursive=True)
            pages = sum("--type=renderer" in k.cmdline() for k in kids)
            hung = bool(self._hwnd and ctypes.windll.user32.IsHungAppWindow(ctypes.c_void_p(int(self._hwnd))))
            return f"janela {'travada' if hung else 'viva'}, {pages} página(s), PC em {psutil.cpu_percent(0.2):.0f}%"
        except Exception as exc:  # noqa: BLE001
            return type(exc).__name__

    def _play_log(self, status: str, t: float, dur: float) -> None:
        """overlay.log, the times only (never the video): where the video is every minute, and at
        its end how it went - so a whole watch can be checked afterwards (stalls, reloads)."""
        lg = self._log
        if lg is None:
            return
        lg[4] = max(lg[4], t)
        now = time.monotonic()
        if status == "ended":
            print(f"[vídeo] terminou: {lg[4]:.0f}s de {dur:.0f}s, travou {lg[1]}x ({lg[2]:.1f}s), "
                  f"recarregou {lg[3]}x", flush=True)
            self._log = None
        elif status == "playing" and now - lg[0] >= 60:
            lg[0] = now
            print(f"[vídeo] tocando: {t:.0f}s de {dur:.0f}s, travou {lg[1]}x ({lg[2]:.1f}s)", flush=True)

    def _recover(self, vid: str, d: dict) -> bool:
        """The video had played and then failed: load it again where it was, playing or paused
        as it was. False for a video that never played (a real error: said to the player)."""
        if self._server is None or not self._linked:
            return False
        due = self._recover_due
        if due is None or due[1] != vid:
            last = self.snapshot()
            t = max(last.time if last.video_id == vid else 0.0, float(d.get("time") or 0))
            if t < 1 or self._recoveries >= RECOVER_MAX:
                return False
            playing = last.status in ("playing", "buffering") and not d.get("hold")
            delay = RECOVER_DELAYS_S[self._recoveries]
            self._recoveries += 1
            if self._log is not None:
                self._log[3] += 1
            print(f"[vídeo] o YouTube falhou (erro {d.get('error')}) aos {t:.0f}s: recarregando em {delay:.0f}s "
                  f"({self._recoveries}/{RECOVER_MAX})", flush=True)
            due = self._recover_due = (time.monotonic() + delay, vid, t, playing)
            # meanwhile the pane says it is loading (a playing video) or stays paused, at that second
            self._set(Snapshot("buffering" if playing else "paused", vid, t, last.duration))
        if time.monotonic() < due[0]:
            return True  # still waiting (the page keeps its error until then)
        self._recover_due = None
        _, _, t, playing = due
        self._recover_t = t
        self._stall_since = 0.0
        self._load(vid, int(t), playing, wait=False)
        return True

    def _drop_edge(self) -> None:
        self._thumb_drop()
        self._linked = False
        self._set_priority(BELOW_NORMAL_PRIORITY)  # the job outlives Edge: a new Edge starts below normal
        self._playing_since = 0.0
        self._eco_pids = set()
        self._placed = None
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.terminate()
            except Exception:  # noqa: BLE001
                pass
        self._proc = None
        self._hwnd = None
        self._styled = False
        self._kept_hidden = False
        self._front.free()

    def _quit(self) -> None:
        if self._hwnd:
            try:  # Edge closes its own window (and itself) cleanly; the job ends whatever is left
                import win32con
                import win32gui

                win32gui.PostMessage(self._hwnd, win32con.WM_CLOSE, 0, 0)
                time.sleep(0.3)
            except Exception:  # noqa: BLE001
                pass
        self._drop_edge()
        if self._server is not None:
            self._server.close()
            self._server = None
        self._set(Snapshot("idle"))
