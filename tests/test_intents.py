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
        assert fast_reply(said, S, now=NOW) == "It's 8:30 PM, sir.", said
    for said in ["What day is it?", "what's the date today", "Jarvis what's today's date?"]:
        assert fast_reply(said, S, now=NOW) == "It's Saturday, November 28th, sir.", said


def test_anything_more_goes_to_the_model():
    for said in ["What time is my dentist?", "what time is it in Tokyo", "remind me what time it is at 5",
                 "why do you have to ask the model what time it is"]:
        assert fast_reply(said, S, now=NOW) is None, said


def test_brain_answers_the_time_without_calling_the_model(tmp_path):
    j, client = make(tmp_path, [])
    reply = run(j.brain.respond("what time is it?"))
    assert reply.startswith("It's ") and reply.endswith(("AM, sir.", "PM, sir."))
    assert client.requests == []                      # the model was never asked
    assert [m["content"] for m in j.memory.recent_messages("default", 5)][-1] == reply


# --- lists and trackers straight from the database ------------------------------
def tracker(j, name="Cimi's medicine", every="12 hours", not_before=True):
    run(j.registry.get("setup_tracker").run(j.context(), {"name": name, "every": every, "not_before": not_before}))


def test_list_commands(tmp_path):
    j, client = make(tmp_path, [])
    m, s = j.memory, j.settings
    assert fast_reply("add milk and eggs to the shopping list", s, m) == \
        "Started your shopping list with milk and eggs, sir."
    assert fast_reply("Jarvis, put bread, butter, and milk on the shopping list", s, m) == \
        "Added bread and butter to your shopping list, sir. Milk was already on it."
    assert fast_reply("add oranges to shopping", s, m) == "Added oranges to your shopping list, sir."
    assert fast_reply("check milk off the shopping list", s, m) == "Ticked milk off your shopping list, sir."
    assert fast_reply("remove eggs from the shopping list", s, m) == "Took eggs off your shopping list, sir."
    assert fast_reply("take kale off the shopping list", s, m) == "I couldn't find kale on your shopping list, sir."
    assert client.requests == []


def test_list_lookalikes_go_to_the_model(tmp_path):
    j, _ = make(tmp_path, [])
    m, s = j.memory, j.settings
    for said in ["add the dentist to my calendar", "add a reminder to call mom",
                 "put the kettle on", "add a meeting to Tuesday", "remove the reminder from tomorrow"]:
        assert fast_reply(said, s, m) is None, said
    assert m._query("SELECT COUNT(*) AS n FROM lists")[0]["n"] == 0  # no stray lists made


def test_tracker_log(tmp_path):
    j, _ = make(tmp_path, [])
    tracker(j)
    tracker(j, "Cimi's flea treatment", "30 days", False)
    reply = fast_reply("I gave Cimi her medicine", j.settings, j.memory)
    assert reply.startswith("Logged Cimi's medicine at ") and "The next one is allowed at" in reply
    assert fast_reply("Cimi got her flea treatment", j.settings, j.memory).startswith("Logged Cimi's flea treatment")
    reply = fast_reply("I just gave Cimi her medicine", j.settings, j.memory)
    assert "Careful, that was early" in reply


def test_tracker_lookalikes_go_to_the_model(tmp_path):
    j, _ = make(tmp_path, [])
    tracker(j)
    for said in ["I didn't give Cimi her medicine", "I'll give Cimi her medicine later",
                 "I gave Cimi her medicine at 3", "I gave Cimi her medicine an hour ago", "I gave Cimi a bath",
                 "did I give Cimi her medicine", "I need to give Cimi her medicine", "I gave Tiger his medicine",
                 "I changed my mind"]:
        assert fast_reply(said, j.settings, j.memory) is None, said
    assert j.memory._query("SELECT COUNT(*) AS n FROM tracker_events")[0]["n"] == 0


# --- briefing on request --------------------------------------------------------
def test_briefing_phrasings():
    from jarvis.intents import wants_briefing
    for said in ["give me my briefing", "Jarvis, what's my morning briefing?", "brief me", "the briefing please",
                 "catch me up on my day", "read me today's briefing", "morning briefing"]:
        assert wants_briefing(said), said
    for said in ["what time is the briefing", "move my briefing to 8", "turn off the morning briefing"]:
        assert not wants_briefing(said), said


