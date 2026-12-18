"""Hands-free rooms in the browser: any open Jarvis tab can be a room.

The tab streams its microphone to the server (16 kHz, 16-bit, in small POSTs) and listens on
a Server-Sent Events stream for what to play and show. On the server each tab gets its own
RoomSession, exactly like the PC microphone or a room board: wake word, listening, follow-ups,
interruptions and announcements all work the same way.

Plain HTTP both ways (no WebSockets), so it passes through Cloudflare and Nginx Proxy Manager
without any special settings. The browser's own echo cancellation keeps Jarvis from hearing
himself, so you can interrupt him with "Hey Jarvis".
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import threading
import time

import numpy as np

from .voice import FRAME_SAMPLES
from .voice.endpoint import AudioEndpoint
from .voice.endpointer import Endpointer

log = logging.getLogger(__name__)
HEARTBEAT_SECONDS = 15


class BrowserRoom(AudioEndpoint):
    full_duplex = True  # the browser cancels Jarvis's own voice from the mic

    def __init__(self, rid: str):
        self.name = "web"
        self.rid = rid
        self._frames: asyncio.Queue = asyncio.Queue(maxsize=500)
        self._events: asyncio.Queue = asyncio.Queue()
        self._pending: dict[int, asyncio.Future] = {}
        self._next_id = 0
        self._leftover = np.zeros(0, dtype=np.int16)
        self.closed = False
        self.last_audio = time.monotonic()
        self._silent_since: float | None = None   # when the mic started sending pure zeros
        self._warned_at = 0.0

    # -- audio in --------------------------------------------------------------------
    def feed(self, data: bytes) -> None:
        if self.closed or not data:
            return
        self.last_audio = time.monotonic()
        chunk = np.frombuffer(data[: len(data) // 2 * 2], dtype=np.int16)
        self._check_dead_mic(chunk)
        samples = np.concatenate([self._leftover, chunk])
        whole = len(samples) // FRAME_SAMPLES * FRAME_SAMPLES
        self._leftover = samples[whole:].copy()
        for i in range(0, whole, FRAME_SAMPLES):
            try:
                self._frames.put_nowait(samples[i:i + FRAME_SAMPLES].copy())
            except asyncio.QueueFull:
                break  # the room fell behind: drop rather than build up delay

    def note_delay(self, delay: float, mic_gap: float = 0.0, upload: float = 0.0) -> None:
        """Track how late audio arrives from the tab, and the longest gap between deliveries;
        log both at most every 30 s. Long gaps with a healthy main loop mean the hold-up is
        between the tab and the server (browser, Cloudflare, proxy, network)."""
        now = time.monotonic()
        last = getattr(self, "_last_post", None)
        self._last_post = now
        if last is not None:
            self.worst_gap = max(getattr(self, "worst_gap", 0.0), now - last)
        self.worst_delay = max(getattr(self, "worst_delay", 0.0), delay)
        self.worst_mic = max(getattr(self, "worst_mic", 0.0), mic_gap)
        self.worst_upload = max(getattr(self, "worst_upload", 0.0), upload)
        if now - getattr(self, "_delay_logged", 0.0) >= 30:
            self._delay_logged = now
            log_fn = log.warning if self.worst_delay > 1.5 else log.info
            # mic gap: the phone's microphone stopped giving audio; upload: one send took this long
            log_fn("Room %s: audio arriving up to %.1f s after it was recorded; longest gap between "
                   "deliveries %.1f s; on the phone: mic stalled up to %.1f s, slowest upload %.1f s (last 30 s)",
                   self.rid, self.worst_delay, getattr(self, "worst_gap", 0.0), self.worst_mic, self.worst_upload)
            self.worst_delay = self.worst_gap = self.worst_mic = self.worst_upload = 0.0

    def _check_dead_mic(self, chunk: np.ndarray) -> None:
        """A real microphone is never perfectly silent. Pure zeros for a while means the browser
        has muted it (tab in the background, screen off, another app holding the mic)."""
        now = time.monotonic()
        if chunk.size and int(np.abs(chunk).max()) == 0:
            self._silent_since = self._silent_since or now
            if now - self._silent_since > 4 and now - self._warned_at > 60:
                self._warned_at = now
                log.warning("Room %s: the microphone is sending pure silence", self.rid)
                self.send({"type": "error", "text": "Your microphone is sending silence, so I can't hear you. Keep "
                           "this tab open and the screen on, and check no other app (Discord, Zoom, a game) is "
                           "using the mic."})
        else:
            self._silent_since = None

    async def frames(self):
        while True:
            frame = await self._frames.get()
            if frame is None:
                return
            yield frame

    def backlog(self) -> int:
        """Frames received but not yet processed."""
        return self._frames.qsize()

    def skip_to_live(self, keep: int) -> int:
        """Drop all but the newest `keep` waiting frames (stale audio is no use for the wake
        word). Returns how many were dropped."""
        waiting = []
        while not self._frames.empty():
            f = self._frames.get_nowait()
            if f is None:  # closing: leave the marker in place
                waiting.append(f)
                break
            waiting.append(f)
        closing = waiting and waiting[-1] is None
        frames = [f for f in waiting if f is not None]
        dropped = max(0, len(frames) - keep)
        for f in frames[dropped:] + ([None] if closing else []):
            self._frames.put_nowait(f)
        return dropped

    async def next_frame(self):
        frame = await self._frames.get()
        if frame is None:  # closing: let frames() see it too
            self._frames.put_nowait(None)
            await asyncio.sleep(3600)
        return frame

    def flush(self) -> None:
        while not self._frames.empty():
            try:
                self._frames.get_nowait()
            except asyncio.QueueEmpty:
                break

    # -- out to the tab ----------------------------------------------------------------
    def send(self, event: dict) -> None:
        if not self.closed:
            self._events.put_nowait(event)

    async def events(self):
        """The SSE stream for this tab."""
        yield f"data: {json.dumps({'type': 'hello'})}\n\n"
        while not self.closed:
            try:
                event = await asyncio.wait_for(self._events.get(), HEARTBEAT_SECONDS)
            except asyncio.TimeoutError:
                yield ": ping\n\n"
                continue
            if event is None:
                break
            yield f"data: {json.dumps(event)}\n\n"

    def enqueue(self, audio, sample_rate: int) -> asyncio.Future | None:
        """Send audio to the tab now; it plays after anything already queued there, with no gap.
        Returns a future that's done when the tab says it finished (or was cut off)."""
        from .web import wav_bytes

        if self.closed or audio is None or len(audio) == 0:
            return None
        self._next_id += 1
        pid = self._next_id
        fut = asyncio.get_running_loop().create_future()
        fut.add_done_callback(lambda _f, pid=pid: self._pending.pop(pid, None))
        self._pending[pid] = fut
        self.send({"type": "audio", "id": pid,
                   "wav": base64.b64encode(wav_bytes(np.asarray(audio, dtype=np.int16), sample_rate)).decode()})
        return fut

    async def play(self, audio, sample_rate: int) -> None:
        fut = self.enqueue(audio, sample_rate)
        if fut is None:
            return
        try:  # wait until the tab says it finished playing (or was cut off)
            await asyncio.wait_for(asyncio.shield(fut), timeout=len(audio) / sample_rate + 4)
        except asyncio.TimeoutError:
            fut.cancel()

    def played(self, pid) -> None:
        fut = self._pending.get(pid)
        if fut and not fut.done():
            fut.set_result(True)

    async def stop_playback(self) -> None:
        self.send({"type": "stop"})
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_result(False)

    async def set_state(self, state: str) -> None:
        self.send({"type": "state", "state": state})

    async def show(self, kind: str, text: str) -> None:
        self.send({"type": kind, "text": text})

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._frames.put_nowait(None)
        self._events.put_nowait(None)
        for fut in self._pending.values():
            if not fut.done():
                fut.set_result(False)


