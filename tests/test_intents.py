"""Simple requests answered without the language model."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from jarvis.intents import fast_reply
from test_core import make, run


class S:
    timezone = "America/Chicago"
    user_name = "sir"


NOW = datetime(2026, 11, 28, 20, 30, tzinfo=ZoneInfo("America/Chicago"))


def test_time_and_date_phrasings():
    for said in ["What time is it?", "Okay, so Jarvis, what time is it?", "what's the time", "Jarvis, the time please",
                 "do you know what time it is", "time check"]:
        assert fast_reply(said, S, NOW) == "It's 8:30 PM, sir.", said
    for said in ["What day is it?", "what's the date today", "Jarvis what's today's date?"]:
        assert fast_reply(said, S, NOW) == "It's Saturday, November 28th, sir.", said


def test_anything_more_goes_to_the_model():
    for said in ["What time is my dentist?", "what time is it in Tokyo", "remind me what time it is at 5",
                 "why do you have to ask the model what time it is"]:
        assert fast_reply(said, S, NOW) is None, said


def test_brain_answers_the_time_without_calling_the_model(tmp_path):
    j, client = make(tmp_path, [])
    reply = run(j.brain.respond("what time is it?"))
    assert reply.startswith("It's ") and reply.endswith(("AM, sir.", "PM, sir."))
    assert client.requests == []                      # the model was never asked
    assert [m["content"] for m in j.memory.recent_messages("default", 5)][-1] == reply
