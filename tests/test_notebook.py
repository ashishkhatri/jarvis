"""Notes saved after each exchange, found by meaning, and kept up to date."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace as NS

from jarvis.app import build
from jarvis.config import Settings
from jarvis.notebook import Notebook, parse_actions

# A toy embedding: each "concept" is one dimension, so related words land close together.
CONCEPTS = [
    {"passport", "travel", "documents", "document", "visa"},
    {"filter", "furnace", "hvac", "air"},
    {"vet", "ear", "cimi", "dog"},
    {"wifi", "password", "router", "internet"},
]


def fake_vector(text: str) -> list[float]:
    words = {w.strip(".,?!'s").lower() for w in text.replace("search_query:", "").split()}
    return [1.0 if words & c else 0.0 for c in CONCEPTS] + [0.01]


class FakeClient:
    """Chat replies come from a script; embeddings from fake_vector."""

    def __init__(self, script, embeddings=True):
        self.script = list(script)
        self.requests = []
        self.embed_calls = 0
        self.chat = NS(completions=NS(create=self._create))
        self.embeddings = NS(create=self._embed)
        self.can_embed = embeddings

    async def _create(self, **kwargs):
        self.requests.append(kwargs)
        step = self.script.pop(0)
        return NS(choices=[NS(message=NS(content=step, tool_calls=None))])

    async def _embed(self, model, input):
        self.embed_calls += 1
        if not self.can_embed:
            raise RuntimeError("model not loaded")
        return NS(data=[NS(embedding=fake_vector(t)) for t in input])


def make(tmp_path, script, embed_model="nomic-embed", embeddings=True):
    persona = tmp_path / "persona.md"
    persona.write_text("You are Jarvis.")
    s = Settings(data_dir=tmp_path, persona_path=persona, llm_model="fake-model", user_name="sir",
                 auto_memory=True, embed_model=embed_model)
    client = FakeClient(script, embeddings)
    return build(s, client=client), client


def actions(*items) -> str:
    return json.dumps({"actions": list(items)})


def run(coro):
    return asyncio.run(coro)


def test_saves_what_was_said_in_passing_after_the_reply(tmp_path):
    j, client = make(tmp_path, [
        "Noted, sir.",
        actions({"op": "add", "text": "The passport is in the blue folder in the office closet."}),
    ])

    async def go():
        reply = await j.brain.respond("I put the passport in the blue folder in the office closet")
        await j.brain.notebook.wait()
        return reply

    assert run(go()) == "Noted, sir."
    assert [n["text"] for n in j.memory.list_notes()] == ["The passport is in the blue folder in the office closet."]
    capture = client.requests[1]
    assert "User said: I put the passport" in capture["messages"][1]["content"]
    assert capture["temperature"] == 0


def test_finds_notes_by_meaning_not_just_keywords(tmp_path):
    j, _ = make(tmp_path, [])
    j.memory.add_note("The passport is in the blue folder in the office closet.")
    j.memory.add_note("The furnace takes a 16x25x1 filter.")
    found = run(j.brain.notebook.search("where are my travel documents?"))
    assert found[0]["text"].startswith("The passport")
    found = run(j.brain.notebook.search("what size air filter do we need"))
    assert found[0]["text"].startswith("The furnace")


def test_related_notes_go_into_the_prompt(tmp_path):
    j, client = make(tmp_path, ["In the blue folder, sir.", actions()])
    j.memory.add_note("The passport is in the blue folder in the office closet.")

    async def go():
        await j.brain.respond("where did I leave my travel documents")
        await j.brain.notebook.wait()

    run(go())
    assert "The passport is in the blue folder" in client.requests[0]["messages"][-1]["content"]


def test_out_of_date_note_is_updated_not_duplicated(tmp_path):
    j, client = make(tmp_path, [])
    old = j.memory.add_note("The passport is in the blue folder in the office closet.")
    client.script = ["Very good, sir.",
                     actions({"op": "update", "id": old, "text": "The passport is in the safe in the bedroom."})]

    async def go():
        await j.brain.respond("I moved the passport into the safe in the bedroom")
        await j.brain.notebook.wait()

    run(go())
    assert [n["text"] for n in j.memory.list_notes()] == ["The passport is in the safe in the bedroom."]
    assert f"#{old}: The passport is in the blue folder" in client.requests[1]["messages"][0]["content"]


def test_guards_against_duplicates_and_made_up_ids(tmp_path):
    j, _ = make(tmp_path, [])
    nb = j.brain.notebook
    keep = j.memory.add_note("The furnace takes a 16x25x1 filter.")
    other = j.memory.add_note("The wifi password is on the router.")
    related = [{"id": keep, "text": "The furnace takes a 16x25x1 filter."}]
    done = nb.apply([
        {"op": "add", "text": "The furnace takes a 16x25x1 filter."},   # already saved
        {"op": "delete", "id": other},                                  # not shown to the model
        {"op": "update", "id": "nonsense", "text": "x"},
    ], related)
    assert done == []
    assert len(j.memory.list_notes()) == 2


def test_small_talk_and_scheduled_prompts_are_not_captured(tmp_path):
    j, client = make(tmp_path, ["Evening, sir.", "Here's your briefing, sir."])

    async def go():
        await j.brain.respond("hey thanks")
        await j.brain.respond("[Morning briefing, not said by the user] Give the briefing.")
        await j.brain.notebook.wait()

    run(go())
    assert len(client.requests) == 2  # no capture calls


def test_falls_back_to_keywords_when_the_embedding_model_is_missing(tmp_path):
    j, client = make(tmp_path, [], embeddings=False)
    j.memory.add_note("The furnace takes a 16x25x1 filter.")
    assert run(j.brain.notebook.search("furnace filter size"))[0]["text"].startswith("The furnace")
    run(j.brain.notebook.search("furnace"))
    assert client.embed_calls == 1  # backs off instead of retrying every time


def test_no_embedding_model_means_keyword_search_only(tmp_path):
    j, client = make(tmp_path, [], embed_model="")
    j.memory.add_note("The furnace takes a 16x25x1 filter.")
    assert run(j.brain.notebook.search("furnace filter"))
    assert client.embed_calls == 0


def test_recall_tool_searches_by_meaning(tmp_path):
    j, _ = make(tmp_path, [])
    j.memory.add_note("The vet said to watch Cimi's left ear.")
    out = run(j.registry.get("recall").run(j.context(), {"query": "what did the vet say about the dog"}))
    assert "Cimi's left ear" in out


def test_vectors_follow_edits(tmp_path):
    j, _ = make(tmp_path, [])
    nid = j.memory.add_note("The furnace takes a 16x25x1 filter.")
    run(j.brain.notebook.search("filter"))
    j.memory.update_note(nid, "The passport is in the safe.")
    assert run(j.brain.notebook.search("travel documents"))[0]["id"] == nid


def test_parse_actions_tolerates_fences_and_junk():
    assert parse_actions('```json\n{"actions": [{"op": "add", "text": "x"}]}\n```') == [{"op": "add", "text": "x"}]
    assert parse_actions("Nothing to save.") == []
    assert parse_actions('{"actions": "nope"}') == []


# --- past conversations ---------------------------------------------------------
def say(j, session, user, reply, when):
    for role, text in (("user", user), ("assistant", reply)):
        j.memory._exec("INSERT INTO messages(session, role, content, created) VALUES (?, ?, ?, ?)",
                       (session, role, text, when))


def test_recall_finds_past_conversations_by_meaning_and_by_day(tmp_path):
    j, _ = make(tmp_path, [])
    say(j, "phone", "the furnace guy says the air filter is clogged", "I'll keep that in mind, sir.",
        "2026-11-20T16:00:00+00:00")
    say(j, "room:web", "the vet said to watch her ear", "Noted, sir.", "2026-11-25T18:30:00+00:00")
    say(j, "room:web", "what's the weather", "Sunny, sir.", "2026-11-25T19:00:00+00:00")
    recall = j.registry.get("recall")
    out = run(recall.run(j.context(), {"query": "what did the HVAC person say"}))
    assert "From past conversations:" in out and "air filter is clogged" in out and "typed" in out
    day = run(recall.run(j.context(), {"day": "2026-11-25"}))
    assert day.startswith("Conversations on 2026-11-25:") and "vet said" in day and "weather" in day
    assert "spoken" in day and "12:30 PM" in day                       # local times
    assert "No conversations" in run(recall.run(j.context(), {"day": "2026-11-01"}))
    both = run(recall.run(j.context(), {"day": "2026-11-25", "query": "vet"}))
    assert "vet said" in both and "weather" not in both


def test_keyword_search_works_without_an_embedding_model(tmp_path):
    j, _ = make(tmp_path, [], embed_model="")
    say(j, "phone", "the plumber is coming friday at 10", "Very good, sir.", "2026-11-20T16:00:00+00:00")
    found = run(j.brain.notebook.search_conversations("when is the plumber coming"))
    assert found and found[0]["said"].startswith("the plumber")


def test_one_conversation_across_devices(tmp_path):
    j, client = make(tmp_path, ["Pasta it is, sir.", actions(), "The pasta, sir.", actions()])

    async def go():
        await j.brain.respond("let's make pasta tonight", session="phone")
        await j.brain.notebook.wait()
        await j.brain.respond("what did I say we're making?", session="room:web")
        await j.brain.notebook.wait()

    run(go())
    room = client.requests[2]["messages"]
    assert any(m["content"] == "let's make pasta tonight" for m in room)


def test_relevant_old_conversations_show_up_by_themselves(tmp_path):
    j, client = make(tmp_path, ["The ear, sir.", actions()])
    say(j, "room:web", "the vet said to watch her ear", "Noted, sir.", "2026-11-25T18:30:00+00:00")
    run(j.brain.notebook._exchange_vectors(backfill=64))   # the background pass indexes past exchanges

    async def go():
        await j.brain.respond("what did the vet tell me about the dog?")
        await j.brain.notebook.wait()

    run(go())
    sent = client.requests[0]["messages"][-1]["content"]
    assert "Earlier conversations:" in sent and "the vet said to watch her ear" in sent


def test_new_exchanges_get_indexed(tmp_path):
    j, client = make(tmp_path, ["Noted, sir.", actions()])

    async def go():
        await j.brain.respond("the spare key is in the blue tin")
        await j.brain.notebook.wait()

    run(go())
    assert j.memory._query("SELECT COUNT(*) AS n FROM exchange_vectors")[0]["n"] == 1
