"""Home Assistant against a fake API."""

from __future__ import annotations

import asyncio
import copy
import json

import pytest

import jarvis.homeassistant as hamod
from jarvis.http import HttpError

from test_core import make

STATES = [
    {"entity_id": "light.living_room_lamp", "state": "on", "attributes": {"friendly_name": "Lamp", "brightness": 153}},
    {"entity_id": "fan.living_room_fan", "state": "off", "attributes": {"friendly_name": "Ceiling fan"}},
    {"entity_id": "light.kitchen_main", "state": "off", "attributes": {"friendly_name": "Kitchen main"}},
    {"entity_id": "light.kitchen_island", "state": "on", "attributes": {"friendly_name": "Kitchen island"}},
    {"entity_id": "climate.thermostat", "state": "heat",
     "attributes": {"friendly_name": "Thermostat", "temperature": 70, "current_temperature": 68}},
    {"entity_id": "lock.front_door", "state": "locked", "attributes": {"friendly_name": "Front door"}},
    {"entity_id": "cover.roller", "state": "closed", "attributes": {"friendly_name": "Roller", "device_class": "garage"}},
    {"entity_id": "binary_sensor.back_door", "state": "on",
     "attributes": {"friendly_name": "Back door", "device_class": "door"}},
    {"entity_id": "sensor.office_temperature", "state": "71.2",
     "attributes": {"friendly_name": "Office temperature", "device_class": "temperature", "unit_of_measurement": "°F"}},
    {"entity_id": "sensor.office_power", "state": "120", "attributes": {"friendly_name": "Office power"}},
    {"entity_id": "binary_sensor.back_door_sensor_intrusion", "state": "off",
     "attributes": {"friendly_name": "Back door sensor Intrusion", "device_class": "safety"}},
    {"entity_id": "binary_sensor.porch_door_sensor_intrusion", "state": "on",
     "attributes": {"friendly_name": "Porch door sensor Intrusion"}},
    {"entity_id": "binary_sensor.hallway_connectivity", "state": "on",
     "attributes": {"friendly_name": "Hub connectivity", "device_class": "connectivity"}},
    {"entity_id": "scene.movie_night", "state": "2026-12-01", "attributes": {"friendly_name": "Movie night"}},
]
AREAS = {"light.living_room_lamp": "Living Room", "fan.living_room_fan": "Living Room",
         "light.kitchen_main": "Kitchen", "light.kitchen_island": "Kitchen", "climate.thermostat": "Hallway",
         "lock.front_door": "Entry", "cover.roller": "Garage", "binary_sensor.back_door": "Kitchen",
         "sensor.office_temperature": "Office"}


class FakeHA:
    def __init__(self):
        self.states = copy.deepcopy(STATES)
        self.calls = []
        self.down = False
        self.stuck = False

    def _apply(self, svc, body):
        domain, name = svc.split("/")
        new = {"turn_on": "on", "turn_off": "off", "lock": "locked", "unlock": "unlocked", "open_cover": "open",
               "close_cover": "closed", "toggle": None}.get(name)
        for st in self.states:
            if st["entity_id"] != body.get("entity_id"):
                continue
            if domain in ("scene", "script"):
                self.runs = getattr(self, "runs", 0) + 1
                st["state"] = st["attributes"]["last_triggered"] = f"2026-12-08T21:40:{self.runs:02d}"
            elif new:
                st["state"] = new
                extra = {k: v for k, v in body.items() if k != "entity_id"}
                if extra:
                    st["attributes"] = {**st["attributes"], **extra}
            else:  # brightness, temperature...
                st["attributes"] = {**st["attributes"], **{k: v for k, v in body.items() if k != "entity_id"}}

    async def request_json(self, method, url, headers=None, body=None, verify=True, timeout=10):
        if self.down:
            raise HttpError("couldn't reach 192.168.1.30: refused")
        assert headers["Authorization"] == "Bearer secret"
        path = url.split(":8123", 1)[1]
        if path == "/api/states":
            return 200, copy.deepcopy(self.states)  # like JSON from the real API: a fresh copy
        if path == "/api/template":
            return 200, json.dumps(AREAS)
        if path.startswith("/api/services/"):
            self.calls.append((path[len("/api/services/"):], body))
            if not self.stuck:  # a real device changes; a stuck one doesn't
                self._apply(path[len("/api/services/"):], body)
            return 200, []
        raise AssertionError(path)


@pytest.fixture
def ha(monkeypatch):
    fake = FakeHA()
    monkeypatch.setattr(hamod, "request_json", fake.request_json)
    return fake


def setup_home(tmp_path, script=()):
    j, client = make(tmp_path, list(script))
    j.settings.ha_url, j.settings.ha_token = "http://192.168.1.30:8123", "secret"
    return j, client


