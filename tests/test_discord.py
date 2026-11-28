"""Discord mute: the IPC protocol, the authorize/token flow, and Jarvis staying awake while muted."""

from __future__ import annotations

import json
import struct

import pytest

from jarvis import discord as dc
from jarvis.meetings import MicPause


class FakeDiscord:
    """Plays the Discord desktop app's side of the local RPC pipe."""

    def __init__(self, muted=True, refuse_token=None, updates=()):
        self.inbox = b""
        self.sent: list[dict] = []
        self.muted = muted
        self.refuse_token = refuse_token
        self.updates = list(updates)
        self.closed = False

    def _push(self, op, payload):
        body = json.dumps(payload).encode()
        self.inbox += struct.pack("<II", op, len(body)) + body

    def write(self, data: bytes):
        op, length = struct.unpack("<II", data[:8])
        msg = json.loads(data[8:8 + length])
        if op == dc.OP_PONG:
            self.pongs = getattr(self, "pongs", 0) + 1
            return
        self.sent.append(msg)
        if op == dc.OP_HANDSHAKE:
            self._push(dc.OP_FRAME, {"cmd": "DISPATCH", "evt": "READY", "data": {"v": 1}})
            return
        cmd, nonce = msg["cmd"], msg["nonce"]
        if cmd == "AUTHORIZE":
            self._push(dc.OP_FRAME, {"cmd": cmd, "nonce": nonce, "data": {"code": "CODE1"}})
        elif cmd == "AUTHENTICATE":
            if msg["args"]["access_token"] == self.refuse_token:
                self._push(dc.OP_FRAME, {"cmd": cmd, "nonce": nonce, "evt": "ERROR",
                                         "data": {"code": 4009, "message": "Invalid token"}})
            else:
                self._push(dc.OP_FRAME, {"cmd": cmd, "nonce": nonce, "data": {"user": {}}})
        elif cmd == "GET_VOICE_SETTINGS":
            self._push(dc.OP_PING, {})  # pings must be answered, and skipped
            self._push(dc.OP_FRAME, {"cmd": cmd, "nonce": nonce, "data": {"mute": self.muted, "deaf": False}})
        elif cmd == "SUBSCRIBE":
            self._push(dc.OP_FRAME, {"cmd": cmd, "nonce": nonce, "data": {"evt": msg["evt"]}})
            for m in self.updates:
                self._push(dc.OP_FRAME, {"cmd": "DISPATCH", "evt": "VOICE_SETTINGS_UPDATE",
                                         "data": {"mute": m, "deaf": False}})
            self._push(dc.OP_CLOSE, {"message": "bye"})

    def read(self, n):
        if len(self.inbox) < n:
            raise dc.DiscordError("closed")
        out, self.inbox = self.inbox[:n], self.inbox[n:]
        return out

    def close(self):
        self.closed = True


def test_first_run_authorizes_then_follows_mute(tmp_path, monkeypatch):
    posts = []

    def post(form):
        posts.append(form)
        return {"access_token": "TOKEN1", "refresh_token": "R1", "expires_in": 604800}

    monkeypatch.setattr(dc, "_post_token", post)
    fake = FakeDiscord(muted=True, updates=[False, True])
    seen = []
    dm = dc.DiscordMute("123", "secret", tmp_path / "tok.json", connect=lambda: fake)
    dm.on_change = lambda: seen.append(dm.muted)
    with pytest.raises(dc.DiscordError):  # the fake hangs up after the updates
        dm.run_once()
    assert seen == [True, False, True]
    assert posts[0]["grant_type"] == "authorization_code" and posts[0]["code"] == "CODE1"
    assert [m.get("cmd") for m in fake.sent[1:]] == ["AUTHORIZE", "AUTHENTICATE", "GET_VOICE_SETTINGS",
                                                     "SUBSCRIBE"]
    assert fake.sent[1]["args"]["scopes"] == ["rpc", "rpc.voice.read"]
    assert json.loads((tmp_path / "tok.json").read_text())["access_token"] == "TOKEN1"
    assert fake.closed and fake.pongs == 1


def test_saved_token_is_reused_and_a_refused_one_reauthorizes(tmp_path, monkeypatch):
    monkeypatch.setattr(dc, "_post_token", lambda form: {"access_token": "NEW", "expires_in": 3600})
    store = dc.TokenStore(tmp_path / "tok.json")
    store.save({"access_token": "OLD", "expires_in": 3600})
    fake = FakeDiscord()
    rpc = dc.DiscordRPC(fake, "123")
    rpc.handshake()
    dc.login(rpc, "123", "s", store)
    assert [m.get("cmd") for m in fake.sent[1:]] == ["AUTHENTICATE"]   # no popup needed

    fake = FakeDiscord(refuse_token="OLD")
    store.save({"access_token": "OLD", "expires_in": 3600})
    rpc = dc.DiscordRPC(fake, "123")
    rpc.handshake()
    dc.login(rpc, "123", "s", store)
    assert [m.get("cmd") for m in fake.sent[1:]] == ["AUTHENTICATE", "AUTHORIZE", "AUTHENTICATE"]
    assert store.load()["access_token"] == "NEW"


def test_muted_discord_does_not_pause_jarvis():
    busy = ["Discord.exe"]

    class D:
        muted = True

    p = MicPause(detector=lambda: list(busy))
    p.discord = D()
    assert p.check() is None and not p.paused       # muted in Discord: stay awake
    D.muted = False
    assert p.check() is True and p.paused           # talking on Discord: go quiet
    D.muted = None                                  # Discord watcher not connected: be safe
    assert p.check() is None and p.paused
    busy[:] = ["Zoom.exe"]
    D.muted = True
    assert p.check() is None and p.paused           # Discord mute doesn't cover Zoom
