"""Promises: picked up from conversation, checked in on, closed, and editable in the app."""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from jarvis import promises as pr
from jarvis.web import create_web_app

from asgi_client import Client
from test_notebook import actions, make as make_nb
from test_scheduler import at, setup

CHI = ZoneInfo("America/Chicago")


def run(coro):
    return asyncio.run(coro)


def test_when_is_a_day_a_time_or_nothing():
    assert pr.parse_when("2026-12-01", CHI) == (None, "2026-12-01")
    due, day = pr.parse_when("2026-12-01T15:00", CHI)
    assert day is None and due == "2026-12-01T21:00:00+00:00"
    assert pr.parse_when("", CHI) == (None, None)
    assert pr.parse_when("someday", CHI) == (None, None)


def test_said_in_passing_becomes_a_promise_and_saying_its_done_closes_it(tmp_path):
    j, client = make_nb(tmp_path, [
        "Very good, sir.",
        actions({"op": "promise", "text": "email Julie the quote", "when": "2026-12-01"}),
    ])

    async def go(text):
        await j.brain.respond(text)
        await j.brain.notebook.wait()

    run(go("I need to email Julie the quote tomorrow"))
    [p] = pr.open_promises(j.memory)
    assert (p["text"], p["due_day"]) == ("email Julie the quote", "2026-12-01")
    assert "Open promises:\n(none)" in client.requests[1]["messages"][0]["content"]

    client.script = ["Splendid, sir.", actions({"op": "promise_done", "id": p["id"]})]
    run(go("I sent Julie the quote this morning"))
    assert pr.open_promises(j.memory) == []
    assert f"#{p['id']}: email Julie the quote" in client.requests[3]["messages"][0]["content"]


def test_open_promises_are_in_jarvis_context(tmp_path):
    j, client = make_nb(tmp_path, ["You need to call the vet back, sir.", actions()])
    pr.add(j.memory, "call the vet back", "", CHI)

    async def go():
        await j.brain.respond("what do I still need to do?")
        await j.brain.notebook.wait()

    run(go())
    assert "- #1: call the vet back" in client.requests[0]["messages"][-1]["content"]


def test_no_duplicate_promises(tmp_path):
    j, _ = make_nb(tmp_path, [])
    pr.add(j.memory, "email Julie the quote", "", CHI)
    done = j.brain.notebook.apply([{"op": "promise", "text": "Email Julie the quote"},
                                   {"op": "promise_done", "id": 999}], [])
    assert done == [] and len(pr.open_promises(j.memory)) == 1


def test_timed_promise_is_asked_about_once_at_its_time(tmp_path):
    j, _, sch, said, clock = setup(tmp_path, [], at(2026, 12, 1, 14, 50))
    pr.add(j.memory, "pay the plumber", "2026-12-01T15:00", CHI)
    run(sch.tick())
    assert said == []
    clock.t = at(2026, 12, 1, 15, 0)
    run(sch.tick())
    run(sch.tick())
    assert said == ["Pardon me, sir. You said you'd pay the plumber. Done, or still on your list?"]


def test_timed_promise_waits_for_quiet_hours_to_end(tmp_path):
    j, _, sch, said, clock = setup(tmp_path, [], at(2026, 12, 1, 23, 30))
    j.settings.quiet_start, j.settings.quiet_end = "22:00", "07:00"
    pr.add(j.memory, "pay the plumber", "2026-12-01T23:00", CHI)
    run(sch.tick())
    assert said == []
    clock.t = at(2026, 12, 2, 7, 0)
    run(sch.tick())
    assert len(said) == 1


def test_briefing_asks_about_undated_and_due_promises_only(tmp_path):
    j, client, sch, said, clock = setup(tmp_path, ["Good morning, sir. ...", "Today..."], at(2026, 12, 1, 7, 0))
    pr.add(j.memory, "call the vet back", "", CHI)                       # no date: ask now
    pr.add(j.memory, "email Julie the quote", "2026-12-01", CHI)         # today: ask now
    pr.add(j.memory, "renew the car registration", "2026-12-04", CHI)    # Friday: not yet
    pr.add(j.memory, "pay the plumber", "2026-12-01T15:00", CHI)         # its own check-in later
    run(sch.briefing())
    prompt = client.requests[-1]["messages"][-1]["content"]   # the day: the briefing's last part
    assert "#1 call the vet back" in prompt and "#2 email Julie the quote" in prompt
    promised = prompt.split("Promises to ask about", 1)[1]
    assert "registration" not in promised and "plumber" not in promised


def test_briefing_without_promises_is_unchanged(tmp_path):
    j, client, sch, said, clock = setup(tmp_path, ["Good morning, sir.", "Today..."], at(2026, 12, 1, 7, 0))
    run(sch.briefing())
    assert not any("Promises to ask about" in r["messages"][-1]["content"] for r in client.requests)


def test_tools_close_and_move(tmp_path):
    j, _ = make_nb(tmp_path, [])
    pid = pr.add(j.memory, "call the vet back", "", CHI)
    tool = j.registry.get("update_promise")
    out = run(tool.run(j.context(), {"id": pid, "action": "move", "when": "2026-12-03"}))
    assert "moved" in out and pr.get(j.memory, pid)["due_day"] == "2026-12-03"
    assert "done" in run(tool.run(j.context(), {"id": pid, "action": "done"}))
    assert "already closed" in run(tool.run(j.context(), {"id": pid, "action": "drop"}))


def test_web_app_lists_edits_and_closes_promises(tmp_path):
    j, _ = make_nb(tmp_path, [])
    j.settings.web_password = "pw"
    c = Client(create_web_app(j))
    assert c.post("/api/login", json={"password": "pw"}).status_code == 200

    pid = c.post("/api/promises", json={"text": "email Julie the quote", "check_in": ""}).json()["id"]
    c.put(f"/api/promises/{pid}", json={"text": "email Julie the new quote", "check_in": "time",
                                         "time": "2026-12-01T15:00"})
    [p] = c.get("/api/promises").json()["promises"]
    assert (p["text"], p["check_in"], p["time"]) == ("email Julie the new quote", "time", "2026-12-01T15:00")
    assert p["when_text"].startswith("by 3 PM")

    assert c.post(f"/api/promises/{pid}/done").status_code == 200
    assert c.get("/api/promises").json()["promises"] == []
    assert c.post(f"/api/promises/{pid}/done").status_code == 404
    assert c.post("/api/promises", json={"text": " "}).status_code == 400