def run(coro):
    return asyncio.run(coro)


def control(j, **args):
    return run(j.registry.get("control_home").run(j.context(), args))


def test_rooms_and_live_states_are_in_the_context(tmp_path, ha):
    j, client = setup_home(tmp_path, ["The back door is open, sir."])
    run(j.brain.respond("is the back door open?"))
    sent = client.requests[0]["messages"][-1]["content"]
    assert "# Home (Home Assistant" in sent
    assert "- Living Room: Lamp (light, on 60%); Ceiling fan (fan, off)" in sent
    assert "Back door (binary_sensor, open)" in sent and "Office temperature (sensor, 71.2°F)" in sent
    assert "Thermostat (climate, heat, set to 70°, now 68°)" in sent
    assert "Office power" not in sent                              # not a kind people ask about


def test_a_room_and_a_type(tmp_path, ha):
    j, _ = setup_home(tmp_path)
    assert control(j, target="kitchen lights", action="off") == \
        "Done and confirmed: Kitchen main is now off; Kitchen island is now off."
    assert ha.calls == [("light/turn_off", {"entity_id": "light.kitchen_main"}),
                        ("light/turn_off", {"entity_id": "light.kitchen_island"})]


def test_one_named_device_and_settings(tmp_path, ha):
    j, _ = setup_home(tmp_path)
    assert control(j, target="the living room lamp", action="brightness", value="30").startswith("Done")
    assert ha.calls[-1] == ("light/turn_on", {"entity_id": "light.living_room_lamp", "brightness_pct": 30})
    control(j, target="thermostat", action="temperature", value="72")
    assert ha.calls[-1] == ("climate/set_temperature", {"entity_id": "climate.thermostat", "temperature": 72.0})
    control(j, target="movie night", action="activate")
    assert ha.calls[-1] == ("scene/turn_on", {"entity_id": "scene.movie_night"})
    control(j, target="ceiling fan", action="on")
    assert ha.calls[-1] == ("fan/turn_on", {"entity_id": "fan.living_room_fan"})


def test_unlocking_and_opening_doors_need_approval(tmp_path, ha):
    j, _ = setup_home(tmp_path)
    tool = j.registry.get("control_home")
    assert tool.requires_approval({"target": "front door", "action": "unlock"})
    assert tool.requires_approval({"target": "the garage door", "action": "open"})
    assert not tool.requires_approval({"target": "front door", "action": "lock"})
    assert not tool.requires_approval({"target": "kitchen lights", "action": "on"})
    # a garage door with a name that doesn't say so can't slip through
    out = control(j, target="roller", action="open")
    assert "needs the user's OK" in out and ha.calls == []
    assert "Unlocking needs the user's OK" in control(j, target="front door", action="off")


def test_unclear_targets_ask(tmp_path, ha):
    j, _ = setup_home(tmp_path)
    assert control(j, target="bedroom lights", action="on").startswith("No device matches")
    assert control(j, target="kitchen thing", action="on").startswith("No device matches")
    assert control(j, target="upstairs lights", action="off").startswith("No device matches")
    assert ha.calls == []                                          # nothing touched on a guess


def test_whole_type_everywhere(tmp_path, ha):
    j, _ = setup_home(tmp_path)
    out = control(j, target="all the lights", action="off")
    assert out.startswith("Done") and len(ha.calls) == 3


def test_home_status_details(tmp_path, ha):
    j, _ = setup_home(tmp_path)
    out = run(j.registry.get("home_status").run(j.context(), {"query": "thermostat"}))
    assert "Thermostat [climate.thermostat] in Hallway" in out and "current_temperature=68" in out
    out = run(j.registry.get("home_status").run(j.context(), {"query": "office power"}))
    assert "Office power" in out


def test_unreachable_and_not_set_up(tmp_path, ha):
    j, client = setup_home(tmp_path, ["I can't reach the house right now, sir."])
    ha.down = True
    run(j.brain.respond("is the back door open?"))
    assert "Home Assistant: can't reach it right now" in client.requests[0]["messages"][-1]["content"]
    (tmp_path / "b").mkdir()
    j2, _ = make(tmp_path / "b", [])
    assert "isn't set up yet" in run(j2.registry.get("control_home").run(j2.context(), {"target": "x", "action": "on"}))


def test_contact_sensors_without_a_door_class_are_shown_as_open_or_closed(tmp_path, ha):
    j, client = setup_home(tmp_path, ["Closed, sir."])
    run(j.brain.respond("is the back door closed?"))
    sent = client.requests[0]["messages"][-1]["content"]
    assert "Back door sensor Intrusion (binary_sensor, closed)" in sent
    assert "Porch door sensor Intrusion (binary_sensor, open)" in sent
    assert "Hub connectivity" not in sent


