"""Knowing who's talking. sherpa-onnx isn't installed where the tests run, so each test voice has
a fixed fingerprint (its embedding); this tests what Jarvis does with a match, not the matching."""

from datetime import date, datetime, timedelta

import numpy as np

from jarvis import people
from jarvis.voices import Voices
from test_core import make, run
from test_scheduler import CHI, at, setup

VOICE = {1000: [1, 0, 0], 2000: [0, 1, 0], 3000: [0, 0, 1]}   # Julie, the owner, a stranger
JULIE, OWNER, STRANGER = 1000, 2000, 3000


def said(who, seconds=2.0):
    return np.full(int(16000 * seconds), who, dtype=np.int16)


def listen(j):
    voices = Voices(j.memory, j.settings)
    voices.embed = lambda pcm: np.asarray(VOICE[int(pcm[0])], dtype=np.float32)
    j.brain.voices = voices
    return voices


def asked(client, words):
    """(system prompt, user message) of the request that says these words (the note-taker sends
    requests too, and the fake client's message lists grow with tool results afterwards)."""
    for r in client.requests:
        users = [m for m in r["messages"] if m["role"] == "user" and words in m["content"]]
        if users and r["messages"][0]["role"] == "system":
            return r["messages"][0]["content"], users[-1]["content"]
    raise AssertionError(f"no request said {words!r}")


def teach(j, who, name, address=""):
    ask = f"learn my voice, I'm {name}" + (f", call me {address}" if address else "")
    run(j.brain.respond(ask, session="room:office", channel="voice", audio=said(who)))
    replies = [run(j.brain.respond(f"sentence {i}", session="room:office", channel="voice", audio=said(who)))
               for i in range(3)]
    return replies


def test_learning_a_voice_by_talking(tmp_path):
    j, client = make(tmp_path, [])
    listen(j)
    replies = teach(j, JULIE, "julie", "ma'am")
    assert replies == ["Got it. 2 more.", "Got it. One more.", "Thank you, ma'am. I'll know your voice from now on."]
    assert client.requests == []                          # learning a voice is never the model's call
    assert j.memory._query("SELECT owner FROM calendars WHERE name='Julie'")[0]["owner"] == "Julie"
    assert len(j.memory._query("SELECT * FROM voice_samples WHERE person='Julie'")) == 4


def test_julie_has_her_own_calendar_memory_and_is_maam(tmp_path):
    j, client = make(tmp_path, [
        [("remember", {"text": "Julie's favourite flower is the peony", "always": True}),
         ("set_reminder", {"when": "2099-01-01T09:00", "text": "call her sister"})], "Done, ma'am.",
        "Yes, sir."])
    listen(j)
    j.memory.add_fact("The user's car is a blue hatchback")            # the owner's (outside a turn)
    teach(j, JULIE, "Julie", "ma'am")
    run(j.brain.respond("remember my favourite flower is the peony and remind me to call my sister",
                        session="room:office", channel="voice", audio=said(JULIE)))
    system, user = asked(client, "favourite flower is the peony and remind")
    assert "blue hatchback" in system                                     # she sees the owner's facts
    assert "Julie, not" in user and "\"ma'am\"" in user
    assert j.memory._query("SELECT owner FROM facts WHERE text LIKE '%peony%'")[0]["owner"] == "Julie"
    assert j.memory._query("SELECT calendar FROM events WHERE title LIKE '%sister%'")[0]["calendar"] == "Julie"
    run(j.brain.respond("what do you know about flowers?", session="web"))   # typed: the owner
    system, user = asked(client, "what do you know about flowers")
    assert "peony" not in system and "blue hatchback" in system
    assert "sister" not in user                                           # her calendar isn't on his agenda


def test_an_unknown_voice_cant_do_anything_that_needs_approval(tmp_path):
    from jarvis.events import save_event
    j, client = make(tmp_path, [[("cancel_event", {"event_id": 2})], "I can't do that for you."])
    listen(j)
    teach(j, OWNER, "Ashish")
    save_event(j.memory, title="Standup", start=datetime(2026, 12, 1, 9, 30), end=datetime(2026, 12, 1, 10, 0),
               all_day=False, tz="America/Chicago", rrule="FREQ=DAILY")
    run(j.brain.respond("delete the standup", session="room:office", channel="voice", audio=said(STRANGER)))
    results = [m["content"] for r in client.requests for m in r["messages"] if m["role"] == "tool"]
    assert any("don't recognise this voice" in c for c in results)
    assert j.memory.pending_approvals() == []
    assert "A voice you don't recognise" in asked(client, "delete the standup")[1]


