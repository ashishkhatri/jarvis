"""Proactive Jarvis: reminders that go off, follow-ups, and the morning briefing.

One background loop checks every few seconds. When something is due it produces a line
and hands it to `announce(text)`, which speaks it in the room (voice mode) or prints it
(text mode). Later, announce() will route to the right room or your phone.

Rules
- Reminders you set always fire on time, even during quiet hours.
- Jarvis's own initiatives (follow-ups) wait until quiet hours end.
- Reminders missed while Jarvis was off are delivered on start-up if less than 12 hours
  late, otherwise marked missed and mentioned in the next briefing.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta, timezone
from typing import Awaitable, Callable
from zoneinfo import ZoneInfo

from .routines import parse_days

def briefing_request(memory, now_utc, tz) -> str:
    """What to ask the model for the morning briefing, whether it's the scheduled one or asked for.

    Takes the announcements held overnight and marks the promises it brings up as asked about.
    """
    from . import promises

    held = memory.take_held()
    extra = ("Also mention these, held overnight: " + "; ".join(held) + ". ") if held else ""
    owed = promises.for_briefing(memory, now_utc.astimezone(tz).date(), tz)
    if owed:
        extra += ("Then ask about these things the user said they'd do, briefly and in one go "
                  "(they can say which are done): " + "; ".join(f"#{p['id']} {p['text']}" for p in owed[:5]) +
                  (f" (and {len(owed) - 5} more)" if len(owed) > 5 else "") + ". ")
        promises.mark_checked(memory, [p["id"] for p in owed], now_utc)
    return ("Give the user their morning briefing: greet them, the weather (get_weather), and today's events "
            "and reminders from the agenda in the context block. " + extra +
            f"Spoken, warm, under {90 if owed else 70} words.")


log = logging.getLogger(__name__)

Announce = Callable[[str], Awaitable[None]]
STALE_AFTER = timedelta(hours=12)
ROUTINE_GRACE = timedelta(hours=3)  # if Jarvis was off longer than this past a routine, skip it


def _hhmm(value: str) -> time:
    h, m = value.strip().split(":")
    return time(int(h), int(m))


def in_quiet_hours(now_local: datetime, start: str, end: str) -> bool:
    s, e, t = _hhmm(start), _hhmm(end), now_local.time()
    return (s <= t or t < e) if s > e else (s <= t < e)


def briefing_days(spec: str) -> set[int]:
    return parse_days(spec)


class Scheduler:
    def __init__(self, jarvis, announce: Announce, session: str = "room:pc", now=None):
        self.j = jarvis
        self.announce = announce
        self.session = session
        self._now = now or (lambda: datetime.now(timezone.utc))
        self.tz = ZoneInfo(jarvis.settings.timezone)
        self._last_alert_check: datetime | None = None
        if getattr(self.j.brain, "briefing", None):
            self.j.brain.briefing.clock = self._now  # one clock for everything scheduled
        self._last_monitor: datetime | None = None
        self.push = None   # async (text) -> None: the phone only, for what shouldn't be said aloud (cli sets it)

    # --- helpers -------------------------------------------------------------
    def now_local(self) -> datetime:
        return self._now().astimezone(self.tz)

    def quiet(self) -> bool:
        s = self.j.settings
        return in_quiet_hours(self.now_local(), s.quiet_start, s.quiet_end)

    def _quiet_end_utc(self) -> str:
        local = self.now_local()
        end = datetime.combine(local.date(), _hhmm(self.j.settings.quiet_end), self.tz)
        if end <= local:
            end += timedelta(days=1)
        return end.astimezone(timezone.utc).isoformat(timespec="seconds")

    async def _say(self, text: str) -> None:
        self.j.memory.log(self.session, "assistant", text)  # so "what was that?" works
        await self.announce(text)

    # --- one pass ------------------------------------------------------------
    async def tick(self) -> None:
        now = self._now()
        mem = self.j.memory
        for r in mem.due_reminders(now.isoformat(timespec="seconds")):
            late = now - datetime.fromisoformat(r["due_utc"])
            if r["kind"] == "followup":
                if self.quiet():
                    mem.reschedule_reminder(r["id"], self._quiet_end_utc())
                    continue
                mem.set_reminder_status(r["id"], "delivered")
                await self._followup(r["text"])
                continue
            if late > STALE_AFTER:
                mem.set_reminder_status(r["id"], "missed")
                mem.hold(f"Missed reminder while I was offline: {r['text']}")
                continue
            mem.set_reminder_status(r["id"], "delivered")
            name = self._for_whom(r.get("calendar"))
            if late > timedelta(minutes=5):
                await self._say(f"{name.capitalize()}, earlier you asked me to remind you: {r['text']}.")
            else:
                await self._say(f"Pardon the interruption, {name}. A reminder: {r['text']}.")
        await self._promise_checkins(now)
        if self.j.brain.held_for_model():   # the model's back? handle what was kept meanwhile
            for reply in await self.j.brain.catch_up():
                if reply:
                    await self.announce(reply)   # (already in the conversation; this tells you)
        self._prefetch_briefing()
        self._watch()
        if getattr(self, "mail", None) is not None:
            await self.mail.speak(self._say, self.quiet())
        await self._run_routines()
        monitor = getattr(self.j.brain, "monitor", None)
        if monitor and monitor.enabled and (self._last_monitor is None or
                                            now - self._last_monitor >= timedelta(minutes=self.j.settings.monitor_minutes)):
            self._last_monitor = now
            await self._check_servers(monitor)
        if self._last_alert_check is None or now - self._last_alert_check >= timedelta(seconds=55):
            self._last_alert_check = now
            await self._event_alerts()
        maps = getattr(self.j.brain, "maps", None)
        if maps is not None and maps.enabled:
            if getattr(self, "leave_by", None) is None:
                from .maps import LeaveBy

                self.leave_by = LeaveBy(maps, self.j.settings, self._say, self.j.settings.user_name)
            self.leave_by.tick()

    def _for_whom(self, calendar: str | None) -> str:
        """Who a reminder is for, to say it to: on someone else's own calendar, them by name (the
        room is shared); otherwise the owner, as JARVIS_USER_NAME."""
        rows = self.j.memory._query("SELECT owner FROM calendars WHERE name=?", (calendar or "",))
        owner = rows[0]["owner"] if rows else ""
        return owner if owner not in ("", "shared") else self.j.settings.user_name

    async def _check_servers(self, monitor) -> None:
        """Speak up when a server problem starts or ends. Critical ones can't wait for morning."""
        try:
            new, fixed = await monitor.check()
        except Exception:
            log.exception("Server check failed")
            return
        name = self.j.settings.user_name
        for p in new:
            if p["severity"] == "critical" or not self.quiet():
                await self._say(f"Pardon me, {name}. A problem with the servers: {p['text']}")
            else:
                self.j.memory.hold(f"Server problem overnight: {p['text']}")
        for p in fixed:
            text = p.get("fixed")
            if not text:  # e.g. a failed backup aging out isn't news
                continue
            if self.quiet():
                self.j.memory.hold(text)
            else:
                await self._say(f"Good news, {name}. {text}")

    def _watch(self) -> None:
        """Weather alerts and breaking news, announced as they happen (see watch.py); the Pantry
        and Budget apps (pantry.py, budget.py)."""
        s = self.j.settings
        pantry = getattr(self.j.brain, "pantry", None)
        if pantry is not None and pantry.enabled:
            if getattr(self, "pantry_watch", None) is None:
                from .pantry import PantryWatch

                self.pantry_watch = PantryWatch(pantry, self._say, self.quiet, s.user_name)
            self.pantry_watch.tick()
        budget = getattr(self.j.brain, "budget", None)
        if budget is not None and budget.enabled:
            if getattr(self, "budget_watch", None) is None:
                from .budget import BudgetWatch

                self.budget_watch = BudgetWatch(budget, self.push)
            self.budget_watch.tick()
        if s.email_user and s.email_password:   # new email: things to remember, put to you first
            if getattr(self, "mail", None) is None:
                from .mail import MailWatch

                self.mail = MailWatch(self.j)
            self.mail.tick()
        if not (s.watch and s.briefing_feeds):   # (needs the internet; off in tests)
            return
        if getattr(self, "watcher", None) is None:
            from .watch import Watch

            self.watcher = Watch(self.j, self.announce, self.quiet)
        self.watcher.tick()

    def _prefetch_briefing(self) -> None:
        """Between 4 and 11 AM keep the briefing material fresh, so 'good morning' starts quickly."""
        b = getattr(self.j.brain, "briefing", None)
        if not b or not self.j.settings.briefing_feeds or not 4 <= self.now_local().hour < 11:
            return
        cached = b.cached()
        if cached and self._now() - datetime.fromisoformat(cached["at"]) < timedelta(minutes=25):
            return
        if getattr(self, "_prefetching", None) and not self._prefetching.done():
            return
        self._prefetching = asyncio.ensure_future(b.material(max_age_minutes=25))

    async def _promise_checkins(self, now: datetime) -> None:
        """Ask about a promise when the time the user gave comes round (not in quiet hours)."""
        from . import promises

        if self.quiet():
            return  # still due afterwards, so it's asked once quiet hours end
        for p in promises.due_checkins(self.j.memory, now):
            promises.mark_checked(self.j.memory, [p["id"]], now)
            await self._say(promises.checkin_text(p, self.j.settings.user_name))

    async def _event_alerts(self) -> None:
        """Speak a heads-up before calendar events (per-event alert, else EVENT_ALERT_MINUTES)."""
        from .events import log_occurrence, logged, occurrences, short_location

        mem = self.j.memory
        default = self.j.settings.event_alert_minutes
        biggest = max(default, mem._query("SELECT MAX(alert_minutes) AS m FROM events WHERE kind='event'")[0]["m"] or 0)
        local = self.now_local()
        for o in occurrences(mem, local, local + timedelta(minutes=biggest + 1), self.tz, kinds=("event",)):
            if o.paused:
                continue
            minutes = o.alert_minutes if o.alert_minutes is not None else (None if o.all_day else default)
            if minutes is None or minutes < 0 or (minutes == 0 and o.alert_minutes is None):
                continue
            if not (o.start - timedelta(minutes=minutes) <= local < o.start):
                continue
            if logged(mem, o.event_id, o.key, "alert"):
                continue
            log_occurrence(mem, o.event_id, o.key, "alert")
            await self._say(self._alert_text(o, local, short_location))

    def _alert_text(self, o, local, short_location) -> str:
        name = self.j.settings.user_name
        left = o.start - local
        if o.all_day:
            days = (o.start.date() - local.date()).days
            when = "tomorrow" if days == 1 else f"in {days} days" if days > 1 else "today"
            return f"Pardon me, {name}. A heads-up: {o.title} is {when}."
        mins = max(1, round(left.total_seconds() / 60))
        when = f"in {mins} minute{'s' if mins != 1 else ''}" if mins < 90 else \
            "at " + o.start.strftime("%I:%M %p").lstrip("0")
        from .events import get_event
        from .meetings import event_call_link

        row = get_event(self.j.memory, o.event_id)
        offer = ""  # joining calls was PC-only; don't offer what can't be done here
        return f"Pardon me, {name}. {o.title}{short_location(o.location)} {when}.{offer}"

    async def _followup(self, about: str) -> None:
        reply = await self.j.brain.respond(
            f"[Scheduled follow-up, not said by the user] Check in with the user about: {about}. "
            "Ask briefly how it went, in one or two natural sentences.",
            session=self.session, channel="voice",
        )
        if reply:
            await self.announce(reply)

    async def _run_routines(self) -> None:
        """Repeating reminders and the morning briefing whose time today has come."""
        from .events import log_occurrence, logged, occurrences

        local = self.now_local()
        start = datetime.combine(local.date(), time(), self.tz)
        for o in occurrences(self.j.memory, start, local + timedelta(minutes=1), self.tz,
                             kinds=("reminder", "briefing")):
            if not o.repeating or o.paused or o.start > local or logged(self.j.memory, o.event_id, o.key):
                continue
            late = local - o.start > ROUTINE_GRACE   # Jarvis was off at the time
            log_occurrence(self.j.memory, o.event_id, o.key, "missed" if late else "done")
            if late:
                continue
            if o.kind == "briefing":
                await self.briefing()
            else:
                await self._say(f"Pardon the interruption, {self._for_whom(o.calendar)}. A reminder: {o.title}.")

    async def briefing(self) -> None:
        b = self.j.brain.briefing
        material = await b.material()
        b.given()
        reply = await self.j.brain.scheduled_briefing(material, self.session)
        if reply:
            await self.announce(reply)

    # --- loop ----------------------------------------------------------------
    async def run(self, interval: float = 5.0) -> None:
        log.info("Scheduler running")
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("scheduler tick failed")
            await asyncio.sleep(interval)
