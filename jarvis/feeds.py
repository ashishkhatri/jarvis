"""Built-in briefing feeds that need no curating: weather alerts, world events, Houston sports.

All free, keyless public sources:
- National Weather Service alerts for the home location (api.weather.gov)
- USGS significant earthquakes, NHC active Atlantic/Pacific storms, GDACS global disaster alerts
- ESPN's public scoreboard data for the user's teams (last result, next game)
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .http import HttpError, get_json, get_text
from .sources import parse_feed

log = logging.getLogger(__name__)
UTC = timezone.utc

# (what to call them, ESPN sport, ESPN league, how ESPN names the team)
DEFAULT_TEAMS = [
    ("Texans", "football", "nfl", "Houston Texans"),
    ("Astros", "baseball", "mlb", "Houston Astros"),
    ("Rockets", "basketball", "nba", "Houston Rockets"),
    ("Dynamo", "soccer", "usa.1", "Houston Dynamo"),
    ("Dash", "soccer", "usa.nwsl", "Houston Dash"),
    ("Longhorns football", "football", "college-football", "Texas Longhorns"),
    ("Longhorns basketball", "basketball", "mens-college-basketball", "Texas Longhorns"),
]
ESPN = "https://site.api.espn.com/apis/site/v2/sports"


def _local(iso: str, tz: ZoneInfo) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(tz)


def _when(dt: datetime, now: datetime) -> str:
    days = (dt.date() - now.date()).days
    clock = dt.strftime("%I:%M %p").lstrip("0").replace(":00 ", " ")
    if days == 0:
        return f"today {clock}"
    if days == 1:
        return f"tomorrow {clock}"
    if days == -1:
        return "yesterday"
    if -7 < days < 0:
        return dt.strftime("%A")
    return f"{dt.strftime('%A')} {clock}"


# --- weather alerts ------------------------------------------------------------------
async def weather_alerts(lat: float, lon: float) -> list[dict]:
    data = await get_json(f"https://api.weather.gov/alerts/active?point={lat:.4f},{lon:.4f}",
                          {"User-Agent": "jarvis-home-assistant (personal use)", "Accept": "application/geo+json"})
    out = []
    for f in (data or {}).get("features", []):
        p = f.get("properties", {})
        out.append({"id": p.get("id") or f.get("id", ""), "event": p.get("event", ""), "headline": p.get("headline", ""),
                    "severity": p.get("severity", ""), "ends": p.get("ends") or p.get("expires"),
                    "instruction": p.get("instruction") or ""})
    return out


# --- world events ----------------------------------------------------------------------
async def earthquakes(hours: int = 30) -> list[dict]:
    """Significant earthquakes (USGS's own 'significant' list, plus anything 6.0+) in the last day or so."""
    since = time.time() * 1000 - hours * 3600 * 1000
    seen, out = set(), []
    for feed in ("significant_week", "4.5_day"):
        data = await get_json(f"https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/{feed}.geojson")
        for f in (data or {}).get("features", []):
            p = f.get("properties", {})
            if p.get("time", 0) < since or f.get("id") in seen:
                continue
            if feed == "4.5_day" and (p.get("mag") or 0) < 6.0:
                continue
            seen.add(f.get("id"))
            out.append({"mag": p.get("mag"), "place": p.get("place", ""), "tsunami": bool(p.get("tsunami")),
                        "url": p.get("url", "")})
    return sorted(out, key=lambda q: -(q["mag"] or 0))


async def storms() -> list[dict]:
    """Active tropical systems the National Hurricane Center is tracking."""
    data = await get_json("https://www.nhc.noaa.gov/CurrentStorms.json")
    kinds = {"HU": "Hurricane", "TS": "Tropical Storm", "TD": "Tropical Depression", "STS": "Subtropical Storm",
             "PTC": "Potential Tropical Cyclone", "PC": "Post-tropical Cyclone"}
    out = []
    for s in (data or {}).get("activeStorms", []):
        out.append({"name": f"{kinds.get(s.get('classification'), s.get('classification', ''))} {s.get('name', '')}".strip(),
                    "wind_mph": round(float(s.get("intensity") or 0) * 1.15078) if s.get("intensity") else None,
                    "where": f"{s.get('latitude', '')} {s.get('longitude', '')}".strip(),
                    "moving": f"{s.get('movementDir', '')}° at {s.get('movementSpeed', '')} mph" if s.get("movementSpeed") else "",
                    "url": (s.get("publicAdvisory") or {}).get("url", "") if isinstance(s.get("publicAdvisory"), dict) else ""})
    return out


async def disasters() -> list[dict]:
    """Orange and red alerts from GDACS (floods, cyclones, quakes, volcanoes worldwide), last 2 days."""
    _, body = await get_text("https://www.gdacs.org/xml/rss.xml")
    items = await asyncio.to_thread(parse_feed, body) or []
    cutoff = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    out = []
    for i in items:
        title = i["title"]
        level = "red" if re.search(r"\bred\b", title, re.I) else "orange" if re.search(r"\borange\b", title, re.I) else ""
        if level and (not i["at"] or i["at"] >= cutoff):
            out.append({"title": title, "level": level, "url": i["url"]})
    return out


# --- sports ------------------------------------------------------------------------------
class Sports:
    def __init__(self):
        self._ids: dict[tuple[str, str, str], str | None] = {}

    async def _team_id(self, sport: str, league: str, name: str) -> str | None:
        key = (sport, league, name)
        if key not in self._ids:
            data = await get_json(f"{ESPN}/{sport}/{league}/teams?limit=1000")
            teams = [t["team"] for lg in (data or {}).get("sports", [{}])[0].get("leagues", []) for t in lg.get("teams", [])]
            hit = next((t for t in teams if t.get("displayName", "").lower() == name.lower()), None) or \
                next((t for t in teams if name.lower() in t.get("displayName", "").lower()), None)
            self._ids[key] = hit["id"] if hit else None
        return self._ids[key]

    async def team(self, label: str, sport: str, league: str, name: str, tz: ZoneInfo,
                   now: datetime | None = None) -> dict | None:
        """{'last': ..., 'next': ...} for a team in season, or None if nothing within a week either way."""
        now = now or datetime.now(tz)
        tid = await self._team_id(sport, league, name)
        if not tid:
            return None
        data = await get_json(f"{ESPN}/{sport}/{league}/teams/{tid}/schedule")
        last = nxt = None
        for ev in (data or {}).get("events", []):
            comp = (ev.get("competitions") or [{}])[0]
            when = _local(ev["date"], tz)
            done = comp.get("status", {}).get("type", {}).get("completed", False)
            if done and now - timedelta(days=3) <= when <= now and (not last or when > last[0]):
                last = (when, comp)
            if not done and now - timedelta(hours=4) <= when <= now + timedelta(days=7) and (not nxt or when < nxt[0]):
                nxt = (when, comp)
        if not last and not nxt:
            return None
        return {"label": label, "last": self._result(label, name, *last, now) if last else None,
                "next": self._upcoming(label, name, *nxt, now) if nxt else None}

    @staticmethod
    def _sides(comp, name):
        teams = comp.get("competitors", [])
        us = next((c for c in teams if c.get("team", {}).get("displayName", "").lower() == name.lower()), None) \
            or next((c for c in teams if name.split()[-1].lower() in c.get("team", {}).get("displayName", "").lower()), None)
        them = next((c for c in teams if c is not us), None)
        return us, them

    @staticmethod
    def _score(c) -> str:
        s = c.get("score")
        if isinstance(s, dict):
            return s.get("displayValue") or str(s.get("value", ""))
        return str(s or "")

    def _result(self, label, name, when, comp, now) -> str:
        us, them = self._sides(comp, name)
        if not us or not them:
            return ""
        a, b = self._score(us), self._score(them)
        won = us.get("winner")
        verb = "beat" if won else "lost to" if them.get("winner") else "tied"
        opp = them.get("team", {}).get("displayName", "their opponent")
        return f"{label} {verb} the {opp} {a}-{b} ({_when(when, now)})"

    def _upcoming(self, label, name, when, comp, now) -> str:
        us, them = self._sides(comp, name)
        opp = (them or {}).get("team", {}).get("displayName", "TBD")
        where = "vs" if (us or {}).get("homeAway") == "home" else "at"
        return f"{label} {where} the {opp}, {_when(when, now)}"
