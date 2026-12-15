"""Common questions answered from Jarvis's own data, and the near-misses that must not be."""
import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from test_core import make, run


def ask(j, text):
    return run(j.brain.respond(text, channel="voice"))


def call(j, tool, **args):
    return run(j.registry.get(tool).run(j.context(), args))


WEATHER = ({"label": "Pearland, Texas", "lat": 29.5, "lon": -95.3},
           {"current": {"temperature_2m": 64.6, "apparent_temperature": 60.1, "weather_code": 0, "wind_speed_10m": 5},
            "daily": {"weather_code": [2, 61], "temperature_2m_max": [77.2, 58.0], "temperature_2m_min": [55.0, 49.0],
                      "precipitation_probability_max": [10, 70]}})


@pytest.fixture
def weather(monkeypatch):
    async def forecast(memory, tz):
        return WEATHER
    monkeypatch.setattr("jarvis.tools.world.forecast", forecast)


@pytest.mark.parametrize("said", ["What's the weather like right now?", "what's the weather gonna be like today",
                                  "Hey Jarvis, what's the forecast?", "how's the weather outside", "how cold is it"])
def test_weather_is_direct(tmp_path, weather, said):
    j, client = make(tmp_path, [])
    reply = ask(j, said)
    assert not client.requests
    assert reply.startswith("It's 65° and clear in Pearland right now, feeling like 60°.")
    assert "high is 77° with a 10% chance of rain." in reply


def test_tomorrow_and_rain(tmp_path, weather):
    j, client = make(tmp_path, [])
    assert ask(j, "what's the weather like tomorrow?").startswith("Tomorrow in Pearland: light rain, a high of 58°")
    assert ask(j, "will it rain tomorrow?") == "Likely, sir: a 70% chance of rain tomorrow. I'd take an umbrella."
    assert ask(j, "is it going to rain today") == "Unlikely, sir. Only a 10% chance of rain today."
    assert not client.requests


@pytest.mark.parametrize("said", ["should I bring a jacket?", "what was the weather like yesterday?",
                                  "what's the weather in Austin?", "is it going to rain on Saturday?"])
def test_weather_near_misses_go_to_the_model(tmp_path, weather, said):
    j, client = make(tmp_path, ["Model answer, sir."])
    assert ask(j, said) == "Model answer, sir."


def test_schedule(tmp_path):
    j, client = make(tmp_path, [])
    tz = ZoneInfo(j.settings.timezone)
    tomorrow = (datetime.now(tz) + timedelta(days=1)).date()
    call(j, "add_event", title="Dentist", start=f"{tomorrow}T15:00", duration_minutes=30)
    call(j, "add_event", title="Standup", start=f"{tomorrow}T09:30")
    reply = ask(j, "what's on my schedule tomorrow?")
    assert reply == "Tomorrow you have Standup at 9:30 AM and Dentist at 3:00 PM." or \
        reply.startswith("Tomorrow you have Standup at 9:30") and "Dentist at 3" in reply
    assert ask(j, "what do I have tomorrow") == reply
    assert "morning briefing" not in reply.lower()
    assert not client.requests


@pytest.mark.parametrize("said", ["what's on my schedule next week?", "summarize my week",
                                  "what's my schedule look like next Tuesday?", "move my dentist to Friday"])
def test_schedule_near_misses_go_to_the_model(tmp_path, said):
    j, client = make(tmp_path, ["Model answer, sir."])
    assert ask(j, said) == "Model answer, sir."


def home(*devices):
    async def devs():
        return [{"name": n, "domain": d, "class": c, "state": st, "opening": d == "binary_sensor"}
                for n, d, c, st in devices]
    return SimpleNamespace(enabled=True, devices=devs)


def test_security(tmp_path):
    j, client = make(tmp_path, [])
    j.brain.home = home(("Back door", "binary_sensor", "door", "off"), ("Front window", "binary_sensor", None, "off"),
                        ("Front door lock", "lock", None, "locked"), ("Garage door", "cover", "garage", "closed"))
    assert ask(j, "Jarvis, are we secure or not? Quick.") == \
        "All secure, sir: everything I can see is closed and locked. That's 4 things checked."
    j.brain.home = home(("Back door", "binary_sensor", "door", "on"), ("Front door lock", "lock", None, "unlocked"),
                        ("Garage door", "cover", "garage", "open"), ("Den window", "binary_sensor", None, "unavailable"))
    assert ask(j, "security check") == ("Not quite, sir: Back door and Garage door are open and Front door lock is "
                                        "unlocked. Everything else is closed. I can't see Den window right now.")
    assert not client.requests


