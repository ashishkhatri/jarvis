"""Routines: things that happen on a schedule (the morning briefing, recurring reminders).

Each routine has a time, a weekly pattern of days, plus per-date exceptions:
- skip_dates:  dates it should NOT run even though the pattern says so
- extra_dates: dates it SHOULD run even though the pattern doesn't include them
All of it is changed by talking to Jarvis (see the routine tools below).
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


def runs_on(routine, day: date) -> bool:
    iso = day.isoformat()
    if iso in json.loads(routine["skip_dates"]):
        return False
    if iso in json.loads(routine["extra_dates"]):
        return True
    if routine["skip_holidays"] and holiday_name(day):
        return False
    return day.weekday() in parse_days(routine["days"])


def describe(routine) -> str:
    label = "Morning briefing" if routine["kind"] == "briefing" else f"Reminder: {routine['text']}"
    parts = [f"#{routine['id']} {label}, {_clock12(routine['time'])} on {days_text(routine['days'])}"]
    skips = json.loads(routine["skip_dates"])
    extras = json.loads(routine["extra_dates"])
    if skips:
        parts.append(f"skipping {', '.join(skips)}")
    if extras:
        parts.append(f"also on {', '.join(extras)}")
    if routine["skip_holidays"]:
        parts.append("except US federal holidays")
    if not routine["enabled"]:
        parts.append("(paused)")
    return "; ".join(parts)


def _clock12(hhmm: str) -> str:
    return datetime.combine(date.today(), parse_hhmm(hhmm)).strftime("%I:%M %p").lstrip("0")


def agenda(memory, tz, day: date, today: date | None = None) -> list[dict]:
    return [item for _, item in timed_agenda(memory, tz, day, today)]


def timed_agenda(memory, tz, day: date, today: date | None = None) -> list[tuple[str, dict]]:
    """Everything on one local date as structured items: calendar events, routines, reminders.

    Items are sorted all-day first, then by time. Calendar events are the user's appointments;
    routines and reminders are things Jarvis says, kept separate so they aren't mistaken for events.
    """
    from .events import day_occurrences, event_info

    items: list[tuple[str, dict]] = []
    for o in day_occurrences(memory, day, tz):
        items.append(("" if o.all_day else o.start.strftime("%H:%M"), event_info(o, memory, today, with_day=False)))
    for r in memory.routines(enabled_only=True):
        if runs_on(r, day):
            if r["kind"] == "briefing":
                item = {"type": "morning briefing", "routine_id": r["id"], "time": _clock12(r["time"])}
            else:
                item = {"type": "repeating reminder", "routine_id": r["id"], "text": r["text"],
                        "time": _clock12(r["time"]), "repeats": days_text(r["days"])}
            items.append((r["time"], item))
    for r in memory.pending_reminders(kind=None):
        due = datetime.fromisoformat(r["due_utc"]).astimezone(tz)
        if due.date() == day:
            kind = "follow-up" if r["kind"] == "followup" else "reminder"
            items.append((due.strftime("%H:%M"), {"type": kind, "reminder_id": r["id"], "text": r["text"],
                                                  "time": due.strftime("%I:%M %p").lstrip("0")}))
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
    """Create the briefing routine from settings the first time Jarvis starts."""
    if not any(r["kind"] == "briefing" for r in memory.routines()):
        memory.add_routine("briefing", "Morning briefing", settings.briefing_time,
                           normalise_days(settings.briefing_days))


def _date(value: str) -> date:
    return date.fromisoformat(value.strip()[:10])


def register_routine_tools(registry: ToolRegistry) -> None:
    @registry.register(
        "get_agenda",
        "What's on for a date or range of dates: calendar events, routines and one-off "
        "reminders. Use for questions like 'what's on next Tuesday' or 'my week'.",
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

    @registry.register(
        "list_routines",
        "Show scheduled routines: the morning briefing and recurring reminders, with their "
        "days, times and any skipped or extra dates.",
    )
    def list_routines(ctx: ToolContext) -> str:
        rows = ctx.memory.routines()
        return "\n".join(describe(r) for r in rows) or "No routines."

    @registry.register(
        "add_recurring_reminder",
        "Create a reminder that repeats, e.g. every Tuesday at 19:00 'take the bins out'.",
        {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "time": {"type": "string", "description": "Local time HH:MM, 24-hour"},
                "days": {"type": "string", "description": "e.g. 'tue', 'mon,wed,fri', 'weekdays', 'weekends', 'daily'"},
                "skip_holidays": {"type": "boolean", "description": "Skip US federal holidays", "default": False},
            },
            "required": ["text", "time", "days"],
        },
    )
    def add_recurring_reminder(ctx: ToolContext, text: str, time: str, days: str, skip_holidays: bool = False) -> str:
        parse_hhmm(time)
        if not parse_days(days):
            return f"Couldn't understand the days {days!r}."
        rid = ctx.memory.add_routine("reminder", text, time, normalise_days(days))
        if skip_holidays:
            ctx.memory.update_routine(rid, skip_holidays=1)
        return "Created " + describe(ctx.memory.get_routine(rid))

    @registry.register(
        "change_routine",
        "Change a routine's regular time or days, or pause/resume it. Get ids from list_routines. "
        "The morning briefing is a routine too.",
        {
            "type": "object",
            "properties": {
                "routine_id": {"type": "integer"},
                "time": {"type": "string", "description": "New local time HH:MM (optional)"},
                "days": {"type": "string", "description": "New days, e.g. 'weekdays' or 'mon,thu' (optional)"},
                "enabled": {"type": "boolean", "description": "false to pause, true to resume (optional)"},
                "skip_holidays": {"type": "boolean", "description": "Skip US federal holidays (optional)"},
            },
            "required": ["routine_id"],
        },
    )
    def change_routine(ctx: ToolContext, routine_id: int, time: str | None = None,
                       days: str | None = None, enabled: bool | None = None,
                       skip_holidays: bool | None = None) -> str:
        if ctx.memory.get_routine(routine_id) is None:
            return f"No routine #{routine_id}."
        fields = {}
        if time:
            parse_hhmm(time)
            fields["time"] = time
        if days is not None:
            fields["days"] = normalise_days(days)
        if enabled is not None:
            fields["enabled"] = 1 if enabled else 0
        if skip_holidays is not None:
            fields["skip_holidays"] = 1 if skip_holidays else 0
        ctx.memory.update_routine(routine_id, **fields)
        return "Now: " + describe(ctx.memory.get_routine(routine_id))

    @registry.register(
        "routine_exception",
        "Skip a routine on particular dates, or add it on dates it wouldn't normally run, or "
        "undo either. Dates are ISO (YYYY-MM-DD); work them out from today's date. "
        "action: 'skip', 'add', or 'clear' (remove any exception for those dates).",
        {
            "type": "object",
            "properties": {
                "routine_id": {"type": "integer"},
                "action": {"type": "string", "enum": ["skip", "add", "clear"]},
                "dates": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["routine_id", "action", "dates"],
        },
    )
    def routine_exception(ctx: ToolContext, routine_id: int, action: str, dates: list[str]) -> str:
        r = ctx.memory.get_routine(routine_id)
        if r is None:
            return f"No routine #{routine_id}."
        try:
            isos = sorted({_date(d).isoformat() for d in dates})
        except ValueError:
            return f"Couldn't read the dates {dates!r}; use YYYY-MM-DD."
        skips, extras = set(json.loads(r["skip_dates"])), set(json.loads(r["extra_dates"]))
        today = datetime.now(ZoneInfo(ctx.settings.timezone)).date().isoformat()
        for d in isos:
            skips.discard(d)
            extras.discard(d)
            if action == "skip":
                skips.add(d)
            elif action == "add":
                extras.add(d)
        # Forget exceptions that are in the past.
        skips = {d for d in skips if d >= today}
        extras = {d for d in extras if d >= today}
        ctx.memory.update_routine(routine_id, skip_dates=json.dumps(sorted(skips)),
                                  extra_dates=json.dumps(sorted(extras)))
        return "Now: " + describe(ctx.memory.get_routine(routine_id))

    @registry.register(
        "delete_routine",
        "Delete a recurring reminder for good (pause the briefing with change_routine instead).",
        {"type": "object", "properties": {"routine_id": {"type": "integer"}}, "required": ["routine_id"]},
    )
    def delete_routine(ctx: ToolContext, routine_id: int) -> str:
        r = ctx.memory.get_routine(routine_id)
        if r is None:
            return f"No routine #{routine_id}."
        if r["kind"] == "briefing":
            return "The briefing can't be deleted; pause it with change_routine(enabled=false)."
        ctx.memory.delete_routine(routine_id)
        return f"Deleted routine #{routine_id}."
