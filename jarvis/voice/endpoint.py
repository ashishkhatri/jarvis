"""The audio interface every room implements."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import AsyncIterator

import numpy as np


class AudioEndpoint(ABC):
    """One place Jarvis can hear and speak: the PC today, a mic board in each room later.

    Contract:
    - frames() yields mono int16 numpy arrays of FRAME_SAMPLES (80 ms) at SAMPLE_RATE.
    - play() plays int16 mono audio at the given sample rate and returns when it has finished.
    - full_duplex is True when the mic can't hear the speaker: a headset, or a board with
      echo cancellation (the XVF3800). Then the mic stays live while Jarvis speaks and you
      can interrupt him with the wake word. When False, the mic is ignored while he speaks.
    - next_frame() returns the next frame; it must be safe to cancel (used while speaking).
    - stop_playback() cuts off whatever play() is playing; play() then returns early.
    """

    name: str = "room"
    full_duplex: bool = False

    async def start(self) -> None:  # open devices / connections
        pass

    async def stop(self) -> None:
        pass

    @abstractmethod
    def frames(self) -> AsyncIterator[np.ndarray]:
        ...

    @abstractmethod
    async def play(self, audio: np.ndarray, sample_rate: int) -> None:
        ...

    async def next_frame(self) -> np.ndarray:
        raise NotImplementedError

    async def stop_playback(self) -> None:
        """Stop the current play() early (barge-in)."""

    def flush(self) -> None:
        """Discard any microphone audio captured but not yet read."""

    async def set_state(self, state: str) -> None:
        """idle | listening | thinking | speaking | error. Boards light their LED ring."""
