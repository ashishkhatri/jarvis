"""Decides when you've started and finished talking, from loudness alone.

Simple and dependency-free: track the room's background level, call it speech when a
frame is clearly louder, and call the turn finished after a stretch of quiet. Good enough
to start with; a smarter end-of-turn model can replace it later behind the same API.
"""

from __future__ import annotations

import math

import numpy as np

from . import FRAME_SECONDS


def frame_dbfs(frame: np.ndarray) -> float:
    if frame.size == 0:
        return -120.0
    rms = float(np.sqrt(np.mean(frame.astype(np.float32) ** 2)))
    return 20 * math.log10(rms / 32768.0 + 1e-9)


class Endpointer:
    def __init__(
        self,
        margin_db: float = 10.0,       # this much above background counts as speech
        min_speech_db: float = -50.0,  # and never quieter than this
        start_frames: int = 2,         # consecutive loud frames to start speech
        min_speech_seconds: float = 0.32,  # less loud audio than this in a turn = just a noise
        silence_seconds: float = 0.8,  # quiet after speech that ends a turn (Jarvis passes SPEECH_PAUSE, 1.6 s)
        long_silence_seconds: float = 1.6,  # ...and once you've been talking a while (a pause to think)
        long_after_seconds: float = 4.0,    # speech before a turn counts as long
        max_seconds: float = 60.0,     # hard cap on one utterance (20 s cut off long requests)
        voice_margin_db: float | None = None,  # set: sound this far below the speaker's own level is background
    ):
        self.margin_db = margin_db
        self.min_speech_db = min_speech_db
        self.start_frames = start_frames
        self.silence_frames = max(1, round(silence_seconds / FRAME_SECONDS))
        self.long_silence_frames = max(self.silence_frames, round(long_silence_seconds / FRAME_SECONDS))
        self.long_after_frames = round(long_after_seconds / FRAME_SECONDS)
        self.ended_by = ""   # why the last turn ended: "a pause" or "the length limit" (for the log)
        self.max_frames = round(max_seconds / FRAME_SECONDS)
        self.min_speech_frames = max(1, round(min_speech_seconds / FRAME_SECONDS))
        self.floor_db = -60.0
        # Follow the speaker's own level (room units): whoever woke it is close, a TV across the room
        # is quieter, so it counts as background and doesn't keep the turn going.
        self.voice_margin_db = voice_margin_db
        self.voice_db: float | None = None     # the speaker's level: measured, or given from their last turn
        self.reset(no_speech_timeout=5.0)

    def reset(self, no_speech_timeout: float) -> None:
        self.started = False
        self._loud_run = 0
        self._quiet_run = 0
        self._frames = 0
        self._speech_frames = 0
        self._timeout_frames = round(no_speech_timeout / FRAME_SECONDS)
        self._voice_levels: list[float] = []
        self._quiet_levels: list[float] = []
        self._last_speech = False

    @property
    def quiet_frames(self) -> int:
        """How many frames of quiet since you last made a sound (0 while you're talking, or if what
        was heard is too short to be speech: that's a noise, to be thrown away)."""
        return self._quiet_run if self.started and self._speech_frames >= self.min_speech_frames else 0

    def _is_speech(self, db: float) -> bool:
        floor = max(self.floor_db + self.margin_db, self.min_speech_db)
        if self.voice_margin_db is not None and self.voice_db is not None:
            floor = max(floor, self.voice_db - self.voice_margin_db)
            # A TV goes up and down: its louder moments are still background. Anything up to 12 dB over
            # the background's usual level (the last ~4 s of it) is too, but never closer than 4 dB
            # to the speaker's own level.
            recent = self._quiet_levels[-50:]
            if len(recent) >= 12:
                floor = max(floor, min(float(np.median(recent)) + 12.0, self.voice_db - 4.0))
        return db > floor

    def _learn_voice(self, db: float, speech: bool) -> None:
        """The speaker's level: the louder part of their first ~0.6 s of speech."""
        if self.voice_margin_db is None:
            return
        if not speech:
            self._quiet_levels.append(db)
            return
        if len(self._voice_levels) < 8:
            self._voice_levels.append(db)
            if len(self._voice_levels) == 8:
                measured = float(np.percentile(self._voice_levels, 75))
                # a follow-up keeps the louder of the two: the TV can't lower the bar
                self.voice_db = measured if self.voice_db is None else max(self.voice_db, measured)

    @property
    def background_db(self) -> float | None:
        """What counted as background during the turn (for the log)."""
        return float(np.median(self._quiet_levels)) if self._quiet_levels else None

    def track_background(self, frame: np.ndarray) -> None:
        """Call on frames heard while idle so the background level stays current."""
        db = frame_dbfs(frame)
        if not self._is_speech(db):
            self.floor_db = 0.95 * self.floor_db + 0.05 * db

    def update(self, frame: np.ndarray) -> str | None:
        """Returns 'speech_start', 'end', 'noise', 'timeout' or None.

        'noise' means a short sound that wasn't speech: the caller should discard what it
        buffered and keep listening (the no-speech timeout keeps counting).
        """
        self._frames += 1
        db = frame_dbfs(frame)
        speech = self._is_speech(db)
        if self.started or speech:
            self._learn_voice(db, speech)

        if not self.started:
            self._loud_run = self._loud_run + 1 if speech else 0
            if self._loud_run >= self.start_frames:
                self.started = True
                self._quiet_run = 0
                self._speech_frames = self._loud_run
                return "speech_start"
            if self._frames >= self._timeout_frames:
                return "timeout"
            return None

        if speech:
            # With voice gating, one loud frame in a pause (a bang, a TV spike) doesn't mean you're
            # talking again: it takes two in a row.
            if self.voice_margin_db is not None and self._quiet_run and not self._last_speech:
                self._quiet_run += 1
            else:
                self._quiet_run = 0
            self._speech_frames += 1
        else:
            self._quiet_run += 1
        self._last_speech = speech
        if self._frames >= self.max_frames:
            self.ended_by = f"the {self.max_frames * FRAME_SECONDS:.0f} s length limit"
            return "end"
        # A short command ends at a short pause; a long request gets a longer one, to think.
        needed = self.long_silence_frames if self._speech_frames >= self.long_after_frames else self.silence_frames
        if self._quiet_run >= needed:
            if self._speech_frames < self.min_speech_frames:
                # Just a click or a breath: back to waiting for real speech.
                self.started = False
                self._loud_run = 0
                self._speech_frames = 0
                return "noise" if self._frames < self._timeout_frames else "timeout"
            self.ended_by = f"a {needed * FRAME_SECONDS:.1f} s pause"
            return "end"
        return None
