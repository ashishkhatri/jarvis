"""Jarvis Maps. Valhalla's answer here is a real one (from its own test map of Utrecht, trimmed);
Nominatim's has the fields its /search returns. What's tested is what Jarvis does with them."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from jarvis.app import build
from jarvis.config import Settings
from jarvis.events import save_event
from jarvis.maps import LeaveBy, geo_link
from jarvis.tools import ToolContext
from test_core import FakeClient, run

ROUTE = json.loads((Path(__file__).parent / "valhalla_route.json").read_text())
CHI = ZoneInfo("America/Chicago")


def make(tmp_path):
    persona = tmp_path / "persona.md"
    persona.write_text("You are Jarvis.")
    s = Settings(data_dir=tmp_path, persona_path=persona, llm_model="fake-model", user_name="sir",
                 timezone="America/Chicago",
                 maps_routing_url="http://maps:8002", maps_address_url="http://maps:8088")
    return build(s, client=FakeClient([]))


def tool(j, tool_name, **args):
    return run(j.registry.get(tool_name).run(ToolContext(memory=j.memory, settings=j.settings), args))


class FakeMaps:
    def __init__(self, seconds=None):
        self.calls = []
        self.places = {"123 main st pearland": ("123 Main St", 29.56, -95.29),
                       "texas medical center": ("Texas Medical Center", 29.707, -95.401),
                       "dr smith, 456 oak ave": ("456 Oak Ave", 29.60, -95.35)}
        self.seconds = seconds

    async def __call__(self, method, url, headers, body=None, verify=True, timeout=10):
        from urllib.parse import parse_qs, urlparse

        u = urlparse(url)
        self.calls.append((method, u.netloc, u.path, parse_qs(u.query), body))
        if u.path == "/search":
            q = parse_qs(u.query)["q"][0].lower()
            hit = self.places.get(q)
            return 200, ([{"lat": str(hit[1]), "lon": str(hit[2]), "name": hit[0],
                           "display_name": f"{hit[0]}, Houston, Texas, United States"}] if hit else [])
        if u.path == "/area":
            return 200, {"center": [float(parse_qs(u.query)["lat"][0]), float(parse_qs(u.query)["lon"][0])]}
        if u.path == "/route":
            r = json.loads(json.dumps(ROUTE))
            if self.seconds is not None:
                r["trip"]["summary"]["time"] = self.seconds
            return 200, r
        raise AssertionError(url)


def test_drive_time_from_home(tmp_path):
    j = make(tmp_path)
    fake = FakeMaps()
    j.brain.maps.request = fake
    assert "don't know where home is" in tool(j, "drive_time", destination="Texas Medical Center")
    assert "Saved Home: 123 Main St, Houston" in tool(j, "save_place", name="Home", address="123 Main St Pearland")
    text = tool(j, "drive_time", destination="Texas Medical Center")
    assert text.startswith("Home to Texas Medical Center (Texas Medical Center, Houston, Texas, United States): "
                           "8 minutes, 4.1 miles, mostly on Waterlinieweg. Leaving now, arriving about")
    route = [c for c in fake.calls if c[2] == "/route"][-1][4]
    assert route["locations"] == [{"lat": 29.56, "lon": -95.29}, {"lat": 29.707, "lon": -95.401}]
    assert route["date_time"] == {"type": 0}          # current traffic
    search = [c for c in fake.calls if c[2] == "/search"][-1][3]
    assert search["viewbox"] == ["-96.0900,30.1600,-94.4900,28.9600"]   # near home first


def test_a_later_trip_and_saved_places(tmp_path):
    j = make(tmp_path)
    fake = FakeMaps()
    j.brain.maps.request = fake
    tool(j, "save_place", name="Home", address="123 Main St Pearland")
    tool(j, "save_place", name="Julie's office", address="Texas Medical Center")
    searches = sum(c[2] == "/search" for c in fake.calls)
    text = tool(j, "drive_time", destination="julies office", leave_at="2026-12-28T08:00")
    assert sum(c[2] == "/search" for c in fake.calls) == searches      # a saved place needs no lookup
    assert "Leaving at 8:00 AM, arriving about 8:08 AM" in text
    assert [c for c in fake.calls if c[2] == "/route"][-1][4]["date_time"] == {"type": 1, "value": "2026-12-28T08:00"}
    assert "Julie's office: Texas Medical Center" in tool(j, "places")
    assert tool(j, "places", forget="Julie's office") == "Forgot Julie's office."
    assert "Nothing called" in tool(j, "drive_time", destination="Atlantis")


def test_directions_go_to_the_phone_as_a_geo_link(tmp_path):
    j = make(tmp_path)
    j.brain.maps.request = FakeMaps()
    tool(j, "save_place", name="Home", address="123 Main St Pearland")
    pushed = []

    async def push(text, link):
        pushed.append((text, link))

    j.brain.maps.push = push
    text = tool(j, "directions", destination="Texas Medical Center")
    assert "Sent to the phone" in text and "First steps: Drive north on Domplein." in text
    assert pushed == [("Directions to Texas Medical Center: 8 minutes, 4.1 mi",
                       "geo:29.707000,-95.401000?q=29.707000,-95.401000(Texas%20Medical%20Center)")]


def test_geo_link_quotes_the_name():
    from jarvis.maps import Place

    assert geo_link(Place("Julie's office", 29.5, -95.1)) == "geo:29.500000,-95.100000?q=29.500000,-95.100000(Julie%27s%20office)"


def test_leave_by_reminder_once_and_at_the_right_time(tmp_path):
    j = make(tmp_path)
    fake = FakeMaps(seconds=24 * 60)
    j.brain.maps.request = fake
    tool(j, "save_place", name="Home", address="123 Main St Pearland")
    start = datetime(2026, 12, 28, 16, 30, tzinfo=CHI)
    save_event(j.memory, title="Dentist", start=start, end=start + timedelta(hours=1), all_day=False,
               tz="America/Chicago", location="Dr Smith, 456 Oak Ave")
    save_event(j.memory, title="Standup", start=start, end=start + timedelta(minutes=15), all_day=False,
               tz="America/Chicago", location="https://zoom.us/j/123")
    said = []

    async def say(text):
        said.append(text)

    lb = LeaveBy(j.brain.maps, j.settings, say, "sir")
    # leave at 4:30 - 24 min - 5 min buffer = 4:01; heads-up 10 minutes before = 3:51
    assert run(lb.check(datetime(2026, 12, 28, 15, 40, tzinfo=CHI))) == []
    assert run(lb.check(datetime(2026, 12, 28, 15, 51, tzinfo=CHI))) == [
        "Pardon me, sir. Leave in 10 minutes for Dentist: it's 24 minutes away, so you'd arrive about 4:25 PM."]
    assert run(lb.check(datetime(2026, 12, 28, 15, 55, tzinfo=CHI))) == []      # once
    assert said and "Standup" not in " ".join(said)                              # a call isn't a trip


def test_leave_by_goes_to_the_phone_and_the_today_page(tmp_path):
    from jarvis.web import WebService

    j = make(tmp_path)
    j.brain.maps.request = FakeMaps(seconds=24 * 60)
    tool(j, "save_place", name="Home", address="123 Main St Pearland")
    start = datetime(2026, 12, 28, 16, 30, tzinfo=CHI)
    save_event(j.memory, title="Dentist", start=start, end=start + timedelta(hours=1), all_day=False,
               tz="America/Chicago", location="Dr Smith, 456 Oak Ave")
    pushed = []

    async def push(text, link):
        pushed.append((text, link))

    async def say(text):
        pass

    j.brain.maps.push = push
    lb = LeaveBy(j.brain.maps, j.settings, say, "sir")
    run(lb.check(datetime(2026, 12, 28, 14, 0, tzinfo=CHI)))       # worked out, not said yet
    assert pushed == []
    svc = WebService(j)
    day = [d for d in svc.agenda("2026-12-28", 1)["days"]][0]
    dentist = [i for i in day["items"] if i["title"] == "Dentist"][0]
    assert (dentist["leave_by"], dentist["drive_minutes"]) == ("4:01 PM", 24)
    assert dentist["drive_link"].startswith("geo:29.600000,-95.350000?q=")
    run(lb.check(datetime(2026, 12, 28, 15, 51, tzinfo=CHI)))
    assert pushed == [("Directions to Dentist: 24 minutes", dentist["drive_link"])]


def test_briefing_says_when_to_leave(tmp_path):
    from jarvis.events import occurrences
    from jarvis.maps import briefing_lines

    j = make(tmp_path)
    fake = FakeMaps(seconds=24 * 60)
    j.brain.maps.request = fake
    tool(j, "save_place", name="Home", address="123 Main St Pearland")
    start = datetime(2026, 12, 28, 16, 30, tzinfo=CHI)
    save_event(j.memory, title="Dentist", start=start, end=start + timedelta(hours=1), all_day=False,
               tz="America/Chicago", location="Dr Smith, 456 Oak Ave")
    morning = datetime(2026, 12, 28, 7, 0, tzinfo=CHI)
    todays = occurrences(j.memory, morning, morning + timedelta(hours=17), j.brain.maps.tz, kinds=("event",))
    assert run(briefing_lines(j.brain.maps, todays)) == [
        "- Leave around 4:01 PM for Dentist at 4:30 PM (24 minutes from home)"]
    assert [c for c in fake.calls if c[2] == "/route"][-1][4]["date_time"] == {"type": 1, "value": "2026-12-28T16:00"}


def test_leave_now_when_it_is_already_late(tmp_path):
    j = make(tmp_path)
    j.brain.maps.request = FakeMaps(seconds=40 * 60)
    tool(j, "save_place", name="Home", address="123 Main St Pearland")
    start = datetime(2026, 12, 28, 16, 30, tzinfo=CHI)
    save_event(j.memory, title="Dentist", start=start, end=start + timedelta(hours=1), all_day=False,
               tz="America/Chicago", location="Dr Smith, 456 Oak Ave")
    lb = LeaveBy(j.brain.maps, j.settings, lambda t: run_noop(), "sir")
    got = run(lb.check(datetime(2026, 12, 28, 15, 50, tzinfo=CHI)))
    assert got == ["Pardon me, sir. You should leave now for Dentist: it's 40 minutes away and starts at 4:30 PM."]


async def run_noop():
    return None


def test_without_settings_there_are_no_map_tools(tmp_path):
    persona = tmp_path / "persona.md"
    persona.write_text("You are Jarvis.")
    j = build(Settings(data_dir=tmp_path, persona_path=persona, llm_model="fake-model"), client=FakeClient([]))
    assert j.registry.get("drive_time") is None


def test_home_is_shared_with_live_traffic_once(tmp_path):
    j = make(tmp_path)
    fake = FakeMaps()
    j.brain.maps.request = fake
    tool(j, "save_place", name="Home", address="123 Main St Pearland")
    tool(j, "drive_time", destination="Texas Medical Center")
    tool(j, "drive_time", destination="Texas Medical Center")
    area = [c for c in fake.calls if c[2] == "/area"]
    assert [(c[1], c[3]) for c in area] == [("maps:8003", {"lat": ["29.56000"], "lon": ["-95.29000"]})]
    tool(j, "save_place", name="Julie's office", address="Texas Medical Center")   # not home: nothing sent
    assert len([c for c in fake.calls if c[2] == "/area"]) == 1


def test_directions_work_without_the_traffic_service(tmp_path):
    j = make(tmp_path)
    fake = FakeMaps()

    async def no_traffic(method, url, headers, body=None, verify=True, timeout=10):
        if "/area" in url:
            from jarvis.http import HttpError
            raise HttpError("connection refused")
        return await fake(method, url, headers, body, verify, timeout)

    j.brain.maps.request = no_traffic
    tool(j, "save_place", name="Home", address="123 Main St Pearland")
    assert "8 minutes, 4.1 miles" in tool(j, "drive_time", destination="Texas Medical Center")
