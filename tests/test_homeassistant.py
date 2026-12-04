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

    async def request_json(self, method, url, headers=None, body=None, verify=True, timeout=10):
        if self.down:
            raise HttpError("couldn't reach 192.168.1.30: refused")
        assert headers["Authorization"] == "Bearer secret"
        path = url.split(":8123", 1)[1]
        if path == "/api/states":
            return 200, self.states
        if path == "/api/template":
            return 200, json.dumps(AREAS)
        if path.startswith("/api/services/"):
            self.calls.append((path[len("/api/services/"):], body))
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
    assert control(j, target="kitchen lights", action="off") == "Done (off): Kitchen main, Kitchen island."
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
