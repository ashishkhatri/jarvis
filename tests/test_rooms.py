"""Hands-free browser rooms: audio in over HTTP, events out over SSE, announcements spoken."""

from __future__ import annotations

import asyncio
import json

import numpy as np

from jarvis.rooms import BrowserRoom, RoomHub
from test_core import make
from test_voice import FakeSTT, FakeTTS, FakeWake, loud, quiet, wake_frame


def pcm(frames) -> bytes:
    return np.concatenate(frames).astype(np.int16).tobytes()


async def collect(room, stop_when, timeout=5.0):
    """Read the room's SSE stream, auto-acknowledging played audio, until stop_when(events)."""
    events = []

    async def reader():
        async for chunk in room.events():
            if chunk.startswith("data: "):
                ev = json.loads(chunk[6:])
                events.append(ev)
                if ev["type"] == "audio":
                    room.played(ev["id"])
                if stop_when(events):
                    return
    await asyncio.wait_for(reader(), timeout)
    return events


def test_feed_splits_into_frames_across_posts():
    async def go():
        room = BrowserRoom("t")
        data = pcm(loud(3))
        room.feed(data[:1000])
        room.feed(data[1000:])
        return room._frames.qsize()
    assert asyncio.run(go()) == 3


def test_a_tab_is_a_full_room(tmp_path):
    j, _ = make(tmp_path, ["It's half past three, sir."])
    tts = FakeTTS()
    hub = RoomHub(j, make_wake=FakeWake, make_stt_tts=lambda: (FakeSTT(["is it teatime"]), tts))

    async def go():
        room = await hub.connect("tab1")
        waiter = asyncio.create_task(collect(room, lambda evs: any(e["type"] == "reply" for e in evs)
                                             and any(e["type"] == "audio" for e in evs[-2:])))
        await asyncio.sleep(0.2)                       # engines load, session starts
        assert hub.audio("tab1", pcm([wake_frame()] + loud(8) + quiet(14)))
        events = await waiter
        await hub.disconnect("tab1", room)
        return events

    events = asyncio.run(go())
    kinds = [e["type"] for e in events]
    assert kinds[0] == "hello" and "state" in kinds
    assert {"type": "heard", "text": "is it teatime"} in events
    assert {"type": "reply", "text": "It's half past three, sir."} in events
    assert any(e["type"] == "audio" and e["wav"] for e in events)
    assert "It's half past three, sir." in tts.spoken
    assert hub.rooms == {} and not hub.audio("tab1", b"\0\0")


def test_announcements_reach_open_tabs(tmp_path):
    j, _ = make(tmp_path, [])
    hub = RoomHub(j, make_wake=FakeWake, make_stt_tts=lambda: (FakeSTT([]), FakeTTS()))

    async def go():
        assert await hub.announce("nobody listening") == 0
        room = await hub.connect("tab1")
        await asyncio.sleep(0.2)
        assert await hub.announce("Pardon me, sir. Dentist in 10 minutes.") == 1
        waiter = asyncio.create_task(collect(room, lambda evs: sum(e["type"] == "audio" for e in evs) >= 2))
        for _ in range(10):                            # the room speaks when idle, on the next frames
            hub.audio("tab1", pcm(quiet(2)))
            await asyncio.sleep(0.05)
        events = await waiter
        await hub.disconnect("tab1", room)
        return events

    events = asyncio.run(go())
    assert {"type": "announce", "text": "Pardon me, sir. Dentist in 10 minutes."} in events


def test_reconnecting_replaces_the_old_tab(tmp_path):
    j, _ = make(tmp_path, [])
    hub = RoomHub(j, make_wake=FakeWake, make_stt_tts=lambda: (FakeSTT([]), FakeTTS()))

    async def go():
        first = await hub.connect("tab1")
        await asyncio.sleep(0.1)
        second = await hub.connect("tab1")
        await asyncio.sleep(0.1)
        state = (first.closed, second.closed, len(hub.rooms))
        await hub.disconnect("tab1", first)            # a stale disconnect must not close the new one
        state2 = (second.closed, len(hub.rooms))
        await hub.disconnect("tab1", second)
        return state, state2
    assert asyncio.run(go()) == ((True, False, 1), (False, 1))