def test_names_the_user_gives_are_kept_and_always_shown(tmp_path, ha):
    j, client = setup_home(tmp_path, ["Back door's closed, front window's open, sir."])
    name = j.registry.get("name_device")
    out = run(name.run(j.context(), {"entity_id": "binary_sensor.back_door_sensor_intrusion", "name": "Back door"}))
    assert out.startswith("Saved: 'Back door'")
    run(name.run(j.context(), {"entity_id": "Binary_sensor.porch_door_sensor_intrusion", "name": "Front window"}))
    assert "There's no entity" in run(name.run(j.context(), {"entity_id": "binary_sensor.front_gate", "name": "x"}))
    run(j.brain.respond("check the doors for me"))
    sent = client.requests[0]["messages"][-1]["content"]
    assert "Your names for devices" in sent
    assert "- Back door = binary_sensor.back_door_sensor_intrusion: closed" in sent
    assert "- Front window = binary_sensor.porch_door_sensor_intrusion: open" in sent
    found, how = run(j.brain.home.resolve("the back door"))
    assert how == "exact" and found[0]["id"] == "binary_sensor.back_door_sensor_intrusion"
    run(name.run(j.context(), {"entity_id": "binary_sensor.back_door_sensor_intrusion", "name": ""}))
    assert "binary_sensor.back_door_sensor_intrusion" not in j.brain.home.names()


def test_the_memory_pass_saves_device_names_he_forgot_to(tmp_path, ha):
    from test_notebook import actions
    j, _ = setup_home(tmp_path, ["Got it, sir.", actions(
        {"op": "device_name", "name": "Back door", "entity": "binary_sensor.back_door_sensor_intrusion"})])
    j.settings.auto_memory = True

    async def go():
        await j.brain.respond("the back door is binary sensor dot back door sensor intrusion")
        await j.brain.notebook.wait()

    run(go())
    assert j.brain.home.names() == {"binary_sensor.back_door_sensor_intrusion": "Back door"}


def test_device_names_in_the_app(tmp_path, ha):
    from asgi_client import Client
    from jarvis.web import create_web_app
    j, _ = setup_home(tmp_path)
    j.settings.web_password = "pw"
    c = Client(create_web_app(j))
    c.post("/api/login", json={"password": "pw"})
    assert c.put("/api/device-names", json={"name": "Garage interior door",
                                             "entity": "binary_sensor.back_door_sensor_intrusion"}).status_code == 200
    assert c.get("/api/device-names").json()["names"] == [
        {"entity": "binary_sensor.back_door_sensor_intrusion", "name": "Garage interior door", "state": "off"}]
    assert c.put("/api/device-names", json={"name": "X", "entity": "light.nope"}).status_code == 400
    assert c.delete("/api/device-names/binary_sensor.back_door_sensor_intrusion").status_code == 200
    assert c.get("/api/device-names").json()["names"] == []


def test_near_miss_entity_ids_are_corrected_or_offered(tmp_path, ha):
    ha.states.append({"entity_id": "binary_sensor.ring_door_sensor_gen_2_intrusion_2", "state": "off",
                      "attributes": {"friendly_name": "Ring Door Sensor Gen 2 Intrusion 2"}})
    ha.states.append({"entity_id": "binary_sensor.ring_door_sensor_gen_2_intrusion", "state": "off",
                      "attributes": {"friendly_name": "Ring Door Sensor Gen 2 Intrusion"}})
    j, _ = setup_home(tmp_path)
    name = j.registry.get("name_device")
    out = run(name.run(j.context(), {"entity_id": "binary_sensor.ring_door_sensor_gen2_intrusion_2", "name": "Front door"}))
    assert "Home Assistant spells it binary_sensor.ring_door_sensor_gen_2_intrusion_2" in out
    assert j.brain.home.names()["binary_sensor.ring_door_sensor_gen_2_intrusion_2"] == "Front door"
    out = run(name.run(j.context(), {"entity_id": "binary_sensor.ring_door_sensor", "name": "Somewhere"}))
    assert out.startswith("There's no entity") and "The closest are:" in out and "Ask the user which" in out


def test_an_action_is_only_reported_done_once_the_device_shows_it(tmp_path, ha, monkeypatch):
    monkeypatch.setattr(hamod, "VERIFY_SECONDS", 1.0)
    j, _ = setup_home(tmp_path)
    ha.stuck = True  # Home Assistant accepts the command, but nothing changes
    out = control(j, target="the living room lamp", action="off")
    assert out.startswith("Sent, but NOT confirmed") and "don't say it's done" in out
    from jarvis.web import _action
    assert _action(f'control_home({{"action": "off", "target": "lamp"}}) -> {out}')["label"] \
        == "Turned off lamp (not confirmed)"


