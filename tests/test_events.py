"""Calendar tests: storage, repeats, skipped dates, iCalendar import, tools, spoken alerts."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from jarvis import events as ev
from jarvis.memory import Memory
from jarvis.tools import ToolContext, ToolRegistry

CHI = ZoneInfo("America/Chicago")

ICS = """BEGIN:VCALENDAR\r
X-WR-CALNAME:me@example.com\r
BEGIN:VTIMEZONE\r
TZID:America/Chicago\r
BEGIN:DAYLIGHT\r
DTSTART:19700308T020000\r
RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU\r
END:DAYLIGHT\r
END:VTIMEZONE\r
BEGIN:VEVENT\r
UID:standup@x\r
SUMMARY:Stand-up\r
DTSTART;TZID=America/Chicago:20260105T093000\r
DTEND;TZID=America/Chicago:20260105T100000\r
RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR\r
EXDATE;TZID=America/Chicago:20261127T093000\r
LOCATION:https://zoom.us/j/123\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:standup@x\r
RECURRENCE-ID;TZID=America/Chicago:20261130T093000\r
SUMMARY:Stand-up (late)\r
DTSTART;TZID=America/Chicago:20261130T110000\r
DTEND;TZID=America/Chicago:20261130T113000\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:dentist@x\r
SUMMARY:Dentist\\, check-up\r
DTSTART:20261201T150000Z\r
DTEND:20261201T160000Z\r
LOCATION:Smile Dental\\, 1 Main St\r
BEGIN:VALARM\r
TRIGGER:-PT30M\r
END:VALARM\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:bday@x\r
SUMMARY:Mum's birthday\r
DTSTART;VALUE=DATE:19600203\r
DTEND;VALUE=DATE:19600204\r
RRULE:FREQ=YEARLY\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:old@x\r
SUMMARY:Ended series\r
DTSTART;TZID=America/Chicago:20190110T090000\r
DTEND;TZID=America/Chicago:20190110T100000\r
RRULE:FREQ=MONTHLY;UNTIL=20190410T045959Z\r
END:VEVENT\r
END:VCALENDAR\r
"""


def mem(tmp_path):
    return Memory(tmp_path / "j.db")


def titles(m, day):
    return [o.title for o in ev.day_occurrences(m, day, CHI)]


def test_import_repeats_exdates_overrides(tmp_path):
    m = mem(tmp_path)
    stats = ev.import_ics(m, ICS, CHI, "Google")
    assert stats["events"] == 5 and stats["repeating"] == 3
    assert titles(m, date(2026, 11, 26)) == ["Stand-up"]          # Thursday
    assert titles(m, date(2026, 11, 27)) == []                    # EXDATE
    assert titles(m, date(2026, 11, 28)) == []                    # Saturday
    occ = ev.day_occurrences(m, date(2026, 11, 30), CHI)          # moved occurrence
    assert [(o.title, o.start.hour) for o in occ] == [("Stand-up (late)", 11)]
    dentist = ev.day_occurrences(m, date(2026, 12, 1), CHI)
    d = [o for o in dentist if o.title == "Dentist, check-up"][0]
    assert d.start.hour == 9 and d.alert_minutes == 30            # 15:00Z = 09:00 CST
    assert "Mum's birthday" in titles(m, date(2027, 2, 3))
    assert ev.day_occurrences(m, date(2027, 2, 3), CHI)[0].all_day
    assert titles(m, date(2019, 5, 10)) == []                     # series ended


def test_reimport_updates_not_duplicates(tmp_path):
    m = mem(tmp_path)
    ev.import_ics(m, ICS, CHI, "Google")
    ev.import_ics(m, ICS, CHI, "Google")
    assert m._query("SELECT COUNT(*) AS n FROM events")[0]["n"] == 5


def test_dst_keeps_wall_clock(tmp_path):
    m = mem(tmp_path)
    ev.import_ics(m, ICS, CHI, "Google")
    assert ev.day_occurrences(m, date(2026, 3, 9), CHI)[0].start.hour == 9   # after DST starts
    assert ev.day_occurrences(m, date(2026, 11, 2), CHI)[0].start.hour == 9  # after DST ends


def test_structured_event_info(tmp_path):
    m = mem(tmp_path)
    ev.import_ics(m, ICS, CHI, "Google")
    o = ev.day_occurrences(m, date(2026, 11, 26), CHI)[0]
    info = ev.event_info(o, m, date(2026, 11, 25))
    assert info == {"type": "event", "id": info["id"], "title": "Stand-up", "day": "tomorrow",
                    "date": "2026-11-26", "start": "9:30 AM", "end": "10:00 AM", "where": "Zoom",
                    "repeats": "every weekday"}
    d = [o for o in ev.day_occurrences(m, date(2026, 12, 1), CHI) if o.title.startswith("Dentist")][0]
    full = ev.event_info(d, m, full=True)
    assert full["where"] == "Smile Dental" and full["location"] == "Smile Dental, 1 Main St"
    assert full["alert"] == "30 minutes before" and full["calendar"] == "Google"


def test_describe_repeat():
    assert ev.describe_repeat("FREQ=WEEKLY;INTERVAL=5;BYDAY=SU") == "every 5 weeks on Sunday"
    assert ev.describe_repeat("FREQ=MONTHLY;BYDAY=1TU") == "the first Tuesday of every month"
    assert ev.describe_repeat("FREQ=MONTHLY;BYMONTHDAY=22") == "every month on the 22nd"
    assert ev.describe_repeat("FREQ=YEARLY;BYMONTH=10;BYMONTHDAY=25") == "every year on October 25th"
    assert ev.describe_repeat("FREQ=WEEKLY;BYDAY=TU;COUNT=2") == "every week on Tuesday, 2 times"


def test_calendar_name_from_google_filenames():
    assert ev.calendar_name("me@gmail.com.ics") == "Google"
    assert ev.calendar_name("Birthdays_me@gmail.com.ics") == "Birthdays"


class S:
    timezone = "America/Chicago"


def tools(m):
    reg = ToolRegistry()
    ev.register_calendar_tools(reg, m)
    ctx = ToolContext(memory=m, settings=S())

    def call(name, **args):
        tool = reg.get(name)
        return tool.requires_approval(args), asyncio.run(tool.run(ctx, args))
    return call


def test_tools_add_find_change_cancel(tmp_path):
    m = mem(tmp_path)
    call = tools(m)
    year = datetime.now(CHI).year + 1
    _, out = call("add_event", title="Dentist", start=f"{year}-03-04T15:00", duration_minutes=30,
                  location="Smile Dental")
    assert out.startswith("Added: ") and '"id": 1' in out and '"start": "3:00 PM"' in out
    _, out = call("add_event", title="Book club", start=f"{year}-01-06T19:00", repeat="weekly")
    occ = ev.day_occurrences(m, date(year, 1, 13), CHI)
    assert [o.title for o in occ] == ["Book club"]
    _, found = call("find_events", query="dentist")
    assert '"title": "Dentist"' in found and '"where": "Smile Dental"' in found
    call("change_event", event_id=1, start=f"{year}-03-05T10:00")
    o = ev.day_occurrences(m, date(year, 3, 5), CHI)[0]
    assert (o.start.hour, (o.end - o.start).seconds) == (10, 1800)  # kept its 30 minutes
    approval, out = call("cancel_event", event_id=2, date=f"{year}-01-13")
    assert not approval and "only" in out
    assert ev.day_occurrences(m, date(year, 1, 13), CHI) == []
    assert ev.day_occurrences(m, date(year, 1, 20), CHI)
    approval, _ = call("cancel_event", event_id=2)   # whole series: needs approval
    assert approval
    approval, out = call("cancel_event", event_id=1)  # one-off: fine
    assert not approval and out.startswith("Deleted")
