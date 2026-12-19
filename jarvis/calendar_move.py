"""One-time move of everything on a schedule into the one calendar (Dec 2026).

Before this, schedules lived in four places: calendar events, routines (the morning briefing and
repeating reminders, with their own day lists and skip lists), one-off reminders (including
trackers' and Jarvis's follow-ups), and which event heads-ups had been given. This moves them all
into `events`, with what has already happened in `occurrence_log`:

- a routine becomes a repeating entry (kind briefing/reminder) with a standard repeat rule; its
  skipped and added dates become exdates/rdates; paused stays paused;
- a pending reminder or follow-up becomes a one-off entry; recently said or missed ones come too,
  marked as such (older ones are history and stay in the old table);
- trackers keep pointing at their reminder (its id changes);
- existing events go on the user's own calendar.

The database is copied to <name>.before-calendar.db first, and the old tables are renamed
(<name>_before_calendar), not deleted.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)
DONE_KEY = "calendar_v2"
_DAY_CODES = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]


def _tables(memory) -> set[str]:
    return {r["name"] for r in memory._query("SELECT name FROM sqlite_master WHERE type='table'")}


def _backup(memory) -> None:
    import sqlite3

    target = memory.path.with_name(memory.path.stem + ".before-calendar.db")
    if target.exists():
        return
    dst = sqlite3.connect(target)
    with memory._lock:
        memory._db.backup(dst)
    dst.close()
    log.info("Calendar move: backed up the database to %s", target)


def routine_rule(days: str) -> str | None:
    from .routines import parse_days

    d = parse_days(days)
    if not d:
        return None
    if d == set(range(7)):
        return "FREQ=DAILY"
    return "FREQ=WEEKLY;BYDAY=" + ",".join(_DAY_CODES[i] for i in sorted(d))


def move_into_calendar(memory) -> None:
    if memory.get(DONE_KEY):
        return
    tables = _tables(memory)
    old = [t for t in ("routines", "reminders", "event_alerts") if t in tables]
    if not old:
        memory.put(DONE_KEY, "1")
        return
    _backup(memory)
    from .events import log_occurrence, save_event

    tz = ZoneInfo(memory.tz)
    today = datetime.now(tz).date()
    memory._exec("UPDATE events SET calendar='Ashish' WHERE kind='event'")
    moved = {"routines": 0, "reminders": 0, "alerts": 0}

    if "routines" in tables:
        for r in memory._query("SELECT * FROM routines"):
            hh, mm = (int(x) for x in r["time"].split(":")[:2])
            first = today - timedelta(days=366)   # so it shows on past weeks of the calendar too
            start = datetime(first.year, first.month, first.day, hh, mm)
            hhmm = f"T{hh:02d}:{mm:02d}"
            eid = save_event(
                memory, title="Morning briefing" if r["kind"] == "briefing" else r["text"],
                start=start, end=start, all_day=False, tz=memory.tz, rrule=routine_rule(r["days"]),
                exdates=[d + hhmm for d in json.loads(r["skip_dates"] or "[]")],
                rdates=[d + hhmm for d in json.loads(r["extra_dates"] or "[]")],
                kind="briefing" if r["kind"] == "briefing" else "reminder",
                skip_holidays=bool(r["skip_holidays"]) if "skip_holidays" in r.keys() else False,
                enabled=bool(r["enabled"]))
            if r["last_run"] == today.isoformat():   # already ran today: not again
                said = datetime(today.year, today.month, today.day, hh, mm, tzinfo=tz)
                log_occurrence(memory, eid, said.isoformat(timespec="minutes"), "done")
            moved["routines"] += 1

    if "reminders" in tables:
        cols = {c[1] for c in memory._db.execute("PRAGMA table_info(reminders)")}
        since = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat(timespec="seconds")
        new_ids: dict[int, int] = {}
        for r in memory._query("SELECT * FROM reminders WHERE status='pending' OR "
                               "(status IN ('delivered','missed') AND due_utc >= ?)", (since,)):
            local = datetime.fromisoformat(r["due_utc"]).astimezone(tz).replace(tzinfo=None, second=0, microsecond=0)
            kind = r["kind"] if "kind" in cols and r["kind"] in ("reminder", "followup") else "reminder"
            eid = save_event(memory, title=r["text"], start=local, end=local, all_day=False, tz=memory.tz, kind=kind)
            if r["status"] in ("delivered", "missed"):
                log_occurrence(memory, eid, local.replace(tzinfo=tz).isoformat(timespec="minutes"),
                               "done" if r["status"] == "delivered" else "missed")
            new_ids[r["id"]] = eid
            moved["reminders"] += 1
        if "trackers" in tables:
            for t in memory._query("SELECT id, reminder_id FROM trackers WHERE reminder_id IS NOT NULL"):
                memory._exec("UPDATE trackers SET reminder_id=? WHERE id=?", (new_ids.get(t["reminder_id"]), t["id"]))

    if "event_alerts" in tables:
        for a in memory._query("SELECT * FROM event_alerts"):
            log_occurrence(memory, a["event_id"], a["occurrence"], "alert")
            moved["alerts"] += 1

    for t in old:
        memory._exec(f"ALTER TABLE {t} RENAME TO {t}_before_calendar")
    memory.put(DONE_KEY, "1")
    log.info("Calendar move: %(routines)d routines, %(reminders)d reminders and %(alerts)d heads-ups moved "
             "into the calendar", moved)
