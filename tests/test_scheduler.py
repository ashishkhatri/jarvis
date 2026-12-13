"""Scheduler tests: reminders, follow-ups, quiet hours, missed reminders, morning briefing, weather."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from jarvis.scheduler import Scheduler, briefing_days, in_quiet_hours
from jarvis.tools import world

from test_core import make

CHI = ZoneInfo("America/Chicago")


def at(y, mo, d, h, mi=0):
    """A Chicago local time as a UTC datetime."""
    return datetime(y, mo, d, h, mi, tzinfo=CHI).astimezone(timezone.utc)


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def setup(tmp_path, script, when):
    j, client = make(tmp_path, script)
    for r in j.memory.routines():  # briefing paused unless a test turns it on
        j.memory.update_routine(r["id"], enabled=0)
    said = []

    async def announce(text):
        said.append(text)

    clock = Clock(when)
    return j, client, Scheduler(j, announce, now=clock), said, clock


def briefing_id(j):
    return next(r["id"] for r in j.memory.routines() if r["kind"] == "briefing")


def utc_iso(dt):
    return dt.isoformat(timespec="seconds")


def run(coro):
    return asyncio.run(coro)


def test_reminder_fires_once_when_due(tmp_path):
    j, _, sch, said, clock = setup(tmp_path, [], at(2026, 11, 26, 15, 0))
    j.memory.add_reminder(utc_iso(at(2026, 11, 26, 15, 10)), "check the oven")
    run(sch.tick())
    assert said == []
    clock.t = at(2026, 11, 26, 15, 10, )
    run(sch.tick())
    run(sch.tick())
    assert len(said) == 1 and "check the oven" in said[0] and "reminder" in said[0].lower()


def test_reminders_fire_even_in_quiet_hours(tmp_path):
    j, _, sch, said, clock = setup(tmp_path, [], at(2026, 11, 26, 23, 30))
    j.memory.add_reminder(utc_iso(at(2026, 11, 26, 23, 30)), "take the bins out")
    run(sch.tick())
    assert "bins" in said[0]


def test_late_and_stale_reminders(tmp_path):
    j, _, sch, said, clock = setup(tmp_path, [], at(2026, 11, 27, 9, 0))
    j.memory.add_reminder(utc_iso(at(2026, 11, 27, 8, 0)), "call mum")         # 1 h late
    j.memory.add_reminder(utc_iso(at(2026, 11, 26, 8, 0)), "pay the plumber")  # 25 h late
    run(sch.tick())
    assert len(said) == 1 and "earlier you asked" in said[0].lower() and "call mum" in said[0]
    assert "pay the plumber" in j.memory.take_held()[0]


def test_followup_waits_for_quiet_hours_to_end(tmp_path):
    j, client, sch, said, clock = setup(tmp_path, ["How did the interview go, sir?"], at(2026, 11, 26, 23, 0))
    j.memory.add_reminder(utc_iso(at(2026, 11, 26, 22, 55)), "the job interview", kind="followup")
    run(sch.tick())
    assert said == []  # quiet hours
    clock.t = at(2026, 11, 27, 7, 0)
    run(sch.tick())
    assert said == ["How did the interview go, sir?"]
    assert "job interview" in client.requests[0]["messages"][-1]["content"]


def test_morning_briefing_once_per_day(tmp_path, monkeypatch):
    j, client, sch, said, clock = setup(tmp_path, ["Good morning, sir. Sunny and 60.", "Today, pay the plumber."],
                                        at(2026, 11, 26, 7, 29))
    j.memory.update_routine(briefing_id(j), enabled=1, time="07:30", days="mon,tue,wed,thu,fri")  # Nov 26 2026 = Thu
    j.memory.hold("Missed reminder while I was offline: pay the plumber")
    run(sch.tick())
    assert said == []
    clock.t = at(2026, 11, 26, 7, 31)
    run(sch.tick())
    run(sch.tick())
    assert said == ["Good morning, sir. Sunny and 60.\n\nToday, pay the plumber."]   # every part, said as one
    prompt = client.requests[0]["messages"][-1]["content"]
    assert "plumber" in prompt and prompt.startswith("[Morning briefing, part 1 of")
    assert j.memory.peek_held() == []                                  # delivered, so cleared


def test_no_briefing_on_weekend_or_if_too_late(tmp_path):
    j, _, sch, said, clock = setup(tmp_path, [], at(2026, 11, 28, 8, 0))  # Saturday
    j.memory.update_routine(briefing_id(j), enabled=1, time="07:30", days="weekdays")
    run(sch.tick())
    clock.t = at(2026, 11, 30, 12, 0)  # Monday, 4.5 h late: skipped
    run(sch.tick())
    assert said == []


def test_quiet_hours_and_days_helpers():
    assert in_quiet_hours(datetime(2026, 1, 1, 23, 0), "22:00", "07:00")
    assert in_quiet_hours(datetime(2026, 1, 1, 6, 59), "22:00", "07:00")
    assert not in_quiet_hours(datetime(2026, 1, 1, 7, 0), "22:00", "07:00")
    assert briefing_days("mon,fri") == {0, 4} and briefing_days("daily") == set(range(7))
    assert briefing_days("") == set()


def test_weather_tools(tmp_path, monkeypatch):
    j, _ = make(tmp_path, [])

    def fake_get(url):
        if "geocoding" in url:
            return {"results": [
                {"name": "Plano", "admin1": "Illinois", "country": "United States", "latitude": 41.6, "longitude": -88.5},
                {"name": "Plano", "admin1": "Texas", "country": "United States", "latitude": 33.0, "longitude": -96.7},
            ]}
        return {
            "current": {"temperature_2m": 61.4, "apparent_temperature": 59.0, "weather_code": 2, "wind_speed_10m": 8.2},
            "daily": {"weather_code": [61, 0], "temperature_2m_max": [66, 70], "temperature_2m_min": [48, 50],
                      "precipitation_probability_max": [70, 5]},
        }

    monkeypatch.setattr(world, "http_get_json", fake_get)
    ctx = j.context()
    tool = j.registry.get("get_weather")
    assert "No home location" in run(tool.run(ctx, {}))
    msg = run(j.registry.get("set_home_location").run(ctx, {"place": "Plano, Texas"}))
    assert "Texas" in msg and json.loads(j.memory.get("home_location"))["lat"] == 33.0
    report = run(tool.run(ctx, {}))
    assert "61°F" in report and "partly cloudy" in report and "Today: light rain" in report


def test_skip_and_extra_dates(tmp_path):
    from jarvis.routines import runs_on
    j, client, sch, said, clock = setup(tmp_path, ["Morning, sir."] * 6, at(2030, 11, 29, 7, 31))  # Friday (far future: past dates are pruned)
    bid = briefing_id(j)
    j.memory.update_routine(bid, enabled=1, time="07:30", days="weekdays")
    ctx = j.context()
    exc = j.registry.get("routine_exception")
    # Skip Friday 29th, add Saturday 30th.
    run(exc.run(ctx, {"routine_id": bid, "action": "skip", "dates": ["2030-11-29"]}))
    out = run(exc.run(ctx, {"routine_id": bid, "action": "add", "dates": ["2030-11-30"]}))
    assert "skipping 2030-11-29" in out and "also on 2030-11-30" in out
    run(sch.tick())
    assert said == []                      # skipped Friday
    clock.t = at(2030, 11, 30, 7, 31)      # Saturday, added
    run(sch.tick())
    assert len(said) == 1 and said[0].startswith("Morning, sir.")
    # Clearing an exception restores the normal pattern.
    run(exc.run(ctx, {"routine_id": bid, "action": "clear", "dates": ["2030-11-30"]}))
    r = j.memory.get_routine(bid)
    from datetime import date
    assert not runs_on(r, date(2030, 11, 30)) and runs_on(r, date(2030, 12, 2))


def test_recurring_reminder_and_change(tmp_path):
    j, _, sch, said, clock = setup(tmp_path, [], at(2026, 12, 1, 19, 0))  # Tuesday 7pm
    ctx = j.context()
    out = run(j.registry.get("add_recurring_reminder").run(ctx, {"text": "take the bins out", "time": "19:00", "days": "tue"}))
    assert "Tuesday" in out
    run(sch.tick())
    run(sch.tick())
    assert len(said) == 1 and "bins" in said[0]
    rid = next(r["id"] for r in j.memory.routines() if r["kind"] == "reminder")
    out = run(j.registry.get("change_routine").run(ctx, {"routine_id": rid, "days": "weekdays", "time": "18:30"}))
    assert "6:30 PM on weekdays" in out
    listing = run(j.registry.get("list_routines").run(ctx, {}))
    assert "Morning briefing" in listing and "take the bins out" in listing
    assert "can't be deleted" in run(j.registry.get("delete_routine").run(ctx, {"routine_id": briefing_id(j)}))


def test_routine_skipped_if_jarvis_was_off(tmp_path):
    j, _, sch, said, clock = setup(tmp_path, [], at(2026, 12, 1, 23, 0))
    run(j.registry.get("add_recurring_reminder").run(j.context(), {"text": "stretch", "time": "12:00", "days": "daily"}))
    run(sch.tick())
    assert said == []  # 11 hours late: not announced at 11pm


def test_skip_holidays(tmp_path, monkeypatch):
    import jarvis.routines as routines
    monkeypatch.setattr(routines, "holiday_name", lambda d: "Thanksgiving" if d.isoformat() == "2026-11-26" else None)
    j, _, sch, said, clock = setup(tmp_path, [], at(2026, 11, 26, 9, 15))  # Thanksgiving, Thursday
    out = run(j.registry.get("add_recurring_reminder").run(
        j.context(), {"text": "daily meeting at 9:30", "time": "09:15", "days": "weekdays", "skip_holidays": True}))
    assert "except US federal holidays" in out
    run(sch.tick())
    assert said == []
    clock.t = at(2026, 11, 27, 9, 15)
    run(sch.tick())
    assert said and "daily meeting" in said[0]


def test_agenda_tomorrow_includes_weekday_routine(tmp_path):
    from datetime import date
    from jarvis.routines import agenda_text
    j, _ = make(tmp_path, [])
    j.memory.add_routine("reminder", "Daily meeting", "09:30", "mon,tue,wed,thu,fri")
    text = agenda_text(j.memory, CHI, date(2026, 11, 26), 3)
    assert text.startswith("Today, Thursday 26 November")  # "(Thanksgiving Day)" with holidays installed
    tomorrow = text[text.index("Tomorrow, Friday 27 November"):text.index("Saturday 28 November")]
    assert '"text": "Daily meeting", "time": "9:30 AM"' in tomorrow
    assert text.endswith("Saturday 28 November:\n  nothing scheduled")


def test_old_history_is_not_replayed(tmp_path):
    j, _ = make(tmp_path, [])
    j.memory.log("room:pc", "user", "what's my name?")
    j.memory.log("room:pc", "assistant", "I don't have your name, sir.")
    from datetime import datetime, timedelta, timezone
    j.brain.started = datetime.now(timezone.utc) + timedelta(seconds=5)
    msgs = j.brain.build_messages("hello", "room:pc", "voice")
    assert len(msgs) == 2  # system prompt + the new message, no stale history
    assert all("don't have your name" not in m["content"] for m in msgs)


def test_event_heads_up_once_before_start(tmp_path):
    from jarvis.events import save_event
    j, _, sch, said, clock = setup(tmp_path, [], at(2026, 12, 1, 8, 45))
    save_event(j.memory, title="Dentist", start=datetime(2026, 12, 1, 9, 0), end=datetime(2026, 12, 1, 9, 30),
               all_day=False, tz="America/Chicago", location="Smile Dental, 1 Main St")
    save_event(j.memory, title="Lunch", start=datetime(2026, 12, 1, 9, 5), end=datetime(2026, 12, 1, 10, 0),
               all_day=False, tz="America/Chicago", alert_minutes=-1)
    run(sch.tick())
    assert said == []                      # 15 min out; default heads-up is 10
    clock.t = at(2026, 12, 1, 8, 50)
    run(sch.tick())
    clock.t = at(2026, 12, 1, 8, 51)
    run(sch.tick())
    assert said == ["Pardon me, sir. Dentist at Smile Dental in 10 minutes."]


def test_agenda_includes_calendar_events(tmp_path):
    from datetime import date
    from jarvis.events import save_event
    from jarvis.routines import agenda_text
    j, _ = make(tmp_path, [])
    save_event(j.memory, title="Dentist", start=datetime(2026, 11, 27, 15, 0), end=datetime(2026, 11, 27, 16, 0),
               all_day=False, tz="America/Chicago")
    save_event(j.memory, title="Mum's birthday", start=datetime(2026, 11, 27), end=datetime(2026, 11, 28),
               all_day=True, tz="America/Chicago")
    text = agenda_text(j.memory, CHI, date(2026, 11, 26), 2)
    tomorrow = text[text.index("Tomorrow"):]
    assert tomorrow.index('"title": "Mum\'s birthday", "all_day": true') < tomorrow.index("morning briefing") \
        < tomorrow.index('"title": "Dentist", "start": "3:00 PM", "end": "4:00 PM"')