def test_a_short_answer_is_the_last_speaker(tmp_path):
    j, _ = make(tmp_path, [])
    voices = listen(j)
    people.save_person(j.memory, "Julie", "ma'am")
    voices.add_sample("Julie", said(JULIE))
    assert voices.identify(said(JULIE), "room:office")[0].name == "Julie"
    who, score = voices.identify(said(STRANGER, 0.4), "room:office")      # "yes": too short to tell
    assert who.name == "Julie" and score is None
    assert not voices.identify(said(STRANGER, 0.4), "room:bedroom")[0].known  # nobody spoke there


def test_a_reminder_on_julies_calendar_is_said_to_her(tmp_path):
    j, client, sch, heard, clock = setup(tmp_path, [], at(2026, 12, 21, 9, 0))
    people.save_person(j.memory, "Julie", "ma'am")
    from jarvis.events import save_event
    save_event(j.memory, title="call her sister", start=datetime(2026, 12, 21, 9, 0), end=datetime(2026, 12, 21, 9, 0),
               all_day=False, tz="America/Chicago", kind="reminder", calendar="Julie")
    run(sch.tick())
    assert heard == ["Pardon the interruption, Julie. A reminder: call her sister."]


def test_before_any_voice_is_known_everyone_is_the_owner(tmp_path):
    j, client = make(tmp_path, [[("set_reminder", {"when": "2099-01-01T09:00", "text": "x"})], "Done, sir."])
    listen(j)
    run(j.brain.respond("remind me", session="room:office", channel="voice", audio=said(STRANGER)))
    assert "Who's speaking" not in client.requests[0]["messages"][-1]["content"]
    assert j.memory._query("SELECT calendar FROM events WHERE title='x'")[0]["calendar"] == "Ashish"


def test_each_person_has_their_own_conversation(tmp_path):
    j, client = make(tmp_path, ["Noted, ma'am.", "Yes, sir."])
    listen(j)
    teach(j, JULIE, "Julie", "ma'am")
    run(j.brain.respond("my sister's name is Priya", session="room:office", channel="voice", audio=said(JULIE)))
    run(j.brain.respond("what were we just talking about?", session="web"))
    system, user = asked(client, "what were we just talking about")
    sent = next(r["messages"] for r in client.requests if any("what were we just talking" in m["content"]
                                                                for m in r["messages"] if m["role"] == "user"))
    assert not [m for m in sent if "Priya" in m["content"]]
    tagged = j.memory._query("SELECT person FROM messages WHERE content LIKE '%Priya%'")
    assert tagged and {r["person"] for r in tagged} == {"Julie"}


def test_nobody_can_claim_a_voice_already_learned(tmp_path):
    j, client = make(tmp_path, [])
    listen(j)
    teach(j, OWNER, "Ashish")
    reply = run(j.brain.respond("learn my voice, I'm Ashish", session="room:office", channel="voice",
                                audio=said(STRANGER)))
    assert reply.startswith("I already know Ashish's voice, and this doesn't sound like Ashish")
    assert len(j.memory._query("SELECT * FROM voice_samples WHERE person='Ashish'")) == 4
    assert client.requests == []


def test_asked_without_a_name_he_asks_for_it(tmp_path):
    j, client = make(tmp_path, [])
    listen(j)
    teach(j, OWNER, "Ashish")
    ask = lambda t, who=JULIE: run(j.brain.respond(t, session="room:office", channel="voice", audio=said(who)))
    assert ask("Learn my voice.") == "Of course. What's your name?"
    assert ask("I'm Julie, call me ma'am.") == "Of course, ma'am. Say 3 sentences for me, one at a time. Anything at all."
    assert [ask(f"sentence {i}") for i in range(3)][-1] == "Thank you, ma'am. I'll know your voice from now on."
    assert ask("call me Jules") == "Of course, Jules."
    assert ask("learn my voice", OWNER).startswith("Of course, sir.")      # relearning: more samples of his
    assert client.requests == []


def test_learning_is_caught_however_its_put(tmp_path):
    # Dec 20, 10:03 PM: "Learn my voice. My name is Julie." reached the model, which refused.
    j, client = make(tmp_path, [])
    listen(j)
    teach(j, OWNER, "Ashish")
    for said_it in ["Learn my voice. My name is Julie.", "Can you recognize my voice? It's Julie.",
                    "This is Julie, learn my voice"]:
        j.brain.voices.learning.clear()
        reply = run(j.brain.respond(said_it, session="room:office", channel="voice", audio=said(JULIE)))
        assert reply.startswith("Of course, Julie. Say 3 sentences"), (said_it, reply)
    assert client.requests == []
