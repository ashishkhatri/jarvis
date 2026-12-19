"""Silero VAD isn't installed where the tests run, so speech is faked: a frame counts as speech
when it's loud. This tests the turn logic around the detector, not Silero itself."""

import numpy as np
import pytest

from jarvis.voice import endpointer


class LoudIsSpeech:
    def __call__(self, frame: np.ndarray) -> bool:
        return float(np.sqrt(np.mean(frame.astype(np.float32) ** 2))) > 300


@pytest.fixture(autouse=True)
def _fake_speech(monkeypatch):
    monkeypatch.setattr(endpointer, "speech_detector", LoudIsSpeech)
