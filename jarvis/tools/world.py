"""Weather (Open-Meteo, free, no account) and the user's home location."""

from __future__ import annotations

import asyncio
import json
import urllib.parse
import urllib.request

from . import ToolContext, ToolRegistry

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

WEATHER_CODES = {
    0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast",
    45: "foggy", 48: "freezing fog", 51: "light drizzle", 53: "drizzle", 55: "heavy drizzle",
    56: "freezing drizzle", 57: "freezing drizzle", 61: "light rain", 63: "rain", 65: "heavy rain",
    66: "freezing rain", 67: "freezing rain", 71: "light snow", 73: "snow", 75: "heavy snow",
    77: "snow grains", 80: "rain showers", 81: "rain showers", 82: "violent rain showers",
    85: "snow showers", 86: "heavy snow showers", 95: "thunderstorms", 96: "thunderstorms with hail",
    99: "thunderstorms with heavy hail",
}


def http_get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "jarvis-assistant"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


async def fetch(url: str) -> dict:
    return await asyncio.to_thread(http_get_json, url)


def describe(code) -> str:
    return WEATHER_CODES.get(int(code), "unsettled") if code is not None else "unknown"


def register_world_tools(registry: ToolRegistry) -> None:
    @registry.register(
        "set_home_location",
        "Save the user's home town or city, used for weather. Call when the user tells you "
        "where they live.",
        {
            "type": "object",
            "properties": {"place": {"type": "string", "description": "City, optionally with state/country, e.g. 'Plano, Texas'"}},
            "required": ["place"],
        },
    )
    async def set_home_location(ctx: ToolContext, place: str) -> str:
        name = place.split(",")[0].strip()
        query = urllib.parse.urlencode({"name": name, "count": 5, "language": "en", "format": "json"})
        data = await fetch(f"{GEOCODE_URL}?{query}")
        results = data.get("results") or []
        if not results:
            return f"Couldn't find a place called {place!r}. Ask the user for a nearby city."
        # Prefer a result whose region matches what the user said after the comma.
        hint = place.lower()
        best = next((r for r in results if (r.get("admin1") or "").lower() in hint
                     or (r.get("country") or "").lower() in hint), results[0])
        label = ", ".join(x for x in (best.get("name"), best.get("admin1"), best.get("country")) if x)
        ctx.memory.put("home_location", json.dumps(
            {"label": label, "lat": best["latitude"], "lon": best["longitude"]}))
        return f"Home location saved: {label}."

    @registry.register(
        "get_weather",
        "Current weather and today's and tomorrow's forecast at the user's home.",
    )
    async def get_weather(ctx: ToolContext) -> str:
        got = await forecast(ctx.memory, ctx.settings.timezone)
        if got is None:
            return "No home location saved yet. Ask the user which city they live in, then use set_home_location."
        home, data = got
        cur, day = data["current"], data["daily"]
        lines = [
            f"{home['label']} now: {round(cur['temperature_2m'])}°F (feels {round(cur['apparent_temperature'])}°F), "
            f"{describe(cur['weather_code'])}, wind {round(cur['wind_speed_10m'])} mph."
        ]
        for i, label in enumerate(("Today", "Tomorrow")):
            lines.append(
                f"{label}: {describe(day['weather_code'][i])}, high {round(day['temperature_2m_max'][i])}°F, "
                f"low {round(day['temperature_2m_min'][i])}°F, "
                f"{day['precipitation_probability_max'][i]}% chance of rain."
            )
        return "\n".join(lines)


async def forecast(memory, timezone: str):
    """(home, Open-Meteo data for today and tomorrow), or None if no home location is saved."""
    raw = memory.get("home_location")
    if not raw:
        return None
    home = json.loads(raw)
    query = urllib.parse.urlencode({
        "latitude": home["lat"], "longitude": home["lon"],
        "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        "temperature_unit": "fahrenheit", "wind_speed_unit": "mph",
        "timezone": timezone, "forecast_days": 2,
    })
    return home, await fetch(f"{FORECAST_URL}?{query}")
