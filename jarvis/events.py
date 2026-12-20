"""The calendar: the one store for everything on a schedule. Jarvis is the calendar of record.

Every scheduled thing is an entry in the `events` table, with a kind:
- event:     an appointment, meeting, birthday...
- reminder:  something Jarvis says at a time (one-off or repeating)
- followup:  Jarvis's own check-in about something you mentioned
- briefing:  the morning briefing
- time_off:  days off; entries on calendars that pause for time off don't happen then

Each entry belongs to a calendar (see `calendars`: e.g. Ashish, Work, Household).

- Start and end are local wall time plus a time zone, so a 9:00 weekly meeting stays at 9:00
  across daylight-saving changes.
- Repeats use the iCalendar format (RRULE, plus skipped dates `exdates` and added dates
  `rdates`), the same as Google, Apple and Outlook, expanded with python-dateutil.
- What has happened to an occurrence (reminder said, heads-up given, missed) is kept in
  `occurrence_log`, so nothing is said twice.
- Google (or any) calendars come in once via an .ics export (import_ics below).
"""

from __future__ import annotations

import io
import json
import logging
import re
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dateutil.rrule import rruleset, rrulestr

log = logging.getLogger(__name__)
UTC = timezone.utc
FMT_TIMED = "%Y-%m-%dT%H:%M"


KINDS = ("event", "reminder", "followup", "briefing", "time_off")
DEFAULT_CALENDAR = "Ashish"


@dataclass
class Occurrence:
    event_id: int
    title: str
    start: datetime          # aware, in the user's time zone (midnight for all-day)
    end: datetime
    all_day: bool
    location: str
    repeating: bool
    alert_minutes: int | None
    kind: str = "event"
    calendar: str = DEFAULT_CALENDAR
    paused: str | None = None   # why it isn't happening: "time off", "a holiday", "paused"

    @property
    def key(self) -> str:
        return self.start.isoformat(timespec="minutes")


# --- storage helpers -----------------------------------------------------------
def _parse_local(value: str, all_day: bool) -> datetime:
    """Stored start/end -> naive wall-clock datetime."""
    if all_day:
        return datetime.combine(date.fromisoformat(value[:10]), time())
    return datetime.fromisoformat(value)


def _fmt_local(dt: datetime, all_day: bool) -> str:
    return dt.date().isoformat() if all_day else dt.strftime(FMT_TIMED)


def _aware(naive: datetime, tz: ZoneInfo) -> datetime:
    return naive.replace(tzinfo=tz)


def _rule(rrule: str, dtstart: datetime):
    return rrulestr("RRULE:" + rrule, dtstart=dtstart)


def _starts(rrule: str | None, rdates: list[str], dtstart: datetime, all_day: bool):
    """The repeat as one dateutil set: the rule plus any added dates."""
    rs = rruleset()
    if rrule:
        rs.rrule(_rule(rrule, dtstart))
    for d in rdates:
        rs.rdate(_parse_local(d, all_day))
    return rs


def _span(start: datetime, end: datetime, rrule: str | None, exdates: list[str], tz: ZoneInfo,
          all_day: bool, rdates: list[str] | None = None) -> tuple[str, str | None]:
    """(first_utc, last_utc) for range queries. last_utc None = repeats forever."""
    rdates = [_parse_local(d, all_day) for d in rdates or []]
    first_local = min([start] + rdates)
    first = _aware(first_local, tz).astimezone(UTC).isoformat(timespec="minutes")
    if not rrule:
        last = max([start] + rdates)
        return first, _aware(last + (end - start), tz).astimezone(UTC).isoformat(timespec="minutes")
    if "UNTIL=" not in rrule.upper() and "COUNT=" not in rrule.upper():
        return first, None
    last = None
    for last in _rule(rrule, start):  # finite rule: walk to the end
        pass
    last = max([last or start] + rdates)
    return first, _aware(last + (end - start), tz).astimezone(UTC).isoformat(timespec="minutes")


