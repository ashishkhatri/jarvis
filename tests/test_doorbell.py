"""The doorbell: brand-agnostic triggers from Home Assistant states, a snapshot, and the model's
description said in the rooms with the picture on the phone."""

from types import SimpleNamespace

import jarvis.doorbell as db
from jarvis.config import Settings
from jarvis.doorbell import Doorbell
from test_core import run


class FakeModel:
    def __init__(self, answers):
        self.answers = list(answers)
        self.seen = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **kw):
        self.seen.append(kw)
        msg = SimpleNamespace(content=self.answers.pop(0))
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


def make(tmp_path, monkeypatch, answers=(), **env):
    s = Settings(data_dir=tmp_path, persona_path=tmp_path / "p.md", llm_model="qwen", user_name="sir",
                 ha_url="http://ha:8123", ha_token="t",
                 doorbell_camera=env.get("camera", "camera.front_door"),
                 doorbell_ring=env.get("ring", "binary_sensor.doorbell"),
                 doorbell_motion=env.get("motion", "binary_sensor.door_person"))
    brain = SimpleNamespace(client=FakeModel(answers), profile={"think_off": {"reasoning_effort": "none"}})
    d = Doorbell(s, SimpleNamespace(enabled=True), brain)
    states = {}

    async def fake_request(method, url, headers, body=None, verify=True, timeout=10):
        entity = url.rsplit("/", 1)[1]
        return 200, states.get(entity)

    monkeypatch.setattr(db, "request_json", fake_request)
    fetched = []
    d.fetch = lambda url, headers, timeout: fetched.append((url, headers)) or b"\xff\xd8jpeg"
    said, pushed = [], []

    async def say(text):
        said.append(text)

    async def push(text, jpeg):
        pushed.append((text, jpeg))

    d.say, d.push_image = say, push
    return d, states, said, pushed, fetched


def st(state, changed):
    return {"state": state, "last_changed": changed}


def test_a_ring_is_said_with_who_it_is_and_the_picture_goes_to_the_phone(tmp_path, monkeypatch):
    d, states, said, pushed, fetched = make(tmp_path, monkeypatch, ["A delivery driver holding a box."])
    states["binary_sensor.doorbell"] = st("off", "t0")
    run(d.check())                                     # first look: just learns the state
    assert said == []
    states["binary_sensor.doorbell"] = st("on", "t1")
    run(d.check())
    assert said == ["The doorbell, sir: A delivery driver holding a box."]
    assert pushed == [(said[0], b"\xff\xd8jpeg")]
    assert fetched[0] == ("http://ha:8123/api/camera_proxy/camera.front_door?width=1024", {"Authorization": "Bearer t"})
    call = d.brain.client.seen[0]
    assert call["model"] == "qwen" and call["extra_body"] == {"reasoning_effort": "none"}
    assert call["messages"][0]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_a_ring_between_looks_still_counts(tmp_path, monkeypatch):
    d, states, said, _, _ = make(tmp_path, monkeypatch, ["Two kids."])
    states["binary_sensor.doorbell"] = st("off", "t0")
    run(d.check())
    states["binary_sensor.doorbell"] = st("off", "t2")  # went on and back off within the second
    run(d.check())
    assert said == ["The doorbell, sir: Two kids."]


def test_event_entities_fire_on_a_new_timestamp(tmp_path, monkeypatch):
    d, states, said, _, _ = make(tmp_path, monkeypatch, ["A man in a cap."], ring="event.front_door_ding", motion="")
    states["event.front_door_ding"] = st("2026-12-26T01:00:00+00:00", "a")
    run(d.check())
    states["event.front_door_ding"] = st("2026-12-26T01:05:00+00:00", "b")
    run(d.check())
    assert said == ["The doorbell, sir: A man in a cap."]


def test_motion_only_speaks_for_a_person_and_not_twice(tmp_path, monkeypatch):
    d, states, said, pushed, _ = make(tmp_path, monkeypatch, ["NOBODY", "A woman walking a dog."])
    states["binary_sensor.door_person"] = st("off", "t0")
    run(d.check())
    states["binary_sensor.door_person"] = st("on", "t1")
    run(d.check())
    assert said == [] and pushed == []                 # a tree moving: nothing
    states["binary_sensor.door_person"] = st("off", "t2")
    run(d.check())
    states["binary_sensor.door_person"] = st("on", "t3")
    run(d.check())
    assert said == ["Someone's at the door, sir: A woman walking a dog."]
    states["binary_sensor.door_person"] = st("off", "t4")
    run(d.check())
    states["binary_sensor.door_person"] = st("on", "t5")
    run(d.check())                                     # within the cooldown: not again, and no model call
    assert len(said) == 1 and len(d.brain.client.seen) == 2


def test_motion_in_quiet_hours_only_goes_to_the_phone(tmp_path, monkeypatch):
    d, states, said, pushed, _ = make(tmp_path, monkeypatch, ["A man at the door."])
    d.quiet = lambda: True
    states["binary_sensor.door_person"] = st("off", "t0")
    run(d.check())
    states["binary_sensor.door_person"] = st("on", "t1")
    run(d.check())
    assert said == [] and len(pushed) == 1


def test_a_ring_with_nobody_visible_is_still_said(tmp_path, monkeypatch):
    d, states, said, _, _ = make(tmp_path, monkeypatch, ["NOBODY"])
    states["binary_sensor.doorbell"] = st("off", "t0")
    run(d.check())
    states["binary_sensor.doorbell"] = st("on", "t1")
    run(d.check())
    assert said == ["Someone rang the doorbell, sir, but I can't see anyone."]


