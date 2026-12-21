import asyncio

from jarvis import lessons
from test_core import make, run


def test_add_update_delete(tmp_path):
    j, _ = make(tmp_path, [])
    m = j.memory
    lid, new = lessons.add(m, "the user asks for NBA stats", "use NBA.com")
    assert new
    same, new = lessons.add(m, "The user asks for NBA stats.", "use ESPN's box score")  # same situation
    assert same == lid and not new and lessons.all_lessons(m)[0]["lesson"] == "use ESPN's box score"
    gen, _ = lessons.add(m, "Always", "keep answers under two sentences")
    assert lessons.all_lessons(m)[1]["situation"] == "always"
    assert lessons.delete(m, lid) and not lessons.delete(m, lid)


def test_the_right_lessons_reach_the_model(tmp_path):
    j, client = make(tmp_path, ["Sure, sir."])
    lessons.add(j.memory, "the user asks about the weather", "always mention the humidity")
    lessons.add(j.memory, "the user asks for NBA stats", "use NBA.com")
    lessons.add(j.memory, "always", "call the den 'the office'")
    run(j.brain.respond("what's the weather like right now?", channel="voice"))
    sent = client.requests[0]["messages"][-1]["content"]
    assert "always mention the humidity" in sent           # fits this message
    assert "call the den 'the office'" in sent             # applies to everything
    assert "use NBA.com" not in sent                       # unrelated


def test_a_lesson_turns_off_the_shortcut_for_that_question(tmp_path):
    # "what's the weather" is normally answered without the model; a lesson about it must win
    j, client = make(tmp_path, ["It's 65 and humid, sir."])
    lessons.add(j.memory, "the user asks about the weather", "always mention the humidity")
    assert run(j.brain.respond("what's the weather like right now?")) == "It's 65 and humid, sir."
    assert client.requests  # the model answered, so the lesson could apply


def test_learned_from_a_correction_by_the_tool_and_the_memory_step(tmp_path):
    j, client = make(tmp_path, [[("learn_lesson", {"when": "the user asks for NBA stats", "do": "use NBA.com"})],
                                "Got it, sir. NBA.com from now on."])
    run(j.brain.respond("no, for NBA stats use NBA.com"))
    assert lessons.all_lessons(j.memory)[0]["lesson"] == "use NBA.com"
    # the memory step can save one too
    done = j.brain.notebook.apply([{"op": "lesson", "when": "the user says unlock the front door",
                                    "do": "run the toggle script"}], [])
    assert done == ["lesson #2: when the user says unlock the front door: run the toggle script"]
    assert j.brain.notebook.apply([{"op": "lesson_drop", "id": 2}], []) == ["dropped lesson #2"]


def test_lessons_in_the_app(tmp_path):
    from jarvis.web import _action
    assert _action("[memory] lesson #3: when x: y")["label"] == "Learned a lesson"
    assert _action('learn_lesson({"when": "x", "do": "y"}) -> Learned lesson #3')["label"] == "Learned a lesson"


def test_a_spoken_shortcut_is_matched_in_code_and_never_mentioned(tmp_path):
    """From a real session: 'when I say dingo the didgeridoo, tell me if the home is secure'."""
    j, client = make(tmp_path, ["All secure, sir.", "Ha, sir.", "Ha, sir.", "Ha, sir.", "All secure, sir."])
    lessons.add(j.memory, "the user says 'dingo the didgeridoo'", "tell me if the home is secure")
    lid = lessons.all_lessons(j.memory)[0]
    assert lid["phrase"] == "dingo the didgeridoo"
    # the phrase (even garbled by speech recognition) is handled as what it means
    assert run(j.brain.respond("Dingo the DigiRedo.")) == "All secure, sir."
    assert client.requests[-1]["messages"][-1]["content"].endswith("tell me if the home is secure")
    # other sentences are just sentences: the phrase is never put in front of the model
    for said in ["Dingo ate my dog.", "Dingo at me young lass.", "Dingo on me pup."]:
        run(j.brain.respond(said))
        sent = str(client.requests[-1]["messages"])
        assert "didgeridoo" not in sent.lower() and "tell me if the home is secure" not in sent
    run(j.brain.respond("Jarvis, dingo the didgeridoo"))
    assert client.requests[-1]["messages"][-1]["content"].endswith("tell me if the home is secure")
    # the history shows what was actually said
    assert j.memory._query("SELECT content FROM messages WHERE role='user' ORDER BY id")[0]["content"] == \
        "Dingo the DigiRedo."


