"""General trackers: medication, chores and care on one rule set."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from jarvis import trackers as tr
from jarvis.memory import Memory
from jarvis.tools import ToolContext, ToolRegistry

UTC = timezone.utc
CHI = ZoneInfo("America/Chicago")


class S:
    timezone = "America/Chicago"


def setup(tmp_path):
    m = Memory(tmp_path / "j.db")
    reg = ToolRegistry()
    tr.register_tracker_tools(reg, m)
    ctx = ToolContext(memory=m, settings=S())
    return m, lambda tool, **a: asyncio.run(reg.get(tool).run(ctx, a))


def test_durations():
    assert tr.parse_duration("6 hours") == 6 and tr.parse_duration("90 days") == 2160
    assert tr.parse_duration("1 week") == 168 and tr.parse_duration("a day") == 24
    assert tr.parse_duration("every 3 days") == 72 and tr.parse_duration(4) == 4
    with pytest.raises(ValueError):
        tr.parse_duration("soonish")


def test_next_due_gap_and_rolling_cap():
    t = {"every_hours": 6, "max_count": 4, "per_hours": 24}
    t0 = datetime(2026, 11, 27, 6, tzinfo=UTC)
    assert tr.next_due(t, [t0]) == t0 + timedelta(hours=6)
    four = [t0 + timedelta(hours=h) for h in (0, 6, 12, 18)]
    assert tr.next_due(t, four) == t0 + timedelta(hours=24)
    assert tr.next_due({"every_hours": 1, "max_count": 4, "per_hours": 24},
                       [t0 + timedelta(hours=h) for h in (0, 8, 16, 17)]) == t0 + timedelta(hours=24)


def test_medication_tracker(tmp_path):
    m, call = setup(tmp_path)
    out = call("setup_tracker", name="Cimi's medicine", every="6 hours", max=4, not_before=True)
    assert out.startswith("Tracking Cimi's medicine: every 6 hours, at most 4 per day, never early")
    out = call("log_event", tracker="cimi")
    assert "1 in the last 24 hours" in out and "next allowed" in out and "WARNING" not in out
    first = m.pending_reminders()
    assert len(first) == 1 and first[0]["text"] == "Cimi's medicine: the next one is allowed"
    out = call("log_event", tracker="Cimi's medicine")      # 0 minutes later: too early
    assert "WARNING: that was early" in out
    pending = m.pending_reminders()
    assert len(pending) == 1                               # the old reminder went, a new one replaced it
    assert "1 in the last" in call("undo_last_event", tracker="cimi")


def test_chore_tracker_overdue_and_reminder(tmp_path):
    m, call = setup(tmp_path)
    call("setup_tracker", name="AC filter", every="90 days")
    assert "never logged" in call("tracker_status", tracker="filter")
    long_ago = (datetime.now(CHI) - timedelta(days=100)).strftime("%Y-%m-%dT%H:%M")
    out = call("log_event", tracker="AC filter", when=long_ago)
    assert "overdue since" in out and m.pending_reminders() == []   # already due: no future reminder
    out = call("log_event", tracker="filter")
    assert "next due" in out and m.pending_reminders()[0]["text"] == "AC filter is due"
    call("setup_tracker", name="Water the plants", every="3 days")
    status = call("tracker_status")
    assert "#1 AC filter" in status and "#2 Water the plants" in status
    assert call("delete_tracker", tracker="plants") == "Stopped tracking Water the plants."


def test_unknown_tracker_lists_the_real_ones(tmp_path):
    _, call = setup(tmp_path)
    call("setup_tracker", name="AC filter", every="90 days")
    assert "trackers: AC filter" in call("log_event", tracker="dishwasher")


def test_tiger_tonight_times_are_spelled_out_and_correctable(tmp_path, monkeypatch):
    # Dec 13: Tiger's thyroid medicine (every 12 hours, at most 2 a day) given at 1:30 PM, then
    # again at 10:54 PM. Jarvis reworded "1:30 AM tomorrow" as "this morning", and a correction
    # to 10:55 AM went to the wrong place. Times now come worked out; corrections have a tool.
    now = datetime(2026, 12, 13, 22, 54, tzinfo=CHI).astimezone(UTC)
    monkeypatch.setattr(tr, "_now", lambda: now)
    m, call = setup(tmp_path)
    call("setup_tracker", name="Tiger's thyroid medicine", every="12 hours", max=2, not_before=True)
    call("log_event", tracker="tiger", when="2026-12-13T13:30")
    out = call("log_event", tracker="tiger")
    assert "last 10:54 PM (less than a minute ago)" in out
    assert "next allowed 1:30 PM tomorrow (in 14 hours 36 minutes)" in out
    assert "that's the at-most-2-per-day limit; every 12 hours alone would make it 10:54 AM tomorrow" in out
    assert "it wasn't allowed until 1:30 AM tomorrow, 2 hours 36 minutes after when it was given" in out
    # "Tiger should be due at 10:55 AM tomorrow": the tracker itself changes, and its reminder.
    out = call("set_next_due", tracker="tiger", when="2026-12-14T10:55")
    assert "next allowed 10:55 AM tomorrow (in 12 hours 1 minute); a time the user set" in out
    assert "limit" not in out
    reminders = m.pending_reminders()
    assert len(reminders) == 1 and reminders[0]["text"] == "Tiger's thyroid medicine: the next one is allowed"
    assert datetime.fromisoformat(reminders[0]["due_utc"]).astimezone(CHI).strftime("%H:%M") == "10:55"
    # Given at 10:55 the next day: the rules apply again from there.
    monkeypatch.setattr(tr, "_now", lambda: now + timedelta(hours=12, minutes=1))
    out = call("log_event", tracker="tiger")
    assert "WARNING" not in out and "a time the user set" not in out


def test_eye_drops_9_hours_on_are_not_allowed_yet(tmp_path, monkeypatch):
    # "Nela's next eye drops are allowed now, the 12-hour mark has passed" at 10:55 PM after
    # 1:30 PM. The line he's given now says how long ago and how long to go.
    now = datetime(2026, 12, 13, 22, 55, tzinfo=CHI).astimezone(UTC)
    monkeypatch.setattr(tr, "_now", lambda: now)
    m, call = setup(tmp_path)
    call("setup_tracker", name="Nela's eye drops", every="12 hours", not_before=True)
    call("log_event", tracker="eye drops", when="2026-12-13T13:30")
    out = call("tracker_status", tracker="eye drops")
    assert "last 1:30 PM (9 hours 25 minutes ago)" in out and "next allowed 1:30 AM tomorrow (in 2 hours 35 minutes)" in out


def test_names_that_sound_the_same():
    assert tr.sounds_like("Simi's medicine") == tr.sounds_like("Cimi's medicine") == tr.sounds_like("Kimi's medicine")
    assert tr.sounds_like("Cathy's walk") == tr.sounds_like("Kathy's walk")
    assert tr.sounds_like("Tiger's thyroid") != tr.sounds_like("Cimi's medicine")
    assert tr.sounds_like("Nela's probiotics") != tr.sounds_like("Nila's probiotics")   # different vowels: different


def test_a_sound_alike_name_never_makes_a_second_tracker(tmp_path):
    m, call = setup(tmp_path)
    call("setup_tracker", name="Cimi's medicine", every="6 hours", max=4, not_before=True)
    out = call("setup_tracker", name="Simi's medicine", every="6 hours", max=4, not_before=True)
    assert "that's Cimi's medicine" in out
    assert [t["name"] for t in tr.all_trackers(m)] == ["Cimi's medicine"]
    assert "1 in the last" in call("log_event", tracker="Simi's medicine")   # logs to the one tracker


def test_merging_a_duplicate_tracker_keeps_its_history(tmp_path):
    m, call = setup(tmp_path)
    call("setup_tracker", name="Cimi's medicine", every="6 hours", max=4, not_before=True)
    call("setup_tracker", name="Tiger's thyroid", every="12 hours")
    # a duplicate made before sound-alike names were caught
    m._exec("INSERT INTO trackers(name, every_hours, max_count, per_hours, not_before, remind, created)"
            " VALUES ('Simi''s medicine', 6, 4, 24, 1, 1, '2026-12-01T00:00:00')")
    call("log_event", tracker="Simi's medicine")
    out = call("merge_trackers", keep="Cimi's medicine", duplicate="Simi's medicine")
    assert out.startswith("Merged Simi's medicine into Cimi's medicine (1 logged time moved)")
    assert sorted(t["name"] for t in tr.all_trackers(m)) == ["Cimi's medicine", "Tiger's thyroid"]
    assert "1 in the last" in call("tracker_status", tracker="Cimi's medicine")


def test_logging_when_the_user_said_how_long_ago(tmp_path):
    m, call = setup(tmp_path)
    call("setup_tracker", name="Prilosec", every="1 day")
    before = datetime.now(UTC)
    out = call("log_event", tracker="Prilosec", when="five minutes ago")
    at = datetime.fromisoformat(m._query("SELECT at_utc FROM tracker_events")[0]["at_utc"])
    assert timedelta(minutes=4) < before - at < timedelta(minutes=6)
    assert out.startswith("Logged at ")
    for said, minutes in [("5 minutes ago", 5), ("half an hour ago", 30), ("2 hours ago", 120), ("an hour ago", 60)]:
        got = tr.parse_when(said, CHI)
        assert abs((datetime.now(UTC) - got) - timedelta(minutes=minutes)) < timedelta(seconds=5), said
    assert "Not logged" in call("log_event", tracker="Prilosec", when="a while ago")
