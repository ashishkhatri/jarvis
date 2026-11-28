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
    assert len(first) == 1 and first[0]["text"] == "Cimi's medicine: the next one is allowed now"
    out = call("log_event", tracker="Cimi's medicine")      # 0 minutes later: too early
    assert "WARNING: that was early" in out
    pending = m.pending_reminders()
    assert len(pending) == 1 and pending[0]["id"] != first[0]["id"]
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
