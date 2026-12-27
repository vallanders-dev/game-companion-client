"""client/net.py — ServerSession: the client's side of the real WebSocket
ask-turn protocol (the approved plan's `server/`, mirrored client-side).

One persistent connection per client run (plan decision 3): `connect()`
opens it and performs the auth handshake once; `ask()` can then be called
repeatedly, one call per F8 turn, over that same connection. Uses
`websockets.sync.client` - the same synchronous WebSocket client
`server/speech.py`'s `TtsStream` already depends on (already a project
dependency, not a new one), matching this whole client's synchronous/
threaded style (no asyncio anywhere client-side - that stays a
server-only concern, per `server/app.py`'s own docstring on why it needs
an event loop and this side doesn't).

Wire format, exactly `server/protocol.py`'s: JSON text frames for control
messages, binary frames for PNG/WAV payloads (client -> server) and
`turn_seq`-prefixed PCM (server -> client, see `unpack_audio_frame()`
duplicated here rather than imported - this package must never import
anything from `server/`, the whole point of the split).
"""
from __future__ import annotations

import json
import socket
import struct
import threading


TEXT_MAX = 500  # characters of a typed question or reply (server/session.py TEXT_MAX)
# The biggest message the server sends: a library `visual` open carries up to
# server/visual_pane.MAX_ITEMS_BYTES (3 MiB) of pictures, base64 (x4/3), plus
# their words. websockets' default (1 MiB) would drop the connection on it.
WS_MAX_MESSAGE_BYTES = 6 * 1024 * 1024
# The socket's send buffer (2026-11-26). The F8 frame goes out at the first
# spoken word, from the recording thread (EarlyFrame): with the OS default
# (64 KB on Windows) a 130-250 KB frame on a slow uplink would block that
# thread until the link drained it, and the mic would overflow. 1 MiB takes
# the frame (and the live words behind it) at once; the link drains it while
# the player talks. Linux caps it at net.core.wmem_max, still above a frame.
SEND_BUFFER_BYTES = 1 << 20


