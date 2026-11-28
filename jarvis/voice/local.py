"""PC microphone and speakers as a room (via the sounddevice library)."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import AsyncIterator

import numpy as np

from . import FRAME_SAMPLES, SAMPLE_RATE
from .endpoint import AudioEndpoint

log = logging.getLogger(__name__)

# After playback ends, ignore the mic this long so the room's echo isn't heard as speech.
ECHO_TAIL_SECONDS = 0.35


def list_devices() -> str:
    import sounddevice as sd

    return str(sd.query_devices())


class LocalEndpoint(AudioEndpoint):
    def __init__(self, name: str = "pc", input_device=None, output_device=None, barge_in: bool = False):
        self.name = name
        # barge_in: keep the mic live while speaking so the wake word can interrupt.
        # Right for a headset; with open speakers Jarvis may hear himself.
        self.full_duplex = barge_in
        self.input_device = input_device
        self.output_device = output_device
        self._queue: asyncio.Queue[np.ndarray] = asyncio.Queue(maxsize=200)
        self._stream = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._muted_until = 0.0
        self._speaking = False

    def _callback(self, indata, frames, time_info, status) -> None:  # runs on the audio thread
        if status:
            log.debug("input status: %s", status)
        if not self.full_duplex and (self._speaking or time.monotonic() < self._muted_until):
            return
        frame = indata[:, 0].copy()
        try:
            self._loop.call_soon_threadsafe(self._put, frame)
        except RuntimeError:
            pass  # loop closed during shutdown

    def _put(self, frame: np.ndarray) -> None:
        if self._queue.full():
            self._queue.get_nowait()  # drop the oldest rather than fall behind
        self._queue.put_nowait(frame)

    async def start(self) -> None:
        import sounddevice as sd

        self._loop = asyncio.get_running_loop()
        self._stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="int16",
            blocksize=FRAME_SAMPLES,
            device=self.input_device,
            callback=self._callback,
        )
        self._stream.start()
        log.info("PC microphone open (%s)", self._stream.device)

    async def stop(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None

    async def frames(self) -> AsyncIterator[np.ndarray]:
        while True:
            yield await self._queue.get()

    async def next_frame(self) -> np.ndarray:
        return await self._queue.get()

    async def stop_playback(self) -> None:
        import sounddevice as sd

        if self._speaking:
            sd.stop()

    def flush(self) -> None:
        while not self._queue.empty():
            self._queue.get_nowait()

    async def play(self, audio: np.ndarray, sample_rate: int) -> None:
        import sounddevice as sd

        if audio.size == 0:
            return
        self._speaking = True
        try:
            await asyncio.to_thread(self._play_blocking, sd, audio, sample_rate)
        finally:
            self._speaking = False
            if not self.full_duplex:
                self._muted_until = time.monotonic() + ECHO_TAIL_SECONDS
                self.flush()

    def _play_blocking(self, sd, audio: np.ndarray, sample_rate: int) -> None:
        sd.play(audio, samplerate=sample_rate, device=self.output_device, blocking=True)

    async def set_state(self, state: str) -> None:
        log.info("[%s] %s", self.name, state)