class LockedEngine:
    """Shares one speech engine between rooms, one request at a time."""

    def __init__(self, engine):
        self.engine = engine
        self._lock = threading.Lock()

    def __getattr__(self, name):
        attr = getattr(self.engine, name)
        if not callable(attr):
            return attr

        def call(*args, **kwargs):
            with self._lock:
                return attr(*args, **kwargs)
        return call


class RoomHub:
    """Keeps a RoomSession running for every open hands-free tab."""

    def __init__(self, jarvis, make_wake=None, make_stt_tts=None):
        self.j = jarvis
        self._make_wake = make_wake
        self._make_stt_tts = make_stt_tts
        self._stt = self._tts = None
        self._engine_lock = asyncio.Lock()
        self.rooms: dict[str, tuple[BrowserRoom, object, asyncio.Task]] = {}

    async def speech(self):
        """The shared speech-to-text and voice engines (loaded on first use)."""
        async with self._engine_lock:
            if self._stt is None:
                if self._make_stt_tts:
                    stt, tts = await asyncio.to_thread(self._make_stt_tts)
                else:
                    from .voice.engines import Transcriber, make_speaker

                    s = self.j.settings
                    stt, tts = await asyncio.to_thread(
                        lambda: (Transcriber(s.stt_model, s.stt_device, s.stt_compute), make_speaker(s)))
                if hasattr(stt, "vocabulary"):
                    stt.vocabulary = self.j.memory.vocabulary  # spell known names right ("Nela", "Tiger's")
                self._stt, self._tts = LockedEngine(stt), LockedEngine(tts)
        return self._stt, self._tts

    async def _engines(self):
        stt, tts = await self.speech()
        if self._make_wake:
            wake = self._make_wake()
        else:
            from .voice.engines import WakeWordDetector

            s = self.j.settings
            wake = await asyncio.to_thread(WakeWordDetector, s.wake_model, s.wake_threshold)
        return wake, stt, tts

    async def voice_clip(self, text: str) -> bytes | None:
        """George saying `text`, as WAV bytes (for push notifications)."""
        from .voice.engines import speakable
        from .web import wav_bytes

        try:
            _, tts = await self.speech()
            audio, rate = await asyncio.to_thread(tts.synthesize, speakable(text))
            return wav_bytes(np.asarray(audio, dtype=np.int16), rate) if len(audio) else None
        except Exception as exc:
            log.warning("Couldn't make a voice clip: %s", exc)
            return None

    async def connect(self, rid: str) -> BrowserRoom:
        from .voice.session import RoomSession

        old = self.rooms.pop(rid, None)
        if old:
            old[0].close()
            old[2].cancel()
        room = BrowserRoom(rid)
        room.send({"type": "state", "state": "loading"})

        async def run():
            try:
                wake, stt, tts = await self._engines()
                s = self.j.settings
                session = RoomSession(room, self.j.brain, wake, stt, tts, followup_seconds=s.followup_seconds,
                                      endpointer=Endpointer(silence_seconds=s.speech_pause,
                                                            long_silence_seconds=s.speech_pause + 0.8))
                self.rooms[rid] = (room, session, task)
                log.info("Hands-free tab connected (%d open)", len(self.rooms))
                await room.set_state("idle")
                await session.run()
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                log.exception("hands-free room failed")
                room.send({"type": "error", "text": f"Hands-free mode stopped: {exc}"})

        task = asyncio.create_task(run())
        self.rooms[rid] = (room, None, task)
        return room

    async def disconnect(self, rid: str, room: BrowserRoom) -> None:
        current = self.rooms.get(rid)
        if current and current[0] is room:
            self.rooms.pop(rid, None)
            current[2].cancel()
            log.info("Hands-free tab closed (%d open)", len(self.rooms))
        room.close()

    def audio(self, rid: str, data: bytes, delay: float | None = None,
              mic_gap: float = 0.0, upload: float = 0.0) -> bool:
        current = self.rooms.get(rid)
        if not current:
            return False
        room = current[0]
        room.feed(data)
        if delay is not None:
            room.note_delay(delay, mic_gap, upload)
        return True

    def listen(self, rid: str, locked: bool = False) -> bool:
        """Tap to talk: start listening in this room without the wake word. locked: the phone
        is locked, so spoken approvals aren't taken in this conversation."""
        current = self.rooms.get(rid)
        return bool(current and current[1] is not None and current[1].wake_now(locked=locked))

    async def interrupt(self, rid: str) -> bool:
        """The tab's button was tapped while Jarvis was thinking or talking."""
        current = self.rooms.get(rid)
        return bool(current and current[1] is not None and await current[1].interrupt())

    def played(self, rid: str, pid) -> None:
        current = self.rooms.get(rid)
        if current:
            current[0].played(pid)

    async def announce(self, text: str) -> int:
        """Speak an announcement in every open hands-free tab. Returns how many."""
        n = 0
        for room, session, _ in list(self.rooms.values()):
            if session is not None and not room.closed:
                await session.announce(text)
                n += 1
        return n
