"""The phone app: sign-in, what it shows, tracker taps, approvals, push notifications."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import pytest

from jarvis.notify import Notifier
from jarvis.web import WebAuth, WebService, wav_bytes
from test_core import make


def run(coro):
    return asyncio.run(coro)


def test_sign_in_and_sessions(tmp_path):
    j, _ = make(tmp_path, [])
    auth = WebAuth(j.memory, "correct horse")
    assert auth.login("wrong") is None
    token = auth.login("correct horse")
    assert token and auth.check(token) and not auth.check("forged")
    assert "correct horse" not in (j.memory.get("web_sessions") or "") and token not in j.memory.get("web_sessions")
    auth.logout(token)
    assert not auth.check(token)
    off = WebAuth(j.memory, "")              # no password set: the app stays locked
    assert off.login("") is None and not off.check(token)


def test_lockout_after_repeated_wrong_passwords(tmp_path):
    j, _ = make(tmp_path, [])
    auth = WebAuth(j.memory, "pw")
    for _ in range(10):
        auth.login("nope")
    assert auth.locked_out() and auth.login("pw") is None


def test_today_trackers_and_approvals(tmp_path):
    j, _ = make(tmp_path, [])
    from jarvis.events import save_event
    soon = datetime.now().replace(second=0, microsecond=0) + timedelta(hours=1)
    save_event(j.memory, title="Dentist", start=soon, end=soon + timedelta(minutes=30), all_day=False,
               tz=j.settings.timezone)
    svc = WebService(j)
    run(j.registry.get("setup_tracker").run(j.context(), {"name": "AC filter", "every": "90 days"}))
    data = svc.today()
    assert len(data["days"]) == 7 and data["days"][0]["heading"].startswith("Today")
    titles = [i.get("title") for d in data["days"] for i in d["items"]]
    assert "Dentist" in titles
    [tracker] = data["trackers"]
    assert tracker["name"] == "AC filter" and "never logged" in tracker["status"]
    assert run(svc.log_tracker(tracker["id"])).startswith("Logged.")
    assert "next due" in svc.trackers()[0]["status"]
    for i in range(4):
        j.memory.add_note(f"n{i}")
    run(j.gate.request("forget", {"note_ids": [1, 2, 3, 4]}))
    [a] = svc.approvals()
    assert a["tool"] == "forget" and a["args"] == {"note_ids": [1, 2, 3, 4]}
    run(svc.approve(a["id"]))
    assert svc.approvals() == [] and j.memory.get_note(1) is None


def test_wav_bytes_is_a_wav():
    import numpy as np
    data = wav_bytes(np.zeros(2400, dtype=np.int16), 24000)
    assert data[:4] == b"RIFF" and data[8:12] == b"WAVE"


def test_push_notifications():
    sent = []
    n = Notifier("https://ntfy.example.com", "jarvis-test", "tk_x", "https://jarvis.example.com",
                 sender=sent.append)
    run(n.announcement("Pardon me, sir. Dentist in 10 minutes."))
    run(n.approval(3, "cancel_event", {"event_id": 191}))
    assert sent[0] == {"topic": "jarvis-test", "title": "Jarvis", "priority": 3, "tags": ["bell"],
                       "message": "Pardon me, sir. Dentist in 10 minutes.", "click": "https://jarvis.example.com/"}
    assert sent[1]["priority"] == 4 and sent[1]["click"] == "https://jarvis.example.com/#approvals"
    assert "cancel event" in sent[1]["message"]


def test_http_routes(tmp_path):
    pytest.importorskip("fastapi")
    pytest.importorskip("multipart")
    from fastapi.testclient import TestClient

    from jarvis.web import create_web_app
    j, _ = make(tmp_path, ["Righto, sir."])
    j.settings.web_password = "pw"
    client = TestClient(create_web_app(j))
    assert client.get("/api/today").status_code == 401
    assert client.get("/").status_code == 200 and "Jarvis" in client.get("/").text
    assert client.post("/api/login", json={"password": "bad"}).status_code == 401
    assert client.post("/api/login", json={"password": "pw"}).status_code == 200
    assert client.get("/api/today").status_code == 200
    assert client.post("/api/chat", json={"text": "hello"}).json() == {"reply": "Righto, sir."}
    assert [m["text"] for m in client.get("/api/history").json()] == ["hello", "Righto, sir."]