def test_any_snapshot_url_works_without_home_assistant(tmp_path, monkeypatch):
    d, _, _, _, fetched = make(tmp_path, monkeypatch, ["A courier."],
                               camera="http://admin:p%40ss@192.168.1.40/cgi-bin/snapshot.cgi", ring="", motion="")
    d.ha = SimpleNamespace(enabled=False)
    assert d.enabled
    assert run(d.visitor("ring")) == "The doorbell, sir: A courier."
    assert fetched[0][0] == "http://admin:p%40ss@192.168.1.40/cgi-bin/snapshot.cgi"


def test_snapshot_url_login_is_taken_from_the_url():
    seen = {}

    class Opener:
        def open(self, req, timeout):
            seen["url"] = req.full_url
            raise OSError("no camera here")

    import urllib.request

    orig = urllib.request.build_opener
    urllib.request.build_opener = lambda *handlers: seen.setdefault("handlers", handlers) and Opener()
    try:
        try:
            db._fetch("http://admin:p%40ss@192.168.1.40/cgi-bin/snapshot.cgi", {}, 1)
        except db.HttpError:
            pass
    finally:
        urllib.request.build_opener = orig
    assert seen["url"] == "http://192.168.1.40/cgi-bin/snapshot.cgi"      # no password in the request line
    assert any(isinstance(h, urllib.request.HTTPDigestAuthHandler) for h in seen["handlers"])


def test_asking_who_is_at_the_door(tmp_path, monkeypatch):
    from jarvis.doorbell import register_doorbell_tools
    from jarvis.tools import ToolContext, ToolRegistry

    d, _, _, pushed, _ = make(tmp_path, monkeypatch, ["Nobody's there? no: a man in a red hoodie.", "NOBODY"])
    reg = ToolRegistry()
    register_doorbell_tools(reg, d)
    ctx = ToolContext(memory=None, settings=d.settings)
    assert run(reg.get("look_at_door").run(ctx, {})).startswith("At the door: ")
    assert run(reg.get("look_at_door").run(ctx, {})) == "There's nobody at the door."
    assert len(pushed) == 2


def test_a_ring_is_said_even_if_the_camera_or_model_fails(tmp_path, monkeypatch):
    d, states, said, pushed, _ = make(tmp_path, monkeypatch, [])
    def broken(url, headers, timeout):
        raise db.HttpError("couldn't get the picture: timed out")
    d.fetch = broken
    states["binary_sensor.doorbell"] = st("off", "t0")
    run(d.check())
    states["binary_sensor.doorbell"] = st("on", "t1")
    run(d.check())
    assert said == ["Someone's at the door, sir. I couldn't get a look at the camera."] and pushed == []


def test_settings_that_cant_work_are_called_out(tmp_path, monkeypatch):
    d, states, _, _, _ = make(tmp_path, monkeypatch, [], ring="binary.sensor.doorbell_button", camera="camera.old")
    states["binary_sensor.door_person"] = st("off", "t0")
    states["camera.old"] = st("unavailable", "t0")
    problems = run(d.verify())
    assert problems == [
        "DOORBELL_RING=binary.sensor.doorbell_button doesn't exist in Home Assistant "
        "(check the spelling, e.g. binary_sensor. with an underscore)",
        "DOORBELL_CAMERA=camera.old is unavailable (disabled, or its integration was removed?)",
    ]


def test_one_visitor_ringing_twice_is_one_announcement(tmp_path, monkeypatch):
    d, states, said, pushed, _ = make(tmp_path, monkeypatch, ["A man in a white t-shirt.", "x"])
    states["binary_sensor.doorbell"] = st("off", "t0")
    run(d.check())
    for i, s in enumerate(["on", "off", "on"]):
        states["binary_sensor.doorbell"] = st(s, f"t{i + 1}")
        run(d.check())
    assert len(said) == 1 and len(pushed) == 1
    assert (tmp_path / "doorbell-last.jpg").read_bytes() == b"\xff\xd8jpeg"   # what he looked at, kept


def test_a_home_assistant_restart_is_not_a_ring(tmp_path, monkeypatch):
    d, states, said, pushed, _ = make(tmp_path, monkeypatch, [])
    states["binary_sensor.doorbell"] = st("off", "t0")
    run(d.check())
    del states["binary_sensor.doorbell"]                   # Home Assistant down: nothing comes back
    import jarvis.doorbell as dbm
    real = dbm.request_json

    async def down(*a, **k):
        raise dbm.HttpError("connection refused")
    monkeypatch.setattr(dbm, "request_json", down)
    run(d.check())
    monkeypatch.setattr(dbm, "request_json", real)
    states["binary_sensor.doorbell"] = st("unavailable", "t1")   # back up, integration still loading
    run(d.check())
    states["binary_sensor.doorbell"] = st("off", "t2")           # loaded: off, new last_changed
    run(d.check())
    assert said == [] and pushed == []


def test_a_restored_event_entity_is_not_a_ring(tmp_path, monkeypatch):
    d, states, said, _, _ = make(tmp_path, monkeypatch, [], ring="event.front_door_ding", motion="")
    states["event.front_door_ding"] = st("2026-12-26T01:00:00+00:00", "a")
    run(d.check())
    states["event.front_door_ding"] = st("2026-12-26T01:00:00+00:00", "b")   # restart: same event, restored
    run(d.check())
    assert said == []
