"""The full morning briefing, against fake news sites, feeds and APIs."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import jarvis.feeds as feeds_mod
import jarvis.interests as int_mod
import jarvis.sources as src_mod
from jarvis.http import HttpError
from jarvis.sources import page_headlines, parse_feed

from test_core import make

CHI = ZoneInfo("America/Chicago")
NOW = datetime.now(timezone.utc)

RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>NewsNation</title>
<item><title>Senate passes spending bill after late-night vote</title><link>https://www.newsnationnow.com/politics/senate-bill/</link>
<pubDate>Sun, 06 Dec 2026 10:00:00 GMT</pubDate><description>&lt;p&gt;The Senate...&lt;/p&gt;</description></item>
<item><title>Storm system brings snow to the Midwest</title><link>https://www.newsnationnow.com/weather/snow/</link></item>
</channel></rss>"""
PODCAST = """<?xml version="1.0"?><rss version="2.0"><channel><title>Breaking Points</title>
<item><title>12/5/26: Tariff Fight Escalates, AI Jobs Report, Fed Decision</title><link>https://omny.fm/x</link></item>
</channel></rss>"""
ATOM = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>World</title>
<entry><title>Leaders meet in Geneva for climate talks</title><link href="https://example.org/geneva"/><updated>2026-12-06T09:00:00Z</updated></entry>
</feed>"""
CI_PAGE = """<html><head><title>Community Impact</title></head><body>
<a href="/pearland-friendswood-manvel/government/preview-pearland-city-council-to-consider-315-unit-multifamily-development/">PREVIEW: Pearland City Council to consider 315-unit multifamily development</a>
<a href="/central-austin/texas-legislature/texas-updates-state-water-plan-ahead-of-2027-legislative-session/">Texas updates state water plan ahead of 2027 legislative session</a>
<a href="/pearland-friendswood-manvel/business/new-seafood-restaurant-opens-in-pearland/">New seafood restaurant opens in Pearland near Broadway</a>
<a href="/sponsored/best-roofers-in-town-this-year-guide/">Sponsored: the best roofers in town this year, ranked</a>
<a href="/about/">About us</a></body></html>"""
POINTER_PAGE = """<html><head><link rel="alternate" type="application/rss+xml" href="/feed.xml"></head><body>Nothing here</body></html>"""


class Web:
    """Fake internet: URLs to bodies (text) or JSON."""

    def __init__(self):
        self.text = {
            "https://communityimpact.com/pearland-friendswood-manvel/": CI_PAGE,
            "https://communityimpact.com/houston/": "<html></html>",
            "https://www.newsnationnow.com/feed/": RSS,
            "podcast": PODCAST,
            "https://news.google.com/rss/search?q=when:1d+source:reuters+world&hl=en-US&gl=US&ceid=US:en": ATOM,
            "https://feeds.bbci.co.uk/news/world/rss.xml": ATOM,
            "https://www.espn.com/espn/rss/news": "<rss><channel><item><title>Chiefs clinch the AFC West with win over Raiders</title><link>https://espn.com/x</link></item></channel></rss>",
            "https://www.gdacs.org/xml/rss.xml": "<rss><channel><item><title>Red alert for flood in Indonesia</title><link>https://gdacs.org/1</link></item>"
                                                 "<item><title>Green alert for earthquake in Chile</title></item></channel></rss>",
            "https://example.org/pointer": POINTER_PAGE,
            "https://example.org/feed.xml": RSS,
        }
        self.json = {}
        self.calls = []

    def _find(self, url, table):
        if "omnycontent.com" in url:
            return self.text["podcast"]
        if url.startswith("https://news.google.com/rss/search") and url not in table:
            return ("<rss><channel><item><title>Patch 12.1 brings new raid - Wowhead</title><link>https://g/1</link></item>"
                    "</channel></rss>")
        if url.startswith("https://stooq.com"):
            return "Symbol,Date,Time,Open,High,Low,Close,Prev\nNVDA.US,2026-12-04,22:00:00,140,145,139,143.5,140.0\n"
        for k, v in table.items():
            if url.startswith(k):
                return v
        raise HttpError(f"couldn't reach {url.split('/')[2]}: refused")

    async def get_text(self, url, timeout=12, limit=0):
        self.calls.append(url)
        return url, self._find(url, self.text)

    async def get_json(self, url, headers=None, verify=True, timeout=10):
        self.calls.append(url)
        return self._find(url, self.json)


@pytest.fixture
def web(monkeypatch):
    w = Web()
    t = int(time.time() * 1000)
    w.json.update({
        "https://api.weather.gov/alerts/active": {"features": [{"properties": {
            "event": "Freeze Warning", "headline": "Freeze Warning tonight for Brazoria County", "severity": "Moderate"}}]},
        "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/significant_week.geojson": {"features": [
            {"id": "q1", "properties": {"mag": 7.1, "place": "120 km S of Tokyo, Japan", "time": t - 3600_000, "tsunami": 1}}]},
        "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/4.5_day.geojson": {"features": [
            {"id": "q2", "properties": {"mag": 4.8, "place": "Alaska", "time": t - 3600_000}}]},
        "https://www.nhc.noaa.gov/CurrentStorms.json": {"activeStorms": [
            {"name": "Rafael", "classification": "HU", "intensity": "85", "movementDir": 300, "movementSpeed": 10}]},
        "https://api.coingecko.com": {"bitcoin": {"usd": 97000.5, "usd_24h_change": -2.34}},
    })
    import jarvis.tools.world as world_mod

    async def forecast_fetch(url):
        return {"current": {"temperature_2m": 52.4, "apparent_temperature": 49, "weather_code": 3, "wind_speed_10m": 8},
                "daily": {"weather_code": [3, 61], "temperature_2m_max": [61, 58], "temperature_2m_min": [38, 41],
                          "precipitation_probability_max": [10, 70]}}

    monkeypatch.setattr(world_mod, "fetch", forecast_fetch)
    for mod in (src_mod, feeds_mod, int_mod):
        if hasattr(mod, "get_text"):
            monkeypatch.setattr(mod, "get_text", w.get_text)
        if hasattr(mod, "get_json"):
            monkeypatch.setattr(mod, "get_json", w.get_json)
    return w


def run(coro):
    return asyncio.run(coro)


def briefed(tmp_path, script=()):
    j, client = make(tmp_path, list(script))
    j.settings.briefing_feeds = True
    import json as _j
    j.memory.put("home_location", _j.dumps({"label": "Pearland, Texas, United States", "lat": 29.56, "lon": -95.29}))
    return j, client


# --- reading sources ---------------------------------------------------------------------
def test_feeds_of_every_kind():
    items = parse_feed(RSS)
    assert [i["title"] for i in items] == ["Senate passes spending bill after late-night vote",
                                           "Storm system brings snow to the Midwest"]
    assert items[0]["at"] == "2026-12-06T10:00:00+00:00" and items[0]["summary"] == "The Senate..."
    assert parse_feed(ATOM)[0]["url"] == "https://example.org/geneva"
    assert parse_feed(PODCAST)[0]["title"] == "Tariff Fight Escalates, AI Jobs Report, Fed Decision"  # date dropped
    assert parse_feed("<html>not a feed</html>") is None


def test_pages_without_feeds_are_read_for_their_article_links():
    items, feeds = page_headlines("https://communityimpact.com/pearland-friendswood-manvel/", CI_PAGE,
                                  keep="pearland-friendswood-manvel")
    assert [i["title"] for i in items] == ["PREVIEW: Pearland City Council to consider 315-unit multifamily development",
                                           "New seafood restaurant opens in Pearland near Broadway"]
    assert items[0]["url"].startswith("https://communityimpact.com/pearland-friendswood-manvel/government/")
    _, pointers = page_headlines("https://example.org/pointer", POINTER_PAGE)
    assert pointers == ["https://example.org/feed.xml"]


def test_a_page_that_points_to_its_feed_is_followed(web):
    items = run(src_mod.Reader().headlines("https://example.org/pointer"))
    assert items[0]["title"] == "Senate passes spending bill after late-night vote"


def test_default_sources_read_and_one_broken_source_is_reported(tmp_path, web):
    j, _ = make(tmp_path, [])
    reader = j.brain.briefing.reader
    local = run(reader.section(j.memory, "local"))
    assert [i["title"] for i in local][:2] == [
        "PREVIEW: Pearland City Council to consider 315-unit multifamily development",
        "New seafood restaurant opens in Pearland near Broadway"]
    national = run(reader.section(j.memory, "national"))
    assert {i["source"] for i in national} == {"NewsNation", "Breaking Points"}
    j.memory._exec("UPDATE sources SET url='https://gone.example/feed' WHERE name='BBC World'")
    intl = run(reader.section(j.memory, "international"))
    assert any(i.get("error") and "BBC World" in i["title"] for i in intl)
    assert any(i["title"] == "Leaders meet in Geneva for climate talks" for i in intl)


# --- built-in feeds ------------------------------------------------------------------------
def test_world_events(web):
    quakes = run(feeds_mod.earthquakes())
    assert [q["mag"] for q in quakes] == [7.1] and quakes[0]["tsunami"]   # 4.8 in Alaska isn't major
    assert run(feeds_mod.storms())[0]["name"] == "Hurricane Rafael"
    assert run(feeds_mod.storms())[0]["wind_mph"] == 98
    assert [d["title"] for d in run(feeds_mod.disasters())] == ["Red alert for flood in Indonesia"]


def test_houston_teams_last_result_and_next_game(web):
    now = datetime(2026, 12, 7, 8, 0, tzinfo=CHI)
    web.json["https://site.api.espn.com/apis/site/v2/sports/football/nfl/teams?"] = {"sports": [{"leagues": [{"teams": [
        {"team": {"id": "34", "displayName": "Houston Texans"}}, {"team": {"id": "11", "displayName": "Indianapolis Colts"}}]}]}]}
    web.json["https://site.api.espn.com/apis/site/v2/sports/football/nfl/teams/34/schedule"] = {"events": [
        {"date": "2026-12-06T18:00Z", "competitions": [{"status": {"type": {"completed": True}}, "competitors": [
            {"homeAway": "home", "winner": True, "score": {"displayValue": "24"}, "team": {"displayName": "Houston Texans"}},
            {"homeAway": "away", "winner": False, "score": {"displayValue": "17"}, "team": {"displayName": "Indianapolis Colts"}}]}]},
        {"date": "2026-12-13T19:00Z", "competitions": [{"status": {"type": {"completed": False}}, "competitors": [
            {"homeAway": "away", "team": {"displayName": "Houston Texans"}},
            {"homeAway": "home", "team": {"displayName": "Jacksonville Jaguars"}}]}]},
    ]}
    got = run(feeds_mod.Sports().team("Texans", "football", "nfl", "Houston Texans", CHI, now))
    assert got["last"] == "Texans beat the Indianapolis Colts 24-17 (yesterday)"
    assert got["next"] == "Texans at the Jacksonville Jaguars, Sunday 1 PM"
    web.json["https://site.api.espn.com/apis/site/v2/sports/baseball/mlb/teams?"] = {"sports": [{"leagues": [{"teams": [
        {"team": {"id": "18", "displayName": "Houston Astros"}}]}]}]}
    web.json["https://site.api.espn.com/apis/site/v2/sports/baseball/mlb/teams/18/schedule"] = {"events": []}
    assert run(feeds_mod.Sports().team("Astros", "baseball", "mlb", "Houston Astros", CHI, now)) is None  # off season


# --- interests -------------------------------------------------------------------------------
def test_interests_are_learned_and_used(tmp_path, web):
    from test_notebook import actions
    j, _ = make(tmp_path, ["Nice, sir.", actions({"op": "interest", "topic": "World of Warcraft", "kind": "game"}),
                           "Noted, sir.", actions({"op": "interest", "topic": "Nvidia", "kind": "stock", "symbol": "nvda"}),
                           "Understood, sir.", actions({"op": "interest_drop", "topic": "nvidia"})])
    j.settings.auto_memory = True

    async def say(text):
        await j.brain.respond(text)
        await j.brain.notebook.wait()

    run(say("I've been raiding in WoW every night this week"))
    run(say("I bought some Nvidia shares today"))
    assert [(i["topic"], i["kind"], i["symbol"]) for i in int_mod.all_interests(j.memory)] == [
        ("World of Warcraft", "game", ""), ("Nvidia", "stock", "NVDA")]
    lines = run(int_mod.briefing_lines(j.memory))
    assert "- Nvidia (NVDA): $143.50, up 2.5%" in lines
    assert "- World of Warcraft: Patch 12.1 brings new raid (Wowhead)" in lines
    run(say("I sold all my Nvidia, stop telling me about it"))
    assert [i["topic"] for i in int_mod.all_interests(j.memory)] == ["World of Warcraft"]
    tool = j.registry.get("set_interest")
    run(tool.run(j.context(), {"action": "add", "topic": "Bitcoin", "kind": "crypto", "symbol": "BTC"}))
    assert "- Bitcoin: $97,000.50, down 2.3% in 24 hours" in run(int_mod.briefing_lines(j.memory))


# --- the briefing itself ----------------------------------------------------------------------
PART_REPLIES = ["Good morning, sir. It's Sunday.", "In local news, the council meets.", "Nationally, a bill passed.",
                "Around the world, talks in Geneva.", "Turning to the weather, cold tonight.",
                "In sports, the Chiefs won.", "On your day, call the vet. Anything you'd like more on?"]


def test_good_morning_gives_the_full_briefing_in_parts(tmp_path, web):
    j, client = briefed(tmp_path, PART_REPLIES + ["Good morning again, sir."])
    from jarvis import promises as pr
    pr.add(j.memory, "call the vet back", "", CHI)
    j.memory.hold("Server problem overnight: immich has stopped.")
    reply = run(j.brain.respond("Good morning, Jarvis"))
    # One short model call per part, each with only its own material and the briefing's limit.
    parts = client.requests[:7]
    assert all(r["max_tokens"] == 3000 and "tools" not in r for r in parts)
    asks = [r["messages"][-1]["content"] for r in parts]
    assert [a.split("]")[0] for a in asks] == [
        "[Morning briefing, part 1 of 7: While you slept",
        "[Morning briefing, part 2 of 7: Local news (Houston area)",
        "[Morning briefing, part 3 of 7: National news",
        "[Morning briefing, part 4 of 7: International news",
        "[Morning briefing, part 5 of 7: Weather, Major world events (disasters, big earthquakes, storms)",
        "[Morning briefing, part 6 of 7: Sports (the user's teams, then headlines)",
        "[Morning briefing, part 7 of 7: The user's day"]
    assert "good-morning greeting" in asks[0] and "Held overnight: Server problem overnight: immich has stopped." in asks[0]
    assert "Senate passes spending bill" not in asks[1]            # local only sees local news
    for i, bits in {1: ["Pearland City Council to consider 315-unit"],
                    2: ["Senate passes spending bill", "Tariff Fight Escalates, AI Jobs Report, Fed Decision (Breaking Points)"],
                    3: ["Leaders meet in Geneva"],
                    4: ["Pearland, Texas, United States: now 52°F", "ALERT: Freeze Warning tonight for Brazoria County",
                        "Earthquake, magnitude 7.1, 120 km S of Tokyo, Japan (tsunami possible)", "Red alert for flood in Indonesia"],
                    5: ["Chiefs clinch the AFC West"],
                    6: ["#1 call the vet back", "asking if they'd like more"]}.items():
        for bit in bits:
            assert bit in asks[i], (i, bit)
    assert "Don't greet again" in asks[3] and "Don't wrap up" in asks[3]
    # Text chat: one reply with every part, in order; history keeps the whole briefing.
    assert reply == "\n\n".join(PART_REPLIES)
    assert j.memory.recent_messages("default", 5)[-1]["content"] == reply
    assert j.memory.peek_held() == []                     # delivered
    run(j.brain.respond("good morning"))                  # second time within 3 hours: just a greeting
    assert "[Morning briefing, part" not in client.requests[7]["messages"][-1]["content"] and len(client.requests) == 8


def test_in_a_room_each_part_is_spoken_as_soon_as_it_is_ready(tmp_path, web):
    j, client = briefed(tmp_path, PART_REPLIES)
    spoken = []

    async def notify(text):
        spoken.append(text)
    reply = run(j.brain.respond("give me my briefing", channel="voice", notify=notify))
    starts = [t for t in spoken if not t.startswith("Good morning, sir. One moment")]
    assert starts == PART_REPLIES[:-1] and reply == PART_REPLIES[-1]   # the last is said as the reply


def test_a_failed_part_is_skipped_not_fatal(tmp_path, web):
    j, client = briefed(tmp_path, PART_REPLIES[:2] + [RuntimeError("model went away")] + PART_REPLIES[3:])

    real = client._create

    async def create(**kw):
        if isinstance(client.script[0], Exception):
            client.requests.append(kw)
            raise client.script.pop(0)
        return await real(**kw)
    client.chat.completions.create = create
    reply = run(j.brain.respond("give me my briefing"))
    assert "Nationally" not in reply and "In local news" in reply and "Around the world" in reply


def test_follow_ups_can_use_the_morning_material(tmp_path, web):
    j, client = briefed(tmp_path, PART_REPLIES + ["The council is voting on 315 units, sir."])
    run(j.brain.respond("give me my briefing"))
    run(j.brain.respond("tell me more about the pearland council story"))
    sent = client.requests[-1]["messages"][-1]["content"]
    assert "This morning's briefing material" in sent and "communityimpact.com/pearland-friendswood-manvel" in sent


def test_overnight_house_events(tmp_path, web, monkeypatch):
    import jarvis.homeassistant as hamod
    from test_homeassistant import FakeHA
    ha = FakeHA()

    async def request_json(method, url, headers=None, body=None, verify=True, timeout=10):
        if "/api/history/period/" in url:
            assert "binary_sensor.back_door_sensor_intrusion" in url
            return 200, [[{"entity_id": "binary_sensor.back_door_sensor_intrusion", "state": "off", "last_changed": "2026-12-06T04:00:00+00:00"},
                          {"entity_id": "binary_sensor.back_door_sensor_intrusion", "state": "on", "last_changed": "2026-12-06T08:14:00+00:00"},
                          {"entity_id": "binary_sensor.back_door_sensor_intrusion", "state": "off", "last_changed": "2026-12-06T08:16:00+00:00"}]]
        return await ha.request_json(method, url, headers, body, verify, timeout)

    monkeypatch.setattr(hamod, "request_json", request_json)
    ha.states.append({"entity_id": "binary_sensor.back_door_sensor_intrusion", "state": "off",
                      "attributes": {"friendly_name": "Back door sensor Intrusion"}})
    j, _ = make(tmp_path, [])
    j.settings.ha_url, j.settings.ha_token = "http://192.168.1.30:8123", "secret"
    j.brain.home.set_name("binary_sensor.back_door_sensor_intrusion", "Back door")
    start = datetime(2026, 12, 5, 22, 0, tzinfo=CHI)
    events = run(j.brain.home.overnight_events(start, start + timedelta(hours=9)))
    assert events == ["Back door opened at 2:14 AM"]


def test_sources_and_interests_in_the_app(tmp_path, web):
    from asgi_client import Client
    from jarvis.web import create_web_app
    j, _ = make(tmp_path, [])
    j.settings.web_password = "pw"
    c = Client(create_web_app(j))
    c.post("/api/login", json={"password": "pw"})
    data = c.get("/api/sources").json()
    assert {s["name"] for s in data["sources"] if s["section"] == "local"} == {
        "Community Impact: Pearland, Friendswood, Manvel", "Community Impact: Houston"}
    sid = c.post("/api/sources", json={"section": "local", "name": "Test", "url": "https://example.org/pointer"}).json()["id"]
    assert c.get(f"/api/sources/{sid}/preview").json()["headlines"][0].startswith("Senate passes")
    assert c.post("/api/sources", json={"section": "local", "name": "x", "url": "ftp://nope"}).status_code == 400
    assert c.delete(f"/api/sources/{sid}").status_code == 200
    iid = c.post("/api/interests", json={"topic": "Civilization VII", "kind": "game"}).json()["id"]
    assert c.get("/api/interests").json()["interests"][0]["origin"] == "you"
    assert c.post("/api/interests", json={"topic": "civilization vii", "kind": "game"}).status_code == 400
    assert c.delete(f"/api/interests/{iid}").status_code == 200


def test_asking_again_reuses_the_news_but_refreshes_the_house_and_day(tmp_path, web):
    j, client = briefed(tmp_path, ["Morning, sir.", "Again, sir.", "Once more, sir."])
    b = j.brain.briefing

    async def go():
        first = await b.material()
        reads = len(web.calls)
        from jarvis import promises as pr
        pr.add(j.memory, "water the plants", "", CHI)       # the day changed since
        again = await b.material()
        assert len(web.calls) == reads                      # no site read again
        assert again["at"] == first["at"]
        assert any("water the plants" in line for line in again["sections"]["day"])
        # older than the freshness window: still answered from what's saved, refreshed behind
        import json as _j
        from datetime import datetime, timedelta, timezone
        old = dict(first, at=(datetime.now(timezone.utc) - timedelta(minutes=45)).isoformat(timespec="seconds"))
        j.memory.put("briefing_material", _j.dumps(old))
        await b.material()
        await b._building                                   # the background refresh
        assert len(web.calls) > reads
        # too old to reuse at all: gathered fresh before answering
        stale = dict(first, at=(datetime.now(timezone.utc) - timedelta(hours=3)).isoformat(timespec="seconds"))
        j.memory.put("briefing_material", _j.dumps(stale))
        fresh = await b.material()
        assert fresh["at"] != stale["at"]
    run(go())


def test_the_briefing_is_not_re_asked_for_format_or_promises(tmp_path, web):
    replies = list(PART_REPLIES)
    replies[1] = "In local news, the Galleria store is closing. I'll note the rain."
    j, client = briefed(tmp_path, replies + ["should not be needed"])
    reply = run(j.brain.respond("give me my briefing"))
    assert len(client.requests) == 7 and "Galleria" in reply   # no re-asks over "closing" or "I'll"


