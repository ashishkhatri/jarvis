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
