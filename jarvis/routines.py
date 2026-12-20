"""The agenda: what's on each day, from the one calendar (see events.py), and the morning briefing's
entry in it. Also day-of-week helpers and US federal holidays.
"""

from __future__ import annotations

import json
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from .tools import ToolContext, ToolRegistry

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def parse_days(spec: str) -> set[int]:
    spec = (spec or "").strip().lower()
    if not spec or spec in {"none", "never", "off"}:
        return set()
    if spec in {"daily", "every day", "everyday", "all"}:
        return set(range(7))
    if spec in {"weekdays", "weekday"}:
        return set(range(5))
    if spec in {"weekends", "weekend"}:
        return {5, 6}
    out = set()
    for part in spec.replace(" ", "").split(","):
        if part[:3] in DAYS:
            out.add(DAYS.index(part[:3]))
    return out


def days_text(spec: str) -> str:
    d = parse_days(spec)
    if d == set(range(7)):
        return "every day"
    if d == set(range(5)):
        return "weekdays"
    if d == {5, 6}:
        return "weekends"
    if not d:
        return "no regular days"
    return ", ".join(DAY_NAMES[i] for i in sorted(d))


def normalise_days(spec: str) -> str:
    return ",".join(DAYS[i] for i in sorted(parse_days(spec)))


def parse_hhmm(value: str) -> time:
    h, m = value.strip().split(":")[:2]
    return time(int(h), int(m))


_HOLIDAYS = None


def holiday_name(day: date) -> str | None:
    """US federal holiday on this date, if any (via the 'holidays' package)."""
    global _HOLIDAYS
    try:
        import holidays
    except ImportError:
        return None
    if _HOLIDAYS is None:
        _HOLIDAYS = holidays.US(years=range(day.year - 1, day.year + 3))
    return _HOLIDAYS.get(day)


def agenda(memory, tz, day: date, today: date | None = None) -> list[dict]:
    return [item for _, item in timed_agenda(memory, tz, day, today)]


def timed_agenda(memory, tz, day: date, today: date | None = None) -> list[tuple[str, dict]]:
    """Everything on one local date from the calendar: events, reminders, follow-ups, the briefing,
    time off. Sorted all-day first, then by time. Each item says its type, so reminders aren't
    mistaken for appointments, and whether it isn't happening (time off, a holiday, paused)."""
    from .events import day_occurrences, event_info
    from .people import calendars_shown

    shown = calendars_shown(memory)   # during a turn: the speaker's own calendars and shared ones
    items = [("" if o.all_day else o.start.strftime("%H:%M"), event_info(o, memory, today, with_day=False))
             for o in day_occurrences(memory, day, tz) if shown is None or o.calendar in shown]
    return sorted(items, key=lambda x: x[0])   # ("HH:MM" or "" for all-day, item)


def day_heading(day: date, today: date) -> str:
    offset = (day - today).days
    rel = {0: "Today", 1: "Tomorrow"}.get(offset)
    head = f"{DAY_NAMES[day.weekday()]} {day.day} {day.strftime('%B')}"
    head = f"{rel}, {head}" if rel else head
    hol = holiday_name(day)
    return f"{head} ({hol})" if hol else head


def agenda_text(memory, tz, start: date, days: int, today: date | None = None) -> str:
    """Day headings, each followed by one JSON object per item (or 'nothing scheduled')."""
    from .events import to_json

    today = today or start
    out = []
    for i in range(days):
        d = date.fromordinal(start.toordinal() + i)
        entries = agenda(memory, tz, d, today)
        out.append(f"{day_heading(d, today)}:")
        if entries:
            out.extend(f"  {to_json(e)}" for e in entries)
        else:
            out.append("  nothing scheduled")
    return "\n".join(out)


def ensure_briefing(memory, settings) -> None:
    """Put the morning briefing on the calendar from settings the first time Jarvis starts."""
    if memory._query("SELECT 1 FROM events WHERE kind='briefing'"):
        return
    from .calendar_move import routine_rule
    from .events import save_event

    t = parse_hhmm(settings.briefing_time)
    from datetime import timedelta

    day = datetime.now(ZoneInfo(settings.timezone)).date() - timedelta(days=366)   # shows on past weeks too
    start = datetime.combine(day, t)
    save_event(memory, title="Morning briefing", start=start, end=start, all_day=False, tz=settings.timezone,
               rrule=routine_rule(settings.briefing_days) or "FREQ=DAILY", kind="briefing")


def _date(value: str) -> date:
    return date.fromisoformat(value.strip()[:10])


def register_routine_tools(registry: ToolRegistry) -> None:
    @registry.register(
        "get_agenda",
        "What's on for a date or range of dates: events, reminders, the morning briefing and time "
        "off, with each entry's calendar and id. Use for 'what's on next Tuesday' or 'my week'.",
        {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "First local date, YYYY-MM-DD"},
                "days": {"type": "integer", "description": "How many days from that date (1-14)", "default": 1},
            },
            "required": ["date"],
        },
    )
    def get_agenda(ctx: ToolContext, date: str, days: int = 1) -> str:
        tz = ZoneInfo(ctx.settings.timezone)
        today = datetime.now(tz).date()
        return agenda_text(ctx.memory, tz, _date(date), max(1, min(int(days), 14)), today)
