"""The full morning briefing: the world, the house and your day, gathered in one go.

Sections, in the order Jarvis speaks them (empty ones are skipped):
  overnight (held messages, house events, server problems) · local news · national news ·
  international news · weather and alerts · major world events · sports · your interests ·
  the house and servers now · your day (calendar, reminders, medicines and trackers, promises)

Everything is fetched in parallel with a time limit per section, so one slow site can't hold
up the rest. The gathered material is kept for a few hours so "tell me more about the second
story" works afterwards. It's prefetched in the early morning so "good morning" is quick.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import feeds, interests, promises, trackers
from .sources import SECTIONS, Reader
from .tools import ToolContext

log = logging.getLogger(__name__)
UTC = timezone.utc
MATERIAL_KEY = "briefing_material"
LAST_KEY = "briefing_last_given"
SECTION_TIMEOUT = 20
KEEP_HOURS = 3
REUSE_HOURS = 2  # news/weather/sports gathered within this long is reused, not re-read


class Briefing:
    def __init__(self, settings, memory, reader: Reader, sports: feeds.Sports):
        self.settings = settings
        self.memory = memory
        self.reader = reader
        self.sports = sports
        self.brain = None  # set in app.build: gives access to home, monitor and the agenda
        self.clock = lambda: datetime.now(UTC)  # the scheduler shares its own clock
        self._building: asyncio.Task | None = None
        self._timings: dict[str, float] = {}

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.settings.timezone)

    # --- gathering ----------------------------------------------------------------------
    async def _part(self, name: str, coro) -> tuple[str, list[str]]:
        started = time.monotonic()
        try:
            out = await asyncio.wait_for(coro, SECTION_TIMEOUT)
            self._timings[name] = time.monotonic() - started
            return name, out
        except asyncio.TimeoutError:
            log.info("Briefing section %s timed out", name)
            return name, ["(took too long to load)"]
        except Exception as exc:
            log.info("Briefing section %s failed: %s", name, exc)
            return name, [f"(couldn't load: {exc})"]

    async def _news(self, section: str) -> list[str]:
        items = await self.reader.section(self.memory, section, limit=8)
        return [f"- {i['title']} ({i['source']})" + (f" <{i['url']}>" if i.get("url") else "") for i in items[:12]]

    async def _weather(self) -> list[str]:
        from .tools.world import describe, forecast

        got = await forecast(self.memory, self.settings.timezone)
        if not got:
            return ["(no home location saved)"]
        home, data = got
        cur, day = data["current"], data["daily"]
        lines = [f"- {home['label']}: now {round(cur['temperature_2m'])}°F, {describe(cur['weather_code'])}; today "
                 f"{describe(day['weather_code'][0])}, high {round(day['temperature_2m_max'][0])}°F, low "
                 f"{round(day['temperature_2m_min'][0])}°F, {day['precipitation_probability_max'][0]}% chance of rain; "
                 f"tomorrow {describe(day['weather_code'][1])}, high {round(day['temperature_2m_max'][1])}°F"]
        try:
            for a in await feeds.weather_alerts(home["lat"], home["lon"]):
                lines.append(f"- ALERT: {a['headline'] or a['event']}")
        except Exception as exc:
            log.info("Weather alerts failed: %s", exc)
        return lines

    async def _world(self) -> list[str]:
        quakes, cyclones, alerts = await asyncio.gather(feeds.earthquakes(), feeds.storms(), feeds.disasters(),
                                                        return_exceptions=True)
        lines = []
        for q in quakes if isinstance(quakes, list) else []:
            lines.append(f"- Earthquake, magnitude {q['mag']}, {q['place']}" + (" (tsunami possible)" if q["tsunami"] else ""))
        for s in cyclones if isinstance(cyclones, list) else []:
            lines.append(f"- {s['name']}" + (f", winds {s['wind_mph']} mph" if s["wind_mph"] else "") +
                         (f", moving {s['moving']}" if s["moving"] else ""))
        have_quakes = isinstance(quakes, list) and quakes
        for d in alerts if isinstance(alerts, list) else []:
            if have_quakes and "earthquake" in d["title"].lower():
                continue  # USGS already covers it, with more detail
            lines.append(f"- {d['title']}")
        return lines

    async def _sports(self) -> list[str]:
        results = await asyncio.gather(*(self.sports.team(*t, self.tz) for t in feeds.DEFAULT_TEAMS),
                                       return_exceptions=True)
        lines = []
        for r in results:
            if isinstance(r, dict):
                bits = [b for b in (r["last"], ("Next: " + r["next"]) if r["next"] else None) if b]
                if bits:
                    lines.append("- " + "; ".join(bits))
        lines += await self._news("sports")
        return lines

    async def _overnight(self) -> list[str]:
        lines = [f"- Held overnight: {h}" for h in self.memory.peek_held()]
        home = getattr(self.brain, "home", None)
        if home and home.enabled:
            now = self.clock().astimezone(self.tz)
            start = (now - timedelta(days=1)).replace(hour=22, minute=0, second=0, microsecond=0)
            lines += [f"- {e}" for e in await home.overnight_events(start, now)]
        mon = getattr(self.brain, "monitor", None)
        if mon and mon.enabled:
            lines += [f"- Server problem: {p['text']}" for p in mon.current_problems()]
        return lines

    async def _home_now(self) -> list[str]:
        lines = []
        home = getattr(self.brain, "home", None)
        if home and home.enabled:
            devices = await home.devices()
            for d in devices:
                if d["yours"]:
                    lines.append(f"- {d['name']}: {home.state_text(d) or d['state']}")
            left_on = [d["name"] for d in devices if d["domain"] == "light" and d["state"] == "on"]
            if left_on:
                lines.append("- Lights on: " + ", ".join(left_on))
        mon = getattr(self.brain, "monitor", None)
        if mon and mon.enabled:
            lines.append("- " + (mon.context_line(self.tz) or "Servers: not checked yet."))
        return lines

    async def _your_day(self) -> list[str]:
        lines = []
        if self.brain:
            lines.append("Agenda for today (structured):\n" + self.brain._agenda_block(self.tz))
        status = trackers.all_status(self.memory, self.tz)
        if status:
            lines.append("Trackers (medicines, chores):\n" + status)
        pantry = getattr(self.brain, "pantry", None)
        if pantry is not None and pantry.enabled:
            from .pantry import PantryError, briefing_lines

            try:
                lines += await briefing_lines(pantry)
            except PantryError as exc:
                lines.append(f"- (The Pantry app couldn't be reached: {exc})")
        maps = getattr(self.brain, "maps", None)
        if maps is not None and maps.enabled:
            from datetime import datetime as _dt, time as _time, timedelta as _td

            from .events import occurrences
            from .maps import briefing_lines as leave_lines

            now = self.clock().astimezone(self.tz)
            end = _dt.combine(now.date() + _td(days=1), _time(0), tzinfo=self.tz)
            todays = [o for o in occurrences(self.memory, now, end, self.tz, kinds=("event",)) if o.start > now]
            lines += await leave_lines(maps, todays)
        owed = promises.for_briefing(self.memory, self.clock().astimezone(self.tz).date(), self.tz)
        if owed:
            lines.append("Promises to ask about (ask briefly, in one go): " +
                         "; ".join(f"#{p['id']} {p['text']}" for p in owed[:6]))
        return lines

    async def gather(self, outside: bool = True) -> dict:
        """Every section's material, freshly fetched. outside=False fetches only what's local
        (the night, the house, the day): instant, no web pages."""
        tasks = [self._part("overnight", self._overnight())]
        if outside and self.settings.briefing_feeds:  # the outside world (off in tests)
            tasks += [
                self._part("local", self._news("local")),
                self._part("national", self._news("national")),
                self._part("international", self._news("international")),
                self._part("weather", self._weather()),
                self._part("world", self._world()),
                self._part("sports", self._sports()),
                self._part("interests", interests.briefing_lines(self.memory)),
            ]
        tasks += [self._part("home", self._home_now()), self._part("day", self._your_day())]
        started = time.monotonic()
        parts = dict(await asyncio.gather(*tasks))
        if not outside:
            return {"sections": parts}
        log.info("Briefing gathered in %.1f s (%s)", time.monotonic() - started,
                 ", ".join(f"{k} {v:.1f} s" for k, v in sorted(self._timings.items(), key=lambda x: -x[1])))
        material = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "sections": parts}
        self.memory.put(MATERIAL_KEY, json.dumps(material))
        return material

    def outside_age(self) -> timedelta | None:
        """How old the saved news/weather/sports material is (None if there's none)."""
        cached = self.cached()
        return datetime.now(UTC) - datetime.fromisoformat(cached["at"]) if cached else None

    async def material(self, max_age_minutes: int = 30) -> dict:
        """The briefing material. The web part (news, weather, sports...) is reused for up to
        REUSE_HOURS, so asking again doesn't re-read every site; when it's past max_age_minutes
        a refresh starts in the background for next time. The local part (the night, the house,
        the day) is always fetched fresh: it's instant."""
        cached, age = self.cached(), self.outside_age()
        if cached is None or age > timedelta(hours=REUSE_HOURS):
            return await self._full()
        if age > timedelta(minutes=max_age_minutes) and not (self._building and not self._building.done()):
            self._building = asyncio.ensure_future(self.gather())  # fresher for next time
        local = await self.gather(outside=False)
        return {"at": cached["at"], "sections": {**cached["sections"], **local["sections"]}}

    async def _full(self) -> dict:
        if self._building and not self._building.done():
            return await self._building
        self._building = asyncio.ensure_future(self.gather())
        return await self._building

    def cached(self) -> dict | None:
        try:
            return json.loads(self.memory.get(MATERIAL_KEY) or "null")
        except ValueError:
            return None

    # --- words -----------------------------------------------------------------------------
    TITLES = {"overnight": "While you slept", "local": SECTIONS["local"] + " (Houston area)",
              "national": SECTIONS["national"], "international": SECTIONS["international"],
              "weather": "Weather", "world": "Major world events (disasters, big earthquakes, storms)",
              "sports": "Sports (the user's teams, then headlines)", "interests": "The user's interests",
              "home": "The house and servers right now", "day": "The user's day"}

    def render(self, material: dict) -> str:
        out = []
        for key, title in self.TITLES.items():
            lines = [l for l in material["sections"].get(key, []) if l]
            if lines:
                out.append(f"## {title}\n" + "\n".join(lines))
        return "\n\n".join(out)

    def request(self, material: dict) -> str:
        news = {k: len([l for l in material["sections"].get(k, []) if l.strip().startswith("-")])
                for k in ("local", "national", "international", "sports")}
        counts = ", ".join(f"{n} {k}" for k, n in news.items() if n)
        return (
            "Give the user their full morning briefing from the material below, as one spoken rundown. "
            "This is the one reply that is NOT kept to a few sentences: the usual length rule doesn't "
            "apply. Cover every story in every section"
            + (f" (the material has {counts} items)" if counts else "") + ", not a sample.\n"
            "- Order: a short greeting; while you slept; local news; national news; international news; "
            "weather and any alerts; major world events; sports; their interests; the house and servers; "
            "then their day (calendar, reminders, medicines and trackers due, promises to ask about).\n"
            "- Straight headlines: one plain sentence per story, no opinions, no commentary, no filler. "
            "Merge duplicate stories from different sources. Skip a section if it has nothing.\n"
            "- Name a source only when it matters. Never read out web addresses.\n"
            "- Long when there's lots of news, short when there's little. End by asking if they'd like "
            "more on anything.\n"
            "- Sources that couldn't be read: mention once at the end, briefly.\n\n"
            f"{self.render(material)}"
        )

    # The briefing is written and spoken in parts, in this order: each part is a short model call
    # with only its own material, so it's never cut off, nothing is skipped on a big news day,
    # and the first part can be spoken while the next is being written.
    PARTS = [
        ("overnight", "home"),
        ("local",),
        ("national",),
        ("international",),
        ("weather", "world"),
        ("sports", "interests"),
        ("day",),
    ]

    def part_requests(self, material: dict, now: datetime | None = None) -> list[str]:
        """One request per part that has material (the first always: it's the greeting)."""
        now = (now or self.clock()).astimezone(self.tz)
        sections = material["sections"]
        keep = [p for i, p in enumerate(self.PARTS)
                if i == 0 or any(l for k in p for l in sections.get(k, []) if l)]
        out = []
        for i, part in enumerate(keep):
            first, last = i == 0, i == len(keep) - 1
            titles = [self.TITLES[k] for k in part if any(sections.get(k, []))]
            stories = sum(1 for k in part for l in sections.get(k, []) if l.strip().startswith("-"))
            body = self.render({"sections": {k: sections.get(k, []) for k in part}})
            if first:
                start = (f"Start with a short good-morning greeting and the day and time "
                         f"({now.strftime('%A')}, {now.strftime('%B')} {now.day}, {now.strftime('%I:%M %p').lstrip('0')}). "
                         "Then what happened overnight and the house, if there's anything; if not, say so in a few words.")
            else:
                start = ("Start with a short spoken lead-in to this part, like \"In local news,\" or \"Turning to "
                         "the weather,\" (vary it). Don't greet again.")
            end = (" End by asking if they'd like more on anything." if last
                   else " Don't wrap up or ask anything at the end: the briefing carries on after this part.")
            out.append(
                f"[Morning briefing, part {i + 1} of {len(keep)}" + (f": {', '.join(titles)}" if titles else "") + "]\n"
                "You're giving the user their morning briefing out loud, one part at a time. This part covers "
                "only the material below; other parts cover the rest. " + start + end + "\n"
                "- Cover every item" + (f" (there are {stories})" if stories else "") + ", not a sample: one plain "
                "spoken sentence each. Straight headlines, no opinions, no commentary, no filler. Merge duplicates.\n"
                "- Write for the ear: short sentences, no lists, headings, markdown or web addresses.\n"
                "- If a source couldn't be read, say so in a few words.\n\n"
                + (body or "(Nothing overnight, and nothing to report on the house.)")
            )
        return out

    def recent_for_context(self) -> str | None:
        """The material, for a few hours after a briefing, so follow-ups can use it."""
        last = self.memory.get(LAST_KEY)
        cached = self.cached()
        if not last or not cached:
            return None
        if datetime.now(UTC) - datetime.fromisoformat(last) > timedelta(hours=KEEP_HOURS):
            return None
        return ("This morning's briefing material (for follow-ups: 'tell me more about...' means read_article "
                "with the story's address):\n" + self.render(cached))

    def given(self) -> None:
        self.memory.put(LAST_KEY, datetime.now(UTC).isoformat(timespec="seconds"))
        if hasattr(self.memory, "take_held"):
            self.memory.take_held()  # delivered now

    def given_recently(self, hours: float = 3) -> bool:
        last = self.memory.get(LAST_KEY)
        return bool(last) and datetime.now(UTC) - datetime.fromisoformat(last) < timedelta(hours=hours)


def register_briefing_tools(registry, briefing: Briefing) -> None:
    @registry.register(
        "morning_briefing",
        "Gather fresh briefing material (news, weather, world events, sports, interests, house, the day). "
        "Use when the user asks for the news rundown or their briefing in other words.",
        {"type": "object", "properties": {}},
    )
    async def morning_briefing(ctx: ToolContext) -> str:
        material = await briefing.material(max_age_minutes=20)
        briefing.given()
        return briefing.request(material)
