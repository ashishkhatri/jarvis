"""One room's conversation loop: wake word -> listen -> transcribe -> think -> speak -> follow-up."""

from __future__ import annotations

import asyncio
import time
import logging
import re
from collections import deque

import numpy as np

from . import FRAME_SAMPLES, FRAME_SECONDS, SAMPLE_RATE
from .endpoint import AudioEndpoint
from .endpointer import Endpointer, frame_dbfs

# Speech-to-text starts this far into a pause, before the pause is long enough (0.8 s) to be
# sure you've finished: on the server it takes ~1.5 s, so most of it is done by the time the
# turn ends. If you carry on talking, that guess is dropped.
EARLY_STT_FRAMES = max(1, round(0.24 / FRAME_SECONDS))
from .engines import chime, phrases, with_pause

log = logging.getLogger(__name__)

IDLE, LISTENING, FOLLOWUP = "idle", "listening", "followup"

_WAKE_PREFIX = re.compile(r"^\W*((hey|hi|ok|okay)\W+)?jarvis\b\W*", re.IGNORECASE)
# Said on their own, these end the conversation: he stops listening and doesn't answer.
_DISMISS = {"never mind", "nevermind", "cancel", "stop", "that's all", "that is all", "nothing",
            "stop listening", "that's it", "that'll be all", "that will be all", "no thanks", "no thank you",
            "go to sleep", "goodbye", "bye", "thanks", "thank you", "thanks a lot", "thank you very much",
            "ok thanks", "okay thanks", "ok thank you", "okay thank you", "cool thanks", "great thanks"}


def is_dismissal(heard: str) -> bool:
    said = re.sub(r"[.!?,]", "", heard.lower()).strip()
    said = re.sub(r"^(hey )?jarvis\s+|\s+jarvis$", "", said).strip()
    return said in _DISMISS


def strip_wake_phrase(text: str) -> str:
    return _WAKE_PREFIX.sub("", text).strip()


HEARTBEAT_SECONDS = 15 * 60  # a "still here" line in the log when nothing else is happening


# Whisper invents these from silence or noise (it learned them from video subtitles).
# What speech-to-text "hears" in noise or silence: stock phrases from the subtitles it was trained on.
# Never a real request on their own, however long the recording.
HALLUCINATIONS = {"thanks for watching", "thank you for watching", "thank you so much for watching",
                  "thanks for watching and see you next time", "please subscribe", "subtitles by the amara.org community",
                  "thank you for watching and see you next time", "see you next time", "bye bye",
                  "you", "uh", "um", "hmm", "sir", "oh", "so"}


LIVE_BACKLOG_FRAMES = 25  # ~2 s of unprocessed audio while waiting = fallen behind


def is_own_echo(heard: str, said: str) -> bool:
    """Jarvis hearing himself: the words heard are nearly all from what he just said."""
    words = re.findall(r"[a-z']+", heard.lower())
    if len(words) < 2:
        return False
    spoken = set(re.findall(r"[a-z']+", said.lower()))
    return sum(w in spoken for w in words) / len(words) >= 0.8


def is_hallucination(text: str) -> bool:
    return re.sub(r"[^a-z' .]", "", text.lower()).strip(" .") in HALLUCINATIONS