def save_event(memory, *, title: str, start: datetime, end: datetime, all_day: bool, tz: str,
               location: str = "", notes: str = "", rrule: str | None = None,
               exdates: list[str] | None = None, alert_minutes: int | None = None,
               calendar: str = DEFAULT_CALENDAR, uid: str | None = None, event_id: int | None = None,
               kind: str = "event", rdates: list[str] | None = None, skip_holidays: bool = False,
               enabled: bool = True) -> int:
    """Insert (or, with event_id, replace) an entry. start/end are naive local times in tz."""
    if kind not in KINDS:
        raise ValueError(f"Unknown kind {kind!r}.")
    zone = ZoneInfo(tz)
    exdates, rdates = exdates or [], rdates or []
    first, last = _span(start, end, rrule, exdates, zone, all_day, rdates)
    row = (title, _fmt_local(start, all_day), _fmt_local(end, all_day), int(all_day), tz, location or "",
           notes or "", rrule or None, json.dumps(sorted(set(exdates))), alert_minutes, first, last,
           calendar, uid, kind, json.dumps(sorted(set(rdates))), int(bool(skip_holidays)), int(bool(enabled)))
    if event_id is None:
        cur = memory._exec(
            """INSERT INTO events(title, start, end, all_day, tz, location, notes, rrule, exdates,
               alert_minutes, first_utc, last_utc, calendar, uid, kind, rdates, skip_holidays, enabled, created)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            row + (datetime.now(UTC).isoformat(timespec="seconds"),))
        return cur.lastrowid
    memory._exec(
        """UPDATE events SET title=?, start=?, end=?, all_day=?, tz=?, location=?, notes=?, rrule=?,
           exdates=?, alert_minutes=?, first_utc=?, last_utc=?, calendar=?, uid=?, kind=?, rdates=?,
           skip_holidays=?, enabled=? WHERE id=?""",
        row + (event_id,))
    return event_id


def resave(memory, row, **changes) -> int:
    """Save an existing entry with some fields changed (start/end as naive local datetimes)."""
    all_day = changes.pop("all_day", bool(row["all_day"]))
    fields = dict(
        title=row["title"], start=_parse_local(row["start"], bool(row["all_day"])),
        end=_parse_local(row["end"], bool(row["all_day"])), all_day=all_day, tz=row["tz"],
        location=row["location"], notes=row["notes"], rrule=row["rrule"], exdates=json.loads(row["exdates"]),
        alert_minutes=row["alert_minutes"], calendar=row["calendar"], uid=row["uid"], kind=row["kind"],
        rdates=json.loads(row["rdates"]), skip_holidays=bool(row["skip_holidays"]), enabled=bool(row["enabled"]))
    fields.update(changes)
    return save_event(memory, event_id=row["id"], **fields)


def get_event(memory, event_id: int):
    rows = memory._query("SELECT * FROM events WHERE id=?", (event_id,))
    return rows[0] if rows else None


def delete_event(memory, event_id: int) -> None:
    memory._exec("DELETE FROM events WHERE id=?", (event_id,))
    memory._exec("DELETE FROM occurrence_log WHERE event_id=?", (event_id,))


def skip_occurrence(memory, row, local_start: str) -> None:
    ex = set(json.loads(row["exdates"]))
    ex.add(local_start)
    memory._exec("UPDATE events SET exdates=? WHERE id=?", (json.dumps(sorted(ex)), row["id"]))


# --- what happened to each occurrence --------------------------------------------
def logged(memory, event_id: int, key: str, what: str | None = None) -> bool:
    if what is None:
        return bool(memory._query("SELECT 1 FROM occurrence_log WHERE event_id=? AND occurrence=?", (event_id, key)))
    return bool(memory._query("SELECT 1 FROM occurrence_log WHERE event_id=? AND occurrence=? AND what=?",
                              (event_id, key, what)))


def log_occurrence(memory, event_id: int, key: str, what: str) -> None:
    """what: 'done' (said / given), 'missed' (Jarvis was off), 'alert' (heads-up given)."""
    memory._exec("INSERT OR IGNORE INTO occurrence_log(event_id, occurrence, what, at) VALUES (?,?,?,?)",
                 (event_id, key, what, datetime.now(UTC).isoformat(timespec="seconds")))


# --- calendars -------------------------------------------------------------------
def calendars(memory) -> list:
    return memory._query("SELECT * FROM calendars ORDER BY name")


def calendar_named(memory, name: str | None) -> str:
    """The stored name for a calendar the user or model named (any case); if none is given, the
    calendar of whoever is talking (people.py), else the default."""
    if not name or not name.strip():
        from .people import default_calendar

        return default_calendar(memory) or DEFAULT_CALENDAR
    for c in calendars(memory):
        if c["name"].lower() == name.strip().lower():
            return c["name"]
    raise ValueError(f"No calendar called {name!r}. Calendars: "
                     + ", ".join(c["name"] for c in calendars(memory)) + ".")


def add_calendar(memory, name: str, pauses_for_time_off: bool = False) -> str:
    name = " ".join(name.split())
    if not name:
        raise ValueError("A calendar needs a name.")
    memory._exec("INSERT OR IGNORE INTO calendars(name, pauses_for_time_off) VALUES (?, ?)",
                 (name, int(pauses_for_time_off)))
    return name


# --- expansion -----------------------------------------------------------------
def _holiday(day: date) -> str | None:
    from .routines import holiday_name

    return holiday_name(day)


def _expand(r, start: datetime, end: datetime, user_tz: ZoneInfo) -> list[tuple[datetime, datetime]]:
    """One row's occurrences overlapping [start, end), as aware (start, end) in the user's zone."""
    all_day = bool(r["all_day"])
    zone = ZoneInfo(r["tz"])
    ev_start = _parse_local(r["start"], all_day)
    length = _parse_local(r["end"], all_day) - ev_start
    rdates = json.loads(r["rdates"] or "[]") if "rdates" in r.keys() else []
    if r["rrule"] or rdates:
        skip = set(json.loads(r["exdates"]))
        lo = (start.astimezone(zone).replace(tzinfo=None) - length - timedelta(days=1))
        hi = end.astimezone(zone).replace(tzinfo=None)
        try:
            starts = _starts(r["rrule"], rdates, ev_start, all_day).between(
                max(lo, min([ev_start] + [_parse_local(d, all_day) for d in rdates]) - timedelta(seconds=1)),
                hi, inc=True)
        except (ValueError, TypeError) as exc:
            log.warning("Entry #%s has a repeat rule I can't read (%s): %s", r["id"], r["rrule"], exc)
            starts = [ev_start]
        starts = [x for x in starts if _fmt_local(x, all_day) not in skip]
    else:
        starts = [ev_start]
    out = []
    for st in starts:
        if all_day:  # all-day entries are dates, the same everywhere: use the user's zone
            a, b = _aware(st, user_tz), _aware(st + length, user_tz)
        else:
            a, b = _aware(st, zone).astimezone(user_tz), _aware(st + length, zone).astimezone(user_tz)
        if a < end and (b > start or (a == b and a >= start)):
            out.append((a, b))
    return out


def time_off_days(memory, start: datetime, end: datetime, user_tz: ZoneInfo) -> set[date]:
    """Days off overlapping [start, end)."""
    s_utc = (start - timedelta(days=1)).astimezone(UTC).isoformat(timespec="minutes")
    e_utc = (end + timedelta(days=1)).astimezone(UTC).isoformat(timespec="minutes")
    days: set[date] = set()
    for r in memory._query("SELECT * FROM events WHERE kind='time_off' AND enabled=1 AND first_utc < ? "
                           "AND (last_utc IS NULL OR last_utc > ?)", (e_utc, s_utc)):
        for a, b in _expand(r, start - timedelta(days=1), end + timedelta(days=1), user_tz):
            d = a.date()
            while d < b.date() or d == a.date():
                days.add(d)
                d += timedelta(days=1)
    return days


def occurrences(memory, start: datetime, end: datetime, user_tz: ZoneInfo,
                kinds: tuple[str, ...] | None = None) -> list[Occurrence]:
    """Every occurrence overlapping [start, end) (aware datetimes), sorted. Ones that won't happen
    (time off, a skipped holiday, paused) are included with `paused` saying why."""
    s_utc = start.astimezone(UTC).isoformat(timespec="minutes")
    e_utc = end.astimezone(UTC).isoformat(timespec="minutes")
    rows = memory._query(
        "SELECT * FROM events WHERE first_utc <= ? AND (last_utc IS NULL OR last_utc >= ?)", (e_utc, s_utc))
    if kinds:
        rows = [r for r in rows if r["kind"] in kinds]
    pausing = {c["name"] for c in calendars(memory) if c["pauses_for_time_off"]}
    off = time_off_days(memory, start, end, user_tz) if any(r["calendar"] in pausing for r in rows) else set()
    out: list[Occurrence] = []
    for r in rows:
        for a, b in _expand(r, start, end, user_tz):
            paused = None
            if not r["enabled"]:
                paused = "paused"
            elif r["kind"] != "time_off" and r["calendar"] in pausing and a.date() in off:
                paused = "time off"
            elif r["skip_holidays"] and _holiday(a.date()):
                paused = "a holiday"
            out.append(Occurrence(r["id"], r["title"], a, b, bool(r["all_day"]), r["location"],
                                  bool(r["rrule"] or json.loads(r["rdates"] or "[]")), r["alert_minutes"],
                                  r["kind"], r["calendar"], paused))
    out.sort(key=lambda o: (not o.all_day, o.start, o.title))
    return out


def day_occurrences(memory, day: date, user_tz: ZoneInfo) -> list[Occurrence]:
    start = datetime.combine(day, time(), user_tz)
    return occurrences(memory, start, start + timedelta(days=1), user_tz)


def _clock(dt: datetime) -> str:
    return dt.strftime("%I:%M %p").lstrip("0")


def place(loc: str) -> str:
    """Sayable place: 'Zoom' rather than a meeting URL, the place name rather than the full address."""
    loc = (loc or "").strip()
    low = loc.lower()
    if not loc:
        return ""
    for needle, label in (("zoom.us", "Zoom"), ("teams.microsoft", "Teams"),
                          ("meet.google", "Google Meet"), ("webex", "Webex")):
        if needle in low:
            return label
    if low.startswith("http"):
        return "online"
    return loc.split(",")[0].strip()


def short_location(loc: str) -> str:
    """' on Zoom' / ' at Montag's Games' / '' for use inside a sentence."""
    p = place(loc)
    if not p:
        return ""
    return f" on {p}" if p in ("Zoom", "Teams", "Google Meet", "Webex") else (" online" if p == "online" else f" at {p}")


def clock12(dt: datetime) -> str:
    return dt.strftime("%I:%M %p").lstrip("0")


_ORD = {1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth", -1: "last"}
_WD = {"MO": "Monday", "TU": "Tuesday", "WE": "Wednesday", "TH": "Thursday", "FR": "Friday",
       "SA": "Saturday", "SU": "Sunday"}
_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
           "October", "November", "December"]


def _nth(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def describe_repeat(rrule: str | None) -> str | None:
    """'every weekday', 'every 5 weeks on Sunday', 'monthly on the 26th', 'first Tuesday of every month'."""
    if not rrule:
        return None
    parts = dict(p.split("=", 1) for p in rrule.upper().split(";") if "=" in p)
    freq, n = parts.get("FREQ", ""), int(parts.get("INTERVAL", "1") or 1)
    days = [d for d in parts.get("BYDAY", "").split(",") if d]
    unit = {"DAILY": "day", "WEEKLY": "week", "MONTHLY": "month", "YEARLY": "year"}.get(freq, "")
    if not unit:
        return "repeats"
    every = f"every {unit}" if n == 1 else f"every {n} {unit}s"
    text = every
    if freq == "WEEKLY" and days:
        plain = [d[-2:] for d in days]
        if sorted(plain) == sorted(["MO", "TU", "WE", "TH", "FR"]) and n == 1:
            text = "every weekday"
        else:
            text = f"{every} on " + ", ".join(_WD.get(d, d) for d in plain)
    elif freq == "MONTHLY" and days:
        m = re.fullmatch(r"([+-]?\d)?([A-Z]{2})", days[0])
        if m and m.group(1):
            text = f"the {_ORD.get(int(m.group(1)), m.group(1))} {_WD.get(m.group(2))} of {every}"
    elif freq == "MONTHLY" and parts.get("BYMONTHDAY"):
        text = f"{every} on the {_nth(int(parts['BYMONTHDAY'].split(',')[0]))}"
    elif freq == "YEARLY" and parts.get("BYMONTH") and parts.get("BYMONTHDAY"):
        text = f"{every} on {_MONTHS[int(parts['BYMONTH']) - 1]} {_nth(int(parts['BYMONTHDAY']))}"
    if "COUNT" in parts:
        text += f", {parts['COUNT']} times"
    elif "UNTIL" in parts:
        try:
            text += ", until " + datetime.strptime(parts["UNTIL"][:8], "%Y%m%d").strftime("%d %b %Y")
        except ValueError:
            pass
    return text


def day_label(day: date, today: date | None) -> str:
    if today is not None:
        off = (day - today).days
        if off == 0:
            return "today"
        if off == 1:
            return "tomorrow"
        if off == -1:
            return "yesterday"
    return day.strftime("%A %d %B").replace(" 0", " ")


def event_info(o: Occurrence, memory=None, today: date | None = None, full: bool = False,
               with_day: bool = True) -> dict:
    """One occurrence as structured fields. full=True adds the address, notes and alert."""
    info: dict = {"type": TYPE_NAMES.get(o.kind, o.kind), "id": o.event_id, "title": o.title,
                  "calendar": o.calendar}
    if o.paused:
        info["not_happening"] = o.paused
    if with_day:
        info["day"] = day_label(o.start.date(), today)
        info["date"] = o.start.date().isoformat()
    if o.all_day:
        info["all_day"] = True
        days = (o.end.date() - o.start.date()).days
        if days > 1:
            info["until"] = (o.end.date() - timedelta(days=1)).isoformat()
    elif o.end == o.start:
        info["at"] = clock12(o.start)          # a reminder or the briefing: a moment, not a span
    else:
        info["start"] = clock12(o.start)
        info["end"] = clock12(o.end) if o.end.date() == o.start.date() else \
            f"{clock12(o.end)} on {day_label(o.end.date(), today)}"
    if o.location:
        info["where"] = place(o.location)
    row = get_event(memory, o.event_id) if (memory is not None and (o.repeating or full)) else None
    if o.repeating:
        info["repeats"] = describe_repeat(row["rrule"]) if row else "yes"
    if full and row is not None:
        if row["location"] and row["location"] != info.get("where"):
            info["location"] = row["location"]
        if row["notes"]:
            info["notes"] = row["notes"][:300]
        if row["skip_holidays"]:
            info["skips_holidays"] = True
        if row["alert_minutes"] is not None and o.kind == "event":
            info["alert"] = "none" if row["alert_minutes"] < 0 else f"{row['alert_minutes']} minutes before"
    return info


TYPE_NAMES = {"event": "event", "reminder": "reminder", "followup": "follow-up",
              "briefing": "morning briefing", "time_off": "time off"}


def to_json(items) -> str:
    return json.dumps(items, ensure_ascii=False, separators=(", ", ": "))


# --- iCalendar import ----------------------------------------------------------
def _unfold(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        elif raw:
            lines.append(raw)
    return lines


def _split(line: str) -> tuple[str, dict, str]:
    """'DTSTART;TZID=America/Chicago:20250101T090000' -> ('DTSTART', {'TZID': ...}, '2025...')."""
    in_quotes, colon = False, -1
    for i, ch in enumerate(line):
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == ":" and not in_quotes:
            colon = i
            break
    head, value = (line, "") if colon < 0 else (line[:colon], line[colon + 1:])
    parts = head.split(";")
    params = {}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            params[k.upper()] = v.strip('"')
    return parts[0].upper(), params, value


def _unescape(v: str) -> str:
    return re.sub(r"\\([\\;,nN])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), v)


def _zone(name: str | None, fallback: ZoneInfo) -> ZoneInfo:
    if not name:
        return fallback
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return fallback


def _ical_dt(value: str, params: dict, user_tz: ZoneInfo) -> tuple[datetime, bool, ZoneInfo]:
    """iCalendar date/time -> (naive local wall time, all_day, zone it's in)."""
    value = value.strip()
    if params.get("VALUE") == "DATE" or (len(value) == 8 and value.isdigit()):
        return datetime.strptime(value[:8], "%Y%m%d"), True, user_tz
    if value.endswith("Z"):
        dt = datetime.strptime(value[:15], "%Y%m%dT%H%M%S").replace(tzinfo=UTC).astimezone(user_tz)
        return dt.replace(tzinfo=None), False, user_tz
    zone = _zone(params.get("TZID"), user_tz)
    return datetime.strptime(value[:15], "%Y%m%dT%H%M%S"), False, zone


_DUR = re.compile(r"([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?")


def _duration(value: str) -> timedelta | None:
    m = _DUR.fullmatch(value.strip())
    if not m:
        return None
    sign, w, d, h, mi, s = m.groups()
    td = timedelta(weeks=int(w or 0), days=int(d or 0), hours=int(h or 0), minutes=int(mi or 0),
                   seconds=int(s or 0))
    return -td if sign == "-" else td


def _fix_until(rrule: str, zone: ZoneInfo, all_day: bool) -> str:
    """dateutil needs UNTIL in the same naive local time as DTSTART."""
    def repl(m):
        v = m.group(1)
        if v.endswith("Z"):
            dt = datetime.strptime(v[:15], "%Y%m%dT%H%M%S").replace(tzinfo=UTC).astimezone(zone)
            dt = dt.replace(tzinfo=None)
        elif len(v) == 8:
            dt = datetime.strptime(v, "%Y%m%d") + (timedelta(days=1) - timedelta(seconds=1))
        else:
            dt = datetime.strptime(v[:15], "%Y%m%dT%H%M%S")
        return "UNTIL=" + dt.strftime("%Y%m%dT%H%M%S")
    return re.sub(r"UNTIL=([0-9TZ]+)", repl, rrule, flags=re.I)


def parse_ics(text: str, user_tz: ZoneInfo) -> tuple[str, list[dict]]:
    """Return (calendar name, list of raw event dicts)."""
    name, events, cur, depth = "", [], None, []
    for line in _unfold(text):
        key, params, value = _split(line)
        if key == "BEGIN":
            depth.append(value.upper())
            if value.upper() == "VEVENT":
                cur = {"exdates": [], "alarms": []}
            continue
        if key == "END":
            if depth:
                depth.pop()
            if value.upper() == "VEVENT" and cur is not None:
                events.append(cur)
                cur = None
            continue
        if key == "X-WR-CALNAME" and not name:
            name = _unescape(value)
        if cur is None:
            continue
        if depth and depth[-1] == "VALARM":
            if key == "TRIGGER":
                td = _duration(value)
                if td is not None and td <= timedelta(0):
                    cur["alarms"].append(int(-td.total_seconds() // 60))
            continue
        if key in ("SUMMARY", "LOCATION", "DESCRIPTION", "UID", "STATUS", "RRULE", "TRANSP"):
            cur[key] = _unescape(value) if key in ("SUMMARY", "LOCATION", "DESCRIPTION") else value
        elif key in ("DTSTART", "DTEND", "RECURRENCE-ID"):
            cur[key] = _ical_dt(value, params, user_tz)
        elif key == "DURATION":
            cur["DURATION"] = _duration(value)
        elif key == "EXDATE":
            for v in value.split(","):
                cur["exdates"].append(_ical_dt(v, params, user_tz))
    return name or "Imported", events


def _to_zone(naive: datetime, src: ZoneInfo, dst: ZoneInfo) -> datetime:
    return naive.replace(tzinfo=src).astimezone(dst).replace(tzinfo=None)


def import_ics(memory, text: str, user_tz: ZoneInfo, calendar: str | None = None) -> dict:
    """Import one .ics file. Re-importing updates events (matched by UID) rather than duplicating."""
    name, raw = parse_ics(text, user_tz)
    calendar = add_calendar(memory, calendar or name)
    masters = [e for e in raw if "RECURRENCE-ID" not in e]
    overrides = [e for e in raw if "RECURRENCE-ID" in e]
    stats = {"calendar": calendar, "events": 0, "repeating": 0, "skipped": 0}
    ids: dict[str, int] = {}

    def store(e, uid_key: str) -> int | None:
        if "DTSTART" not in e or (e.get("STATUS", "").upper() == "CANCELLED"):
            stats["skipped"] += 1
            return None
        start, all_day, zone = e["DTSTART"]
        if "DTEND" in e:
            end, _, end_zone = e["DTEND"]
            if not all_day and end_zone != zone:
                end = _to_zone(end, end_zone, zone)
        elif e.get("DURATION"):
            end = start + e["DURATION"]
        else:
            end = start + (timedelta(days=1) if all_day else timedelta(0))
        if end < start:
            end = start
        rrule = e.get("RRULE")
        if rrule:
            rrule = _fix_until(rrule, zone, all_day)
        exdates = []
        for ex, ex_all_day, ex_zone in e["exdates"]:
            if not all_day and ex_zone != zone:
                ex = _to_zone(ex, ex_zone, zone)
            exdates.append(_fmt_local(ex, all_day))
        existing = memory._query("SELECT id FROM events WHERE uid=? AND calendar=?", (uid_key, calendar))
        try:
            event_id = save_event(
                memory, title=e.get("SUMMARY") or "(no title)", start=start, end=end, all_day=all_day,
                tz=str(zone.key), location=e.get("LOCATION", ""), notes=(e.get("DESCRIPTION") or "")[:2000],
                rrule=rrule, exdates=exdates, alert_minutes=min(e["alarms"]) if e["alarms"] else None,
                calendar=calendar, uid=uid_key, event_id=existing[0]["id"] if existing else None)
        except (ValueError, TypeError) as exc:
            log.warning("Skipped %r: %s", e.get("SUMMARY"), exc)
            stats["skipped"] += 1
            return None
        stats["events"] += 1
        if rrule:
            stats["repeating"] += 1
        return event_id

    for e in masters:
        uid = e.get("UID") or f"nouid-{len(ids)}"
        event_id = store(e, uid)
        if event_id:
            ids[uid] = event_id
    for e in overrides:  # one changed or cancelled occurrence of a repeating event
        uid = e.get("UID", "")
        master_id = ids.get(uid)
        rid, rid_all_day, rid_zone = e["RECURRENCE-ID"]
        if master_id:
            row = get_event(memory, master_id)
            zone = ZoneInfo(row["tz"])
            if not rid_all_day and rid_zone != zone:
                rid = _to_zone(rid, rid_zone, zone)
            skip_occurrence(memory, row, _fmt_local(rid, bool(row["all_day"])))
        store(e, f"{uid}#{rid.isoformat()}")
    return stats


def import_path(memory, path: Path, user_tz: ZoneInfo) -> list[dict]:
    """Import a .ics file, or every .ics inside a .zip (Google's export)."""
    path = Path(path)
    if path.suffix.lower() == ".zip":
        results = []
        with zipfile.ZipFile(path) as z:
            for info in z.infolist():
                if info.filename.lower().endswith(".ics"):
                    text = io.TextIOWrapper(z.open(info), encoding="utf-8", errors="replace").read()
                    results.append(import_ics(memory, text, user_tz, calendar_name(info.filename)))
        return results
    text = path.read_text(encoding="utf-8", errors="replace")
    return [import_ics(memory, text, user_tz, calendar_name(path.name))]


def calendar_name(filename: str) -> str:
    """Google names files '<account>.ics' and '<Calendar>_<account>.ics'."""
    stem = Path(filename).stem
    if "_" in stem and "@" in stem.split("_", 1)[1]:
        return stem.split("_", 1)[0].replace("-", " ")
    if "@" in stem:
        return "Google"
    return stem


def find_export(folders: list[Path]) -> Path | None:
    """Newest .zip containing .ics files, or .ics file, in these folders."""
    found = []
    for folder in folders:
        if not folder.is_dir():
            continue
        for p in folder.iterdir():
            if p.suffix.lower() == ".ics":
                found.append(p)
            elif p.suffix.lower() == ".zip":
                try:
                    with zipfile.ZipFile(p) as z:
                        if any(n.lower().endswith(".ics") for n in z.namelist()):
                            found.append(p)
                except zipfile.BadZipFile:
                    pass
    return max(found, key=lambda p: p.stat().st_mtime) if found else None


# --- tools -----------------------------------------------------------------------
REPEATS = {
    "daily": "FREQ=DAILY",
    "weekdays": "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR",
    "weekends": "FREQ=WEEKLY;BYDAY=SA,SU",
    "weekly": "FREQ=WEEKLY",
    "biweekly": "FREQ=WEEKLY;INTERVAL=2",
    "fortnightly": "FREQ=WEEKLY;INTERVAL=2",
    "monthly": "FREQ=MONTHLY",
    "yearly": "FREQ=YEARLY",
    "annually": "FREQ=YEARLY",
}


def _repeat_rule(repeat: str | None) -> str | None:
    if not repeat or repeat.strip().lower() in ("none", "no", "never", ""):
        return None
    r = repeat.strip()
    if r.upper().startswith("RRULE:"):
        r = r[6:]
    rule = REPEATS.get(r.lower(), r)
    if "FREQ=" not in rule.upper():
        raise ValueError(f"I don't understand the repeat {repeat!r}. Use daily, weekdays, weekends, weekly, "
                         "biweekly, monthly, yearly or an RRULE like FREQ=WEEKLY;BYDAY=TU,TH.")
    return rule


def _when(value: str) -> tuple[datetime, bool]:
    v = value.strip().replace(" ", "T")
    if len(v) == 10:
        return datetime.combine(date.fromisoformat(v), time()), True
    dt = datetime.fromisoformat(v)
    return dt.replace(tzinfo=None, second=0, microsecond=0), False


def _in_zone(naive_user: datetime, user_tz: ZoneInfo, row_tz: str, all_day: bool) -> datetime:
    """A wall time the user gave (in their zone) as wall time in the entry's own zone."""
    if all_day or str(user_tz.key) == row_tz:
        return naive_user
    return _to_zone(naive_user, user_tz, ZoneInfo(row_tz))


def _next_info(memory, user_tz: ZoneInfo, event_id: int) -> dict:
    now = datetime.now(user_tz)
    nxt = [o for o in occurrences(memory, now - timedelta(hours=12), now + timedelta(days=400), user_tz)
           if o.event_id == event_id]
    if not nxt:
        row = get_event(memory, event_id)
        return {"id": event_id, "title": row["title"] if row else "?", "next": "none upcoming"}
    return event_info(nxt[0], memory, now.date(), full=True)


CALENDAR_PROP = {"type": "string", "description": "Which calendar (leave out for the user's own). "
                                                  "get_agenda and find_events show each entry's calendar."}
REPEAT_PROP = {"type": "string", "description": "daily, weekdays, weekends, weekly, biweekly, monthly, yearly, "
                                                "or an RRULE such as FREQ=WEEKLY;BYDAY=TU,TH;COUNT=6"}
EVENT_PROPS = {
    "title": {"type": "string"},
    "start": {"type": "string", "description": "Local start, YYYY-MM-DDTHH:MM, or YYYY-MM-DD for all day"},
    "end": {"type": "string", "description": "Local end (optional; same format)"},
    "duration_minutes": {"type": "integer", "description": "Used if no end is given (default 60)"},
    "location": {"type": "string"},
    "notes": {"type": "string"},
    "repeat": REPEAT_PROP,
    "alert_minutes": {"type": "integer", "description": "Spoken heads-up this many minutes before "
                                                        "(-1 for none). Leave out for the default."},
    "calendar": CALENDAR_PROP,
}


def _says_what_was_wrong(func):
    """A bad date, repeat or calendar name comes back as a plain message, not a failure."""
    import functools

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except ValueError as exc:
            return f"Error: {exc}"
    return wrapper


def register_calendar_tools(registry, memory) -> None:
    def tz_of(ctx) -> ZoneInfo:
        return ZoneInfo(ctx.settings.timezone)

    @registry.register(
        "add_event",
        "Put an event on the user's calendar (you are their calendar of record). Use for "
        "appointments, meetings, plans, birthdays. For something to be reminded of, use set_reminder.",
        {"type": "object", "properties": EVENT_PROPS, "required": ["title", "start"]},
    )
    @_says_what_was_wrong
    def add_event(ctx, title: str, start: str, end: str | None = None, duration_minutes: int | None = None,
                  location: str = "", notes: str = "", repeat: str | None = None,
                  alert_minutes: int | None = None, calendar: str | None = None) -> str:
        st, all_day = _when(start)
        if end:
            en, _ = _when(end)
            if all_day:
                en = en + timedelta(days=1)  # stored as the day after the last day
        else:
            en = st + (timedelta(days=1) if all_day else timedelta(minutes=duration_minutes or 60))
        if en <= st and not all_day:
            return "Error: the end must be after the start."
        event_id = save_event(memory, title=title, start=st, end=en, all_day=all_day, tz=ctx.settings.timezone,
                              location=location, notes=notes, rrule=_repeat_rule(repeat),
                              alert_minutes=alert_minutes, calendar=calendar_named(memory, calendar))
        return "Added: " + to_json(_next_info(memory, tz_of(ctx), event_id))

    @registry.register(
        "set_reminder",
        "Remind the user of something at a time, once or repeating ('every weekday at 8', 'every "
        "other day'). 'when' is a local date and time in ISO format, e.g. 2026-11-26T15:00 (the "
        "first time, for a repeating one). Work it out from the current time for 'in 20 minutes'.",
        {
            "type": "object",
            "properties": {
                "when": {"type": "string", "description": "Local time, ISO 8601, e.g. 2026-11-26T15:00"},
                "text": {"type": "string", "description": "What to remind the user about."},
                "repeat": REPEAT_PROP,
                "skip_holidays": {"type": "boolean", "description": "For a repeating one: not on US federal holidays"},
                "calendar": CALENDAR_PROP,
            },
            "required": ["when", "text"],
        },
    )
    @_says_what_was_wrong
    def set_reminder(ctx, when: str, text: str, repeat: str | None = None, skip_holidays: bool = False,
                     calendar: str | None = None) -> str:
        tz = tz_of(ctx)
        try:
            st, all_day = _when(when)
        except ValueError:
            return f"Could not read the time {when!r}. Use ISO format like 2026-11-26T15:00."
        if all_day:
            return "A reminder needs a time of day as well as a date."
        rule = _repeat_rule(repeat)
        if not rule and st.replace(tzinfo=tz) <= datetime.now(tz):
            return "That time has already passed. Ask the user for a future time."
        from .intents import to_you

        rid = save_event(memory, title=to_you(text), start=st, end=st, all_day=False, tz=ctx.settings.timezone,
                         rrule=rule, kind="reminder", skip_holidays=skip_holidays and bool(rule),
                         calendar=calendar_named(memory, calendar))
        return "Reminder set: " + to_json(_next_info(memory, tz, rid))

    @registry.register(
        "find_events",
        "Search the calendar (events, reminders, the briefing, time off) by words in the title or "
        "location; returns ids and the next occurrences. Use before changing or cancelling something "
        "you don't have the id for.",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "include_past": {"type": "boolean", "description": "Also search the last year"},
            },
            "required": ["query"],
        },
    )
    @_says_what_was_wrong
    def find_events(ctx, query: str, include_past: bool = False) -> str:
        tz = tz_of(ctx)
        now = datetime.now(tz)
        start = now - timedelta(days=365) if include_past else now - timedelta(hours=12)
        words = [w.lower() for w in re.findall(r"[\w']+", query) if len(w) > 1]
        hits = [o for o in occurrences(memory, start, now + timedelta(days=400), tz)
                if all(w in (o.title + " " + o.location + " " + TYPE_NAMES.get(o.kind, "")).lower() for w in words)]
        seen: dict[int, list[Occurrence]] = {}
        for o in hits:
            seen.setdefault(o.event_id, []).append(o)
        if not seen:
            return f"Nothing on the calendar matching {query!r}."
        out = []
        for event_id, occ in list(seen.items())[:8]:
            info = event_info(occ[0], memory, now.date(), full=True)
            if len(occ) > 1:
                info["later"] = [o.start.date().isoformat() for o in occ[1:4]]
            out.append(info)
        return to_json(out)

    @registry.register(
        "get_event",
        "Every detail of one calendar entry: title, time, place and full address, repeat, notes, calendar, alert.",
        {"type": "object", "properties": {"event_id": {"type": "integer"}}, "required": ["event_id"]},
    )
    @_says_what_was_wrong
    def get_event_tool(ctx, event_id: int) -> str:
        if get_event(memory, event_id) is None:
            return f"Nothing on the calendar with id #{event_id}."
        return to_json(_next_info(memory, tz_of(ctx), event_id))

    @registry.register(
        "change_event",
        "Change a calendar entry (an event, a reminder, the morning briefing): title, time, place, "
        "notes, repeat, alert, calendar, or pause/resume it. For a repeating one this changes the "
        "whole series; to move just one occurrence, cancel that date with cancel_event and add a one-off.",
        {"type": "object", "properties": {
            "event_id": {"type": "integer"}, **EVENT_PROPS,
            "paused": {"type": "boolean", "description": "true to pause it, false to resume"},
            "skip_holidays": {"type": "boolean", "description": "Not on US federal holidays"}},
         "required": ["event_id"]},
    )
    @_says_what_was_wrong
    def change_event(ctx, event_id: int, title: str | None = None, start: str | None = None,
                     end: str | None = None, duration_minutes: int | None = None, location: str | None = None,
                     notes: str | None = None, repeat: str | None = None, alert_minutes: int | None = None,
                     calendar: str | None = None, paused: bool | None = None,
                     skip_holidays: bool | None = None) -> str:
        row = get_event(memory, event_id)
        if row is None:
            return f"Nothing on the calendar with id #{event_id}."
        tz = tz_of(ctx)
        all_day = bool(row["all_day"])
        st = _parse_local(row["start"], all_day)
        length = _parse_local(row["end"], all_day) - st
        if start:
            st, all_day = _when(start)
            st = _in_zone(st, tz, row["tz"], all_day)
            if all_day and length < timedelta(days=1):
                length = timedelta(days=1)
        if end:
            en, _ = _when(end)
            en = en + timedelta(days=1) if all_day else _in_zone(en, tz, row["tz"], all_day)
        elif duration_minutes:
            en = st + timedelta(minutes=duration_minutes)
        else:
            en = st + length
        rrule = row["rrule"] if repeat is None else _repeat_rule(repeat)
        changes = dict(start=st, end=en, all_day=all_day, rrule=rrule,
                       exdates=json.loads(row["exdates"]) if rrule else [])
        if title:
            changes["title"] = title
        for key, value in (("location", location), ("notes", notes), ("alert_minutes", alert_minutes),
                           ("skip_holidays", skip_holidays)):
            if value is not None:
                changes[key] = value
        if calendar:
            changes["calendar"] = calendar_named(memory, calendar)
        if paused is not None:
            changes["enabled"] = not paused
        resave(memory, row, **changes)
        return "Changed: " + to_json(_next_info(memory, tz, event_id))

    def _deletes_series(args: dict) -> bool:
        row = get_event(memory, int(args.get("event_id", 0) or 0))
        repeating = bool(row and (row["rrule"] or json.loads(row["rdates"] or "[]")))
        return repeating and not (args.get("date") or args.get("from_date"))

    @registry.register(
        "cancel_event",
        "Cancel a calendar entry (event or reminder). For a repeating one, give 'date' to skip one "
        "day, or 'from_date' and 'to_date' to skip every occurrence in that range (both days "
        "included); without dates the whole series is deleted (that needs the user's approval). "
        "For days off from work, use add_time_off instead.",
        {
            "type": "object",
            "properties": {
                "event_id": {"type": "integer"},
                "date": {"type": "string", "description": "YYYY-MM-DD: skip only this day"},
                "from_date": {"type": "string", "description": "YYYY-MM-DD: first day to skip"},
                "to_date": {"type": "string", "description": "YYYY-MM-DD: last day to skip"},
            },
            "required": ["event_id"],
        },
        needs_approval=_deletes_series,
    )
    @_says_what_was_wrong
    def cancel_event(ctx, event_id: int, date: str | None = None, from_date: str | None = None,
                     to_date: str | None = None) -> str:
        row = get_event(memory, event_id)
        if row is None:
            return f"Nothing on the calendar with id #{event_id}."
        tz = tz_of(ctx)
        repeating = bool(row["rrule"] or json.loads(row["rdates"] or "[]"))
        first, last = (date, date) if date else (from_date, to_date or from_date)
        if first and repeating:
            d1, d2 = _when(first)[0].date(), _when(last)[0].date()
            if d2 < d1:
                return "The last day to skip is before the first."
            lo = datetime.combine(d1, time(), tz)
            occ = [o for o in occurrences(memory, lo, datetime.combine(d2, time(), tz) + timedelta(days=1), tz)
                   if o.event_id == event_id and d1 <= o.start.date() <= d2]
            if not occ:
                return f"{row['title']} doesn't happen between {d1.isoformat()} and {d2.isoformat()}."
            ex = set(json.loads(row["exdates"]))
            for o in occ:
                ex.add(_fmt_local(o.start.astimezone(ZoneInfo(row["tz"])).replace(tzinfo=None), bool(row["all_day"])))
            memory._exec("UPDATE events SET exdates=? WHERE id=?", (json.dumps(sorted(ex)), event_id))
            days = ", ".join(o.start.strftime("%a %d %b").replace(" 0", " ") for o in occ)
            return f"Skipped {row['title']} on {len(occ)} day{'s' if len(occ) != 1 else ''}: {days}. The series continues after."
        if row["kind"] == "briefing":
            return "The morning briefing can't be deleted; pause it with change_event (paused: true) instead."
        delete_event(memory, event_id)
        return f"Deleted #{event_id}: {row['title']}."

    @registry.register(
        "add_time_off",
        "Record days off (a vacation, holiday from work, sick days). Entries on calendars that "
        "pause for time off (like Work) don't happen on those days, so nothing has to be cancelled "
        "day by day. Give the first and last day off.",
        {
            "type": "object",
            "properties": {
                "first_day": {"type": "string", "description": "YYYY-MM-DD"},
                "last_day": {"type": "string", "description": "YYYY-MM-DD, the last day off"},
                "title": {"type": "string", "description": "e.g. 'Christmas break' (optional)"},
            },
            "required": ["first_day", "last_day"],
        },
    )
    @_says_what_was_wrong
    def add_time_off(ctx, first_day: str, last_day: str, title: str = "") -> str:
        tz = tz_of(ctx)
        d1, d2 = _when(first_day)[0].date(), _when(last_day)[0].date()
        if d2 < d1:
            return "The last day off is before the first."
        start = datetime.combine(d1, time())
        eid = save_event(memory, title=title.strip() or "Time off", start=start,
                         end=datetime.combine(d2, time()) + timedelta(days=1), all_day=True,
                         tz=ctx.settings.timezone, kind="time_off")
        lo = datetime.combine(d1, time(), tz)
        paused = [o for o in occurrences(memory, lo, datetime.combine(d2, time(), tz) + timedelta(days=1), tz)
                  if o.paused == "time off"]
        names = sorted({o.title for o in paused})
        pausing = [c["name"] for c in calendars(memory) if c["pauses_for_time_off"]]
        return to_json({"added": "time off", "id": eid, "from": d1.isoformat(), "to": d2.isoformat(),
                        "calendars_paused": pausing, "not_happening": len(paused),
                        "of": names[:8]})

    @registry.register(
        "add_calendar",
        "Create another calendar (e.g. for a person or a purpose). 'pauses_for_time_off': its "
        "entries don't happen during the user's time off (like a Work calendar).",
        {"type": "object", "properties": {"name": {"type": "string"},
                                          "pauses_for_time_off": {"type": "boolean"}},
         "required": ["name"]},
    )
    @_says_what_was_wrong
    def add_calendar_tool(ctx, name: str, pauses_for_time_off: bool = False) -> str:
        return f"Calendar {add_calendar(memory, name, pauses_for_time_off)!r} is ready. Calendars: " + \
            ", ".join(c["name"] for c in calendars(memory)) + "."
