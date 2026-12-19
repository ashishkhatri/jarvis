"""Decides when you've started and finished talking.

Whether each 80 ms frame is speech comes from Silero VAD, the voice activity model that ships with
faster-whisper (the same one its vad_filter uses), called through faster-whisper's public
get_speech_timestamps. This file only turns "speech / not speech" into a turn: when it starts,
how long a pause ends it, and a length cap.
"""

from __future__ import annotations

import math

import numpy as np

from . import FRAME_SAMPLES, FRAME_SECONDS


def frame_dbfs(frame: np.ndarray) -> float:
    """A frame's loudness, for the logs only: it decides nothing."""
    if frame.size == 0:
        return -120.0
    rms = float(np.sqrt(np.mean(frame.astype(np.float32) ** 2)))
    return 20 * math.log10(rms / 32768.0 + 1e-9)


class SileroSpeech:
    """Is the newest frame speech? Silero VAD over the last 0.64 s, so it has context."""

    WINDOW_FRAMES = 8

    def __init__(self, threshold: float = 0.5):
        from faster_whisper.vad import VadOptions, get_speech_timestamps

        self._detect = get_speech_timestamps
        self._options = VadOptions(threshold=threshold, min_speech_duration_ms=0,
                                   min_silence_duration_ms=0, speech_pad_ms=0)
        self._recent: list[np.ndarray] = []

    def reset(self) -> None:
        self._recent = []

    def __call__(self, frame: np.ndarray) -> bool:
        self._recent = (self._recent + [frame])[-self.WINDOW_FRAMES:]
        window = np.concatenate(self._recent).astype(np.float32) / 32768.0
        spans = self._detect(window, self._options)
        newest = len(window) - FRAME_SAMPLES // 2
        return any(span["end"] > newest for span in spans)


def speech_detector():
    """What decides speech or not. Tests swap this out (they have no Silero)."""
    return SileroSpeech()


class Endpointer:
    def __init__(
        self,
        start_frames: int = 2,             # speech frames in a row to start a turn
        min_speech_seconds: float = 0.32,  # less speech than this in a turn = just a noise
        silence_seconds: float = 0.8,      # no speech after speech that ends a turn (Jarvis passes SPEECH_PAUSE, 1.6 s)
        long_silence_seconds: float = 1.6,  # ...once you've been talking a while (a pause to think)
        long_after_seconds: float = 4.0,    # speech before a turn counts as long
        max_seconds: float = 60.0,          # hard cap on one turn
        is_speech=None,
    ):
        self.is_speech = is_speech or speech_detector()
        self.start_frames = start_frames
        self.silence_frames = max(1, round(silence_seconds / FRAME_SECONDS))
        self.long_silence_frames = max(self.silence_frames, round(long_silence_seconds / FRAME_SECONDS))
        self.long_after_frames = round(long_after_seconds / FRAME_SECONDS)
        self.max_frames = round(max_seconds / FRAME_SECONDS)
        self.min_speech_frames = max(1, round(min_speech_seconds / FRAME_SECONDS))
        self.ended_by = ""   # why the last turn ended: "a pause" or "the length limit" (for the log)
        self.reset(no_speech_timeout=5.0)

    def reset(self, no_speech_timeout: float) -> None:
        self.started = False
        self._speech_run = 0
        self._quiet_run = 0
        self._frames = 0
        self._speech_frames = 0
        self._timeout_frames = round(no_speech_timeout / FRAME_SECONDS)
        if hasattr(self.is_speech, "reset"):
            self.is_speech.reset()

    @property
    def quiet_frames(self) -> int:
        """Frames without speech since you last spoke (0 while you're talking, or if what was heard
        is too short to be speech)."""
        return self._quiet_run if self.started and self._speech_frames >= self.min_speech_frames else 0

    def update(self, frame: np.ndarray) -> str | None:
        """Returns 'speech_start', 'end', 'noise', 'timeout' or None.

        'noise' means a short sound that wasn't speech: the caller should discard what it
        buffered and keep listening (the no-speech timeout keeps counting).
        """
        self._frames += 1
        speech = bool(self.is_speech(frame))

        if not self.started:
            self._speech_run = self._speech_run + 1 if speech else 0
            if self._speech_run >= self.start_frames:
                self.started = True
                self._quiet_run = 0
                self._speech_frames = self._speech_run
                return "speech_start"
            if self._frames >= self._timeout_frames:
                return "timeout"
            return None

        if speech:
            self._quiet_run = 0
            self._speech_frames += 1
        else:
            self._quiet_run += 1
        if self._frames >= self.max_frames:
            self.ended_by = f"the {self.max_frames * FRAME_SECONDS:.0f} s length limit"
            return "end"
        # A short command ends at a short pause; a long request gets a longer one, to think.
        needed = self.long_silence_frames if self._speech_frames >= self.long_after_frames else self.silence_frames
        if self._quiet_run >= needed:
            if self._speech_frames < self.min_speech_frames:
                # Just a click or a breath: back to waiting for real speech.
                self.started = False
                self._speech_run = 0
                self._speech_frames = 0
                return "noise" if self._frames < self._timeout_frames else "timeout"
            self.ended_by = f"a {needed * FRAME_SECONDS:.1f} s pause"
            return "end"
        return None
