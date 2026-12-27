"""The web app: sign-in, and reading and editing everything by hand through the API."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("starlette")

from asgi_client import Client  # noqa: E402
from jarvis.notify import Notifier  # noqa: E402
from jarvis.web import WebAuth, create_web_app, wav_bytes  # noqa: E402
from test_core import make  # noqa: E402

CHI = ZoneInfo("America/Chicago")


def run(coro):
    return asyncio.run(coro)


def app_client(tmp_path, replies=()):
    j, fake = make(tmp_path, list(replies))
    j.settings.web_password = "pw"
    c = Client(create_web_app(j))
    return j, c


def signed_in(tmp_path, replies=()):
    j, c = app_client(tmp_path, replies)
    assert c.post("/api/login", json={"password": "pw"}).status_code == 200
    return j, c


def test_sign_in_and_sessions(tmp_path):
    j, _ = make(tmp_path, [])
    auth = WebAuth(j.memory, "correct horse")
    assert auth.login("wrong") is None
    token = auth.login("correct horse")
    assert token and auth.check(token) and not auth.check("forged")
    assert token not in (j.memory.get("web_sessions") or "")
    auth.logout(token)
    assert not auth.check(token)
    assert WebAuth(j.memory, "").login("") is None  # no password set: the app stays locked


def test_lockout_after_repeated_wrong_passwords(tmp_path):
    j, _ = make(tmp_path, [])
    auth = WebAuth(j.memory, "pw")
    for _ in range(10):
        auth.login("nope")
    assert auth.locked_out() and auth.login("pw") is None


def test_routes_need_sign_in(tmp_path):
    _, c = app_client(tmp_path)
    assert c.get("/").status_code == 200 and "Jarvis" in c.get("/").text
    assert c.get("/app.js").status_code == 200
    assert c.get("/api/agenda").status_code == 401
    assert c.post("/api/login", json={"password": "bad"}).status_code == 401
    assert c.post("/api/login", json={"password": "pw"}).status_code == 200
    assert c.get("/api/me").json()["ok"] is True
    c.post("/api/logout")
    assert c.get("/api/me").status_code == 401


def test_calendar_add_edit_skip_delete(tmp_path):
    j, c = signed_in(tmp_path)
    today = datetime.now(CHI).date()
    r = c.post("/api/events", json={"title": "Dentist", "date": today.isoformat(), "start": "15:00",
                                    "end": "15:30", "location": "Smile Dental"})
    assert r.status_code == 200, r.text
    ev = r.json()
    assert ev["title"] == "Dentist" and ev["start"] == "15:00" and ev["end"] == "15:30"
    titles = [i.get("title") for i in c.get("/api/agenda").json()["days"][0]["items"]]
    assert "Dentist" in titles
    ev = c.put(f"/api/events/{ev['id']}", json={**ev, "title": "Dentist (moved)", "start": "16:00",
                                                 "end": "16:45"}).json()
    assert ev["title"] == "Dentist (moved)" and ev["start"] == "16:00"
    assert c.post("/api/events", json={"title": "", "date": today.isoformat()}).status_code == 400
    bad = c.post("/api/events", json={"title": "x", "date": today.isoformat(), "start": "10:00", "end": "09:00"})
    assert bad.status_code == 400 and "after the start" in bad.json()["error"]

    weekly = c.post("/api/events", json={"title": "Book club", "date": today.isoformat(), "start": "19:00",
                                         "repeat": "weekly"}).json()
    assert weekly["repeat"] == "weekly" and weekly["repeat_text"] == "every week"
    next_week = (today + timedelta(days=7)).isoformat()
    assert c.post(f"/api/events/{weekly['id']}/skip", json={"date": next_week}).status_code == 200
    week2 = c.get(f"/api/agenda?start={next_week}&days=1").json()["days"][0]["items"]
    assert "Book club" not in [i.get("title") for i in week2]
    in_two = c.get(f"/api/agenda?start={(today + timedelta(days=14)).isoformat()}&days=1").json()
    assert "Book club" in [i.get("title") for i in in_two["days"][0]["items"]]

    allday = c.post("/api/events", json={"title": "Trip", "date": today.isoformat(), "all_day": True,
                                         "end_date": (today + timedelta(days=2)).isoformat()}).json()
    assert allday["all_day"] and allday["end_date"] == (today + timedelta(days=2)).isoformat()
    assert c.delete(f"/api/events/{ev['id']}").status_code == 200
    assert c.get(f"/api/events/{ev['id']}").status_code == 404


def test_reminders_and_the_briefing_are_calendar_entries(tmp_path):
    j, c = signed_in(tmp_path)
    assert [x["name"] for x in c.get("/api/calendars").json()] == ["Ashish", "Household", "Work"]
    later = datetime.now(CHI) + timedelta(hours=2)
    rem = c.post("/api/events", json={"kind": "reminder", "title": "Call the vet", "date": later.date().isoformat(),
                                      "start": later.strftime("%H:%M")}).json()
    assert rem["kind"] == "reminder" and rem["start"] == later.strftime("%H:%M") and rem["calendar"] == "Ashish"
    assert j.memory.pending_reminders()[0]["text"] == "Call the vet"          # the scheduler sees it
    c.put(f"/api/events/{rem['id']}", json={"title": "Call the vet about Cimi", "date": later.date().isoformat(),
                                             "start": later.strftime("%H:%M"), "calendar": "household"})
    assert j.memory.pending_reminders()[0]["text"] == "Call the vet about Cimi"
    assert c.get(f"/api/events/{rem['id']}").json()["calendar"] == "Household"
    bins = c.post("/api/events", json={"kind": "reminder", "title": "Bins out", "date": "2026-12-01", "start": "19:00",
                                       "repeat": "FREQ=WEEKLY;BYDAY=TU", "skip_holidays": True}).json()
    assert bins["skip_holidays"] and bins["repeat"] == "FREQ=WEEKLY;BYDAY=TU" and bins["repeat_text"] == "every week on Tuesday"
    assert c.post("/api/events", json={"kind": "reminder", "title": "x", "date": "2026-12-01", "start": "19:00",
                                       "calendar": "Nope"}).status_code == 400
    briefing = j.memory._query("SELECT id FROM events WHERE kind='briefing'")[0]["id"]
    assert c.delete(f"/api/events/{briefing}").status_code == 400          # briefing: pause, don't delete
    b = c.get(f"/api/events/{briefing}").json()
    c.put(f"/api/events/{briefing}", json={**b, "paused": True})
    assert c.get(f"/api/events/{briefing}").json()["paused"]
    off = c.post("/api/events", json={"kind": "time_off", "title": "Holidays", "date": "2026-12-16",
                                      "end_date": "2027-01-04"}).json()
    assert off["all_day"] and off["end_date"] == "2027-01-04"
    shown = c.get("/api/agenda?start=2026-12-21&days=1").json()["days"][0]["items"]
    assert not [i for i in shown if i["type"] in ("time off", "morning briefing")]   # not on the page; Jarvis still knows
    assert c.delete(f"/api/events/{bins['id']}").status_code == 200


def test_trackers(tmp_path):
    j, c = signed_in(tmp_path)
    r = c.post("/api/trackers", json={"name": "Cimi's medicine", "every": "6 hours", "max": 4,
                                      "not_before": True}).json()
    [t] = r["trackers"]
    assert t["name"] == "Cimi's medicine" and t["max"] == 4 and t["not_before"] and t["every"] == "6 hours"
    r = c.post(f"/api/trackers/{t['id']}/log", json={}).json()
    assert r["result"].startswith("Logged.") and "next allowed" in r["trackers"][0]["status"]
    r = c.post(f"/api/trackers/{t['id']}/log", json={}).json()
    assert "(That was early.)" in r["result"]
    assert "1 in the last" in c.post(f"/api/trackers/{t['id']}/undo").json()["result"]
    r = c.put(f"/api/trackers/{t['id']}", json={"name": "Cimi's meds", "every": "8 hours"}).json()
    assert r["trackers"][0]["name"] == "Cimi's meds" and r["trackers"][0]["max"] is None
    assert c.post("/api/trackers", json={"name": "x", "every": "soonish"}).status_code == 400
    assert c.delete(f"/api/trackers/{t['id']}").json()["trackers"] == []


def test_lists(tmp_path):
    j, c = signed_in(tmp_path)
    lists = c.post("/api/lists", json={"name": "shopping"}).json()
    lid = lists[0]["id"]
    assert lists[0]["name"] == "Shopping"
    c.post(f"/api/lists/{lid}/items", json={"text": "milk"})
    lists = c.post(f"/api/lists/{lid}/items", json={"text": "eggs"}).json()
    milk = [i for i in lists[0]["items"] if i["text"] == "milk"][0]
    lists = c.put(f"/api/items/{milk['id']}", json={"done": True}).json()
    assert [i["text"] for i in lists[0]["items"]] == ["eggs", "milk"]  # done items sink
    lists = c.post(f"/api/lists/{lid}/clear").json()
    assert [i["text"] for i in lists[0]["items"]] == ["eggs"]
    c.put(f"/api/lists/{lid}", json={"name": "Groceries"})
    assert c.get("/api/lists").json()[0]["name"] == "Groceries"
    assert c.delete(f"/api/lists/{lid}").json() == []


def test_lists_through_jarvis_tools(tmp_path):
    j, _ = make(tmp_path, [])
    ctx = j.context()
    call = lambda name, **a: run(j.registry.get(name).run(ctx, a))  # noqa: E731
    assert call("add_to_list", list="shopping", items=["milk", "eggs"]) == "Added to Shopping: milk, eggs."
    assert "1 already on it" in call("add_to_list", list="shopping list", items=["Milk"])
    assert call("check_off", list="shopping", items=["milk"]) == "Ticked off: milk."
    assert call("show_lists", list="shopping") == "Shopping (list #1): eggs (1 ticked off)"
    assert "1 ticked-off item(s)" in call("remove_from_list", list="shopping", clear_done=True)
    assert j.registry.get("delete_list").requires_approval({"list": "shopping"})


def test_memory(tmp_path):
    j, c = signed_in(tmp_path)
    c.post("/api/memory/facts", json={"text": "The user's dog is Cimi."})
    c.post("/api/memory/notes", json={"text": "The boiler was serviced in March."})
    mem = c.get("/api/memory").json()
    fact, note = mem["facts"][0], mem["notes"][0]
    assert fact["text"] == "The user's dog is Cimi." and "boiler" in note["text"]
    c.put(f"/api/memory/facts/{fact['id']}", json={"text": "The user's dog is Cimi (also spelled Simi)."})
    c.put(f"/api/memory/notes/{note['id']}", json={"text": "The furnace was serviced in March."})
    assert c.get("/api/memory?q=furnace").json()["notes"][0]["text"].startswith("The furnace")
    assert c.get("/api/memory?q=boiler").json()["notes"] == []          # search index follows edits
    assert c.put(f"/api/memory/facts/{fact['id']}", json={"text": " "}).status_code == 400
    c.delete(f"/api/memory/facts/{fact['id']}")
    c.delete(f"/api/memory/notes/{note['id']}")
    assert c.get("/api/memory").json() == {"facts": [], "notes": []}
    assert c.post("/api/memory/secrets", json={"text": "x"}).status_code == 404


def test_approvals_and_chat(tmp_path):
    j, c = signed_in(tmp_path, ["Righto, sir."])
    for i in range(4):
        j.memory.add_note(f"n{i}")
    run(j.gate.request("forget", {"note_ids": [1, 2, 3, 4]}))
    [a] = c.get("/api/approvals").json()
    assert a["tool"] == "forget" and a["args"] == {"note_ids": [1, 2, 3, 4]}
    assert c.get("/api/agenda").json()["approvals"] == 1
    c.post(f"/api/approvals/{a['id']}/approve")
    assert c.get("/api/approvals").json() == [] and j.memory.get_note(1) is None
    assert c.post("/api/chat", json={"text": "hello"}).json() == {"reply": "Righto, sir."}
    assert [m["text"] for m in c.get("/api/history").json()["messages"]] == ["hello", "Righto, sir."]


def test_wav_bytes_is_a_wav():
    import numpy as np
    data = wav_bytes(np.zeros(2400, dtype=np.int16), 24000)
    assert data[:4] == b"RIFF" and data[8:12] == b"WAVE"


def test_push_notifications_with_and_without_voice():
    sent, files = [], []
    n = Notifier("https://ntfy.example.com", "jarvis-test", "tk_x", "https://jarvis.example.com",
                 sender=sent.append)
    n.file_sender = lambda headers, data: files.append((headers, data))
    run(n.announcement("Pardon me, sir. Dentist in 10 minutes."))
    assert sent[0] == {"topic": "jarvis-test", "title": "Jarvis", "priority": 3, "tags": ["bell"],
                       "message": "Pardon me, sir. Dentist in 10 minutes.", "click": "https://jarvis.example.com/"}

    async def clip(text):
        return b"RIFF....WAVE"
    n.voice = clip
    run(n.announcement("Café at 5 — don't forget."))
    headers, data = files[0]
    assert data == b"RIFF....WAVE" and headers["X-Filename"] == "jarvis.wav"
    assert headers["X-Message"].startswith("=?UTF-8?B?")      # non-ASCII text survives the header
    run(n.approval(3, "cancel_event", {"event_id": 191}))
    assert sent[-1]["priority"] == 4 and sent[-1]["click"] == "https://jarvis.example.com/#approvals"

    def broken(headers, data):
        raise OSError("attachments not enabled")
    n.file_sender = broken
    run(n.announcement("Fallback"))
    assert sent[-1]["message"] == "Fallback"                  # falls back to a text push


def test_doorbell_picture_carries_a_link_to_jarvis_voice(tmp_path):
    from jarvis.clips import Clips
    sent, files = [], []
    n = Notifier("https://ntfy.example.com", "jarvis-test", "", "https://jarvis.example.com", sender=sent.append)
    n.file_sender = lambda headers, data: files.append((headers, data))
    n.clips = Clips(tmp_path / "clips")

    async def clip(text):
        return b"RIFF....WAVE"
    n.voice = clip
    run(n.spoken_picture("The doorbell, sir: a courier.", b"\xff\xd8jpeg", title="Front door", tags=["door"]))
    headers, data = files[0]
    assert data == b"\xff\xd8jpeg" and headers["X-Filename"] == "door.jpg" and headers["X-Tags"] == "door"
    cid = headers["X-Click"].split("#hear=")[1]
    assert n.clips.audio(cid) == b"RIFF....WAVE"              # what the phone fetches and plays
    n.voice = None
    run(n.spoken_picture("The doorbell, sir.", b"\xff\xd8jpeg"))
    assert files[-1][0]["X-Click"] == "https://jarvis.example.com/"   # no voice: the phone reads it itself


def test_list_items_are_in_the_context_so_no_tool_call_is_needed(tmp_path):
    from test_core import make, run
    j, client = make(tmp_path, ["Milk, eggs and chicken, sir."])
    run(j.registry.get("add_to_list").run(j.context(), {"list": "Shopping", "items": ["milk", "eggs", "chicken"]}))
    run(j.registry.get("add_to_list").run(j.context(), {"list": "Hardware", "items": []}))
    run(j.brain.respond("anything I still need from the shops?"))
    sent = client.requests[0]["messages"][-1]["content"]
    assert "- Shopping: milk, eggs, chicken" in sent and "- Hardware: empty" in sent


def test_history_covers_every_device_with_times_and_pages_back(tmp_path):
    from test_core import make
    j, _ = make(tmp_path, [])
    j.settings.web_password = "pw"
    m = j.memory
    for i in range(60):
        m.log("phone", "user", f"typed {i}")
    m.log("room:web", "user", "spoken hello")
    m.log("room:web", "assistant", "Hello, sir.")
    m.log("room:web", "user", "[Morning briefing, not said by the user] Give the user their briefing")
    m.log("selftest", "user", "How are you today?")
    m.log("phone", "tool", "get_time() -> 3 PM")
    c = Client(create_web_app(j))
    c.post("/api/login", json={"password": "pw"})
    page = c.get("/api/history").json()
    msgs = page["messages"]
    assert page["older"] and not page["newer"] and len(msgs) == 50
    assert msgs[-1] == {**msgs[-1], "role": "auto", "text": "Morning briefing", "source": "Spoken"}
    assert (msgs[-2]["text"], msgs[-2]["source"]) == ("Hello, sir.", "Spoken")
    assert msgs[0]["source"] == "Typed" and msgs[0]["at"]
    assert not any("How are you" in x["text"] or "get_time" in x["text"] for x in msgs)
    older = c.get(f"/api/history?before={msgs[0]['id']}").json()
    assert not older["older"] and older["newer"] and older["messages"][0]["text"] == "typed 0"


def test_pages_know_their_version_so_they_reload_after_an_update(tmp_path):
    from jarvis.web import app_version
    from test_core import make
    j, _ = make(tmp_path, [])
    j.settings.web_password = "pw"
    c = Client(create_web_app(j))
    v = app_version()
    assert v.count(".") == 2
    page = c.get("/").text
    assert f'<meta name="jarvis-version" content="{v}">' in page
    assert f'src="/app.js?v={v}"' in page and f'href="/style.css?v={v}"' in page
    assert "checkVersion" in c.get(f"/app.js?v={v}").text
    assert c.post("/api/login", json={"password": "pw"}).headers["x-jarvis-version"] == v


def test_history_search_jump_filter_and_actions(tmp_path):
    from test_core import make
    j, _ = make(tmp_path, [])
    j.settings.web_password = "pw"
    m = j.memory
    m.log("phone", "user", "I gave Cimi her medicine")
    m.log("phone", "tool", 'log_event({"name": "Cimi\'s medicine"}) -> Logged. Next due 4 PM')
    m.log("phone", "assistant", "Logged, sir.")
    m.log("phone", "tool", "[memory] added note #3: The plumber is coming Friday.")
    for i in range(40):
        m.log("room:web", "user", f"spoken {i}")
    m.log("phone", "user", "add milk")
    m.log("phone", "tool", "quick_command() -> Added milk to your shopping list, sir.")
    m.log("phone", "assistant", "Added milk to your shopping list, sir.")
    c = Client(create_web_app(j))
    c.post("/api/login", json={"password": "pw"})

    hits = c.get("/api/history?q=cimi").json()["results"]
    assert [h["text"] for h in hits] == ["I gave Cimi her medicine"]
    page = c.get(f"/api/history?around={hits[0]['id']}").json()
    assert page["target"] == hits[0]["id"] and page["newer"] and not page["older"]
    reply = next(x for x in page["messages"] if x["text"] == "Logged, sir.")
    assert [a["label"] for a in reply["actions"]] == ["Logged Cimi's medicine", "Saved a note"]
    assert reply["actions"][1]["detail"] == "The plumber is coming Friday."

    typed = c.get("/api/history?source=typed").json()["messages"]
    assert all(x["source"] == "Typed" for x in typed) and len(typed) == 4
    assert typed[-1]["actions"][0]["label"] == "Done without the model"
    assert all(x["source"].startswith("Spoken") for x in c.get("/api/history?source=spoken").json()["messages"])

    today = c.get("/api/history?day=2000-01-01").json()
    assert today["target"] == hits[0]["id"]          # first message on or after that day
    assert c.get("/api/history?q=x").status_code == 400


def test_action_tags_say_what_really_happened():
    from jarvis.web import _action
    asked = _action('control_home({"action": "unlock", "target": "front door"}) -> Approval #7 requested. The action '
                    'has NOT been done yet.')
    assert asked["label"] == "Asked your OK: unlock front door"
    done = _action('control_home({"action": "off", "target": "kitchen lights"}) -> Done: Kitchen lights off.')
    assert done["label"] == "Turned off kitchen lights"
    failed = _action('control_home({"action": "on", "target": "porch"}) -> No device matches "porch".')
    assert failed["label"].endswith("(failed)")
    assert _action("[approval #7 approved] Done: Front door unlocked.")["label"] == "Approved and done"
    assert _action("[approval #7 approved] Error: lock unavailable")["label"] == "Approved, but it failed"
    assert _action("[action check] withheld: The door is unlocked now.")["label"] == "Stopped a false 'done'"
    assert _action("[action check] The door is unlocked now.") is None


def test_tapping_a_voiced_push_opens_jarvis_reading_it(tmp_path):
    from jarvis.clips import Clips

    files = []
    n = Notifier("https://ntfy.example.com", "jarvis-test", "", "https://jarvis.example.com", sender=lambda p: None)
    n.file_sender = lambda headers, data: files.append(headers)

    async def clip(text):
        return b"RIFF-clip"
    n.voice = clip
    j, c = signed_in(tmp_path)
    n.clips = Clips(j.settings.data_dir / "clips")
    run(n.announcement("Take the bins out."))
    click = files[0]["X-Click"]
    assert click.startswith("https://jarvis.example.com/#hear=")
    cid = click.split("hear=")[1]
    assert c.get(f"/api/clips/{cid}").json() == {"text": "Take the bins out."}
    r = c.get(f"/api/clips/{cid}/audio")
    assert r.status_code == 200 and r.content == b"RIFF-clip"
    assert c.get("/api/clips/nope-not-real/audio").status_code == 404
    assert c.get("/api/clips/../../jarvis.db").status_code == 404     # no path tricks


def test_notification_sound_download(tmp_path):
    class Hub:
        async def voice_clip(self, text):
            return f"RIFF:{text}".encode()
    j, _ = make(tmp_path, [])
    j.settings.web_password = "pw"
    c = Client(create_web_app(j, hub=Hub()))
    assert c.get("/api/ringtone").status_code == 401                  # needs sign-in
    c.post("/api/login", json={"password": "pw"})
    r = c.get("/api/ringtone?text=Pardon%20me%2C%20sir.")
    assert r.content == b"RIFF:Pardon me, sir." and "attachment" in r.headers.get("content-disposition", "")


def test_phone_app_setup_and_next_up(tmp_path):
    j, c = signed_in(tmp_path)
    j.settings.ntfy_url, j.settings.ntfy_topic = "https://ntfy.example.com", "jarvis-test"
    setup = c.get("/api/phone").json()
    assert setup["ntfy_url"] == "https://ntfy.example.com" and setup["ntfy_topic"] == "jarvis-test"
    later = (datetime.now(CHI) + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")
    c.post("/api/events", json={"kind": "reminder", "title": "Call the vet", "date": later[:10], "start": later[11:]})
    nxt = c.get("/api/phone/next").json()
    assert nxt["what"] == "Call the vet" and nxt["kind"] == "reminder" and nxt["when"]


def test_phone_downloads_the_rooms_wake_word_model(tmp_path, monkeypatch):
    import jarvis.web as web
    models = tmp_path / "models"
    models.mkdir()
    for name in ("melspectrogram.onnx", "embedding_model.onnx", "hey_jarvis_v0.1.onnx", "alexa_v0.1.onnx"):
        (models / name).write_bytes(name.encode())
    monkeypatch.setattr(web, "wake_model_folder", lambda: models)
    j, c = signed_in(tmp_path)
    info = c.get("/api/phone/wakeword").json()
    assert info["files"] == {"mel": "melspectrogram.onnx", "embedding": "embedding_model.onnx",
                             "wake": "hey_jarvis_v0.1.onnx"}
    assert c.get("/api/phone/wakeword/hey_jarvis_v0.1.onnx").content == b"hey_jarvis_v0.1.onnx"
    assert c.get("/api/phone/wakeword/alexa_v0.1.onnx").status_code == 404     # only the files it needs
    assert c.get("/api/phone/wakeword/..%2F..%2Fjarvis.db").status_code == 404


def test_quiet_hours_from_the_app_and_by_talking(tmp_path):
    from jarvis.app import apply_quiet_hours
    j, c = signed_in(tmp_path)
    assert c.get("/api/quiet-hours").json() == {"start": "22:00", "end": "07:00"}
    r = c.post("/api/quiet-hours", json={"start": "23:00", "end": "06:30"}).json()
    assert r["said"] == "Quiet hours are now 11:00 PM to 6:30 AM." and j.settings.quiet_end == "06:30"
    assert c.post("/api/quiet-hours", json={"start": "26:00", "end": "06:30"}).status_code == 400
    # kept across a restart, and wins over .env
    j.settings.quiet_start, j.settings.quiet_end = "22:00", "07:00"
    apply_quiet_hours(j.memory, j.settings)
    assert (j.settings.quiet_start, j.settings.quiet_end) == ("23:00", "06:30")


def test_the_chat_shows_what_became_of_things_heard_without_an_answer(tmp_path):
    j, _ = make(tmp_path, [])
    j.settings.web_password = "pw"
    j.memory.log_heard("room:office", "Stop.", "Ended the conversation")
    j.memory.log("room:office", "user", "What time is it?")
    j.memory.log("room:office", "tool", "quick_command() -> It's 1:19 AM, sir.")
    j.memory.log("room:office", "assistant", "It's 1:19 AM, sir.")
    c = Client(create_web_app(j))
    c.post("/api/login", json={"password": "pw"})
    msgs = c.get("/api/history").json()["messages"]
    stop = next(m for m in msgs if m["text"] == "Stop.")
    assert stop["role"] == "user" and stop["actions"] == [{"label": "Ended the conversation", "detail": "Ended the conversation"}]
    reply = next(m for m in msgs if m["role"] == "assistant")
    assert [a["label"] for a in reply["actions"]] == ["Done without the model"]       # not mixed in
