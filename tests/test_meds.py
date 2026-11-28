"""The first medication tracker's data carries over into general trackers."""

from __future__ import annotations

from zoneinfo import ZoneInfo

from jarvis import trackers
from jarvis.memory import Memory


def test_old_medications_are_migrated(tmp_path):
    m = Memory(tmp_path / "j.db")
    m._db.executescript("""
        CREATE TABLE medications (id INTEGER PRIMARY KEY, name TEXT, every_hours REAL, max_per_day INTEGER,
                                  remind INTEGER DEFAULT 1, reminder_id INTEGER, created TEXT);
        CREATE TABLE doses (id INTEGER PRIMARY KEY, med_id INTEGER, given_utc TEXT);
        INSERT INTO medications VALUES (1, "Cimi's medicine", 6, 4, 1, NULL, '2026-11-27T00:00:00+00:00');
        INSERT INTO doses VALUES (1, 1, '2026-11-27T22:36:00+00:00');
    """)
    trackers.ensure_schema(m)
    t = trackers.find_tracker(m, "cimi")
    assert t["not_before"] == 1 and t["max_count"] == 4 and t["per_hours"] == 24
    assert trackers.last_event(m, t).isoformat().startswith("2026-11-27T22:36")
    assert "Cimi's medicine (every 6 hours, at most 4 per day, never early)" in trackers.all_status(
        m, ZoneInfo("America/Chicago"))