def test_asking_for_the_briefing_gives_the_briefing(tmp_path):
    # Without web sources (tests): the greeting part (night and house) and the day.
    j, client = make(tmp_path, ["Good afternoon, sir. A quiet night.", "Today, call the vet back. Anything else?"])
    from jarvis import promises as pr
    pr.add(j.memory, "call the vet back", "", ZoneInfo("America/Chicago"))
    assert run(j.brain.respond("give me my briefing")).startswith("Good afternoon")
    asks = [r["messages"][-1]["content"] for r in client.requests]
    assert len(asks) == 2 and asks[0].startswith("[Morning briefing, part 1 of 2")
    assert "#1 call the vet back" in asks[1]
    assert j.memory.recent_messages("default", 5)[0]["content"] == "give me my briefing"  # history keeps your words


def test_adding_without_naming_a_list_uses_the_shopping_list(tmp_path):
    j, client = make(tmp_path, [])
    m, s = j.memory, j.settings
    assert fast_reply("Add milk and eggs.", s, m) == "Started your shopping list with milk and eggs, sir."
    assert fast_reply("add bread to my list", s, m) == "Added bread to your shopping list, sir."
    run(j.registry.get("add_to_list").run(j.context(), {"list": "Hardware", "items": ["nails"]}))
    assert fast_reply("add butter", s, m) == "Added butter to your shopping list, sir."  # not the only list now
    for said in ["add it", "add that to the list", "add a reminder for tomorrow", "add the dentist on Tuesday",
                 "add 10 minutes to the timer", "add a note that the filter is 16x25x1", "add them up"]:
        assert fast_reply(said, s, m) is None, said
    assert client.requests == []


def test_adding_without_a_list_uses_the_only_list(tmp_path):
    j, _ = make(tmp_path, [])
    run(j.registry.get("add_to_list").run(j.context(), {"list": "Groceries", "items": ["rice"]}))
    assert fast_reply("add milk", j.settings, j.memory) == "Added milk to your groceries list, sir."


def test_notes_and_reminders_without_the_model(tmp_path):
    # With LM Studio unreachable, "take this down. L-4732." was lost. Plain notes and one-off
    # reminders are now done straight from the words.
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from jarvis.intents import fast_reply
    j, _ = make(tmp_path, [])
    tz = ZoneInfo(j.settings.timezone)
    now = datetime.now(tz).replace(second=0, microsecond=0)
    assert fast_reply("take this down. L-4732.", j.settings, j.memory, now) == "Noted, sir: L-4732."
    assert fast_reply("note to self: buy filters", j.settings, j.memory, now) == "Noted, sir: buy filters."
    assert [n["text"] for n in j.memory.list_notes()] == ["buy filters", "L-4732"]
    assert fast_reply("Remind me in 20 minutes to eat", j.settings, j.memory, now).startswith("I'll remind you at")
    assert fast_reply("remind me to call the vet back in half an hour", j.settings, j.memory, now)
    assert fast_reply("remind me at 7 tomorrow morning to take the bins out", j.settings, j.memory, now) \
        == "I'll remind you at 7:00 AM tomorrow to take the bins out, sir."
    due = sorted(datetime.fromisoformat(r["due_utc"]).astimezone(tz) for r in j.memory.pending_reminders())
    assert due[0] == now + timedelta(minutes=20) and due[1] == now + timedelta(minutes=30)
    # Left to the model: a bare "at 3" (morning or afternoon?), repeating reminders, and anything longer.
    for q in ("remind me at 3 to call", "remind me to take my pills every day at 8:00 AM",
              "I took my medicine at 12.50, and remind me to eat 30 minutes after"):
        assert fast_reply(q, j.settings, j.memory, now) is None, q


def test_reminders_are_turned_round_to_be_said_to_you():
    from jarvis.intents import to_you
    assert to_you("pick up my wife from the airport") == "pick up your wife from the airport"
    assert to_you("I need to call Sam and tell him I'm late") == "You need to call Sam and tell him you're late"
    assert to_you("check if I was charged twice for my order") == "check if you were charged twice for your order"
    assert to_you("ask Julie to text me") == "ask Julie to text you"
    assert to_you("Pay the water bill") == "Pay the water bill"
    assert to_you("call Jim about the Mimosa order") == "call Jim about the Mimosa order"   # no 'i' inside words