def test_a_dead_microphone_is_reported_to_the_tab(monkeypatch):
    import numpy as np
    import jarvis.rooms as rooms_mod
    clock = [1000.0]
    monkeypatch.setattr(rooms_mod.time, "monotonic", lambda: clock[0])
    room = rooms_mod.BrowserRoom("r1")
    sent = []
    room.send = sent.append
    zeros = np.zeros(5120, dtype=np.int16).tobytes()
    for _ in range(20):                       # 0.32 s of digital silence each, ~6 s in all
        room.feed(zeros)
        clock[0] += 0.32
    assert len(sent) == 1 and "microphone is sending silence" in sent[0]["text"]
    quiet_room = (np.random.default_rng(1).integers(-30, 30, 5120)).astype(np.int16).tobytes()
    for _ in range(20):                       # a real (quiet) mic never trips it
        room.feed(quiet_room)
        clock[0] += 0.32
    assert len(sent) == 1


def test_sentences_are_sent_back_to_back_without_waiting_for_each_to_play(tmp_path):
    j, _ = make(tmp_path, ["First, sir. Second thing. And the third."])
    tts = FakeTTS()
    hub = RoomHub(j, make_wake=FakeWake, make_stt_tts=lambda: (FakeSTT(["tell me three things"]), tts))

    async def go():
        room = await hub.connect("tab1")
        waiter = asyncio.create_task(collect(room, lambda evs: sum(e["type"] == "audio" for e in evs) >= 3))
        await asyncio.sleep(0.2)
        assert hub.audio("tab1", pcm([wake_frame()] + loud(8) + quiet(14)))
        events = await asyncio.wait_for(waiter, 2)   # nobody acknowledges playback: no 4 s waits between
        await hub.disconnect("tab1", room)
        return events

    events = asyncio.run(go())
    assert sum(e["type"] == "audio" for e in events) >= 3


def test_padding_silence_is_trimmed():
    import numpy as np
    from jarvis.voice.engines import trim_silence
    rate = 24_000
    audio = np.concatenate([np.zeros(rate), np.full(rate, 0.5), np.zeros(rate)]).astype(np.float32)
    out = trim_silence(audio, rate)
    assert abs(len(out) / rate - 1.11) < 0.01   # 0.05 s lead-in + speech + 0.06 s (pauses are added per phrase)


def test_tapping_the_button_interrupts_him(tmp_path):
    j, _ = make(tmp_path, ["A long answer, sir. With more. And more still."])
    class SlowTTS(FakeTTS):  # each sentence takes a moment to make, so he's still talking
        def synthesize(self, text):
            import time as _t
            _t.sleep(0.3)
            return super().synthesize(text)

    hub = RoomHub(j, make_wake=FakeWake, make_stt_tts=lambda: (FakeSTT(["tell me everything"]), SlowTTS()))

    async def go():
        room = await hub.connect("tab1")
        await asyncio.sleep(0.2)
        assert not await hub.interrupt("tab1")              # nothing to interrupt yet
        talking = asyncio.create_task(collect(room, lambda evs: any(e.get("state") == "speaking" for e in evs)))
        hub.audio("tab1", pcm([wake_frame()] + loud(8) + quiet(14)))
        await asyncio.wait_for(talking, 2)
        assert await hub.interrupt("tab1")
        after = await asyncio.wait_for(collect(room, lambda evs: any(e.get("state") == "listening" for e in evs)), 2)
        await hub.disconnect("tab1", room)
        return after

    after = asyncio.run(go())
    assert any(e.get("state") == "listening" for e in after)


def test_stale_audio_is_skipped_when_behind():
    import numpy as np
    room = BrowserRoom("t")
    room.feed(np.zeros(1280 * 40, dtype=np.int16).tobytes())
    assert room.backlog() == 40
    assert room.skip_to_live(keep=8) == 32 and room.backlog() == 8
