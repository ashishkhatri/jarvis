import asyncio
from dataclasses import replace

from jarvis.trace import show


def test_model_calls_are_recorded_and_shown(tmp_path):
    from test_core import make
    j, client = make(tmp_path, ["It's sunny, sir."])
    j.brain.settings = replace(j.brain.settings, llm_trace=True)
    asyncio.run(j.brain.respond("what's the weather like?", channel="voice"))
    path = j.brain.settings.data_dir / "llm-trace.jsonl"
    text = show(path)
    assert "USER:" in text and "what's the weather like?" in text
    assert "--> MODEL SAYS: It's sunny, sir." in text
    assert "system prompt" in text


def test_no_trace_yet(tmp_path):
    assert "No trace yet" in show(tmp_path / "none.jsonl")