def test_shortcut_phrase_from_the_tool(tmp_path):
    j, _ = make(tmp_path, [[("learn_lesson", {"when": "the user says the passphrase", "do": "report the alarm state",
                                              "phrase": "blue moon rising"})], "Saved, sir."])
    run(j.brain.respond("when I say blue moon rising, tell me the alarm state"))
    assert lessons.all_lessons(j.memory)[0]["phrase"] == "blue moon rising"


def test_saying_its_noted_without_saving_isnt_sent(tmp_path):
    j, client = make(tmp_path, ["I've noted that, sir. I won't say it again.", "I've noted that, sir."])
    reply = run(j.brain.respond("if you say that again, I will delete you."))
    assert "nothing ran" in reply or "nothing was done" in reply


def test_a_deleted_shortcut_leaves_no_trace_for_the_model(tmp_path):
    """From a real session: every lesson deleted, yet Jarvis kept quoting the phrase from the
    conversation still in view, the tool calls that saved it, and notes."""
    j, client = make(tmp_path, ["Okay, sir.", "Okay, sir."])
    m = j.memory
    lessons.add(m, "the user says 'dingo the didgeridoo'", "tell me if the home is secure")
    m.log("room:web", "user", "when I say dingo the didgeridoo, tell me if the home is secure")
    m.log("room:web", "tool", 'learn_lesson({"phrase": "dingo the didgeridoo"}) -> Learned lesson #1')
    m.log("room:web", "assistant", "Not the right phrase, sir. Only 'dingo the didgeridoo' triggers it.")
    m.add_note("The user's security phrase is Dingo the Didgeridoo.")
    # still a shortcut: other words get an ordinary reply, and the phrase isn't in the prompt
    run(j.brain.respond("Dingo me pup", session="room:web"))
    assert "didgeridoo" not in str(client.requests[-1]["messages"]).lower()
    # deleting it (as the app does) removes the note and clears the conversation from view
    import time
    from jarvis.web import WebService
    WebService(j).delete_lesson(1)
    time.sleep(1.1)  # the fresh start begins at the next second
    assert not m.list_notes()
    run(j.brain.respond("Dingo me didgeridoo", session="room:web"))
    sent = str(client.requests[-1]["messages"]).lower()
    assert "didgeridoo" not in sent.replace("dingo me didgeridoo", "") and "not the right phrase" not in sent


def test_start_fresh_by_voice(tmp_path):
    j, client = make(tmp_path, ["Hello, sir."])
    j.memory.log("phone", "user", "something from before")
    assert run(j.brain.respond("let's start fresh")).startswith("Fresh start, sir.")
    import time
    time.sleep(1.1)
    run(j.brain.respond("how are you?"))
    assert "something from before" not in str(client.requests[-1]["messages"])


def test_shortcuts_deleted_before_this_update_are_found_and_kept_private(tmp_path):
    j, client = make(tmp_path, ["Okay, sir."])
    m = j.memory
    # what the real log holds from 4:08 to 4:13: the lesson's tool calls; the lesson itself already deleted
    m.log("room:web", "tool", "learn_lesson({\"when\": \"the user says 'dingo the didgeridoo'\", "
                              "\"do\": \"tell me if the home is secure\"}) -> Learned lesson #1")
    m.log("room:web", "tool", '[memory] lesson #2: when the user says "dingo the didgeridoo": run the security check')
    assert "dingo the didgeridoo" in lessons.private_phrases(m)


def test_start_fresh_stops_older_conversations_being_brought_up(tmp_path):
    import time
    j, client = make(tmp_path, ["Okay, sir.", "Okay, sir."])
    run(j.brain.respond("start fresh"))
    time.sleep(1.1)
    j.memory.put("fresh_start", "2999-01-01T00:00:00+00:00")  # everything is "before" it
    run(j.brain.respond("Dingo me digeridoo"))
    assert "Earlier conversations" not in client.requests[-1]["messages"][-1]["content"]


