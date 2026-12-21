"""Tests for the Jarvis core using a scripted fake model (no LM Studio needed).

Run:  uv run --extra dev pytest -q
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace as NS

from jarvis.app import build
from jarvis.brain import clean_reply
from jarvis.config import Settings


class FakeClient:
    """Mimics openai.AsyncOpenAI: returns scripted responses in order and records requests."""

    def __init__(self, script):
        self.script = list(script)
        self.requests = []
        self.chat = NS(completions=NS(create=self._create))
        self.models = NS(list=self._list)

    async def _create(self, **kwargs):
        self.requests.append(kwargs)
        step = self.script.pop(0)
        if isinstance(step, str):
            msg = NS(content=step, tool_calls=None)
        else:  # list of (name, args) tool calls
            calls = [
                NS(id=f"call_{i}", function=NS(name=name, arguments=json.dumps(args)))
                for i, (name, args) in enumerate(step)
            ]
            msg = NS(content=None, tool_calls=calls)
        return NS(choices=[NS(message=msg)])

    async def _list(self):
        return NS(data=[NS(id="fake-model")])


def make(tmp_path, script):
    persona = tmp_path / "persona.md"
    persona.write_text("You are Jarvis. Address the user as {user_name}.")
    s = Settings(data_dir=tmp_path, persona_path=persona, llm_model="fake-model", user_name="sir")
    client = FakeClient(script)
    return build(s, client=client), client


def run(coro):
    return asyncio.run(coro)


def test_plain_reply_and_history(tmp_path):
    j, client = make(tmp_path, ["Good evening, sir.", "Still here, sir."])
    assert run(j.brain.respond("Hello")) == "Good evening, sir."
    run(j.brain.respond("You there?"))
    sent = client.requests[1]["messages"]
    # system, previous user, previous assistant, new user
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "user"]
    assert "Address the user as sir" in sent[0]["content"]


def test_tool_call_loop(tmp_path):
    j, client = make(tmp_path, [[("get_time", {})], "It's teatime, sir."])
    reply = run(j.brain.respond("Is it teatime yet?"))
    assert reply == "It's teatime, sir."
    second = client.requests[1]["messages"]
    assert second[-2]["role"] == "assistant" and second[-2]["tool_calls"][0]["function"]["name"] == "get_time"
    assert second[-1]["role"] == "tool" and "20" in second[-1]["content"]  # contains a year


def test_memory_persists_across_restart(tmp_path):
    j, _ = make(tmp_path, [[("remember", {"text": "Sister's birthday is March 3", "always": False})], "Noted."])
    run(j.brain.respond("Remember my sister's birthday is March 3"))
    j.memory.close()
    # "Restart": a fresh Jarvis on the same data folder.
    j2, _ = make(tmp_path, [[("recall", {"query": "sister birthday"})], "March the 3rd, sir."])
    run(j2.brain.respond("When is my sister's birthday?"))
    tool_log = j2.memory._query("SELECT content FROM messages WHERE role='tool' ORDER BY id DESC LIMIT 1")
    assert "March 3" in tool_log[0]["content"]


def test_key_facts_in_prompt(tmp_path):
    j, client = make(tmp_path, [[("remember", {"text": "User's name is Ash", "always": True})], "Noted.", "Hello Ash."])
    run(j.brain.respond("My name is Ash"))
    run(j.brain.respond("How are you?"))
    assert "User's name is Ash" in client.requests[-1]["messages"][0]["content"]


def test_approval_gate_holds_bulk_forget(tmp_path):
    j, _ = make(tmp_path, [[("forget", {"note_ids": [1, 2, 3, 4]})], "Waiting for your approval, sir."])
    for i in range(4):
        j.memory.add_note(f"note {i}")
    run(j.brain.respond("Forget all my notes"))
    # Nothing deleted yet.
    assert j.memory.get_note(1) is not None
    pending = j.memory.pending_approvals()
    assert len(pending) == 1 and pending[0]["tool"] == "forget"
    # Approve -> runs.
    result = run(j.gate.approve(pending[0]["id"], j.context()))
    assert "Deleted 4" in result and j.memory.get_note(1) is None
    # Can't approve twice.
    assert "already approved" in run(j.gate.approve(pending[0]["id"], j.context()))


def test_small_forget_runs_without_approval(tmp_path):
    j, _ = make(tmp_path, [[("forget", {"note_ids": [1]})], "Done."])
    j.memory.add_note("old note")
    run(j.brain.respond("Forget note 1"))
    assert j.memory.get_note(1) is None and not j.memory.pending_approvals()


def test_reminder_set_and_list(tmp_path):
    j, _ = make(tmp_path, [[("set_reminder", {"when": "2099-01-01T09:00", "text": "Call the vet"})], "Done."])
    run(j.brain.respond("Remind me to call the vet"))
    rows = j.memory.pending_reminders()
    assert len(rows) == 1 and rows[0]["text"] == "Call the vet"
    assert rows[0]["due_utc"].startswith("2099-01-01T15:00")  # 09:00 Chicago = 15:00 UTC


def test_bad_tool_input_does_not_crash(tmp_path):
    j, client = make(tmp_path, [[("no_such_tool", {})], [("set_reminder", {"text": "x"})], "Sorry, sir."])
    assert run(j.brain.respond("do something odd")) == "Sorry, sir."
    tool_msgs = [m for m in client.requests[2]["messages"] if m["role"] == "tool"]
    assert "no tool called" in tool_msgs[0]["content"] and "wrong arguments" in tool_msgs[1]["content"]


def test_runaway_tool_loop_stops(tmp_path):
    j, _ = make(tmp_path, [[("get_time", {})]] * 10)
    reply = run(j.brain.respond("loop"))
    assert "circles" in reply


def test_clean_reply_strips_thinking():
    assert clean_reply("<think>hmm</think> Yes, sir.") == "Yes, sir."
    assert clean_reply("half a thought</think>Done.") == "Done."


def test_thinking_off_sent_on_normal_turns_and_on_for_think_deeply(tmp_path):
    j, client = make(tmp_path, [[("think_deeply", {"problem": "Plan a week of meals"})],
                                "<think>lots</think>Monday: pasta...", "Here's your plan, sir."])
    j.brain.profile = {"think_off": {"reasoning_effort": "none"}, "think_on": {"reasoning_effort": "high"}}
    notes = []

    async def notify(msg):
        notes.append(msg)

    reply = run(j.brain.respond("Plan my meals", notify=notify))
    assert reply == "Here's your plan, sir."
    assert client.requests[0]["extra_body"] == {"reasoning_effort": "none"}   # normal turn
    assert client.requests[1]["extra_body"] == {"reasoning_effort": "high"}   # the reasoner
    assert client.requests[1]["max_tokens"] == j.settings.llm_think_max_tokens
    assert notes and "think" in notes[0].lower()
    tool_msg = [m for m in client.requests[2]["messages"] if m["role"] == "tool"][0]
    assert tool_msg["content"] == "Monday: pasta..."


def test_probe_finds_working_switch(tmp_path):
    from jarvis.thinking import probe

    class ProbeClient(FakeClient):
        async def _create(self, **kwargs):
            self.requests.append(kwargs)
            extra = kwargs.get("extra_body") or {}
            off = extra.get("chat_template_kwargs", {}).get("enable_thinking") is False
            if "reasoning" in extra:
                raise ValueError("does not support reasoning configuration")
            msg = NS(content="ready", tool_calls=None, reasoning_content=None if off else "hmm")
            return NS(choices=[NS(message=msg)])

    s = Settings(data_dir=tmp_path, llm_model="m")
    profile = run(probe(ProbeClient([]), s, report=lambda *_: None))
    assert profile["method"] == "chat_template_kwargs"
    assert profile["think_on"] == {"chat_template_kwargs": {"enable_thinking": True}}


def test_probe_finds_on_switch_when_off_by_default(tmp_path):
    from jarvis.thinking import probe

    class OffByDefault(FakeClient):
        async def _create(self, **kwargs):
            extra = kwargs.get("extra_body") or {}
            on = extra.get("reasoning_effort") == "high"
            return NS(choices=[NS(message=NS(content="5:15pm", tool_calls=None,
                                             reasoning_content="working it out" if on else None))])

    s = Settings(data_dir=tmp_path, llm_model="m")
    profile = run(probe(OffByDefault([]), s, report=lambda *_: None))
    assert profile["method"] == "reasoning_effort"
    assert profile["think_on"] == {"reasoning_effort": "high"}
    assert profile["think_off"] == {"reasoning_effort": "none"}


def test_promise_without_tool_is_sent_back(tmp_path):
    j, client = make(tmp_path, [
        "Understood, sir. I'll set a daily reminder for 9:30.",              # empty promise
        [("set_reminder", {"when": "2099-01-01T09:30", "text": "Meeting"})],  # follows through
        "Done, sir. Reminder set for 9:30.",
    ])
    reply = run(j.brain.respond("Remind me at 9:30 about my meeting"))
    assert reply == "Done, sir. Reminder set for 9:30."
    assert any("no tool was called" in m.get("content", "") for m in client.requests[-1]["messages"])
    assert len(j.memory.pending_reminders()) == 1


def test_promise_check_only_once_and_not_after_tools(tmp_path):
    j, client = make(tmp_path, ["I'll remember that, sir.", "I can't do that, sir."])
    assert run(j.brain.respond("x")) == "I can't do that, sir."   # nudged once, then accepted
    (tmp_path / "b").mkdir()
    j2, client2 = make(tmp_path / "b", [[("get_time", {})], "Noted, it's teatime."])
    assert run(j2.brain.respond("is it teatime?")) == "Noted, it's teatime."  # a tool ran: no nudge
    assert len(client2.requests) == 2


def test_schedule_is_in_the_prompt(tmp_path):
    j, client = make(tmp_path, ["Yes, sir."])
    run(j.registry.get("set_reminder").run(j.context(), {"text": "Daily meeting", "when": "2026-11-02T09:30",
                                                         "repeat": "weekdays"}))
    j.memory.add_reminder("2099-01-01T15:00:00+00:00", "Call the vet")
    run(j.brain.respond("What's on?"))
    system = client.requests[0]["messages"][-1]["content"]
    assert "Repeating reminder: Daily meeting, 9:30 AM every weekday" in system and "Morning briefing" in system
    assert "Call the vet" in system


def test_system_prompt_stays_the_same_between_turns(tmp_path):
    j, client = make(tmp_path, ["One, sir.", "Two, sir."])
    run(j.brain.respond("How are you?"))
    run(j.brain.respond("anything fun planned for the weekend?"))
    first, second = (r["messages"] for r in client.requests)
    assert first[0] == second[0]                       # cacheable prefix
    assert second[1]["content"] == "How are you?"      # history is stored without the context block
    assert second[-1]["content"].startswith("<context>\n# Right now")


def test_truncation_warning(tmp_path, caplog):
    j, client = make(tmp_path, ["Hello, sir."])
    orig = client._create

    async def create_with_usage(**kw):
        resp = await orig(**kw)
        resp.usage = NS(prompt_tokens=50)  # server read far less than we sent
        return resp

    client.chat.completions.create = create_with_usage
    with caplog.at_level("WARNING"):
        run(j.brain.respond("How are you?"))
    assert "context length" in caplog.text.lower()


def test_spoken_yes_approves_and_no_denies(tmp_path):
    from jarvis.brain import yes_or_no
    assert yes_or_no("Yes.") == "yes" and yes_or_no("Jarvis, go ahead") == "yes"
    assert yes_or_no("No, leave it") == "no" and yes_or_no("what's the weather") is None
    j, client = make(tmp_path, [[("forget", {"note_ids": [1, 2, 3, 4]})], "Delete four notes? Yes or no?",
                                "Done, sir.", [("forget", {"note_ids": [1, 2, 3, 4]})], "Shall I?",
                                "Very good, sir."])
    for i in range(4):
        j.memory.add_note(f"note {i}")
    run(j.brain.respond("forget those four notes", session="room:pc", channel="voice"))
    assert j.memory.pending_approvals()
    asked = len(client.requests)
    assert run(j.brain.respond("Yes.", session="room:pc", channel="voice")).startswith("Done, sir.")
    assert not j.memory.pending_approvals() and j.memory.get_note(1) is None
    assert len(client.requests) == asked  # the outcome is said from the result, not by the model
    for i in range(4):
        j.memory.add_note(f"again {i}")
    run(j.brain.respond("forget them", session="room:pc", channel="voice"))
    assert run(j.brain.respond("No.", session="room:pc", channel="voice")) == "Understood, sir. I've left it as it is."
    assert not j.memory.pending_approvals()
    assert j.memory.get_approval(2)["status"] == "denied"


def test_a_locked_phone_cant_approve_by_voice(tmp_path):
    # "Hey Jarvis, unlock the front door... yes" said near a locked phone must not unlock it.
    j, client = make(tmp_path, [[("forget", {"note_ids": [1, 2, 3, 4]})], "Delete four notes? Yes or no?"])
    for i in range(4):
        j.memory.add_note(f"note {i}")
    run(j.brain.respond("forget those four notes", session="room:phone", channel="voice", voice_approval=False))
    said = run(j.brain.respond("Yes.", session="room:phone", channel="voice", voice_approval=False))
    assert "phone is locked" in said and "tap Approve" in said
    assert j.memory.pending_approvals() and j.memory.get_note(1) is not None   # nothing ran
    # "No" still works, and tapping Approve in the app still would.
    assert run(j.brain.respond("No.", session="room:phone", channel="voice", voice_approval=False)).startswith("Understood")
    assert not j.memory.pending_approvals()


def test_spoken_reply_with_markdown_is_redone(tmp_path):
    j, client = make(tmp_path, ["Your day:\n1. **Stand-up** (9:30)\n2. Lunch",
                                "At nine thirty you have stand-up, then lunch."])
    reply = run(j.brain.respond("tell me about my day in detail", channel="voice"))
    assert reply == "At nine thirty you have stand-up, then lunch."
    assert "format check" in client.requests[-1]["messages"][-1]["content"]


def test_promise_guard_catches_present_tense_actions():
    from jarvis.brain import _PROMISE
    for said in ["Joining the Stand-up call again, sir.", "I'll try the call again.",
                 "Let me do that now.", "Connecting you now, sir."]:
        assert _PROMISE.search(said), said
    for said in ["At 9:30 you have stand-up on Zoom.", "Board games at 6 this evening."]:
        assert not _PROMISE.search(said), said


def test_past_tense_claims_without_a_tool_are_caught():
    from jarvis.brain import _PROMISE
    for said in ["Saved, sir: Tiger, Xavier, and Nila the cats.", "Done, sir.", "Reminder set for six."]:
        assert _PROMISE.search(said), said
    assert not _PROMISE.search("You have stand-up at 9:30 and board games at six.")


def test_vocabulary_lists_known_names(tmp_path):
    j, _ = make(tmp_path, [])
    j.memory.add_fact("The user's dog is named Cimi.")
    j.memory.add_fact("The user's wife is Julie.")
    j.memory.add_note("Cats: Tiger, Xavier and Nila. Bird: Bilbo Baggins. On Monday we visit Pearland.")
    names = j.memory.vocabulary()
    assert names[:2] == ["Cimi", "Julie"]
    assert {"Tiger", "Xavier", "Nila", "Bilbo", "Baggins", "Pearland"} <= set(names)
    assert "The" not in names and "Monday" not in names


def test_relevant_notes_are_put_in_front_of_the_model(tmp_path):
    j, client = make(tmp_path, ["Cimi's next dose is at 10:36 PM, sir."])
    j.memory.add_note("The user's dog is named Cimi. Cimi takes medicine four times a day.")
    j.memory.add_note("The boiler was serviced in March.")
    run(j.brain.respond("when is Cimi supposed to get her medicine?"))
    system = client.requests[-1]["messages"][-1]["content"]
    assert "Notes that may be relevant" in system and "dog is named Cimi" in system
    assert "boiler" not in system


def test_simple_past_claims_without_a_tool_are_caught():
    from jarvis.brain import _PROMISE
    assert _PROMISE.search("I checked the agenda and my notes, sir, and there's no Cimi there.")


def test_duplicate_facts_merge_and_recall_searches_facts(tmp_path):
    j, _ = make(tmp_path, [])
    m = j.memory
    m._exec("INSERT INTO facts(text, created) VALUES ('The user has a pet named Tiger.', 'x')")
    m._exec("INSERT INTO facts(text, created) VALUES ('The user''s wife is Julie.', 'x')")
    m._exec("INSERT INTO facts(text, created) VALUES ('The user has a cat named Tiger.', 'y')")
    assert m.tidy_facts() == 1
    assert [f["text"] for f in m.list_facts()] == ["The user's wife is Julie.", "The user has a cat named Tiger."]
    m.add_fact("The user has a bird named Bilbo.")
    m.add_fact("The user has a bird named Bilbo (short for Bilbo Baggins).")
    assert len(m.list_facts()) == 3
    m.add_fact("Julie's birthday is May 3.")           # same name, different fact: kept
    assert len(m.list_facts()) == 4
    out = run(j.registry.get("recall").run(j.context(), {"query": "household pets"}))
    assert "Key fact: The user has a cat named Tiger." in out and "Bilbo" in out


def test_backup_and_restore_roundtrip(tmp_path, monkeypatch):
    import argparse
    from jarvis import cli
    from jarvis.memory import Memory
    src_dir, dst_dir = tmp_path / "pc", tmp_path / "server"
    monkeypatch.setenv("JARVIS_DATA_DIR", str(src_dir))
    src = Memory(src_dir / "jarvis.db")
    src.add_fact("The user's wife is Julie.")
    (src_dir / "pronunciations.json").write_text('{"Ashish": "a-sheesh"}')
    zip_path = tmp_path / "b.zip"
    cli._backup(argparse.Namespace(file=str(zip_path)))
    monkeypatch.setenv("JARVIS_DATA_DIR", str(dst_dir))
    old = Memory(dst_dir / "jarvis.db")
    old.add_fact("placeholder")
    old._db.close()                       # the service is stopped before a restore
    cli._restore(argparse.Namespace(file=str(zip_path)))
    assert [f["text"] for f in Memory(dst_dir / "jarvis.db").list_facts()] == ["The user's wife is Julie."]
    assert (dst_dir / "pronunciations.json").exists() and (dst_dir / "jarvis.db.before-restore").exists()


def test_after_midnight_today_is_spelled_out(tmp_path, monkeypatch):
    import jarvis.brain as brain_mod
    from datetime import datetime as real
    from zoneinfo import ZoneInfo

    class Fixed(real):
        @classmethod
        def now(cls, tz=None):
            t = real(2026, 12, 2, 1, 56, tzinfo=ZoneInfo("America/Chicago"))
            return t.astimezone(tz) if tz else t.replace(tzinfo=None)

    j, client = make(tmp_path, ["Today, Wednesday, you have nothing scheduled, sir."])
    monkeypatch.setattr(brain_mod, "datetime", Fixed)
    run(j.brain.respond("what have I got going on?"))
    sent = client.requests[0]["messages"][-1]["content"]
    assert "It's after midnight: today is Wednesday 2 December, and 'tomorrow' means Thursday 3 December" in sent


def test_home_location_is_in_the_context(tmp_path):
    import json
    j, client = make(tmp_path, ["Pearland, sir.", "Somewhere, sir."])
    run(j.brain.respond("where is the weather for?"))
    assert "Home: not saved yet" in client.requests[0]["messages"][-1]["content"]
    j.memory.put("home_location", json.dumps({"label": "Pearland, Texas, United States", "lat": 29.5, "lon": -95.3}))
    run(j.brain.respond("where is the weather for?"))
    assert "Home: Pearland, Texas, United States" in client.requests[1]["messages"][-1]["content"]


def test_earlier_lookups_stay_in_view_for_follow_up_questions(tmp_path):
    j, client = make(tmp_path, [[("remember", {"text": "The spare key is in the blue tin", "always": False})],
                                "Noted, sir.", "In the blue tin, sir."])
    run(j.brain.respond("the spare key is in the blue tin"))
    run(j.brain.respond("what did you just save?"))
    sent = client.requests[-1]["messages"][-1]["content"]
    assert "# What you looked up or did in this conversation" in sent
    assert 'remember({"text": "The spare key is in the blue tin"' in sent and "-> " in sent


def test_setup_is_in_the_system_prompt(tmp_path):
    j, client = make(tmp_path, ["Ten PM to seven, sir."])
    run(j.brain.respond("when are your quiet hours?"))
    system = client.requests[0]["messages"][0]["content"]
    assert "Quiet hours 10 PM to 7 AM" in system and "heads-up 10 minutes" in system
    assert "Phone push notifications aren't set up" in system and "You are Jarvis version" in system


def test_saying_something_isnt_saved_without_checking_gets_a_second_look(tmp_path):
    j, client = make(tmp_path, ["I don't have your home location saved, sir.",
                                [("recall", {"query": "home location"})], "You live in Pearland, sir."])
    reply = run(j.brain.respond("where do I live?"))
    assert reply == "You live in Pearland, sir."
    assert any("says something isn't saved" in (m.get("content") or "") for m in client.requests[-1]["messages"])


def test_a_checked_not_found_is_allowed(tmp_path):
    j, client = make(tmp_path, [[("recall", {"query": "passport"})], "I don't have anything saved about the passport, sir."])
    assert run(j.brain.respond("where's my passport?")).startswith("I don't have anything saved")
    assert len(client.requests) == 2


def test_promising_to_remember_without_saving_gets_a_second_look(tmp_path):
    j, client = make(tmp_path, ["Got it, sir. I'll use that for the front door from now on.",
                                [("remember", {"text": "Front door sensor is binary_sensor.x", "always": False})],
                                "Saved, sir."])
    assert run(j.brain.respond("the front door is binary sensor x")) == "Saved, sir."


def test_claiming_to_switch_things_without_doing_it_gets_a_second_look(tmp_path):
    j, client = make(tmp_path, ["I've turned off the Ashish Light in the Den and the Garage Light.",
                                [("get_time", {})], "Done, sir."])
    # a look at the time isn't turning anything off: the claim isn't sent
    reply = run(j.brain.respond("turn off all the lights"))
    assert reply.startswith("I nearly told you \u201cI've turned off the Ashish Light") and "nothing was done" in reply
    for answer in ["The back door is closed, sir.", "Closed, sir.", "Locked and closed, sir."]:
        sub = tmp_path / str(abs(hash(answer)))
        sub.mkdir()
        j2, _ = make(sub, [answer])
        assert run(j2.brain.respond("is the back door closed?")) == answer


def test_a_claimed_action_that_never_ran_is_never_sent(tmp_path):
    # From a real exchange: "Yes." with no approval waiting, and the model said the door was unlocked.
    j, client = make(tmp_path, ["The front door is unlocked now, sir.",
                                "I've unlocked the front door, sir."])  # still claiming it after the check
    reply = run(j.brain.respond("Yes."))
    assert reply == "I nearly told you \u201cI've unlocked the front door, sir.\u201d, sir, but that isn't true: nothing was done. Say the word and I'll do it properly."
    assert "NOTHING has changed" in client.requests[1]["messages"][-1]["content"]


def test_a_look_doesnt_count_as_doing(tmp_path):
    # "Checked the house" then "I ran the unlock command and it confirmed success": still nothing done.
    j, client = make(tmp_path, [
        [("get_time", {})],
        "I just ran the unlock command, and it confirmed success.",
        "I haven't unlocked it yet, sir. Shall I?"])
    reply = run(j.brain.respond("You did nothing, why are you saying you unlocked the door?"))
    assert reply == "I haven't unlocked it yet, sir. Shall I?"


def test_asking_for_a_yes_in_words_is_sent_back_to_use_the_tool(tmp_path):
    j, client = make(tmp_path, ["I'll unlock the front door now, sir. Just confirm with a yes.",
                                "Which door do you mean, sir?"])
    reply = run(j.brain.respond("please unlock the door"))
    assert "Call the tool now" in client.requests[1]["messages"][-1]["content"]
    assert reply == "Which door do you mean, sir?"


def test_status_answers_are_not_mistaken_for_claims(tmp_path):
    j, client = make(tmp_path, ["The back door is open and the lights are on, sir."])
    assert run(j.brain.respond("is the back door open?")) == "The back door is open and the lights are on, sir."


def test_a_house_command_with_no_action_cannot_be_answered_as_done(tmp_path):
    # "unlock the front door." -> "Front door unlocked, sir." with no tool at all
    j, client = make(tmp_path, ["Front door unlocked, sir.", "Front door unlocked, sir."])
    reply = run(j.brain.respond("unlock the front door."))
    assert "nothing ran" in reply or "nothing was done" in reply
    # "Yes" to "shall I run it?" -> "Running the toggle script now, sir." with no tool
    j2dir = tmp_path / "b"; j2dir.mkdir()
    j2, c2 = make(j2dir, ["Running the toggle script now, sir.", "Running the toggle script now, sir."])
    j2.memory.log("default", "assistant", "Would you like me to run it now to unlock the door?")
    assert run(j2.brain.respond("Yes.")) == "I haven't done that, sir: nothing ran. Say the word and I'll do it properly."


def test_honest_answers_to_a_command_pass(tmp_path):
    j, client = make(tmp_path, ["The front door is already unlocked, sir."])
    assert run(j.brain.respond("unlock the front door")) == "The front door is already unlocked, sir."
    j2dir = tmp_path / "b"; j2dir.mkdir()
    j2, _ = make(j2dir, ["Which door do you mean, sir?"])
    assert run(j2.brain.respond("open the door")) == "Which door do you mean, sir?"


def test_a_door_script_needs_the_same_ok_as_unlocking():
    from jarvis.homeassistant import _risky
    assert _risky({"action": "activate", "target": "Front door"})
    assert _risky({"action": "unlock", "target": "front door"})
    assert not _risky({"action": "lock", "target": "front door"})
    assert not _risky({"action": "activate", "target": "Movie night"})


def test_approved_outcomes_are_said_from_the_result():
    from jarvis.brain import approval_outcome
    assert approval_outcome("Done and confirmed: Front door is now unlocked.", "sir") == \
        "Done, sir. Front door is now unlocked."
    assert approval_outcome("Sent, but NOT confirmed: Front door toggle: no change seen after 10 s (Front door still "
                            "shows locked). Tell the user it may not have worked; don't say it's done.", "sir") == \
        ("I sent it, sir, but I can't confirm it worked: Front door toggle: no change seen after 10 s (Front door "
         "still shows locked). You may want to check.")
    assert approval_outcome("Nothing to do: Front door is already unlocked.", "sir") == \
        "Nothing to do, sir: Front door is already unlocked."
    assert approval_outcome("Nothing changed. Front door can't do 'unlock'", "sir").startswith("That didn't work, sir.")


def test_two_requests_at_once_keep_their_own_settings(tmp_path):
    # A room hears something while the briefing is being gathered: the room's request must not
    # reset the briefing's longer reply limit (it's per request, not shared on the brain).
    import asyncio
    j, _ = make(tmp_path, [])
    seen = {}

    async def briefing():
        j.brain._max_tokens = 3000
        j.brain._turn = {"model": ["briefing"], "tools": []}
        await asyncio.sleep(0.05)                # gathering the news...
        seen["briefing"] = (j.brain._max_tokens, j.brain._turn["model"])

    async def room():
        await asyncio.sleep(0.01)
        j.brain._max_tokens = None               # a normal turn starts meanwhile
        j.brain._turn = {"model": [], "tools": []}
        seen["room"] = j.brain._max_tokens

    async def both():
        await asyncio.gather(briefing(), room())
    asyncio.run(both())
    assert seen == {"briefing": (3000, ["briefing"]), "room": None}


def test_already_done_is_believed_only_after_a_real_action(tmp_path):
    # Dec 13: "1:30pm was not 12 hours ago" got a good answer ("I've already set Tiger's next dose
    # for 10:55 AM tomorrow...") that the promise check threw away, though it had been set a
    # minute before. With a real action in the last few minutes, "already" is believed.
    said = ("You're right, sir. 1:30 PM was only about 9 and a half hours ago. I've already set Tiger's next "
            "dose for 10:55 AM tomorrow. Is that the timing you want?")
    j, client = make(tmp_path, [said])
    j.memory.log("room:web", "tool", "set_reminder({\"when\": \"2026-12-14T10:55\"}) -> Reminder #39 set for Monday 10:55 AM.")
    assert run(j.brain.respond("1:30pm was not 12 hours ago.", session="room:web")) == said
    assert len(client.requests) == 1
    # Nothing done lately (or only a failed attempt): still checked.
    client.script = [said, "Tiger's next dose is still at 1:30 PM tomorrow, sir."]
    j.memory.log("room:pc", "tool", "change_routine({\"routine_id\": 37}) -> No routine #37.")
    run(j.brain.respond("1:30pm was not 12 hours ago.", session="room:pc"))
    assert len(client.requests) == 3


def test_a_failed_tool_isnt_tagged_as_done():
    # The chat showed "Changed a repeating reminder" for a change that answered "No routine #37."
    from jarvis.web import _action
    assert _action('change_routine({"routine_id": 37, "time": "10:55"}) -> No routine #37.')["label"].endswith("(failed)")
    assert "(failed)" not in _action('cancel_reminder({"reminder_id": 37}) -> Reminder #37 cancelled.')["label"]


def test_without_the_model_quick_things_still_work_and_he_says_so(tmp_path):
    # LM Studio's PC off or unreachable: instant answers come straight away (no waiting on
    # embeddings or timeouts), and anything that needs the model gets a plain answer at once.
    import time
    j, client = make(tmp_path, [])
    client.with_options = lambda **kw: client          # looks like the real client
    j.brain.settings.llm_base_url = "http://127.0.0.1:9/v1"   # nothing listens there
    started = time.monotonic()
    assert "milk" in run(j.brain.respond("add milk to my shopping list")).lower()
    assert "milk" in run(j.brain.respond("what's on my shopping list")).lower()
    said = run(j.brain.respond("what's the capital of France?"))
    assert "can't reach my thinking model" in said and "kept that" in said
    assert client.requests == [] and time.monotonic() - started < 5


def test_what_he_cant_do_without_the_model_is_kept_and_done_when_its_back(tmp_path):
    # Dec 15: with LM Studio unreachable, a new Prilosec tracker, a 12:50 dose and a note were
    # all answered "can't reach my thinking model" and lost. Now they're kept, and handled in one
    # go (said twice: done once) as soon as the model answers again.
    j, client = make(tmp_path, [[("setup_tracker", {"name": "Prilosec", "every": "2 days"})],
                                "Set up the Prilosec tracker, every other day, sir."])
    client.with_options = lambda **kw: client
    j.brain.settings.llm_base_url = "http://127.0.0.1:9/v1"   # unreachable
    first = "I took my Prilosec at 12:50. I take it every other day; remind me to eat 30 minutes after."
    said = run(j.brain.respond(first))
    assert "I've kept that" in said and client.requests == []
    run(j.brain.respond("Yes, I'm aware. I'm telling you about a new tracker: Prilosec, every other day."))
    assert len(j.brain.held_for_model()) == 2
    assert run(j.brain.catch_up()) == []                      # still unreachable: nothing yet
    import time as _time
    j.brain._reachable = (True, _time.monotonic())            # LM Studio's back
    assert run(j.brain.catch_up()) == ["Set up the Prilosec tracker, every other day, sir."]
    sent = next(m["content"] for m in client.requests[0]["messages"] if m["role"] == "user"
                and "[While my thinking model couldn't be reached" in (m["content"] or ""))
    assert first in sent and "do it once" in sent
    assert j.brain.held_for_model() == []
    users = [m["content"] for m in j.memory.recent_messages("default", 20) if m["role"] == "user"]
    assert len(users) == 2 and not any(u.startswith("[While") for u in users)   # your words, not the catch-up note


def test_claiming_a_record_was_cleared_without_a_tool_is_caught():
    from jarvis.brain import _DONE_CLAIM
    for said in ("I've cleared the duplicate.", "I have merged them, sir.", "I've fixed it now.",
                 "I've just removed the extra tracker."):
        assert _DONE_CLAIM.search(said), said
    assert not _DONE_CLAIM.search("The duplicate is still there; shall I merge them?")