def test_tracker_due_and_last(tmp_path):
    j, client = make(tmp_path, [])
    call(j, "setup_tracker", name="Cimi's medicine", every="6 hours", max=4, not_before=True)
    ask(j, "I gave Cimi her medicine")
    assert "next one is allowed at" in ask(j, "when is Cimi's next medicine due?")
    assert "was last logged at" in ask(j, "when did I last give Cimi her medicine?")
    assert not client.requests
    (tmp_path / "b").mkdir()
    j2, c2 = make(tmp_path / "b", ["It depends, sir."])
    assert ask(j2, "when can I give it?") == "It depends, sir."  # 'it' needs the conversation


def test_list_and_small_talk(tmp_path):
    j, client = make(tmp_path, [])
    ask(j, "add milk and eggs to my shopping list")
    assert ask(j, "what's on my shopping list?") == "On your Shopping list: milk and eggs."
    assert ask(j, "Thank you.") == "You're welcome, sir."
    assert ask(j, "Hey Jarvis.") == "Yes, sir?"
    assert not client.requests


def test_tracker_log_with_a_time_and_a_misheard_name(tmp_path):
    from jarvis.intents import fast_reply
    j, client = make(tmp_path, [])
    call(j, "setup_tracker", name="Cimi's medicine", every="6 hours", max=4, not_before=True)
    tz = ZoneInfo(j.settings.timezone)
    now = datetime(2026, 12, 7, 21, 10, tzinfo=tz)
    out = fast_reply("Simmy got her medicine at like 8.30 tonight.", j.settings, j.memory, now=now)
    assert out.startswith("Logged Cimi's medicine at 8:30 PM, sir.")
    out = fast_reply("I actually gave Simi's medicine at 8 o'clock", j.settings, j.memory, now=now)
    assert out.startswith("Logged Cimi's medicine at 8 PM, sir.")
    # a time that hasn't happened yet isn't a log
    assert fast_reply("I gave Cimi her medicine at 11 pm", j.settings, j.memory, now=now) is None
    # a different name doesn't sound close enough to guess
    assert fast_reply("I just gave Samir medicine", j.settings, j.memory, now=now) is None


def test_security_phrasings_from_lessons(tmp_path):
    from jarvis.direct import SECURE
    for said in ["tell me if the home is secure", "check whether the house is locked up", "check the house security"]:
        assert SECURE.match(said), said


def test_tiger_due_however_its_asked(tmp_path):
    # Dec 14: "When's Tiger's medicine due?" missed the instant answer (only "when is" was known)
    # and went to the model, which wasn't reachable.
    import asyncio
    from jarvis import trackers as tr
    from jarvis.direct import direct_reply
    from jarvis.tools import ToolContext, ToolRegistry
    from test_core import make
    j, _ = make(tmp_path, [])
    reg = ToolRegistry()
    tr.register_tracker_tools(reg, j.memory)
    ctx = ToolContext(memory=j.memory, settings=j.settings)
    for name in ("Tiger's thyroid medicine", "Nela's eye drops", "Nela's probiotics"):
        asyncio.run(reg.get("setup_tracker").run(ctx, {"name": name, "every": "12 hours", "not_before": True}))
    asyncio.run(reg.get("log_event").run(ctx, {"tracker": "tiger"}))
    for q in ("When's Tiger's medicine due?", "When does Tiger get his medicine next?",
              "When's Tiger's next medicine?", "when should Tiger have his medicine again"):
        assert asyncio.run(direct_reply(j.brain, q, "default")).startswith("Tiger's thyroid medicine was last logged"), q
    assert asyncio.run(direct_reply(j.brain, "When's Nela's next eye drop?", "default")).startswith("Nela's eye drops")
    for q in ("When's Nela due?", "When's dinner?", "when's my next appointment"):   # ambiguous or not a tracker
        assert asyncio.run(direct_reply(j.brain, q, "default")) is None, q