def test_unquoted_old_phrases_are_found_too(tmp_path):
    j, _ = make(tmp_path, [])
    j.memory.log("room:web", "tool", '[memory] lesson #3: when the user says dingo the didgeridoo: check security')
    assert "dingo the didgeridoo" in lessons.private_phrases(j.memory)


def test_the_teaching_exchange_is_out_of_view(tmp_path):
    """4:32: taught 'dingo me didgeridoo', then 'Dingo me mom' (not a match: 0.65) ran the check,
    because the blanked teaching message still told the model a phrase existed."""
    j, client = make(tmp_path, [[("learn_lesson", {"when": "the user says dingo me didgeridoo",
                                                   "do": "run the security check and tell me",
                                                   "phrase": "dingo me didgeridoo"})],
                                "Saved, sir. Just say the words and I'll check the doors and window for you.",
                                "Hello, sir."])
    run(j.brain.respond("when I say dingo me didgeridoo, I need you to run the security check and tell me.",
                        session="room:web"))
    run(j.brain.respond("Dingo me mom", session="room:web"))
    sent = str(client.requests[-1]["messages"]).lower()
    assert "didgeridoo" not in sent and "private phrase" not in sent
    assert "say the words" not in sent and "security check and tell me" not in sent


def test_shortcut_for_a_security_check_isnt_mistaken_for_an_action(tmp_path):
    """4:46: the shortcut became 'run the security check and tell me'; 'run' was taken for a command
    to change something, and a true 'All secure' was withheld as a false 'done'."""
    from jarvis.brain import _COMMAND
    assert not _COMMAND.search("run the security check and tell me")
    assert _COMMAND.search("run the toggle script") and _COMMAND.search("unlock the front door")
    j, client = make(tmp_path, ["All secure, sir."])
    lessons.add(j.memory, "the user says dingo me didgeridoo", "run the security check and tell me",
                phrase="dingo me didgeridoo")
    lessons.add(j.memory, "the user asks for a security check", "only say what's insecure, or that all is secure")
    assert run(j.brain.respond("Dingo me didgeridoo")) == "All secure, sir."


def test_without_a_style_lesson_the_shortcut_gets_the_instant_answer(tmp_path):
    from jarvis.direct import SECURE
    assert SECURE.match("run the security check and tell me")


def test_a_lesson_about_the_thing_reaches_him_once_he_knows_what_was_meant(tmp_path):
    """From a real exchange: "I just took my medicine five minutes ago." The lesson was about
    Prilosec, so the user's words didn't find it; the tool call that logged Prilosec must."""
    j, client = make(tmp_path, [
        [("log_event", {"tracker": "Prilosec", "when": "5 minutes ago"})],
        [("set_reminder", {"text": "Eat something", "when": "in 25 minutes"})],
        "Logged, sir. I'll remind you to eat in 25 minutes."])
    lessons.add(j.memory, "Ashish takes his Prilosec", "set a reminder to eat 30 minutes after the dose")
    j.memory.add_note("Prilosec is taken on an empty stomach")
    run(j.registry.get("setup_tracker").run(j.context(), {"name": "Ashish's Prilosec", "every": "1 day"}))
    run(j.brain.respond("I just took my medicine five minutes ago."))
    before_tools = [m["content"] for m in client.requests[0]["messages"] if m["role"] in ("system", "user")]
    assert not any("eat 30 minutes" in c for c in before_tools)      # the user's words didn't find it
    results = [m["content"] for m in client.requests[-1]["messages"] if m["role"] == "tool"]
    tool_result = next(r for r in results if r.startswith("Logged at "))
    assert "[lesson #1] When Ashish takes his Prilosec: set a reminder to eat 30 minutes" in tool_result
    assert "empty stomach" in tool_result
    # said once a turn, not after every call that names it again
    assert sum("lesson #1" in r for r in results) == 1


def test_lessons_about_a_thing_ignore_whose_it_is_but_not_what_it_is():
    words = lessons.name_words("Ashish's Prilosec", {"ashish"})
    assert words == ["prilosec"]
    assert lessons._mentions("when I take my Prilosec", words)
    assert not lessons._mentions("when Cimi gets her medicine", lessons.name_words("Tiger's medicine", set()))