def _app_version() -> str:
    """This app's version, sent on connect so the server knows which
    testers still run an old updater (client/VERSION)."""
    from pathlib import Path
    try:
        return (Path(__file__).resolve().parent / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _exclusive(method):
    """Runs a request while holding the session's I/O lock, so the
    background keepalive (start_keepalive) never touches the connection in
    the middle of a turn."""
    def wrapper(self, *args, **kwargs):
        with self._io_lock:
            return method(self, *args, **kwargs)
    wrapper.__name__, wrapper.__doc__ = method.__name__, method.__doc__
    return wrapper


class ServerError(RuntimeError):
    """Raised on a failed connection or handshake, or a closed/broken
    connection encountered mid-call."""


class AuthError(ServerError):
    """The server rejected the token (unknown, revoked or disabled tester)
    - distinct from the server being unreachable, so the client can ask for
    a new token instead of just reporting a network problem."""


def _unpack_audio_frame(frame: bytes) -> tuple[int, bytes]:
    return struct.unpack(">I", frame[:4])[0], frame[4:]


class LiveTranscript:
    """Live words while the player talks (0.1.19, server/live_stt.py).

    Handed to listen.record_until_silence(live=...): each mic block arrives
    through feed(block, speaking). Nothing is sent until speech is first
    heard (a silent follow-up window costs nothing); then the audio so far
    and every ~100 ms after it go to the server, and the words that come back
    are kept in `text`. Single-threaded on purpose: incoming messages are
    read without waiting, right after each send, on the recording thread.
    Any failure turns it off (`ok` False) - the caller then sends the WAV as
    before. Holds the session's I/O lock from the first send to finish()."""

    CHUNK_BYTES = 3200  # 100 ms of 16 kHz s16le

    def __init__(self, session: "ServerSession", language: str = "pt") -> None:
        import uuid
        self._s = session
        self.id = "live-" + uuid.uuid4().hex[:12]
        self.language = language
        self.ok = True
        self.started = False
        self.text = ""
        self.final: str | None = None
        self.on_text = None  # called with the new text when a partial changes it (speed step 4b: a late word)
        self._early: list[bytes] = []
        self._buf = b""
        self._locked = False

    @staticmethod
    def _pcm16(block) -> bytes:
        import numpy as np
        return (np.clip(block, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()

    def _fail(self) -> None:
        self.ok = False
        self._release()

    def _release(self) -> None:
        if self._locked:
            self._locked = False
            try:
                self._s._io_lock.release()
            except RuntimeError:
                pass

    def _send(self, payload: dict) -> None:
        self._s._ws.send(json.dumps(payload))

    def _drain(self, wait: float = 0.0) -> None:
        """Reads what the server sent so far (or waits up to `wait` for the final)."""
        import time as _time
        deadline = _time.perf_counter() + wait
        while True:
            left = max(0.0, deadline - _time.perf_counter())
            try:
                raw = self._s._ws.recv(timeout=left)
            except TimeoutError:
                return
            if isinstance(raw, (bytes, bytearray)):
                continue  # a stray audio frame from a turn that just ended
            msg = json.loads(raw)
            if msg.get("id") != self.id:
                continue
            if msg.get("type") == "listen_partial":
                text = str(msg.get("text", ""))
                changed, self.text = text != self.text, text
                if changed and self.on_text is not None:
                    try:
                        self.on_text(text)
                    except Exception:  # noqa: BLE001 - a bonus, never the words
                        pass
            elif msg.get("type") == "listen_final":
                self.final = str(msg.get("text", "")) if not msg.get("error") else ""
                if self.final:
                    self.text = self.final
                return
            if wait and _time.perf_counter() >= deadline:
                return

    def feed(self, block, speaking: bool) -> None:
        if not self.ok:
            return
        pcm = self._pcm16(block)
        try:
            if not self.started:
                self._early.append(pcm)
                if not speaking:
                    self._early = self._early[-16:]  # ~0.5 s before the first word
                    return
                if self._s._ws is None or not self._s.connected():
                    self._fail()
                    return
                self._s._io_lock.acquire()
                self._locked = True
                self._send({"type": "listen_start", "id": self.id, **self._s._voice_field()})
                self.started = True
                self._buf = b"".join(self._early)
                self._early = []
            else:
                self._buf += pcm
            if len(self._buf) >= self.CHUNK_BYTES:
                import base64
                self._send({"type": "listen_audio", "id": self.id,
                            "pcm": base64.b64encode(self._buf).decode("ascii")})
                self._buf = b""
            self._drain()
            if self.final == "":  # the server gave up on it (e.g. cap reached) - the WAV goes instead
                self._fail()
        except Exception:  # noqa: BLE001 - a dead connection: the turn's own send reconnects
            self._s.close()
            self._fail()

    def open_ended(self) -> bool:
        from client.listen import ends_mid_thought
        return ends_mid_thought(self.text, self.language)

    def question_done(self) -> bool:  # speed step 3: the words read as a finished question
        from client.listen import question_done
        return question_done(self.text, self.language)

    def opener_only(self) -> bool:  # an address alone ("Ei, Ombri"): not a question yet
        from client.listen import opener_only
        return opener_only(self.text, self.language)

    def finish(self, timeout: float = 2.5) -> str | None:
        """Ends the take; the final text, or None (not started / failed -
        send the WAV)."""
        try:
            if not self.ok or not self.started:
                return None
            import base64
            if self._buf:
                self._send({"type": "listen_audio", "id": self.id,
                            "pcm": base64.b64encode(self._buf).decode("ascii")})
                self._buf = b""
            self._send({"type": "listen_end", "id": self.id})
            if self.final is None:
                self._drain(wait=timeout)
            return self.final or None
        except Exception:  # noqa: BLE001
            self._s.close()
            return None
        finally:
            self.ok = False
            self._release()


class EarlyFrame:
    """The F8 screenshot, sent ahead of the question (2026-11-26, speed step 2
    part B; server/app.py `early_frame`, "early_frame" in auth_ok.features).

    Captured at the press as before, but sent the moment the player's first
    words are heard (listen.record_until_silence(on_speech=)), under the turn
    id the question will use - so the server's 4-5 s screen read runs while
    the player talks (2-4 s) instead of starting when they stop. A silent take
    sends nothing and costs nothing. ask(early_frame=self) then says
    "early_frame": true instead of sending the picture again - unless the
    connection was remade in between (the server's read lives on the
    connection), when the picture goes with the question exactly as before.
    Never raises: a failed send just means the old path."""

    def __init__(self, session: "ServerSession", turn_id: str, game: str, frame: bytes) -> None:
        self._s = session
        self.turn_id = turn_id
        self.game = game
        self.frame = frame
        self.sent = False
        self._gen = -1  # the connection the frame went on

    def send(self) -> bool:
        """Called on the recording thread (listen.record_until_silence's
        `on_speech`): never reconnects there - a dead connection just means the
        picture goes with the question, as LiveTranscript does for its words."""
        if self.sent:
            return True
        ws = self._s._ws
        if ws is None or not self._s.connected():
            return False
        try:
            with self._s._io_lock:
                ws.send(json.dumps({"type": "early_frame", "turn_id": self.turn_id, "game": self.game}))
                ws.send(self.frame)
                self._gen = self._s._gen
            self.sent = True
        except Exception:  # noqa: BLE001 - a dead connection: the turn's own send reconnects
            self._s.close()
            self.sent = False
        return self.sent

    def usable(self) -> bool:
        """The server still holds this read: sent, and no reconnect since."""
        return self.sent and self._gen == self._s._gen

    def cancel(self) -> None:
        """The take ended with no question: the server drops the read (best effort)."""
        if not self.usable():
            return
        try:
            with self._s._io_lock:
                self._s._ws.send(json.dumps({"type": "turn_cancel", "turn_id": self.turn_id}))
        except Exception:  # noqa: BLE001 - the server's own timeout drops it then
            pass


class Speculator:
    """The answer started during the pause (speed step 4b, 2026-11-26;
    server/app.py `speculate`, "speculate" in auth_ok.features).

    Made at the press for the turn id the question will use, with the fields
    the answer depends on - what ask() will send: voice, controls, guide,
    game_context, visual, no_screen_reason, shows_cards. At the first short
    pause of the take (listen.record_until_silence(on_pause=)) send(words)
    posts the live words so far (LiveTranscript.text); sent again with other
    words (a last word landing late in the pause) it first takes the earlier
    ones back; cancel() takes them back when the player talks on. The server
    starts the search and the answer right then, speaks nothing, and the turn
    with that id uses the answer only if the final transcript is the same
    words - so ask() needs no flag, the turn id is the link, and a server
    that never heard of it (or LIVE_WORDS off: no words to send) means
    exactly today's path. At most MAX_PER_TAKE sends per take (the server's
    own cap), MIN_WORDS words each. Sent on the recording thread, like
    EarlyFrame: never reconnects there. Never raises."""

    MAX_PER_TAKE = 3
    MIN_WORDS = 2

    def __init__(self, session: "ServerSession", turn_id: str, game: str, fields: dict | None = None) -> None:
        self._s = session
        self.turn_id = turn_id
        self.game = game
        self.fields = dict(fields or {})
        self.sent = 0  # speculations this take
        self.last = ""  # the words of the one in flight ("" = none)
        self._gen = -1  # the connection it went on

    def send(self, words: str) -> bool:
        words = " ".join((words or "").split())
        if words and words == self.last:
            return True  # the same words as the one in flight (a pause twice over)
        if len(words.split()) < self.MIN_WORDS or self.sent >= self.MAX_PER_TAKE:
            return False
        ws = self._s._ws
        if ws is None or not self._s.connected():
            return False
        try:
            with self._s._io_lock:
                if self.last and self._gen == self._s._gen:
                    # other words than the ones in flight: those are nobody's now
                    ws.send(json.dumps({"type": "speculate_cancel", "turn_id": self.turn_id}))
                from client.config import load_combo

                fields = dict(self.fields)
                fields.pop("combo", None)
                if self._s.supports("combo") and load_combo():
                    fields["combo"] = True
                ws.send(json.dumps({"type": "speculate", "turn_id": self.turn_id, "game": self.game,
                                    "words": words[:500], **fields}))
                self._gen = self._s._gen
        except Exception:  # noqa: BLE001 - a dead connection: the turn's own send reconnects
            self.last = ""
            self._s.close()
            return False
        self.sent += 1
        self.last = words
        return True

    def cancel(self) -> None:
        """The words changed (the player talked on) or the take came to
        nothing: the server closes the answer it was making (best effort)."""
        if not self.last:
            return
        self.last = ""
        if self._gen != self._s._gen or not self._s.connected():
            return
        try:
            with self._s._io_lock:
                self._s._ws.send(json.dumps({"type": "speculate_cancel", "turn_id": self.turn_id}))
        except Exception:  # noqa: BLE001 - the server's own timeout drops it then
            pass


class ServerSession:
    def __init__(self, server_url: str, token: str, voice: str | None = None,
                 fallback_urls: tuple[str, ...] = ()) -> None:
        self.server_url = server_url
        # Same server under an older address (the Parça -> Ombri rename,
        # 2026-10): tried only when server_url can't be reached at all - a
        # PC whose DNS filter blocks a brand-new domain still gets in.
        self.fallback_urls = tuple(u for u in fallback_urls if u != server_url)
        self.token = token
        self.voice = voice
        self.display_name = ""
        # Today's usage as of the handshake (servers from 2026-09-29 on);
        # None when the server doesn't send it.
        self.usage: tuple[int, int] | None = None
        self.announce: dict | None = None   # the server's current announcement, if any
        self.news: list[dict] = []          # the news panel's announcements, cleaned (client/news.py)
        # What this server can do beyond the base protocol (auth_ok.features,
        # servers from 2026-10-31 on; empty for older ones). The app shows
        # "Minhas notas" only with "notes" and sends a recap turn only with
        # "recap" - an older server silently drops a turn kind it doesn't
        # know, so guessing would mean waiting for nothing.
        self.features: frozenset[str] = frozenset()
        self._ws = None
        self._gen = 0  # +1 per connection made: what an EarlyFrame was sent on
        self._io_lock = threading.RLock()  # requests vs the keepalive watcher
        self._keepalive: threading.Thread | None = None
        self._stop = threading.Event()

    # -- lifecycle ------------------------------------------------------------
    def connect(self, timeout: float = 15.0) -> str:
        """Opens the WebSocket, performs the auth handshake, returns the
        tester's display_name. Raises ServerError on `auth_error` or a
        connection failure - the caller decides whether that's fatal."""
        from websockets.sync.client import connect

        self.close()
        failure: Exception | None = None
        for url in (self.server_url, *self.fallback_urls):
            try:
                self._ws = connect(
                    url, additional_headers={"Authorization": f"Bearer {self.token}",
                                             "X-Parca-Version": _app_version()},
                    open_timeout=timeout, max_size=WS_MAX_MESSAGE_BYTES,
                )
                raw = self._ws.recv(timeout=timeout)
            except Exception as exc:  # noqa: BLE001 - connection/handshake failure, not our business which kind
                self.close()
                failure = exc
                continue
            self.server_url = url  # stick with the address that answered
            self._gen += 1
            try:  # see SEND_BUFFER_BYTES; a socket we can't reach keeps the OS default
                sock = getattr(self._ws, "socket", None)
                if sock is not None:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, SEND_BUFFER_BYTES)
            except Exception:  # noqa: BLE001
                pass
            break
        else:
            raise ServerError(f"não consegui conectar ao servidor: {failure}") from failure
        msg = json.loads(raw)
        if msg.get("type") == "auth_error":
            self.close()
            raise AuthError(f"servidor recusou o token: {msg.get('detail', '')}")
        if msg.get("type") != "auth_ok":
            self.close()
            raise ServerError(f"handshake inesperado do servidor: {msg}")
        self.display_name = str(msg.get("display_name", ""))
        if "usage_count" in msg and "daily_cap" in msg:
            self.usage = (int(msg["usage_count"]), int(msg["daily_cap"]))
        announce = msg.get("announce")
        self.announce = announce if isinstance(announce, dict) and announce.get("id") else None
        from client import news as news_rules

        self.news = news_rules.clean(msg.get("news"))
        survey = msg.get("survey")  # the personality test invite (0.1.20+)
        self.survey = survey if isinstance(survey, dict) and survey.get("id") and survey.get("code") else None
        features = msg.get("features")
        self.features = frozenset(str(f) for f in features) if isinstance(features, list) else frozenset()
        return self.display_name

    def supports(self, feature: str) -> bool:
        return feature in self.features

    def early_frame(self, turn_id: str, game: str, frame: bytes | None) -> "EarlyFrame | None":
        """The F8 frame to send at the first spoken word (EarlyFrame), or None
        when there is no picture or the server doesn't know the message."""
        if frame is None or not self.supports("early_frame"):
            return None
        return EarlyFrame(self, turn_id, game, frame)

    def speculator(self, turn_id: str, game: str, **fields) -> "Speculator | None":
        """The sender of the live words at the take's first pause (Speculator),
        or None when the server doesn't offer it ("speculate" is advertised
        only while its SPECULATE_ANSWERS is on). `fields` are what ask() will
        send with the question (controls, guide, game_context, visual,
        no_screen_reason, shows_cards); None values are left out, the guide /
        game_context / visual ones only when the server knows them."""
        if not self.supports("speculate"):
            return None
        clean = dict(self._voice_field())
        for key, value in fields.items():
            if value is None or value == "" or value is False:
                continue
            if key in ("guide", "build_guide") and not self.supports("build_guide"):
                continue
            if key == "game_context" and not self.supports("game_context"):
                continue
            if key == "visual" and not self.supports("visual"):
                continue
            if key == "mods" and not self.supports("mod_install"):
                continue
            if key == "skin" and not self.supports("skins"):
                continue
            if key == "agent" and not self.supports("agent"):
                continue
            if key == "music" and not self.supports("music"):
                continue
            clean[key] = value
        return Speculator(self, turn_id, game, clean)

    @property
    def http_base(self) -> str:
        """The REST side of the address that answered (wss://host/v1/ws ->
        https://host), for the notes endpoints."""
        url = self.server_url
        for ws_scheme, http_scheme in (("wss://", "https://"), ("ws://", "http://")):
            if url.startswith(ws_scheme):
                url = http_scheme + url[len(ws_scheme):]
                break
        return url.split("/v1/", 1)[0].rstrip("/")

    # -- my notes (docs/player_notes.md): plain REST next to the WebSocket ----
    def _rest(self, method: str, path: str, timeout: float = 10.0, body: dict | None = None) -> dict:
        import urllib.error
        import urllib.request

        headers = {"Authorization": f"Bearer {self.token}", "X-Parca-Version": _app_version()}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.http_base + path, method=method, headers=headers, data=data)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - our own server
                return json.loads(resp.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                raise AuthError("servidor recusou o token") from exc
            raise ServerError(f"servidor respondeu {exc.code}") from exc
        except Exception as exc:  # noqa: BLE001 - DNS, timeout, refused
            raise ServerError(f"não consegui falar com o servidor: {exc}") from exc

    def rate_answer(self, turn_id: str, rating: int) -> bool:
        """The chat's 👍 (1) / 👎 (-1) / taken back (0) on one answer
        (`POST /v1/feedback`): only the turn id goes, the server knows the
        answer. True when the server kept it."""
        if not self.supports("feedback"):
            return False
        return bool(self._rest("POST", "/v1/feedback", body={"turn_id": str(turn_id)[:64],
                                                            "rating": int(rating)}).get("kept"))

    def save_recap_card(self, offer_id: str) -> bool:
        """The recap card's "Sim, salva" (`POST /v1/recap/save`). True when the
        server saved it; False when the card had expired or was already used."""
        return bool(self._rest("POST", "/v1/recap/save", body={"offer_id": offer_id}).get("saved"))

    def list_games(self) -> list[str]:
        """Games with notes: curated plus this tester's own (`GET /v1/games`)."""
        games = self._rest("GET", "/v1/games").get("games", [])
        return [g for g in games if isinstance(g, str) and g.strip()]

    # -- the Build pane (server/build_guide.py, 2026-11-22): click-opens ------
    def list_build_guides(self, game: str = "", language: str = "pt") -> list[dict]:
        """The hand-made builds for `game` (`GET /v1/build_guides`): summaries
        {id, name, layers, size}. The pane's own list, for a click instead of
        "quero construir uma casa"."""
        from urllib.parse import urlencode

        query = urlencode({"game": game or "", "language": language or "pt"})
        builds = self._rest("GET", f"/v1/build_guides?{query}").get("builds", [])
        return [b for b in builds if isinstance(b, dict) and b.get("id")]

    def get_build_guide(self, guide_id: str, language: str = "pt") -> dict:
        """One build, whole (`GET /v1/build_guides/{id}`): the same body the
        `guide` message carries on `open` (build, materials_by_layer, hints)."""
        from urllib.parse import quote, urlencode

        query = urlencode({"language": language or "pt"})
        return self._rest("GET", f"/v1/build_guides/{quote(str(guide_id), safe='')}?{query}")

    def _rest_bytes(self, path: str, timeout: float, limit: int = 512 * 1024) -> bytes:
        """A small file from our own server (an icon, a screenshot): the first
        `limit` bytes of the body. The same errors as `_rest`."""
        import urllib.error
        import urllib.request

        req = urllib.request.Request(self.http_base + path, method="GET",
                                     headers={"Authorization": f"Bearer {self.token}", "X-Parca-Version": _app_version()})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - our own server
                return resp.read(limit)
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                raise AuthError("servidor recusou o token") from exc
            raise ServerError(f"servidor respondeu {exc.code}") from exc
        except Exception as exc:  # noqa: BLE001 - DNS, timeout, refused
            raise ServerError(f"não consegui falar com o servidor: {exc}") from exc

    # -- the brewing strip (server/brewing.py, 2026-11-24): the icons ---------
    def brewing_icon(self, icon_id: str, timeout: float = 4.0) -> bytes:
        """One icon of the strip (`GET /v1/brewing/icons/{id}.png`), the PNG
        bytes. The id is letters, digits and underscores only (the server
        checks it against its closed list; here it just never becomes a path)."""
        import re

        if not re.match(r"^[a-z0-9_]{1,40}$", str(icon_id or "")):
            raise ServerError("ícone inválido")
        return self._rest_bytes(f"/v1/brewing/icons/{icon_id}.png", timeout)

    # -- the Build pane's pictures (server/build_shots.py, 2026-11-24) --------
    def build_icon(self, block: str, timeout: float = 4.0) -> bytes:
        """One block's icon for the chips (`GET /v1/build_guides/icons/{block}.png`),
        the PNG bytes; `block` is the id without "minecraft:", letters, digits
        and underscores only."""
        import re

        if not re.match(r"^[a-z0-9_]{1,40}$", str(block or "")):
            raise ServerError("ícone inválido")
        return self._rest_bytes(f"/v1/build_guides/icons/{block}.png", timeout)

    def build_shot(self, guide_id: str, name: str, timeout: float = 6.0) -> bytes:
        """One real screenshot of a build (`GET /v1/build_guides/{id}/shots/{name}.jpg`):
        `layer_<n>`, `front`, `side` or `back` - the JPEG bytes."""
        import re

        if not re.match(r"^[a-z0-9_]{1,64}$", str(guide_id or "")) \
                or not re.match(r"^(front|side|back|layer_[1-9][0-9]?)$", str(name or "")):
            raise ServerError("imagem inválida")
        return self._rest_bytes(f"/v1/build_guides/{guide_id}/shots/{name}.jpg", timeout)

    def list_notes(self) -> list[dict]:
        """This tester's own notes, newest first (`GET /v1/notes`)."""
        notes = self._rest("GET", "/v1/notes").get("notes", [])
        return [n for n in notes if isinstance(n, dict) and n.get("id")]

    def delete_note(self, note_id: str) -> bool:
        """`DELETE /v1/notes/{id}`. True when removed; False when the server
        no longer had it (already gone - the same end state)."""
        from urllib.parse import quote

        try:
            self._rest("DELETE", "/v1/notes/" + quote(str(note_id), safe=""))
        except ServerError as exc:
            if "404" in str(exc):
                return False
            raise
        return True

    def connected(self) -> bool:
        """True while the WebSocket is open (the library's own pings mark a
        dead connection closed within ~40 s; a server restart closes it at
        once)."""
        ws = self._ws
        if ws is None:
            return False
        try:
            from websockets.protocol import State
            return ws.state is State.OPEN
        except Exception:  # noqa: BLE001 - unknown library shape: assume alive, requests still self-heal
            return True

    def start_keepalive(self, on_status=None, interval: float = 5.0, max_interval: float = 30.0) -> None:
        """Reconnects in the background as soon as the connection is gone
        (a deploy restarting the server, the PC waking up, a network blip),
        instead of at the player's next question - where a slow DNS lookup
        or handshake used to add many seconds to that question (14 s seen
        live, 2026-10-05, through a VPN's DNS). Never touches the connection
        while a request holds it. `on_status("ok" | "offline" | "auth")` is
        called when the state changes. Daemon thread; stop_keepalive() ends it."""
        if self._keepalive is not None:
            return
        self._stop.clear()

        def loop():
            wait, last = interval, "ok"
            while not self._stop.wait(wait):
                if not self._io_lock.acquire(blocking=False):
                    wait = interval  # a turn is using the connection right now
                    continue
                try:
                    if self.connected():
                        status, wait = "ok", interval
                    else:
                        try:
                            self.connect(timeout=10.0)
                            status, wait = "ok", interval
                        except AuthError:
                            status, wait = "auth", max_interval
                        except ServerError:
                            status, wait = "offline", min(max_interval, wait * 2)
                finally:
                    self._io_lock.release()
                if status != last and on_status is not None:
                    try:
                        on_status(status)
                    except Exception:  # noqa: BLE001 - a UI hiccup must not stop the watcher
                        pass
                last = status

        self._keepalive = threading.Thread(target=loop, name="server-keepalive", daemon=True)
        self._keepalive.start()

    def stop_keepalive(self) -> None:
        self._stop.set()
        self._keepalive = None

    def close(self) -> None:
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:  # noqa: BLE001 - best-effort teardown
                pass
            self._ws = None

    @property
    def is_connected(self) -> bool:
        return self._ws is not None

    def _send_opening(self, frames: list, after_reconnect: list | None = None) -> None:
        """Sends the opening frames of a request (turn_start / stt_request
        + its binary frames). Reconnects first if the connection is known to
        be gone, and if the send itself fails - the idle connection was
        closed under us by a server restart/deploy or a network blip - it
        reconnects and resends ONCE: nothing of this request reached the
        server, so a resend can't double anything. A connection that dies
        mid-answer is NOT retried (the server may already have done paid
        work); that one turn fails, and the next request reconnects here.
        `after_reconnect`: what to send instead once the connection had to be
        remade (a turn that counted on an EarlyFrame sends its picture again)."""
        gen = self._gen
        for attempt in (1, 2):
            if self._ws is None:
                self.connect()
            try:
                outgoing = after_reconnect if after_reconnect is not None and self._gen != gen else frames
                for index, frame in enumerate(outgoing):
                    if index == 0 and isinstance(frame, str):
                        opening = json.loads(frame)
                        if opening.get("type") == "turn_start" and opening.get("kind") == "ask":
                            from client.config import load_combo
                            opening.pop("combo", None)
                            if self.supports("combo") and load_combo():
                                opening["combo"] = True
                            frame = json.dumps(opening)
                    self._ws.send(frame)
                return
            except Exception as exc:  # noqa: BLE001 - any send failure means a dead connection
                self.close()
                if attempt == 2:
                    raise ServerError(f"conexão com o servidor perdida: {exc}") from exc

    def _voice_field(self) -> dict:
        # The voice key (client/voices.py) picks the server's voice AND the
        # conversation's language; left out when unset, so the server keeps
        # its default (Raquel, Portuguese) exactly as for older clients.
        return {"voice": self.voice} if self.voice else {}

    # -- ask turn ---------------------------------------------------------------
    @_exclusive
    def ask(
        self,
        turn_id: str,
        game: str,
        *,
        wav_bytes: bytes | None = None,
        question_text: str | None = None,
        screenshot_bytes: bytes | None = None,
        no_screen_reason: str = "",
        allow_spoilers: bool | None = None,
        cancel: threading.Event | None = None,
        on_state=None,
        on_meta=None,
        on_text=None,
        on_cards=None,
        on_detail=None,
        on_audio=None,
        on_usage=None,
        wake: bool = False,
        controls: str = "",
        record_reply=None,
        follow_up: bool = False,
        live_id: str | None = None,
        play_history: dict | None = None,
        only_if_report: bool = False,
        play_history_unasked: bool = False,
        guide: dict | None = None,
        on_guide=None,
        text_only: bool = False,
        game_context: dict | None = None,
        visual: dict | None = None,
        on_visual=None,
        mods: dict | None = None,
        on_mods=None,
        skin: dict | None = None,
        on_skin=None,
        agent: bool = False,
        music: dict | None = None,
        on_music=None,
        on_combo=None,
        early_frame: "EarlyFrame | None" = None,
    ) -> dict:
        """One ask-turn, start to finish - blocks until `turn_result`
        arrives (or the connection breaks). `wav_bytes` is the real path
        (server-side Scribe STT); `question_text` is for a typed question
        (this app's own "digite a pergunta" fallback has always existed -
        there is no reason to round-trip already-known text through STT,
        this isn't just a test convenience here). Exactly one of the two
        should be given.

        `cancel`: a `threading.Event` the caller's OWN barge-in watcher
        (a separate thread polling the trigger, same design as the
        single-process app's `BargeInWatcher`) can set to fire
        `turn_cancel` - checked between reads, at most one poll-interval
        of latency, which is fine (this message is documented as
        latency-tolerant; the real, sub-100ms interrupt is the caller's
        own local `AudioOut.interrupt()`, called directly by the barge-in
        watcher, not through this method at all).

        Callbacks fire synchronously, on the calling thread, as each
        message arrives - `on_audio(pcm, turn_seq)` is where the caller
        writes to its own `AudioOut`.
        `record_reply` (0.1.19): F8 pressed for a NOTE - the server asks "save
        it?" inside this turn, and this records the spoken yes/no exactly as
        remember() does (on the "ouvindo" state). `follow_up`: the audio came
        from the follow-up window (no key pressed) - the server drops speech
        that isn't meant for Ombri.
        `guide` (2026-11-22, the Build pane; server/build_guide.py): what the
        pane shows - {"id", "layer"} with a build open, {"list": True} while it
        lists the builds, {} when closed - sent only when the server advertises
        "build_guide"; `on_guide(body)` gets the server's `guide` message (the
        pane's next state) when a command landed.
        `game_context` (2026-11-24, client/game_context.py): {"edition", "version",
        "language"} of the running game, read by code - three short values, null
        when unknown, never a path; sent only when the server advertises
        "game_context", and only for a game the app has a reader for.
        `visual` (2026-11-24, the in-game pane, client/gui/game_pane.py): what
        the pane shows - open, kind, index/count, pinned, title, the query and
        style words of the pictures, the guide - sent only when the server
        advertises "visual"; `on_visual(body)` gets the server's `visual`
        message (pictures for the pane, or a command on it).
        `music` (2026-12-11, client/music.py): {"active"} - this app can control
        the player's music - sent only when the server advertises "music";
        `on_music(body)` does the action a `music` message asks for and returns
        the `music_result` message to send back.
        `early_frame` (2026-11-26, EarlyFrame): this turn's picture already went
        to the server at the first spoken word - the turn says so instead of
        sending it again; if the connection was remade since (or the send had
        failed), `screenshot_bytes` goes with the question as always.
        """
        msg: dict = {
            "type": "turn_start", "turn_id": turn_id, "kind": "ask", "game": game,
            "has_screenshot": screenshot_bytes is not None, "has_audio": wav_bytes is not None,
            **self._voice_field(),
        }
        with_picture: list | None = None  # the same opening with the picture, for a reconnect
        if early_frame is not None and early_frame.usable() and screenshot_bytes is not None:
            msg["early_frame"] = True  # the server holds this turn's read (its id matches)
            msg["has_screenshot"] = False
        if question_text is not None:
            msg["question_text"] = question_text
        if text_only:
            # typed in the PC chat: answered in text, nothing spoken (only when
            # the server advertises "text_only"; docs/chat_redesign.md)
            msg["text_only"] = True
        if allow_spoilers is not None:
            msg["allow_spoilers"] = allow_spoilers
        if wake:
            msg["wake"] = True  # audio starts with "Ei, Ombri" (client/voice_commands.py)
        if controls:
            msg["controls"] = controls  # keyboard / xbox / playstation / switch / controller
        if record_reply is not None:
            msg["can_confirm"] = True
        if follow_up:
            msg["follow_up"] = True
        if on_cards is not None:
            msg["shows_cards"] = True  # the server runs its cards search only for an app that shows them
        if no_screen_reason and screenshot_bytes is None:
            # why this question has no picture, so the answer can say it out loud
            # ("fora_do_jogo" = the game was not in the foreground; see
            # client/main.py `_capture_for_turn()` and server/companion.NO_SCREEN_LINES)
            msg["no_screen_reason"] = no_screen_reason
        if live_id:
            msg["live_id"] = live_id  # heard live (LiveTranscript): the server has the words, no WAV needed
        if only_if_report:
            msg["only_if_report"] = True  # no game open: answer only a morning report
        if play_history:
            msg["play_history"] = play_history  # for the morning report; see client/play_history.py
        if play_history_unasked:
            msg["play_history_unasked"] = True  # a morning report asks first
        if self.supports("share_questions"):
            from client.config import load_share_questions

            if load_share_questions():
                msg["share_question"] = True  # the player ticked it: kept with no id (server/anon_questions.py)
        if self.supports("combo"):
            from client.config import load_combo
            if load_combo():
                msg["combo"] = True
        if guide is not None and self.supports("build_guide"):
            msg["guide"] = guide  # the Build pane's state; the server stays stateless about it
        if game_context is not None and self.supports("game_context"):
            msg["game_context"] = game_context  # edition / version / the game's language, by code
        if visual is not None and self.supports("visual"):
            msg["visual"] = visual  # the in-game pane's state; the server stays stateless about it
        if mods is not None and self.supports("mod_install"):
            msg["mods"] = mods  # a Minecraft install plan on screen (client/mod_install.py), the launcher kind
        if skin is not None and self.supports("skins"):
            msg["skin"] = skin  # {"active"}: a skin Ombri drew is on screen (client/skin_save.py)
        if agent and self.supports("agent"):
            msg["agent"] = True  # this app runs level-3 tasks (client/agent_session.py): a lag / crash complaint starts one
        if music is not None and on_music is not None and self.supports("music"):
            msg["music"] = music  # {"active"}: music open on this PC (client/music.py)
        frames: list = [json.dumps(msg)]
        if screenshot_bytes is not None and not msg.get("early_frame"):
            frames.append(screenshot_bytes)
        if wav_bytes is not None:
            frames.append(wav_bytes)
        if msg.get("early_frame"):
            # the connection remade under us: the server's early read is gone with it
            again = {**msg, "has_screenshot": True}
            again.pop("early_frame")
            with_picture = [json.dumps(again), screenshot_bytes] + ([wav_bytes] if wav_bytes is not None else [])
        self._send_opening(frames, with_picture)

        return self._pump(turn_id, cancel, on_state, on_meta, on_text, on_audio, on_usage, record_reply,
                          on_cards=on_cards, on_guide=on_guide, on_visual=on_visual, on_mods=on_mods, on_skin=on_skin,
                          on_detail=on_detail, on_music=on_music, on_combo=on_combo)

    def _pump(self, turn_id: str, cancel, on_state, on_meta, on_text, on_audio, on_usage,
              record_reply=None, on_cards=None, on_guide=None, on_visual=None, on_mods=None, on_skin=None,
              on_detail=None, on_music=None, on_combo=None) -> dict:
        cancel_sent = False
        while True:
            if cancel is not None and cancel.is_set() and not cancel_sent:
                cancel_sent = True
                try:
                    self._ws.send(json.dumps({"type": "turn_cancel", "turn_id": turn_id}))
                except Exception:  # noqa: BLE001 - dead connection: the recv below reports it
                    pass
            try:
                raw = self._ws.recv(timeout=0.05)
            except TimeoutError:
                continue
            except Exception as exc:  # noqa: BLE001 - connection dropped mid-turn
                self.close()  # the next request reconnects
                raise ServerError(f"conexão caiu durante o turno: {exc}") from exc

            if isinstance(raw, (bytes, bytearray)):
                if on_audio is not None:
                    turn_seq, pcm = _unpack_audio_frame(raw)
                    on_audio(pcm, turn_seq)
                continue

            data = json.loads(raw)
            mtype = data.get("type")
            if mtype == "combo_state" and self.supports("combo") and isinstance(data.get("on"), bool):
                from client.config import save_combo
                save_combo(data["on"])
                if on_combo is not None:
                    on_combo(data["on"])
            elif mtype == "turn_state":
                if on_state is not None:
                    on_state(data["state"])
                if on_detail is not None and isinstance(data.get("detail"), str) and data["detail"]:
                    on_detail(data["detail"])  # what the wait is ("skin_draw"): the chat's work phrases
                if data["state"] == "ouvindo" and record_reply is not None:
                    # F8 pressed for a note: the server's "save it?" has been
                    # spoken - record the yes/no and send it (see remember()).
                    self._send_reply(turn_id, record_reply())
            elif mtype == "turn_meta" and on_meta is not None:
                on_meta(data["question"], data["scene"])
            elif mtype == "turn_text" and on_text is not None:
                on_text(data["text"])
            elif mtype == "turn_cards" and on_cards is not None:
                # links under the answer (server/cards.py), for the Chat view
                on_cards(data.get("cards") if isinstance(data.get("cards"), list) else [])
            elif mtype == "usage_update" and on_usage is not None:
                on_usage(data["count"], data["cap"])
            elif mtype == "guide" and on_guide is not None:
                # the Build pane's next state (server/build_guide.py), before the spoken line
                on_guide({k: v for k, v in data.items() if k != "type"})
            elif mtype == "visual" and on_visual is not None:
                # pictures for the in-game pane, or a command on it (client/gui/game_pane.py)
                on_visual({k: v for k, v in data.items() if k != "type"})
            elif mtype == "mods" and on_mods is not None:
                # a Minecraft install: a plan / choices to show, or "install" / "cancel" (client/mod_install.py)
                on_mods({k: v for k, v in data.items() if k not in ("type", "turn_id")})
            elif mtype == "skin" and on_skin is not None:
                # a Minecraft skin Ombri drew (op "show"), or "save" (server/skins.py)
                on_skin({k: v for k, v in data.items() if k not in ("type", "turn_id")})
            elif mtype == "music" and on_music is not None:
                # an action on the player's music, done now; the server waits for how it went
                if cancel is not None and cancel.is_set():
                    continue  # interrupted: nothing is done
                # off this loop (up to ACTION_TIMEOUT): the socket keeps being read, and an F8
                # press still sends turn_cancel meanwhile (PR #48 review)
                threading.Thread(target=self._music_action, args=(self._ws, on_music, data),
                                 name="music-action", daemon=True).start()
            elif mtype == "turn_result":
                return data
            # anything else (a stray note_prompt/stt_result meant for a
            # different flow): ignored here - this is the ask-turn pump only.

    @staticmethod
    def _music_action(ws, on_music, data: dict) -> None:
        try:
            reply = on_music(data)
        except Exception:  # noqa: BLE001 - result_message never raises; the server's wait says "failed"
            return
        try:
            ws.send(json.dumps(reply))  # the sync client's send may run beside recv
        except Exception:  # noqa: BLE001 - dead connection: the pump's recv reports it
            pass

    # -- F6 remember-note (multi-round) --------------------------------------
    @_exclusive
    def remember(
        self,
        turn_id: str,
        game: str,
        note_wav: bytes | None,
        *,
        screenshot_bytes: bytes | None = None,
        record_reply,
        live_id: str | None = None,
        cancel: threading.Event | None = None,
        on_state=None,
        on_audio=None,
        on_usage=None,
        note_text: str | None = None,
        text_only: bool = True,
        on_text=None,
    ) -> dict:
        """The F6 flow: send the dictated note, then answer the server's
        confirm-ask (and, once, its re-ask) by RECORDING a fresh reply each
        time - `record_reply()` is a zero-arg callable the caller supplies
        (its own mic-recording primitive) that returns WAV bytes or `None`
        for a genuine empty capture. Called once per `note_prompt`, at most
        twice (the server's own one-re-ask rule).

        The protocol has no dedicated "prompt audio finished" message -
        `on_state("ouvindo")` IS that signal (see `server/session.py`'s
        `run_remember_turn()`: it pushes exactly this state right after
        sending the prompt's audio, specifically so a real client knows
        when to stop playing and start listening) - `record_reply()` is
        called at that point, not merely on seeing `note_prompt` itself
        (which arrives before the prompt's own audio has even finished
        streaming).
        """
        msg = {
            "type": "turn_start", "turn_id": turn_id, "kind": "remember", "game": game,
            "has_screenshot": screenshot_bytes is not None, "has_audio": note_wav is not None,
            **self._voice_field(),
        }
        if live_id:
            msg["live_id"] = live_id
        if note_text is not None:
            # the note in words, no audio (needs "text_only" in auth_ok.features):
            # typed in the chat, or heard by the player's own ears
            msg["question_text"] = note_text[:TEXT_MAX]
        if text_only:
            # nothing spoken by the server: the "save it?" comes as `turn_text`
            # (`on_text`) - shown above the chat's buttons, or read by the
            # player's own voice; the yes/no is typed (str) or recorded as usual
            msg["text_only"] = True
        frames: list = [json.dumps(msg)]
        if screenshot_bytes is not None:
            frames.append(screenshot_bytes)
        if note_wav is not None:
            frames.append(note_wav)
        self._send_opening(frames)
        return self._confirm_rounds(turn_id, record_reply, cancel, on_state, on_audio, on_usage, on_text)

    @_exclusive
    def recap(
        self,
        turn_id: str,
        game: str,
        *,
        record_reply,
        cancel: threading.Event | None = None,
        on_state=None,
        on_audio=None,
        on_usage=None,
        card: bool = False,
    ) -> dict:
        """The end-of-session recap (docs/player_notes.md, piece B/C): tells
        the server the game is gone; the server either answers at once with
        `recap_nothing` (nothing in the session memory) or runs the same
        confirm rounds as F6 - its offer plays, `on_state("ouvindo")` is the
        cue to `record_reply()`, a clear yes saves. Only call when
        `supports("recap")`: an older server never answers this kind."""
        msg = {"type": "turn_start", "turn_id": turn_id, "kind": "recap", "game": game, **self._voice_field()}
        if card:
            # "recap_card" (2026-11-12): the server answers `recap_card` with the
            # card's text and an offer_id, nothing spoken; no round to record.
            msg["card"] = True
        self._send_opening([json.dumps(msg)])
        return self._confirm_rounds(turn_id, record_reply, cancel, on_state, on_audio, on_usage)

    def _send_reply(self, turn_id: str, reply) -> None:
        """A confirm round's answer: WAV bytes (spoken), a str (typed in the chat:
        "reply_text", needs "text_only" in auth_ok.features) or None (nothing heard)."""
        msg: dict = {"type": "turn_continue", "turn_id": turn_id}
        if isinstance(reply, str):
            msg.update(has_audio=False, reply_text=reply[:TEXT_MAX])
            reply = None
        else:
            msg["has_audio"] = bool(reply)
        try:
            self._ws.send(json.dumps(msg))
            if reply:
                self._ws.send(reply)
        except Exception as exc:  # noqa: BLE001
            self.close()
            raise ServerError(f"conexão caiu durante o turno: {exc}") from exc

    def _confirm_rounds(self, turn_id: str, record_reply, cancel, on_state, on_audio, on_usage,
                        on_text=None) -> dict:
        """The multi-round half shared by `remember()` and `recap()`: play
        what the server sends, record a reply at each `ouvindo`, return the
        `turn_result`."""
        cancel_sent = False
        while True:
            if cancel is not None and cancel.is_set() and not cancel_sent:
                cancel_sent = True
                try:
                    self._ws.send(json.dumps({"type": "turn_cancel", "turn_id": turn_id}))
                except Exception:  # noqa: BLE001 - dead connection: the recv below reports it
                    pass
            try:
                raw = self._ws.recv(timeout=0.05)
            except TimeoutError:
                continue
            except Exception as exc:  # noqa: BLE001
                self.close()  # the next request reconnects
                raise ServerError(f"conexão caiu durante o turno: {exc}") from exc

            if isinstance(raw, (bytes, bytearray)):
                if on_audio is not None:
                    turn_seq, pcm = _unpack_audio_frame(raw)
                    on_audio(pcm, turn_seq)
                continue

            data = json.loads(raw)
            mtype = data.get("type")
            if mtype == "turn_state":
                if on_state is not None:
                    on_state(data["state"])
                if data["state"] == "ouvindo":
                    self._send_reply(turn_id, record_reply())
            elif mtype == "usage_update" and on_usage is not None:
                on_usage(data["count"], data["cap"])
            elif mtype == "turn_text" and on_text is not None:
                on_text(str(data.get("text") or ""))
            elif mtype == "turn_result":
                return data
            # "note_prompt" itself carries no actionable info beyond what
            # `on_state("ouvindo")` already triggers off of - not handled
            # separately here (a caller wanting the note_text/reask flag to
            # show on an overlay can still watch for it via a lower-level
            # loop later; this method keeps the common path simple).

    # -- voice game-detection fallback -------------------------------------
    @_exclusive
    def stt_request(self, wav_bytes: bytes, timeout: float = 30.0) -> tuple[str, str | None]:
        """The voice game-detection fallback's one-shot RPC (see the
        approved plan and `server/session.py`'s `run_stt_request()`) -
        transcribe `wav_bytes`, nothing else. `capture.resolve_spoken_game()`
        does the actual matching against known games, entirely locally,
        exactly as it already does in the single-process app - this
        method only replaces the local Scribe call with a network one.
        Returns `(text, error)`, same contract as the server function."""
        request_id = f"stt-{id(wav_bytes)}-{threading.get_ident()}"
        self._send_opening([json.dumps({"type": "stt_request", "request_id": request_id, "has_audio": True,
                                        **self._voice_field()}),
                            wav_bytes])
        while True:
            try:
                raw = self._ws.recv(timeout=timeout)
            except Exception as exc:  # noqa: BLE001
                self.close()  # the next request reconnects
                raise ServerError(f"conexão caiu durante a transcrição: {exc}") from exc
            if isinstance(raw, (bytes, bytearray)):
                continue  # not expected here, ignore defensively
            data = json.loads(raw)
            if data.get("type") == "stt_result" and data.get("request_id") == request_id:
                return data.get("text", ""), data.get("error")
