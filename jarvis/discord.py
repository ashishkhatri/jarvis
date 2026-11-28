"""Discord mute state, so Jarvis stays awake while you're muted in a voice channel.

Discord keeps the microphone open the whole time you're in a voice channel, muted or not, so
Windows reports it as "using the microphone" and Jarvis would go quiet. This connects to the
Discord desktop app on the same PC (its local RPC pipe) and reads your mute/deafen state.

One-time setup:
  1. discord.com/developers -> New Application ("Jarvis"). Copy the Client ID and Client
     Secret into .env as DISCORD_CLIENT_ID and DISCORD_CLIENT_SECRET.
  2. In the app's OAuth2 page, add the redirect http://localhost (Discord wants one on file).
  3. The first time Jarvis connects, Discord asks you to authorize it. The token is saved in
     data/discord_token.json and refreshed automatically.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

log = logging.getLogger(__name__)

OP_HANDSHAKE, OP_FRAME, OP_CLOSE, OP_PING, OP_PONG = 0, 1, 2, 3, 4
SCOPES = ["rpc", "rpc.voice.read"]
REDIRECT_URI = "http://localhost"
TOKEN_URL = "https://discord.com/api/oauth2/token"
RETRY_SECONDS = 15


class DiscordError(Exception):
    pass


# --- transport -----------------------------------------------------------------------
class PipeConnection:
    """Discord's local IPC: a named pipe on Windows, a Unix socket elsewhere."""

    def __init__(self):
        self._f = None
        self._sock = None
        last = None
        for i in range(10):
            try:
                if sys.platform == "win32":
                    self._f = open(rf"\\?\pipe\discord-ipc-{i}", "r+b", buffering=0)
                else:
                    base = os.environ.get("XDG_RUNTIME_DIR") or os.environ.get("TMPDIR") or "/tmp"
                    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    s.connect(os.path.join(base, f"discord-ipc-{i}"))
                    self._sock = s
                return
            except OSError as exc:
                last = exc
        raise DiscordError(f"Discord isn't running (no IPC pipe): {last}")

    def write(self, data: bytes) -> None:
        if self._f:
            self._f.write(data)
        else:
            self._sock.sendall(data)

    def read(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self._f.read(n - len(buf)) if self._f else self._sock.recv(n - len(buf))
            if not chunk:
                raise DiscordError("Discord closed the connection")
            buf += chunk
        return buf

    def close(self) -> None:
        for c in (self._f, self._sock):
            try:
                if c:
                    c.close()
            except OSError:
                pass


# --- RPC client ------------------------------------------------------------------------
class DiscordRPC:
    def __init__(self, conn, client_id: str):
        self.conn = conn
        self.client_id = client_id

    def send(self, op: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.conn.write(struct.pack("<II", op, len(body)) + body)

    def recv(self) -> tuple[int, dict]:
        op, length = struct.unpack("<II", self.conn.read(8))
        data = json.loads(self.conn.read(length).decode()) if length else {}
        if op == OP_PING:
            self.send(OP_PONG, data)
            return self.recv()
        if op == OP_CLOSE:
            raise DiscordError(f"Discord closed the connection: {data.get('message', data)}")
        return op, data

    def handshake(self) -> dict:
        self.send(OP_HANDSHAKE, {"v": 1, "client_id": self.client_id})
        _, ready = self.recv()
        if ready.get("evt") != "READY":
            raise DiscordError(f"Unexpected handshake reply: {ready}")
        return ready

    def command(self, cmd: str, args: dict | None = None, evt: str | None = None) -> dict:
        nonce = str(uuid.uuid4())
        msg = {"cmd": cmd, "args": args or {}, "nonce": nonce}
        if evt:
            msg["evt"] = evt
        self.send(OP_FRAME, msg)
        while True:
            _, reply = self.recv()
            if reply.get("nonce") != nonce:
                continue  # an event that arrived meanwhile
            if reply.get("evt") == "ERROR":
                raise DiscordError(f"{cmd} failed: {reply.get('data', {}).get('message', reply)}")
            return reply.get("data") or {}


# --- tokens ------------------------------------------------------------------------------
def _post_token(form: dict) -> dict:
    req = urllib.request.Request(
        TOKEN_URL, data=urllib.parse.urlencode(form).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "Jarvis (local, 1.0)"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 - fixed https URL
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as exc:
        raise DiscordError(f"Discord token request failed: {exc.code} {exc.read().decode()[:200]}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise DiscordError(f"Couldn't reach Discord to get a token: {exc}") from exc


class TokenStore:
    def __init__(self, path: Path):
        self.path = Path(path)

    def load(self) -> dict | None:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return None

    def save(self, tok: dict) -> None:
        tok = dict(tok)
        tok["expires_at"] = time.time() + float(tok.get("expires_in", 0))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(tok))

    def clear(self) -> None:
        try:
            self.path.unlink()
        except OSError:
            pass


def login(rpc: DiscordRPC, client_id: str, secret: str, store: TokenStore, post=None) -> dict:
    """AUTHENTICATE with a saved token, refreshing it or asking the user to authorize as needed."""
    post = post or _post_token
    tok = store.load()
    if tok and tok.get("expires_at", 0) < time.time() + 60 and tok.get("refresh_token"):
        try:
            tok = post({"client_id": client_id, "client_secret": secret, "grant_type": "refresh_token",
                        "refresh_token": tok["refresh_token"]})
            store.save(tok)
        except DiscordError as exc:
            log.warning("Couldn't refresh the Discord token (%s); asking again", exc)
            tok = None
    if tok:
        try:
            return rpc.command("AUTHENTICATE", {"access_token": tok["access_token"]})
        except DiscordError as exc:
            log.warning("Saved Discord token was refused (%s); asking again", exc)
            store.clear()
    log.info("Asking Discord to authorize Jarvis: look for the popup in Discord")
    code = rpc.command("AUTHORIZE", {"client_id": client_id, "scopes": SCOPES})["code"]
    tok = post({"client_id": client_id, "client_secret": secret, "grant_type": "authorization_code",
                "code": code, "redirect_uri": REDIRECT_URI})
    store.save(tok)
    return rpc.command("AUTHENTICATE", {"access_token": tok["access_token"]})


# --- the watcher Jarvis uses ------------------------------------------------------------
class DiscordMute:
    """Background thread keeping `muted` current. None = unknown (Discord closed or not set up)."""

    def __init__(self, client_id: str, secret: str, token_path: Path, on_change=None,
                 connect=PipeConnection):
        self.client_id, self.secret = client_id, secret
        self.store = TokenStore(token_path)
        self.on_change = on_change
        self.connect = connect
        self.muted: bool | None = None
        self.status = "starting"
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="discord-mute", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _set(self, muted: bool | None) -> None:
        if muted != self.muted:
            self.muted = muted
            log.info("Discord: %s", {True: "muted", False: "unmuted", None: "not connected"}[muted])
            if self.on_change:
                self.on_change()

    @staticmethod
    def _is_muted(settings: dict) -> bool:
        return bool(settings.get("mute") or settings.get("deaf"))

    def run_once(self) -> None:
        """Connect, authenticate and follow mute changes until the connection drops."""
        conn = self.connect()
        try:
            rpc = DiscordRPC(conn, self.client_id)
            rpc.handshake()
            login(rpc, self.client_id, self.secret, self.store)
            self._set(self._is_muted(rpc.command("GET_VOICE_SETTINGS")))
            rpc.command("SUBSCRIBE", evt="VOICE_SETTINGS_UPDATE")
            self.status = "connected"
            while not self._stop.is_set():
                _, msg = rpc.recv()
                if msg.get("evt") == "VOICE_SETTINGS_UPDATE":
                    self._set(self._is_muted(msg.get("data") or {}))
        finally:
            conn.close()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except DiscordError as exc:
                self.status = str(exc)
                log.debug("Discord: %s", exc)
            except Exception as exc:  # never let this take Jarvis down
                self.status = f"error: {exc}"
                log.warning("Discord watcher error: %s", exc)
            self._set(None)
            self._stop.wait(RETRY_SECONDS)


def make_discord_mute(settings, on_change=None) -> DiscordMute | None:
    if not (settings.discord_client_id and settings.discord_client_secret):
        return None
    return DiscordMute(settings.discord_client_id, settings.discord_client_secret,
                       Path(settings.data_dir) / "discord_token.json", on_change)
