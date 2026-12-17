"""Weather alerts and breaking news, announced as they happen."""

import asyncio
import json

from jarvis import feeds
from jarvis.watch import NEWS_PER_DAY, Watch
from test_core import make


def watcher(tmp_path, replies=(), quiet=False):
    j, client = make(tmp_path, list(replies))
    j.memory.put("home_location", json.dumps({"lat": 29.56, "lon": -95.28, "label": "Pearland, Texas"}))
    said = []

    async def announce(text):
        said.append(text)
    return j, client, Watch(j, announce, lambda: quiet), said


def alerts(*items):
    async def fake(lat, lon):
        return [dict(id=i, event=e, headline=h, severity=s) for i, e, h, s in items]
    return fake


def test_a_freeze_warning_is_announced_once(tmp_path, monkeypatch):
    j, _, w, said = watcher(tmp_path)
    monkeypatch.setattr(feeds, "weather_alerts", alerts(
        ("a1", "Freeze Warning", "Freeze Warning issued for Brazoria County tonight", "Moderate"),
        ("a2", "Frost Advisory", "Frost Advisory for Galveston", "Minor")))
    asyncio.run(w.weather())
    asyncio.run(w.weather())                              # the same alert five minutes later
    assert said == ["Weather alert, sir: Freeze Warning issued for Brazoria County tonight."]


def test_at_night_only_danger_to_life(tmp_path, monkeypatch):
    j, _, w, said = watcher(tmp_path, quiet=True)
    monkeypatch.setattr(feeds, "weather_alerts", alerts(
        ("a1", "Freeze Warning", "Freeze Warning tonight", "Moderate"),
        ("a3", "Tornado Warning", "Tornado Warning for Pearland until 3:15 AM", "Extreme")))
    asyncio.run(w.weather())
    assert said == ["Weather alert, sir: Tornado Warning for Pearland until 3:15 AM."]


class FakeReader:
    def __init__(self):
        self.items = {"local": [], "national": []}

    async def section(self, memory, section, limit=8):
        return [{"title": t, "source": "Local paper", "url": ""} for t in self.items[section]]


def test_breaking_news_only_new_headlines_only_urgent_and_not_too_often(tmp_path):
    urgent = '{"urgent": [{"n": 1, "say": "Breaking news, sir: Pearland schools are closed today for the ice."}]}'
    j, client, w, said = watcher(tmp_path, [urgent, '{"urgent": []}'] + [urgent] * 5)
    reader = FakeReader()
    j.brain.briefing = type("B", (), {"reader": reader})()
    reader.items["local"] = ["Council approves budget", "New cafe opens"]
    assert asyncio.run(w.news()) == [] and client.requests == []          # first look: just learns
    reader.items["local"] += ["Pearland ISD closes all schools for ice"]
    assert asyncio.run(w.news()) == ["Breaking news, sir: Pearland schools are closed today for the ice."]
    asked = client.requests[0]["messages"][0]["content"]
    assert "Pearland ISD closes" in asked and "Council approves" not in asked     # only what's new
    assert asyncio.run(w.news()) == [] and len(client.requests) == 1               # nothing new: no model call
    reader.items["national"] = ["Stocks edge up"]
    assert asyncio.run(w.news()) == []                                             # judged not urgent
    for n in range(5):
        reader.items["local"].append(f"Road closure {n}")
        asyncio.run(w.news())
    assert len(said) == NEWS_PER_DAY                                               # a few a day at most