def test_a_door_script_is_checked_against_the_lock(tmp_path, ha, monkeypatch):
    monkeypatch.setattr(hamod, "VERIFY_SECONDS", 1.0)
    ha.states.append({"entity_id": "script.front_door_toggle", "state": "off",
                      "attributes": {"friendly_name": "Front door toggle", "last_triggered": "2026-12-08T20:00:00"}})
    j, _ = setup_home(tmp_path)
    # the script runs, but the lock doesn't move
    tool = j.registry.get("control_home")
    out = asyncio.run(tool.func(j.context(), target="front door toggle", action="activate"))
    assert "NOT confirmed" in out and "Front door still shows locked" in out
    # when the lock does move, that's what's reported
    real = ha._apply
    def apply(svc, body):
        real(svc, body)
        if svc.startswith("script/"):
            next(s for s in ha.states if s["entity_id"] == "lock.front_door")["state"] = "unlocked"
    ha._apply = apply
    out = asyncio.run(tool.func(j.context(), target="front door toggle", action="activate"))
    assert out == "Done and confirmed: Front door is now unlocked."


def test_jarvis_cant_say_done_when_the_device_didnt_change(tmp_path, ha, monkeypatch):
    monkeypatch.setattr(hamod, "VERIFY_SECONDS", 1.0)
    ha.stuck = True
    j, client = setup_home(tmp_path, [[("control_home", {"target": "the living room lamp", "action": "off"})],
                                      "The lamp is off now, sir.", "The lamp is off now, sir."])
    reply = asyncio.run(j.brain.respond("turn off the living room lamp"))
    assert "nothing ran" in reply or "nothing was done" in reply


def test_unlock_means_running_the_users_door_script(tmp_path, ha, monkeypatch):
    # "When I say unlock the front door, run the toggle script": the script is named 'Front door'.
    monkeypatch.setattr(hamod, "VERIFY_SECONDS", 1.0)
    ha.states.append({"entity_id": "script.lock_toggle", "state": "off",
                      "attributes": {"friendly_name": "Lock toggle", "last_triggered": "2026-12-08T20:00:00"}})
    real = ha._apply
    def apply(svc, body):  # the script flips the lock, like the real one
        real(svc, body)
        if svc == "script/turn_on":
            lock = next(s for s in ha.states if s["entity_id"] == "lock.front_door")
            lock["state"] = "unlocked" if lock["state"] == "locked" else "locked"
    ha._apply = apply
    j, _ = setup_home(tmp_path)
    tool = j.registry.get("control_home")
    asyncio.run(j.registry.get("name_device").func(j.context(), entity_id="script.lock_toggle", name="Front door"))
    assert tool.requires_approval({"target": "front door", "action": "unlock"})
    out = asyncio.run(tool.func(j.context(), target="front door", action="unlock"))
    assert out == "Done and confirmed: Front door is now unlocked." and ha.calls[-1][0] == "script/turn_on"
    # asking to unlock it again must NOT run the toggle (it would lock it)
    n = len(ha.calls)
    out = asyncio.run(tool.func(j.context(), target="front door", action="unlock"))
    assert out == "Nothing to do: Front door is already unlocked." and len(ha.calls) == n
    out = asyncio.run(tool.func(j.context(), target="front door", action="lock"))
    assert out == "Done and confirmed: Front door is now locked."


def test_the_whole_unlock_conversation(tmp_path, ha, monkeypatch):
    """'unlock the front door' -> asks -> 'Yes.' -> the script runs, the lock moves, and that's what's said."""
    monkeypatch.setattr(hamod, "VERIFY_SECONDS", 1.0)
    ha.states.append({"entity_id": "script.lock_toggle", "state": "off",
                      "attributes": {"friendly_name": "Lock toggle", "last_triggered": "2026-12-08T20:00:00"}})
    real = ha._apply
    def apply(svc, body):
        real(svc, body)
        if svc == "script/turn_on":
            lock = next(s for s in ha.states if s["entity_id"] == "lock.front_door")
            lock["state"] = "unlocked" if lock["state"] == "locked" else "locked"
    ha._apply = apply
    j, client = setup_home(tmp_path, [[("control_home", {"target": "Front door", "action": "toggle"})],
                                      "Toggling the front door lock now, sir. Shall I go ahead?"])
    asyncio.run(j.registry.get("name_device").func(j.context(), entity_id="script.lock_toggle", name="Front door"))
    asyncio.run(j.brain.respond("unlock the front door", session="room:web"))
    assert j.memory.pending_approvals()
    reply = asyncio.run(j.brain.respond("Yes.", session="room:web"))
    assert reply == "Done, sir. Front door is now unlocked."