class RoomSession:
    def __init__(
        self,
        endpoint: AudioEndpoint,
        brain,
        wake,
        stt,
        tts,
        listen_timeout: float = 6.0,
        followup_seconds: float = 8.0,
        preroll_seconds: float = 0.6,
        endpointer: Endpointer | None = None,
        greeting: str | None = None,
        pause=None,
    ):
        self.endpoint = endpoint
        self.brain = brain
        self.wake = wake
        self.stt = stt
        self.tts = tts
        self.listen_timeout = listen_timeout
        self.followup_seconds = followup_seconds
        self.endpointer = endpointer or Endpointer()
        self.greeting = greeting
        self.pause = pause          # meetings.MicPause: quiet while you're on a call
        self._announcements: asyncio.Queue[str] = asyncio.Queue()
        self.preroll: deque[np.ndarray] = deque(maxlen=max(1, round(preroll_seconds / FRAME_SECONDS)))
        self.state = IDLE
        self.buffer: list[np.ndarray] = []
        self.turns: list[tuple[str, str]] = []  # (heard, replied), handy for tests and logs
        self._barged = False                     # wake word heard while thinking/speaking
        self._barge_buffer: list[np.ndarray] = []
        self._replay: deque[np.ndarray] = deque()  # frames heard during an interruption, re-fed in order
        self.interruptions = 0

    @property
    def session_id(self) -> str:
        return f"room:{self.endpoint.name}"

    async def _say(self, text: str) -> None:
        await self.endpoint.set_state("speaking")
        chunks = phrases(text) or [(text, 0.0)]
        started = time.monotonic()
        if hasattr(self.endpoint, "enqueue"):  # a browser tab: it queues audio and plays it back to back
            await self._say_queued(chunks, started)
            return
        # Make the next chunk while the current one plays.
        pending = asyncio.create_task(asyncio.to_thread(self._voice, *chunks[0]))
        for i in range(len(chunks)):
            audio, rate = await pending
            if i == 0:
                log.info("[%s] text-to-speech: first sentence (%d chars) ready in %.1f s", self.endpoint.name,
                         len(chunks[0][0]), time.monotonic() - started)
            if self._barged:
                return
            if i + 1 < len(chunks):
                pending = asyncio.create_task(asyncio.to_thread(self._voice, *chunks[i + 1]))
            await self.endpoint.play(audio, rate)
            if self._barged:
                pending.cancel()
                return

    def _voice(self, words: str, pause: float):
        """Speech for one chunk, with the pause that should follow it."""
        audio, rate = self.tts.synthesize(words)
        return with_pause(audio, rate, pause), rate

    async def _say_queued(self, chunks: list[tuple[str, float]], started: float) -> None:
        """Make each chunk and send it as soon as it's ready, without waiting for the one
        before to finish playing: the tab plays them back to back, so there are no gaps from
        round trips to the phone. Then wait until it has all been played."""
        sent = []
        audio_s = making_s = 0.0
        late = 0.0  # how far speech-making fell behind playback (a gap the listener hears)
        play_until = None
        for i, (words, pause) in enumerate(chunks):
            t0 = time.monotonic()
            audio, rate = await asyncio.to_thread(self._voice, words, pause)
            now = time.monotonic()
            making_s += now - t0
            if i == 0:
                log.info("[%s] text-to-speech: first sentence (%d chars) ready in %.1f s", self.endpoint.name,
                         len(words), now - started)
                play_until = now
            elif play_until is not None and now > play_until:
                late = max(late, now - play_until)
            if self._barged:
                return
            fut = self.endpoint.enqueue(audio, rate)
            if fut is not None:
                seconds = len(audio) / rate
                audio_s += seconds
                play_until = max(play_until or now, now) + seconds
                sent.append((fut, seconds))
        if len(chunks) > 1:
            log.info("[%s] text-to-speech: %.1f s of speech made in %.1f s; longest wait between chunks %.1f s",
                     self.endpoint.name, audio_s, making_s, late)
        for fut, seconds in sent:  # played in order, so wait for each in turn
            if self._barged:
                return
            try:
                await asyncio.wait_for(asyncio.shield(fut), timeout=seconds + 4)
            except asyncio.TimeoutError:
                fut.cancel()

    # --- barge-in ---------------------------------------------------------------
    def _can_barge(self) -> bool:
        return bool(getattr(self.endpoint, "full_duplex", False))

    async def _watch_for_wake(self) -> None:
        """While Jarvis thinks or speaks, keep listening for the wake word to interrupt him."""
        self.wake.reset()
        self._barge_peak = (0.0, -120.0)  # (best wake-word score, loudest mic level) while he talked
        while True:
            frame = await self.endpoint.next_frame()
            if self._barged:
                self._barge_buffer.append(frame)  # what you say after "Hey Jarvis"
                continue
            self.preroll.append(frame)
            hit = self.wake.process(frame)
            level = 20 * np.log10(max(float(np.sqrt(np.mean(frame.astype(np.float32) ** 2))), 1.0) / 32768)
            score = float(getattr(self.wake, "last_score", 0.0))
            self._barge_peak = (max(self._barge_peak[0], score), max(self._barge_peak[1], level))
            if hit:
                await self.interrupt("the wake word")

    def wake_now(self, locked: bool = False) -> bool:
        """Start listening as if "Hey Jarvis" had been heard (the phone: a tap, or its own wake
        word). Takes effect on the next frame. False if he's already listening or busy.
        locked: the phone is locked, so for this conversation a spoken "yes" can't approve
        anything (someone near your pocket could otherwise unlock your door)."""
        if self.state != IDLE or getattr(self, "_busy", False):
            return False
        self._wake_requested = True
        self.voice_approval = not locked
        return True

    async def interrupt(self, by: str = "a tap") -> bool:
        """Stop Jarvis mid-sentence (or drop the reply he's thinking of) and listen.
        True if there was something to interrupt."""
        if not getattr(self, "_busy", False) or self._barged:
            return False
        log.info("[%s] interrupted by %s", self.endpoint.name, by)
        self._barged = True
        self.interruptions += 1
        self._barge_buffer = list(self.preroll)
        await self.endpoint.stop_playback()
        return True

    async def _with_barge_in(self, work) -> bool:
        """Run a thinking/speaking coroutine, interruptible by the wake word. True if interrupted."""
        self._barged = False
        self._barge_buffer = []
        if not self._can_barge():
            await work
            return False
        watcher = asyncio.create_task(self._watch_for_wake())
        self._busy = True
        try:
            await work
        finally:
            self._busy = False
            watcher.cancel()
            try:
                await watcher
            except asyncio.CancelledError:
                pass
            score, level = getattr(self, "_barge_peak", (0.0, -120.0))
            if not self._barged:  # to diagnose interrupting: how close did "Hey Jarvis" get?
                log.info("[%s] while busy: best wake-word score %.2f (needs %.2f), loudest mic %.0f dBFS",
                         self.endpoint.name, score, getattr(self.wake, "threshold", 0.5), level)
        return self._barged

    async def _listen_after_interrupt(self) -> None:
        """Start listening as if the wake word had just been heard, then re-feed what you said."""
        self._barged = False
        self.state = LISTENING
        frames = self._barge_buffer
        wake_at = len(self.preroll) if len(frames) >= len(self.preroll) else 0
        self.buffer = frames[:wake_at]          # the words around "Hey Jarvis"
        self._replay.extend(frames[wake_at:])   # everything after it goes through the endpointer
        self._barge_buffer = []
        self.preroll.clear()
        self.wake.reset()
        self.endpointer.reset(no_speech_timeout=self.listen_timeout)
        await self.endpoint.set_state("listening")
        await self._chime()

    def _log_heard(self, text: str, what_happened: str) -> None:
        memory = getattr(self.brain, "memory", None)
        if memory is not None and hasattr(memory, "log_heard"):
            memory.log_heard(self.session_id, text, what_happened)

    def _go_idle(self) -> None:
        self.state = IDLE
        self.voice_approval = True   # the conversation's over
        self.buffer = []
        self.preroll.clear()
        self.wake.reset()

    async def _keep_live(self) -> None:
        """If audio has piled up while waiting for the wake word (processing fell behind),
        jump to the live audio rather than working through seconds of stale sound."""
        backlog = getattr(self.endpoint, "backlog", None)
        if self.state != IDLE or not backlog or backlog() <= LIVE_BACKLOG_FRAMES:
            return
        dropped = self.endpoint.skip_to_live(keep=8)
        self.wake.reset()
        self.skipped = getattr(self, "skipped", 0) + dropped
        log.warning("[%s] fell %.1f s behind the microphone; skipped to the live audio",
                    self.endpoint.name, dropped * FRAME_SAMPLES / SAMPLE_RATE)

    def _idle_stats(self, frame) -> None:
        """Every 30 s while waiting, log the loudest sound and best wake-word score heard,
        so 'it didn't hear me' can be told apart from 'it heard me late'."""
        now = time.monotonic()
        level = frame_dbfs(frame)
        score = float(getattr(self.wake, "last_score", 0.0))
        peak_db, peak_score, since = getattr(self, "_idle_peak", (-120.0, 0.0, now))
        peak_db, peak_score = max(peak_db, level), max(peak_score, score)
        if now - since >= 30:
            frames = max(1, getattr(self, "_frames_seen", 0))
            load = getattr(self, "_busy_time", 0.0) / (frames * FRAME_SAMPLES / SAMPLE_RATE)
            log.info("[%s] waiting: loudest %.0f dBFS, background %.0f dBFS, best wake-word score %.2f (needs %.2f); "
                     "listening takes %.0f%% of real time (over 100%% means it falls behind)",
                     self.endpoint.name, peak_db, self.endpointer.floor_db, peak_score,
                     getattr(self.wake, "threshold", 0.5), load * 100)
            self._busy_time, self._frames_seen = 0.0, 0
            peak_db, peak_score, since = -120.0, 0.0, now
        self._idle_peak = (peak_db, peak_score, since)

    def _early_stt(self) -> None:
        """Start transcribing once you've been quiet a moment; drop that if you carry on."""
        early = getattr(self, "_early", None)
        quiet = getattr(self.endpointer, "quiet_frames", 0)
        if early is not None:
            buf, _, task = early
            if buf is not self.buffer or quiet < EARLY_STT_FRAMES or self.state not in (LISTENING, FOLLOWUP):
                self._early = None          # you carried on (or the turn was thrown away)
                self._early_busy = task     # it's still running: don't start another beside it
            return
        busy = getattr(self, "_early_busy", None)
        if quiet != EARLY_STT_FRAMES or not self.buffer or (busy is not None and not busy.done()):
            return
        n = len(self.buffer)
        audio = np.concatenate(self.buffer)
        task = asyncio.ensure_future(asyncio.to_thread(self.stt.transcribe, audio))
        # A dropped guess that failed is nobody's business; a used one raises in _finish_utterance.
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
        self._early = (self.buffer, n, task)

    async def _finish_utterance(self) -> None:
        early = getattr(self, "_early", None)
        self._early = None
        if early is not None and early[0] is not self.buffer:
            early = None
        audio = np.concatenate(self.buffer) if self.buffer else np.zeros(0, dtype=np.int16)
        self.buffer = []
        await self.endpoint.set_state("thinking")
        started = time.monotonic()
        # Only quiet was heard after the early start (any sound would have dropped it), so its
        # words are the whole turn's.
        text = await early[2] if early is not None else await asyncio.to_thread(self.stt.transcribe, audio)
        heard = strip_wake_phrase(text)
        ended = getattr(self.endpointer, "ended_by", "")
        log.info("[%s] speech-to-text: %.1f s of audio, done %.1f s after the turn ended%s%s", self.endpoint.name,
                 len(audio) / SAMPLE_RATE, time.monotonic() - started,
                 " (started during the pause)" if early is not None else "",
                 f" (turn ended by {ended})" if ended else "")
        if hasattr(self.endpointer, "ended_by"):
            self.endpointer.ended_by = ""
        noise = getattr(text, "dropped", "") or ""
        if heard and is_hallucination(heard):
            log.info("[%s] ignoring %r (likely a mis-hearing of background noise)", self.endpoint.name, heard)
            noise = (noise + " " + heard).strip()
            heard = ""
        if noise:
            self._log_heard(noise, "Ignored: made up from background noise | Speech-to-text produced this from "
                                   "noise, not from anything said, so it got no answer.")
        if heard and self.state == FOLLOWUP and self.turns and is_own_echo(heard, self.turns[-1][1]):
            log.info("[%s] ignoring %r (Jarvis's own voice picked up by the mic)", self.endpoint.name, heard)
            heard = ""
        log.info("[%s] heard: %r", self.endpoint.name, heard)
        if heard:
            await self._show("heard", heard)

        if not heard and self.state == FOLLOWUP:
            # Only noise in the follow-up window: keep the conversation open.
            log.info("[%s] no words, still listening", self.endpoint.name)
            self.preroll.clear()
            self.endpointer.reset(no_speech_timeout=self.followup_seconds)
            await self.endpoint.set_state("listening")
            return
        if heard and is_dismissal(heard):
            self._log_heard(heard, "Ended the conversation")
        if not heard or is_dismissal(heard):
            self._go_idle()
            await self.endpoint.set_state("idle")
            return

        async def turn() -> None:
            started = time.monotonic()
            try:
                extra = {} if getattr(self, "voice_approval", True) else {"voice_approval": False}
                reply = await self.brain.respond(heard, session=self.session_id, channel="voice",
                                                 notify=self._say, **extra)
            except Exception:
                log.exception("brain failed")
                reply = "Sorry, I can't reach my thinking at the moment."
            log.info("[%s] reply in %.1f s: %r", self.endpoint.name, time.monotonic() - started, reply)
            if not reply and not self._barged:  # never just go quiet
                reply = "Sorry, I lost my thread there. Could you ask me again?"
            self.turns.append((heard, reply))
            await self._show("reply", reply)
            if reply and not self._barged:
                await self._say(reply)

        if await self._with_barge_in(turn()):
            await self._listen_after_interrupt()
            return

        # Stay open for a follow-up without the wake word.
        self.state = FOLLOWUP
        self.buffer = []
        self.preroll.clear()
        self.endpointer.reset(no_speech_timeout=self.followup_seconds)
        await self.endpoint.set_state("listening")

    async def _show(self, kind: str, text: str) -> None:
        """Rooms with a screen (a browser tab) show what was heard and said."""
        show = getattr(self.endpoint, "show", None)
        if show is not None:
            await show(kind, text)

    async def announce(self, text: str) -> None:
        """Queue something for Jarvis to say unprompted (a reminder, a briefing).

        It's spoken as soon as the room is idle, never over a conversation in progress,
        and afterwards Jarvis listens briefly so you can reply ("thanks", "snooze that").
        """
        await self._announcements.put(text)

    async def _deliver_announcement(self) -> None:
        text = self._announcements.get_nowait()
        log.info("[%s] announcing: %r", self.endpoint.name, text)
        await self._show("announce", text)
        await self._chime()
        if await self._with_barge_in(self._say(text)):
            await self._listen_after_interrupt()
            return
        self.state = FOLLOWUP
        self.buffer = []
        self.preroll.clear()
        self.wake.reset()
        self.endpointer.reset(no_speech_timeout=self.followup_seconds)
        await self.endpoint.set_state("listening")

    async def _chime(self) -> None:
        """The 'I'm listening' sound. A browser tab queues it, so listening starts at once
        instead of waiting for the phone to confirm it played."""
        if hasattr(self.endpoint, "enqueue"):
            self.endpoint.enqueue(chime(), 16_000)
        else:
            await self.endpoint.play(chime(), 16_000)

    async def _watch_mic(self, interval: float = 2.0) -> None:
        """Go quiet while another app (a call) is using the mic; come back when it's free."""
        last_busy: list[str] = []
        last_beat = time.monotonic()
        while True:
            try:
                change = await asyncio.to_thread(self.pause.check)
            except Exception:  # never let the mic watcher die quietly
                log.exception("[%s] checking the microphone failed", self.endpoint.name)
                change = None
            busy = list(getattr(self.pause, "busy", []))
            if change is None and self.pause.paused and busy != last_busy:
                log.info("[%s] still paused: mic in use by %s", self.endpoint.name, ", ".join(busy) or "nothing")
            last_busy = busy
            if time.monotonic() - last_beat >= HEARTBEAT_SECONDS:
                last_beat = time.monotonic()
                log.info("[%s] still here: %s", self.endpoint.name,
                         f"paused ({', '.join(busy) or self.pause.reason})" if self.pause.paused else self.state.lower())
            if change is True:
                log.info("[%s] paused: you're on a call (%s)", self.endpoint.name, self.pause.reason)
                await self.endpoint.set_state("paused")
            elif change is False:
                log.info("[%s] call over; listening again", self.endpoint.name)
                self._go_idle()
                await self.endpoint.set_state("idle")
            for _ in range(int(interval / 0.25)):
                if self.pause.poked:
                    break
                await asyncio.sleep(0.25)

    async def handle_frame(self, frame: np.ndarray) -> None:
        if self.pause is not None and self.pause.paused:
            if self.state != IDLE:
                self._go_idle()
            return  # on a call: hear nothing, say nothing (announcements wait)
        if self.state == IDLE and not self._announcements.empty():
            await self._deliver_announcement()
            return
        if self.state == IDLE:
            self.preroll.append(frame)
            self.endpointer.track_background(frame)
            tapped = getattr(self, "_wake_requested", False)
            hit = tapped or self.wake.process(frame)
            self._idle_stats(frame)
            if hit:
                self._wake_requested = False
                log.info("[%s] %s", self.endpoint.name, "tapped to talk" if tapped else "wake word")
                self.state = LISTENING
                # Keep the moment before: words said in the same breath as the wake word, or
                # straight after tapping the phone's mic, before the server had started listening.
                self.buffer = list(self.preroll)
                self.endpointer.reset(no_speech_timeout=self.listen_timeout)
                await self.endpoint.set_state("listening")
                if not tapped:
                    # A tap gets no chime: the phone holds its mic back while his audio plays (so it
                    # doesn't send his voice back to him), which swallowed "when is" when people
                    # started talking straight away. The phone buzzes itself instead.
                    await self._chime()
            return

        # LISTENING or FOLLOWUP
        event = self.endpointer.update(frame)
        if self.state == LISTENING:
            self.buffer.append(frame)
        elif event == "noise":
            log.info("[%s] just a noise, still listening", self.endpoint.name)
            if self.state == FOLLOWUP:
                self.buffer = []
        elif event == "speech_start":  # FOLLOWUP: include the frames just before speech
            self.buffer = list(self.preroll) + [frame]
        elif self.endpointer.started:
            self.buffer.append(frame)
        else:
            self.preroll.append(frame)
        if event == "timeout":
            if self.state == LISTENING and self.buffer:
                # You may have said it all in one breath with the wake word. Check what we caught.
                peak = max(frame_dbfs(f) for f in self.buffer)
                log.info("[%s] no new speech after wake word (loudest %.1f dBFS); transcribing what was caught",
                         self.endpoint.name, peak)
                await self._finish_utterance()
                if self.state == FOLLOWUP:
                    return
            log.info("[%s] back to idle", self.endpoint.name)
            self._go_idle()
            await self.endpoint.set_state("idle")
        elif event == "noise":
            log.info("[%s] just a noise, still listening", self.endpoint.name)
            if self.state == FOLLOWUP:
                self.buffer = []
        elif event == "speech_start":
            log.info("[%s] speech started (background %.1f dBFS)", self.endpoint.name, self.endpointer.floor_db)
        elif event == "end":
            await self._finish_utterance()
            return
        self._early_stt()

    async def run(self) -> None:
        await self.endpoint.start()
        if self.greeting:  # spoken only once everything is loaded and listening
            await self._say(self.greeting)
        await self.endpoint.set_state("idle")
        source = self.endpoint.frames().__aiter__()
        mic_watch = asyncio.create_task(self._watch_mic()) if self.pause is not None else None
        try:
            while True:
                if self._replay:
                    frame = self._replay.popleft()
                else:
                    try:
                        frame = await source.__anext__()
                    except StopAsyncIteration:
                        break
                t0 = time.monotonic()
                await self.handle_frame(frame)
                self._busy_time = getattr(self, "_busy_time", 0.0) + time.monotonic() - t0
                self._frames_seen = getattr(self, "_frames_seen", 0) + 1
                await self._keep_live()
                await asyncio.sleep(0)  # let the web app take in more audio between frames
        finally:
            if mic_watch:
                mic_watch.cancel()
            await self.endpoint.stop()
