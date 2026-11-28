"""Calls: meeting links, Zoom app links, going quiet while the mic is in use, phone calls."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from jarvis import meetings
from jarvis.events import save_event
from jarvis.memory import Memory
from jarvis.meetings import MicPause, find_meeting_link, zoom_app_url
from jarvis.tools import ToolContext, ToolRegistry

CHI = ZoneInfo("America/Chicago")


def test_links():
    loc = "https://mmc.zoom.us/j/96436846806?pwd=abc.1"
    assert find_meeting_link("", f"Join: {loc} thanks") == loc
    assert find_meeting_link("Montag's Games, Pearland") is None
    assert zoom_app_url(loc) == "zoommtg://mmc.zoom.us/join?action=join&confno=96436846806&pwd=abc.1"
    assert zoom_app_url("https://meet.google.com/abc") is None


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def test_pause_follows_the_mic():
    busy, clock = [], Clock()
    p = MicPause(detector=lambda: list(busy), clock=clock, ignore=("Broadcast",))
    assert p.check() is None and not p.paused
    busy[:] = ["NVIDIA Broadcast.exe"]          # ignored app
    assert p.check() is None and not p.paused
    busy[:] = ["Zoom.exe"]
    assert p.check() is True and p.paused
    busy[:] = []
    assert p.check() is False and not p.paused


def test_join_stays_quiet_until_the_call_ends():
    busy, clock = [], Clock()
    p = MicPause(detector=lambda: list(busy), clock=clock)
    p.joined("Stand-up")
    clock.t = 30
    assert p.check() is None and p.paused       # Zoom still starting
    busy[:] = ["Zoom.exe"]
    p.check()
    busy[:] = []
    clock.t = 1000
    assert p.check() is False                   # call over
    p.joined("Stand-up")
    clock.t = 2000                              # never connected: give up after the grace period
    assert p.check() is False


class S:
    timezone = "America/Chicago"


def test_join_meeting_tool(tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(meetings, "open_url", opened.append)
    monkeypatch.setattr(meetings, "_zoom_installed", lambda: True)
    m = Memory(tmp_path / "j.db")
    soon = datetime.now(CHI).replace(second=0, microsecond=0, tzinfo=None) + timedelta(minutes=5)
    save_event(m, title="Stand-up", start=soon, end=soon + timedelta(minutes=30), all_day=False,
               tz="America/Chicago", location="https://x.zoom.us/j/123?pwd=p")
    reg, pause = ToolRegistry(), MicPause(detector=lambda: [])
    meetings.register_meeting_tools(reg, m, pause)
    ctx = ToolContext(memory=m, settings=S())
    out = asyncio.run(reg.get("join_meeting").run(ctx, {}))
    assert "Opened Stand-up in the Zoom app" in out and pause.paused
    assert opened == ["zoommtg://x.zoom.us/join?action=join&confno=123&pwd=p"]

