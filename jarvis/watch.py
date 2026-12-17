"""Watching for things worth interrupting you for: weather alerts and breaking news.

- Weather alerts for your home location (the National Weather Service), every 5 minutes. A new
  watch, warning or worse (a freeze warning, a tornado warning) is announced once: in the rooms,
  the room units and on the phone.
- Breaking news from your local and national sources, every 15 minutes. Only headlines not seen
  before go to the model, which is asked strictly whether any is urgent enough to interrupt you
  for; most of the time the answer is none. At most a few a day.
- Quiet hours (QUIET_START to QUIET_END): nothing is said, except weather that's a danger to life
  (Extreme or Severe: a tornado warning). The rest waits for the morning briefing anyway.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)

WEATHER_EVERY = 5 * 60
NEWS_EVERY = 15 * 60
NEWS_PER_DAY = 3
SEEN_KEEP = 800
# NWS severities, in order. Moderate covers watches and warnings like a freeze warning;
# Minor (advisories, e.g. a frost advisory) isn't worth interrupting for.
ANNOUNCE = {"Extreme", "Severe", "Moderate"}
NIGHT_OK = {"Extreme", "Severe"}

JUDGE = (
    "You decide whether any of these new headlines is urgent enough to interrupt the user for, right "
    "now, out loud. They live near {place}. Interrupt only for: an emergency or danger near them "
    "(severe weather, fires, floods, evacuations, shelter-in-place, police incidents that affect "
    "them, road or school closures near them), or a truly major national event (an attack, a "
    "national emergency, a head of state dying, war starting). Never for politics, business, "
    "crime elsewhere, celebrities, sports, or anything that can wait for tomorrow's briefing. "
    "Most of the time the answer is none.\n"
    "Answer with JSON only: {{\"urgent\": [{{\"n\": <number>, \"say\": \"<one short spoken "
    "sentence, starting 'Breaking news, {name}:'>\"}}]}}, or {{\"urgent\": []}}.\n\nHeadlines:\n{lines}"
)


def _key(title: str) -> str:
    return re.sub(r"\W+", "", title.lower())[:60]


class Watch:
    def __init__(self, jarvis, announce, quiet):
        self.j = jarvis
        self.announce = announce   # async (text) -> None: rooms, room units and the phone
        self.quiet = quiet         # () -> bool: in quiet hours
        self._next = {"weather": 0.0, "news": 0.0}
        self._task: asyncio.Task | None = None

    # -- kept between restarts ------------------------------------------------------------------
    def _load(self, key: str, default):
        raw = self.j.memory.get(key)
        return json.loads(raw) if raw else default

    def _save(self, key: str, value) -> None:
        self.j.memory.put(key, json.dumps(value))

    def tick(self) -> None:
        """From the scheduler: start a check when one is due (in the background; never blocks)."""
        if self._task and not self._task.done():
            return
        now = time.monotonic()
        due = [k for k, t in self._next.items() if now >= t]
        if due:
            self._task = asyncio.ensure_future(self._check(due))

    async def _check(self, due: list[str]) -> None:
        for what in due:
            self._next[what] = time.monotonic() + (WEATHER_EVERY if what == "weather" else NEWS_EVERY)
            try:
                await (self.weather() if what == "weather" else self.news())
            except Exception:
                log.exception("Watching %s failed", what)

    # -- weather alerts -------------------------------------------------------------------------
    async def weather(self) -> list[str]:
        from . import feeds

        raw = self.j.memory.get("home_location")
        if not raw:
            return []
        home = json.loads(raw)
        alerts = await feeds.weather_alerts(home["lat"], home["lon"])
        seen = self._load("watch_alerts_seen", [])
        said = []
        for a in alerts:
            aid = a.get("id") or a.get("headline")
            if not aid or aid in seen:
                continue
            seen.append(aid)
            if a.get("severity") not in ANNOUNCE:
                continue
            if self.quiet() and a.get("severity") not in NIGHT_OK:
                log.info("Weather alert in quiet hours, left for the morning: %s", a.get("event"))
                continue
            text = f"Weather alert, {self.j.settings.user_name}: {a.get('headline') or a.get('event')}."
            log.info("Announcing weather alert: %s (%s)", a.get("event"), a.get("severity"))
            await self.announce(text)
            said.append(text)
        self._save("watch_alerts_seen", seen[-SEEN_KEEP:])
        return said

    # -- breaking news --------------------------------------------------------------------------
    async def news(self) -> list[str]:
        reader = getattr(getattr(self.j.brain, "briefing", None), "reader", None)
        if reader is None:
            return []
        items = []
        for section in ("local", "national"):
            items += [i for i in await reader.section(self.j.memory, section, limit=15) if not i.get("error")]
        seen = self._load("watch_news_seen", None)
        first_look = seen is None
        seen = seen or []
        fresh = [i for i in items if _key(i["title"]) not in seen]
        seen += [_key(i["title"]) for i in fresh]
        self._save("watch_news_seen", seen[-SEEN_KEEP:])
        if first_look or not fresh:   # the first look only learns what's already out there
            return []
        today = datetime.now(timezone.utc).date().isoformat()
        count = self._load("watch_news_count", {})
        if count.get(today, 0) >= NEWS_PER_DAY or self.quiet():
            return []
        if not await self.j.brain.model_reachable():
            return []
        picks = await self._judge(fresh)
        said = []
        for text in picks[: NEWS_PER_DAY - count.get(today, 0)]:
            log.info("Announcing breaking news: %s", text)
            await self.announce(text)
            said.append(text)
        if said:
            self._save("watch_news_count", {today: count.get(today, 0) + len(said)})
        return said

    async def _judge(self, fresh: list[dict]) -> list[str]:
        s = self.j.settings
        place = "their home"
        raw = self.j.memory.get("home_location")
        if raw:
            place = json.loads(raw).get("label") or place
        lines = "\n".join(f"{n}. {i['title']} ({i['source']})" for n, i in enumerate(fresh[:40], 1))
        extra = {**s.llm_extra_body, **self.j.brain.profile.get("think_off", {})}
        resp = await self.j.brain.client.chat.completions.create(
            model=s.llm_model, temperature=0, max_tokens=300,
            messages=[{"role": "user", "content": JUDGE.format(place=place, lines=lines, name=s.user_name)}],
            **({"extra_body": extra} if extra else {}))
        text = (resp.choices[0].message.content or "").strip()
        m = re.search(r"\{.*\}", text, re.S)
        try:
            urgent = json.loads(m.group(0)).get("urgent", []) if m else []
        except ValueError:
            log.info("Breaking-news check gave no JSON: %r", text[:200])
            return []
        out = []
        for u in urgent if isinstance(urgent, list) else []:
            say = str(u.get("say", "")).strip() if isinstance(u, dict) else ""
            if say:
                out.append(say)
        log.info("Breaking-news check: %d new headlines, %d urgent", len(fresh), len(out))
        return out
